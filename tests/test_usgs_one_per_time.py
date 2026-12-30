import pandas as pd

from nmwater.sources.usgs import one_per_time


def rows(*vals):
    return pd.DataFrame([{"site_uid": "usgs:1", "source_param": "72019", "datetime_utc": pd.Timestamp(t, tz="UTC"), "value": v, "qualifier": q} for t, v, q in vals])


def test_a_reading_at_rest_beats_a_pumping_one():
    out = one_per_time(rows(("1970-02-27", 100.0, "Approved|Above,Pumping"), ("1970-02-27", 35.0, "Approved|Static")))
    assert out["value"].tolist() == [35.0]


def test_middle_value_whatever_the_order_and_other_times_untouched():
    a = rows(("2015-06-04", 564.0, "Approved"), ("2015-06-04", 498.0, "Approved"), ("2015-06-04", 500.0, "Approved"), ("2015-06-05", 7.0, None))
    for d in (a, a.iloc[::-1]):
        assert sorted(one_per_time(d)["value"]) == [7.0, 500.0]


def test_all_flagged_still_keeps_one():
    assert len(one_per_time(rows(("2015-06-04", 1.0, "Pumping"), ("2015-06-04", 2.0, "Pumping")))) == 1
