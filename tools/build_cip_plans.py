"""Export a completed local CIP run's eligible road plans to a single pack.

Use a dedicated pre-generation cache with BNGE_CIP_PLANS=1 and CIP enabled.
Pass one finished directory under <cache>/plans. The output goes in the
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


def record(path, level):
    marker = path.with_suffix(".npz.complete")
    if not marker.is_file() or path.with_suffix(".npz.short").exists():
        return None
    if marker.stat().st_size > 4096 or path.stat().st_size > cipplans.MAX_CELL:
        raise ValueError(f"oversize plan: {path.name}")
    meta = json.loads(marker.read_bytes())
    identity = meta.get("cip_plan")
    if not identity:
        return None
    key = mapcells.parse(path.stem)
    data = path.read_bytes()
    if (not re.fullmatch("[0-9a-f]{64}", identity) or meta["schema"] != 3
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


def build(run, cache, level=5):
    start = time.perf_counter()
    dest = Path(cache) / bakepack.SUBDIR / cipplans.FILE
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = skipped = 0
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp) / dest.name
        writer = bakepack.Writer(str(path))
        try:
            for src in sorted(Path(plancache.frames_dir(str(run))).glob("*/*.npz")):
                item = record(src, level)
                if item is None:
                    skipped += 1
                    continue
                identity, payload, size = item
                if identity in writer.items:
                    raise ValueError("duplicate plan identity")
                writer.add(identity, payload)
                raw += size
            if not writer.items:
                raise ValueError("no eligible complete CIP plans in this run")
            cells = writer.close(cipplans.META)
        finally:
            writer.body.close()
        bakepack.Pack(str(path), max_index=cipplans.MAX_INDEX)
        os.replace(path, dest)
    return dict(cells=cells, skipped=skipped, npz_bytes=raw, packed_bytes=dest.stat().st_size,
                level=level, export_s=round(time.perf_counter() - start, 3))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--cache", type=Path, required=True, help="destination cache, replaces its local CIP plan pack")
    parser.add_argument("--level", type=int, choices=range(1, 20), default=5)
    args = parser.parse_args()
    print(json.dumps(build(args.run, args.cache, args.level), indent=2))
