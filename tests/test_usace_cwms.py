"""Which Corps series are fetched up to today: the catalog's end times lag the data, and one can lie in the future."""

from datetime import date

from nmwater.sources.usace_cwms import window_end

TODAY = date(2026, 11, 28)


def test_a_series_whose_catalog_end_lags_by_months_is_still_fetched_to_today():
    assert window_end("2026-09-14T07:30:00Z", TODAY) == TODAY


def test_a_future_end_is_a_bad_entry_and_changes_nothing_for_that_or_any_other_series():
    """November 2026: an evaporation series ended 2027-10-27 in the catalog and every other series was taken for stopped, so nothing was fetched for six weeks."""
    assert window_end("2027-10-27T15:00:00Z", TODAY) == TODAY
    assert window_end("2026-09-14T07:30:00Z", TODAY) == TODAY          # decided from today, not from the newest entry in the catalog


def test_a_series_that_ended_long_ago_is_fetched_only_to_its_end_and_one_without_an_end_to_today():
    assert window_end("2019-03-01T00:00:00Z", TODAY) == date(2019, 3, 2)
    assert window_end(None, TODAY) == TODAY
