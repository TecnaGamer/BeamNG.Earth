"""Build India's street and roadside trees (server/indiatrees.py's groups) into the mod's COLLADA shapes and materials.

    python3 tools/build_india_trees.py (--models DIR|FILE ... | --library DIR [--models-dir DIR]) [--blender PATH/blender.exe]
                                       [--review DIR] [--keep DIR]
    python3 tools/mod_textures_dds.py <the PNGs this wrote>     # (this runs it for you unless --no-dds)

Sources: --models takes model files or folders; or --library (else $INDIA_TREE_LIBRARY: the folder holding the
LIBRARY_MODELS below) and --models-dir (else $INDIA_TREE_MODELS: a folder of further downloaded models).

The meshes come from Blender (tools/blender_india_trees.py, run here in the background): each model (CC BY glTF / GLB,
read as data only, CREDITS.md "Indian trees") put at game scale, its wood decimated, its leaves left whole. This script
thins the leaves to each level's triangle budget, packs the textures into one bark and one leaf atlas a tree and
writes, per tree, as the stock East Coast USA trees are made:

in_trees/bne_in_tree_<species>_<n>.dae               nodes base00 > (bb_autobillboard25, start01 > (Colmesh_..-1, the
                                                     levels bne_in_tree_<species>_<n>_a700 / _a300 / _a150))
in_trees/bne_in_tree_<species>_<n>.dae.asset.json    the imposter's settings (the engine bakes it at first use, cached
                                                     beside the shape; a shape with no imposter draws solid orange far
                                                     off: trees.lua)
in_trees/main.materials.json                         bne_in_tree_<species>_<n>_bark / _leaf (the leaf: alpha test,
                                                     double sided, translucent as the stock leaves)
in_trees/*.png                                       the textures (tools/mod_textures_dds.py makes their sources)
inTreeAssets.lua                                     the forest groups: (shape, height) per species (trees.lua)

Budgets (triangles): LOD0 5000, LOD1 1600, LOD2 400 (BUDGET); bark atlas 512, leaf atlas 1024 a side at most (BARK_MAX, LEAF_MAX).
"""
import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid
import zlib

try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:
    pass
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_rail_crossing_props import Mesh, _geom, _f  # noqa: E402

VFS = "/levels/beamng_earth/art/shapes/beamngEarth"
ART = ROOT / "mod/beamng_earth" / VFS.lstrip("/")
FOLDER = "in_trees"
CATALOG = ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/inTreeAssets.lua"
BLENDER_SCRIPT = Path(__file__).resolve().with_name("blender_india_trees.py")
REVIEW_SCRIPT = Path(__file__).resolve().with_name("blender_india_trees_review.py")
LIBRARY_MODELS = ("bodhi_tree/bodhi_tree.glb", "realistic_hd_chinaberry_tree_330/realistic_hd_chinaberry_tree_330.glb",
              "realistic_hd_chinaberry_tree_2730/realistic_hd_chinaberry_tree_2730.glb",
              "chinese_banyan_ficus_microcarpa/chinese_banyan_ficus_microcarpa.glb",
              "eucalyptus_tree_scan/eucalyptus_tree_scan.glb")
SIZES = (1000, 500, 250)            # the levels' sizes (px): a level is shown down to this size on screen. Stock trees: a600/a400/a200
                                    # (the median of the ECA ones), forests a750/a500/a250 and a1000/a500/a250: these switch to
                                    # the next level at least as soon
BUDGET = (5000, 1600, 400)          # triangles per level (the wood included)
SLENDER = {"bne_in_tree_neem_2", "bne_in_tree_gulmohar_1", "bne_in_tree_eucalyptus_1"}
SLENDER_LOD0 = 3500
IMPOSTER = {"imposters": [{"detailLevel": 0, "dimension": 128, "equatorSteps": 16, "includePoles": False,
                           "polarAngle": 0, "polarSteps": 0, "size": 25}]}
BARK_MAX, LEAF_MAX = 512, 1024
MAX_GROW = 7.0          # a cluster's card is at most this much larger across than the card it stands for
GROUP_OF = {"neem": "in_neem", "peepal": "in_peepal", "mango": "in_mango", "gulmohar": "in_gulmohar",
            "banyan": "in_banyan", "eucalyptus": "in_eucalyptus"}


def blender_exe(given=None):
    for c in (given, os.environ.get("BLENDER"), shutil.which("blender"),
              r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe",
              "/Applications/Blender.app/Contents/MacOS/Blender"):
        if c and Path(c).exists():
            return c
    sys.exit("Blender not found: --blender PATH or $BLENDER (5.2+)")


def model_sources(library, models_dir):
    """The model files and folders to build from: LIBRARY_MODELS under library, and models_dir whole. Exits naming what is
    missing when nothing is found (nothing is read from a fixed place)."""
    srcs, missing = [], []
    if library:
        for m in LIBRARY_MODELS:
            (srcs if (Path(library) / m).exists() else missing).append(Path(library) / m)
    if models_dir and Path(models_dir).is_dir():
        srcs.append(Path(models_dir))
    if not srcs:
        why = ["no model source given: pass --models FILE|DIR ..., or --library DIR (or $INDIA_TREE_LIBRARY) holding "
               + ", ".join(LIBRARY_MODELS) + ", and/or --models-dir DIR (or $INDIA_TREE_MODELS)"]
        if library:
            why.append("not found under --library " + str(library) + ": " + ", ".join(m.name for m in missing))
        if models_dir:
            why.append("--models-dir is not a folder: " + str(models_dir))
        sys.exit("\n".join(why))
    for m in missing:
        print("missing model, skipped:", m, file=sys.stderr)
    return srcs


def pow2(n, cap):
    p = 1
    while p < n:
        p *= 2
    return min(p, cap)


def bleed(rgba):
    """Colour into the transparent pixels from their neighbours (no dark fringe in the mips)."""
    rgb, a = rgba[:, :, :3].astype(np.float32), rgba[:, :, 3]
    have = a > 8
    if have.all() or not have.any():
        return rgba
    acc = np.where(have[:, :, None], rgb, 0.0)
    w = have.astype(np.float32)
    for _ in range(16):
        s = np.zeros_like(acc)
        c = np.zeros_like(w)
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1)):
            s += np.roll(np.roll(acc, dy, 0), dx, 1)
            c += np.roll(np.roll(w, dy, 0), dx, 1)
        fill = (~have) & (c > 0)
        if not fill.any():
            break
        acc[fill] = s[fill] / c[fill][:, None]
        w[fill] = 1.0
        have = have | fill
    out = rgba.copy()
    solid = rgba[:, :, 3] > 8
    mean = rgb[solid].mean(axis=0)
    filled = np.where(a[:, :, None] > 8, rgb, np.where(have[:, :, None], acc, mean))   # (far off: the mean colour)
    out[:, :, :3] = filled.clip(0, 255).astype(np.uint8)
    return out


def resize(img, w, h):
    return np.asarray(Image.fromarray(img).resize((w, h), Image.LANCZOS))


def pack_leaf(images):
    """Shelf-pack RGBA images into one atlas (a power of two a side at most LEAF_MAX), scaled together as little as it
    takes: (atlas RGBA, [(x, y, w, h) px per image])."""
    for k in (1.0, 0.85, 0.7, 0.6, 0.5, 0.42, 0.35, 0.25):
        sizes = [(max(8, int(i.shape[1] * k)), max(8, int(i.shape[0] * k))) for i in images]
        for W in (256, 512, 1024, 2048):
            if W > LEAF_MAX:
                break
            order = sorted(range(len(images)), key=lambda i: -sizes[i][1])
            x = y = row = 0
            rects = {}
            ok = True
            for i in order:
                w, h = sizes[i]
                if w > W:
                    ok = False
                    break
                if x + w > W:
                    x, y, row = 0, y + row, 0
                rects[i] = (x, y, w, h)
                x += w
                row = max(row, h)
            H = y + row
            if ok and H <= LEAF_MAX:
                H = pow2(H, LEAF_MAX)
                atlas = np.zeros((H, W, 4), np.uint8)
                for i, (rx, ry, rw, rh) in rects.items():
                    atlas[ry:ry + rh, rx:rx + rw] = resize(images[i], rw, rh)
                return atlas, [rects[i] for i in range(len(images))]
    raise SystemExit("leaf atlas does not fit")


def pack_bark(images, weights):
    """The bark atlas (a power of two a side, at most BARK_MAX): one image alone, else the heaviest in the left half
    and the rest stacked in the right by weight. (atlas RGB(A) uint8, [(x, y, w, h) px per image])"""
    if len(images) == 1:
        im = images[0]
        w, h = pow2(im.shape[1], BARK_MAX), pow2(im.shape[0], BARK_MAX)
        return resize(im, w, h), [(0, 0, w, h)]
    main = int(np.argmax(weights))
    atlas = np.zeros((BARK_MAX, BARK_MAX, 4), np.uint8)
    atlas[:, :, 3] = 255
    rects = {main: (0, 0, BARK_MAX // 2, BARK_MAX)}
    atlas[:, :BARK_MAX // 2] = resize(images[main], BARK_MAX // 2, BARK_MAX)
    rest = [i for i in range(len(images)) if i != main]
    tot = sum(max(weights[i], 1e-3) for i in rest)
    y = 0
    for k, i in enumerate(rest):
        h = BARK_MAX - y if k == len(rest) - 1 else max(32, int(round(BARK_MAX * max(weights[i], 1e-3) / tot / 32)) * 32)
        h = min(h, BARK_MAX - y - 32 * (len(rest) - 1 - k))
        rects[i] = (BARK_MAX // 2, y, BARK_MAX // 2, h)
        atlas[y:y + h, BARK_MAX // 2:] = resize(images[i], BARK_MAX // 2, h)
        y += h
    return atlas, [rects[i] for i in range(len(images))]


def remap_uv(UV, M, rects, size):
    """UVs of triangles (n, 3, 2) of materials M into the atlas (size (w, h) px), each triangle wrapped into 0-1 by its
    centroid, a pixel kept in from every edge."""
    out = np.empty_like(UV)
    W, H = size
    cen = np.floor(UV.mean(axis=1))[:, None, :]
    uv = UV - cen
    for k, (x, y, w, h) in enumerate(rects):
        sel = M == k
        if not sel.any():
            continue
        u = np.clip(uv[sel][:, :, 0], 0.0, 1.0)
        v = np.clip(uv[sel][:, :, 1], 0.0, 1.0)
        out[sel, :, 0] = (x + 1 + u * (w - 2)) / W
        out[sel, :, 1] = 1.0 - (y + 1 + (1.0 - v) * (h - 2)) / H
    return out


def thin_leaves(L, budget, seed):
    """The leaf triangles for a detail level of about budget triangles, keeping the crown's whole silhouette and density:
    the leaf islands (cards, leaves) are grouped into as many clusters as the budget has cards (k-means on their centres,
    seeded), each cluster is drawn as ONE of its own islands moved to the cluster's centre and enlarged to cover the area
    of the cluster (at most MAX_GROW x across): the arrays P, N, UV, M."""
    P, N, UV, M, isl = L
    n = len(P)
    if n == 0 or budget >= n:
        return P, N, UV, M
    ids, counts = np.unique(isl, return_counts=True)
    order = np.argsort(isl, kind="stable")
    bounds = np.concatenate([[0], np.cumsum(counts)])
    cen = np.empty((len(ids), 3))
    area = np.empty(len(ids))
    tri_area = np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1) * 0.5
    for k in range(len(ids)):
        t = order[bounds[k]:bounds[k + 1]]
        cen[k] = P[t].reshape(-1, 3).mean(axis=0)
        area[k] = tri_area[t].sum()
    k_cards = int(max(1, min(len(ids), budget // max(1.0, counts.mean()))))
    rng = np.random.default_rng(seed)
    cent = cen[rng.choice(len(ids), k_cards, replace=False)]
    for _ in range(12):
        lab = ((cen[:, None, :] - cent[None, :, :]) ** 2).sum(axis=2).argmin(axis=1)
        for c in range(k_cards):
            m = lab == c
            if m.any():
                cent[c] = (cen[m] * area[m, None]).sum(axis=0) / max(area[m].sum(), 1e-9)
    lab = ((cen[:, None, :] - cent[None, :, :]) ** 2).sum(axis=2).argmin(axis=1)
    out = []
    used = 0
    for c in range(k_cards):
        m = np.flatnonzero(lab == c)
        if not len(m):
            continue
        rep = m[np.argmin(((cen[m] - cent[c]) ** 2).sum(axis=1))]
        if used + counts[rep] > budget:
            break
        used += counts[rep]
        t = order[bounds[rep]:bounds[rep + 1]]
        f = float(np.clip(math.sqrt(area[m].sum() / max(area[rep], 1e-9)), 1.0, MAX_GROW))
        out.append((cent[c] + (P[t] - cen[rep]) * f, N[t], UV[t], M[t]))
    return tuple(np.concatenate([o[i] for o in out]) for i in range(4))


def coverage(tris, box, res=192):
    """The share of the LOD0 crown's front and top silhouette (box: its bounds) the triangles cover, drawn flat."""
    from PIL import ImageDraw
    lo, hi = box
    out = []
    for ax in ((0, 2), (0, 1)):
        im = Image.new("L", (res, res), 0)
        dr = ImageDraw.Draw(im)
        span = (hi - lo)[list(ax)].max()
        for t in tris:
            pts = [((v[ax[0]] - lo[ax[0]]) / span * (res - 1), (v[ax[1]] - lo[ax[1]]) / span * (res - 1)) for v in t]
            dr.polygon(pts, fill=255)
        out.append(int((np.asarray(im) > 0).sum()))
    return out


def weld(P, N, UV, M, mats):
    """A Mesh (one material name per triangle's M) with equal corners shared."""
    m = Mesh()
    if not len(P):
        return m
    key = np.concatenate([np.round(P.reshape(-1, 3), 3), np.round(N.reshape(-1, 3), 2),
                          np.round(UV.reshape(-1, 2), 4)], axis=1)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    m.p = [np.round(P.reshape(-1, 3)[i], 3) for i in first]
    m.n = [np.round(N.reshape(-1, 3)[i], 2) for i in first]
    m.uv = [tuple(np.round(UV.reshape(-1, 2)[i], 4)) for i in first]
    tri = inv.reshape(-1, 3)
    for k, name in enumerate(mats):
        sel = tri[M == k]
        if len(sel):
            m.tri[name] = [tuple(int(v) for v in t) for t in sel]
    return m


def collision(meta, mat):
    """The trunk's proxy: a plain 6-sided cylinder, from the ground to the crown's base (3 m at least, a third of the
    height at most)."""
    r = float(min(max(meta["trunk_r"], 0.15), 1.1))
    top = float(min(max(meta["crown_base"], 3.0), meta["height"] / 3))
    m = Mesh()
    ang = [2 * math.pi * i / 6 for i in range(6)]
    ring = lambda rr, z: [np.array([rr * math.cos(a), rr * math.sin(a), z]) for a in ang]  # noqa: E731
    lo, hi = ring(r, -0.1), ring(r, top)
    for i in range(6):
        j = (i + 1) % 6
        m.face(mat, [lo[i], lo[j], hi[j], hi[i]])
    m.face(mat, list(reversed(lo)))
    m.face(mat, hi)
    return m


def eucalyptus_leaf_atlas(cols=4, rows=2, cell=(256, 512), ss=3):
    """The eucalyptus's leaf atlas, drawn here (no source model has one): cols x rows drooping sprays, each a thin stem
    with alternate sickle-shaped lanceolate leaves hanging from it, grey-green, paler toward the tips; deterministic.
    RGBA (alpha = the leaves and stems)."""
    from PIL import ImageDraw
    rng = np.random.default_rng(20261222)
    cw, ch = cell[0] * ss, cell[1] * ss
    im = Image.new("RGBA", (cw * cols, ch * rows), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    for cy in range(rows):
        for cx in range(cols):
            ox, oy = cx * cw, cy * ch
            sway = rng.uniform(-0.10, 0.10) * cw
            n = 9
            pts = [(ox + cw * 0.5 + sway * math.sin(k / (n - 1) * math.pi) , oy + ch * (0.015 + 0.40 * k / (n - 1)))
                   for k in range(n)]
            dr.line(pts, fill=(98, 78, 62, 255), width=3 * ss)
            for k in range(1, n + 1):
                t = k / n
                bx, by = pts[min(k, n - 1)]
                for side in (-1, 1):
                    if k == n and side == 1:
                        continue
                    ang = math.radians(rng.uniform(22, 52))
                    ln = rng.uniform(150, 200) * ss * (1.0 - 0.3 * t)
                    wd = rng.uniform(15, 21) * ss
                    base = rng.normal(0, 6, 3)
                    col = (int(98 + base[0] + 10 * t), int(124 + base[1] + 6 * t), int(96 + base[2] + 6 * t))
                    left, right = [], []
                    for m in range(13):
                        u = m / 12
                        cxm = bx + side * math.sin(ang) * ln * (0.55 * math.sin(u * math.pi * 0.5)) * 0.6
                        cym = by + ln * u * 0.92 - ln * 0.10 * math.sin(u * math.pi)
                        w = wd * (math.sin(math.pi * min(0.98, u ** 0.75)) ** 0.9) * 0.5
                        left.append((cxm - w, cym))
                        right.append((cxm + w, cym))
                    dr.polygon(left + right[::-1], fill=col + (255,))
                    mid = [((l[0] + r[0]) / 2, (l[1] + r[1]) / 2) for l, r in zip(left, right)][1:-2]
                    dr.line(mid, fill=(min(col[0] + 30, 255), min(col[1] + 30, 255), min(col[2] + 26, 255), 255),
                            width=max(1, ss // 2))
    return np.asarray(im.resize((cell[0] * cols, cell[1] * rows), Image.LANCZOS))


def lod_node(name, size):
    return f"{name}_a{size}"


def write_tree_dae(path, name, lods, col):
    """lods: [(size px, Mesh)] nearest first; col: the collision Mesh. The stock trees' structure (tree_oak_sml_a):
    base00 > bb_autobillboard25 and start01 > Colmesh_<name>-1 and the levels."""
    mats = sorted({k for _, m in lods for k in m.tri} | set(col.tri))
    geoms, nodes = "", ""
    bind = lambda m: ("<bind_material><technique_common>" + "".join(     # noqa: E731
        f'<instance_material symbol="{k}-mat" target="#{k}-mat"/>' for k in mats if m.tri.get(k))
        + "</technique_common></bind_material>")
    for size, m in lods:
        gid = f"{name}_{size}-g"
        geoms += _geom(gid, m, mats)
        nid = lod_node(name, size)
        nodes += f'<node id="{nid}" name="{nid}"><instance_geometry url="#{gid}">{bind(m)}</instance_geometry></node>\n'
    geoms += _geom(f"{name}-col-g", col, mats)
    nodes = (f'<node id="Colmesh_{name}-1" name="Colmesh_{name}-1"><instance_geometry url="#{name}-col-g">{bind(col)}'
             f'</instance_geometry></node>\n') + nodes
    effects = "".join(f'<effect id="{k}-fx"><profile_COMMON><technique sid="common"><lambert><diffuse>'
                      f'<color>0.8 0.8 0.8 1</color></diffuse></lambert></technique></profile_COMMON></effect>\n'
                      for k in mats)
    materials = "".join(f'<material id="{k}-mat" name="{k}"><instance_effect url="#{k}-fx"/></material>\n'
                        for k in mats)
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
<asset><contributor><authoring_tool>BeamNG.Earth tools/build_india_trees.py</authoring_tool></contributor>
<unit meter="1" name="meter"/><up_axis>Z_UP</up_axis></asset>
<library_effects>
{effects}</library_effects>
<library_materials>
{materials}</library_materials>
<library_geometries>
{geoms}</library_geometries>
<library_visual_scenes><visual_scene id="scene" name="scene">
<node id="base00" name="base00"><node id="bb_autobillboard25" name="bb_autobillboard25"/><node id="start01" name="start01">
{nodes}</node><node id="collision-1" name="collision-1"/></node>
</visual_scene></library_visual_scenes>
<scene><instance_visual_scene url="#scene"/></scene>
</COLLADA>
"""
    Path(path).write_text(xml, encoding="utf-8")


def leaf_material(name, tex):
    return {"name": name, "mapTo": name, "class": "Material", "version": 1.5,
            "persistentId": str(uuid.uuid5(uuid.NAMESPACE_URL, "beamng-earth:" + name)),
            "Stages": [{"baseColorMap": f"{VFS}/{FOLDER}/{tex}_b.color.png",
                        "opacityMap": f"{VFS}/{FOLDER}/{tex}_o.data.png", "roughnessFactor": 0.8,
                        "metallicFactor": 0}, {}, {}, {}],
            "alphaRef": 110, "alphaTest": True, "doubleSided": True, "invertBackFaceNormals": True,
            "subSurface": True, "subSurfaceIntensity": 1, "translucentZWrite": True, "groundType": "LEAVES_THIN",
            "annotation": "NATURE", "materialTag0": "beamng", "materialTag1": "vegetation",
            "materialTag2": "Natural"}


def bark_material(name, tex):
    return {"name": name, "mapTo": name, "class": "Material", "version": 1.5,
            "persistentId": str(uuid.uuid5(uuid.NAMESPACE_URL, "beamng-earth:" + name)),
            "Stages": [{"baseColorMap": f"{VFS}/{FOLDER}/{tex}_b.color.png", "baseColorFactor": [1, 1, 1, 1],
                        "roughnessFactor": 0.9, "metallicFactor": 0}, {}, {}, {}],
            "groundType": "WOOD", "roundType": "WOOD", "annotation": "NATURE", "materialTag0": "beamng",
            "materialTag1": "vegetation", "materialTag2": "Natural"}


def build_one(meta, src, folder, review):
    """One tree from the Blender stage's files: writes its shape, asset file, textures; returns (name, height, mats)."""
    stem = meta["stem"]
    name = f"bne_in_tree_{meta['species']}_{meta['n']}"
    z = np.load(src / f"{stem}.npz")
    seed = zlib.crc32(stem.encode()) & 0x7FFFFFFF
    img = lambda kind, i: np.asarray(Image.open(src / stem / f"{kind}{i}.png").convert("RGBA"))  # noqa: E731
    wood_imgs = [img("wood", i) for i in range(len(meta["wood_mats"]))]
    leaf_imgs = [img("leaf", i) for i in range(len(meta["leaf_mats"]))]
    # bark atlas, weighted by the area each material's triangles carry (LOD0's wood)
    wP, wM = z["wood0_P"], z["wood0_M"]
    area = np.linalg.norm(np.cross(wP[:, 1] - wP[:, 0], wP[:, 2] - wP[:, 0]), axis=1) * 0.5
    weights = [float(area[wM == k].sum()) for k in range(len(wood_imgs))]
    bark, brects = pack_bark(wood_imgs, weights)
    bark_rgb = bark[:, :, :3]
    leaf = None
    if leaf_imgs and len(z["leaf_P"]):
        leaf, lrects = pack_leaf(leaf_imgs)
        leaf = bleed(leaf)
    bark_name, leaf_name = name + "_bark", name + "_leaf"
    lods, tri_counts = [], []
    L = (z["leaf_P"], z["leaf_N"], z["leaf_UV"], z["leaf_M"], z["leaf_island"])
    for i in range(3):
        wood = (z[f"wood{i}_P"], z[f"wood{i}_N"], z[f"wood{i}_UV"], z[f"wood{i}_M"])
        budget = (SLENDER_LOD0 if (i == 0 and name in SLENDER) else BUDGET[i]) - len(wood[0])
        parts = []
        wuv = remap_uv(wood[2], wood[3], brects, (bark.shape[1], bark.shape[0]))
        mesh_p, mesh_n, mesh_uv, mesh_m = [wood[0]], [wood[1]], [wuv], [np.zeros(len(wood[0]), np.int32)]
        if leaf is not None:
            lp, ln, luv, lm = thin_leaves(L, max(budget, 60), seed)
            luv = remap_uv(luv, lm, lrects, (leaf.shape[1], leaf.shape[0]))
            mesh_p.append(lp)
            mesh_n.append(ln)
            mesh_uv.append(luv)
            mesh_m.append(np.ones(len(lp), np.int32))
        P, N, UV, M = (np.concatenate(a) for a in (mesh_p, mesh_n, mesh_uv, mesh_m))
        lods.append((SIZES[i], weld(P, N, UV, M, [bark_name, leaf_name])))
        tri_counts.append(len(P))
        if leaf is not None:
            if i == 0:
                box = (P.reshape(-1, 3).min(axis=0), P.reshape(-1, 3).max(axis=0))
                ref = coverage(P, box)
            cov = coverage(P, box)
            print("@@COV", name, i, [round(c / r, 2) for c, r in zip(cov, ref)], flush=True)
        parts.append((P, N, UV, M))
        if review is not None:
            np.savez_compressed(review / f"{name}_lod{i}.npz", P=P, N=N, UV=UV, M=M)
    col = collision(meta, bark_name)
    path = folder / f"{name}.dae"
    write_tree_dae(path, name, lods, col)
    (folder / f"{name}.dae.asset.json").write_text(json.dumps(IMPOSTER, indent=2) + "\n", encoding="utf-8")
    Image.fromarray(bark_rgb).save(folder / f"{name}_bark_b.color.png", optimize=True)
    mats = {bark_name: bark_material(bark_name, name + "_bark")}
    tex = {"bark": bark.shape[:2][::-1]}
    if leaf is not None:
        Image.fromarray(leaf[:, :, :3]).save(folder / f"{name}_leaf_b.color.png", optimize=True)
        Image.fromarray(leaf[:, :, 3]).save(folder / f"{name}_leaf_o.data.png", optimize=True)
        mats[leaf_name] = leaf_material(leaf_name, name + "_leaf")
        tex["leaf"] = leaf.shape[:2][::-1]
    if review is not None:
        Image.fromarray(bark_rgb).save(review / f"{name}_bark.png")
        if leaf is not None:
            Image.fromarray(leaf).save(review / f"{name}_leaf.png")
        json.dump({"name": name, "bark": bark_name, "leaf": leaf_name, "height": meta["height"],
                   "crown_r": meta["crown_r"], "has_leaf": leaf is not None},
                  open(review / f"{name}.json", "w"))
    return name, round(float(meta["height"]), 1), mats, tri_counts, tex


def build(models, blender=None, review=None, keep=None, dds=True):
    review = Path(review) if review else None
    if review:
        review.mkdir(parents=True, exist_ok=True)
    folder = ART / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(keep) if keep else Path(tmp)
        work.mkdir(parents=True, exist_ok=True)
        cmd = [blender_exe(blender), "-b", "--factory-startup", "--python-exit-code", "1", "-P", str(BLENDER_SCRIPT),
               "--", str(work)] + [str(m) for m in models]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
        metas = [json.load(open(p)) for p in sorted(work.glob("*.json"))]
        metas.sort(key=lambda m: (m["species"], m["n"]))
        rtmp = review or (Path(tmp) / "review")
        rtmp.mkdir(parents=True, exist_ok=True)
        allmats, cat, report = {}, {}, []
        for meta in metas:
            if meta["stem"] == "eucalyptus_tree_scan":       # (its leaf atlas is drawn here, not read from a model)
                Image.fromarray(eucalyptus_leaf_atlas()).save(work / meta["stem"] / "leaf0.png")
            name, h, mats, tris, tex = build_one(meta, work, folder, rtmp)
            allmats.update(mats)
            cat.setdefault(GROUP_OF[meta["species"]], []).append((name, h))
            report.append((name, h, tris, tex))
    (folder / "main.materials.json").write_text(json.dumps(allmats, indent=2) + "\n", encoding="utf-8")
    lua = ["-- Generated by tools/build_india_trees.py; edit the builder.", "return {"]
    for g in sorted(cat):
        items = ", ".join(f"{{ '{VFS}/{FOLDER}/{n}', {h:g} }}" for n, h in sorted(cat[g], key=lambda a: a[1]))
        lua.append(f"  {g} = {{ {items} }},")
    CATALOG.write_text("\n".join([*lua, "}", ""]), encoding="utf-8")
    if dds:
        pngs = sorted(str(p) for p in folder.glob("*.png"))
        if pngs:
            subprocess.run([sys.executable, str(ROOT / "tools/mod_textures_dds.py"), *pngs], check=True)
    for r in report:
        print("@@TREE", r)
    return report


def review_sheets(review, out, blender=None, report=None):
    """Renders the review intermediates (blender_india_trees_review.py) and joins the cells into one sheet a tree:
    the three levels of detail as rows, the front, the side and the top as columns."""
    from PIL import ImageDraw
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    cells = Path(review) / "cells"
    subprocess.run([blender_exe(blender), "-b", "--factory-startup", "--python-exit-code", "1", "-P",
                    str(REVIEW_SCRIPT), "--", str(review), str(cells)], check=True, stdout=subprocess.DEVNULL)
    tris = {r[0]: r[2] for r in (report or [])}
    for f in sorted(Path(review).glob("*.json")):
        name = f.stem
        sheet = None
        for lod in range(3):
            for k, v in enumerate(("front", "side", "top")):
                im = Image.open(cells / f"{name}_lod{lod}_{v}.png").convert("RGB")
                if sheet is None:
                    sheet = Image.new("RGB", (im.width * 3, im.height * 3 + 28), (255, 255, 255))
                sheet.paste(im, (k * im.width, 28 + lod * im.height))
        d = ImageDraw.Draw(sheet)
        t = tris.get(name)
        d.text((8, 8), name + ("   triangles LOD0 / LOD1 / LOD2: %d / %d / %d" % tuple(t) if t else ""), fill=(0, 0, 0))
        sheet.save(out / f"{name}.png")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="*", help="model files or folders (instead of --library / --models-dir)")
    ap.add_argument("--library", help="folder holding the LIBRARY_MODELS (else $INDIA_TREE_LIBRARY)")
    ap.add_argument("--models-dir", help="folder of further downloaded models (else $INDIA_TREE_MODELS)")
    ap.add_argument("--blender", help="Blender 5.2+ (else $BLENDER or the usual install)")
    ap.add_argument("--review", help="folder for the review intermediates (rendered by blender_india_trees_review.py)")
    ap.add_argument("--sheets", help="render a review sheet per tree into this folder")
    ap.add_argument("--keep", help="keep the Blender stage's files in this folder")
    ap.add_argument("--no-dds", action="store_true", help="leave the textures as PNGs (no mod_textures_dds.py)")
    a = ap.parse_args()
    srcs = a.models or model_sources(a.library or os.environ.get("INDIA_TREE_LIBRARY"),
                                     a.models_dir or os.environ.get("INDIA_TREE_MODELS"))
    rev = a.review or (tempfile.mkdtemp() if a.sheets else None)
    rep = build(srcs, a.blender, rev, a.keep, not a.no_dds)
    if a.sheets:
        review_sheets(rev, a.sheets, a.blender, rep)
