"""Original tileable textures of Spain's own walls (no photo pixels) and their BeamNG materials.

    python3 tools/build_spanish_houses.py && python3 tools/mod_textures_dds.py

Surfaces the French kit (build_french_houses.py, shared with server/spainhouse_mesh.py) has not: adobe (Tierra de
Campos), ashlar (Salamanca's and Mallorca's dressed stone), slatewall (thin laid slabs: the "black architecture"),
azulejo (a tiled plinth, a geometric pattern of our own) and lime (whitewash over a rough wall); for the towns
(server/spaintown.py) esgrafiado (two-tone plaster, a flower pattern of our own), llibret (a louvred shutter) and toldo
(a balcony awning's stripes). 2.4 m a repeat. The railings, forja (wrought iron with scrolls) and barrote (plain bars),
and a crown's stone balusters, balaustre, are cut out by their alpha.
Integer noise and drawing only: the same pixels everywhere.
"""
import argparse
import json
from pathlib import Path

import build_french_houses as fr
import numpy as np
from PIL import Image

OUT = fr.OUT.with_name("es_houses")
VFS = fr.VFS.replace("fr_houses", "es_houses")
SIZE = fr.SIZE
SURFACES = ("adobe", "ashlar", "slatewall", "azulejo", "lime", "esgrafiado", "llibret", "toldo")
RAILS = ("forja", "barrote", "balaustre")   # cut out by their alpha: a balcony's railing is one quad (spaintown_mesh.py)
RAIL_M, RAIL_PX = (1.2, 1.0), (512, 512)    # a repeat: m along and up, pixels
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
    if kind == "esgrafiado":    # a five-petalled flower every 60 cm, staggered, on waving stems
        t, w = 128, 2 * np.pi / 128
        row = y // t
        u, v = ((x + (row % 2) * (t // 2)) % t - t / 2) / (t / 2), (y % t - t / 2) / (t / 2)
        r, a = np.hypot(u, v), np.arctan2(v, u)
        flower = (r < .30 + .16 * np.cos(5 * a)) & (r > .09)
        stem = np.abs(v - .55 * np.sin(x * w + np.pi * (row % 2))) < .055
        leaf = np.abs(np.hypot(np.abs(u) - .72, v * 1.9 - .45 * np.sign(u)) - .05) < .13
        return (np.where(flower | ((stem | leaf) & (r > .40)), 250, 214) + grain // 2 + blotch // 2).astype(np.int16)
    if kind == "llibret":       # slats 4.7 cm apart, each lit at its top edge
        k = y % 10
        return (np.where(k < 2, 96, 236 - 7 * k) + grain // 3).astype(np.int16)
    if kind == "toldo":
        return (np.where(x % 64 < 32, 246, 196) + grain // 3 - (y % 4 == 0) * 4).astype(np.int16)
    raise ValueError(kind)


def rail(kind):
    """A railing's coverage (float 0..1, RAIL_PX): bars, rails and, for forja, scrolls; repeats along."""
    (W, H), (wm, hm) = RAIL_PX, RAIL_M
    y, x = np.indices((H, W), dtype=np.float64)
    x, z = (x + .5) / W * wm, hm - (y + .5) / H * hm        # (m along, m up)
    px = wm / W
    cover = np.zeros((H, W))
    if kind == "balaustre":                 # turned posts 20 cm apart between a plinth and a coping
        d = np.abs((x + .1) % .2 - .1)
        belly = np.interp(z, (.12, .20, .34, .55, .70, .76, .84), (.055, .050, .072, .034, .036, .060, .060))
        return np.where((z < .12) | (z > .84), 1., np.clip((belly - d) / px + .5, 0, 1))

    def add(d, half):                       # (d: m from a line; antialiased over a pixel)
        np.maximum(cover, np.clip((half - d) / px + .5, 0, 1), out=cover)
    for at, half in ((.965, .030), (.05, .014)) + (((.80, .010),) if kind == "forja" else ()):
        add(np.abs(z - at), half)
    n = 10 if kind == "forja" else 11
    step = wm / n
    d = np.abs((x + step / 2) % step - step / 2)
    inside = (z > .05) & (z < (.80 if kind == "forja" else .95))
    add(np.where(inside, d, 1.), .0085 if kind == "forja" else .008)
    if kind == "forja":
        cell = 2 * step                     # (two bars' width: a ring over, a pair of scrolls in the belly)
        u = (x + cell / 2) % cell - cell / 2
        ring = (x + step) % cell - step
        add(np.abs(np.hypot(ring, z - .872) - .050), .007)
        for side in (-1, 1):
            for zc, turn in ((.27, 1), (.50, -1)):
                th = np.linspace(0, 2.2 * np.pi, 40)
                rad = .058 * (1 - th / th[-1] * .72)
                for a, b in zip(side * (.060 - rad * np.cos(th)), zc + turn * rad * np.sin(th)):
                    add(np.hypot(u - a, z - b), .0075)
        add(np.where(np.abs(z - .385) < .055, np.abs(np.abs(u) - .004), 1.), .010)
    return cover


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
    for kind in RAILS:
        a = (rail(kind) * 255 + .5).astype(np.uint8)
        rgba = np.concatenate([np.full(a.shape + (3,), 235, np.uint8), a[:, :, None]], axis=2)
        fr.save_png(Image.fromarray(rgba, "RGBA"), out / (kind + ".color.png"))
        name = "bne_es_house_" + kind
        materials[name] = dict(fr.material(name, {"baseColorMap": f"{VFS}/{kind}.color.png", "metallicFactor": .5,
                                                  "roughnessFactor": .55, "vertColor": True}),
                               alphaTest=True, alphaRef=90, doubleSided=True, castShadows=False)
    materials["bne_es_house_toldo"]["doubleSided"] = True
    (out / "main.materials.json").write_text(json.dumps(materials, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return materials


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    build(args.output)
    print("Spanish house materials and original textures:", args.output)
