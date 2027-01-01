"""Build an offline, range-addressable road and elevation bundle from trusted
pre-generation caches. Never run against a player's cache. The destination
must be new. Publish only after checking coverage, sources and redistribution
rights. Nothing is uploaded by this tool.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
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


def elevation(sources, dest, release, level=5):
    """Only complete, current mirror tiles, never raw stand-ins or national overlays."""
    if not mtrelease.release_ok(release):
        raise ValueError("invalid Mapterhorn release")
    version = f"v{dem.DECODED_VERSION}m{dem.MIRROR_GEN}"
    source = dem._source_cache_id(release, True)
    now = time.time_ns()
    todo = {}
    expired = 0
    for cache in sources:
        root = cache / "dem" / "decoded"
        for file in (root / version / source).glob("g[01]/*/*/*.f32z"):
            rel = file.relative_to(root).with_suffix("")
            z, x, y = map(int, rel.parts[-3:])
            if (not 0 <= z <= 24 or min(x, y) < 0 or max(x, y) >= 1 << z
                    or rel.parts[-3:] != (str(z), str(x), str(y))):
                raise ValueError(f"bad elevation key {rel}")
            stamp = file.stat().st_mtime_ns
            if not 0 <= now - stamp <= dem.MIRROR_MAX_AGE_S * 10**9:
                expired += 1
                continue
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
    return dict(file=cipelevation.FILE, release=release, tiles=len(details), expired=expired,
                duplicates=sum(len(v) - 1 for v in todo.values()), sha256=_sha(path),
                mirror_bytes=sum(d["mirror_bytes"] for d in details.values()),
                raw_bytes=len(details) * dem.TILE**2 * 4, packed_bytes=path.stat().st_size,
                index_bytes=pack.base, ranges=details)



def facts(runs, dest, level):
    """Combine complete facts without admitting conflicting duplicate identities."""
    todo = sorted(f for run in runs for f in (run / "cip-facts").glob("*.bin"))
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
            if kind not in ("ranges", "specs", "walls", "layer") or not re.fullmatch("[a-f0-9]{64}", key):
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


def build(runs, output, release, *, level=5, bbox=None, require_complete=False, zooms=(), ground_filter=None):
    """Stage the whole bundle. A failed verification leaves no published bundle."""
    if output.exists():
        raise FileExistsError(output)
    if bbox is not None and len(bbox) != 4:
        raise ValueError("expected S,W,N,E")
    if require_complete and not bbox:
        raise ValueError("--require-complete needs --bbox")
    if not runs or any(r.parent.name != "plans" for r in runs):
        raise ValueError("pass finished <cache>/plans/<run> directories")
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
        wanted = ({"%d_%d_%d" % tuple(k) for k in mapcells.cells_for_bbox(*bbox, max_cells=200000)}
                  if bbox else attempted)
        missing = sorted(wanted - complete)
        if require_complete and (missing or not wanted):
            raise ValueError(f"road coverage incomplete ({len(missing)} missing): {missing[:20]}")
        caches = sorted({run.parent.parent for run in runs})
        heights = elevation(caches, stage, release, level)
        result = dict(format=1, plans=plans, elevation=heights,
                      coverage=dict(requested=len(wanted), missing=missing, skipped_cells=sorted(attempted - complete)))
        if zooms:
            grids = check_grids(heights, bbox, zooms, ground_filter)
            result["coverage"]["elevation"] = grids
            if require_complete and any(v["missing"] or not v["requested"] for v in grids["zooms"].values()):
                raise ValueError("elevation coverage incomplete")
        info = facts(runs, stage, level)
        if info is not None:
            result["facts"] = info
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
    ap.add_argument("--elevation-zoom", action="append", type=int, choices=range(6, 17), default=[],
                    help="also check XYZ coverage at this zoom (repeatable)")
    ap.add_argument("--ground-filter", type=int, choices=(0, 1), help="filter to check with --elevation-zoom")
    ap.add_argument("--require-complete", action="store_true", help="require plans and any requested elevation grids")
    args = ap.parse_args()
    result = build(args.runs, args.output, args.release, level=args.level,
                   bbox=args.bbox, require_complete=args.require_complete,
                   zooms=args.elevation_zoom, ground_filter=args.ground_filter)
    for part in ("plans", "elevation"):
        result[part].pop("ranges")
    if "facts" in result:
        result["facts"].pop("ranges")
    print(json.dumps(result, indent=2))
