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
from PIL import Image, ImageFilter, ImageOps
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
FOREST_HEIGHTS = {"oak": 32., "maple": 29., "birch": 28., "beech": 36.}
BARK_PROFILES = ("oak", "maple", "birch", "beech")
SHAPE_REVISION = '_bark_v3'  # new resource paths prevent reuse of the pre-imposter shape cache


def model_filename(name):
    return name + SHAPE_REVISION + '.dae'


def model_specs():
    for species in PROFILES:
        for tall in ((False, True) if species in FOREST_HEIGHTS else (False,)):
            for variant in range(2):
                yield species, variant, tall, f"bne_tree_{species}{'_tall' if tall else ''}_{chr(97 + variant)}"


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


def swept_trunk(mesh, points, radii, sides, lobes=0., caps=False):
    """Continuous rings with transported frames: no cracks, reset UVs or tube joints at bends."""
    tangents = [unit(points[min(i + 1, len(points) - 1)] - points[max(0, i - 1)]) for i in range(len(points))]
    u = unit(np.cross(tangents[0], [0., 1., 0.]))
    rings, normals, lengths = [], [], [0.]
    for i, (p, r, tangent) in enumerate(zip(points, radii, tangents)):
        u = unit(u - tangent * np.dot(u, tangent))
        v = np.cross(tangent, u)
        if i:
            lengths.append(lengths[-1] + float(np.linalg.norm(p - points[i - 1])))
        ring, nr = [], []
        lo, hi = max(0, i - 1), min(len(points) - 1, i + 1)
        dr = (radii[hi] - radii[lo]) / np.linalg.norm(points[hi] - points[lo])
        for j in range(sides):
            a = j * math.tau / sides
            radial = math.cos(a) * u + math.sin(a) * v
            # Root collar ribs fade into subtly oval, irregular trunk rings above the base.
            t = (p[2] - points[0][2]) / (points[-1][2] - points[0][2])
            shape = 1 + lobes * math.exp(-t * 11.2) * math.cos(5 * a + .3) + .035 * math.cos(2 * a + .7)
            # Low-amplitude irregular cambium plus local old-growth swellings, represented in geometry.
            shape += .025 * math.sin(7 * a + p[2] * 1.3) + .015 * math.cos(3 * a - p[2])
            for z, angle in ((.20, .7), (.39, 3.8), (.62, 2.2)):
                da = math.atan2(math.sin(a - angle), math.cos(a - angle))
                shape += .18 * math.exp(-((t - z) / .065) ** 2 - (da / .55) ** 2)
            ring.append(p + radial * r * shape)
            nr.append(unit(radial - dr * tangent))
        rings.append(ring)
        normals.append(nr)
    # About one repeat per metre of circumference and length, shared by every ring.
    repeats = max(1., math.tau * radii[len(radii) // 3])
    for i in range(len(points) - 1):
        for j in range(sides):
            k, start = (j + 1) % sides, len(mesh.p)
            mesh.face(BARK, [rings[i][j], rings[i][k], rings[i + 1][k], rings[i + 1][j]],
                      [(j / sides * repeats, lengths[i]), ((j + 1) / sides * repeats, lengths[i]),
                       ((j + 1) / sides * repeats, lengths[i + 1]), (j / sides * repeats, lengths[i + 1])])
            for n, (row, side) in enumerate(((i, j), (i, k), (i + 1, k), (i + 1, j))):
                mesh.n[start + n] = normals[row][side]
    if caps:
        mesh.face(BARK, rings[0][::-1])
        mesh.face(BARK, rings[-1])


def stem_at(stem, z):
    points = stem["paths"][0][0]
    i = min(len(points) - 2, max(0, int(np.searchsorted([p[2] for p in points], z)) - 1))
    f = np.clip((z - points[i][2]) / (points[i + 1][2] - points[i][2]), 0., 1.)
    return points[i] * (1 - f) + points[i + 1] * f


def architecture(species, variant, tall=False):
    rng = random.Random(104729 * (list(PROFILES).index(species) + 1) + variant * 7919 + 65537 * tall)
    h, width, base, radius, habit = PROFILES[species]
    if tall:
        h, width, base, radius = FOREST_HEIGHTS[species], width * .82, .52, radius * 1.22
    width *= .91 + .18 * rng.random()
    segments, anchors = [], []
    stem_top = h * (.40 if habit == "vase" else .88 if tall else .65 if habit in ("spreading", "rounded") else .93)
    bend = h * (.035 if tall else .055 if habit != "vase" else .09)
    phase = rng.uniform(0, math.tau)
    direction = np.array([math.cos(phase), math.sin(phase)])
    side = np.array([-direction[1], direction[0]])
    points, radii = [], []
    for t in np.linspace(0, 1, 17):
        # Independent leaning / S-shaped leaders. Smooth at ground; no displacement of the planted origin.
        along = (.72 * t * t + .32 * math.sin(math.pi * t)) if variant == 0 else (.38 * t + .65 * math.sin(2 * math.pi * t) * t)
        offset = bend * (direction * along + side * (.26 * math.sin(math.pi * 1.5 * t) * t))
        points.append(np.array([offset[0], offset[1], stem_top * t]))
        radii.append(radius * ((1 - .88 * t) ** 1.12) * (1 + .55 * math.exp(-t * 20)))
    paths = [(points, radii)]
    stem = {"paths": paths, "height": h, "tall": tall}
    # B variants have a separate living leader emerging within the trunk, not a detached branch.
    if variant == 1 and species != "birch":
        origin = stem_at(stem, stem_top * .45)
        fork, rr = [], []
        for t in np.linspace(0, 1, 11):
            reach = width * (.23 if tall else .38) * (t + .15 * math.sin(math.pi * t))
            fork.append(origin + np.array([direction[0] * reach, direction[1] * reach, h * .34 * t]))
            rr.append(radius * .50 * (1 - .92 * t) ** 1.1)
        paths.append((fork, rr))
    limbs = 12 if habit != "vase" else 7
    for i in range(limbs):
        az = i * 2.399963 + rng.uniform(-.65, .65) + variant
        band = i / (limbs - 1)
        attach_z = h * (base + (.28 * band if habit in ("spreading", "rounded") else .40 * band if habit != "vase" else .10 * band))
        a = stem_at(stem, min(attach_z, stem_top * .95))
        spread = width * ((.55 + .42 * math.sin(math.pi * band)) if habit in ("spreading", "rounded") else
                          .88 - .40 * band if habit != "vase" else .85)
        spread *= rng.uniform(.85, 1.10)
        end_z = h * ((.63 + .29 * band if tall else .52 + .36 * band) + rng.uniform(-.04, .04) if habit != "vase" else .65 + .22 * rng.random())
        leader = stem_at(stem, min(end_z, stem_top))
        end = np.array([leader[0] + math.cos(az) * spread, leader[1] + math.sin(az) * spread, end_z])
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


def meshes(species, variant, tall=False):
    segments, cards, stem = architecture(species, variant, tall)
    cell = list(PROFILES).index(species)
    col, row = cell % 4, cell // 4
    u0, u1 = col / 4 + .001, (col + 1) / 4 - .001
    v0, v1 = 1 - (row + 1) / 2 + .001, 1 - row / 2 - .001
    lods = []
    for size, sides, depth, stride, scale in ((160, 9, 3, 1, 1), (50, 6, 2, 3, 1.15), (8, 4, 1, 9, 1.55)):
        mesh = Mesh()
        for points, radii in stem["paths"]:
            step = 1 if size == 160 else 2 if size == 50 else 4
            indices = list(range(0, len(points) - 1, step)) + [len(points) - 1]
            swept_trunk(mesh, [points[i] for i in indices], [radii[i] for i in indices],
                        sides + (3 if size == 160 else 0), lobes=.12)
        for a, b, r0, r1, level in segments:
            if level <= depth and np.linalg.norm(b - a) > .001:
                tube(mesh, a, b, r0, r1, max(3, sides - level))
        for c, u, v, w in cards[::stride]:
            u, v = u * w * scale / 2, v * w * scale / 2
            mesh.face(FOLIAGE, [c - u - v, c + u - v, c + u + v, c - u + v],
                      [(u0, v0), (u1, v0), (u1, v1), (u0, v1)])
        lods.append((size, mesh))
    collision = Mesh()
    # Curved closed colliders follow the same centre lines, radii and root flare as the visible trunks.
    for path_index, (points, radii) in enumerate(stem["paths"]):
        step, sides = (2, 6) if path_index == 0 else (2, 5)
        indices = list(range(0, len(points) - 1, step)) + [len(points) - 1]
        swept_trunk(collision, [points[i] for i in indices], [radii[i] for i in indices], sides, lobes=.12, caps=True)
    if species in BARK_PROFILES:
        for mesh in [m for _, m in lods] + [collision]:
            mesh.tri[BARK + '_' + species] = mesh.tri.pop(BARK)
    return lods, collision


def bark_maps():
    """Species-look authoring maps. Height/normal/roughness are artistic estimates, not measured PBR scans."""
    atlas = Image.open(ROOT / "tools/tree_assets/bark_atlas.png").convert("RGB")
    out = {}
    for i, species in enumerate(BARK_PROFILES):
        x, y = i % 2, i // 2
        tile = atlas.crop((x * atlas.width // 2, y * atlas.height // 2,
                           (x + 1) * atlas.width // 2, (y + 1) * atlas.height // 2))
        # Downsample the 627px authored tile to GPU-compatible 512px; no artificial upscaling.
        tile = tile.resize((512, 512), Image.Resampling.LANCZOS)
        gray = np.asarray(tile.convert('L').filter(ImageFilter.GaussianBlur(.65)), dtype=np.float64) / 255.
        strength = (6., 4., 2., 1.2)[i]
        # Periodic central differences, DirectX green convention, no discontinuous derivative at texture wrap.
        gx = (np.roll(gray, -1, axis=1) - np.roll(gray, 1, axis=1)) * .5 * strength
        gy = (np.roll(gray, -1, axis=0) - np.roll(gray, 1, axis=0)) * .5 * strength
        normal = np.stack((-gx, -gy, np.ones_like(gx)), axis=-1)
        normal /= np.linalg.norm(normal, axis=-1, keepdims=True)
        normal = Image.fromarray(np.uint8(np.clip((normal + 1) * 127.5, 0, 255)))
        rough = Image.fromarray(np.uint8(np.clip((.78 + .16 * (1 - gray)) * 255, 0, 255)))
        out[species] = (tile, normal, rough)
    return out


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
    for species, (color, normal, rough) in bark_maps().items():
        preview = ROOT / 'dist/tree-bark-preview'
        preview.mkdir(parents=True, exist_ok=True)
        color.save(preview / (species + '.color.png'))
        r, g, b = normal.split()
        Image.merge('RGB', (r, ImageOps.invert(g), b)).save(preview / (species + '.normal_gl.png'))
        rough.save(preview / (species + '.rough.png'))
        inputs.update({species + '_bark.color': (color, 'BC7_SRGB', 'color'),
                       species + '_bark.normal': (normal, 'BC5', 'normal'),
                       species + '_bark.data': (rough, 'BC4', 'data')})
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
    for name, leaf in [(BARK, False), (FOLIAGE, True)] + [(BARK + '_' + s, False) for s in BARK_PROFILES]:
        prefix = "/" + REL.as_posix() + "/"
        stage = {"baseColorMap": prefix + ("foliage.color.dds" if leaf else "bark.color.dds"),
                 "roughnessFactor": .85, "metallicFactor": 0}
        if leaf:
            stage["opacityMap"] = prefix + "foliage_opacity.data.dds"
        else:
            stage.update(normalMap=prefix + "bark.normal.dds", roughnessMap=prefix + "bark.data.dds")
            if name.startswith(BARK + '_'):
                species = name.removeprefix(BARK + '_')
                stage.update(baseColorMap=prefix + species + '_bark.color.dds',
                             normalMap=prefix + species + '_bark.normal.dds',
                             roughnessMap=prefix + species + '_bark.data.dds', roughnessFactor=1.)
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
    for species, variant, tall, name in model_specs():
        lods, col = meshes(species, variant, tall)
        lods = [(size, mesh) for size, (_, mesh) in zip((600, 180, 60), lods)]
        path = OUT / model_filename(name)
        write_dae(path, name, lods, col)
        text = path.read_text(encoding="utf-8").replace("tools/build_rail_crossing_props.py", "tools/build_tree_models.py")
        text = text.replace('<node id="start01" name="start01">',
                            '<node id="bb_autobillboard25" name="bb_autobillboard25"/>'
                            '<node id="start01" name="start01">')
        path.write_text(text, encoding="utf-8")
        path.with_suffix('.dae.asset.json').write_text(json.dumps({'imposters': [{
            'detailLevel': 2, 'dimension': 256, 'equatorSteps': 16, 'includePoles': False,
            'polarAngle': 0, 'polarSteps': 0, 'size': 25}]}, indent=2) + '\n', encoding='utf-8')
        xyz = np.asarray(lods[0][1].p)
        report.append({"name": name, "asset_file": path.name, "species_profile": species, "tall_forest": tall,
                       "status": "prototype_not_botanically_certified",
                       "height": float(xyz[:, 2].max()), "bounds": [xyz.min(axis=0).tolist(), xyz.max(axis=0).tolist()],
                       "lod_triangles": {str(s): sum(map(len, m.tri.values())) for s, m in lods},
                       "collision_triangles": sum(map(len, col.tri.values())),
                       "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        print(name, round(report[-1]["height"], 1), "m", report[-1]["lod_triangles"], flush=True)
    (ROOT / "tools/tree_assets/models.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    from update_tree_catalog import write_catalog
    write_catalog(report)


if __name__ == "__main__":
    main()
