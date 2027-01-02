"""Build an offline, range-addressable road and elevation bundle from trusted
pre-generation caches. Never run against a player's cache. The destination
must be new. Publish only after checking coverage, sources and redistribution
rights. Nothing is uploaded by this tool.
"""
import argparse
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

import npyfirst  # noqa: F401
import build_cip_plans

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bakepack
import cipelevation
import cipplans
import cipfacts
import dem
import fast
import mapcells
import mtrelease


def _sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _window(bbox):
    """Test exact tile intersections using the player's XYZ and longitude wrapping."""
    if bbox is None:
        return None
    if (len(bbox) != 4 or not all(math.isfinite(x) for x in bbox)
            or not -90 <= bbox[0] <= bbox[2] <= 90 or max(abs(bbox[1]), abs(bbox[3])) > 180):
        raise ValueError("invalid input bounds, expected S,W,N,E")
    by_zoom = {}

    def contains(cell):
        z = cell[0]
        if z not in by_zoom:
            by_zoom[z] = set(mapcells.cells_for_bbox(*bbox, z=z, max_cells=200000))
        return cell in by_zoom[z]

    return contains


def elevation(sources, dest, release, level=5, *, bounds=None, replay=None):
    """Only complete, current mirror tiles, never raw stand-ins or national overlays."""
    if not mtrelease.release_ok(release):
        raise ValueError("invalid Mapterhorn release")
    version = f"v{dem.DECODED_VERSION}m{dem.MIRROR_GEN}"
    source = dem._source_cache_id(release, True)
    now = time.time_ns()
    todo = {}
    included = _window(bounds)
    # A clean synthetic drive with the clipped pack can reveal requests
    # far outside the local box. Read only the relative mirror keys. The
    # trusted preparation caches remain the sole source of exported bytes.
    extra = set()
    if replay is not None:
        if included is None:
            raise ValueError("an elevation replay requires --elevation-bbox")
        root = replay / "dem" / "decoded" / version / source
        if not root.is_dir():
            raise ValueError("missing replay mirror for the requested release")
        extra = {p.relative_to(root).as_posix() for p in root.glob("g[01]/*/*/*.f32z") if p.is_file()}
    restored = set()
    expired = 0
    for cache in sources:
        root = cache / "dem" / "decoded"
        for file in (root / version / source).glob("g[01]/*/*/*.f32z"):
            rel = file.relative_to(root).with_suffix("")
            z, x, y = map(int, rel.parts[-3:])
            if (not 0 <= z <= 24 or min(x, y) < 0 or max(x, y) >= 1 << z
                    or rel.parts[-3:] != (str(z), str(x), str(y))):
                raise ValueError(f"bad elevation key {rel}")
            outside = included and not included((z, x, y))
            relative = file.relative_to(root / version / source).as_posix()
            if outside and relative not in extra:
                continue
            stamp = file.stat().st_mtime_ns
            if not 0 <= now - stamp <= dem.MIRROR_MAX_AGE_S * 10**9:
                expired += 1
                continue
            if outside:
                restored.add(relative)
            todo.setdefault(rel.as_posix(), []).append((stamp, file))
    if not todo:
        raise ValueError("no fresh packed mirror tiles for this release")
    path = dest / bakepack.SUBDIR / cipelevation.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = bakepack.Writer(str(path))
    details = {}
    try:
        for identity, files in sorted(todo.items()):
            first = None
            for stamp, file in sorted(files, reverse=True):
                with file.open("rb") as f:
                    data = f.read(cipelevation.MAX_TILE + 1)
                    if os.fstat(f.fileno()).st_mtime_ns != stamp:
                        raise ValueError("elevation changed during export")
                grid = cipelevation.unpack(data, dem.TILE)
                if first is not None:
                    if first.tobytes() != grid.tobytes():
                        raise ValueError(f"conflicting heights for {identity}")
                    continue
                first = grid
                encoded = fast._ef.f32_pack(grid.ravel(), level)
                if len(encoded) >= len(data):
                    encoded = data
                if cipelevation.unpack(encoded, dem.TILE).tobytes() != grid.tobytes():
                    raise ValueError(f"lossy elevation {identity}")
                body = cipelevation.STAMP.pack(stamp) + encoded
                record = cipelevation.digest(identity, body) + body
                writer.add(identity, record)
                details[identity] = dict(sha256=hashlib.sha256(record).hexdigest(), mtime_ns=stamp,
                                         mirror_bytes=len(data))
        writer.close(cipelevation.META)
    finally:
        writer.body.close()
    pack = bakepack.Pack(str(path), max_index=cipelevation.MAX_INDEX)
    for identity, (off, size) in pack.items.items():
        details[identity].update(offset=pack.base + off, length=size)
        if hashlib.sha256(pack.get(identity)).hexdigest() != details[identity]["sha256"]:
            raise ValueError("elevation range verification failed")
    report = dict(file=cipelevation.FILE, release=release, tiles=len(details), expired=expired,
                  duplicates=sum(len(v) - 1 for v in todo.values()), sha256=_sha(path),
                  mirror_bytes=sum(d["mirror_bytes"] for d in details.values()),
                  raw_bytes=len(details) * dem.TILE**2 * 4, packed_bytes=path.stat().st_size,
                  index_bytes=pack.base, ranges=details)
    if replay is not None:
        report["replay"] = dict(requested=len(extra), added=len(restored),
                                unavailable=len(extra - {k.split("/", 2)[2] + ".f32z" for k in details}))
    return report


def facts(runs, dest, level, *, bounds=None, sign_runs=()):
    """Combine complete facts without admitting conflicting duplicate identities."""
    included = _window(bounds)
    todo = [f for run in runs for f in (run / "cip-facts").glob("*.bin")
            if not included or included(mapcells.parse(f.name.split(".", 1)[0]))]
    # A sign worker also reads the eight adjacent road cells. Keep this
    # exception limited to the explicit supplemental runs and one ring.
    for run in sign_runs:
        for f in (run / "cip-facts").glob("*.bin"):
            name, kind, _ = f.name.split(".", 2)
            cell = mapcells.parse(name)
            if kind not in ("ranges", "specs") or cell.z != mapcells.ZOOM:
                raise ValueError("expected sign inputs only")
            if not included or included(cell) or any(included(n) for n in cell.neighbours()):
                todo.append(f)
    todo.sort()
    if not todo:
        return None
    path = dest / bakepack.SUBDIR / cipfacts.FILE
    writer = bakepack.Writer(str(path))
    details = {}
    cells = set()
    raw = 0
    try:
        for file in todo:
            cell, kind, key, checksum, _ = file.name.split(".")
            mapcells.parse(cell)
            if kind not in ("ranges", "specs", "walls", "layer", "shields", "source", "flow") or not re.fullmatch("[a-f0-9]{64}", key):
                raise ValueError("invalid road fact name")
            with file.open("rb") as f:
                data = f.read(cipfacts.MAX_FACT + 1)
            if hashlib.sha256(data).hexdigest() != checksum:
                raise ValueError("road fact checksum mismatch")
            if key in details:
                if (details[key]["source_sha256"], details[key]["cell"], details[key]["kind"]) != (checksum, cell, kind):
                    raise ValueError("conflicting road facts")
                continue
            record = cipfacts.encode(key, data, level)
            if cipfacts.decode(key, record) != data:
                raise ValueError("lossy road facts")
            writer.add(key, record)
            raw += len(data)
            cells.add(cell)
            details[key] = dict(cell=cell, kind=kind, source_sha256=checksum, sha256=hashlib.sha256(record).hexdigest())
        writer.close(cipfacts.META)
    finally:
        writer.body.close()
    pack = bakepack.Pack(str(path), max_index=cipfacts.MAX_INDEX)
    for key, (off, size) in pack.items.items():
        details[key].update(offset=pack.base + off, length=size)
        if hashlib.sha256(pack.get(key)).hexdigest() != details[key]["sha256"]:
            raise ValueError("road fact range verification failed")
    return dict(file=cipfacts.FILE, cells=len(cells), records=len(details), sha256=_sha(path),
                kinds=dict(Counter(item["kind"] for item in details.values())),
                raw_bytes=raw, packed_bytes=path.stat().st_size, index_bytes=pack.base, ranges=details)


def check_grids(heights, bbox, zooms, ground_filter):
    """Only the actual requested XYZs count, never parent tiles or another filter."""
    if not bbox or ground_filter not in (0, 1):
        raise ValueError("grid coverage requires --bbox and --ground-filter 0 or 1")
    prefix = f"g{ground_filter}/"
    present = {k.split("/", 2)[2] for k in heights["ranges"]}
    coverage = {}
    for z in sorted(set(zooms)):
        if not 6 <= z <= 16:
            raise ValueError("invalid elevation zoom")
        wanted = mapcells.cells_for_bbox(*bbox, z=z, max_cells=4096)
        missing = [str(k) for k in wanted if prefix + str(k) not in present]
        coverage[str(z)] = dict(requested=len(wanted), missing=missing)
    return dict(ground_filter=ground_filter, zooms=coverage)


def _profile(runs, release):
    """Refuse to combine coverage from different builds or switches.
    Older runs can still be exported together without a profile."""
    profiles = []
    for run in runs:
        path = run / "cip-profile.json"
        if not path.is_file():
            continue
        with path.open(encoding="utf-8") as f:
            item = json.load(f)
        if (not isinstance(item, dict) or item.get("elevation_release") != release
                or any(not isinstance(item.get(k), str) or not item[k] for k in ("plans", "code", "build", "map_release"))):
            raise ValueError("invalid preparation profile or elevation release")
        profiles.append(item)
    if not profiles:
        return None
    if len(profiles) != len(runs) or any(p != profiles[0] for p in profiles[1:]):
        raise ValueError("incompatible or missing preparation profiles")
    return profiles[0]


def add_extras(result, stage, extras):
    """Include just the public packs of a trusted prepare_cip_roads export.
    Check the entire payload is indexed. Never traverse the private revisit tree.
    """
    import cippads
    import cipwater
    for kind, module, limit in (("forecourts", cippads, 4 << 20), ("water", cipwater, cipwater.MAX_INDEX)):
        src = extras / bakepack.SUBDIR / module.FILE
        if kind == "water" and not src.exists():
            continue
        if src.is_symlink() or not src.is_file():
            raise ValueError(f"missing or invalid {kind} pack")
        dst = stage / bakepack.SUBDIR / module.FILE
        shutil.copyfile(src, dst)
        pack = bakepack.Pack(str(dst), max_index=limit)
        if pack.meta != module.META or not isinstance(pack.items, dict):
            raise ValueError(f"wrong {kind} pack")
        maximum = cippads.LIMIT + 4096 if kind == "forecourts" else cipwater.MAX_RECORD
        ranges = {}
        with dst.open("rb") as f:
            f.seek(pack.base)
            for key, (off, length) in sorted(pack.items.items(), key=lambda pair: pair[1][0]):
                if (type(off) is not int or type(length) is not int or off + pack.base != f.tell()
                        or not 36 < length <= maximum or (kind == "water" and "-ep" in key)):
                    raise ValueError(f"bad {kind} range")
                data = f.read(length)
                if len(data) != length:
                    raise ValueError(f"short {kind} pack")
                ranges[key] = dict(offset=off + pack.base, length=length, sha256=hashlib.sha256(data).hexdigest())
            if f.read(1):
                raise ValueError(f"unindexed {kind} payload")
        result[kind] = dict(file=module.FILE, index_bytes=pack.base, packed_bytes=dst.stat().st_size,
                            sha256=_sha(dst), ranges=ranges, records=len(ranges))
    # The reader ignores paint with stale road content keys. Catch a stale
    # companion here, before the first block needs an extra texture refresh.
    if result["forecourts"]["records"] and result.get("profile"):
        stamp = extras / "forecourts.json"
        if stamp.is_symlink() or not stamp.is_file() or stamp.stat().st_size > 1024:
            raise ValueError("missing forecourt build stamp, rerun prepare_cip_roads.py")
        expected = dict(code=result["profile"]["code"], sha256=result["forecourts"]["sha256"])
        if json.loads(stamp.read_text(encoding="utf-8")) != expected:
            raise ValueError("forecourt pack or road build mismatch, rebuild with the regional profile")
    # Older updaters must fail closed instead of skipping an unchanged companion.
    result["format"] = 2


def build(runs, output, release, *, level=5, bbox=None, require_complete=False, zooms=(), ground_filter=None,
          elevation_bbox=None, road_input_bbox=None, elevation_replay=None, extras=None, road_cells=(), sign_runs=()):
    """Stage the whole bundle. A failed verification leaves no published bundle."""
    if output.exists():
        raise FileExistsError(output)
    if bbox is not None and len(bbox) != 4:
        raise ValueError("expected S,W,N,E")
    if road_cells and not bbox:
        raise ValueError("--road-cell needs --bbox")
    if require_complete and not bbox:
        raise ValueError("--require-complete needs --bbox")
    sources = [*runs, *sign_runs]
    if sign_runs and road_input_bbox is None:
        raise ValueError("--sign-input-run requires --road-input-bbox")
    if not runs or any(r.parent.name != "plans" for r in sources):
        raise ValueError("pass finished <cache>/plans/<run> directories")
    profile = _profile(sources, release)
    if sign_runs and profile is None:
        raise ValueError("sign inputs require preparation profiles")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "bundle"
        plans = build_cip_plans.build(runs[0], stage, level, include=runs[1:], ranges=True)
        plans.pop("export_s")
        plans["file"] = cipplans.FILE
        with (stage / bakepack.SUBDIR / cipplans.FILE).open("rb") as f:
            for item in plans["ranges"].values():
                f.seek(item["offset"])
                data = f.read(item["length"])
                item["sha256"] = hashlib.sha256(data).hexdigest()
        complete = {r["cell"] for r in plans["ranges"].values()}
        attempted = {f.stem for run in runs for f in run.glob("*/*/*/*.npz")}
        wanted = ({"%d_%d_%d" % tuple(k) for k in build_cip_plans.road_cells(bbox, road_cells, limit=200000)}
                  if bbox else attempted)
        missing = sorted(wanted - complete)
        if require_complete and (missing or not wanted):
            raise ValueError(f"road coverage incomplete ({len(missing)} missing): {missing[:20]}")
        caches = sorted({run.parent.parent for run in runs})
        heights = elevation(caches, stage, release, level, bounds=elevation_bbox, replay=elevation_replay)
        result = dict(format=1, plans=plans, elevation=heights,
                      coverage=dict(requested=len(wanted), missing=missing, skipped_cells=sorted(attempted - complete)))
        if profile is not None:
            result["profile"] = profile
        if zooms:
            grids = check_grids(heights, bbox, zooms, ground_filter)
            result["coverage"]["elevation"] = grids
            if require_complete and any(v["missing"] or not v["requested"] for v in grids["zooms"].values()):
                raise ValueError("elevation coverage incomplete")
        if elevation_bbox is not None or road_input_bbox is not None:
            result["input_bounds"] = dict(elevation=elevation_bbox, facts=road_input_bbox)
        if sign_runs:
            result["input_bounds"]["sign_neighbour_rings"] = 1
        info = facts(runs, stage, level, bounds=road_input_bbox, sign_runs=sign_runs)
        if info is not None:
            result["facts"] = info
        if extras is not None:
            add_extras(result, stage, extras)
        (stage / "manifest.json").write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        stage.rename(output)
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--release", required=True, help="pinned Mapterhorn release")
    ap.add_argument("--level", type=int, choices=range(1, 20), default=5)
    ap.add_argument("--bbox", type=lambda s: tuple(map(float, s.split(","))), help="road coverage S,W,N,E")
    ap.add_argument("--road-cell", action="append", default=[], metavar="Z/X/Y",
                    help="also check this road cell in the coverage report (repeatable)")
    ap.add_argument("--elevation-bbox", type=lambda s: tuple(map(float, s.split(","))),
                    help="export only elevation tiles intersecting S,W,N,E (include a margin for neighbouring inputs)")
    ap.add_argument("--elevation-replay", type=Path,
                    help="also include prepared grids requested by a clean, dedicated WorldLab cache")
    ap.add_argument("--road-input-bbox", type=lambda s: tuple(map(float, s.split(","))),
                    help="export only road facts intersecting S,W,N,E, retaining all complete plans")
    ap.add_argument("--sign-input-run", action="append", type=Path, default=[],
                    help="add specs and ranges from a sign-only run within one cell of --road-input-bbox (repeatable)")
    ap.add_argument("--elevation-zoom", action="append", type=int, choices=range(6, 17), default=[],
                    help="also check XYZ coverage at this zoom (repeatable)")
    ap.add_argument("--ground-filter", type=int, choices=(0, 1), help="filter to check with --elevation-zoom")
    ap.add_argument("--extras", type=Path, help="trusted prepare_cip_roads output with forecourts and optional water")
    ap.add_argument("--require-complete", action="store_true", help="require plans and any requested elevation grids")
    args = ap.parse_args()
    result = build(args.runs, args.output, args.release, level=args.level,
                   bbox=args.bbox, require_complete=args.require_complete,
                   zooms=args.elevation_zoom, ground_filter=args.ground_filter,
                   elevation_bbox=args.elevation_bbox, road_input_bbox=args.road_input_bbox,
                   elevation_replay=args.elevation_replay, extras=args.extras, road_cells=args.road_cell,
                   sign_runs=args.sign_input_run)
    for part in ("plans", "elevation"):
        result[part].pop("ranges")
    for part in ("facts", "forecourts", "water"):
        if part in result:
            result[part].pop("ranges")
    print(json.dumps(result, indent=2))
