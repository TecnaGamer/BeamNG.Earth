"""Build an offline, range-addressable road and elevation bundle from trusted
pre-generation caches. Never run against a player's cache. The destination
must be new. Publish only after checking coverage, sources and redistribution
rights. Nothing is uploaded by this tool.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

import build_cip_plans

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bakepack
import cipelevation
import cipplans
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


def build(runs, output, release, *, level=5, bbox=None, require_complete=False):
    """Stage the whole pair. A failed verification leaves no published bundle."""
    if output.exists():
        raise FileExistsError(output)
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
    ap.add_argument("--require-complete", action="store_true", help="fail if the requested area lacks a road plan")
    args = ap.parse_args()
    result = build(args.runs, args.output, args.release, level=args.level,
                   bbox=args.bbox, require_complete=args.require_complete)
    for part in ("plans", "elevation"):
        result[part].pop("ranges")
    print(json.dumps(result, indent=2))
