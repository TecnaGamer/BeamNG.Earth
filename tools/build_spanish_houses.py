"""Original tileable textures of Spain's own walls (no photo pixels) and their BeamNG materials.

    python3 tools/build_spanish_houses.py && python3 tools/mod_textures_dds.py

Surfaces the French kit (build_french_houses.py, shared with server/spainhouse_mesh.py) has not: adobe (Tierra de
Campos), ashlar (Salamanca's and Mallorca's dressed stone), slatewall (thin laid slabs: the "black architecture"),
azulejo (a tiled plinth, a geometric pattern of our own) and lime (whitewash over a rough wall). 2.4 m a repeat.
Integer noise and drawing only: the same pixels everywhere.
"""
import argparse
import json
from pathlib import Path

import npyfirst  # noqa: F401  (npyguard before numpy)
import build_french_houses as fr
import numpy as np
from PIL import Image

OUT = fr.OUT.with_name("es_houses")
VFS = fr.VFS.replace("fr_houses", "es_houses")
SIZE = fr.SIZE
SURFACES = ("adobe", "ashlar", "slatewall", "azulejo", "lime")
COURSES = (64, 80, 64, 96, 80, 64, 64)      # ashlar: the courses' heights (px, 213 a metre; they sum to SIZE)


def _courses(heights, y):
    """(course index, row inside it) of each pixel row."""
    top = np.concatenate(([0], np.cumsum(heights)))
    k = np.searchsorted(top, y, side="right") - 1
    return k, y - top[k]


def pixels(kind):
    """The surface's luminance (int16), or RGB for azulejo."""
    y, x = np.indices((SIZE, SIZE), dtype=np.int32)
    grain = fr.noise(x, y, 41).astype(np.int16) % 13 - 6
    blotch = fr.noise(x // 32, y // 32, 43).astype(np.int16) % 9
    if kind == "lime":          # (the wall under it shows as soft lumps, the brush as faint strokes)
        lump = sum(fr.noise(((x + i * 5) % SIZE) // 16, ((y + i * 3) % SIZE) // 11, 47).astype(np.int16) % 12
                   for i in range(4)) // 4
        return 236 + lump + grain // 3 - (fr.noise(x // 24, y // 2, 53).astype(np.int16) % 5 == 0) * 4
    if kind == "adobe":
        row = y // 32
        xx = x + (row % 2) * 32 + fr.noise(row * 0, row % 16, 3).astype(np.int32) % 12
        value = 196 + fr.noise(xx // 64 % 8, row, 7).astype(np.int16) % 34 + grain + blotch
        worn = fr.noise(x // 5, y // 5, 9).astype(np.int16) % 4
        value[(y % 32 < 3 + worn // 2) | (xx % 64 < 3)] -= 30
        straw = (fr.noise(x // 9, y // 2, 61) < 7) & (fr.noise(x, y // 2, 67) < 200)
        value[straw] += 26
        return value
    if kind == "ashlar":
        k, yy = _courses(COURSES, y)
        width = np.array([128, 170, 102, 170, 128, 256, 128])[k]        # (a course's blocks: whole ones round SIZE)
        n = np.maximum(SIZE // width, 1)
        u = (x + k * 53) % SIZE
        b = u * n // SIZE
        left = u - (b * SIZE + n - 1) // n
        value = 214 + fr.noise(b, k, 71).astype(np.int16) % 30 + grain // 2 + blotch // 2
        value[(yy < 2) | (left < 2)] = 158
        value[((yy == 2) | (left == 2))] += 10
        pit = fr.noise(x // 2, y // 2, 73) < 3
        value[pit] -= 28
        return value
    if kind == "slatewall":
        heights = [13, 17, 11, 15, 12, 18, 14, 12, 16] * 4
        heights.append(SIZE - sum(heights))
        k, yy = _courses(heights, y)
        step = 40 + fr.noise(k, k * 0, 79).astype(np.int32) % 60
        u = x + fr.noise(k * 0, k, 83).astype(np.int32)
        b = (u % SIZE) // step
        value = 168 + fr.noise(b, k, 89).astype(np.int16) % 74 + grain
        value += np.where(yy < 4, 14, 0) - np.where(yy > 9, 12, 0)
        value[(yy < 2) | ((u % SIZE) % step < 2)] = 66
        return value
    if kind == "azulejo":       # 16 x 16 cm tiles (4 to a motif): an eight-pointed star in a diagonal lattice
        t = 32
        mx, my = x % (2 * t) - t, y % (2 * t) - t
        ax, ay = np.abs(mx), np.abs(my)
        im = np.empty((SIZE, SIZE, 3), np.int16)
        im[:] = (238, 236, 226)
        star = (np.maximum(ax, ay) < 15) | (ax + ay < 21)
        im[(ax + ay > 2 * t - 15)] = (44, 84, 150)
        im[(ax + ay > 2 * t - 8)] = (214, 160, 58)
        im[np.abs(ax + ay - 34) < 2] = (58, 112, 84)
        im[star] = (44, 84, 150)
        im[(np.maximum(ax, ay) < 9) | (ax + ay < 13)] = (238, 236, 226)
        im[ax + ay < 7] = (214, 160, 58)
        im[(x % t < 1) | (y % t < 1)] = (196, 192, 180)
        return im + (grain // 4)[:, :, None] + (fr.noise(x // t, y // t, 97).astype(np.int16) % 9 - 4)[:, :, None]
    raise ValueError(kind)


def build(out=OUT):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    materials = {}
    for kind in SURFACES:
        px = np.clip(pixels(kind), 0, 255).astype(np.uint8)
        rgb = px if px.ndim == 3 else np.repeat(px[:, :, None], 3, axis=2)
        fr.save_png(Image.fromarray(rgb), out / (kind + ".color.png"))
        h = rgb.astype(np.int16).sum(2) // 3
        if kind == "azulejo":           # (glazed: only the joints have relief)
            y, x = np.indices((SIZE, SIZE))
            h = np.where((x % 32 < 1) | (y % 32 < 1), 150, 230).astype(np.int16)
        strength = 1 if kind == "lime" else 2
        nx = np.clip(128 + (np.roll(h, 1, 1) - np.roll(h, -1, 1)) * strength, 1, 254)
        ny = np.clip(128 - (np.roll(h, 1, 0) - np.roll(h, -1, 0)) * strength, 1, 254)
        normal = np.stack([nx, ny, np.full_like(nx, 255)], axis=2).astype(np.uint8)
        fr.save_png(Image.fromarray(normal), out / (kind + ".normal.png"))
        name = "bne_es_house_" + kind
        materials[name] = fr.material(name, {
            "baseColorMap": f"{VFS}/{kind}.color.png", "normalMap": f"{VFS}/{kind}.normal.png",
            "baseColorFactor": [1, 1, 1, 1], "metallicFactor": 0,
            "roughnessFactor": .25 if kind == "azulejo" else .9, "vertColor": True})
    (out / "main.materials.json").write_text(json.dumps(materials, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return materials


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    build(args.output)
    print("Spanish house materials and original textures:", args.output)
