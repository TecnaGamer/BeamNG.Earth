"""Replay loose CIP records offline through the server's real range writer and reader.

Point at a single .../mapdata/raw/cip/RELEASE/BUILD/cells directory. Rebuild a
local BNWT fixture in a temporary directory. Never modify the input or publish it.
"""
import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path
from statistics import median
import sys
import tempfile
import time


def io_counts():
    try:
        values = dict(line.split(": ") for line in Path("/proc/self/io").read_text().splitlines())
        return {k: int(values[k]) for k in ("wchar", "syscw", "write_bytes")}
    except OSError:
        return {}


def measure(fn):
    before = io_counts()
    start, cpu = time.perf_counter(), time.process_time()
    fn()
    stats = dict(cpu_ms=(time.process_time() - cpu) * 1000, wall_ms=(time.perf_counter() - start) * 1000)
    stats.update({k: v - before[k] for k, v in io_counts().items()})
    return stats


def footprint(path):
    files = [p.stat() for p in path.rglob("*") if p.is_file()]
    result = dict(files=len(files), bytes=sum(s.st_size for s in files))
    if files and hasattr(files[0], "st_blocks"):
        result["allocated"] = sum(s.st_blocks * 512 for s in files)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cells", type=Path)
    parser.add_argument("--server-dir", type=Path, default=Path(__file__).resolve().parents[1] / "server")
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--mt-release", help="Mapterhorn CDN release used by the source build")
    parser.add_argument("--seed", type=Path, help="Also populate the tiles/ of a NEW, empty cells directory")
    parser.add_argument("--archive", type=Path, help="Export a private offline fixture to a fresh local CIP base")
    args = parser.parse_args()
    sys.path.insert(0, str(args.server_dir.resolve()))
    import cip
    import fast
    import mapcells
    import mtrelease
    import netfetch
    paths = sys.path.copy()
    from build_bnwt import PartWriter
    sys.path[:] = paths  # the builder puts this checkout's server first
    if args.mt_release:
        mtrelease.MT_CDN_RELEASE = args.mt_release
    index = json.loads((args.cells / "index.json").read_bytes())
    meta = {k: index[k] for k in ("format", "version", "release", "build")}
    release, build = meta["release"], meta["build"]
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[.][0-9]+", release) or not re.fullmatch("[a-f0-9]{16}", build):
        parser.error("expected a dated release and a 16-digit hexadecimal build")
    if index["inputs"]["code"] != cip.code_inputs(release):
        parser.error("source build differs from the server's settings (check --mt-release)")
    rows = {mapcells.CellKey(14, int(p.parent.name), int(p.stem)): p.read_bytes()
            for p in sorted(args.cells.glob("tiles/14/*/*.cip"))}
    if not rows or args.runs < 1:
        parser.error("need loose cells and at least one run")
    names = {k: [n for n, _, _ in cip.cell_sections(b)] if b else [] for k, b in rows.items()}
    batch = getattr(cip, "BATCH", False)

    def groups(k):
        layers = [n for n in names[k] if n.startswith("m:") and n != "m:places"]
        for i in range(0, len(layers), 4):
            yield layers[i:i + 4]
        yield [n for n in names[k] if n in ("z:lidar", "z:lidar.gaps")]

    def sweep():
        for k in rows:
            for group in groups(k):
                if not group:
                    continue
                if batch:
                    got = reader.many(k, group)
                    if len(got) != len(group):
                        raise RuntimeError(f"missing sections in {k}")
                else:
                    for n in group:
                        if reader.one(k, n) is None:
                            raise RuntimeError(f"missing {n} in {k}")

    def verify():
        digest = hashlib.sha256()
        for k, data in rows.items():
            if reader._cell_bytes(k, "demand") != data:
                raise RuntimeError(f"cell mismatch: {k}")
            digest.update(data)
            if not data:
                continue
            expected = cip.decode_cell(k, data)
            for i in range(0, len(names[k]), 4):
                group = names[k][i:i + 4]
                got = reader.many(k, group) if batch else {n: reader.one(k, n) for n in group}
                for name in group:
                    a, b = expected[name], got[name]
                    if isinstance(a, dict):
                        a, b = cip.arrays_section(a), cip.arrays_section(b)
                    if a != b:
                        raise RuntimeError(f"section mismatch: {k} {name}")
        return digest.hexdigest()

    with tempfile.TemporaryDirectory() as tmp:
        # Keep the original cell bytes, order by Hilbert id as the published archive does.
        out = Path(tmp) / f"cip{cip.FORMAT}" / release / build
        out.mkdir(parents=True)
        rects = [(k.x, k.y, k.x, k.y) for k in rows]
        writer = PartWriter(str(out), cip.ARCHIVE, meta, rects, cip.PART_MB << 20)
        for tid, data in sorted((fast._ef.pmt_tile_id(14, k.x, k.y), b) for k, b in rows.items() if b):
            writer.add(tid, data, False)
        doc = dict(meta, inputs=index["inputs"], archive=cip.ARCHIVE, coverage=rects, parts=writer.finish())
        (out / "cells.index.json").write_text(json.dumps(doc))
        results = dict(fill=[], read=[], revisit=[])
        for run in range(args.runs):
            reader = cip.Reader(str(Path(tmp) / str(run)), netfetch.Fetcher(offline=True),
                                release, base=tmp, build=build)
            try:
                arch = reader.archive().open("demand")
                tiles = Path(arch.dir) / "tiles"
                results["fill"].append(measure(lambda: reader.prefetch(rows)))
                if run == 0:
                    files = footprint(tiles)
                    checksum = verify()
                    if args.seed:
                        shutil.copytree(tiles, args.seed / "tiles")
                reader.clear_memory()
                reader._heads.clear()
                results["read"].append(measure(sweep))
                results["revisit"].append(measure(lambda: reader.prefetch(rows)))
            finally:
                reader.close()
        if args.archive:
            # The small benchmark index omits optional content. Restore the
            # original metadata for a separate offline WorldLab replay.
            index.update(coverage=rects, parts=doc["parts"])
            (out / "cells.index.json").write_text(json.dumps(index))
            for name in ("airports.csv.gz", "runways.csv.gz"):
                src = args.cells.parent / name
                if src.is_file():
                    shutil.copyfile(src, out / name)
            shutil.copytree(out, args.archive / out.relative_to(tmp))
        summary = {n: {k: round(median(r[k] for r in runs), 3) for k in runs[0]} for n, runs in results.items()}
        print(json.dumps(dict(release=release, build=build, cells=len(rows), sections=sum(map(len, names.values())),
                              sha256=checksum, runs=args.runs, batch=batch, packs=getattr(cip, "PACKS", False),
                              tiles=files, **summary), indent=2))


if __name__ == "__main__":
    main()
