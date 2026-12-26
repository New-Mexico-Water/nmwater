import pandas as pd

from nmwater.derived import flooding as fl

TH = {"stage_units": "ft", "flow_units": "cfs", "action_stage": 7.0, "action_flow": 8535.0, "minor_stage": 8.5, "minor_flow": 14400.0,
      "moderate_stage": 10.0, "moderate_flow": 21500.0, "major_stage": 12.0, "major_flow": 35000.0}


def readings(stages, flows=None):
    t = pd.date_range("2026-10-22 12:00", periods=len(stages), freq="15min", tz="UTC")
    return pd.DataFrame({"time": t, "stage": stages, "flow": flows if flows is not None else [None] * len(stages)})


def test_the_highest_category_held_for_two_readings_is_reached():
    r = fl.assess(readings([6.0, 8.0, 10.2, 12.5, 14.07, 13.0, 6.0]), TH)
    assert r["reached"] == "major" and r["peak_stage"] == 14.07 and r["current"] is None


def test_a_single_spike_is_not_a_flood():
    r = fl.assess(readings([6.0, 6.1, 15.0, 6.0, 6.1]), TH)
    assert r["reached"] is None


def test_current_is_the_category_still_held_at_the_last_readings():
    r = fl.assess(readings([6.0, 9.0, 9.2, 9.3]), TH)
    assert r["reached"] == "minor" and r["current"] == "minor"


def test_action_stage_is_a_category_but_not_flooding():
    r = fl.assess(readings([7.5, 7.6, 7.4]), TH)
    assert r["reached"] == "action" and "action" not in fl.FLOODING


def test_a_gauge_with_only_flow_levels_is_judged_on_flow_in_cfs():
    th = {"flow_units": "kcfs", "minor_flow": 5.0, "major_flow": 20.0}
    r = fl.assess(readings([None] * 3, [4000.0, 6000.0, 6500.0]), th)
    assert r["reached"] == "minor" and r["peak_flow"] == 6500.0


def test_no_readings_or_no_levels_gives_nothing():
    assert fl.assess(readings([]), TH) is None
    assert fl.assess(readings([9.0, 9.0]), {"stage_units": "ft"}) is None


def _frames(stages_by_gauge):
    th, obs = [], []
    for uid, stages in stages_by_gauge.items():
        th.append({"site_uid": uid, "lid": uid.split(":")[1], **TH})
        r = readings(stages)
        r["site_uid"] = uid
        obs.append(r)
    return pd.DataFrame(th), pd.concat(obs, ignore_index=True)


def test_summary_lists_only_flooding_worst_first_and_counts_every_gauge_checked():
    th, obs = _frames({"nwps:A": [6.0, 6.1, 6.0, 6.0], "nwps:B": [6.0, 9.0, 9.1, 9.2], "nwps:C": [6.0, 13.0, 13.2, 6.0], "nwps:D": [7.6, 7.7, 7.6, 7.6]})
    names = {"nwps:B": {"name": "B river", "state": "NM", "river": "B", "usgs": "1", "gnis_id": "00123", "lat": 36.5, "lon": -108.1}}
    now = obs["time"].max() + pd.Timedelta(minutes=30)
    s = fl.summarise(th, obs, names, now)
    assert s["checked"] == 4
    assert [g["key"] for g in s["gauges"]] == ["nwps:C", "nwps:B"]
    c, b = s["gauges"]
    assert (c["category"], c["current"]) == ("major", None)
    assert (b["category"], b["current"], b["river"], b["state"], b["last_stage_ft"]) == ("minor", "minor", "B", "NM", 9.2)
    assert (b["gnis_id"], b["lat"], b["lon"]) == ("00123", 36.5, -108.1)
    assert (c["gnis_id"], c["lat"], c["lon"]) == (None, None, None)          # a gauge with no entry in `names` still gets the keys


def test_a_gauge_that_stopped_reporting_is_not_said_to_be_in_flood_now():
    th, obs = _frames({"nwps:B": [6.0, 9.0, 9.1, 9.2]})
    s = fl.summarise(th, obs, {}, obs["time"].max() + pd.Timedelta(hours=30))
    assert s["gauges"][0]["category"] == "minor" and s["gauges"][0]["current"] is None


def test_a_river_that_fell_back_to_action_stage_is_no_longer_in_flood():
    th, obs = _frames({"nwps:B": [6.0, 9.0, 9.1, 7.4, 7.5]})
    s = fl.summarise(th, obs, {}, obs["time"].max())
    assert s["gauges"][0]["category"] == "minor" and s["gauges"][0]["current"] is None


def test_only_the_last_three_days_of_readings_are_read():
    import duckdb

    assert fl.WINDOW_DAYS == 3
    con = duckdb.connect()
    con.execute("CREATE TABLE flood_thresholds AS SELECT 'nwps:A' AS site_uid, 'A' AS lid")
    con.execute("CREATE TABLE observations_clean (site_uid VARCHAR, source VARCHAR, datetime_utc TIMESTAMPTZ, variable VARCHAR, value DOUBLE)")
    now = pd.Timestamp("2026-10-25 12:00", tz="UTC")
    for hours in (80, 71, 70, 2):               # 80 h ago is outside the window, 71 h ago is inside
        con.execute("INSERT INTO observations_clean VALUES ('nwps:A', 'nwps', ?, 'stage', 9.0)", [(now - pd.Timedelta(hours=hours)).to_pydatetime()])
    th, obs = fl.read(con, now)
    assert len(th) == 1 and len(obs) == 3


def test_a_gauge_on_the_disabled_list_is_not_checked_and_cannot_start_the_band(tmp_path, monkeypatch):
    """catalog/flood_gauges_disabled.yaml: a gauge known to read wrong is left out of the checked gauges altogether, so nothing it says reaches the home page."""
    import duckdb

    f = tmp_path / "off.yaml"
    f.write_text("gauges:\n  - {nwps_id: 'nwps:BAD', name: Bad, since: 2026-11-21, review: 2026-12-05, reason: stuck high}\n")
    assert fl.disabled(f) == {"nwps:BAD"} and fl.disabled(tmp_path / "none.yaml") == set()
    monkeypatch.setattr(fl, "DISABLED_FILE", f)
    con = duckdb.connect()
    con.execute("CREATE TABLE flood_thresholds (site_uid VARCHAR, lid VARCHAR)")
    con.execute("INSERT INTO flood_thresholds VALUES ('nwps:BAD', 'BAD'), ('nwps:OK', 'OK')")
    con.execute("CREATE TABLE observations_clean (site_uid VARCHAR, source VARCHAR, variable VARCHAR, datetime_utc TIMESTAMPTZ, value DOUBLE)")
    con.execute("INSERT INTO observations_clean VALUES ('nwps:BAD', 'nwps', 'stage', '2026-11-21 10:00:00+00', 9.0), ('nwps:OK', 'nwps', 'stage', '2026-11-21 10:00:00+00', 2.0)")
    th, obs = fl.read(con, pd.Timestamp("2026-11-21 12:00:00", tz="UTC"))
    assert list(th["site_uid"]) == ["nwps:OK"]
    assert set(obs["site_uid"]) <= {"nwps:OK", "nwps:BAD"}


def _series(stages, start="2026-12-24 04:00", step="15min"):
    return pd.DataFrame({"time": pd.date_range(start, periods=len(stages), freq=step, tz="UTC"), "stage": stages, "flow": [None] * len(stages)})


ANIMAS = {"lid": "ARFN5", "stage_units": "ft", "minor_stage": 10.0, "moderate_stage": 12.0, "major_stage": 14.0, "record_stage": 16.5}


def test_a_sensor_spike_far_above_the_record_is_not_a_flood():
    """23 December 2026, Animas at Farmington: 4.08 ft, then 33 ft fifteen minutes later, then back."""
    d = _series([4.08, 4.08, 32.83, 33.83, 33.85, 19.13, 9.79, 4.25])
    assert list(fl.implausible(d, 16.5)) == [False, False, True, True, True, True, False, False]
    assert fl.assess(d, ANIMAS)["reached"] is None


def test_a_slow_ramp_that_ends_in_a_cliff_is_a_fault_and_so_is_a_spike_still_going_on():
    ramp = _series([8.3, 10.0, 12.0, 15.0, 18.0, 21.0, 24.0, 27.7, 8.3, 8.3])          # San Juan at Shiprock, 17 December 2026
    assert fl.implausible(ramp, 14.5).sum() == 5
    going = _series([4.0, 4.0, 33.0, 33.1])                                             # no way down yet: the jump up is enough
    assert list(fl.implausible(going, 16.5)) == [False, False, True, True]


def test_real_floods_above_the_record_are_kept_and_nothing_is_checked_without_a_record():
    flash = _series([2.15, 5.85, 7.62, 8.07, 9.27, 8.8, 7.0, 6.0])                      # Galisteo Creek, 24 October 2026: fast, but a river can do it
    assert not fl.implausible(flash, 6.37).any()
    slow = _series([9.0, 12.0, 15.0, 17.0, 18.0, 17.0, 14.0])
    assert not fl.implausible(slow, 16.5).any() and fl.assess(slow, ANIMAS)["reached"] == "major"
    spike = _series([4.0, 33.0, 33.0, 4.0])
    assert not fl.implausible(spike, None).any() and not fl.implausible(spike, float("nan")).any()


def test_a_jump_across_a_long_gap_is_not_counted():
    d = pd.DataFrame({"time": pd.to_datetime(["2026-12-01 00:00", "2026-12-03 00:00", "2026-12-03 00:15"], utc=True), "stage": [4.0, 18.0, 18.1], "flow": [None] * 3})
    assert not fl.implausible(d, 16.5).any()


def test_the_record_stage_comes_from_the_crests_on_the_present_datum():
    from nmwater.sources.nwps import flood_row

    detail = {"flood": {"stageUnits": "ft", "categories": {"minor": {"stage": 10}},
                        "crests": {"historic": [{"stage": 30.0, "olddatum": True}, {"stage": 16.5, "olddatum": False}, {"stage": -999}]}}}
    assert flood_row("ARFN5", "nwps:ARFN5", detail)["record_stage"] == 16.5
