#!/usr/bin/env python3
"""The puddle atlas (the road puddles' depth masks: server roadwear.puddle_chunks, material bne_puddle in
roadwear.materials.json, wetlook.lua's alpha threshold): drawn by the native earthfast.puddle_atlas_px (roadwear.rs
puddle_atlas: 4 x 4 cells, 4 shapes a row, the rows ever shallower; deterministic, integer-hashed value noise) and
written as the mod's lossless source (mod/texture_sources, WebP) with its manifest entry (install.py encodes it into
BC4). The texture as the game samples it goes to mod/tests/fixtures/puddle_atlas.json (every mip's texels, counted by
value after the BC4 round trip: the encoder writes 255 for some texels of 254 and less), for test_wetlook.lua.

  python3 tools/make_puddle_atlas.py [--size 512] [--preview OUT.png] [--values-only]
"""
import argparse
import io
import json
import os
import struct
import sys
import zlib

import numpy as np
from PIL import Image

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "server"))
import modtextures  # noqa: E402

REL = "levels/beamng_earth/art/shapes/beamngEarth/bne_puddle_o.data"

VALUES = os.path.join(ROOT, "mod", "tests", "fixtures", "puddle_atlas.json")


def bc4_levels(dds):
    """The texels (0..255, unrounded) of each mip of a DX10 BC4 DDS, as a graphics card decodes them."""
    h, w = struct.unpack("<II", dds[12:20])
    at, out = 148, []
    for _ in range(struct.unpack("<I", dds[28:32])[0]):
        bw, bh = (w + 3) // 4, (h + 3) // 4
        b = np.frombuffer(dds, np.uint8, bw * bh * 8, at).reshape(-1, 8)
        at += bw * bh * 8
        a, z = b[:, :1].astype(float), b[:, 1:2].astype(float)
        eight = np.hstack([a, z] + [((7 - i) * a + i * z) / 7 for i in range(1, 7)])
        six = np.hstack([a, z] + [((5 - i) * a + i * z) / 5 for i in range(1, 5)] + [a * 0, a * 0 + 255])
        bits = sum(b[:, 2 + k].astype(np.uint64) << np.uint64(8 * k) for k in range(6))
        idx = np.stack([(bits >> np.uint64(3 * i)) & np.uint64(7) for i in range(16)], 1).astype(int)
        px = np.take_along_axis(np.where(a > z, eight, six), idx, 1)
        out.append(px.reshape(bh, bw, 4, 4).transpose(0, 2, 1, 3).reshape(bh * 4, bw * 4)[:h, :w])
        w, h = max(1, w // 2), max(1, h // 2)
    return out


def write_values():
    """VALUES from the committed source: per mip the texels with a value of v - 1 < value <= v, v = 0..255."""
    entry = modtextures.manifest()[REL + ".dds"]
    with open(os.path.join(modtextures.SOURCES, *entry["source"].split("/")), "rb") as f:
        src = f.read()
    ef = modtextures.native()
    dds = bytes(ef.texture_dds(src, entry["format"], entry["role"], entry.get("derive", ""), 1))
    rows = [json.dumps(np.bincount(np.ceil(px - 1e-9).astype(int).ravel(), minlength=256).tolist(), separators=(",", ":"))
            for px in bc4_levels(dds)]
    with open(VALUES, "w", encoding="utf-8", newline="\n") as f:
        f.write('{"by": "tools/make_puddle_atlas.py", "source": "%s", "bytes": %d, "crc32": %d, "texdds": %s,\n "levels": [\n%s\n]}\n'
                % (entry["source"], len(src), zlib.crc32(src), json.dumps(ef.TEXDDS_ID), ",\n".join(rows)))
    print("wrote", VALUES)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--size", type=int, default=512)
    ap.add_argument("--preview", help="a PNG of the atlas")
    ap.add_argument("--values-only", action="store_true", help="only the fixture, from the source as it is")
    args = ap.parse_args()
    if args.values_only:
        return write_values()
    import fast
    fast.require(639, "puddle_atlas_px")
    px = np.asarray(fast._ef.puddle_atlas_px(args.size), np.uint8).reshape(args.size, args.size)
    img = Image.fromarray(px, "L").convert("RGB")
    if args.preview:
        img.save(args.preview)
    src = os.path.join(modtextures.SOURCES, *REL.split("/")) + ".webp"
    os.makedirs(os.path.dirname(src), exist_ok=True)
    b = io.BytesIO()
    img.save(b, "WEBP", lossless=True, quality=100, method=6, exact=True)
    with open(src, "wb") as f:
        f.write(b.getvalue())
    entries = modtextures.manifest()
    entries[REL + ".dds"] = {"source": REL + ".webp", "format": "BC4", "role": "data"}
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import mod_textures_dds
    mod_textures_dds.write_manifest(entries)
    print("wrote", src)
    write_values()


if __name__ == "__main__":
    main()
