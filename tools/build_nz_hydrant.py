#!/usr/bin/env python3
"""New Zealand's fire hydrant cover: the stock levels have only the US and Italian hydrants that stand above the ground.

New Zealand's hydrants are underground, set in the road about a metre from the kerb and shut by a flat painted plate
(thrashcardiom, PR #2212: "yellow painted metal plate about 40 cm square"). The shape is that plate: a 40 cm square in
hydrant yellow, 1.4 cm proud of the road, in a 50 cm frame of dark cast iron 1 cm proud. Its origin is the middle of its
underside, so trees.lua stands it on the road surface; no collision (M.NO_COLLIDE: it is flat, a car drives over it).

Usage: python3 tools/build_nz_hydrant.py   (writes mod/.../beamngEarth/nz_street/bne_nz_hydrant_plate.dae and
main.materials.json; prints the shape's height for trees.lua's catalogue). The files are the same each run.
"""
import json
import math
import os
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "mod", "beamng_earth", "levels", "beamng_earth", "art", "shapes", "beamngEarth", "nz_street")
NAME = "bne_nz_hydrant_plate"
MATERIALS = {"bne_nz_hydrant_yellow": (0.80, 0.58, 0.02), "bne_nz_hydrant_iron": (0.07, 0.07, 0.07)}
PLATE_M, FRAME_M = 0.40, 0.50
FRAME_TOP_M, PLATE_TOP_M = 0.010, 0.014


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


def dae(s):
    mats = sorted(s.T)
    out = ['<?xml version="1.0" encoding="utf-8"?>',
           '<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">',
           '<asset><contributor><authoring_tool>BeamNG.Earth tools/build_nz_hydrant.py</authoring_tool></contributor>'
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


def slab(shape, mat, half, top):
    """A square slab of half side `half` from z 0 to `top`: its top and four sides (outward normals)."""
    c = [(-half, -half), (half, -half), (half, half), (-half, half)]
    t = [shape.vert((x, y, top), (0, 0, 1)) for x, y in c]
    shape.tri(mat, t[0], t[1], t[2])
    shape.tri(mat, t[0], t[2], t[3])
    for k in range(4):
        (x0, y0), (x1, y1) = c[k], c[(k + 1) % 4]
        n = (y1 - y0, x0 - x1, 0)
        a, b = shape.vert((x0, y0, 0.0), n), shape.vert((x1, y1, 0.0), n)
        c_, d = shape.vert((x1, y1, top), n), shape.vert((x0, y0, top), n)
        shape.tri(mat, a, b, c_)
        shape.tri(mat, a, c_, d)


def plate():
    s = Shape(NAME)
    slab(s, "bne_nz_hydrant_iron", FRAME_M / 2, FRAME_TOP_M)
    slab(s, "bne_nz_hydrant_yellow", PLATE_M / 2, PLATE_TOP_M)
    return s


def materials_json():
    out = {}
    for name, rgb in MATERIALS.items():
        out[name] = {"name": name, "mapTo": name, "class": "Material", "version": 1.5,
                     "Stages": [{"baseColorFactor": [*rgb, 1], "metallicFactor": 0.0, "roughnessFactor": 0.55}],
                     "doubleSided": False, "translucent": False, "castShadows": False,
                     "persistentId": str(uuid.uuid5(uuid.NAMESPACE_DNS, "beamng.earth/" + name))}
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    s = plate()
    with open(os.path.join(OUT, NAME + ".dae"), "w", encoding="utf-8") as f:
        f.write(dae(s))
    with open(os.path.join(OUT, "main.materials.json"), "w", encoding="utf-8") as f:
        json.dump(materials_json(), f, indent=2)
        f.write("\n")
    print(f"{NAME}: {sum(len(t) for t in s.T.values())} triangles, height {s.height():.3f} m")


if __name__ == "__main__":
    main()
