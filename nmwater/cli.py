"""nmwater command-line interface."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from .catalog.crosswalk import Crosswalk
from .core.config import Settings
from .core.http import Http
from .core.update import REVISE_EVERY_DAYS, ROUTINE_MARGIN_DAYS
from .core.ledger import Ledger
from .core.store import Store
from .sources import SOURCES, Context, FetchSummary, Source, SourceUnavailable, load_all

app = typer.Typer(help="New Mexico hydrologic data archive", no_args_is_help=True)
catalog_app = typer.Typer(help="Catalog and DuckDB build")
app.add_typer(catalog_app, name="catalog")
console = Console()


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, show_path=False, rich_tracebacks=False)],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _ctx(data_dir: Optional[Path] = None, run_id: str = "adhoc") -> Context:
    settings = Settings.load(data_dir)
    settings.ensure_dirs()
    ledger = Ledger(settings.ledger_path)
    http = Http(settings, ledger)
    store = Store(settings.parquet_dir)
    xw = Crosswalk()
    return Context(settings=settings, http=http, ledger=ledger, store=store, crosswalk=xw, run_id=run_id)


def _resolve(names: list[str]) -> list[str]:
    load_all()
    if not names or names == ["all"]:
        return sorted(SOURCES)
    bad = [n for n in names if n not in SOURCES]
    if bad:
        raise typer.BadParameter(f"unknown source(s): {', '.join(bad)}. Known: {', '.join(sorted(SOURCES))}")
    return names


@app.command("list")
def list_sources():
    """List registered sources."""
    load_all()
    settings = Settings.load()
    t = Table("source", "agency", "tokens", "enabled", "description")
    for name in sorted(SOURCES):
        cls = SOURCES[name]
        cfg = settings.source_config(name)
        toks = ", ".join(cls.requires_tokens) or "-"
        missing = [x for x in cls.requires_tokens if not settings.tokens.get(x)]
        if missing:
            toks = f"[red]{toks}[/red]"
        t.add_row(name, cls.agency, toks, "yes" if cfg.enabled else "no", cls.description)
    console.print(t)


@app.command()
def discover(
    sources: list[str] = typer.Argument(..., help="source names or 'all'"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
    verbose: bool = typer.Option(False, "-v"),
):
    """Discover sites for the given source(s) and write the sites table."""
    _setup_logging(verbose)
    names = _resolve(sources)
    ctx = _ctx(data_dir)
    for name in names:
        cls = SOURCES[name]
        if not ctx.settings.source_config(name).enabled:
            console.print(f"[yellow]{name}: disabled in config, skipping[/yellow]")
            continue
        run_id = ctx.ledger.start_run(name, "discover")
        ctx.run_id = run_id
        src = cls(ctx)
        try:
            src.check_tokens()
            df = src.discover()
            n = ctx.store.write_sites(df, name)
            ctx.ledger.finish_run(run_id, "ok", notes=f"{n} sites")
            console.print(f"[green]{name}[/green]: {n} sites")
        except SourceUnavailable as e:
            ctx.ledger.finish_run(run_id, "skipped", notes=str(e))
            console.print(f"[yellow]{e}[/yellow]")
        except Exception as e:
            ctx.ledger.finish_run(run_id, "error", notes=str(e)[:500])
            console.print(f"[red]{name}: {e}[/red]")
            if verbose:
                raise


@app.command()
def fetch(
    sources: list[str] = typer.Argument(..., help="source names or 'all'"),
    since: Optional[str] = typer.Option(None, "--since", help="YYYY-MM-DD; only pull data after this date"),
    until: Optional[str] = typer.Option(None, "--until", help="YYYY-MM-DD; stop at this date (use with --since to pull a range)"),
    limit: Optional[int] = typer.Option(None, "--limit", help="max sites (for testing)"),
    site: Optional[list[str]] = typer.Option(None, "--site", help="native site id(s) to restrict to"),
    refresh: bool = typer.Option(False, "--refresh", help="ignore archived responses"),
    kind: Optional[list[str]] = typer.Option(None, "--kind", help="restrict to data kind(s) the source supports"),
    jobs: int = typer.Option(1, "--jobs", "-j", min=1, help="sources fetched at the same time (each source still obeys its own rate limit; more jobs need more memory)"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
    verbose: bool = typer.Option(False, "-v"),
):
    """Download raw data (archived + ledgered), normalize, and write observations."""
    _setup_logging(verbose)
    names = _resolve(sources)
    ctx = _ctx(data_dir)
    since_d = date.fromisoformat(since) if since else None
    until_d = date.fromisoformat(until) if until else None
    if since_d and until_d and until_d < since_d:
        raise typer.BadParameter("--until is before --since")
    total = FetchSummary("all")
    kinds = list(kind) if kind else None
    if jobs > 1 and len(names) > 1:
        with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="fetch") as pool:
            for _, summ, _, _ in pool.map(lambda n: _fetch_one(ctx, n, since_d, until_d, limit, site, refresh, kinds, verbose), names):
                if summ is not None:
                    total.add(summ)        # added here, in one thread
    else:
        for name in names:
            _fetch_one(ctx, name, since_d, until_d, limit, site, refresh, kinds, verbose, total)
    ctx.http.close()
    ctx.ledger.close()


def _fetch_one(ctx: Context, name: str, since_d, until_d, limit, site, refresh: bool,
               kinds: list[str] | None, verbose: bool, total: FetchSummary | None = None,
               extra: dict | None = None) -> tuple[str, FetchSummary | None, str | None, str]:
    """Fetch one source through the ledger. Returns (status, summary, run_id, note)."""
    cls = SOURCES[name]
    if not ctx.settings.source_config(name).enabled:
        console.print(f"[yellow]{name}: disabled in config, skipping[/yellow]")
        return "skipped", None, None, "disabled in config"
    run_id = ctx.ledger.start_run(name, "fetch", {"since": since_d.isoformat() if since_d else None,
                                                 "until": until_d.isoformat() if until_d else None,
                                                 "limit": limit, "site": site, "kinds": kinds})
    src = cls(replace(ctx, run_id=run_id))      # its own copy: the run id is per fetch, and fetches may run side by side (--jobs)
    try:
        src.check_tokens()
        opts = {"kinds": list(kinds)} if kinds else {}
        opts.update(extra or {})
        if until_d:
            opts["until"] = until_d
        s = src.fetch(since=since_d, limit=limit, site_ids=site, refresh=refresh, **opts)
        status = "ok" if s.n_errors == 0 else "partial"
        ctx.ledger.finish_run(run_id, status, notes=f"{s.n_rows} rows, {s.n_requests} req, {s.n_errors} errors")
        if total is not None:
            total.add(s)
        console.print(f"[green]{name}[/green]: {s.n_rows:,} rows, {s.n_requests} requests "
                      f"({s.n_cached} cached), {s.n_errors} errors")
        if ctx.store.has_observations_without_sites(name):
            msg = (f"{name} has observations but no rows in sites; run `nmwater discover {name}` "
                   "and check the ledger for a failed discover")
            console.print(f"[yellow]warning: {msg}[/yellow]")
            s.notes.append(msg)
        for note in s.notes[:20]:
            console.print(f"  - {note}")
        return status, s, run_id, "; ".join(s.notes[:3])
    except SourceUnavailable as e:
        ctx.ledger.finish_run(run_id, "skipped", notes=str(e))
        console.print(f"[yellow]{e}[/yellow]")
        return "skipped", None, run_id, str(e)[:300]
    except Exception as e:
        ctx.ledger.finish_run(run_id, "error", notes=str(e)[:500])
        console.print(f"[red]{name}: {e}[/red]")
        if verbose:
            raise
        return "error", None, run_id, str(e)[:300]


@app.command()
def reprocess(
    sources: list[str] = typer.Argument(...),
    kind: Optional[str] = typer.Option(None, "--kind", help="only this raw kind"),
    replace: bool = typer.Option(False, "--replace", help="delete the source's observation partitions first"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
    verbose: bool = typer.Option(False, "-v"),
):
    """Re-normalize observations from the raw archive (no network)."""
    _setup_logging(verbose)
    names = _resolve(sources)
    ctx = _ctx(data_dir)
    for name in names:
        src_cls = SOURCES[name]
        if src_cls.normalize is Source.normalize:
            console.print(
                f"[yellow]{name}: does not implement normalize(); reprocess cannot rebuild its rows. "
                f"Re-run `nmwater fetch {name}` instead, which re-reads the raw archive.[/yellow]"
            )
            continue
        if replace:
            import shutil

            d = ctx.settings.parquet_dir / "timeseries" / f"source={name}"
            if d.exists():
                shutil.rmtree(d)
                console.print(f"removed {d}")
        run_id = ctx.ledger.start_run(name, "reprocess", {"kind": kind, "replace": replace})
        ctx.run_id = run_id
        n = SOURCES[name](ctx).reprocess(kind=kind) if kind else SOURCES[name](ctx).reprocess()
        ctx.ledger.finish_run(run_id, "ok", notes=f"{n} rows")
        console.print(f"{name}: {n:,} rows re-written")


@app.command()
def compact(
    source: Optional[str] = typer.Argument(None),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
):
    """Merge part files per partition and drop duplicate observations."""
    _setup_logging(False)
    ctx = _ctx(data_dir)
    res = ctx.store.compact(source)
    removed = sum(res.values())
    console.print(f"compacted {len(res)} partitions, removed {removed:,} duplicate rows")
    tabs = ctx.store.compact_tables(source)
    console.print(f"compacted {len(tabs)} appended tables, removed {sum(tabs.values()):,} duplicate rows")


def _freshness(st, names: list[str], last: dict[str, str], today: date) -> list:
    """The findings of nmwater.core.freshness.check_data for the sources `names`, from the catalog's newest observation of each (and the SNODAS grids)."""
    import duckdb

    from .core import freshness as fr

    newest: dict[str, date] = dict(fr.grid_newest(st.data_dir / "grids"))
    con = duckdb.connect(str(st.duckdb_path), read_only=True)
    try:
        con.execute("SET TimeZone='UTC'")
        for src, d in con.execute("select source, max(last_datetime)::date from site_variables where last_datetime <= now() + interval 2 day group by 1").fetchall():
            newest[src] = d
    finally:
        con.close()
    policies = {n: st.source_config(n).options.get("update") or {} for n in names}
    return fr.check_data(newest, last, policies, today)


def _print_findings(findings: list) -> None:
    if not findings:
        console.print("[green]every source that is fetched has data newer than its limit[/green]")
        return
    t = Table("source", "level", "what")
    for f in findings:
        t.add_row(f.source, {"stale": "[red]stale[/red]", "lost": "[red]data lost[/red]", "at_risk": "[yellow]at risk[/yellow]", "known": "known"}[f.level], f.message)
    console.print(t)


@app.command()
def freshness(data_dir: Optional[Path] = typer.Option(None, "--data-dir")):
    """Is every fetched source still bringing in new data? Lists sources whose newest observation in the catalog is older than their limit (config/sources.yaml, `update:`), and rolling-window
    sources whose last good fetch is older than what the provider keeps. Exit 1 if any fails. `nmwater update` makes the same check after every run."""
    from .core import freshness as fr

    ctx = _ctx(data_dir)
    st = ctx.settings
    names = _resolve(["all"])
    last = ctx.ledger.last_successful_fetch()
    today = date.today()
    findings = _freshness(st, names, last, today) + fr.check_gaps(last, {n: st.source_config(n).options.get("update") or {} for n in names}, today)
    ctx.ledger.close()
    _print_findings(findings)
    if any(f.failing for f in findings):
        raise typer.Exit(1)


@app.command()
def update(
    sources: list[str] = typer.Argument(None, help="sources to update (default: all with an update policy)"),
    margin_days: int = typer.Option(30, "--margin-days",
                                    help="on a revision run, start this many days before each source's last successful fetch, "
                                         "to pick up revisions of provisional data"),
    routine_margin_days: int = typer.Option(ROUTINE_MARGIN_DAYS, "--routine-margin-days",
                                            help="on every other run, start this many days before the last fetch: new data only"),
    revise: Optional[bool] = typer.Option(None, "--revise/--routine",
                                          help="force a revision run (long look-back) or a routine one (new data only); default: a revision run when none has been made in --revise-every-days"),
    revise_every_days: int = typer.Option(REVISE_EVERY_DAYS, "--revise-every-days", help="days between revision runs"),
    since: Optional[str] = typer.Option(None, "--since", help="YYYY-MM-DD for every source, overriding the ledger"),
    catalog: bool = typer.Option(True, "--catalog/--no-catalog", help="rebuild the DuckDB catalog afterwards"),
    dry_run: bool = typer.Option(False, "--dry-run", help="show the plan and exit"),
    log: Path = typer.Option(Path("reports/update_log.csv"), "--log", help="append one row per source here"),
    jobs: int = typer.Option(1, "--jobs", "-j", min=1, help="sources updated at the same time (each source still obeys its own rate limit; more jobs need more memory)"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
    verbose: bool = typer.Option(False, "-v"),
):
    """Fetch everything new since each source's last successful fetch, compact, rebuild the catalog,
    and log rows, bytes and time per source to reports/update_log.csv.

    Per-source policy lives under `update:` in config/sources.yaml: `skip: true` with a reason for
    reference layers and blocked sources, `kinds:` to choose what a delta covers. Sources that have
    never completed a fetch are skipped; run them once by hand with `nmwater fetch`."""
    import time
    from datetime import UTC, datetime, timedelta

    from .catalog.build import build as build_catalog
    from .core.update import UpdateRow, append_log, dir_bytes, parquet_stats, record_revision, revision_due

    _setup_logging(verbose)
    names = _resolve(sources or ["all"])
    ctx = _ctx(data_dir)
    st = ctx.settings
    uid = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    fixed = date.fromisoformat(since) if since else None
    state_path = st.data_dir / "update_state.json"
    # --since names its own start, so it is a revision run that does not count towards the schedule
    revising = True if fixed else (revise if revise is not None else revision_due(state_path, date.today(), revise_every_days))
    margin = margin_days if revising else routine_margin_days
    from .core import freshness as fr

    deep = bool(revising and not fixed and fr.deep_due(state_path, date.today()))
    console.print(f"[bold]{'revision run' if revising else 'routine run'}[/bold]: "
                  + (f"looking back {margin} days to pick up revised values" if revising and not fixed else f"since {fixed}" if fixed
                     else f"new data only ({margin}-day overlap); the next revision run is due "
                          f"{'now' if revision_due(state_path, date.today(), revise_every_days) else 'within ' + str(revise_every_days) + ' days'}"))
    last = ctx.ledger.last_successful_fetch()
    # What each source actually holds. A fetch limited to some kinds (e.g. usace_cwms ratings) is a
    # successful run that says nothing about the time series, so the delta starts from the earlier
    # of the last run and the newest observation. Coverage is only trusted within 90 days of the
    # run date: some feeds publish with a long lag (NOAA ISD year files, the state SensorThings
    # groundwater server) and should not drag every update back a year.
    cover: dict[str, date] = {}
    if st.duckdb_path.exists():
        import duckdb
        try:
            con = duckdb.connect(str(st.duckdb_path), read_only=True)
            con.execute("SET TimeZone='UTC'")
            for src_name, d in con.execute(
                    "select source, max(last_datetime)::date from site_variables "
                    "where last_datetime <= now() + interval 2 day group by 1").fetchall():
                cover[src_name] = d
            con.close()
        except Exception as e:
            console.print(f"[yellow]catalog coverage unavailable ({e}); using the ledger only[/yellow]")

    plan = []
    for name in names:
        pol = st.source_config(name).options.get("update") or {}
        if pol.get("skip"):
            plan.append((name, "skip", None, None, pol.get("reason", "skipped by policy")))
            continue
        # a source can read more on a revision run than on a routine one (`revise_kinds`), e.g. an API that cannot be asked for new rows only
        kinds_now = (pol.get("revise_kinds") or pol.get("kinds")) if revising else pol.get("kinds")
        if fixed:
            plan.append((name, "delta", fixed, kinds_now, ""))
            continue
        if name not in last:
            plan.append((name, "skip", None, None, "never completed a fetch; run `nmwater fetch` once by hand"))
            continue
        ran = date.fromisoformat(last[name][:10])
        cov = cover.get(name)
        basis = f"last fetch {ran}"
        if cov and cov < ran and (ran - cov).days <= 90:
            ran, basis = cov, f"newest data {cov}"
        look = max(margin, int(pol.get("deep_margin_days", 0))) if deep else margin        # a deep night looks further back for sources that load old records late
        plan.append((name, "delta", ran - timedelta(days=look), kinds_now, basis + (f"; deep look-back {look} days" if look > margin else "")))

    gaps = fr.check_gaps(last, {n: st.source_config(n).options.get("update") or {} for n in names}, date.today())
    if gaps:
        console.rule("gaps since the last fetch")
        _print_findings(gaps)
    t = Table("source", "policy", "since", "kinds", "note")
    for name, pol, sd, kinds, note in plan:
        t.add_row(name, pol, sd.isoformat() if sd else "", ",".join(kinds or []), note)
    console.print(t)
    if dry_run:
        return

    rows: list[UpdateRow] = []
    log_lock = threading.Lock()
    tag = (lambda n: f"{n}: ") if jobs > 1 else (lambda n: "")      # output of sources running together is interleaved: say whose line it is

    def one(item) -> UpdateRow:
        name, pol, sd, kinds, note = item
        r = UpdateRow(update_id=uid, source=name, policy=pol, since=sd.isoformat() if sd else "", notes=note)
        if pol == "skip":
            r.status = "skipped"
            with log_lock:
                append_log(log, [r])
            return r
        raw_dir, grid_dir = st.raw_dir / name, st.grids_dir / name
        r.raw_bytes_before, r.grid_bytes_before = dir_bytes(raw_dir), dir_bytes(grid_dir)
        r.rows_before, r.parquet_bytes_before = parquet_stats(st.parquet_dir, name)
        console.rule(f"{name} since {r.since}")
        t0 = time.monotonic()
        # revise=True (a revision run): sources that would otherwise skip ahead to what the ledger says is already
        # fetched (usgs continuous, usace_cwms, nrcs, iem_dcp) honour `since` exactly, so the margin actually
        # re-pulls recent provisional values. On a routine night they skip ahead: new data only. `routine` lets
        # a source shorten its own revision window (PRISM).
        status, summ, run_id, fnote = _fetch_one(ctx, name, sd, None, None, None, False, kinds, verbose,
                                                 extra={"revise": revising, "routine": not revising})
        again = fr.full_reread(st.source_config(name).options.get("update") or {}, deep)
        if again and status != "skipped":
            # no start date and no archived responses: every year is asked for again, and compaction keeps the newer of two copies of a reading
            status2, summ2, _, note2 = _fetch_one(ctx, name, None, None, None, None, True, again, verbose)
            if status2 != "ok" and status == "ok":
                status, fnote = status2, f"full re-read of {', '.join(again)}: {note2 or status2}"
            if summ and summ2:
                summ.add(summ2)
        r.fetch_seconds = round(time.monotonic() - t0, 1)
        r.status, r.notes = status, fnote or note
        if summ:
            r.n_requests, r.n_cached, r.n_errors, r.rows_fetched = (summ.n_requests, summ.n_cached,
                                                                    summ.n_errors, summ.n_rows)
        if run_id:
            r.bytes_downloaded = ctx.ledger.bytes_for_run(run_id)
        t1 = time.monotonic()
        try:
            r.duplicates_removed = int(sum(ctx.store.compact(name).values()) + sum(ctx.store.compact_tables(name).values()))
        except Exception as e:
            r.notes = (r.notes + f"; compact failed: {e}")[:300]
        r.compact_seconds = round(time.monotonic() - t1, 1)
        r.raw_bytes_after, r.grid_bytes_after = dir_bytes(raw_dir), dir_bytes(grid_dir)
        r.rows_after, r.parquet_bytes_after = parquet_stats(st.parquet_dir, name)
        r.net_new_rows = r.rows_after - r.rows_before
        r.disk_bytes_delta = ((r.raw_bytes_after - r.raw_bytes_before) + (r.grid_bytes_after - r.grid_bytes_before)
                              + (r.parquet_bytes_after - r.parquet_bytes_before))
        console.print(f"  {tag(name)}{r.fetch_seconds:,.0f} s fetch, {r.compact_seconds:,.0f} s compact, "
                      f"{_human(r.bytes_downloaded)} downloaded, {r.net_new_rows:+,} net rows, "
                      f"{_human(r.disk_bytes_delta)} on disk")
        with log_lock:
            append_log(log, [r])        # append as we go, so an interrupted run still leaves a record
        return r

    if jobs > 1:
        # the slowest sources first, by what the log says they took last time, so the run does not end on one long source started late
        took = _last_seconds(log)
        order = sorted(plan, key=lambda it: -took.get(it[0], 0.0))
        with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="update") as pool:
            rows = list(pool.map(one, order))
    else:
        rows = [one(item) for item in plan]

    extra = []
    wstat = sstat = cstat = "ok"
    if catalog:
        # derived series first, so the catalog rebuild below includes them (PRISM years whose grid file
        # changed are recomputed, which picks up PRISM's revisions of the latest months)
        console.rule("watershed precipitation")
        t0 = time.monotonic()
        try:
            from .derived import watershed_precip as wp

            r_ = wp.update(st)
            console.print(f"  {r_['years']} year(s) recomputed, {r_['rows']:,} rows")
        except Exception as e:
            wstat = f"error: {e}"[:200]
        extra.append(UpdateRow(update_id=uid, source="_watershed_precip", policy="summary", status=wstat,
                               fetch_seconds=round(time.monotonic() - t0, 1)))
        console.rule("watershed snow")
        t0 = time.monotonic()
        try:
            from .derived import watershed_snow as wsn

            r_ = wsn.update(st)
            console.print(f"  {r_['days_added']} day(s) added for {r_['units']} watersheds and ranges")
        except Exception as e:
            sstat = f"error: {e}"[:200]
        extra.append(UpdateRow(update_id=uid, source="_watershed_snow", policy="summary", status=sstat,
                               fetch_seconds=round(time.monotonic() - t0, 1)))
        console.rule("catalog build")
        t0 = time.monotonic()
        try:
            build_catalog(st)
        except Exception as e:
            cstat = f"error: {e}"[:200]
        extra.append(UpdateRow(update_id=uid, source="_catalog_build", policy="summary", status=cstat,
                               fetch_seconds=round(time.monotonic() - t0, 1),
                               parquet_bytes_after=dir_bytes(st.duckdb_path.parent)))
    fstat, findings = "ok", []
    if catalog and cstat == "ok" and st.duckdb_path.exists():
        console.rule("data freshness")
        try:
            findings = _freshness(st, names, ctx.ledger.last_successful_fetch(), date.today()) + gaps
            _print_findings(findings)
            bad = sorted({f.source for f in findings if f.failing})
            fstat = f"{len(bad)} source(s) behind: {', '.join(bad)}" if bad else "ok"
        except Exception as e:
            fstat = f"error: {e}"[:200]
        extra.append(UpdateRow(update_id=uid, source="_freshness", policy="summary", status=fstat, notes="; ".join(f"{f.source}: {f.message}" for f in findings)[:900]))
    done = [r for r in rows if r.policy == "delta"]
    if revising and not fixed:
        record_revision(state_path, date.today())
    if deep:
        fr.record_deep(state_path, date.today())
    elif revising and not fixed:
        fr.start_deep_clock(state_path, date.today())
    tot = UpdateRow(update_id=uid, source="_total", policy="summary",
                    status=f"{'revision' if revising else 'routine'}: {sum(r.status == 'ok' for r in done)} ok, {sum(r.status == 'partial' for r in done)} "
                           f"partial, {sum(r.status == 'error' for r in done)} error, "
                           f"{sum(r.policy == 'skip' for r in rows)} skipped")
    for f in ("fetch_seconds", "compact_seconds", "n_requests", "n_cached", "n_errors", "rows_fetched",
              "bytes_downloaded", "duplicates_removed", "rows_before", "rows_after", "net_new_rows",
              "raw_bytes_before", "raw_bytes_after", "parquet_bytes_before", "parquet_bytes_after",
              "grid_bytes_before", "grid_bytes_after", "disk_bytes_delta"):
        setattr(tot, f, round(sum(getattr(r, f) for r in done), 1))
    tot.fetch_seconds += sum(r.fetch_seconds for r in extra)
    append_log(log, [*extra, tot])

    t = Table("source", "status", "time", "requests", "downloaded", "rows fetched", "net new rows", "disk")
    for r in [*done, *extra, tot]:
        t.add_row(r.source, r.status, f"{r.fetch_seconds + r.compact_seconds:,.0f} s", f"{r.n_requests:,}",
                  _human(r.bytes_downloaded), f"{r.rows_fetched:,}", f"{r.net_new_rows:+,}", _human(r.disk_bytes_delta))
    console.print(t)
    console.print(f"logged to {log}")
    ctx.http.close()
    ctx.ledger.close()
    # a failed derived-series or catalog step leaves the archive fetched but the catalog (and so the website data) behind: say so in the exit code, which the nightly turns into a notification
    failed = {name: stat for name, stat in (("watershed precipitation", wstat), ("watershed snow", sstat), ("catalog build", cstat), ("data freshness", fstat)) if stat != "ok"}
    if failed:
        for name, stat in failed.items():
            console.print(f"[red]{name} failed: {stat}[/red]")
        raise typer.Exit(1)


def _last_seconds(log: Path) -> dict[str, float]:
    """Seconds each source took (fetch plus compact) in its latest row of the update log; empty when there is no log yet."""
    try:
        import pandas as pd

        d = pd.read_csv(log, usecols=["source", "fetch_seconds", "compact_seconds"])
        d["s"] = d.fetch_seconds.fillna(0) + d.compact_seconds.fillna(0)
        return d.drop_duplicates("source", keep="last").set_index("source")["s"].to_dict()
    except Exception:
        return {}


@app.command("purge-missing-codes")
def purge_missing_codes(
    source: Optional[str] = typer.Argument(None, help="one source, or all"),
    dry_run: bool = typer.Option(False, "--dry-run", help="count only; change nothing"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
):
    """Remove provider no-data markers (-9999, -99.9, ...) from stored observations.

    New data has them dropped at ingest. Run this once to clean data written before that rule, or
    after adding a code to catalog/variables.yaml. Rebuild the catalog afterwards."""
    _setup_logging(False)
    ctx = _ctx(data_dir)
    res = ctx.store.purge_missing_codes(source, dry_run=dry_run)
    t = Table("source", "variable", "rows removed" if not dry_run else "rows found")
    for (s, v), n in sorted(res.items(), key=lambda kv: -kv[1]):
        t.add_row(s, v, f"{n:,}")
    console.print(t)
    console.print(f"{'would remove' if dry_run else 'removed'} {sum(res.values()):,} rows")


@app.command("flood-hourly")
def flood_hourly(
    publish: bool = typer.Option(False, "--publish", help="upload flooding-now.json to the bucket (R2 settings from the environment, as publish_site_data.sh)"),
    redeploy: bool = typer.Option(False, "--redeploy", help="start the site's build when what the home page's flood band says has changed (needs --publish)"),
    out: Optional[Path] = typer.Option(None, "--out", help="default: <repo>/dist/flooding-now.json"),
    state: Optional[Path] = typer.Option(None, "--state", help="default: <data dir>/flood_hourly_state.json"),
    bundle: Optional[Path] = typer.Option(None, "--bundle", help="the nightly bundle, default: <repo>/dist/site-data"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
):
    """The flood status from the latest NWS readings (after `nmwater fetch nwps`): write it, upload it, and say whether the site must be rendered again. See scripts/cron/flood_hourly.sh."""
    import duckdb

    from .core.config import PROJECT_ROOT
    from .site import flooding_now as fn

    s = Settings.load(data_dir)
    con = duckdb.connect(str(s.duckdb_path), read_only=True)
    con.execute("SET TimeZone = 'UTC'")
    try:
        res = fn.hourly(con, (bundle or PROJECT_ROOT / "dist" / "site-data") / "statewide" / "flooding.json", out or PROJECT_ROOT / "dist" / "flooding-now.json",
                        state or s.data_dir / "flood_hourly_state.json", publish, redeploy)
    except Exception as e:
        console.print(f"[red]flood-hourly: {e}[/red]")
        raise typer.Exit(1)
    finally:
        con.close()
    console.print(f"[green]flood-hourly[/green]: {res['gauges']} gauges in flood of {res['checked']} checked, readings to {res['latest_reading']}; "
                  f"published={res['published']} render={'yes' if res['render'] else 'no'} ({res['why']}) started={res['started']}")


@app.command("snow-now")
def snow_now(
    list_sites: bool = typer.Option(False, "--list-sites", help="print the New Mexico SNOTEL station ids (for `fetch nrcs --site`) and stop"),
    publish: bool = typer.Option(False, "--publish", help="upload snow-now.json to the bucket (R2 settings from the environment, as publish_site_data.sh)"),
    redeploy: bool = typer.Option(False, "--redeploy", help="start the site's build when the stations' figures changed enough to see (needs --publish)"),
    out: Optional[Path] = typer.Option(None, "--out", help="default: <repo>/dist/snow-now.json"),
    state: Optional[Path] = typer.Option(None, "--state", help="default: <data dir>/snow_sixhourly_state.json"),
    bundle: Optional[Path] = typer.Option(None, "--bundle", help="the nightly bundle, default: <repo>/dist/site-data"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
):
    """The snow-station status from the latest SNOTEL readings (after `nmwater fetch nrcs --kind hourly`): write it, upload it, and say whether the site must be rendered again. See scripts/cron/snow_sixhourly.sh."""
    import duckdb

    from .core.config import PROJECT_ROOT
    from .site import snow_now as sn_now

    s = Settings.load(data_dir)
    con = duckdb.connect(str(s.duckdb_path), read_only=True)
    con.execute("SET TimeZone = 'UTC'")
    try:
        if list_sites:
            for n in sn_now.snotel_sites(con):
                print(n)
            return
        res = sn_now.sixhourly(con, s.parquet_dir, (bundle or PROJECT_ROOT / "dist" / "site-data") / "snow" / "index.json", out or PROJECT_ROOT / "dist" / "snow-now.json",
                               state or s.data_dir / "snow_sixhourly_state.json", publish, redeploy)
    except Exception as e:
        console.print(f"[red]snow-now: {e}[/red]")
        raise typer.Exit(1)
    finally:
        con.close()
    console.print(f"[green]snow-now[/green]: {res['stations']} stations, day {res['stations_day']}, latest reading {res['latest_reading']}; "
                  f"published={res['published']} render={'yes' if res['render'] else 'no'} ({res['why']}) started={res['started']}")


@app.command()
def status(
    source: Optional[str] = typer.Argument(None),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
):
    """Ledger summary: requests, bytes, rows per source."""
    ctx = _ctx(data_dir)
    t = Table("source", "status", "requests", "bytes", "rows", "first", "last")
    tot_b = 0
    for r in ctx.ledger.stats(source):
        tot_b += r["bytes"] or 0
        t.add_row(r["source"], r["status"], f"{r['n']:,}", _human(r["bytes"]), f"{r['rows']:,}",
                  (r["first"] or "")[:16], (r["last"] or "")[:16])
    console.print(t)
    console.print(f"total raw bytes (uncompressed as received): {_human(tot_b)}")
    du = _dir_size(ctx.settings.data_dir)
    console.print(f"data dir on disk: {_human(du)}  ({ctx.settings.data_dir})")
    t2 = Table("run", "source", "cmd", "status", "started", "requests", "rows", "notes")
    for r in ctx.ledger.runs(source, limit=15):
        t2.add_row(r["run_id"], r["source"], r["command"], r["status"] or "", (r["started_at"] or "")[:16],
                   str(r["n_requests"]), f"{r['n_rows'] or 0:,}", (r["notes"] or "")[:60])
    console.print(t2)


@catalog_app.command("build")
def catalog_build(data_dir: Optional[Path] = typer.Option(None, "--data-dir"), verbose: bool = typer.Option(False, "-v")):
    """Build the DuckDB catalog and export the data dictionary."""
    _setup_logging(verbose)
    from .catalog.build import build

    settings = Settings.load(data_dir)
    p = build(settings)
    console.print(f"catalog written to {p}")


@catalog_app.command("check")
def catalog_check():
    """Validate variables.yaml and crosswalk.csv."""
    from .catalog.variables import VariableRegistry

    reg = VariableRegistry()
    problems = reg.validate()
    xw = Crosswalk(registry=reg)
    bad = [k for k, e in xw.entries.items() if e.variable and e.variable not in reg]
    n_unmapped = sum(1 for e in xw.entries.values() if not e.variable)
    console.print(f"{n_unmapped} crosswalk entries are documented as intentionally unmapped")
    for p in problems:
        console.print(f"[red]{p}[/red]")
    for k in bad:
        console.print(f"[red]crosswalk {k} -> unknown variable[/red]")
    console.print(f"{len(reg.vars)} variables, {len(xw.entries)} crosswalk entries, {len(problems) + len(bad)} problems")


@app.command()
def report(data_dir: Optional[Path] = typer.Option(None, "--data-dir")):
    """Write docs/qa/report.md: coverage, landmark checks, hygiene (requires catalog build)."""
    from .catalog.qa import run as qa_run

    p = qa_run(Settings.load(data_dir))
    console.print(p.read_text())
    console.print(f"[green]written to {p}[/green]")


@app.command("watershed-precip")
def watershed_precip(
    rebuild: bool = typer.Option(False, "--rebuild", help="recompute every year, not only changed grid files"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
    verbose: bool = typer.Option(False, "-v"),
):
    """Precipitation averaged over each watershed (HUC8) in New Mexico: daily 1981 on, monthly before.

    Computed from the PRISM grids already in data/grids/prism (run `nmwater fetch prism` first) and written
    to data/parquet/derived/. Rebuild the catalog afterwards for the `watershed_precip` and `watersheds`
    views. Method, time convention and caveats are in nmwater/derived/watershed_precip.py and
    docs/reports/watershed-precipitation.md."""
    from .derived import watershed_precip as wp

    _setup_logging(verbose)
    st = Settings.load(data_dir)
    r = wp.update(st, rebuild=rebuild)
    console.print(f"{r['watersheds']} watersheds ({r['with_precip']} with enough of the grid), "
                  f"{r['years']} years computed, {r['rows']:,} rows")


@app.command("watershed-snow")
def watershed_snow(
    rebuild: bool = typer.Option(False, "--rebuild", help="recompute every day, not only the days not yet computed"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
    verbose: bool = typer.Option(False, "-v"),
):
    """Snow averaged over each watershed (HUC8) and each mountain range in New Mexico, daily, from the SNODAS grids.

    Computed from the SNODAS grids already in data/grids/snodas (run `nmwater fetch snodas` first) and written to data/parquet/derived/. The ranges (drawn where snow is usual)
    come from catalog/snow_ranges.yaml and are rebuilt when it or the SNODAS files they use change. A full pass over 22 years of days takes about five minutes: run it as a
    capped systemd unit. Method and caveats: nmwater/derived/watershed_snow.py and nmwater/derived/snow_ranges.py."""
    from .derived import watershed_snow as wsn

    _setup_logging(verbose)
    st = Settings.load(data_dir)
    r = wsn.update(st, rebuild=rebuild)
    console.print(f"{r['units']} watersheds and ranges, {r['days_added']} days added, {r['rows']:,} rows")


@app.command("export-site-data")
def export_site_data(
    river: Optional[list[str]] = typer.Option(None, "--river", help="Only these rivers (repeatable); the others are kept"),
    out: Optional[Path] = typer.Option(None, "--out", help="Bundle directory (default: <repo>/dist/site-data)"),
    no_social: bool = typer.Option(False, "--no-social", help="skip the 1200x630 share images"),
    no_csv: bool = typer.Option(False, "--no-csv", help="skip the CSV downloads (small test bundles)"),
    groundwater: bool = typer.Option(False, "--groundwater/--no-groundwater", help="include the groundwater section (not yet published)"),
    statewide_only: bool = typer.Option(False, "--statewide-only", help="only recompute the statewide drought, temperature, snowpack and flow files in the existing bundle (about 2 minutes)"),
    validate: bool = typer.Option(True, "--validate/--no-validate", help="check every file against docs/site-data/v2 schemas"),
    config: Optional[Path] = typer.Option(None, "--config", help="default: <repo>/config/river_reports.yaml"),
    data_dir: Optional[Path] = typer.Option(None, "--data-dir"),
):
    """Write the website's data bundle (JSON, SVG and CSV files, schema in docs/site-data). Safe to run from cron."""
    import yaml

    from .core.config import PROJECT_ROOT
    from .site.bundle import export

    s = Settings.load(data_dir)
    out = out or PROJECT_ROOT / "dist" / "site-data"
    config = config or PROJECT_ROOT / "config" / "river_reports.yaml"

    def load(name, default):
        p = PROJECT_ROOT / "config" / name
        return (yaml.safe_load(p.read_text()) or default) if p.exists() else default

    if statewide_only:
        import duckdb

        from .site.bundle import refresh_statewide

        con = duckdb.connect(str(s.duckdb_path), read_only=True)
        con.execute("SET TimeZone = 'UTC'")
        try:
            problems = refresh_statewide(con, out, s.data_dir / "grids", s.parquet_dir / "derived" / "statewide_snow_daily.parquet", csv=not no_csv)
        finally:
            con.close()
        if problems:
            console.print(f"[red]statewide refresh failed, previous files restored:[/red]\n  " + "\n  ".join(problems[:20]))
            raise typer.Exit(1)
        console.print(f"[green]statewide files refreshed in {out}[/green]")
        return

    cfg = (yaml.safe_load(config.read_text()) or {}) if config.exists() else {}
    entries, failed = export(s.duckdb_path, out, PROJECT_ROOT, s.data_dir / "grids",
                             s.parquet_dir / "reference" / "source=river_reports" / "huc8_climate.parquet", rivers=river, config=cfg,
                             river_notes=load("river_notes.yaml", {}), exclusions=load("river_exclusions.yaml", []),
                             descriptions=load("river_descriptions.yaml", {}), social=not no_social, csv=not no_csv, groundwater=groundwater)
    console.print(f"[green]{len(entries)} rivers in {out}[/green]" + (f"; [red]{len(failed)} failed: {', '.join(failed)}[/red]" if failed else ""))
    if validate:
        from .site.schema import validate_bundle

        problems = validate_bundle(out)
        if problems:
            for p in problems[:20]:
                console.print(f"[red]schema: {p}[/red]")
            raise typer.Exit(1)
        console.print("[green]bundle matches the schema[/green]")
    if failed:
        raise typer.Exit(1)


@app.command()
def query(sql: str, data_dir: Optional[Path] = typer.Option(None, "--data-dir")):
    """Run a SQL query against the DuckDB catalog."""
    import duckdb

    settings = Settings.load(data_dir)
    con = duckdb.connect(str(settings.duckdb_path), read_only=True)
    con.execute("SET TimeZone='UTC'")
    df = con.execute(sql).fetchdf()
    console.print(df.to_string(max_rows=200))


def _human(n: float | None) -> str:
    n = float(n or 0)
    if n < 0:
        return "-" + _human(-n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def _dir_size(p: Path) -> int:
    total = 0
    for f in p.rglob("*"):
        try:
            if f.is_file():
                total += f.stat().st_size
        except OSError:
            pass
    return total


if __name__ == "__main__":
    app()
