"""Measure local terrain output on identical inputs, independent of driving cadence.

Use a private cache from a WorldLab control drive with normal revisit writes.
Existing files are only read. The results cover the second, cached copy of
the DDS and a separate synthetic block with a photo correction.
"""
import argparse
import contextlib
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
from unittest import mock

import numpy as np

from benchmark_cip_store import footprint, measure

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import revisit  # noqa: E402
import revisitpack  # noqa: E402
import surface  # noqa: E402
import terraincache  # noqa: E402


def texture_case(folder, sources):
    for i, (px, data) in enumerate(sources):
        blobs = {}
        terraincache.keep_pack(blobs, data, px)
        if not revisit.store(str(folder), "basephoto", f"{i:040x}", blobs):
            raise RuntimeError("could not save base texture, check BNE_REVISIT")


def verify_textures(folder, sources):
    for i, (px, data) in enumerate(sources):
        blobs, _ = revisit.load(str(folder), "basephoto", f"{i:040x}")
        if "base.dds" in blobs:
            actual = blobs["base.dds"].read()
        else:
            actual = terraincache.unpack_base(blobs["base.bc7x16"], px)
        if data != actual:
            raise ValueError(f"texture {i} differs")


def terrain_case(folder, grid, idx, photo):
    masks = surface.write_masks(idx, str(folder), "block", True)
    if terraincache.COMPACT_OUTPUT:
        with surface.defer_terrain() as job:
            name, mats = surface.write_ter(str(folder), "block.ter", grid, idx)
        surface.finish_terrain(str(folder), dict(job, ter=name, mats=mats, layers=masks), photo)
    else:
        surface.write_ter(str(folder), "block.ter", grid, idx)
        if not surface.photo_lawns(str(folder), "block.ter", masks, photo):
            raise ValueError("expected a photo correction")


def session(root):
    return root / "BeamNG.drive" / "current" / "temp" / "beamngEarth" / "s1"


def repeat_textures(root, sources, runs):
    """Measure a new session restoring the same already-cached DDS files.
    The original files are never linked into the benchmark."""
    rows = {"compact": [], "adaptive": []}
    cache = root / "cache"
    cache.mkdir()
    origin = session(root / "source")
    origin.mkdir(parents=True)
    for i, (px, data) in enumerate(sources):
        path = origin / f"{i}.dds"
        path.write_bytes(data)
        blobs = {}
        if not terraincache.keep_side(blobs, str(path), px, str(cache)):
            raise RuntimeError("expected a valid DDS and same-volume staging")
        if not revisit.store(str(cache), "basephoto", f"{i:040x}", blobs):
            raise RuntimeError("could not store adaptive texture")
    compact = root / "compact"
    with mock.patch.object(terraincache, "COMPACT_OUTPUT", True):
        texture_case(compact, sources)
    revisitpack.reset()
    for run in range(runs):
        for kind in (list(rows) if run % 2 == 0 else list(reversed(rows))):
            folder = session(root / f"{kind}-{run}")
            folder.mkdir(parents=True)
            photo = folder / "source.jpg"
            photo.touch()
            adaptive = kind == "adaptive"

            def restore():
                for i, (px, _) in enumerate(sources):
                    hit = revisit.load(str(cache if adaptive else compact), "basephoto", f"{i:040x}")
                    blobs = hit[0]
                    dst = str(folder / f"{i}.dds")
                    if adaptive:
                        terraincache.restore_side(blobs["base.dds"], blobs["dds.sha256"], dst, photo, px)
                    else:
                        revisit.place(terraincache.unpack_base(blobs["base.bc7x16"], px), dst)

            stats = measure(restore)
            stats["linked"] = 0
            for i, (_, expected) in enumerate(sources):
                path = folder / f"{i}.dds"
                if path.read_bytes() != expected:
                    raise ValueError(f"restored DDS {i} differs")
                stats["linked"] += int(path.samefile(origin / path.name))
                path.unlink()
            rows[kind].append(stats)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--repeat", action="store_true", help="compare only compact and adaptive DDS restoration")
    args = parser.parse_args()
    if args.runs < 1 or args.limit < 1:
        parser.error("runs and limit must be positive")
    sources = []
    sizes = {terraincache._bc7_bytes(px): px for px in (1024, 2048)}
    for p in sorted((args.cache / "revisit" / "basephoto").glob("*/*.base.dds")):
        px = sizes.get(p.stat().st_size)
        if px:
            sources.append((px, p.read_bytes()))
        if len(sources) >= args.limit:
            break
    if not sources:
        parser.error("no 1024 or 2048 px control DDS files under revisit/basephoto")
    if args.repeat:
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as cleanup:
            cleanup.callback(revisitpack.reset)
            rows = repeat_textures(Path(tmp), sources, args.runs)
        summary = {k: {n: round(median(row[n] for row in v), 3) for n in v[0]} for k, v in rows.items()}
        print(json.dumps(dict(runs=args.runs, textures=len(sources), verified=True, medians=summary), indent=2))
        return
    grid = np.arange(1024 ** 2, dtype=np.uint16).reshape(1024, 1024)
    idx = np.full(grid.shape, surface.LAWN, np.uint8)
    idx[200:230, :] = surface.ASPHALT
    photo = np.full((2048, 2048, 3), 120, np.uint8)
    photo[:, :1024, 1] = 200
    results = {}
    for i in range(args.runs):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as cleanup:
            cleanup.callback(revisitpack.reset)
            for compact in (False, True) if i % 2 == 0 else (True, False):
                with mock.patch.object(terraincache, "COMPACT_OUTPUT", compact):
                    for label, fn, inputs in (("textures", texture_case, (sources,)),
                                              ("terrain", terrain_case, (grid, idx, photo))):
                        folder = Path(tmp) / f"{label}-{int(compact)}"
                        if label == "terrain":
                            folder = session(folder)
                        folder.mkdir(parents=True)
                        stats = measure(lambda: fn(folder, *inputs))
                        stats.update(footprint(folder))
                        if label == "textures":
                            revisitpack.reset()
                            reads = measure(lambda: verify_textures(folder, sources))
                            results.setdefault(f"read-verify-{int(compact)}", []).append(reads)
                        else:
                            # Multiple game paths may now point at the same inode.
                            files = {(s.st_dev, s.st_ino): s for s in map(Path.stat, folder.iterdir())}
                            stats["unique_files"] = len(files)
                            if "allocated" in stats:
                                stats["allocated"] = sum(s.st_blocks * 512 for s in files.values())
                        results.setdefault(f"{label}-{int(compact)}", []).append(stats)
            a, b = (session(Path(tmp) / f"terrain-{j}") for j in (0, 1))
            if {p.name: p.read_bytes() for p in a.iterdir()} != {p.name: p.read_bytes() for p in b.iterdir()}:
                raise ValueError("terrain or mask mismatch")
    summary = {k: {n: round(median(row[n] for row in rows), 3) for n in rows[0]} for k, rows in results.items()}
    print(json.dumps(dict(runs=args.runs, textures=len(sources), verified=True, medians=summary), indent=2))


if __name__ == "__main__":
    main()
