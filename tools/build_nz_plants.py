#!/usr/bin/env python3
"""New Zealand's tussock, flax and raupo as shapes of their own (the stock levels have none).

Low-poly clumps of blades, each blade a bent strip of triangles (its material double-sided, so no second face):
  - tussock: snow tussock and hard tussock, a fountain of fine golden blades, 0.38 to 0.82 m;
  - flax (harakeke): arching sword leaves in a fan, 1.0 to 1.9 m, the tallest with a flower stalk;
  - marram grass on the dunes: grey-green straw fountains, 0.6 to 1.3 m;
  - raupo (bulrush) and rushes: upright leaves, the tallest with brown seed heads, 1.4 to 2.4 m, and a low sedge
    (a small olive fountain, 0.4 m) between them.
Three of each, a size and a colour apiece (trees.lua picks the nearest to an item's size). The numbers are seeded, so the
files are the same each run: mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/nz_plants/*.dae and
main.materials.json. Usage: python3 tools/build_nz_plants.py   (prints each shape's height for trees.lua's catalogue)
"""
import json
import math
import os
import random
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "mod", "beamng_earth", "levels", "beamng_earth", "art", "shapes", "beamngEarth", "nz_plants")

# material: base colour (sRGB, 0..1)
MATERIALS = {
    "bne_nz_tussock_gold": (0.66, 0.55, 0.30), "bne_nz_tussock_olive": (0.47, 0.46, 0.25),
    "bne_nz_tussock_pale": (0.74, 0.66, 0.42),
    "bne_nz_marram": (0.50, 0.55, 0.34),
    "bne_nz_flax_green": (0.13, 0.26, 0.11), "bne_nz_flax_dark": (0.09, 0.19, 0.09), "bne_nz_flax_olive": (0.21, 0.29, 0.10),
    "bne_nz_rush_green": (0.22, 0.32, 0.13), "bne_nz_rush_olive": (0.30, 0.33, 0.15), "bne_nz_rush_light": (0.36, 0.43, 0.20),
    "bne_nz_seed_brown": (0.27, 0.16, 0.08),
}


def norm(v):
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / n for c in v)


class Shape:
    """Positions, normals and triangles per material."""

    def __init__(self, name):
        self.name, self.P, self.N, self.T = name, [], [], {}

    def vert(self, p, n):
        self.P.append(tuple(round(c, 4) for c in p))
        self.N.append(tuple(round(c, 3) for c in norm(n)))
        return len(self.P) - 1

    def tri(self, mat, a, b, c):
        self.T.setdefault(mat, []).append((a, b, c))

    def height(self):
        return max(p[2] for p in self.P)

    def blade(self, mat, points, widths, side, lean):
        """A strip along points (3D), widths (0 at a tip), side the unit horizontal vector across it; lean: the normals'
        outward tilt (a vector, toward the blade's outside)."""
        rows = []
        for p, w in zip(points, widths):
            n = norm((lean[0] * 0.5, lean[1] * 0.5, 1.0))
            if w <= 0:
                rows.append((self.vert(p, n),))
            else:
                l = (p[0] - side[0] * w / 2, p[1] - side[1] * w / 2, p[2])
                r = (p[0] + side[0] * w / 2, p[1] + side[1] * w / 2, p[2])
                rows.append((self.vert(l, n), self.vert(r, n)))
        for a, b in zip(rows[:-1], rows[1:]):
            if len(b) == 1:
                self.tri(mat, a[0], a[1], b[0])
            else:
                self.tri(mat, a[0], a[1], b[1])
                self.tri(mat, a[0], b[1], b[0])

    def box_prism(self, mat, base, h, r, sides=6):
        """A seed head: a prism of the given sides from base up h, radius r (no caps)."""
        ring = [(base[0] + r * math.cos(2 * math.pi * k / sides), base[1] + r * math.sin(2 * math.pi * k / sides))
                for k in range(sides)]
        lo = [self.vert((x, y, base[2]), (x - base[0], y - base[1], 0.1)) for x, y in ring]
        hi = [self.vert((x, y, base[2] + h), (x - base[0], y - base[1], 0.1)) for x, y in ring]
        top = self.vert((base[0], base[1], base[2] + h * 1.08), (0, 0, 1))
        for k in range(sides):
            j = (k + 1) % sides
            self.tri(mat, lo[k], lo[j], hi[j])
            self.tri(mat, lo[k], hi[j], hi[k])
            self.tri(mat, hi[k], hi[j], top)


def clump(shape, rnd, mat, count, height, spread, base_r, width, droop, lean_range, mid=0.5):
    """count blades from a ring of radius base_r: each leans outward by an angle in lean_range, its tip arching out and
    (droop) back down; widths taper to a point."""
    for _ in range(count):
        th = rnd.uniform(0, 2 * math.pi)
        out = (math.cos(th), math.sin(th))
        side = (-out[1], out[0])
        b = rnd.uniform(0.0, base_r)
        base = (out[0] * b, out[1] * b, 0.0)
        k = rnd.uniform(0.55, 1.0) * height
        lean = rnd.uniform(*lean_range)
        reach = spread * rnd.uniform(0.5, 1.0)
        p1 = (base[0] + out[0] * reach * 0.35 * math.sin(lean), base[1] + out[1] * reach * 0.35 * math.sin(lean), k * mid)
        tip_z = k * (1.0 - droop * rnd.uniform(0.0, 1.0))
        p3 = (base[0] + out[0] * reach * (0.5 + 0.8 * math.sin(lean)), base[1] + out[1] * reach * (0.5 + 0.8 * math.sin(lean)), tip_z)
        w = width * rnd.uniform(0.8, 1.2)
        shape.blade(mat, [base, p1, p3], [w, w * 0.8, 0.0], side, out)


def tussock(name, seed, mat, height):
    rnd = random.Random(seed)
    s = Shape(name)
    clump(s, rnd, mat, 16, height, height * 1.0, 0.06 * height / 0.5, 0.034 * height / 0.5 + 0.012, 0.45, (0.25, 0.9))
    return s


def flax(name, seed, mat, height, stalk=False):
    rnd = random.Random(seed)
    s = Shape(name)
    for k in range(11):
        th = 2 * math.pi * k / 11 + rnd.uniform(-0.2, 0.2)
        out = (math.cos(th), math.sin(th))
        side = (-out[1], out[0])
        leaf = mat if isinstance(mat, str) else rnd.choice(mat)         # (a clump's leaves: two or three greens)
        length = height * rnd.uniform(1.0, 1.4)
        lean = rnd.uniform(0.12, 0.65)
        base = (out[0] * 0.03, out[1] * 0.03, 0.0)
        pts = []
        for t, droop in ((0.0, 0.0), (0.35, 0.0), (0.7, 0.06), (1.0, 0.22)):
            r = length * (0.15 + 0.7 * t * t) * math.sin(lean) * (1.0 + t)
            pts.append((base[0] + out[0] * r, base[1] + out[1] * r, length * math.cos(lean * (0.6 + 0.4 * t)) * t - length * droop * t))
        wide = 0.05 * height / 1.3
        s.blade(leaf, pts, [wide * 0.5, wide, wide * 0.9, 0.0], side, out)
    if stalk:
        top = height * 1.25
        s.blade("bne_nz_seed_brown", [(0.0, 0.0, 0.0), (0.02, 0.0, top * 0.5), (0.05, 0.02, top)], [0.025, 0.02, 0.0],
                (0.0, 1.0), (0.1, 0.0))
        for k in range(5):
            z = top * (0.72 + 0.06 * k)
            s.box_prism("bne_nz_seed_brown", (0.03 + 0.01 * k, 0.01 * k, z), 0.14, 0.03, 4)
    return s


def rush(name, seed, mat, height, heads=False):
    rnd = random.Random(seed)
    s = Shape(name)
    for _ in range(12):
        th = rnd.uniform(0, 2 * math.pi)
        out = (math.cos(th), math.sin(th))
        side = (-out[1], out[0])
        b = rnd.uniform(0.0, 0.12)
        base = (out[0] * b, out[1] * b, 0.0)
        leaf = mat if isinstance(mat, str) else rnd.choice(mat)
        h = height * rnd.uniform(0.55, 1.0)
        lean = rnd.uniform(0.04, 0.22)
        pts = [base, (base[0] + out[0] * h * 0.5 * lean, base[1] + out[1] * h * 0.5 * lean, h * 0.6),
               (base[0] + out[0] * h * 1.5 * lean, base[1] + out[1] * h * 1.5 * lean, h)]
        w = 0.026 * height / 1.5 + 0.007
        s.blade(leaf, pts, [w, w, 0.0], side, out)
    if heads:
        for k in range(5):
            th = rnd.uniform(0, 2 * math.pi)
            b = rnd.uniform(0.02, 0.1)
            h = height * rnd.uniform(0.72, 0.9)
            s.box_prism("bne_nz_seed_brown", (math.cos(th) * b, math.sin(th) * b, h), 0.3, 0.028, 6)
    return s


SHAPES = [
    tussock("bne_nz_tussock_a", 11, "bne_nz_tussock_gold", 0.38), tussock("bne_nz_tussock_b", 12, "bne_nz_tussock_olive", 0.58),
    tussock("bne_nz_tussock_c", 13, "bne_nz_tussock_pale", 0.82),
    flax("bne_nz_flax_a", 21, ("bne_nz_flax_green", "bne_nz_flax_olive"), 1.0),
    flax("bne_nz_flax_b", 22, ("bne_nz_flax_dark", "bne_nz_flax_green", "bne_nz_flax_olive"), 1.5),
    flax("bne_nz_flax_c", 23, ("bne_nz_flax_green", "bne_nz_flax_dark"), 1.9, stalk=True),
    tussock("bne_nz_marram_a", 41, "bne_nz_marram", 0.8), tussock("bne_nz_marram_b", 42, "bne_nz_marram", 1.25),
    tussock("bne_nz_marram_c", 43, "bne_nz_marram", 1.7),
    tussock("bne_nz_sedge_a", 14, "bne_nz_rush_olive", 0.55),
    rush("bne_nz_rush_a", 31, ("bne_nz_rush_green", "bne_nz_rush_light"), 1.4),
    rush("bne_nz_rush_b", 32, ("bne_nz_rush_olive", "bne_nz_rush_green", "bne_nz_rush_light"), 1.9),
    rush("bne_nz_rush_c", 33, ("bne_nz_rush_green", "bne_nz_rush_olive"), 2.4, heads=True),
]


def dae(s):
    mats = sorted(s.T)
    out = ['<?xml version="1.0" encoding="utf-8"?>',
           '<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">',
           '<asset><contributor><authoring_tool>BeamNG.Earth tools/build_nz_plants.py</authoring_tool></contributor>'
           '<unit meter="1" name="meter"/><up_axis>Z_UP</up_axis></asset>', "<library_effects>"]
    for m in mats:
        r, g, b = MATERIALS[m]
        out.append(f'<effect id="{m}-fx"><profile_COMMON><technique sid="common"><lambert><diffuse><color>{r} {g} {b} 1'
                   f'</color></diffuse></lambert></technique></profile_COMMON></effect>')
    out += ["</library_effects>", "<library_materials>"]
    out += [f'<material id="{m}-mat" name="{m}"><instance_effect url="#{m}-fx"/></material>' for m in mats]
    out += ["</library_materials>", "<library_geometries>", f'<geometry id="{s.name}-g"><mesh>']
    out.append(f'<source id="{s.name}-g-p"><float_array id="{s.name}-g-p-a" count="{len(s.P) * 3}">'
               + " ".join(f"{c:g}" for p in s.P for c in p) + f'</float_array><technique_common><accessor source="#{s.name}-g-p-a" '
               f'count="{len(s.P)}" stride="3"><param name="X" type="float"/><param name="Y" type="float"/><param name="Z" '
               'type="float"/></accessor></technique_common></source>')
    out.append(f'<source id="{s.name}-g-n"><float_array id="{s.name}-g-n-a" count="{len(s.N) * 3}">'
               + " ".join(f"{c:g}" for p in s.N for c in p) + f'</float_array><technique_common><accessor source="#{s.name}-g-n-a" '
               f'count="{len(s.N)}" stride="3"><param name="X" type="float"/><param name="Y" type="float"/><param name="Z" '
               'type="float"/></accessor></technique_common></source>')
    out.append(f'<vertices id="{s.name}-g-v"><input semantic="POSITION" source="#{s.name}-g-p"/></vertices>')
    for m in mats:
        tris = s.T[m]
        out.append(f'<triangles count="{len(tris)}" material="{m}-mat"><input semantic="VERTEX" source="#{s.name}-g-v" '
                   f'offset="0"/><input semantic="NORMAL" source="#{s.name}-g-n" offset="0"/><p>'
                   + " ".join(str(i) for t in tris for i in t) + "</p></triangles>")
    out += ["</mesh></geometry>", "</library_geometries>", '<library_visual_scenes><visual_scene id="scene" name="scene">',
            f'<node id="base00" name="base00"><node id="start01" name="start01"><node id="{s.name}" name="{s.name}">'
            f'<instance_geometry url="#{s.name}-g"><bind_material><technique_common>'
            + "".join(f'<instance_material symbol="{m}-mat" target="#{m}-mat"/>' for m in mats)
            + '</technique_common></bind_material></instance_geometry></node><node id="collision-1" name="collision-1"/>'
            '</node></node>', "</visual_scene></library_visual_scenes>",
            '<scene><instance_visual_scene url="#scene"/></scene>', "</COLLADA>", ""]
    return "\n".join(out)


def materials_json():
    out = {}
    for name, rgb in MATERIALS.items():
        out[name] = {"name": name, "mapTo": name, "class": "Material", "version": 1.5,
                     "Stages": [{"baseColorFactor": [*rgb, 1], "metallicFactor": 0.0, "roughnessFactor": 0.8}],
                     "doubleSided": True, "translucent": False, "castShadows": False,
                     "persistentId": str(uuid.uuid5(uuid.NAMESPACE_DNS, "beamng.earth/" + name))}
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    for s in SHAPES:
        with open(os.path.join(OUT, s.name + ".dae"), "w", encoding="utf-8") as f:
            f.write(dae(s))
        print(f"{s.name}: {sum(len(t) for t in s.T.values())} triangles, height {s.height():.2f} m")
    with open(os.path.join(OUT, "main.materials.json"), "w", encoding="utf-8") as f:
        json.dump(materials_json(), f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
