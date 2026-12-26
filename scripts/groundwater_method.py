"""Write docs/reports/groundwater-method.md: how the groundwater figures are made, and the checks on them (reads the catalog; nothing is fetched)."""

from __future__ import annotations

from datetime import date

import duckdb
import pandas as pd

from nmwater.core.config import PROJECT_ROOT, Settings
from nmwater.derived import groundwater as gw

OUT = PROJECT_ROOT / "docs" / "reports" / "groundwater-method.md"
BIG_FT = 50


def table(df: pd.DataFrame) -> str:
    cells = lambda r: "| " + " | ".join("–" if pd.isna(v) else str(v) for v in r) + " |"
    return "\n".join([cells(df.columns), "|" + " --- |" * len(df.columns), *(cells(r) for r in df.itertuples(index=False))])


def main() -> None:
    s = Settings.load()
    con = duckdb.connect(str(s.duckdb_path), read_only=True)
    con.execute("SET TimeZone = 'UTC'")
    winter = gw.last_winter(date.today())
    readings, sites, basins = gw.read(con, s.parquet_dir, winter - max(gw.BACK))
    skip = gw.excluded()
    values = gw.winter_values(readings, skip)
    basin_of = gw.assign_basins(sites, basins)
    name = sites.set_index("site_uid")["name"]

    out = [f"# Groundwater: method and checks\n\nWritten by `scripts/groundwater_method.py` on {date.today()}. Method: `nmwater/derived/groundwater.py`.\n",
           f"A winter is November to March, named by the year it ends. The newest one used is **{winter}**. Each well is compared with itself; a basin's figure is the median of its wells' "
           f"changes and needs {gw.MIN_WELLS} wells. Positive is deeper. Within {gw.STEADY_FT:g} ft is \"about the same\". Sources: {', '.join(gw.SOURCES)}.\n"]
    for back in gw.BACK:
        t = gw.by_basin(values, basin_of, winter, back).sort_values("wells", ascending=False)
        c = gw.changes(values, winter, back)
        out.append(f"## {back} winter{'s' if back > 1 else ''} earlier\n\n{len(c)} wells in {len(t)} basins; {int((t.wells >= gw.MIN_WELLS).sum())} basins have a figure.\n\n{table(t)}\n")

    pumping = readings[readings["qualifier"].fillna("").str.contains(gw.NOT_STATIC)]
    out.append(f"## Left out\n\n- {len(skip)} pumping wells (`catalog/groundwater_excluded_wells.yaml`).\n"
               f"- {len(pumping)} readings from {pumping.site_uid.nunique()} wells flagged as pumping or fouled.\n")

    c = gw.changes(values, winter, 1)
    big = c[c.abs() > BIG_FT].sort_values()
    rows = pd.DataFrame({"well": big.index, "name": name.reindex(big.index).values, "basin": basin_of.reindex(big.index).values, "change_ft": big.round(1).values})
    out.append(f"## Changes over {BIG_FT} ft in one winter\n\n{len(rows)} wells. They stay in (a median barely moves) and each shows on its basin page.\n\n{table(rows) if len(rows) else 'None.'}\n")

    flowing = values[(values.winter == winter) & (values.depth_ft < 0)]
    out.append(f"## Flowing wells\n\n{len(flowing)} wells have water above the land surface in winter {winter} (a negative depth). They compare like any other.\n")

    held = sites[sites.site_uid.isin(values.site_uid)].dropna(subset=["lat", "lon"])
    a, b = held[held.source == "isc_sevenrivers"], held[held.source == "usgs"]
    near = a.merge(b, how="cross", suffixes=("_isc", "_usgs"))
    near = near[((near.lat_isc - near.lat_usgs).abs() < 0.0005) & ((near.lon_isc - near.lon_usgs).abs() < 0.0006)]
    wv = values[values.winter == winter].set_index("site_uid").depth_ft
    pairs = pd.DataFrame({"isc": near.site_uid_isc, "usgs": near.site_uid_usgs, "isc_ft": wv.reindex(near.site_uid_isc).values.round(1),
                          "usgs_ft": wv.reindex(near.site_uid_usgs).values.round(1)})
    out.append(f"## Wells that may be held twice\n\nSeven Rivers and USGS points within about 50 m. Both are kept unless shown to be the same well.\n\n{table(pairs) if len(pairs) else 'None.'}\n")

    # does the answer depend on which months were read? Compare only months read in both winters.
    d = readings[~readings.site_uid.isin(skip)].assign(time=lambda x: pd.to_datetime(x["time"], utc=True))
    d = d[d.time.dt.month.isin(gw.WINTER_MONTHS) & ~d.qualifier.fillna("").str.contains(gw.NOT_STATIC)]
    d = d.assign(winter=d.time.dt.year + (d.time.dt.month >= 11).astype(int), month=d.time.dt.month)
    m = d.groupby(["site_uid", "month", "winter"]).value.median().unstack()
    checks = []
    for back in gw.BACK:
        matched = (m[winter] - m[winter - back]).dropna().groupby(level="site_uid").median()
        plain = gw.changes(values, winter, back)
        both = plain.index.intersection(matched.index)
        for basin, ix in both.to_series().groupby(basin_of.reindex(both)):
            if len(ix) >= gw.MIN_WELLS:
                p, q = plain[ix.index].median(), matched[ix.index].median()
                if abs(p - q) > gw.STEADY_FT:
                    checks.append({"basin": basin, "winters": back, "wells": len(ix), "whole_winter_ft": round(p, 1), "same_months_ft": round(q, 1)})
    out.append("## Does the month of reading matter?\n\nBasins where comparing only months read in both winters moves the figure by more than "
               f"{gw.STEADY_FT:g} ft.\n\n{table(pd.DataFrame(checks)) if checks else 'None.'}\n")
    OUT.write_text("\n".join(out))
    print(OUT)


if __name__ == "__main__":
    main()
