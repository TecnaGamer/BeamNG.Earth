"""Textures and BeamNG materials of the Indian house models (server/indiahouse_mesh.py): photographs and script-drawn maps.

Writes art/shapes/beamngEarth/in_houses/main.materials.json and the textures' PNGs; run tools/mod_textures_dds.py
afterwards so only the .webp sources and their textures.json entries stay (server/tests/test_mod_textures.py).
No host fonts, downloads or random state. The script-drawn maps are not promised to be the same to the last bit on
every machine (the window atlas goes through numpy's exp, sin and arctan2, the PNG and webp bytes through the installed
libraries); server/tests/test_india_houses.py compares them with the shipped files by PSNR.

Texture file names are stable on purpose. plaster, cement, brick, shutter, terrace, tiles, stone and wood (PHOTO) are AI-made photographic
textures (OpenAI image generation, made seamless by period-cropping and edge blending, see CREDITS.md). Their colour
maps live only as the committed sources mod/texture_sources/.../in_houses/<name>.color.webp: this tool reads them back,
re-emits the PNG unchanged and derives the normal map from their luminance, at NORMAL_PHOTO_PX (the luminance
averaged down to it: a 1024 px normal map was as big as its colour map and added no detail the surface needs, the folder
was 25 MB); where a source is missing it draws the grey procedural placeholder below instead. The houses tint every surface by vertex colour (the distemper colour), so
those colour maps are hue-neutral, averaging the placeholder's grey; brick keeps the photo's own red (its tints are
near white). Scale:
    plaster.color   2.5 m per repeat     cement.color    2.5 m          brick.color    1.40 m
    shutter.color   1.17 m tall (horizontal slats, any width)     terrace.color   3.0 m
    (the same constants: indiahouse_mesh.UV_M)
    tiles.color     0.9 m (2 x 2 checker of beige and maroon glazed tiles)   stone.color   1.5 m (stone cladding)
    wood.color      1.2 m tall (8 horizontal planks, any width)   (tiles, stone and wood carry their own colour like brick)
    window.color    a 2 x 2 atlas of one window each (a cell is the whole window, about 1.25 x 1.3 m): top left plain
                    MS bars, top right bars with a segmental arch and fan above, bottom left a sliding aluminium
                    window, bottom right a wood-framed window with louvred shutters (script-drawn, not PHOTO;
                    the houses draw it untinted, white vertex colour)
    concrete.color  2.4 m (512 px)       door.color      one door leaf (u, v = 0..1 over 0.92 x 2.1 m)
    tank.color      1.22 m high (v up the ribs), u once round the tank
Materials: bne_in_house_ plaster cement brick shutter terrace tiles stone wood concrete door tank (textured), grill glass (flat).
"""
import argparse
import json
import os
from pathlib import Path
import uuid

try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:
    pass
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/in_houses"
VFS = "/levels/beamng_earth/art/shapes/beamngEarth/in_houses"
# name: (pixels, normal-map strength, roughness, metallic)
SURFACES = {"plaster": (1024, 1, .9, 0.), "cement": (1024, 2, .92, 0.), "brick": (1024, 3, .88, 0.),
            "shutter": (1024, 3, .5, .55), "terrace": (1024, 2, .93, 0.), "concrete": (512, 2, .9, 0.),
            "door": (512, 3, .6, .2), "tank": (512, 2, .42, 0.),
            "tiles": (512, 2, .3, 0.), "stone": (512, 3, .85, 0.), "wood": (512, 2, .6, 0.),
            "window": (1024, 4, .35, .25)}
PHOTO = ("plaster", "cement", "brick", "shutter", "terrace", "tiles", "stone", "wood")
NORMAL_PHOTO_PX = 512       # the normal maps of the photographic textures (their colour maps stay as photographed)
SOURCES = ROOT / "mod/texture_sources/levels/beamng_earth/art/shapes/beamngEarth/in_houses"
FLAT = {"grill": (.42, .75), "glass": (.12, .05)}      # name: (roughness, metallic)


def noise(x, y, seed=0):
    n = np.multiply(np.asarray(x, np.uint32), np.uint32(374761393), dtype=np.uint32) ^ \
        np.multiply(np.asarray(y, np.uint32), np.uint32(668265263), dtype=np.uint32)
    n ^= np.uint32(seed)
    n = np.multiply(n ^ (n >> 13), np.uint32(1274126177), dtype=np.uint32)
    return ((n ^ (n >> 16)) & np.uint32(255)).astype(np.float64) / 255.


def fbm(size, cx, cy, octaves, seed):
    """Seamless value noise in [0, 1): cx x cy lattice cells over the tile, each octave twice as fine."""
    total, amp, norm = np.zeros((size, size)), 1., 0.
    for o in range(octaves):
        px, py = cx << o, cy << o
        gy, gx = np.mgrid[0:py, 0:px]
        lattice = noise(gx, gy, seed + 31 * o)
        x = np.arange(size, dtype=np.float64) * px / size
        y = np.arange(size, dtype=np.float64) * py / size
        x0, y0 = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
        fx, fy = x - x0, y - y0
        tx, ty = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
        x0, x1, y0, y1 = x0 % px, (x0 + 1) % px, y0 % py, (y0 + 1) % py
        top = lattice[y0][:, x0] * (1 - tx) + lattice[y0][:, x1] * tx
        bottom = lattice[y1][:, x0] * (1 - tx) + lattice[y1][:, x1] * tx
        total += (top * (1 - ty)[:, None] + bottom * ty[:, None]) * amp
        norm += amp
        amp *= .5
    return total / norm


def grain(size, seed, amount):
    y, x = np.indices((size, size))
    return (noise(x, y, seed) - .5) * 2 * amount


def pixels(kind):
    size = SURFACES[kind][0]
    y, x = np.indices((size, size), dtype=np.int64)
    if kind == "plaster":
        v = 226 + (fbm(size, 3, 3, 5, 1) - .5) * 26 + grain(size, 2, 4)
        v -= np.maximum(fbm(size, 24, 2, 3, 3) - .55, 0) * 60             # rain streaks, vertical
        v += (fbm(size, 40, 40, 2, 4) - .5) * 8                           # trowel marks
    elif kind in ("cement", "concrete"):
        v = 176 + (fbm(size, 3, 3, 5, 5) - .5) * 30 + grain(size, 6, 7)
        board = size // 4
        v += (noise(0, y // board, 7) - .5) * 14
        v[(y % board) < max(2, size // 256)] -= 24                        # formwork joints
        hole = (x % board - board // 2) ** 2 + (y % board - board // 2) ** 2 < (size // 85) ** 2
        v[hole] -= 38                                                     # tie-rod holes
        v[noise(x // 2, y // 2, 8) > .985] -= 55                          # air pits
    elif kind == "brick":
        row = y // 64
        bx = x * 5 + (row & 1) * 512                                      # 5 bricks across, courses offset by half
        idx, pos = bx // 1024, bx % 1024
        tone = noise(idx % 5, row % 16, 9)
        v = 178 + tone * 42 + (fbm(size, 6, 6, 4, 10) - .5) * 26 + grain(size, 11, 9)
        mortar = (y % 64 < 7) | (pos < 40)
        v = np.where(mortar, 214 + grain(size, 12, 8) + (fbm(size, 8, 8, 2, 13) - .5) * 20, v)
    elif kind == "shutter":
        t = (y % 64) / 64.
        profile = np.where(t < .09, 236, np.where(t > .90, 96, 214 - 46 * t * t * 1.5))
        v = profile + (fbm(size, 16, 2, 3, 14) - .5) * 24 + grain(size, 15, 4)
        v -= np.maximum(fbm(size, 5, 5, 3, 16) - .66, 0) * 120             # rust/paint wear
    elif kind == "terrace":
        base = fbm(size, 3, 3, 5, 17)
        v = 150 + (base - .5) * 60 + grain(size, 18, 6) + (fbm(size, 24, 24, 3, 19) - .5) * 16
        v[np.abs(fbm(size, 6, 6, 4, 20) - .5) < .007] -= 46                # hairline cracks
        v[fbm(size, 4, 4, 2, 21) > .7] -= 16                               # waterproofing patches
    elif kind == "door":
        wood = fbm(size, 60, 2, 3, 22)
        v = 200 + (wood - .5) * 30 + grain(size, 23, 5)
        for x0, x1, y0, y1 in ((56, 236, 40, 200), (276, 456, 40, 200), (56, 236, 232, 472), (276, 456, 232, 472)):
            inside = (x >= x0) & (x < x1) & (y >= y0) & (y < y1)
            d = np.minimum(np.minimum(x - x0, x1 - 1 - x), np.minimum(y - y0, y1 - 1 - y))
            bevel = inside & (d < 12)
            v = np.where(inside, v - 14, v)
            shade = np.where(np.minimum(x - x0, y - y0) < np.minimum(x1 - 1 - x, y1 - 1 - y), 28, -34)
            v = np.where(bevel, v + shade * (1 - d / 12.), v)
        v[(x < 6) | (x > 505) | (y < 6) | (y > 505)] -= 30
    elif kind == "tiles":       # glazed ceramic: a 2 x 2 checker (light and dark), glossy corners, grout lines
        dark = ((x // 256) + (y // 256)) % 2
        v = np.where(dark, 120, 205) - ((x % 256) + (y % 256)) * .05 + grain(size, 31, 3)
        v[((x % 256) < 4) | ((y % 256) < 4)] = 150
    elif kind == "stone":       # cut stone blocks in three rows' worth of courses, offset
        row = np.searchsorted(np.array([96, 256, 384, 512]), y, side="right")
        bx = (x * 3 + row * 701) % 1536
        tone = noise(bx // 512, row, 32)
        v = 170 + tone * 40 + (fbm(size, 8, 8, 4, 33) - .5) * 34 + grain(size, 34, 8)
        v[(bx % 512 < 14) | np.isin(y, np.arange(0, 6)) | np.isin(y, np.arange(96, 102)) | np.isin(y, np.arange(256, 262))
          | np.isin(y, np.arange(384, 390))] = 112
    elif kind == "wood":        # 8 horizontal planks a repeat, long grain
        plank = y // 64
        v = 150 + noise(plank, 0, 35) * 30 + (fbm(size, 3, 48, 4, 36) - .5) * 44 + grain(size, 37, 5)
        v[y % 64 < 2] = 90
    else:       # tank: horizontal ribs, 4 per repeat, round-profile highlight
        t = (y % 128) / 128.
        rib = 1 - (np.abs(t - .5) * 2) ** 2
        v = 120 + rib * 110 + grain(size, 24, 6) + (fbm(size, 4, 4, 3, 25) - .5) * 16
    return np.clip(np.floor(v + .5), 0, 255).astype(np.uint8)


def window_atlas(size=1024):
    """The window atlas (rgb, height): four 512 px cells, each one whole window; vertical MS bars about 13 cm
    apart (the cell is 1.25 m wide, 410 px a metre), flats, dark glass with a faint reflection."""
    c = size // 2
    y, x = np.indices((size, size), dtype=np.int64)
    rgb = np.zeros((size, size, 3), np.float64)
    hgt = np.zeros((size, size), np.float64)
    for cy in range(2):
        for cx in range(2):
            ly, lx = y[:c, :c], x[:c, :c]            # (a cell's own pixel coordinates)
            f = 24
            inner = (lx >= f) & (lx < c - f) & (ly >= f) & (ly < c - f)
            # glass: dark blue-grey, a faint diagonal reflection and a lighter top
            refl = np.exp(-((lx - .6 * ly - 150) / 42.) ** 2) * 26 + np.exp(-((lx - .6 * ly - 330) / 20.) ** 2) * 14
            col = np.stack([40 + refl * .8 - ly * .02, 53 + refl * .9 - ly * .02, 62 + refl - ly * .02], axis=2)
            col += (grain(c, 40 + cx + 2 * cy, 3)[:, :, None])
            h = np.full((c, c), 30.)
            paint = np.array([20., 20., 22.])
            frame = np.array([88., 91., 95.])
            def draw(mask, color, height, edge=True):
                nonlocal col, h
                col = np.where(mask[:, :, None], np.asarray(color, np.float64), col)
                h = np.where(mask, height, h)
            if cx == 0 and cy == 0 or cx == 1 and cy == 0:      # bars (+ arch)
                top = 176 if (cx == 1) else f
                nb = 9
                for k in range(1, nb):
                    xb = f + (c - 2 * f) * k // nb
                    m = inner & (lx >= xb - 3) & (lx <= xb + 3) & (ly >= top)
                    draw(m, paint, 235)
                    draw(m & (lx == xb - 3), (70, 70, 74), 255)
                for yb in ((c // 3, 2 * c // 3) if cx == 0 else (c // 2 + 40, 2 * c // 3 + 50)):
                    draw(inner & (ly >= yb - 5) & (ly <= yb + 5), paint, 235)
                if cx == 1:                                      # a segmental arch with a fan of spokes above
                    r2 = (lx - c // 2) ** 2 + (ly - 340) ** 2
                    arc = inner & (r2 >= 300 ** 2 - 2 * 300 * 6) & (r2 <= 300 ** 2 + 2 * 300 * 6) & (ly < 190)
                    draw(arc, paint, 235)
                    ang = np.arctan2(ly - 340., lx - c // 2 + 1e-9)
                    for k in range(1, 6):
                        a0 = -np.pi / 2 - .55 + 1.1 * k / 6
                        d = np.abs(np.sin(ang - a0)) * np.sqrt(r2)
                        draw(inner & (d < 3.2) & (r2 <= 300 ** 2) & (ly < 190) & (np.cos(ang - a0) > 0), paint, 235)
            elif cy == 1 and cx == 0:                           # sliding aluminium: two sashes, a meeting stile
                alu = np.array([168., 171., 175.])
                for x0, x1 in ((f, c // 2 + 10), (c // 2 - 10, c - f)):
                    ring = (lx >= x0) & (lx < x1) & (ly >= f) & (ly < c - f)
                    core = (lx >= x0 + 14) & (lx < x1 - 14) & (ly >= f + 14) & (ly < c - f - 14)
                    draw(ring & ~core, alu, 215)
                draw((lx >= c // 2 - 12) & (lx <= c // 2 + 12) & inner, alu * .9, 235)
                draw((lx >= c // 2 + 28) & (lx <= c // 2 + 40) & (ly >= 230) & (ly <= 290), (40, 40, 42), 250)
                draw(inner & (ly >= c - f - 26), alu * .85, 225)       # the track
            else:                                               # wood frame, louvred shutter leaves
                wood = np.array([104., 66., 38.])
                wgrain = (fbm(c, 2, 24, 3, 50 + cx) - .5) * 40
                for x0, x1 in ((f, f + 128), (c - f - 128, c - f)):
                    leaf = (lx >= x0) & (lx < x1) & (ly >= f) & (ly < c - f)
                    slat = (ly % 24) / 24.
                    shade = np.where(slat < .2, 34, np.where(slat > .85, -42, 6))
                    draw(leaf, np.stack([np.clip(wood[0] + shade + wgrain, 0, 255), np.clip(wood[1] + shade + wgrain * .7, 0, 255),
                                         np.clip(wood[2] + shade + wgrain * .5, 0, 255)], axis=2), 150 + (slat > .85) * -50 + (slat < .2) * 40)
                draw(inner & (lx >= c // 2 - 6) & (lx <= c // 2 + 6), wood, 215)
                draw(inner & (ly >= c // 2 + 30) & (ly <= c // 2 + 42) & (lx >= f + 128) & (lx < c - f - 128), wood, 215)
            # the outer frame: bevelled steel (wood on the last cell)
            outer = ~inner
            bevel = np.minimum(np.minimum(lx, c - 1 - lx), np.minimum(ly, c - 1 - ly))
            fc = np.array([104., 66., 38.]) if (cx == 1 and cy == 1) else frame
            shade = np.where(bevel < 5, 26, np.where(bevel > f - 6, -30, 0))[:, :, None]
            if cx == 0 and cy == 1:
                fc = np.array([168., 171., 175.])
            draw(outer, np.clip(fc[None, None, :] + shade, 0, 255), 215)
            rgb[cy * c:(cy + 1) * c, cx * c:(cx + 1) * c] = col
            hgt[cy * c:(cy + 1) * c, cx * c:(cx + 1) * c] = h
    return np.clip(np.floor(rgb + .5), 0, 255).astype(np.uint8), np.clip(np.floor(hgt + .5), 0, 255).astype(np.uint8)


def build(out=OUT):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    materials = {}
    for kind, (size, strength, rough, metal) in SURFACES.items():
        src = SOURCES / (kind + ".color.webp")
        if kind in PHOTO and src.exists():
            rgb = np.asarray(Image.open(src).convert("RGB"))
            gray = np.asarray(Image.fromarray(rgb).convert("L"))
            if len(gray) > NORMAL_PHOTO_PX:
                gray = np.asarray(Image.fromarray(gray).resize((NORMAL_PHOTO_PX, NORMAL_PHOTO_PX), Image.BOX))   # (box average)
        elif kind == "window":
            rgb, gray = window_atlas(size)
        else:
            gray = pixels(kind)
            rgb = np.repeat(gray[:, :, None], 3, axis=2)
        save_png(Image.fromarray(rgb), out / (kind + ".color.png"))
        h = gray.astype(np.int16)
        nx = np.clip(128 + (np.roll(h, 1, 1) - np.roll(h, -1, 1)) * strength, 1, 254)
        ny = np.clip(128 - (np.roll(h, 1, 0) - np.roll(h, -1, 0)) * strength, 1, 254)
        normal = np.stack([nx, ny, np.full_like(nx, 255)], axis=2).astype(np.uint8)
        save_png(Image.fromarray(normal), out / (kind + ".normal.png"))
        name = "bne_in_house_" + kind
        materials[name] = material(name, {"baseColorMap": VFS + "/" + kind + ".color.png",
                                          "normalMap": VFS + "/" + kind + ".normal.png",
                                          "baseColorFactor": [1, 1, 1, 1], "metallicFactor": metal,
                                          "roughnessFactor": rough, "vertColor": True})
    for kind, (rough, metal) in FLAT.items():
        name = "bne_in_house_" + kind
        materials[name] = material(name, {"baseColorFactor": [1, 1, 1, 1], "metallicFactor": metal,
                                          "roughnessFactor": rough, "vertColor": True})
    (out / "main.materials.json").write_text(json.dumps(materials, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return materials


def save_png(im, path):
    tmp = path.with_suffix(path.suffix + ".tmp")
    im.save(tmp, format="PNG")
    os.replace(tmp, path)


def material(name, stage):
    return {"name": name, "mapTo": name, "class": "Material", "version": 1.5,
            "persistentId": str(uuid.uuid5(uuid.NAMESPACE_URL, "bne:in-house:" + name)),
            "Stages": [stage], "translucent": False, "doubleSided": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    build(args.output)
    print("Indian-house materials and textures:", args.output)
