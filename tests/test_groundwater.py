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


def test_the_rio_grande_basin_is_divided_and_nothing_of_it_is_lost():
    from shapely import wkt

    def square(x0, y0, x1, y1):
        return f"POLYGON(({x0} {y0},{x1} {y0},{x1} {y1},{x0} {y1},{x0} {y0}))"
    basins = pd.DataFrame({"Basin": ["Rio Grande", "Mimbres"], "geometry_wkt": [square(-107, 33, -106, 36), square(-108, 32, -107, 33)]})
    huc8 = pd.DataFrame({"huc8": ["13020201", "13020203"], "geometry_wkt": [square(-107, 35, -106, 35.9), square(-107, 33.5, -106, 35)]})
    out = gw.divide(basins, huc8)
    assert "Rio Grande" not in set(out.Basin) and "Mimbres" in set(out.Basin)
    parts = {r.Basin: wkt.loads(r.geometry_wkt) for r in out.itertuples() if r.Basin.startswith("Rio Grande:")}
    assert abs(sum(g.area for g in parts.values()) - 3.0) < 1e-6
    sites = pd.DataFrame({"site_uid": ["abq", "socorro"], "lat": [34.8, 34.0], "lon": [-106.5, -106.5]})
    assert gw.assign_basins(sites, out).to_dict() == {"abq": "Rio Grande: Albuquerque and Belen", "socorro": "Rio Grande: Socorro"}


def test_the_bundle_section_conforms_and_hides_the_winter_under_way(tmp_path, monkeypatch):
    import json

    from nmwater.site import groundwater as site
    from nmwater.site.schema import groundwater_problems

    square = "POLYGON((-108 32,-107 32,-107 33,-108 33,-108 32))"
    sites = pd.DataFrame({"site_uid": [f"usgs:{i}" for i in range(5)], "source": "usgs", "name": [f"w{i}" for i in range(5)], "lat": 32.5, "lon": -107.5,
                          "well_depth_m": None, "aquifer": None})
    rows = [(f"usgs:{i}", t, 50 + i + up, None) for i in range(5) for t, up in (("2025-01-05", 0), ("2026-01-05", 2), ("2026-12-05", 99))]
    basins = pd.DataFrame({"Basin": ["Mimbres"], "geometry_wkt": [square]})
    monkeypatch.setattr(gw, "read", lambda con, d, since: (_r(rows), sites, basins))
    block = site.export_groundwater(None, tmp_path, tmp_path, "2026-12-27T00:00:00Z", today=date(2026, 12, 27))
    assert block["winter"] == 2026 and block["wells"] == 5
    assert groundwater_problems(tmp_path, {"groundwater": block}) == []
    d = json.loads((tmp_path / "groundwater" / "mimbres" / "groundwater.json").read_text())
    assert d["changes"]["1"]["median_ft"] == 2.0 and all(w["winters"][-1][0] == 2026 for w in d["wells"])
