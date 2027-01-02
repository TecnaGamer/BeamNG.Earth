"""Export completed local CIP runs' eligible road plans to a single pack.

Use a dedicated pre-generation cache with BNGE_CIP_PLANS=1 and CIP enabled.
Pass finished directories under <cache>/plans. The output goes in the
destination cache's bake/ directory. Only use trusted, locally produced data.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import npyguard  # noqa: E402,F401
import numpy as np
import bakepack
import cip
import cipplans
import mapcells
import plancache


def road_cells(bbox, extra, *, limit=4096):
    """Keep the original anchor and elevation footprint when filling gaps from a drive."""
    cells = list(mapcells.cells_for_bbox(*bbox, max_cells=limit))
    if not cells:
        raise ValueError("empty region")
    seen = set(cells)
    for text in extra:
        key = mapcells.parse(text)
        if key.z != cells[0].z:
            raise ValueError(f"road cell must be at zoom {cells[0].z}")
        if key not in seen:
            if len(cells) >= limit:
                raise ValueError("too many road cells")
            seen.add(key)
            cells.append(key)
    return cells


def candidate(path):
    marker = path.with_suffix(".npz.complete")
    if not marker.is_file() or path.with_suffix(".npz.short").exists():
        return None
    if marker.stat().st_size > 4096 or path.stat().st_size > cipplans.MAX_CELL:
        raise ValueError(f"oversize plan: {path.name}")
    meta = json.loads(marker.read_bytes())
    identity = meta.get("cip_plan")
    if not identity:
        return None
    if not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{64}", identity):
        raise ValueError(f"invalid identity: {path.name}")
    return identity, meta


def record(path, level):
    item = candidate(path)
    if item is None:
        return None
    identity, meta = item
    key = mapcells.parse(path.stem)
    data = path.read_bytes()
    if (meta["schema"] != 3
            or meta["frames"] != plancache.FRAMES or meta["key"] != [key.z, key.x, key.y]
            or meta["signature"] != path.parent.name.split(".v")[0]
            or meta["sha256"] != hashlib.sha256(data).hexdigest()):
        raise ValueError(f"inconsistent plan: {path.name}")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if any(i.compress_type != zipfile.ZIP_STORED for i in archive.infolist()):
            raise ValueError("expected an uncompressed plan")
    with np.load(io.BytesIO(data), allow_pickle=False) as f:
        arrays = dict(f)
    encoded = cip.encode_cell(key, {cipplans.SECTION: arrays}, level)
    if len(encoded) > cipplans.MAX_CELL:
        raise ValueError("oversize encoded plan")
    restored = cipplans.decode((key.z, key.x, key.y), encoded)
    if arrays.keys() != restored.keys() or any(
            a.dtype != restored[k].dtype or a.shape != restored[k].shape or a.tobytes() != restored[k].tobytes()
            for k, a in arrays.items()):
        raise ValueError(f"lossy plan: {path.name}")
    plancache._restore(restored)
    return identity, cipplans.digest(identity, encoded) + encoded, len(data)


def build(run, cache, level=5, *, include=(), ranges=False):
    """Sort by identity, keeping only paths and digests in memory between cells."""
    start = time.perf_counter()
    dest = Path(cache) / bakepack.SUBDIR / cipplans.FILE
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = skipped = duplicates = 0
    todo = []
    for root in (run, *include):
        folder = Path(plancache.frames_dir(str(root)))
        if not folder.is_dir():
            raise ValueError(f"missing plan directory: {folder}")
        for src in folder.glob("*/*.npz"):
            item = candidate(src)
            if item is None:
                skipped += 1
            else:
                todo.append((item[0], src))
    seen = {}
    cells_by_id = {}
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp) / dest.name
        writer = bakepack.Writer(str(path))
        try:
            for expected, src in sorted(todo):
                item = record(src, level)
                if item is None or item[0] != expected:
                    raise ValueError(f"plan changed during export: {src.name}")
                identity, payload, size = item
                if identity in seen:
                    if seen[identity] != payload[:32]:
                        raise ValueError(f"conflicting plans: {src.name}")
                    duplicates += 1
                    continue
                seen[identity] = payload[:32]
                if ranges:
                    cells_by_id[identity] = src.stem
                writer.add(identity, payload)
                raw += size
            if not writer.items:
                raise ValueError("no eligible complete CIP plans in this run")
            cells = writer.close(cipplans.META)
        finally:
            writer.body.close()
        pack = bakepack.Pack(str(path), max_index=cipplans.MAX_INDEX)
        with path.open("rb") as f:
            sha256 = hashlib.file_digest(f, "sha256").hexdigest()
        report = dict(cells=cells, skipped=skipped, duplicates=duplicates, npz_bytes=raw,
                      packed_bytes=path.stat().st_size, index_bytes=pack.base, sha256=sha256, level=level)
        if ranges:
            # Absolute offsets include the container header. Each range includes
            # the 32-byte digest binding the BCIP section to its input identity.
            report["ranges"] = {k: dict(cell=cells_by_id[k], offset=pack.base + off, length=n)
                                for k, (off, n) in pack.items.items()}
        os.replace(path, dest)
    report["export_s"] = round(time.perf_counter() - start, 3)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--include-run", action="append", type=Path, default=[], help="additional finished run (repeatable)")
    parser.add_argument("--ranges", action="store_true", help="include per-cell byte ranges in the JSON report")
    parser.add_argument("--cache", type=Path, required=True, help="destination cache, replaces its local CIP plan pack")
    parser.add_argument("--level", type=int, choices=range(1, 20), default=5)
    args = parser.parse_args()
    print(json.dumps(build(args.run, args.cache, args.level, include=args.include_run, ranges=args.ranges), indent=2))
