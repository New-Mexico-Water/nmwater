"""Cut a small fixture bundle (a few rivers and all the precipitation watersheds, no CSVs) out of a full site data bundle.

    uv run python scripts/make_site_fixture.py dist/site-data ../newmexicowater/nmwater-web/fixtures/site-data rio-grande rio-tesuque pecos-river

The site repository commits the result so it builds and tests without the archive. CSV downloads are dropped
(they are the bulk of the size) and the summaries and manifest are rewritten to match, so the fixture still
conforms to docs/site-data/v2.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from nmwater.site.bundle import write_files_index
from nmwater.site.schema import validate_bundle


def cut_snow_rivers(base: Path, have: set[str]) -> None:
    """Keep only the river links of rivers in the fixture, in the snow index and in every unit's file, and drop the CSV listing."""
    for f in sorted(base.rglob("*.json")):
        o = json.loads(f.read_text())
        for w in o.get("watersheds", []) or ([o] if "rivers" in o else []):
            w["rivers"] = [r for r in w.get("rivers", []) if r["slug"] in have]
        if f.name == "index.json":
            o["files"]["csv"] = []
        f.write_text(json.dumps(o, separators=(",", ":"), ensure_ascii=False))


FIXTURE_BASINS = ["roswell", "mimbres", "rio-grande-albuquerque-and-belen", "rio-grande-taos-and-chama", "cloverdale"]          # a note-heavy one, a plain one, two reaches, an empty one


def cut_groundwater(src: Path, dst: Path, man: dict) -> None:
    """Copy the groundwater section into the fixture at `dst` with a few basins only, and set `man['groundwater']`."""
    block = dict(man["groundwater"])
    base, out = src / block["path"], dst / block["path"]
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    idx = json.loads((base / "index.json").read_text())
    idx["basins"] = [b for b in idx["basins"] if b["slug"] in FIXTURE_BASINS]
    have = {b["slug"] for b in idx["basins"]}
    idx["towns"] = [t for t in idx["towns"] if t["basin"] in have]
    idx["files"]["csv"] = block["files"]["csv"] = []
    fc = json.loads((base / "basins.geojson").read_text())
    fc["features"] = [f for f in fc["features"] if f["properties"]["slug"] in have]
    for name, o in (("index.json", idx), ("basins.geojson", fc)):
        (out / name).write_text(json.dumps(o, separators=(",", ":"), ensure_ascii=False))
    for sl in have:
        shutil.copytree(base / sl, out / sl)
    block.update(basins=len(have), wells=sum(b["read"] for b in idx["basins"]))
    man["groundwater"] = block


def main(src: Path, dst: Path, slugs: list[str]) -> int:
    man = json.loads((src / "manifest.json").read_text())
    keep = [e for e in man["rivers"] if e["slug"] in slugs]
    missing = sorted(set(slugs) - {e["slug"] for e in keep})
    if missing:
        print("not in the bundle:", ", ".join(missing))
        return 2
    if dst.exists():
        shutil.rmtree(dst)
    for e in keep:
        d = dst / e["path"]
        shutil.copytree(src / e["path"], d, ignore=shutil.ignore_patterns("*.csv", "social.png"))   # share images are large and not needed to test the pages
        s = json.loads((d / "summary.json").read_text())
        s["files"]["csv"] = []
        s["files"].pop("social", None)
        (d / "summary.json").write_text(json.dumps(s, separators=(",", ":"), ensure_ascii=False))
    if man.get("geo"):                                 # the shared state and county layers
        shutil.copytree(src / "geo", dst / "geo")
    if man.get("precipitation"):                       # every watershed, no CSVs; river links are cut down to the rivers kept
        pre = man["precipitation"]
        shutil.copytree(src / pre["path"], dst / pre["path"], ignore=shutil.ignore_patterns("*.csv"))
        have = {e["slug"] for e in keep}
        for f in sorted((dst / pre["path"]).rglob("*.json")):
            o = json.loads(f.read_text())
            if f.name == "index.json":
                for w in o["watersheds"]:
                    w["rivers"] = [r for r in w["rivers"] if r["slug"] in have]
                o["files"]["csv"] = []
            else:
                o["rivers"] = [r for r in o["rivers"] if r["slug"] in have]
            f.write_text(json.dumps(o, separators=(",", ":"), ensure_ascii=False))
        pre["files"]["csv"] = []
    if man.get("reservoirs"):                          # every reservoir; river links cut down to the rivers kept
        rs = man["reservoirs"]
        shutil.copytree(src / rs["path"], dst / rs["path"], ignore=shutil.ignore_patterns("*.csv"))
        have = {e["slug"] for e in keep}
        for f in sorted((dst / rs["path"]).rglob("*.json")):
            o = json.loads(f.read_text())
            if f.name == "index.json":
                for r in o["reservoirs"]:
                    r["rivers"] = [x for x in r["rivers"] if x["slug"] in have]
                o["files"]["csv"] = []
            else:
                o["rivers"] = [x for x in o["rivers"] if x["slug"] in have]
                o["files"]["csv"] = []
            f.write_text(json.dumps(o, separators=(",", ":"), ensure_ascii=False))
        rs["files"]["csv"] = []
    if man.get("snow"):                                # the snow section, no CSVs; river links cut down to the rivers kept
        sn = man["snow"]
        shutil.copytree(src / sn["path"], dst / sn["path"], ignore=shutil.ignore_patterns("*.csv"))
        have = {e["slug"] for e in keep}
        cut_snow_rivers(dst / sn["path"], have)
        sn["files"]["csv"] = []
    if man.get("statewide"):                           # the statewide figures, no CSVs
        sw = man["statewide"]
        shutil.copytree(src / sw["path"], dst / sw["path"], ignore=shutil.ignore_patterns("*.csv"))
        f = dst / sw["path"] / "index.json"
        o = json.loads(f.read_text())
        o["files"]["csv"] = []
        f.write_text(json.dumps(o, separators=(",", ":"), ensure_ascii=False))
        sw["files"]["csv"] = []
    if man.get("groundwater"):
        cut_groundwater(src, dst, man)
    man["rivers"] = keep
    rated = [e for e in keep if e["segments_rated"]]
    man["headlines"] = {"rivers": {"total": len(keep), "rated": len(rated),
                                   "with_segment_below_normal": sum(1 for e in rated if e["segments_below_normal"])}}
    (dst / "manifest.json").write_text(json.dumps(man, separators=(",", ":"), ensure_ascii=False))
    write_files_index(dst)
    problems = validate_bundle(dst)
    for p in problems:
        print("problem:", p)
    size = sum(f.stat().st_size for f in dst.rglob("*") if f.is_file())
    print(f"{len(keep)} rivers, {size / 1e6:.1f} MB in {dst}; {'does not conform' if problems else 'conforms to the schema'}")
    return 1 if problems else 0


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]))
