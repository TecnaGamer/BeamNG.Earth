"""Build India's roadside props (server/indiascenery.py) with the project's COLLADA exporter.

    python3 tools/build_india_props.py
    python3 tools/mod_textures_dds.py mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/in_kerbs/kerb.color.png

in_stones/bne_in_kmstone_<nh|sh>.dae   a kilometre stone: a 0.5 x 0.22 m white body, its top a half disc painted yellow
                                       (a National Highway's) or green (a State Highway's), on a small cement base;
                                       its face toward local +x (the road), STONE_H over the ground, 0.15 m buried
in_shelters/bne_in_busshelter.dae      an RCC bus shelter: a 4 m flat slab with a painted fascia on four 200 mm posts, a
                                       low back wall and a bench slab, on a floor slab; open toward local -x (the
                                       street) like the stock shelters (shelters.Shelter: indiascenery.SHELTER_DIMS)
in_kerbs/kerb.color.png                India's painted kerb (sidewalks.IN_KERB): a yellow and a black 0.5 m band across
                                       the texture's width (IN_KERB_PERIOD_M), the curbs sheet's eight bands down it
                                       (the face darker), made into a DDS by mod_textures_dds.py
inPropAssets.lua                       the forest groups: (shape, catalog height, draw distance)

The concrete and paint are the French houses' procedural stucco (fr_houses/stucco.*.dds), tinted per material.
Dimensions: the kilometre stone after IRC:8 (a 1 m stone, a semicircular top), the shelter the common municipal RCC
type; estimates, not surveyed.
"""

import json
from pathlib import Path
import sys
import uuid

try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:
    pass
import numpy as np
from PIL import Image

from build_rail_crossing_props import Mesh, write_dae

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from indiascenery import SHELTER_DIMS, SHELTER_GROUP, STONE_GROUPS, STONE_H  # noqa: E402

VFS = "/levels/beamng_earth/art/shapes/beamngEarth"
ART = ROOT / "mod/beamng_earth" / VFS.lstrip("/")
CATALOG = ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/inPropAssets.lua"
STONE_FAR_M, SHELTER_FAR_M = 250, 600       # m: the groups' draw distances (GROUP_MAX_M)

# name: (tint, textured, roughness)
COLOURS = {
    "bne_in_stone_white": ((.90, .90, .87), True, .85),
    "bne_in_stone_yellow": ((.93, .71, .10), True, .7),
    "bne_in_stone_green": ((.08, .40, .20), True, .7),
    "bne_in_stone_base": ((.60, .60, .57), True, .95),
    "bne_in_shelter_concrete": ((.72, .72, .69), True, .92),
    "bne_in_shelter_bench": ((.58, .58, .56), True, .9),
    "bne_in_shelter_band": ((.16, .33, .60), True, .75),
}
STONE_TOPS = {"in_kmstone_nh": "bne_in_stone_yellow", "in_kmstone_sh": "bne_in_stone_green"}
STONE_T, STONE_W = .11, .25         # half the thickness (across the road) and the width (along it); the top's radius
STONE_BURY = .15
BODY_TOP = STONE_H - STONE_W        # where the half disc starts


def _planar(mesh, start):
    """Project each face added since start in its own plane: textures in metres, level courses."""
    for i in range(start, len(mesh.p)):
        axis = int(np.argmax(np.abs(mesh.n[i])))
        uv_axes = [(1, 2), (0, 2), (0, 1)][axis]
        mesh.uv[i] = tuple(mesh.p[i][list(uv_axes)])


def box(mesh, mat, lo, hi):
    """An axis-aligned box from corner lo to corner hi."""
    lo, hi = np.asarray(lo, np.float64), np.asarray(hi, np.float64)
    start = len(mesh.p)
    mesh.box(mat, (lo + hi) / 2, (hi - lo) / 2)
    _planar(mesh, start)


def face(mesh, mat, pts, outward):
    """A planar polygon turned to face outward."""
    pts = [np.asarray(q, np.float64) for q in pts]
    if float(np.dot(np.cross(pts[1] - pts[0], pts[2] - pts[0]), outward)) < 0:
        pts = pts[::-1]
    start = len(mesh.p)
    mesh.face(mat, pts)
    _planar(mesh, start)


def stone(group, segs=12):
    mesh = Mesh()
    t, w = STONE_T, STONE_W
    box(mesh, "bne_in_stone_base", (-t - .04, -w - .04, -.05), (t + .04, w + .04, .06))
    box(mesh, "bne_in_stone_white", (-t, -w, -STONE_BURY), (t, w, BODY_TOP))
    top = STONE_TOPS[group]
    angles = np.linspace(0., np.pi, segs + 1)
    arc = [(float(w * np.cos(a)), float(BODY_TOP + w * np.sin(a))) for a in angles]
    for x in (t, -t):
        face(mesh, top, [(x, y, z) for y, z in arc], (x, 0., 0.))
    for (y0, z0), (y1, z1) in zip(arc[:-1], arc[1:]):
        mid = np.array([0., (y0 + y1) / 2, (z0 + z1) / 2 - BODY_TOP])
        face(mesh, top, [(t, y0, z0), (t, y1, z1), (-t, y1, z1), (-t, y0, z0)], mid)
    return mesh


def stone_collision():
    mesh = Mesh()
    box(mesh, "bne_in_stone_white", (-STONE_T, -STONE_W, -STONE_BURY), (STONE_T, STONE_W, STONE_H))
    return mesh


FRONT, BACK, HALF, LIFT, SHELTER_H = SHELTER_DIMS
ROOF_Z, SLAB_T, FLOOR_Z = SHELTER_H - LIFT - .25, .15, .15
POST = .10              # half of a 200 mm post
POSTS_X, POSTS_Y = (-FRONT + .35, BACK - .25), HALF - .2


def shelter(collision=False):
    mesh = Mesh()
    concrete = "bne_in_shelter_concrete"
    box(mesh, concrete, (-FRONT + .1, -HALF, -LIFT), (BACK - .05, HALF, FLOOR_Z))           # the floor slab
    for x in POSTS_X:
        for y in (-POSTS_Y, POSTS_Y):
            box(mesh, concrete, (x - POST, y - POST, FLOOR_Z), (x + POST, y + POST, ROOF_Z))
    back = POSTS_X[1]
    box(mesh, concrete, (back - .06, -POSTS_Y, FLOOR_Z), (back + .06, POSTS_Y, 1.05))     # the low back wall
    box(mesh, "bne_in_shelter_bench", (back - .5, -POSTS_Y + .25, .42), (back - .06, POSTS_Y - .25, .48))
    for y in (-1.2, 1.2):
        box(mesh, "bne_in_shelter_bench", (back - .4, y - .08, FLOOR_Z), (back - .12, y + .08, .42))
    box(mesh, concrete, (-FRONT, -HALF, ROOF_Z), (BACK, HALF, ROOF_Z + SLAB_T))            # the roof slab
    if not collision:           # the painted fascia round the slab's edge, up to the top
        band, top, e = "bne_in_shelter_band", SHELTER_H - LIFT, .04
        box(mesh, band, (-FRONT - e, -HALF - e, ROOF_Z), (-FRONT, HALF + e, top))
        box(mesh, band, (BACK, -HALF - e, ROOF_Z), (BACK + e, HALF + e, top))
        box(mesh, band, (-FRONT, -HALF - e, ROOF_Z), (BACK, -HALF, top))
        box(mesh, band, (-FRONT, HALF, ROOF_Z), (BACK, HALF + e, top))
    return mesh


def kerb_texture(path, n=512, width=128):
    """A yellow and a black band across the width (IN_KERB_PERIOD_M of kerb), the curbs sheet's eight bands of 64 rows
    down it: rows 0-40 the kerb's top, 40-64 its face, a little darker (as bne_eu_curb's)."""
    rng = np.random.default_rng(2026122101)
    grain = rng.normal(0., 5., (n, width))
    x = np.arange(width)[None, :, None]
    rgb = np.where(x < width // 2, np.array([232., 184., 28.]), np.array([30., 30., 29.])) + grain[:, :, None]
    for band in range(8):
        rgb[band * 64 + 40:(band + 1) * 64] *= .85
    Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8)).save(path)


def material(name, colour, textured, rough):
    stage = {"baseColorFactor": [*colour, 1.], "roughnessFactor": rough, "metallicFactor": 0.}
    if textured:
        stage["baseColorMap"] = f"{VFS}/fr_houses/stucco.color.dds"
        stage["normalMap"] = f"{VFS}/fr_houses/stucco.normal.dds"
    return {"name": name, "mapTo": name, "class": "Material", "version": 1.5, "Stages": [stage],
            "persistentId": str(uuid.uuid5(uuid.NAMESPACE_URL, "beamng-earth:" + name))}


def write_materials(folder, names, extra=None):
    out = {n: material(n, *COLOURS[n]) for n in names}
    out.update(extra or {})
    (folder / "main.materials.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


def build():
    lua = ["-- Generated by tools/build_india_props.py", "return {"]
    stones = ART / "in_stones"
    stones.mkdir(parents=True, exist_ok=True)
    for group in sorted(set(STONE_GROUPS.values())):
        name = "bne_" + group
        write_dae(stones / f"{name}.dae", name, [(32, stone(group)), (2, stone(group, 4))], stone_collision())
        lua.append(f"  {group} = {{ '{VFS}/in_stones/{name}', {STONE_H:g}, {STONE_FAR_M} }},")
    write_materials(stones, [n for n in COLOURS if n.startswith("bne_in_stone_")])
    shelters = ART / "in_shelters"
    shelters.mkdir(parents=True, exist_ok=True)
    name = "bne_" + SHELTER_GROUP
    write_dae(shelters / f"{name}.dae", name, [(64, shelter()), (2, shelter())], shelter(True))
    lua.append(f"  {SHELTER_GROUP} = {{ '{VFS}/in_shelters/{name}', {SHELTER_H:g}, {SHELTER_FAR_M} }},")
    write_materials(shelters, [n for n in COLOURS if n.startswith("bne_in_shelter_")])
    kerbs = ART / "in_kerbs"
    kerbs.mkdir(parents=True, exist_ok=True)
    dds = kerbs / "kerb.color.dds"
    if not (ROOT / "mod/texture_sources" / (str(dds.relative_to(ROOT / "mod/beamng_earth")).replace("\\", "/")[:-4]
                                             + ".webp")).exists():
        kerb_texture(kerbs / "kerb.color.png")      # (then tools/mod_textures_dds.py: the source, the DDS name)
    texture = "kerb.color.dds" if not (kerbs / "kerb.color.png").exists() else "kerb.color.png"
    (kerbs / "main.materials.json").write_text(json.dumps({"bne_in_kerb": {
        "name": "bne_in_kerb", "mapTo": "bne_in_kerb", "class": "Material", "version": 1.5,
        "persistentId": str(uuid.uuid5(uuid.NAMESPACE_URL, "beamng-earth:bne_in_kerb")),
        "Stages": [{"baseColorMap": f"{VFS}/in_kerbs/{texture}", "baseColorFactor": [1, 1, 1, 1],
                    "metallicFactor": 0, "roughnessFactor": .8}], "doubleSided": False}}, indent=2) + "\n",
        encoding="utf-8")
    CATALOG.write_text("\n".join([*lua, "}", ""]), encoding="utf-8")


if __name__ == "__main__":
    build()
