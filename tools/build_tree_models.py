#!/usr/bin/env python3
"""Build original deterministic broadleaf/orchard prototypes, three LODs and trunk collisions.

Offline authoring, not server generation. Uses the existing Collada writer and DDS source pipeline.
python tools/build_tree_models.py
"""
import hashlib
import json
import math
from pathlib import Path
import random
import sys
import uuid

import numpy as np
from PIL import Image
from build_rail_crossing_props import Mesh, write_dae

ROOT = Path(__file__).resolve().parents[1]
REL = Path("levels/beamng_earth/art/shapes/beamngEarth/trees_europe")
OUT = ROOT / "mod/beamng_earth" / REL
SRC = ROOT / "mod/texture_sources"
sys.path.insert(0, str(ROOT))
import modtextures

# Shape parameters are authored hypotheses, not surveyed measurements or exact botanical reconstructions.
# height, crown radius, crown base as height share, stem radius, botanical habit.
PROFILES = {
    "oak": (16., 6.7, .30, .46, "spreading"),
    "maple": (15., 5.3, .32, .32, "rounded"),
    "birch": (16., 3.8, .34, .19, "drooping"),
    "beech": (19., 5.5, .32, .38, "rounded"),
    "apple": (4.8, 3.0, .24, .16, "vase"),
    "pear": (6.5, 2.6, .26, .18, "upright"),
    "cherry": (6.8, 3.6, .25, .20, "vase"),
    "plum": (5.2, 2.8, .25, .14, "vase"),
}
FOLIAGE = "bne_tree_europe_foliage"
BARK = "bne_tree_europe_bark"


def unit(v):
    return v / max(float(np.linalg.norm(v)), 1e-10)


def tube(mesh, a, b, r0, r1, sides, caps=False):
    axis = unit(b - a)
    u = unit(np.cross(axis, [0., 1., 0.] if abs(axis[1]) < .9 else [1., 0., 0.]))
    v = np.cross(axis, u)
    length = float(np.linalg.norm(b - a))
    rings = [[p + r * (math.cos(i * 2 * math.pi / sides) * u + math.sin(i * 2 * math.pi / sides) * v)
              for i in range(sides)] for p, r in ((a, r0), (b, r1))]
    for i in range(sides):
        j = (i + 1) % sides
        k = len(mesh.p)
        mesh.face(BARK, [rings[0][i], rings[0][j], rings[1][j], rings[1][i]],
                  [(i / sides, 0), (j / sides if j else 1, 0), (j / sides if j else 1, length), (i / sides, length)])
        # Smooth cylindrical normals, keeping UV seam vertices separate.
        for n, (ring, side) in enumerate(((0, i), (0, j), (1, j), (1, i))):
            mesh.n[k + n] = unit(rings[ring][side] - (a if ring == 0 else b))
    if caps:
        mesh.face(BARK, rings[0][::-1])
        mesh.face(BARK, rings[1])


def architecture(species, variant):
    rng = random.Random(104729 * (list(PROFILES).index(species) + 1) + variant * 7919)
    h, width, base, radius, habit = PROFILES[species]
    width *= .91 + .18 * rng.random()
    segments, anchors = [], []
    # Continuous curved leader; low orchard leaders terminate before the open vase centre.
    stem_top = h * (.40 if habit == "vase" else .65 if habit in ("spreading", "rounded") else .93)
    stem = [np.array([.11 * math.sin(i * .8 + variant) * i / 6,
                      .09 * math.sin(i * 1.3) * i / 6, stem_top * i / 6]) for i in range(7)]
    for i in range(6):
        segments.append((stem[i], stem[i + 1], radius * (1 - i / 7) ** 1.2,
                         radius * (1 - (i + 1) / 7) ** 1.2, 0))
    limbs = 12 if habit != "vase" else 7
    for i in range(limbs):
        az = i * 2.399963 + rng.uniform(-.65, .65) + variant
        band = i / (limbs - 1)
        attach_z = h * (base + (.28 * band if habit in ("spreading", "rounded") else .40 * band if habit != "vase" else .10 * band))
        a = np.array([0., 0., min(attach_z, stem_top * .95)])
        spread = width * ((.55 + .42 * math.sin(math.pi * band)) if habit in ("spreading", "rounded") else
                          .88 - .40 * band if habit != "vase" else .85)
        spread *= rng.uniform(.85, 1.10)
        end_z = h * (.52 + .36 * band + rng.uniform(-.06, .06) if habit != "vase" else .65 + .22 * rng.random())
        end = np.array([math.cos(az) * spread, math.sin(az) * spread, end_z])
        mid = a * .45 + end * .55
        mid[2] -= h * .04
        r = radius * (.48 - .16 * band)
        segments.extend(((a, mid, r, r * .64, 1), (mid, end, r * .64, r * .19, 1)))
        for j in range(7):
            f = .30 + j * .10
            p = mid * (1 - f) + end * f
            angle = az + (1 if j % 2 else -1) * rng.uniform(.55, 1.5)
            reach = width * rng.uniform(.18, .36)
            q = p + np.array([math.cos(angle) * reach, math.sin(angle) * reach, h * rng.uniform(.035, .12)])
            if habit == "drooping":
                q[2] -= h * .08
            q[2] = min(q[2], h * .98)
            segments.append((p, q, r * .25, r * .055, 2))
            for n in range(4):
                tip = q + np.array([rng.uniform(-1, 1) * width * .11,
                                    rng.uniform(-1, 1) * width * .11, rng.uniform(-.06, .05) * h])
                tip[2] = min(tip[2], h)
                segments.append((q, tip, r * .055, .003, 3))
                anchors.append(tip)
    # Cards share their positions across LODs, including stable random orientation and tint material.
    cards = []
    size = max(.45, width * .18)
    for anchor in anchors:
        for k in range(5):
            c = anchor + np.array([rng.uniform(-.55, .55), rng.uniform(-.55, .55), rng.uniform(-.4, .4)]) * size
            normal = unit(np.array([rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-.65, 1)]))
            u = unit(np.cross(normal, [0, 0, 1] if abs(normal[2]) < .9 else [0, 1, 0]))
            v = np.cross(normal, u)
            angle = rng.random() * math.tau
            u, v = u * math.cos(angle) + v * math.sin(angle), -u * math.sin(angle) + v * math.cos(angle)
            cards.append((c, u, v, size * rng.uniform(.8, 1.2)))
    return segments, cards, stem


def meshes(species, variant):
    segments, cards, stem = architecture(species, variant)
    cell = list(PROFILES).index(species)
    col, row = cell % 4, cell // 4
    u0, u1 = col / 4 + .001, (col + 1) / 4 - .001
    v0, v1 = 1 - (row + 1) / 2 + .001, 1 - row / 2 - .001
    lods = []
    for size, sides, depth, stride, scale in ((160, 9, 3, 1, 1), (50, 6, 2, 3, 1.15), (8, 4, 1, 9, 1.55)):
        mesh = Mesh()
        for a, b, r0, r1, level in segments:
            if level <= depth and np.linalg.norm(b - a) > .001:
                tube(mesh, a, b, r0, r1, max(3, sides - level))
        for c, u, v, w in cards[::stride]:
            u, v = u * w * scale / 2, v * w * scale / 2
            mesh.face(FOLIAGE, [c - u - v, c + u - v, c + u + v, c - u + v],
                      [(u0, v0), (u1, v0), (u1, v1), (u0, v1)])
        lods.append((size, mesh))
    collision = Mesh()
    radius = PROFILES[species][3]
    # Three closed sections follow the entire leader; never collide with the alpha-card crown.
    for i in (0, 2, 4):
        tube(collision, stem[i], stem[i + 2], radius * (1 - i / 7) ** 1.2,
             radius * (1 - (i + 2) / 7) ** 1.2, 6, caps=True)
    return lods, collision


def textures():
    entries = modtextures.manifest()
    atlas = Image.open(ROOT / "tools/tree_assets/foliage_atlas.png").convert("RGBA")
    if atlas.getchannel("A").getextrema() != (0, 255):
        raise ValueError("Foliage atlas must have transparent and opaque pixels")
    # GPU block-compressed textures need power-of-two dimensions. Same 2:1 grid, same UVs.
    atlas = atlas.resize((2048, 1024), Image.Resampling.LANCZOS)
    inputs = {
        "foliage.color": (atlas, "BC7_SRGB", "color"),
        "foliage_opacity.data": (atlas.getchannel("A"), "BC4", "data"),
    }
    bark = ROOT / "dist/tree-textures/bark_willow"
    for source, name, fmt, role in (("diff", "bark.color", "BC7_SRGB", "color"),
                                     ("nor_dx", "bark.normal", "BC5", "normal"),
                                     ("rough", "bark.data", "BC4", "data")):
        inputs[name] = (Image.open(bark / f"bark_willow_{source}_2k.png").convert("L" if role == "data" else "RGB"), fmt, role)
    for name, (im, fmt, role) in inputs.items():
        rel = (REL / name).as_posix()
        dst = SRC / (rel + ".webp")
        dst.parent.mkdir(parents=True, exist_ok=True)
        im.save(dst, "WEBP", lossless=True, exact=True, method=4)
        entries[rel + ".dds"] = {"source": rel + ".webp", "format": fmt, "role": role}
    manifest = ROOT / "mod/texture_sources/textures.json"
    value = json.loads(manifest.read_text(encoding="utf-8"))
    value["textures"] = dict(sorted(entries.items()))
    manifest.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")
    mats = {}
    for name, leaf in ((BARK, False), (FOLIAGE, True)):
        prefix = "/" + REL.as_posix() + "/"
        stage = {"baseColorMap": prefix + ("foliage.color.dds" if leaf else "bark.color.dds"),
                 "roughnessFactor": .85, "metallicFactor": 0}
        if leaf:
            stage["opacityMap"] = prefix + "foliage_opacity.data.dds"
        else:
            stage.update(normalMap=prefix + "bark.normal.dds", roughnessMap=prefix + "bark.data.dds")
        mat = {"name": name, "mapTo": name, "class": "Material", "version": 1.5,
               "persistentId": str(uuid.uuid5(uuid.NAMESPACE_URL, "beamng-earth/" + name)),
               "Stages": [stage, {}, {}, {}], "doubleSided": leaf}
        if leaf:
            mat.update(alphaTest=True, alphaRef=80, invertBackFaceNormals=True, subSurface=True, subSurfaceIntensity=.4)
        mats[name] = mat
    (OUT / "main.materials.json").write_text(json.dumps(mats, indent=2) + "\n", encoding="utf-8")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    textures()
    report = []
    for species in PROFILES:
        for variant in range(2):
            name = f"bne_tree_{species}_{chr(97 + variant)}"
            lods, col = meshes(species, variant)
            path = OUT / (name + ".dae")
            write_dae(path, name, lods, col)
            # Correct the reused serializer's authoring-tool attribution.
            text = path.read_text(encoding="utf-8").replace("tools/build_rail_crossing_props.py", "tools/build_tree_models.py")
            path.write_text(text, encoding="utf-8")
            xyz = np.asarray(lods[0][1].p)
            report.append({"name": name, "species_profile": species, "status": "prototype_not_botanically_certified",
                           "height": float(xyz[:, 2].max()), "bounds": [xyz.min(axis=0).tolist(), xyz.max(axis=0).tolist()],
                           "lod_triangles": {str(s): sum(map(len, m.tri.values())) for s, m in lods},
                           "collision_triangles": sum(map(len, col.tri.values())),
                           "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
            print(name, report[-1]["lod_triangles"], flush=True)
    (ROOT / "tools/tree_assets/models.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
