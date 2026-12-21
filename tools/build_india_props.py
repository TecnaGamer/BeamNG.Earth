"""Build India's roadside props (server/indiascenery.py) into the mod's COLLADA shapes and materials.

    python3 tools/build_india_props.py [--shelter PATH/scene.gltf] [--blender PATH/blender.exe]
    python3 tools/mod_textures_dds.py           # then: the PNGs drawn here into sources and DDS entries

The meshes come from Blender (tools/blender_india_props.py, run here in the background: --blender, $BLENDER, or
the usual install): the kilometre stone modelled and its paint baked there, the bus shelter imported from its
source glTF (Mohit_3dWorld's "indian_ Yatri Pratikshalaya 3D Model", Sketchfab, CC BY 4.0: --shelter; left out,
the shelter is not rebuilt). This script turns those into the shapes, with the collision meshes (boxes), the
materials and the forest catalog:

in_stones/bne_in_kmstone_<nh|sh>.dae   a kilometre stone: a 0.5 x 0.22 m lime-washed body, 0.75 m straight and a
                                       half-disc top painted yellow (a National Highway's) or green (a State
                                       Highway's), on a cement plinth 0.1 m in the ground; its face toward local +x
                                       (the road), STONE_H over the ground
in_shelters/bne_in_busshelter.dae      the Yatri Pratikshalaya: a steel-framed shelter with a curved sheet roof, side
                                       panels and a wooden bench on a concrete plinth, 4.7 x 2.6 m, 3 m high; open
                                       toward local -x (the street) like the stock shelters (shelters.Shelter:
                                       indiascenery.SHELTER_DIMS)
in_kerbs/kerb.color.png                India's painted kerb (sidewalks.IN_KERB): a yellow and a black 0.5 m band across
                                       the texture's width (IN_KERB_PERIOD_M), the curbs sheet's eight bands down it
                                       (the face darker), made into a DDS by mod_textures_dds.py
inPropAssets.lua                       the forest groups: (shape, catalog height, draw distance)

Dimensions: the kilometre stone after IRC:8 (a 1 m stone, a semicircular top); the shelter its model's proportions
at 3 m; estimates, not surveyed.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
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
BLENDER_SCRIPT = Path(__file__).resolve().with_name("blender_india_props.py")
STONE_FAR_M, SHELTER_FAR_M = 250, 600       # m: the groups' draw distances (GROUP_MAX_M)
STONE_MATS = {"in_kmstone_nh": "bne_in_kmstone_nh", "in_kmstone_sh": "bne_in_kmstone_sh"}
SHELTER_MAT = "bne_in_shelter"
# the shelter's collision boxes (its frame, in the shape's frame: x across, the street at -x; y along): (lo, hi)
SHELTER_BOXES = [((-1.30, -2.37, -0.05), (1.30, 2.37, 0.24)),            # the plinth
                 ((0.33, -1.99, 0.24), (0.77, 1.99, 2.45)),              # the back wall and its panels
                 ((-0.78, -2.0, 0.24), (-0.34, -1.8, 2.45)),             # the front posts
                 ((-0.78, 1.8, 0.24), (-0.34, 2.0, 2.45)),
                 ((-1.28, -2.37, 2.38), (1.24, 2.37, 2.95))]             # the roof
STONE_BOX = ((-0.11, -0.25, -0.1), (0.11, 0.25, 0.9))


def blender_exe(given=None):
    for c in (given, os.environ.get("BLENDER"), shutil.which("blender"),
              r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe",
              "/Applications/Blender.app/Contents/MacOS/Blender"):
        if c and Path(c).exists():
            return c
    sys.exit("Blender not found: --blender PATH or $BLENDER (5.2+)")


def from_json(path, mat):
    """The Blender export (triangles with normals and UVs) as a Mesh in one material."""
    m = Mesh()
    tris = m.tri.setdefault(mat, [])
    for t in json.load(open(path))["tris"]:
        k = len(m.p)
        for v, n, uv in zip(t["v"], t["n"], t["uv"]):
            m.p.append(np.asarray(v, np.float64))
            m.n.append(np.asarray(n, np.float64))
            m.uv.append((float(uv[0]), float(uv[1])))
        tris.append((k, k + 1, k + 2))
    return m


def boxes(mat, bxs):
    m = Mesh()
    for lo, hi in bxs:
        lo, hi = np.asarray(lo, np.float64), np.asarray(hi, np.float64)
        m.box(mat, (lo + hi) / 2, (hi - lo) / 2)
    return m


def material(name, texture, rough, double=False):
    return {"name": name, "mapTo": name, "class": "Material", "version": 1.5,
            "persistentId": str(uuid.uuid5(uuid.NAMESPACE_URL, "beamng-earth:" + name)),
            "Stages": [{"baseColorMap": texture, "baseColorFactor": [1, 1, 1, 1], "metallicFactor": 0,
                        "roughnessFactor": rough}], "doubleSided": double}


def write_materials(folder, mats):
    (folder / "main.materials.json").write_text(json.dumps(mats, indent=2) + "\n", encoding="utf-8")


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


def texture_name(folder, stem):
    """The material's texture: the DDS when its source is in (mod_textures_dds.py ran), else the PNG drawn here."""
    src = ROOT / "mod/texture_sources" / folder.relative_to(ROOT / "mod/beamng_earth") / f"{stem}.webp"
    return f"{VFS}/{folder.name}/{stem}." + ("dds" if src.exists() else "png")


def build(shelter_src=None, blender=None):
    lua = ["-- Generated by tools/build_india_props.py", "return {"]
    with tempfile.TemporaryDirectory() as tmp:
        cmd = [blender_exe(blender), "-b", "--factory-startup", "--python-exit-code", "1", "-P", str(BLENDER_SCRIPT),
               "--", tmp] + ([str(shelter_src)] if shelter_src else [])
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
        stones = ART / "in_stones"
        stones.mkdir(parents=True, exist_ok=True)
        mats = {}
        for group, mat in STONE_MATS.items():
            name = "bne_" + group
            mesh = from_json(Path(tmp) / "stone_mesh.json", mat)
            write_dae(stones / f"{name}.dae", name, [(16, mesh), (2, boxes(mat, [STONE_BOX]))], boxes(mat, [STONE_BOX]))
            lua.append(f"  {group} = {{ '{VFS}/in_stones/{name}', {STONE_H:g}, {STONE_FAR_M} }},")
            stem = "stone_" + group[-2:] + ".color"
            shutil.copy(Path(tmp) / f"{stem}.png", stones / f"{stem}.png")
            mats[mat] = material(mat, texture_name(stones, stem), .8)
        write_materials(stones, mats)
        shelters = ART / "in_shelters"
        shelters.mkdir(parents=True, exist_ok=True)
        name = "bne_" + SHELTER_GROUP
        lua.append(f"  {SHELTER_GROUP} = {{ '{VFS}/in_shelters/{name}', {SHELTER_DIMS[4]:g}, {SHELTER_FAR_M} }},")
        if shelter_src:
            mesh = from_json(Path(tmp) / "shelter_mesh.json", SHELTER_MAT)
            col = boxes(SHELTER_MAT, SHELTER_BOXES)
            write_dae(shelters / f"{name}.dae", name, [(48, mesh), (2, col)], col)
            shutil.copy(Path(tmp) / "shelter.color.png", shelters / "shelter.color.png")
        write_materials(shelters, {SHELTER_MAT: material(SHELTER_MAT, texture_name(shelters, "shelter.color"), .55,
                                                        double=True)})
    kerbs = ART / "in_kerbs"
    kerbs.mkdir(parents=True, exist_ok=True)
    if not (ROOT / "mod/texture_sources" / kerbs.relative_to(ROOT / "mod/beamng_earth") / "kerb.color.webp").exists():
        kerb_texture(kerbs / "kerb.color.png")      # (then tools/mod_textures_dds.py: the source, the DDS name)
    write_materials(kerbs, {"bne_in_kerb": material("bne_in_kerb", texture_name(kerbs, "kerb.color"), .8)})
    CATALOG.write_text("\n".join([*lua, "}", ""]), encoding="utf-8")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--shelter", help="the shelter's source scene.gltf (left out: the shelter is not rebuilt)")
    ap.add_argument("--blender", help="Blender 5.2+ (else $BLENDER or the usual install)")
    a = ap.parse_args()
    build(a.shelter, a.blender)
