"""How the water level in New Mexico's monitored wells has changed from one winter to another, by the State Engineer's declared groundwater basins.

Most wells are read once a year, in winter, so the unit of comparison is a winter (November to March, named by the year it ends) and each well is compared only with itself.
A well's winter value is the median of its depth-to-water readings that winter. A basin's figure is the median of its wells' changes, and is given only for MIN_WELLS wells or more.
A positive change is deeper water. There is no statewide level: wells differ in aquifer, depth and land surface.

Left out: readings flagged as taken while pumping or with a foreign substance on the water (USGS), and the pumping wells listed in catalog/groundwater_excluded_wells.yaml.
`ose_arcgis` depths are one drilling record per well and are never read. Basin boundaries are administrative, not the edges of aquifers.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pandas as pd
import yaml
from shapely import wkt
from shapely.geometry import Point
from shapely.strtree import STRtree

SOURCES = ("usgs", "isc_sevenrivers")
WINTER_MONTHS = (11, 12, 1, 2, 3)
BACK = (1, 10)                                  # winters earlier that the last winter is compared with
MIN_WELLS = 5
STEADY_FT = 1.0                                 # a change no bigger than this is "about the same"
NOT_STATIC = re.compile(r"pumping|recently pumped|foreignsubstance|obstruct", re.I)
EXCLUDED_FILE = Path(__file__).resolve().parents[2] / "catalog" / "groundwater_excluded_wells.yaml"
BASINS_FILE = Path("reference") / "source=ose_arcgis" / "declared_groundwater_basins.parquet"


def last_winter(today: date) -> int:
    """The newest winter that is over (the year it ended in): a half-measured winter is never the headline."""
    return today.year if today.month >= 4 else today.year - 1


def excluded(path: Path = EXCLUDED_FILE) -> set[str]:
    return {w["site_uid"] for w in (yaml.safe_load(path.read_text()) or {}).get("wells", [])}


def winter_values(readings: pd.DataFrame, skip: set[str] = frozenset()) -> pd.DataFrame:
    """One row per well and winter (site_uid, winter, depth_ft, n, first, last) from readings (site_uid, time, value, qualifier)."""
    d = readings[~readings["site_uid"].isin(skip) & ~readings["qualifier"].fillna("").str.contains(NOT_STATIC)]
    t = pd.to_datetime(d["time"], utc=True)
    d = d.assign(time=t, winter=t.dt.year + (t.dt.month >= 11).astype(int))[t.dt.month.isin(WINTER_MONTHS)]
    return d.groupby(["site_uid", "winter"], as_index=False).agg(depth_ft=("value", "median"), n=("value", "size"), first=("time", "min"), last=("time", "max"))


def changes(values: pd.DataFrame, winter: int, back: int) -> pd.Series:
    """Change in depth (ft, positive = deeper) from `winter - back` to `winter`, for the wells read in both."""
    now = values[values["winter"] == winter].set_index("site_uid")["depth_ft"]
    then = values[values["winter"] == winter - back].set_index("site_uid")["depth_ft"]
    return (now - then).dropna()


def summary(change: pd.Series) -> dict:
    """The figures for one group of wells. The median is None below MIN_WELLS; the counts are always given."""
    return {"wells": int(change.size),
            "median_ft": round(float(change.median()), 2) if change.size >= MIN_WELLS else None,
            "deeper": int((change > STEADY_FT).sum()),
            "shallower": int((change < -STEADY_FT).sum()),
            "steady": int((change.abs() <= STEADY_FT).sum())}


def assign_basins(sites: pd.DataFrame, basins: pd.DataFrame) -> pd.Series:
    """The declared basin each site (site_uid, lat, lon) is in; sites outside every basin are left out."""
    shapes = [wkt.loads(g) for g in basins["geometry_wkt"]]
    tree = STRtree(shapes)
    out = {}
    for s in sites.dropna(subset=["lat", "lon"]).itertuples():
        hit = tree.query(Point(s.lon, s.lat), predicate="within")
        if len(hit):
            out[s.site_uid] = basins["Basin"].iloc[int(min(hit))]
    return pd.Series(out, dtype=object)


def by_basin(values: pd.DataFrame, basin_of: pd.Series, winter: int, back: int) -> pd.DataFrame:
    """One row per basin with a well read in both winters."""
    c = changes(values, winter, back)
    g = c.groupby(basin_of.reindex(c.index))
    return pd.DataFrame([{"basin": b, **summary(x)} for b, x in g], columns=["basin", "wells", "median_ft", "deeper", "shallower", "steady"])


def read(con, parquet_dir: Path, since_winter: int) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """(readings from November of `since_winter - 1`, New Mexico sites, declared basins)."""
    marks = ",".join("?" * len(SOURCES))
    readings = con.execute(f'SELECT o.site_uid, o.datetime_utc AS "time", o.value, o.qualifier FROM observations_clean o WHERE o.variable = \'gw_depth_to_water\' '
                           f"AND o.source IN ({marks}) AND o.datetime_utc >= ?", [*SOURCES, f"{since_winter - 1}-11-01"]).df()
    sites = con.execute(f"SELECT site_uid, source, name, lat, lon, well_depth_m, aquifer FROM sites WHERE source IN ({marks}) AND coalesce(state, 'NM') = 'NM'", list(SOURCES)).df()
    basins = con.execute("SELECT Basin, geometry_wkt FROM read_parquet(?)", [str(parquet_dir / BASINS_FILE)]).df()
    return readings[readings["site_uid"].isin(sites["site_uid"])], sites, basins
