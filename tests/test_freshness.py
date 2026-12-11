"""Is a source still bringing in new data (issues #48 and #49): the rules of nmwater.core.freshness."""

import json
from datetime import date

from nmwater.core import freshness as fr
from nmwater.core.update import record_revision

TODAY = date(2026, 12, 11)


def test_a_source_whose_newest_data_is_over_its_limit_is_stale_and_the_default_limit_is_a_week():
    newest = {"usace_cwms": date(2026, 10, 19), "usgs": date(2026, 12, 10), "ghcnd": date(2026, 11, 30)}
    last = {"usace_cwms": "2026-12-11T02:00:00Z", "usgs": "2026-12-11T02:00:00Z", "ghcnd": "2026-12-11T02:00:00Z"}
    out = fr.check_data(newest, last, {"usace_cwms": {}, "usgs": {}, "ghcnd": {"stale_after_days": 14}}, TODAY)
    assert [(f.source, f.level, f.age_days, f.limit_days) for f in out] == [("usace_cwms", "stale", 53, 7)]
    assert "stored nothing newer" in out[0].message and out[0].failing                  # the fetch ran last night and the data did not move: the case the Corps feed was in for six weeks


def test_a_known_stale_source_is_shown_with_its_reason_and_does_not_fail():
    out = fr.check_data({"usbr_rise": date(2025, 10, 14)}, {"usbr_rise": "2026-12-01T00:00:00Z"}, {"usbr_rise": {"known_stale": "RISE stopped"}}, TODAY)
    assert [(f.level, f.failing) for f in out] == [("known", False)] and "Known: RISE stopped" in out[0].message and "last good fetch was 2026-12-01" in out[0].message


def test_skipped_sources_and_sources_never_fetched_or_without_data_are_not_judged():
    pol = {"a": {"skip": True, "reason": "x"}, "b": {}, "c": {}}
    assert fr.check_data({"a": date(2000, 1, 1), "b": date(2000, 1, 1)}, {"a": "2026-12-01", "c": "2026-12-01"}, pol, TODAY) == []          # b never fetched, c has no data, a is skipped


def test_a_rolling_window_source_lost_data_when_the_gap_is_longer_than_the_window_and_is_at_risk_past_half():
    last = {"usbr_albuq": "2026-11-20T02:00:00Z", "nwps": "2026-11-20T02:00:00Z", "ok": "2026-12-10T02:00:00Z"}
    pol = {"usbr_albuq": {"window_days": 7}, "nwps": {"window_days": 30}, "ok": {"window_days": 7}, "plain": {}}
    out = {f.source: f for f in fr.check_gaps(last, pol, TODAY)}
    assert out["usbr_albuq"].level == "lost" and out["usbr_albuq"].failing and "cannot be fetched again" in out["usbr_albuq"].message
    assert out["nwps"].level == "at_risk" and not out["nwps"].failing and "19 days" not in out["nwps"].message and "21 days" in out["nwps"].message
    assert set(out) == {"usbr_albuq", "nwps"}                                         # a recent fetch and a source with no window are fine


def test_deep_runs_start_their_clock_after_the_first_real_run_and_come_every_28_days(tmp_path):
    p = tmp_path / "state.json"
    assert fr.deep_due(p, TODAY) is False and not p.exists()                          # asking changes nothing (a dry run asks)
    fr.start_deep_clock(p, TODAY)
    assert json.loads(p.read_text())["last_deep"] == "2026-12-11"
    fr.start_deep_clock(p, date(2027, 1, 1))                                          # an existing clock is not restarted
    assert json.loads(p.read_text())["last_deep"] == "2026-12-11"
    assert fr.deep_due(p, date(2027, 1, 7)) is False and fr.deep_due(p, date(2027, 1, 8)) is True
    record_revision(p, date(2027, 1, 8))                                              # recording a revision keeps the deep entry
    assert json.loads(p.read_text()) == {"last_deep": "2026-12-11", "last_revision": "2027-01-08"}
    fr.record_deep(p, date(2027, 1, 8))
    assert json.loads(p.read_text())["last_revision"] == "2027-01-08" and fr.deep_due(p, date(2027, 1, 20)) is False


def test_the_snodas_grid_counts_by_its_newest_file(tmp_path):
    d = tmp_path / "snodas"
    d.mkdir()
    for n in ("snodas_20261208.nc", "snodas_20261210.nc", "snodas_20261209.nc"):
        (d / n).write_text("")
    assert fr.grid_newest(tmp_path) == {"snodas": date(2026, 12, 10)} and fr.grid_newest(tmp_path / "none") == {}
