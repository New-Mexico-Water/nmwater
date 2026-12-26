from datetime import date

import pandas as pd

from nmwater.derived import groundwater as gw


def _r(rows):
    return pd.DataFrame(rows, columns=["site_uid", "time", "value", "qualifier"])


def test_the_last_winter_is_the_last_one_that_is_over():
    assert gw.last_winter(date(2026, 12, 26)) == 2026
    assert gw.last_winter(date(2027, 3, 31)) == 2026
    assert gw.last_winter(date(2027, 4, 1)) == 2027


def test_a_winter_runs_from_november_to_march_and_summer_is_not_counted():
    v = gw.winter_values(_r([("a", "2025-11-02", 10, None), ("a", "2026-03-30", 14, None), ("a", "2026-07-01", 90, None)]))
    assert list(v.winter) == [2026] and v.depth_ft[0] == 12 and v.n[0] == 2


def test_pumping_readings_and_listed_wells_are_left_out():
    d = _r([("a", "2026-01-02", 10, "Approved|Static|S"), ("a", "2026-01-03", 300, "Approved|Above,Pumping|V"), ("p", "2026-01-02", 200, None)])
    v = gw.winter_values(d, skip={"p"})
    assert list(v.site_uid) == ["a"] and v.depth_ft[0] == 10


def test_change_needs_both_winters_and_a_median_needs_five_wells():
    rows = [(f"w{i}", "2025-01-10", 50, None) for i in range(5)] + [(f"w{i}", "2026-01-10", 50 + i, None) for i in range(5)] + [("new", "2026-01-10", 9, None)]
    c = gw.changes(gw.winter_values(_r(rows)), 2026, 1)
    assert "new" not in c.index
    assert gw.summary(c) == {"wells": 5, "median_ft": 2.0, "deeper": 3, "shallower": 0, "steady": 2}
    assert gw.summary(c.iloc[:4])["median_ft"] is None


def test_a_flowing_well_has_a_negative_depth_and_still_compares():
    v = gw.winter_values(_r([("f", "2025-01-10", -5, None), ("f", "2026-01-10", -2, None)]))
    assert gw.changes(v, 2026, 1)["f"] == 3


def test_wells_are_placed_in_the_basin_they_stand_in():
    basins = pd.DataFrame({"Basin": ["West"], "geometry_wkt": ["POLYGON((-108 32,-107 32,-107 33,-108 33,-108 32))"]})
    sites = pd.DataFrame({"site_uid": ["in", "out"], "lat": [32.5, 35.0], "lon": [-107.5, -107.5]})
    assert gw.assign_basins(sites, basins).to_dict() == {"in": "West"}


def test_drilling_records_are_never_read():
    assert "ose_arcgis" not in gw.SOURCES
