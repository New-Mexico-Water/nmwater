import pandas as pd

from nmwater.derived.flooding import unconfirmed


def frame(*rows):
    return pd.DataFrame([{"time": pd.Timestamp(t, tz="UTC"), "stage": v} for t, v in rows])


def test_a_high_reading_needs_the_same_stage_at_usgs():
    nws = frame(("2026-12-14 12:30", 4.5), ("2026-12-14 12:45", 16.2), ("2026-12-14 13:00", 12.0), ("2026-12-14 13:15", 12.0))
    usgs = frame(("2026-12-14 12:45", 4.5), ("2026-12-14 13:00", 12.06))
    assert unconfirmed(nws, usgs, 9.0).tolist() == [False, True, False, True]


def test_no_usgs_readings_confirms_nothing():
    assert unconfirmed(frame(("2026-12-14 12:45", 12.0)), frame(("2026-01-01", 1.0))[:0], 9.0).tolist() == [True]
