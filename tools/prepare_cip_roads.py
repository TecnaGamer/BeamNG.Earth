"""Extract early forecourt instructions from a dedicated offline road prebuild.

Only the data packs under bake/ are candidates for regional delivery. Optional
local reuse creates an ordinary revisit folder for a NEW cache on this same
machine. It contains game meshes and private, platform-specific working files.
Never distribute that folder, use an untrusted source or point at player data.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

import npyfirst  # noqa: F401
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import bakepack
import cippads
import geotiles
import revisit
import revisitpack
import roadassets
import surface


def current(root, kind):
    """Use the current, complete copy of each key, including verified asset neighbours."""
    seen = set()
    for index in sorted((root / "revisit" / "packs").glob("*.rix")):
        for raw, tag, *_ in revisitpack.entries_of(root, index.stem):
            if tag != revisitpack.kind_tag(kind) or raw in seen:
                continue
            seen.add(raw)
            key = raw.hex()
            item = revisit.load(root, kind, key)
            if not item:
                continue
            blobs, extra = item
            if extra is None or (isinstance(extra, dict) and revisit.UNTIL_KEY not in extra):
                yield key, blobs, extra


def records(root, kind):
    for key, blobs, extra in current(root, kind):
        if extra is None:
            continue
        if not blobs or any(not re.fullmatch(r"[a-zA-Z0-9_@.-]{1,200}", name) or name in (".", "..")
                            for name in blobs):
            raise ValueError("unsafe local road file name")
        prefix = "rg_" if kind == "roadsg" else "rs_@A@_"
        manifests = [n for n in blobs if n.startswith(prefix) and n.endswith(".json")]
        if len(manifests) != 1:
            raise ValueError("expected one tile manifest")
        tile = manifests[0][len(prefix):-5]
        if not re.fullmatch(r"g[0-9]+_[0-9]+_[0-9]+", tile) or geotiles.parse(tile)[0] != geotiles.Z:
            raise ValueError("bad tile key")
        if kind == "roadsg":
            info = extra.get("info") or {}
            if (not info.get("h") or info.get("complete") is False or info.get("photo_pending")
                    or info.get("picnic_pending") or f"rg_{tile}.skin.pkl" not in blobs):
                continue
            doc = json.loads(blobs[manifests[0]])
            if doc["key"] != tile or doc["h"] != info["h"]:
                raise ValueError("wrong content manifest")
        elif not extra.get("h"):
            continue
        yield tile, key, blobs, extra


def local_copy(stage, kind, key, blobs, extra, row=None):
    """Write metadata once. Existing verified assets can be linked on the same volume."""
    sources = {n: b.path for n, b in blobs.items() if isinstance(b, roadassets.Asset)}
    where, code = (None, None) if row is None else ((*row[4:], row[1]), row[0])
    if not revisit.store(stage, kind, key, dict(blobs), extra, where=where, code=code, sources=sources):
        raise OSError("could not keep local road files")
    got = revisit.load(stage, kind, key)
    if not got or got != (blobs, extra):
        raise ValueError("local road copy did not verify")


def local_photos(source, stage):
    """Transfer only finished adaptive base photos with original classes and a verified game texture."""
    from PIL import Image
    import terraincache

    def contents(parts):
        return {n: b.read() if isinstance(b, revisit.Side) else b for n, b in parts.items()}

    count = 0
    for key, blobs, extra in current(source, "basephoto"):
        photo, dds = blobs.get("photo"), blobs.get("base.dds")
        if (extra is not None or not isinstance(photo, revisit.Side) or not isinstance(dds, revisit.Side)
                or len(blobs.get("classes.v1", b"")) not in (1024 * 1024 // 4, 2048 * 2048 // 4)):
            continue
        if "photo.sha256" in blobs:
            with open(photo.path, "rb") as f:
                if hashlib.file_digest(f, "sha256").digest() != blobs["photo.sha256"]:
                    raise ValueError("changed base JPEG")
        with Image.open(photo.path, formats=("JPEG",)) as im:
            px = im.width
            if px not in (1024, 2048) or px != im.height:
                raise ValueError("invalid base photo dimensions")
            im.load()
        with open(dds.path, "rb") as f:
            header = f.read(88)
            if (f.seek(0, 2) != terraincache._bc7_bytes(px)
                    or not header.startswith(b"DDS ") or header[84:] != b"DX10"):
                raise ValueError("invalid base DDS")
            f.seek(0)
            if hashlib.file_digest(f, "sha256").digest() != blobs.get("dds.sha256"):
                raise ValueError("changed base DDS")
        if not revisit.store(stage, "basephoto", key, blobs):
            raise OSError("could not keep local base photo")
        got = revisit.load(stage, "basephoto", key)
        if not got or got[1] is not None or contents(got[0]) != contents(blobs):
            raise ValueError("local base photo did not verify")
        count += 1
    return count


def prepare(source, stage, local, *, photos=False):
    if photos and not local:
        raise ValueError("local photos require local reuse")
    rows = {}
    for path in sorted((source / "revisit" / "where").glob("*.tsv")):
        with path.open(encoding="utf-8") as f:
            for line in f:
                row = revisit.parse_where(line)
                if row and row[2] == "roadsg":
                    rows[row[3]] = row
    data = {}
    selected = set()
    counts = Counter()
    for tile, key, blobs, extra in records(source, "roadsg"):
        if key not in rows:
            continue
        if tile in selected:
            raise ValueError(f"mixed road variants for {tile}, use a single clean prebuild")
        selected.add(tile)
        pads = [[sid, rings] for sid, rings in extra.get("pads", [])
                if rings and not sid.startswith(("bus:", surface.FRONTAGE_PAD_PREFIX))]
        if pads:
            data[tile] = (key, pads)
            counts["forecourts"] += len(pads)
        if local:
            local_copy(stage, "roadsg", key, blobs, extra, rows[key])
        counts["content"] += 1
    if not selected:
        raise ValueError("no complete road content")
    if local:
        for tile, key, blobs, extra in records(source, "rskin"):
            if tile in selected:
                local_copy(stage, "rskin", key, blobs, extra)
                counts["skins"] += 1
        if photos:
            counts["photos"] = local_photos(source, stage)
        counts["local_bytes"] = sum(f.stat().st_size for f in (stage / "revisit").rglob("*") if f.is_file())
    dest = stage / bakepack.SUBDIR / cippads.FILE
    dest.parent.mkdir()
    writer = bakepack.Writer(str(dest))
    try:
        for tile, (key, pads) in sorted(data.items()):
            writer.add(tile, cippads.encode(tile, key, pads))
        writer.close(cippads.META)
    finally:
        writer.body.close()
    size = dest.stat().st_size
    pack = bakepack.Pack(str(dest), max_index=4 << 20)
    for tile, (key, pads) in data.items():
        if cippads.read(pack, size, tile, key) != pads:
            raise ValueError("forecourt verification failed")
    return dict(counts, tiles=len(data), bytes=size, sha256=hashlib.sha256(dest.read_bytes()).hexdigest())


def water(source, stage):
    """Only checked complete rasters of the current format, never endpoint sessions."""
    import cipwater
    import seacarve
    root = source / "seacarve" / f"v{seacarve.VERSION}"
    dest = stage / bakepack.SUBDIR / cipwater.FILE
    writer = bakepack.Writer(str(dest))
    try:
        for p in sorted(root.glob("*/*/*/*.cips")):
            k = cipwater.identity(str(p))
            if "-ep" in k or p.stat().st_size > cipwater.MAX_RECORD:
                continue
            record = p.read_bytes()
            seacarve._open_compact(str(p), record)
            writer.add(k, record)
        if not writer.items:
            raise ValueError("no complete compact water cells")
        count = writer.close(cipwater.META)
    finally:
        writer.body.close()
    pack = bakepack.Pack(str(dest), max_index=cipwater.MAX_INDEX)
    for k in pack.items:
        record = cipwater.find(stage, k)
        if not record:
            raise ValueError("water verification failed")
        seacarve._open_compact(k, record)
    with dest.open("rb") as f:
        return dict(cells=count, bytes=dest.stat().st_size, sha256=hashlib.file_digest(f, "sha256").hexdigest())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path, help="completed, trusted prebuild cache")
    p.add_argument("output", type=Path, help="new directory")
    p.add_argument("--local-reuse", action="store_true", help="also seed local road files, never for distribution")
    p.add_argument("--local-photos", action="store_true", help="also seed finished adaptive textures locally")
    p.add_argument("--water", action="store_true", help="also pack complete compact sea and lake cells")
    args = p.parse_args()
    if args.local_photos and not args.local_reuse:
        p.error("--local-photos requires --local-reuse")
    if args.output.exists() or args.source.resolve() in args.output.resolve().parents:
        p.error("choose a new directory outside the source")
    with tempfile.TemporaryDirectory(dir=args.output.parent) as d:
        stage = Path(d) / "region"
        stage.mkdir()
        try:
            report = prepare(args.source, stage, args.local_reuse, photos=args.local_photos)
            if args.water:
                report["water"] = water(args.source, stage)
        finally:
            revisitpack.reset()
        stage.rename(args.output)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
