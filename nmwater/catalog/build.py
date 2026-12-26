"""Build the DuckDB catalog over the Parquet store: sites, site_variables, observations views,
catalog tables (variables, crosswalk, sources), coverage stats, and a data dictionary export."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import duckdb
import pandas as pd
import yaml

from ..core.config import CATALOG_DIR, DOCS_DIR, REPORTS_DIR, Settings
from ..core.geo import assign_hucs, assign_regions, clean_site_coordinates
from ..core.store import Store
from .crosswalk import Crosswalk
from .links import build_links
from .variables import VariableRegistry

log = logging.getLogger("nmwater.catalog")


# Quality flag from the variable registry's plausibility bounds (catalog/variables.yaml):
#   implausible  below valid_min and under the noise band, or above valid_max
#   near_zero    in the noise band [noise_floor, valid_min): sensor drift; kept and flagged
#   ok           everything else, including every variable with no bounds
QC_FLAG_SQL = """
    CASE
        WHEN v.valid_min IS NOT NULL AND o.value < v.valid_min
             THEN CASE WHEN v.noise_floor IS NOT NULL AND o.value >= v.noise_floor
                       THEN 'near_zero' ELSE 'implausible' END
        WHEN v.valid_max IS NOT NULL AND o.value > v.valid_max THEN 'implausible'
        ELSE 'ok'
    END"""


def create_qc_views(con) -> None:
    """observations_qc: every observation with a qc_flag. observations_clean: without the
    implausible ones. The stored observations are never altered."""
    con.execute(f"""CREATE OR REPLACE VIEW observations_qc AS
        SELECT o.*, {QC_FLAG_SQL} AS qc_flag
        FROM observations o LEFT JOIN variables v ON v.variable = o.variable""")
    con.execute("CREATE OR REPLACE VIEW observations_clean AS SELECT * FROM observations_qc WHERE qc_flag <> 'implausible'")


def orphan_sites_by_source(con) -> dict[str, int]:
    """Observation sites with no row in `sites`, by source. Empty when the store is consistent."""
    rows = con.execute(
        """SELECT sv.source, COUNT(DISTINCT sv.site_uid) FROM site_variables sv
           LEFT JOIN sites s USING (site_uid) WHERE s.site_uid IS NULL GROUP BY 1 ORDER BY 2 DESC"""
    ).fetchall()
    return dict(rows)


def warn_orphan_sites(con) -> None:
    """Log any source whose observations point at sites that were never written. Such data is
    invisible to site queries, maps and regional summaries, and it happened silently once: a
    crashed `discover` left 158,029 OSE observation sites without rows."""
    try:
        orphans = orphan_sites_by_source(con)
    except Exception as e:                     # an empty catalog has no site_variables to check
        log.debug("orphan check skipped: %s", e)
        return
    for src, n in orphans.items():
        log.warning("catalog: %d observation sites from %s have no row in sites; run `nmwater discover %s` "
                    "and check for a failed discover in the ledger", n, src, src)


def build(settings: Settings) -> Path:
    settings.ensure_dirs()
    store = Store(settings.parquet_dir)
    reg = VariableRegistry()
    xw = Crosswalk(registry=reg)
    dbp = settings.duckdb_path
    if dbp.exists():
        dbp.unlink()
    con = duckdb.connect(str(dbp))
    # Bounded so the build spills to disk instead of squeezing the whole machine (systemd-oomd
    # kills the desktop session scope under sustained memory pressure). Override with env vars.
    con.execute(f"SET memory_limit='{os.environ.get('NMWATER_DUCKDB_MEMORY', '6GB')}'")
    con.execute(f"SET threads={int(os.environ.get('NMWATER_DUCKDB_THREADS', '4'))}")
    spill = dbp.parent / "duckdb_tmp"
    spill.mkdir(parents=True, exist_ok=True)
    con.execute(f"SET temp_directory='{spill.as_posix()}'")
    pq = settings.parquet_dir.as_posix()

    # Sites: union, HUC assignment (if WBD present), single table -----------------------
    sites = store.read_sites()
    if len(sites):
        # Sites stored before the coordinate repair was added (lat 0 and lon 0, lost minus signs) are repaired here as well, so no source has to be fetched again.
        sites, fixed = clean_site_coordinates(sites)
        if any(fixed.values()):
            log.info("catalog: site coordinates repaired %s", fixed)
        sites = assign_hucs(sites, settings.grids_dir)
        sites_path = settings.parquet_dir / "sites_all.parquet"
        sites.to_parquet(sites_path, index=False)
        con.execute(f"CREATE TABLE sites AS SELECT * FROM read_parquet('{sites_path.as_posix()}')")
        regions = assign_regions(sites, settings.grids_dir)
        if len(regions):
            rpath = settings.parquet_dir / "site_regions.parquet"
            regions.to_parquet(rpath, index=False)
            con.execute(f"CREATE TABLE site_regions AS SELECT * FROM read_parquet('{rpath.as_posix()}')")
        else:
            con.execute("CREATE TABLE site_regions (site_uid VARCHAR, region_type VARCHAR, "
                        "region_id VARCHAR, region_name VARCHAR)")
        links = build_links(sites, manual=CATALOG_DIR / "sites_manual.csv")
        links_path = settings.parquet_dir / "site_links.parquet"
        links.to_parquet(links_path, index=False)
        con.execute(f"CREATE TABLE site_links AS SELECT * FROM read_parquet('{links_path.as_posix()}')")
    else:
        con.execute("CREATE TABLE sites (site_uid VARCHAR, source VARCHAR, native_id VARCHAR, name VARCHAR)")
        con.execute("CREATE TABLE site_links (site_uid_a VARCHAR, site_uid_b VARCHAR, link_type VARCHAR)")

    # Observations view over hive partitions ------------------------------------------
    ts_glob = f"{pq}/timeseries/source=*/variable=*/year=*/*.parquet"
    has_ts = any((settings.parquet_dir / "timeseries").glob("source=*/variable=*/year=*/*.parquet"))
    if has_ts:
        con.execute(
            f"""CREATE VIEW observations AS
                SELECT site_uid, variable, datetime_utc, utc_offset_min, value, unit, interval, statistic,
                       qualifier, source_param, source_unit, ingest_run_id, depth_cm, source, year
                FROM read_parquet('{ts_glob}', hive_partitioning=true, union_by_name=true)"""
        )
        con.execute(
            """CREATE TABLE site_variables AS
               SELECT site_uid, source, variable, interval, statistic,
                      MIN(datetime_utc) AS first_datetime, MAX(datetime_utc) AS last_datetime,
                      COUNT(*) AS n_obs, ANY_VALUE(source_param) AS source_param, ANY_VALUE(unit) AS unit
               FROM observations GROUP BY ALL"""
        )
        con.execute(
            """CREATE TABLE coverage AS
               SELECT source, variable, year, COUNT(DISTINCT site_uid) AS n_sites, COUNT(*) AS n_obs
               FROM observations GROUP BY ALL ORDER BY source, variable, year"""
        )
    else:
        con.execute("CREATE TABLE site_variables (site_uid VARCHAR, variable VARCHAR, n_obs BIGINT)")
        con.execute("CREATE TABLE coverage (source VARCHAR, variable VARCHAR, year INTEGER, n_sites BIGINT, n_obs BIGINT)")

    # Misc groups: each parquet under parquet/<group>/source=*/... becomes a view ----------
    for group in ("wateruse", "waterquality", "reference", "forecasts"):
        gdir = settings.parquet_dir / group
        if gdir.exists() and any(gdir.rglob("*.parquet")):
            con.execute(
                f"""CREATE VIEW {group} AS SELECT * FROM read_parquet('{pq}/{group}/source=*/**/*.parquet',
                    hive_partitioning=true, union_by_name=true)"""
            )

    # Derived watershed precipitation (nmwater watershed-precip): a daily/monthly series per HUC8 and the
    # watersheds it covers. Derived from PRISM grids, not observations, so it has its own views.
    ws_pq = settings.parquet_dir / "derived" / "watersheds.parquet"
    wp_dir = settings.parquet_dir / "derived" / "watershed_precip"
    if ws_pq.exists() and any(wp_dir.rglob("*.parquet")):
        con.execute(f"CREATE TABLE watersheds AS SELECT * FROM read_parquet('{ws_pq.as_posix()}')")
        con.execute(f"""CREATE VIEW watershed_precip AS SELECT * EXCLUDE (year) FROM
                        read_parquet('{wp_dir.as_posix()}/year=*/*.parquet', hive_partitioning=true)""")

    # NHDPlus stream network: which reach a site sits on, and the network's own attributes.
    # Written by nmwater fetch nhdplus into the reference group under source=nhdplus; promoted
    # to first-class tables here (same treatment as site_regions and site_links) because they
    # are structural, not ad hoc reference data. Geometry for the reaches themselves stays in
    # data/grids/nhdplus/flowlines.gpkg for GIS tools; these tables are attributes only.
    reaches_pq = settings.parquet_dir / "reference" / "source=nhdplus" / "site_reaches.parquet"
    if reaches_pq.exists():
        con.execute(f"CREATE TABLE site_reaches AS SELECT * FROM read_parquet('{reaches_pq.as_posix()}')")
    else:
        con.execute("CREATE TABLE site_reaches (site_uid VARCHAR, comid BIGINT, gnis_name VARCHAR, "
                    "river_name VARCHAR, river_steps BIGINT, streamorde BIGINT, totdasqkm DOUBLE, huc8 VARCHAR, "
                    "snap_distance_m DOUBLE)")
    # How each river name was found: snapped reach's own name, first named reach downstream, or the
    # hand-curated catalog/site_rivers.csv (sites with no coordinates, e.g. BEMP and most IBWC gauges).
    con.execute("ALTER TABLE site_reaches ADD COLUMN river_method VARCHAR")
    con.execute("UPDATE site_reaches SET river_method = CASE WHEN river_name IS NULL THEN NULL "
                "WHEN river_steps = 0 THEN 'snap' ELSE 'downstream' END")
    manual = CATALOG_DIR / "site_rivers.csv"
    if manual.exists():
        con.execute(f"""INSERT INTO site_reaches (site_uid, river_name, river_method)
                        SELECT m.site_uid, m.river_name, 'manual'
                        FROM read_csv('{manual.as_posix()}', header=true, delim=',', quote='"', escape='"') m
                        WHERE m.site_uid NOT IN (SELECT site_uid FROM site_reaches)""")
    flow_pq = settings.parquet_dir / "reference" / "source=nhdplus" / "flowline_attributes.parquet"
    if flow_pq.exists():
        con.execute(f"CREATE TABLE flowlines AS SELECT * FROM read_parquet('{flow_pq.as_posix()}')")
        # reviewed corrections to NHDPlus river names (catalog/reach_name_fixes.csv, reach_fixes.py):
        # renamed or newly named reaches, and the sites on them, which are then on that river
        from .reach_fixes import resolve

        fx = resolve(str(settings.parquet_dir))
        con.register("reach_fix_df", fx)
        con.execute("CREATE TABLE reach_name_fixes AS SELECT * FROM reach_fix_df")
        con.unregister("reach_fix_df")
        if len(fx):
            con.execute("UPDATE flowlines f SET gnis_name = x.gnis_name, gnis_id = x.gnis_id "
                        "FROM reach_name_fixes x WHERE f.comid = x.comid")
            con.execute("UPDATE site_reaches r SET gnis_name = x.gnis_name, river_name = x.gnis_name, river_steps = 0, "
                        "river_method = 'snap' FROM reach_name_fixes x WHERE r.comid = x.comid")
            log.info("catalog: %d NHDPlus reaches renamed by catalog/reach_name_fixes.csv", len(fx))
    # River segments = the watershed (HUC8) each river site sits in. This is the segmentation to use
    # for "the Middle Rio Grande" style questions: filter river_name and river_method <> 'downstream'
    # (that keeps sites on the river itself), then group by huc8_name. Manual rows have no HUC8.
    if flow_pq.exists():
        con.execute("""CREATE VIEW river_segments AS
                       SELECT r.site_uid, s.source, s.site_type, s.state, r.river_name, r.river_method,
                              r.huc8, n.huc8_name, r.totdasqkm
                       FROM site_reaches r JOIN sites s USING (site_uid)
                       LEFT JOIN (SELECT DISTINCT huc8, huc8_name FROM flowlines) n ON n.huc8 = r.huc8""")
    wb_sites_pq = settings.parquet_dir / "reference" / "source=nhdplus" / "site_waterbodies.parquet"
    if wb_sites_pq.exists():
        con.execute(f"CREATE TABLE site_waterbodies AS SELECT * FROM read_parquet('{wb_sites_pq.as_posix()}')")
    else:
        con.execute("CREATE TABLE site_waterbodies (site_uid VARCHAR, comid BIGINT, gnis_name VARCHAR, "
                    "areasqkm DOUBLE, huc8 VARCHAR, match_type VARCHAR, distance_m DOUBLE)")
    wb_attr_pq = settings.parquet_dir / "reference" / "source=nhdplus" / "waterbody_attributes.parquet"
    if wb_attr_pq.exists():
        con.execute(f"CREATE TABLE waterbodies AS SELECT * FROM read_parquet('{wb_attr_pq.as_posix()}')")

    # The NWS flood categories of each gauge (nmwater fetch nwps): the stage and flow at which action, minor, moderate and major flooding start.
    fl_pq = settings.parquet_dir / "reference" / "source=nwps" / "flood_thresholds.parquet"
    if fl_pq.exists():
        con.execute(f"CREATE TABLE flood_thresholds AS SELECT * FROM read_parquet('{fl_pq.as_posix()}')")
    else:
        con.execute("CREATE TABLE flood_thresholds (site_uid VARCHAR, lid VARCHAR, stage_units VARCHAR, flow_units VARCHAR"
                    + "".join(f", {c}_{k} DOUBLE" for c in ("action", "minor", "moderate", "major") for k in ("stage", "flow")) + ", record_stage DOUBLE)")

    # Dam capacity (National Inventory of Dams), matched to a waterbody comid where possible so
    # it joins to reservoir_storage observations via site_waterbodies without name matching.
    cap_pq = settings.parquet_dir / "reference" / "source=nid" / "reservoir_capacity.parquet"
    if cap_pq.exists():
        con.execute(f"CREATE TABLE reservoir_capacity AS SELECT * FROM read_parquet('{cap_pq.as_posix()}')")
    else:
        con.execute("CREATE TABLE reservoir_capacity (nid_id VARCHAR, dam_name VARCHAR, state VARCHAR, "
                    "river VARCHAR, nid_storage_af DOUBLE, max_storage_af DOUBLE, normal_storage_af DOUBLE, "
                    "hazard_class VARCHAR, comid BIGINT, match_distance_m DOUBLE)")

    # Sediment-corrected area-capacity tables from Reclamation resurveys. Unlike
    # reservoir_capacity (NID design storage, never revised for sediment), each row here is a
    # measured storage-elevation pair from a bathymetric survey in a stated year, so a percent-
    # full figure computed against it is honest. Join on site_uid (usbr_rise:<location_id>), never the name.
    acap_pq = settings.parquet_dir / "reference" / "source=usbr_rise" / "reservoir_acap.parquet"
    if acap_pq.exists():
        # `site_uid` is the key to join on; files written before the source added it get it from the location id
        has_key = "site_uid" in {r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{acap_pq.as_posix()}')").fetchall()}
        extra = "" if has_key else ", 'usbr_rise:' || location_id AS site_uid"
        con.execute(f"CREATE TABLE reservoir_acap AS SELECT *{extra} FROM read_parquet('{acap_pq.as_posix()}')")
    else:
        con.execute("CREATE TABLE reservoir_acap (item_id BIGINT, location_id VARCHAR, site_uid VARCHAR, reservoir VARCHAR, "
                    "survey_year BIGINT, survey_label VARCHAR, elevation_ft DOUBLE, capacity_af DOUBLE, "
                    "area_acres DOUBLE, interp_c DOUBLE, interp_m DOUBLE, vertical_datum_note VARCHAR)")

    # Operator elevation-to-storage tables and named pool levels from the Corps' CWMS, covering
    # Corps dams and most other New Mexico reservoirs (Reclamation, NMISC and USGS tables are
    # mirrored there too). The current table per reservoir, and the pool definitions that make a
    # flood-control reservoir's storage interpretable. See docs/reports/reservoir-fill.md.
    for tbl in ("reservoir_ratings", "reservoir_levels"):
        pq = settings.parquet_dir / "reference" / "source=usace_cwms" / f"{tbl}.parquet"
        if pq.exists():
            con.execute(f"CREATE TABLE {tbl} AS SELECT * FROM read_parquet('{pq.as_posix()}')")

    # Catalog tables --------------------------------------------------------------------
    con.register("_vars", reg.to_frame())
    con.execute("CREATE TABLE variables AS SELECT * FROM _vars")
    if has_ts:
        create_qc_views(con)
    con.register("_xw", xw.to_frame())
    con.execute("CREATE TABLE crosswalk AS SELECT * FROM _xw")
    rows = []
    for src_yaml in [CATALOG_DIR / "sources.yaml", *sorted((CATALOG_DIR / "sources.d").glob("*.yaml"))]:
        if not src_yaml.exists():
            continue
        with src_yaml.open() as f:
            sd = yaml.safe_load(f) or {}
        for name, d in (sd.get("sources") or {}).items():
            rows.append({"source": name, **{k: (v if isinstance(v, str) else yaml.safe_dump(v)) for k, v in d.items()}})
    if rows:
        con.register("_src", pd.DataFrame(rows))
        con.execute("CREATE TABLE sources AS SELECT * FROM _src")
    links = CATALOG_DIR / "sites_manual.csv"
    if links.exists():
        # the dialect is stated, not sniffed: a file that mixes line endings (generated rows appended with CRLF to a hand-written LF file) made the sniffer fail and the nightly build with it
        con.execute(f"""CREATE TABLE site_links_manual AS SELECT * FROM read_csv('{links.as_posix()}', header = true, delim = ',', quote = '"', escape = '"',
                       columns = {{'site_uid_a': 'VARCHAR', 'site_uid_b': 'VARCHAR', 'link_type': 'VARCHAR', 'evidence': 'VARCHAR'}})""")

    # Data dictionary export -------------------------------------------------------------
    DOCS_DIR.mkdir(exist_ok=True)
    REPORTS_DIR.mkdir(exist_ok=True)         # the CSV tables are generated reports; the readable data_dictionary.md stays in docs/
    reg.to_frame().to_csv(REPORTS_DIR / "data_dictionary_variables.csv", index=False)
    xw.to_frame().to_csv(REPORTS_DIR / "data_dictionary_crosswalk.csv", index=False)
    _write_dictionary_md(reg, xw, con, has_ts)
    warn_orphan_sites(con)
    con.close()
    return dbp


def _write_dictionary_md(reg: VariableRegistry, xw: Crosswalk, con: duckdb.DuckDBPyConnection, has_ts: bool) -> None:
    lines = ["# Data dictionary", "", "Generated by `nmwater catalog build`.", "", "## Canonical variables", ""]
    lines.append("| variable | label | unit | kind | medium | definition |")
    lines.append("|---|---|---|---|---|---|")
    for v in reg.vars.values():
        lines.append(f"| `{v.name}` | {v.label} | {v.unit} | {v.kind} | {v.medium} | {v.definition} |")
    lines += ["", "## Crosswalk (source field -> canonical variable)", ""]
    lines.append("| source | source_param | source_name | source_unit | variable | factor | equivalence | caveat |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for e in xw.entries.values():
        lines.append(
            f"| {e.source} | `{e.source_param}` | {e.source_name} | {e.source_unit} | `{e.variable}` | {e.factor} | {e.equivalence} | {e.caveat} |"
        )
    if has_ts:
        lines += ["", "## Coverage", ""]
        df = con.execute(
            "SELECT source, variable, MIN(year) AS first_year, MAX(year) AS last_year, SUM(n_obs) AS n_obs, MAX(n_sites) AS max_sites FROM coverage GROUP BY ALL ORDER BY source, variable"
        ).fetchdf()
        lines.append("| source | variable | first_year | last_year | n_obs | max_sites |")
        lines.append("|---|---|---|---|---|---|")
        for r in df.itertuples(index=False):
            lines.append(f"| {r.source} | `{r.variable}` | {r.first_year} | {r.last_year} | {int(r.n_obs):,} | {r.max_sites} |")
    (DOCS_DIR / "data_dictionary.md").write_text("\n".join(lines) + "\n")
