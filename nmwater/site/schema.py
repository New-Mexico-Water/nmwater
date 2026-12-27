"""Validate a site data bundle against docs/site-data/v2 and check what a schema cannot say."""

from __future__ import annotations

import json

import pandas as pd
from pathlib import Path

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "docs" / "site-data" / "v2"
RIVER_FILES = {"summary.json": "summary", "flow.json": "flow", "normal.json": "normal", "drying.json": "drying",
               "quality.json": "quality", "watershed.json": "watershed", "notes.json": "notes"}


def load_schema(name: str) -> dict:
    return json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text())


def _validate(data, name: str, where: str) -> list[str]:
    from jsonschema import Draft202012Validator

    v = Draft202012Validator(load_schema(name))
    return [f"{where}: {'/'.join(str(p) for p in e.absolute_path) or '(root)'}: {e.message[:200]}" for e in sorted(v.iter_errors(data), key=str)[:8]]


def river_consistency(d: Path, summary: dict, files: dict[str, dict]) -> list[str]:
    """Things a schema cannot say: parallel arrays, referenced files, cited sources."""
    out: list[str] = []
    w = d.name
    f = files.get("flow")
    if f:
        n = len(f["weeks"])
        out += [f"{w}/flow.json: series {s['name']!r} has {len(s['v'])} values and {len(s['n'])} counts for {n} weeks"
                for s in f["series"] if len(s["v"]) != n or len(s["n"]) != n]
    nm = files.get("normal")
    if nm:
        n = len(nm["weeks"])
        out += [f"{w}/normal.json: segment {s['name']!r} arrays do not match {n} weeks" for s in nm["segments"]
                if len(s["cls"]) != n or len(s["pct"]) != n]
        out += [f"{w}/normal.json: gauge {g['name']!r} arrays do not match {n} weeks" for g in nm["gauges"]
                if any(len(g[k]) != n for k in ("mean_cfs", "p10", "p25", "p50", "p75", "p90", "cls"))]
    dr = files.get("drying")
    if dr:
        n = len(dr["years"])
        out += [f"{w}/drying.json: segment {s['name']!r} arrays do not match {n} years" for s in dr["segments"]
                if len(s["dry_days"]) != n or len(s["days_with_data"]) != n]
    ws = files.get("watershed")
    if ws:
        for s in ws["segments"]:
            p, dd, t, sn, dg = s["precipitation"], s["daily_precipitation"], s["temperature"], s["snow"], s["drought"]
            for label, a, b in (("precipitation", p["months"], [p["total_in"], p["normal_in"], p["days_counted"], p["complete"]]),
                                ("daily_precipitation", dd["dates"], [dd["inches"]]), ("temperature", t["months"], [t["anomaly_c"]]),
                                ("drought", dg["dates"], [dg["dsci"]])):
                if any(len(x) != len(a) for x in b):
                    out.append(f"{w}/watershed.json: {s['name']!r} {label} arrays differ in length")
            if any(len(x["inches"]) != len(sn["weeks_of_water_year"]) for x in sn["winters"]) or len(sn["median_2004_2025_in"]) != len(sn["weeks_of_water_year"]):
                out.append(f"{w}/watershed.json: {s['name']!r} snow arrays differ in length")
    # files named in the summary exist, tabs have their files, cited sources are defined
    for key, name in summary["files"].items():
        for fn in (name if isinstance(name, list) else [name]):
            if not (d / fn).exists():
                out.append(f"{w}: summary.files.{key} names {fn}, which is missing")
    needs = {"flow": "flow", "normal": "normal", "drying": "drying", "quality": "quality", "watershed": "watershed", "notes": "notes"}
    out += [f"{w}: tab {t!r} has no file" for t in summary["tabs"] if t in needs and needs[t] not in summary["files"]]
    ids = {s["id"] for s in summary["sources"]}
    cited = [n for sec in ("culture", "habitat", "users") for x in summary[sec] for n in x["sources"]]
    cited += [n for x in summary["description"]["background"] for n in x["sources"]]
    cited += [n for x in summary["acequias"]["items"] for n in x["sources"]]
    cited += [n for x in summary["reservoirs"] if x["note"] for n in x["note"]["sources"]]
    out += [f"{w}: statement cites source {n}, which is not in the source list" for n in sorted(set(cited) - ids)]
    if len(ids) != len(summary["sources"]) or ids != set(range(1, len(ids) + 1)):
        out.append(f"{w}: source ids are not 1..n")
    if "geo" not in summary["files"]:
        out.append(f"{w}: summary.files.geo is missing (the website draws the map from it)")
    return out


def precip_problems(root: Path, man: dict) -> list[str]:
    """The precipitation section: files against their schemas, parallel arrays, the map and the rivers it links to."""
    block = man.get("precipitation")
    if not block:
        return []
    base = root / block["path"]
    out: list[str] = []
    idx_path = base / block["files"]["index"]
    if not idx_path.exists():
        return [f"precipitation: {idx_path} is missing"]
    idx = json.loads(idx_path.read_text())
    out += _validate(idx, "precip_index", "precipitation/index.json")
    if out:
        return out
    rivers = {e["slug"] for e in man.get("rivers", [])}
    listed = {w["huc8"] for w in idx["watersheds"]}
    if len(listed) != len(idx["watersheds"]) or len(listed) != block["watersheds"]:
        out.append("precipitation: the manifest count and the index list differ")
    for w in idx["watersheds"]:
        h = w["huc8"]
        out += [f"precipitation/{h}: river {r['slug']} is not in the bundle" for r in w["rivers"] if r["slug"] not in rivers]
        f = base / h / "precip.json"
        if not f.exists():
            out.append(f"precipitation: {f} is missing")
            continue
        d = json.loads(f.read_text())
        bad = _validate(d, "precip_watershed", f"precipitation/{h}/precip.json")
        out += bad
        if bad:
            continue
        n = len(d["months"])
        if any(len(d[k]) != n for k in ("total_in", "normal_in", "days_counted", "complete")):
            out.append(f"precipitation/{h}: monthly arrays differ in length")
        if len(d["daily"]["dates"]) != len(d["daily"]["inches"]):
            out.append(f"precipitation/{h}: daily dates and inches differ in length")
        if d["stats"] != w["stats"]:
            out.append(f"precipitation/{h}: stats differ between index.json and precip.json")
    for h in sorted({p.name for p in base.iterdir() if p.is_dir()} - listed):
        out.append(f"precipitation: directory {h} is not listed in the index")
    return out


def snow_problems(root: Path, man: dict) -> list[str]:
    """The snow section: files against their schemas, the counts, the ranges' map, and rules a schema cannot state (a rating needs a usual, `little` has no class)."""
    block = man.get("snow")
    if not block:
        return []
    base = root / block["path"]
    ip = base / block["files"]["index"]
    if not ip.exists():
        return [f"snow: {ip} is missing"]
    idx = json.loads(ip.read_text())
    out = _validate(idx, "snow_index", "snow/index.json")
    if out:
        return out
    if (len(idx["watersheds"]), len(idx["ranges"]), len(idx["stations"])) != (block["watersheds"], block["ranges"], block["stations"]):
        out.append("snow: the manifest counts and the index lists differ")
    rivers = {e["slug"] for e in man.get("rivers", [])}
    classes = set(idx["classes"])
    units = idx["watersheds"] + idx["ranges"]
    names = [u["unit"] for u in units]
    if len(set(names)) != len(names):
        out.append("snow: a unit id repeats")

    def rating_rules(r: dict, where: str) -> list[str]:
        bad = []
        for k, x in r.items():
            if x["cls"] is not None and x["cls"] not in classes:
                bad.append(f"{where}: {k} class {x['cls']!r} is not one of the classes")
            if x["cls"] is not None and x["usual"] is None:
                bad.append(f"{where}: {k} is rated without a usual")
            if x["little"] and x["cls"] is not None:
                bad.append(f"{where}: {k} is marked little but has a class")
            if x["pct"] is not None and x["usual"] is None:
                bad.append(f"{where}: {k} has a percentile without a usual")
        return bad

    for u in units:
        w = f"snow/{u['unit']}"
        out += [f"{w}: river {r['slug']} is not in the bundle" for r in u.get("rivers", []) if r["slug"] not in rivers]
        out += rating_rules(u["ratings"], f"snow/index.json {u['unit']}")
        f = base / u["unit"] / "snow.json"
        if not f.exists():
            out.append(f"{w}: snow.json is missing")
            continue
        d = json.loads(f.read_text())
        bad = _validate(d, "snow_unit", f"{w}/snow.json")
        out += bad
        if bad:
            continue
        if d["ratings"] != u["ratings"] or d["kind"] != u["kind"] or d["name"] != u["name"]:
            out.append(f"{w}: index.json and snow.json disagree")
        out += rating_rules(d["ratings"], f"{w}/snow.json")
        if d["day_index"] > 0 and d["series"]["swe"]["this"][d["day_index"]] is None and u["ratings"]["swe"]["now"] is not None:
            out.append(f"{w}: the rating has a value for the model day but the series does not")
    gp = base / block["files"]["ranges"]
    if not gp.exists():
        out.append(f"snow: {gp} is missing")
    else:
        g = json.loads(gp.read_text())
        out += _validate(g, "geojson", "snow/ranges.geojson")
        if sorted(f["properties"]["id"] for f in g.get("features", [])) != sorted(r["unit"] for r in idx["ranges"]):
            out.append("snow: ranges.geojson and the index list different ranges")
    out += [f"snow: directory {p.name} is not listed in the index" for p in sorted(base.iterdir()) if p.is_dir() and p.name not in set(names)]
    return out


def _coords(c):
    if c and isinstance(c[0], (int, float)):
        yield c
    else:
        for x in c:
            yield from _coords(x)


def reservoir_problems(root: Path, man: dict) -> list[str]:
    """The reservoir section: files against their schemas, parallel arrays, the rivers it links to, and rules a schema cannot state."""
    block = man.get("reservoirs")
    if not block:
        return []
    base = root / block["path"]
    ip = base / block["files"]["index"]
    if not ip.exists():
        return [f"reservoirs: {ip} is missing"]
    idx = json.loads(ip.read_text())
    out = _validate(idx, "reservoir_index", "reservoirs/index.json")
    if out:
        return out
    rivers = {e["slug"] for e in man.get("rivers", [])}
    slugs = [r["slug"] for r in idx["reservoirs"]]
    if len(set(slugs)) != len(slugs) or len(slugs) != block["reservoirs"]:
        out.append("reservoirs: the manifest count and the index list differ, or a slug repeats")
    for r in idx["reservoirs"]:
        f = base / r["slug"] / "fill.json"
        if not f.exists():
            out.append(f"reservoirs: {f} is missing")
            continue
        d = json.loads(f.read_text())
        bad = _validate(d, "reservoir_fill", f"reservoirs/{r['slug']}/fill.json")
        out += bad
        if bad:
            continue
        w = f"reservoirs/{r['slug']}"
        n = len(d["daily"]["dates"])
        arrays = [k for k, v in d["daily"].items() if isinstance(v, list) and len(v) != n]
        if arrays:
            out.append(f"{w}: daily arrays differ in length: {', '.join(arrays)}")
        nh = len(d["history"]["dates"])
        short_h = [k for k, v in d["history"].items() if isinstance(v, list) and len(v) != nh]
        if short_h:
            out.append(f"{w}: history arrays differ in length: {', '.join(short_h)}")
        if [e["n"] for e in d["events"]] != list(range(1, len(d["events"]) + 1)):
            out.append(f"{w}: events are not numbered 1, 2, 3 in order")
        out += [f"{w}: event {e['n']} ends before it starts" for e in d["events"] if e["start"] and e["end"] and e["end"] < e["start"]]
        slugs_e = [e["slug"] for e in d["events"] if e["page"]]
        if len(set(slugs_e)) != len(slugs_e):
            out.append(f"{w}: two events with a page share a slug")
        out += [f"{w}: event {e['n']} has a page but no start date" for e in d["events"] if e["page"] and not e["start"]]
        for e in d["events"]:
            if not e["page"]:
                continue
            ef = base / r["slug"] / "events" / f"{e['slug']}.json"
            if not ef.exists():
                out.append(f"{w}: {ef} is missing")
                continue
            page = json.loads(ef.read_text())
            bad_e = _validate(page, "reservoir_event", f"reservoirs/{r['slug']}/events/{e['slug']}.json")
            out += bad_e
            if bad_e:
                continue
            nw = len(page["window"]["dates"])
            if nw == 0 or any(len(v) != nw for v in page["window"].values()):
                out.append(f"{w}/events/{e['slug']}: the window is empty or its arrays differ in length")
            if page["event"]["slug"] != e["slug"] or page["reservoir"]["slug"] != r["slug"]:
                out.append(f"{w}/events/{e['slug']}: names another event or reservoir")
        na = len(d["annual"]["years"])
        short = [k for k, v in d["annual"].items() if isinstance(v, list) and len(v) != na]
        if short:
            out.append(f"{w}: annual arrays differ in length: {', '.join(short)}")
        out += [f"{w}: river {x['slug']} is not in the bundle" for x in d["rivers"] if x["slug"] not in rivers]
        if d["measure"] == "storage_only" and (d["status"]["percent"] is not None or d["status"]["class"] or d["normal"]):
            out.append(f"{w}: a storage-only reservoir must not carry a percent, a rating or a normal")
        if d["status"]["class"] and not d["normal"]:
            out.append(f"{w}: rated without a normal")
        if d["normal"] and not all(f"normal_p{q}" in d["daily"] for q in (10, 25, 50, 75, 90)):
            out.append(f"{w}: has a normal but not its daily percentiles")
        if (d["status"]["class_floored"] and d["status"]["class"] != "normal"):
            out.append(f"{w}: class_floored but the class is not normal")
        if r["percent"] != d["status"]["percent"] or r["class"] != d["status"]["class"] or r["storage_af"] != d["status"]["storage_af"]:
            out.append(f"{w}: index.json and fill.json disagree on the latest values")
        for pth in d["files"]["csv"]:
            if not (base / r["slug"] / pth).exists():
                out.append(f"{w}: lists {pth}, which is missing")
    out += [f"reservoirs: directory {p.name} is not listed in the index" for p in sorted(base.iterdir()) if p.is_dir() and p.name not in slugs]
    return out


def statewide_problems(root: Path, man: dict) -> list[str]:
    """The statewide section: files against their schemas and the rules a schema cannot state (membership, sums, percents)."""
    block = man.get("statewide")
    if not block:
        return []
    base = root / block["path"]
    ip = base / block["files"]["index"]
    if not ip.exists():
        return [f"statewide: {ip} is missing"]
    idx = json.loads(ip.read_text())
    out = _validate(idx, "statewide_index", "statewide/index.json")
    if out:
        return out
    if sorted(m["id"] for m in idx["metrics"]) != sorted(block["metrics"]):
        out.append("statewide: the manifest and the index list different metrics")
    for m in idx["metrics"]:
        f = base / m["file"]
        if not f.exists():
            out.append(f"statewide: {f} is missing")
            continue
        d = json.loads(f.read_text())
        if m["id"] == "reservoirs":
            out += _reservoir_statewide(root, d, m)
        elif m["id"] == "drought":
            out += _drought_statewide(d, m)
        elif m["id"] == "temperature":
            out += _temperature_statewide(d, m)
        elif m["id"] == "snowpack":
            out += _snowpack_statewide(d, m)
        elif m["id"] == "flow":
            out += _flow_statewide(d, m)
        elif m["id"] == "flooding":
            out += _flooding_statewide(d, m)
    for pth in block["files"]["csv"]:
        if not (base / pth).exists():
            out.append(f"statewide: lists {pth}, which is missing")
    return out


def _flooding_statewide(d: dict, entry: dict) -> list[str]:
    out = _validate(d, "statewide_flooding", "statewide/flooding.json")
    if out:
        return out
    w, rank = "statewide/flooding.json", {None: 0, "minor": 1, "moderate": 2, "major": 3}
    g, h = d["gauges"], entry["headline"]
    if h["flooding"] != len(g) or h["checked"] != d["checked"] or h["now"] != sum(1 for x in g if x["current"]) or h["worst"] != (g[0]["category"] if g else None):
        out.append(f"{w}: the index headline does not match the gauges")
    if [rank[x["category"]] for x in g] != sorted((rank[x["category"]] for x in g), reverse=True):
        out.append(f"{w}: gauges are not listed worst first")
    for x in g:
        if rank[x["current"]] > rank[x["category"]]:
            out.append(f"{w}: {x['key']} is in a higher category now than its peak")
        lv, ps = x["levels_ft"][x["category"]], x["peak_stage_ft"]
        if lv is not None and ps is not None and ps < lv:
            out.append(f"{w}: {x['key']} peaked below the level of the category it reached")
        if x["last_time"] < x["peak_time"]:
            out.append(f"{w}: {x['key']} has a last reading before its peak")
    return out


def _flow_statewide(d: dict, entry: dict) -> list[str]:
    from ..derived.river_normal import classify

    out = _validate(d, "statewide_flow", "statewide/flow.json")
    if out:
        return out
    w = "statewide/flow.json"
    exits = {g["key"] for g in d["gauges"] if g["role"] == "exit"}
    keys = {g["key"] for g in d["gauges"]}
    if not set(d["members"]) <= exits:
        out.append(f"{w}: members are not all exit gauges")
    stale = {x["key"] for x in d["stale"]}
    if stale & set(d["members"]) or {g["key"] for g in d["gauges"] if g["stale"]} != stale:
        out.append(f"{w}: stale gauges are listed inconsistently with the members")
    if set(d["members"]) | stale != exits:
        out.append(f"{w}: every exit gauge must be a member or listed as stale")

    def rated(x: dict, where: str):
        if (x["normal_af"] is None) != (x["percentile"] is None) or (x["percentile"] is None) != (x["class"] is None) or (x["normal_af"] is None) != (x["percent_of_median"] is None):
            out.append(f"{where}: partly rated")
        elif x["percentile"] is not None:
            if classify(x["percentile"]) != x["class"]:
                out.append(f"{where}: class does not follow its percentile")
            if x["normal_af"] > 0 and abs(x["percent_of_median"] - 100 * x["volume_af"] / x["normal_af"]) > 0.05:
                out.append(f"{where}: percent of median is not volume over normal")

    def check(win: dict, end: str, members: list[str], label: str):
        if win["end"] != end:
            out.append(f"{w}: {label} does not end on {end}")
        if (pd.Timestamp(win["end"]) - pd.Timestamp(win["start"])).days + 1 != win["days"]:
            out.append(f"{w}: {label} start and end do not span {win['days']} days")
        got = [g["key"] for g in win["by_gauge"]]
        if not set(got) <= set(members):
            out.append(f"{w}: {label} has gauges that are not members")
        if win["complete"] != (set(got) == set(members)):
            out.append(f"{w}: {label} complete does not match its gauges")
        for g in win["by_gauge"]:
            rated(g, f"{w}: {label} {g['key']}")
            if abs(g["volume_af"] - g["mean_cfs"] * win["days"] * 1.983471) > max(1.0, 1e-6 * g["volume_af"]):
                out.append(f"{w}: {label} {g['key']} volume is not mean flow x days x 1.983471")
        t = win["total"]
        if win["complete"] != (t is not None):
            out.append(f"{w}: {label} has a total only when every gauge is present")
        if t is not None:
            rated(t, f"{w}: {label} total")
            if abs(t["volume_af"] - sum(g["volume_af"] for g in win["by_gauge"])) > max(1.0, 1e-6 * t["volume_af"]):
                out.append(f"{w}: {label} total is not the sum of its gauges")

    for win in d["windows"]:
        check(win, d["as_of"], d["members"], f"{win['days']}-day window")
    if d["water_year_to_date"]:
        check(d["water_year_to_date"], d["as_of"], d["members"], "water year to date")
    for win in d["entrance"] or []:
        check(win, d["entrance_as_of"], [k for k in keys if k not in exits], f"entrance {win['days']}-day window")
    days = [x["days"] for x in d["windows"]]
    if days != sorted(set(days)):
        out.append(f"{w}: windows are not unique and in order")
    h = d["history"]
    n = len(h["years"])
    if h["years"] != sorted(set(h["years"])) or len(h["total"]) != n or any(len(v) != n for v in h["by_gauge"].values()) or (h["entrance"] is not None and len(h["entrance"]) != n):
        out.append(f"{w}: history arrays differ in length or years are out of order")
    elif set(h["by_gauge"]) != set(d["members"]):
        out.append(f"{w}: history gauges are not the members")
    else:
        for i in range(n):
            vals = [h["by_gauge"][k][i] for k in d["members"]]
            if (h["total"][i] is None) != any(v is None for v in vals) or (h["total"][i] is not None and abs(h["total"][i] - sum(vals)) > 1.0):
                out.append(f"{w}: water year {h['years'][i]} total is not the sum of its gauges")
                break
    hd = entry["headline"]
    w30 = next((x for x in d["windows"] if x["days"] == hd.get("days")), None)
    if entry["as_of"] != d["as_of"] or w30 is None or hd.get("members") != len(d["members"]) or hd.get("stale") != len(d["stale"]) or \
            hd.get("volume_af") != (None if w30["total"] is None else w30["total"]["volume_af"]):
        out.append(f"{w}: index.json and the file disagree on the headline")
    return out


def _snowpack_statewide(d: dict, entry: dict) -> list[str]:
    out = _validate(d, "statewide_snowpack", "statewide/snowpack.json")
    if out:
        return out
    w, h, now = "statewide/snowpack.json", d["history"], d["latest"]
    n = len(h["season"]["dates"])
    if any(len(v) != n for k, v in h["season"].items() if isinstance(v, list)):
        out.append(f"{w}: season arrays differ in length")
    p = h["peaks"]
    if any(len(v) != len(p["water_years"]) for v in p.values()):
        out.append(f"{w}: peaks arrays differ in length")
    r = now["now"]
    if r["date"] != d["as_of"]:
        out.append(f"{w}: now is not as_of")
    for x in [r, *now["compare"]]:
        if x["in_season"] != (x["percent_of_median"] is not None):
            out.append(f"{w}: {x['date']} is in season only when it has a percent of median")
        if x["percent_of_median"] is not None and (x["median_in"] is None or x["median_in"] < d["min_median_in"] or abs(x["percent_of_median"] - 100 * x["swe_in"] / x["median_in"]) > 0.05):
            out.append(f"{w}: {x['date']} percent of median is not swe over its median (or the median is below the minimum)")
    days = [x["days"] for x in now["compare"]]
    if days != sorted(set(days)):
        out.append(f"{w}: compare days are not unique and in order")
    ls = now["last_season"]
    if ls["rank"] < 1 or ls["rank"] > ls["of"]:
        out.append(f"{w}: last season rank is outside 1..of")
    if ls["water_year"] != h["season"]["water_year"]:
        out.append(f"{w}: the season shown is not the last season")
    if abs(max((v for v in h["season"]["swe_in"] if v is not None), default=0) - ls["peak_swe_in"]) > 1e-3:
        out.append(f"{w}: the season's highest day is not the last season's peak")
    hd = entry["headline"]
    if entry["as_of"] != d["as_of"] or hd.get("swe_in") != r["swe_in"] or hd.get("in_season") != r["in_season"] or hd.get("percent_of_median") != r["percent_of_median"]:
        out.append(f"{w}: index.json and the file disagree on the headline")
    return out


def _temperature_statewide(d: dict, entry: dict) -> list[str]:
    from ..derived.river_normal import classify

    out = _validate(d, "statewide_temperature", "statewide/temperature.json")
    if out:
        return out
    w, h, now = "statewide/temperature.json", d["history"], d["latest"]
    for name, blk in h.items():
        n = len(next(iter(blk.values())))
        if any(len(v) != n for v in blk.values()):
            out.append(f"{w}: history {name} arrays differ in length")
    days = [x["days"] for x in now["windows"]]
    if days != sorted(set(days)):
        out.append(f"{w}: windows are not unique and in order")
    for x in now["windows"]:
        if x["window_end"] != d["as_of"]:
            out.append(f"{w}: the {x['days']}-day window does not end on as_of")
        if (x["normal_c"] is None) != (x["anomaly_c"] is None) or (x["percentile"] is None) != (x["class"] is None):
            out.append(f"{w}: the {x['days']}-day window is partly rated")
        elif x["anomaly_c"] is not None:
            if abs(x["anomaly_c"] - (x["mean_c"] - x["normal_c"])) > 0.01:
                out.append(f"{w}: the {x['days']}-day anomaly is not the mean minus the normal")
            if classify(x["percentile"]) != x["class"]:
                out.append(f"{w}: the {x['days']}-day class does not follow its percentile")
    a = h["annual"]
    if a["years"] != sorted(set(a["years"])):
        out.append(f"{w}: annual years are not unique and in order")
    if h["recent_daily"]["dates"] and h["recent_daily"]["dates"][-1] != d["as_of"]:
        out.append(f"{w}: the daily series does not end on as_of")
    hd = entry["headline"]
    if entry["as_of"] != d["as_of"] or any(hd.get(f"anomaly_{x['days']}_c") != x["anomaly_c"] or hd.get(f"class_{x['days']}") != x["class"] for x in now["windows"]):
        out.append(f"{w}: index.json and the file disagree on the headline")
    return out


def _drought_statewide(d: dict, entry: dict) -> list[str]:
    out = _validate(d, "statewide_drought", "statewide/drought.json")
    if out:
        return out
    w, h, now = "statewide/drought.json", d["history"], d["latest"]
    n = len(h["dates"])
    if any(len(h[k]) != n for k in ("dsci", "d0", "d1", "d2", "d3", "d4")):
        out.append(f"{w}: history arrays differ in length")
        return out
    if n != now["weeks"] or h["dates"][-1] != now["as_of"] or d["as_of"] != now["as_of"]:
        out.append(f"{w}: latest does not describe the last history week")
    if h["dates"] != sorted(set(h["dates"])):
        out.append(f"{w}: history dates are not strictly increasing")
    for i, dt in enumerate(h["dates"]):
        c = [h[k][i] for k in ("d0", "d1", "d2", "d3", "d4")]
        if any(a < b - 1e-6 for a, b in zip(c, c[1:])):
            out.append(f"{w}: {dt} categories are not cumulative (D0 >= D1 >= D2 >= D3 >= D4)")
            break
        if abs(sum(c) - h["dsci"][i]) > 1.5:
            out.append(f"{w}: {dt} DSCI {h['dsci'][i]} is not the sum of the categories {sum(c):.1f}")
            break
    if any(entry["headline"].get(k) != now[k] for k in ("dsci", "d0", "d1", "d2", "d3", "d4")) or entry["as_of"] != now["as_of"]:
        out.append(f"{w}: index.json and the file disagree on the headline")
    return out


def _reservoir_statewide(root: Path, d: dict, entry: dict) -> list[str]:
    out = _validate(d, "statewide_reservoirs", "statewide/reservoirs.json")
    if out:
        return out
    w = "statewide/reservoirs.json"
    g = d["groups"]
    parts = [k for name in ("supply", "flood_control", "dry", "owner_reported") if name in g for k in g[name]["keys"]]
    if len(parts) != len(set(parts)) or sorted(parts) != sorted(g["all"]["keys"]):
        out.append(f"{w}: the groups do not partition the members of 'all'")
    for name, e in g.items():
        if e["members"] != len(e["keys"]):
            out.append(f"{w}: group {name} counts {e['members']} members but lists {len(e['keys'])}")
        has_pct = name in ("supply", "flood_control")
        if has_pct and (e["capacity_af"] in (None, 0) or e["percent"] is None):
            out.append(f"{w}: group {name} needs a capacity and a percent")
        if not has_pct and (e["capacity_af"] is not None or e["percent"] is not None):
            out.append(f"{w}: group {name} must not carry a capacity or a percent (acre-feet only)")
        if has_pct and abs(e["percent"] - 100 * e["storage_af"] / e["capacity_af"]) > 0.01:
            out.append(f"{w}: group {name} percent is not storage / capacity")
        if abs(sum(x["storage_af"] for x in e["shares"]) - e["storage_af"]) > max(1.0, 1e-6 * e["storage_af"]) and not e["stale"]:
            out.append(f"{w}: group {name} shares do not add up to its storage")
    # The sums can only be compared when every group is stated on the same day as 'all'; a group that is one or two days ahead (a reservoir that reported later) has moved on, and a flood moves storage by hundreds of acre-feet in a day.
    same_day = all(e["as_of"] == g["all"]["as_of"] for e in g.values())
    if same_day and abs(g["all"]["storage_af"] - sum(g[k]["storage_af"] for k in g if k != "all")) > max(50.0, 1e-4 * g["all"]["storage_af"]) and not g["all"]["stale"]:
        out.append(f"{w}: 'all' storage is not the sum of the groups, although every group is stated on the same day")
    for name, h in d["history"].items():
        n = len(h["dates"])
        if any(len(v) != n for v in h.values()):
            out.append(f"{w}: history {name} arrays differ in length")
    r = d["recent_supply"]
    n = len(r["dates"])
    short = [k for k, v in r.items() if isinstance(v, list) and len(v) != n]
    if short:
        out.append(f"{w}: recent_supply arrays differ in length: {', '.join(short)}")
    if g["supply"].get("normal") and "normal_p50" not in r:
        out.append(f"{w}: supply has a normal but recent_supply has no band")
    if g["supply"].get("class") and not g["supply"].get("normal"):
        out.append(f"{w}: supply is rated without a normal")
    if entry["headline"]["storage_af"] != g["all"]["storage_af"] or entry["headline"].get("supply_storage_af") != g["supply"]["storage_af"]:
        out.append(f"{w}: index.json and the file disagree on the headline storage")
    slugs = set()
    ri = root / "reservoirs" / "index.json"
    if ri.exists():
        slugs = {x["key"] for x in json.loads(ri.read_text())["reservoirs"]}
        out += [f"{w}: member {k} is not a reservoir in the bundle" for k in g["all"]["keys"] if k not in slugs]
    return out


def geo_problems(root: Path, man: dict) -> list[str]:
    """geo/*.geojson and precipitation/watersheds.geojson: valid collections, inside the state, every in-state watershed drawn."""
    out: list[str] = []
    block = man.get("geo")
    if not block:
        return out
    b = block["bounds"]
    pad = 0.001

    def load(rel: str):
        p = root / rel
        if not p.exists():
            out.append(f"{rel} is missing")
            return None
        data = json.loads(p.read_text())
        bad = _validate(data, "geojson", rel)
        out.extend(bad)
        if bad:
            return None
        for f in data["features"]:
            for x, y, *_ in _coords(f["geometry"]["coordinates"]):
                if not (b["west"] - pad <= x <= b["east"] + pad and b["south"] - pad <= y <= b["north"] + pad):
                    out.append(f"{rel}: a coordinate ({x}, {y}) is outside the state's bounds")
                    return data
        return data

    state = load(block["state"])
    load(block["county_lines"])
    if state and not state["features"]:
        out.append(f"{block['state']} has no features")
    pre = man.get("precipitation")
    if pre and pre["files"].get("watersheds"):
        ws = load(f"{pre['path']}{pre['files']['watersheds']}")
        idx = json.loads((root / pre["path"] / pre["files"]["index"]).read_text()) if (root / pre["path"] / pre["files"]["index"]).exists() else {"watersheds": []}
        if ws:
            drawn = {f["properties"].get("huc8") for f in ws["features"]}
            missing = [w["huc8"] for w in idx["watersheds"] if w["nm_fraction"] > 0 and w["huc8"] not in drawn]
            if missing:
                out.append(f"precipitation/watersheds.geojson has no shape for {', '.join(missing[:5])}")
    return out


def files_problems(root: Path) -> list[str]:
    """files.json (optional): every listed file exists with the recorded size and SHA-256, and nothing in the bundle is unlisted."""
    f = root / "files.json"
    if not f.exists():
        return []
    import hashlib

    idx = json.loads(f.read_text())
    out = _validate(idx, "files", "files.json")
    if out:
        return out
    listed = {e["path"] for e in idx["files"]}
    for e in idx["files"]:
        p = root / e["path"]
        if not p.is_file():
            out.append(f"files.json lists {e['path']}, which is missing")
        elif p.stat().st_size != e["bytes"] or hashlib.sha256(p.read_bytes()).hexdigest() != e["sha256"]:
            out.append(f"files.json: {e['path']} does not match its recorded size or hash")
    out += [f"{p.relative_to(root).as_posix()} is in the bundle but not in files.json" for p in sorted(root.rglob("*"))
            if p.is_file() and p.name != "files.json" and p.relative_to(root).as_posix() not in listed][:10]
    return out


def groundwater_problems(root: Path, man: dict) -> list[str]:
    """The groundwater section: files against their schemas, and what a schema cannot say (counts add up, a median needs enough wells, the map and the index agree)."""
    block = man.get("groundwater")
    if not block:
        return []
    base = root / block["path"]
    ip = base / block["files"]["index"]
    if not ip.exists():
        return [f"groundwater: {ip} is missing"]
    idx = json.loads(ip.read_text())
    out = _validate(idx, "groundwater_index", "groundwater/index.json")
    if out:
        return out
    slugs = [b["slug"] for b in idx["basins"]]
    if len(set(slugs)) != len(slugs) or len(slugs) != block["basins"]:
        out.append("groundwater: basin slugs repeat or do not match the manifest count")
    if sum(b["read"] for b in idx["basins"]) != block["wells"]:
        out.append("groundwater: the basins' wells do not add up to the manifest count")
    gp = base / block["files"]["basins"]
    if not gp.exists():
        out.append(f"groundwater: {gp} is missing")
    else:
        fc = json.loads(gp.read_text())
        out += _validate(fc, "geojson", "groundwater/basins.geojson")
        if sorted(f["properties"]["slug"] for f in fc["features"]) != sorted(slugs):
            out.append("groundwater: basins.geojson and the index list different basins")
    out += [f"groundwater: town {t['name']!r} is in a basin the index does not list" for t in idx["towns"] if t["basin"] not in slugs][:5]
    for b in idx["basins"]:
        w = f"groundwater/{b['slug']}"
        f = base / b["slug"] / "groundwater.json"
        if not f.exists():
            out.append(f"{w}: groundwater.json is missing")
            continue
        d = json.loads(f.read_text())
        bad = _validate(d, "groundwater_basin", f"{w}/groundwater.json")
        if bad:
            out += bad
            continue
        if d["changes"] != b["changes"] or len(d["wells"]) != b["read"]:
            out.append(f"{w}: index.json and groundwater.json disagree")
        for k, c in b["changes"].items():
            if c["deeper"] + c["shallower"] + c["steady"] != c["wells"] or (c["median_ft"] is None) != (c["wells"] < idx["min_wells"]):
                out.append(f"{w}: the {k}-winter figures do not add up")
    out += [f"groundwater: directory {p.name} is not listed in the index" for p in sorted(base.iterdir()) if p.is_dir() and p.name not in set(slugs)]
    return out


def validate_bundle(root: Path) -> list[str]:
    """Problems found in the bundle at root (an empty list means it conforms)."""
    try:
        import jsonschema  # noqa: F401
    except ImportError:
        return ["jsonschema is not installed (uv sync), so the bundle was not validated"]
    problems: list[str] = []
    man_path = root / "manifest.json"
    if not man_path.exists():
        return [f"{man_path} is missing"]
    man = json.loads(man_path.read_text())
    problems += _validate(man, "manifest", "manifest.json")
    problems += precip_problems(root, man)
    problems += snow_problems(root, man)
    problems += groundwater_problems(root, man)
    problems += geo_problems(root, man)
    problems += reservoir_problems(root, man)
    problems += statewide_problems(root, man)
    problems += files_problems(root)
    for e in man.get("rivers", []):
        d = root / e["path"]
        if not d.is_dir():
            problems.append(f"manifest lists {e['slug']}, but {d} is missing")
            continue
        files = {}
        before = len(problems)
        for fn, name in RIVER_FILES.items():
            p = d / fn
            if not p.exists():
                continue
            data = json.loads(p.read_text())
            files[name] = data
            problems += _validate(data, name, f"{e['slug']}/{fn}")
        if "summary" not in files:
            problems.append(f"{e['slug']}: summary.json is missing")
            continue
        if len(problems) > before:                           # the cross-file checks assume the files match their schemas
            continue
        for g in files["summary"]["files"].get("geo", []):
            if g.endswith(".geojson") and (d / g).exists():
                fc = json.loads((d / g).read_text())
                bad = _validate(fc, "geojson", f"{e['slug']}/{g}")
                problems += bad
                if not bad:
                    problems += [f"{e['slug']}/{g}: feature {i} has no kind" for i, ft in enumerate(fc["features"]) if "kind" not in ft["properties"]][:5]
        try:
            problems += river_consistency(d, files["summary"], files)
        except (KeyError, TypeError, IndexError) as err:
            problems.append(f"{e['slug']}: consistency checks could not run ({type(err).__name__}: {err})")
    return problems


if __name__ == "__main__":
    import sys

    found = validate_bundle(Path(sys.argv[1] if len(sys.argv) > 1 else "dist/site-data"))
    for line in found:
        print(line)
    print(f"{len(found)} problem(s)" if found else "bundle matches the schema")
    sys.exit(1 if found else 0)
