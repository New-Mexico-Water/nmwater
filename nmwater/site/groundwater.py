"""The groundwater part of the site data bundle (schema_version 2; schemas in docs/site-data/v2/).

groundwater/
  index.json                  every basin with its change since 1 and 10 winters earlier, the statewide counts, the towns in each basin and what is missing
  basins.geojson              the basins as drawn (the State Engineer's declared basins, the Rio Grande one divided into reaches)
  wells.csv                   every well read in the last winter
  <basin>/groundwater.json    one basin: its figures, its notes, and its wells with their winters

Figures come from nmwater/derived/groundwater.py; the standing text from catalog/groundwater_notes.yaml.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date
from pathlib import Path

import pandas as pd
import yaml
from shapely import wkt
from shapely.geometry import Point
from shapely.strtree import STRtree

from ..derived import groundwater as gw
from . import SCHEMA_VERSION, geo
from .river import clean

NOTES_FILE = Path(__file__).resolve().parents[2] / "catalog" / "groundwater_notes.yaml"
PLACES_FILE = Path("reference") / "source=tiger" / "place.parquet"
HISTORY_FROM = 2000
METHOD = ("Each well is compared with itself, winter (November to March) against winter; a basin's figure is the median of its wells' changes in depth to water and needs "
          f"{gw.MIN_WELLS} wells. Readings taken while pumping, and pumping wells, are left out.")
BOUNDARIES = ("Basins are the State Engineer's declared groundwater basins: legal boundaries, not the edges of aquifers. The Rio Grande basin is divided here into its valley "
              "reaches, by watershed.")
SOURCES = [{"name": "U.S. Geological Survey", "url": "https://waterdata.usgs.gov/"},
           {"name": "New Mexico Interstate Stream Commission, Seven Rivers monitoring network", "url": "https://nmisc-wf.gladata.com/"},
           {"name": "New Mexico Office of the State Engineer (basin boundaries)", "url": "https://geospatialdata-ose.opendata.arcgis.com/"}]


def slug(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(clean(data), separators=(",", ":"), ensure_ascii=False, allow_nan=False), encoding="utf-8")


def _towns(parquet_dir: Path, shapes: list, slugs: list[str]) -> list[dict]:
    path = parquet_dir / PLACES_FILE
    if not path.exists():
        return []
    pl = pd.read_parquet(path)
    pl = pl[pl["STATEFP"] == "35"]
    tree, out = STRtree(shapes), []
    for r in pl.itertuples():
        hit = tree.query(Point(float(r.INTPTLON), float(r.INTPTLAT)), predicate="within")
        if len(hit):
            out.append({"name": r.NAME, "basin": slugs[int(min(hit))]})
    return sorted(out, key=lambda t: (t["name"], t["basin"]))


def export_groundwater(con, out: Path, parquet_dir: Path, generated: str, csv: bool = True, today: date | None = None) -> dict | None:
    """Write out/groundwater/ and return its manifest block; None when there are no readings to show."""
    winter = gw.last_winter(today or date.today())
    readings, sites, basins = gw.read(con, parquet_dir, HISTORY_FROM)
    values = gw.winter_values(readings, gw.excluded())
    values = values[values["winter"] <= winter]                      # the winter now under way is not shown
    now = values[values["winter"] == winter].set_index("site_uid")
    if now.empty:
        return None
    basin_of = gw.assign_basins(sites, basins)
    notes = yaml.safe_load(NOTES_FILE.read_text())
    info = sites.set_index("site_uid")
    change = {b: gw.changes(values, winter, b) for b in gw.BACK}
    by_well = dict(tuple(values.groupby("site_uid")))

    basins = basins.sort_values("Basin").reset_index(drop=True)
    shapes = [wkt.loads(g) for g in basins["geometry_wkt"]]
    slugs = [slug(n) for n in basins["Basin"]]
    base = out / "groundwater"
    base.mkdir(parents=True)

    index_basins, features, rows = [], [], []
    for name, sl, shape in zip(basins["Basin"], slugs, shapes):
        ids = [u for u in now.index if basin_of.get(u) == name]
        changes = {str(b): gw.summary(c[c.index.isin(ids)]) for b, c in change.items()}
        wells = []
        for u in ids:
            i, hist = info.loc[u], by_well[u]
            native = u.split(":", 1)[1]
            well = {"id": u, "name": i["name"] or native, "source": i["source"], "lat": i["lat"], "lon": i["lon"], "depth_ft": round(now.at[u, "depth_ft"], 2),
                    "read": now.at[u, "last"], "change_ft": {str(b): (round(c[u], 2) if u in c.index else None) for b, c in change.items()},
                    "url": f"https://waterdata.usgs.gov/monitoring-location/USGS-{native}/" if i["source"] == "usgs" else None,
                    "winters": [[int(w), round(d, 2)] for w, d in zip(hist["winter"], hist["depth_ft"])]}
            wells.append(well)
            rows.append({"basin": name, **{k: well[k] for k in ("id", "name", "source", "lat", "lon", "depth_ft")}, "read": str(well["read"].date()),
                         **{f"change_ft_{b}_winters": well["change_ft"][b] for b in well["change_ft"]}})
        said = list(notes["basins"].get(sl, []))
        lost = [m for m in notes["missing"] if sl in m["basins"]]
        if lost:
            said.append("Missing, because their data feed stopped: " + ", ".join(f"{m['agency']} (newest reading {m['newest']})" for m in lost) + ".")
        if any(w["source"] == "isc_sevenrivers" for w in wells):
            said.append(notes["seven_rivers"])
        (base / sl).mkdir()
        _write(base / sl / "groundwater.json", {"schema_version": SCHEMA_VERSION, "slug": sl, "name": name, "winter": winter, "changes": changes, "notes": said,
                                                "wells": sorted(wells, key=lambda w: (w["name"], w["id"]))})
        index_basins.append({"slug": sl, "name": name, "read": len(ids), "changes": changes})
        features.append(geo.feature(shape, slug=sl, name=name))

    placed = now.index[now.index.isin(basin_of.index)]
    files = {"index": "index.json", "basins": "basins.geojson", "csv": []}
    if csv:
        pd.DataFrame(rows).sort_values(["basin", "id"]).to_csv(base / "wells.csv", index=False)
        files["csv"] = ["wells.csv"]
    _write(base / "basins.geojson", {"type": "FeatureCollection", "features": features})
    _write(base / "index.json", {"schema_version": SCHEMA_VERSION, "generated": generated, "winter": winter, "back": list(gw.BACK), "min_wells": gw.MIN_WELLS,
                                 "steady_ft": gw.STEADY_FT, "totals": {str(b): gw.summary(c[c.index.isin(placed)]) for b, c in change.items()},
                                 "beta": notes.get("beta"), "notes": {"method": METHOD, "boundaries": BOUNDARIES}, "sources": SOURCES,
                                 "missing": [{"agency": m["agency"], "newest": m["newest"]} for m in notes["missing"]],
                                 "towns": _towns(parquet_dir, shapes, slugs), "basins": index_basins, "files": files})
    return {"path": "groundwater/", "basins": len(index_basins), "wells": len(rows), "winter": winter, "files": files}
