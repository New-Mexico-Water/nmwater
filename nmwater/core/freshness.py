"""Is each source still bringing in new data? The check `nmwater update` makes after every run, and `nmwater freshness` makes on demand (issues #48 and #49).

A fetch that finishes without an error says nothing about whether it stored anything: in November 2026 the Corps feed went six weeks with every night reporting success and nothing
stored, because of one bad date in its catalog. So the test here is the data itself: the newest observation a source holds, in the catalog, against how old a source of that kind may be.

Per-source policy, under `update:` in config/sources.yaml:
  stale_after_days: N     the newest reading may be this old (default DEFAULT_STALE_DAYS); set it for sources that publish with a lag or in months
  known_stale: "reason"   a source already known to be behind: shown, with the reason, and not counted as a failure; remove it when the source is fixed
  window_days: N          the provider keeps only this many days (a rolling window): a gap longer than this between two fetches loses data for good
  deep_margin_days: N     look back this far on a deep revision run (every DEEP_EVERY_DAYS days), for sources that load old records late
  full_reread_kinds: [..] kinds read again from the start on a deep revision run, for sources that add or correct records of any year
Sources with `skip: true` are not checked: they are not fetched.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

DEFAULT_STALE_DAYS = 7
DEEP_EVERY_DAYS = 28


@dataclass
class Finding:
    source: str
    level: str                  # stale | known | lost | at_risk
    message: str
    newest: date | None = None
    age_days: int | None = None
    limit_days: int | None = None

    @property
    def failing(self) -> bool:
        return self.level in ("stale", "lost")


def check_data(newest: dict[str, date], last_fetch: dict[str, str], policies: dict[str, dict], today: date) -> list[Finding]:
    """Sources whose newest observation is older than their limit. `newest`: source -> date of its newest observation; `last_fetch`: source -> start of its last good fetch (ISO).
    A source that has never completed a fetch, or has no observations in the catalog, is not judged: there is nothing to compare."""
    out: list[Finding] = []
    for src, pol in sorted(policies.items()):
        if pol.get("skip") or src not in newest or src not in last_fetch:
            continue
        limit = int(pol.get("stale_after_days", DEFAULT_STALE_DAYS))
        age = (today - newest[src]).days
        if age <= limit:
            continue
        fetched = date.fromisoformat(last_fetch[src][:10])
        how = (f"the last good fetch was {fetched} and stored nothing newer" if (today - fetched).days <= 2 else f"the last good fetch was {fetched}")
        msg = f"newest data {newest[src]} is {age} days old (limit {limit}); {how}"
        if pol.get("known_stale"):
            out.append(Finding(src, "known", f"{msg}. Known: {pol['known_stale']}", newest[src], age, limit))
        else:
            out.append(Finding(src, "stale", msg, newest[src], age, limit))
    return out


def check_gaps(last_fetch: dict[str, str], policies: dict[str, dict], today: date) -> list[Finding]:
    """Rolling-window sources: how long since the last good fetch, against what the provider keeps. Run before a fetch, so that a lapse is named while it can still be explained."""
    out: list[Finding] = []
    for src, pol in sorted(policies.items()):
        w = pol.get("window_days")
        if not w or pol.get("skip") or src not in last_fetch:
            continue
        fetched = date.fromisoformat(last_fetch[src][:10])
        gap = (today - fetched).days
        if gap > w:
            lost_from, lost_to = fetched + timedelta(days=w), today - timedelta(days=w)
            span = f"{lost_from} to {lost_to}" if lost_from <= lost_to else "the days between"
            out.append(Finding(src, "lost", f"the last good fetch was {fetched}, {gap} days ago, and the provider keeps only {w} days: readings from about {span} are gone and cannot be fetched again", None, gap, w))
        elif gap > w / 2:
            out.append(Finding(src, "at_risk", f"the last good fetch was {fetched}, {gap} days ago; the provider keeps only {w} days, so a lapse of {w - gap} more loses data", None, gap, w))
    return out


def grid_newest(grids: Path) -> dict[str, date]:
    """The newest day of the daily grids that sit outside the catalog: SNODAS (snodas_YYYYMMDD.nc). A missing folder gives nothing."""
    out: dict[str, date] = {}
    days = sorted(f.stem.rsplit("_", 1)[-1] for f in (grids / "snodas").glob("snodas_*.nc"))
    if days and len(days[-1]) == 8 and days[-1].isdigit():
        out["snodas"] = date(int(days[-1][:4]), int(days[-1][4:6]), int(days[-1][6:]))
    return out


# ---- the schedule of deep revisions: a longer look-back now and then, for providers that load history late
def _state(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def full_reread(policy: dict, deep: bool) -> list[str]:
    """The kinds a source reads again from the start on this run (`full_reread_kinds`, deep runs only): for providers that add or correct readings of any year, which no
    look-back can cover."""
    return list(policy.get("full_reread_kinds") or []) if deep else []


def deep_due(state_path: Path, today: date, every_days: int = DEEP_EVERY_DAYS) -> bool:
    """True when the last deep run was `every_days` or more days ago. With none recorded it says no (the clock is started by `start_deep_clock` once a run has finished, so a dry run
    changes nothing): the first deep run comes `every_days` after the first real one."""
    try:
        last = date.fromisoformat(_state(state_path)["last_deep"])
    except (KeyError, ValueError, TypeError):
        return False
    return today - last >= timedelta(days=every_days)


def start_deep_clock(state_path: Path, today: date) -> None:
    """Record today as the last deep run when none is recorded."""
    if "last_deep" not in _state(state_path):
        record_deep(state_path, today)


def record_deep(state_path: Path, today: date) -> None:
    st = _state(state_path)
    st["last_deep"] = today.isoformat()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(st) + "\n")
