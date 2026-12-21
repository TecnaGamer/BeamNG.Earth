"""The Blender half of tools/build_india_trees.py: run inside Blender (5.2+, background), it reads tree models (glTF /
GLB, as data only: nothing a download ships is run), puts each at game scale and writes, per tree, an .npz of triangle
arrays and PNGs of the textures its materials use, into an output folder that build_india_trees.py turns into the
mod's COLLADA shapes.

    blender -b --factory-startup --python-exit-code 1 -P tools/blender_india_trees.py -- OUT_DIR MODEL.glb|FOLDER [...]

A folder stands for every .glb in it (name order). A model is known by its file name (MODELS below: the species, its
height in metres, which of its materials are leaves and which are dropped); one not named there is skipped with a note.

Per model:
  1. every mesh object is read at its world transform (the glTF's y-up turned to z-up by the importer), per triangle:
     corner positions, normals, UVs, the material;
  2. normalised: metres (the model scaled so that its top stands MODELS[..].h over its ground), the trunk's base at the
     origin (the trunk centre, the ground at the low end of the trunk's own vertices: root tips and anything dug under
     it are cut), z up;
  3. the materials are sorted into wood (opaque: bark, branches) and leaves (alpha: leaf cards, twigs, flower and
     fruit cards the config keeps); materials the config drops are left out;
  4. the wood is decimated here (collapse, UVs kept) to three levels of detail: WOOD_TRIS;
  5. the leaves stay whole (each connected card or leaf cluster an island): build_india_trees.py thins them to each
     level's budget by island, scaling the ones kept;
  6. a collision proxy's size (the trunk's radius at 0.6-1.8 m, the crown's base) and the crown's width are measured.
Written per model <stem>.npz (wood0/1/2 and leaf, each P, N, UV (per triangle corner), M (material index), the leaf
also island) and <stem>.json (the names of the materials, the height, the trunk radius, ...), and <stem>/<n>.png
the materials' colour textures (RGBA, 8 bit, at most 2048 a side).
"""
import json
import math
import os
import re
import struct
import sys
import zlib

import bpy
import bmesh
import numpy as np

ARGS = sys.argv[sys.argv.index("--") + 1:]
OUT = ARGS[0]
SOURCES = ARGS[1:]

WOOD_TRIS = (3200, 1000, 160)        # the wood's triangles at LOD0 / LOD1 / LOD2
MAX_TEX = 2048

# stem of the file -> species, number, height (m), leaf materials (regex), dropped materials (regex)
MODELS = {
    "bodhi_tree": dict(species="peepal", n=1, h=17.0, leaf=r"front", drop=None, author="Bodhi Tree"),
    "peepal_tree_ficus_religiosa_fig_or_bodhi_tree": dict(species="peepal", n=2, h=15.0, leaf=r"^Material\.00[123]$",
                                                        drop=None),
    "realistic_hd_chinaberry_tree_330": dict(species="neem", n=1, h=11.0, leaf=r"leaf|twig", drop=r"flower|fruit"),
    "realistic_hd_chinaberry_tree_2730": dict(species="neem", n=2, h=8.5, leaf=r"leaf|twig", drop=r"flower|fruit"),
    "chinese_banyan_ficus_microcarpa": dict(species="banyan", n=1, h=18.0, leaf=r"Leaves|Branches|Cap|Vines",
                                            drop=None),
    # a photogrammetry scan of a trunk's lower section only (1.4 m): its bark is the trunk's texture, the tree is made
    # here (euc_parts: a straight lean trunk, limbs, drooping leaf cards) with the leaf atlas the builder draws
    "eucalyptus_tree_scan": dict(species="eucalyptus", n=1, h=22.0, leaf=r"^leaf$", drop=None, procedural="eucalyptus"),
    "mango_tree": dict(species="mango", n=1, h=12.0, leaf=r"^Material\.001$", drop=None, black_key=True),
    "realistic_hd_royal_poinciana_3240": dict(species="gulmohar", n=1, h=9.0, leaf=r"leaf|twig", drop=None),
}


def write_png(path, rgba):
    """An 8-bit RGBA PNG (rgba: (h, w, 4) uint8, top row first)."""
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def upstream_image(socket, seen=None):
    """The image texture node feeding a socket (through whatever mixes it), or None."""
    seen = seen or set()
    for link in socket.links:
        node = link.from_node
        if node in seen:
            continue
        seen.add(node)
        if node.type == "TEX_IMAGE" and node.image:
            return node
        for s in node.inputs:
            got = upstream_image(s, seen)
            if got:
                return got
    return None


def material_image(mat):
    """(RGBA uint8 (h, w, 4), top row first) of the material's base colour texture, its alpha from the alpha input's
    own image if that is another, else the colour image's alpha; None when it has no texture."""
    if not mat or not mat.use_nodes:
        return None
    bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return None
    col = upstream_image(bsdf.inputs["Base Color"])
    if col is None:
        return None
    alp = upstream_image(bsdf.inputs["Alpha"])

    def pixels(img):
        w, h = img.size
        if max(w, h) > MAX_TEX:
            k = MAX_TEX / max(w, h)
            img.scale(max(1, int(w * k)), max(1, int(h * k)))
            w, h = img.size
        a = np.empty(w * h * 4, np.float32)
        img.pixels.foreach_get(a)
        return (np.clip(a.reshape(h, w, 4), 0, 1) * 255 + 0.5).astype(np.uint8)[::-1]
    rgba = pixels(col.image)
    if alp is not None and alp.image is not col.image:
        other = pixels(alp.image)
        if other.shape[:2] != rgba.shape[:2]:
            from_h, from_w = other.shape[:2]
            ys = (np.arange(rgba.shape[0]) * from_h // rgba.shape[0])
            xs = (np.arange(rgba.shape[1]) * from_w // rgba.shape[1])
            other = other[ys][:, xs]
        rgba[:, :, 3] = other[:, :, 0]
    elif alp is None:
        rgba[:, :, 3] = 255
    return rgba



LEAF_COLS, LEAF_ROWS = 4, 2          # the eucalyptus leaf atlas: sprays in cells (tools/build_india_trees.py draws it)


def tube(path, radii, sides, uv_rep, v_len):
    """A tapering tube along path (k, 3): triangles P, N, UV (u round it uv_rep times, v by length / v_len)."""
    path = np.asarray(path, np.float64)
    k = len(path)
    tan = np.gradient(path, axis=0)
    tan /= np.maximum(np.linalg.norm(tan, axis=1, keepdims=True), 1e-9)
    up = np.array([0.0, 0.0, 1.0])
    rings, norms = [], []
    n1 = np.cross(tan[0], up)
    if np.linalg.norm(n1) < 1e-6:
        n1 = np.array([1.0, 0.0, 0.0])
    n1 /= np.linalg.norm(n1)
    for i in range(k):
        n1 = n1 - tan[i] * np.dot(n1, tan[i])
        n1 /= max(np.linalg.norm(n1), 1e-9)
        n2 = np.cross(tan[i], n1)
        ang = np.linspace(0, 2 * math.pi, sides + 1)
        d = np.cos(ang)[:, None] * n1 + np.sin(ang)[:, None] * n2
        rings.append(path[i] + d * radii[i])
        norms.append(d)
    seg = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))])
    P, N, UV = [], [], []
    for i in range(k - 1):
        for j in range(sides):
            a, b, c, d = rings[i][j], rings[i][j + 1], rings[i + 1][j + 1], rings[i + 1][j]
            na, nb, nc, nd = norms[i][j], norms[i][j + 1], norms[i + 1][j + 1], norms[i + 1][j]
            ua, ub = j / sides * uv_rep, (j + 1) / sides * uv_rep
            va, vb = seg[i] / v_len, seg[i + 1] / v_len
            for tri in (((a, na, ua, va), (b, nb, ub, va), (c, nc, ub, vb)), ((a, na, ua, va), (c, nc, ub, vb), (d, nd, ua, vb))):
                P.append([t[0] for t in tri])
                N.append([t[1] for t in tri])
                UV.append([(t[2], t[3]) for t in tri])
    return np.array(P), np.array(N), np.array(UV)


def card(top, direction, width_dir, length, width, cell, sag):
    """A hanging leaf spray: a strip of two quads from top along direction (drooping by sag), width along width_dir,
    its UVs one cell of the leaf atlas. Triangles P, N, UV."""
    cx, cy = cell
    u0, u1 = cx / LEAF_COLS, (cx + 1) / LEAF_COLS
    v1, v0 = 1.0 - cy / LEAF_ROWS, 1.0 - (cy + 1) / LEAF_ROWS
    down = np.array([0.0, 0.0, -1.0])
    pts = []
    for t in (0.0, 0.5, 1.0):
        d = direction * (1 - sag * t) + down * sag * t
        pts.append(top + d * length * t * 0.5 + down * length * 0.5 * t * (0.6 + 0.4 * sag))
    nrm = np.cross(width_dir, pts[2] - pts[0])
    nrm /= max(np.linalg.norm(nrm), 1e-9)
    if nrm[2] < 0:
        nrm = -nrm
    vs = (v1, 0.5 * (v0 + v1), v0)
    P, N, UV = [], [], []
    for i in range(2):
        a, b = pts[i] - width_dir * width / 2, pts[i] + width_dir * width / 2
        c, d = pts[i + 1] + width_dir * width / 2, pts[i + 1] - width_dir * width / 2
        ts = ((a, u0, vs[i]), (b, u1, vs[i]), (c, u1, vs[i + 1]), (d, u0, vs[i + 1]))
        for tri in ((0, 1, 2), (0, 2, 3)):
            P.append([ts[j][0] for j in tri])
            N.append([nrm] * 3)
            UV.append([(ts[j][1], ts[j][2]) for j in tri])
    return np.array(P), np.array(N), np.array(UV)


def euc_parts(scan_rgba):
    """A eucalyptus (a gum on a roadside: a tall straight lean trunk, the crown in the top 45 %, limbs curving up and
    out, long drooping sprays) as parts {"bark": ..., "leaf": ...} and the bark image: a mirrored tile of the scan's
    grey-white bark."""
    rng = np.random.default_rng(20261221)
    H = 22.0
    z = np.linspace(-0.1, H * 0.97, 30)
    lean = np.stack([0.9 * np.sin(z * 0.09) + 0.012 * z, 0.5 * np.sin(z * 0.07 + 1.0), z], axis=1)
    rad = 0.40 * (1 - z / H) ** 0.85 + 0.07 + 0.14 * np.clip(1 - z / 0.8, 0, 1) ** 2
    wood = [tube(lean, rad, 10, 2, 1.6)]
    cards = []
    ncell = LEAF_COLS * LEAF_ROWS

    def trunk_at(h):
        i = int(np.clip(np.searchsorted(z, h), 1, len(z) - 1))
        return lean[i]
    nb = 17
    for b in range(nb):
        f = b / (nb - 1)
        z0 = H * (0.47 + 0.46 * f)
        az = b * 2.39996 + rng.uniform(-0.2, 0.2)
        L = (7.0 - 3.6 * f) * rng.uniform(0.85, 1.15)
        elev = 0.95 - 0.35 * f
        p = trunk_at(z0).copy()
        pts, rs = [p.copy()], [0.17 * (1 - 0.55 * f) + 0.03]
        d = np.array([math.cos(az) * math.cos(elev), math.sin(az) * math.cos(elev), math.sin(elev)])
        for k in range(1, 8):
            d = d + np.array([0, 0, -0.07 * k * 0.25])
            d /= np.linalg.norm(d)
            p = p + d * L / 7
            pts.append(p.copy())
            rs.append(max(0.025, rs[0] * (1 - k / 8.0)))
        wood.append(tube(np.array(pts), np.array(rs), 6, 1, 1.0))
        out = np.array([math.cos(az), math.sin(az), 0.0])
        wd = np.array([-out[1], out[0], 0.0])
        for k in range(3, 8):
            for _ in range(5 if k < 7 else 7):
                a2 = az + rng.uniform(-1.6, 1.6)
                dirv = np.array([math.cos(a2), math.sin(a2), 0.0]) * rng.uniform(0.3, 1.0)
                wdv = np.array([-math.sin(a2), math.cos(a2), 0.0])
                top = pts[k] + np.array([rng.uniform(-.4, .4), rng.uniform(-.4, .4), rng.uniform(-.1, .5)])
                cards.append(card(top, dirv, wdv, rng.uniform(1.8, 2.8), rng.uniform(0.9, 1.4),
                                  (int(rng.integers(ncell)) % LEAF_COLS, int(rng.integers(ncell)) // LEAF_COLS % LEAF_ROWS),
                                  rng.uniform(0.35, 0.8)))
    for _ in range(14):                      # the leader's top
        a2 = rng.uniform(0, 2 * math.pi)
        top = lean[-1] + np.array([rng.uniform(-.5, .5), rng.uniform(-.5, .5), rng.uniform(-1.8, 0.2)])
        cards.append(card(top, np.array([math.cos(a2), math.sin(a2), 0.0]) * 0.6, np.array([-math.sin(a2), math.cos(a2), 0.0]),
                          rng.uniform(1.8, 2.6), rng.uniform(0.9, 1.3),
                          (int(rng.integers(LEAF_COLS)), int(rng.integers(LEAF_ROWS))), 0.6))
    cat = lambda parts, i: np.concatenate([q[i] for q in parts])  # noqa: E731
    def wound(d):                      # (every triangle wound as its normals face)
        P, N, UV = d["P"], d["N"], d["UV"]
        fn = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
        bad = (fn * N.mean(axis=1)).sum(axis=1) < 0
        for a in (P, N, UV):
            a[bad, 1], a[bad, 2] = a[bad, 2].copy(), a[bad, 1].copy()
        return d
    bark = wound({"P": cat(wood, 0), "N": cat(wood, 1), "UV": cat(wood, 2)})
    leaf = wound({"P": cat(cards, 0), "N": cat(cards, 1), "UV": cat(cards, 2)})
    # the bark tile: the scan's clean grey patch, mirrored both ways to 512 x 1024 (no seam)
    patch = scan_rgba[1024 - 990:1024 - 800, 620:960, :3] if scan_rgba.shape[0] == 1024 else scan_rgba[:, :, :3]
    ph, pw = patch.shape[:2]
    tile = np.zeros((1024, 512, 4), np.uint8)
    tile[:, :, 3] = 255
    ys = np.arange(1024) * 2 * ph // 1024
    xs = np.arange(512) * 2 * pw // 512
    ys = np.where(ys >= ph, 2 * ph - 1 - ys, ys)
    xs = np.where(xs >= pw, 2 * pw - 1 - xs, xs)
    tile[:, :, :3] = patch[ys][:, xs]
    return {"bark": bark, "leaf": leaf}, tile


def read_scene():
    """{material name: dict(P, N, UV)} of every mesh in the scene, world space, z up."""
    bpy.context.view_layer.update()
    out = {}
    for ob in bpy.data.objects:
        if ob.type != "MESH":
            continue
        me = ob.data
        me.calc_loop_triangles()
        nt = len(me.loop_triangles)
        if not nt:
            continue
        loops = np.empty(nt * 3, np.int32)
        me.loop_triangles.foreach_get("loops", loops)
        mi = np.empty(nt, np.int32)
        me.loop_triangles.foreach_get("material_index", mi)
        nv = len(me.vertices)
        co = np.empty(nv * 3, np.float32)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3).astype(np.float64)
        cv = np.empty(len(me.loops), np.int32)
        me.loops.foreach_get("vertex_index", cv)
        nrm = np.empty(len(me.loops) * 3, np.float32)
        me.corner_normals.foreach_get("vector", nrm)
        nrm = nrm.reshape(-1, 3).astype(np.float64)
        if me.uv_layers.active:
            uv = np.empty(len(me.loops) * 2, np.float32)
            me.uv_layers.active.data.foreach_get("uv", uv)
            uv = uv.reshape(-1, 2).astype(np.float64)
        else:
            uv = np.zeros((len(me.loops), 2))
        m = np.array(ob.matrix_world, np.float64)
        rot = np.linalg.inv(m[:3, :3]).T
        P = co[cv[loops]] @ m[:3, :3].T + m[:3, 3]
        N = nrm[loops] @ rot.T
        N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-12)
        U = uv[loops]
        for k in np.unique(mi):
            sel = mi == k
            slot = me.materials[k] if k < len(me.materials) else None
            name = slot.name if slot else "none"
            idx = np.flatnonzero(sel)
            sl = (idx[:, None] * 3 + np.arange(3)).ravel()
            d = out.setdefault(name, {"P": [], "N": [], "UV": []})
            d["P"].append(P[sl].reshape(-1, 3, 3))
            d["N"].append(N[sl].reshape(-1, 3, 3))
            d["UV"].append(U[sl].reshape(-1, 3, 2))
    return {k: {a: np.concatenate(v) for a, v in d.items()} for k, d in out.items()}


def islands(P):
    """Connected components of triangles (corners welded by position at 0.1 mm): an int per triangle."""
    n = len(P)
    key = np.round(P.reshape(-1, 3) * 1e4).astype(np.int64)
    _, inv = np.unique(key, axis=0, return_inverse=True)
    inv = inv.reshape(n, 3)
    parent = list(range(int(inv.max()) + 1))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    for a, b, c in inv.tolist():
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[rc] = ra
    roots = np.array([find(a) for a in inv[:, 0].tolist()])
    _, lab = np.unique(roots, return_inverse=True)
    return lab.astype(np.int32)


def decimate(P, N, UV, M, nmat, target, isl, keep=2.0):
    """The wood mesh reduced to about target triangles: the biggest connected pieces (trunk, limbs) kept, the small ones
    (twigs, a model's loose branch segments) left out, then collapsed with the UVs kept: P, N, UV, M of the result."""
    n = len(P)
    if n <= target:
        return P, N, UV, M
    ids, counts = np.unique(isl, return_counts=True)
    order = np.argsort(-counts, kind="stable")
    budget = target * keep
    for _ in range(6):
        k = max(1, int(np.searchsorted(np.cumsum(counts[order]), budget, side="right")))
        sel = np.isin(isl, ids[order[:k]])
        out = _collapse(P[sel], N[sel], UV[sel], M[sel], nmat, target)
        if len(out[0]) <= target * 1.25:
            return out
        budget *= 0.6
    return out


def _collapse(P, N, UV, M, nmat, target, depth=0):
    n = len(P)
    if n <= target:
        return P, N, UV, M
    out = _collapse1(P, N, UV, M, nmat, target)
    if len(out[0]) > target * 1.25 and len(out[0]) < n * 0.97 and depth < 6:     # (a pass stops short: again)
        return _collapse(*out, nmat, target, depth + 1)
    if len(out[0]) > target * 1.25:      # (a mesh the collapse cannot take lower, e.g. open back-to-back surfaces)
        return _cluster(*out, target)
    return out


def _cluster(P, N, UV, M, target):
    """Vertex clustering on a grid (the cell size by bisection): corners in one cell merge to its mean, triangles that
    fall to a line or point go; the UV of a cell's first corner is kept."""
    lo, hi = 1e-3, float(np.ptp(P.reshape(-1, 3), axis=0).max())
    best = None
    for _ in range(18):
        c = (lo * hi) ** 0.5
        key = np.floor(P.reshape(-1, 3) / c).astype(np.int64)
        _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
        inv = inv.reshape(-1, 3)
        ok = (inv[:, 0] != inv[:, 1]) & (inv[:, 1] != inv[:, 2]) & (inv[:, 0] != inv[:, 2])
        cnt = int(ok.sum())
        if cnt > target:
            lo = c
        else:
            hi = c
            best = (c, ok, inv, first)
    if best is None:
        c = hi
        key = np.floor(P.reshape(-1, 3) / c).astype(np.int64)
        _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
        inv = inv.reshape(-1, 3)
        ok = (inv[:, 0] != inv[:, 1]) & (inv[:, 1] != inv[:, 2]) & (inv[:, 0] != inv[:, 2])
        best = (c, ok, inv, first)
    c, ok, inv, first = best
    flat_p, flat_n, flat_uv = P.reshape(-1, 3), N.reshape(-1, 3), UV.reshape(-1, 2)
    nc = int(inv.max()) + 1
    cp = np.zeros((nc, 3))
    cn = np.zeros((nc, 3))
    cnt = np.zeros(nc)
    np.add.at(cp, inv.reshape(-1), flat_p)
    np.add.at(cn, inv.reshape(-1), flat_n)
    np.add.at(cnt, inv.reshape(-1), 1)
    cp /= cnt[:, None]
    cn /= np.maximum(np.linalg.norm(cn, axis=1, keepdims=True), 1e-9)
    rep = np.zeros(nc, np.int64)
    rep[inv.reshape(-1)[::-1]] = np.arange(len(inv.reshape(-1)))[::-1]
    out_inv = inv[ok]
    return cp[out_inv], cn[out_inv], flat_uv[rep][out_inv], M[ok]


def _collapse1(P, N, UV, M, nmat, target):
    n = len(P)
    key = np.round(P.reshape(-1, 3) * 1e5).astype(np.int64)
    uniq, first, inv = np.unique(key, axis=0, return_inverse=True, return_index=True)
    inv = inv.reshape(n, 3)
    verts = P.reshape(-1, 3)[first]
    me = bpy.data.meshes.new("wood")
    me.from_pydata(verts.tolist(), [], inv.tolist())
    for _ in range(nmat):
        me.materials.append(bpy.data.materials.new("m"))
    me.polygons.foreach_set("material_index", M.astype(np.int32))
    uvl = me.uv_layers.new(name="UVMap")
    uvl.data.foreach_set("uv", UV.reshape(-1).astype(np.float32))
    me.update()
    ob = bpy.data.objects.new("wood", me)
    bpy.context.scene.collection.objects.link(ob)
    mod = ob.modifiers.new("d", "DECIMATE")
    mod.decimate_type = "COLLAPSE"
    mod.ratio = target / n
    mod.use_collapse_triangulate = True
    bpy.context.view_layer.update()
    ev = ob.evaluated_get(bpy.context.evaluated_depsgraph_get())
    me2 = ev.to_mesh()
    me2.calc_loop_triangles()
    nt = len(me2.loop_triangles)
    loops = np.empty(nt * 3, np.int32)
    me2.loop_triangles.foreach_get("loops", loops)
    mi = np.empty(nt, np.int32)
    me2.loop_triangles.foreach_get("material_index", mi)
    co = np.empty(len(me2.vertices) * 3, np.float32)
    me2.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3).astype(np.float64)
    cv = np.empty(len(me2.loops), np.int32)
    me2.loops.foreach_get("vertex_index", cv)
    nr = np.empty(len(me2.loops) * 3, np.float32)
    me2.corner_normals.foreach_get("vector", nr)
    nr = nr.reshape(-1, 3).astype(np.float64)
    uv = np.empty(len(me2.loops) * 2, np.float32)
    me2.uv_layers.active.data.foreach_get("uv", uv)
    uv = uv.reshape(-1, 2).astype(np.float64)
    out = (co[cv[loops]].reshape(-1, 3, 3), nr[loops].reshape(-1, 3, 3), uv[loops].reshape(-1, 3, 2), mi)
    ev.to_mesh_clear()
    bpy.data.objects.remove(ob)
    bpy.data.meshes.remove(me)
    return out


def process(path):
    stem = os.path.splitext(os.path.basename(path))[0]
    cfg = MODELS.get(stem)
    if cfg is None:
        print("@@SKIP", stem, "(not in MODELS)")
        return None
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=path)
    mats = {m.name: m for m in bpy.data.materials}
    override = {}
    if cfg.get("procedural") == "eucalyptus":
        scan = material_image(next(iter(mats.values())))
        parts, tile = euc_parts(scan)
        override = {"bark": tile, "leaf": np.full((8, 8, 4), 128, np.uint8)}       # (the leaf atlas: the builder's)
        parts = {"bark": parts["bark"], "leaf": parts["leaf"]}
        cfg = dict(cfg, leaf=r"^leaf$")
        parts["leaf"], parts["bark"] = parts["leaf"], parts["bark"]
    else:
        parts = read_scene()
    keep, role = {}, {}
    for name, d in parts.items():
        if cfg["drop"] and re.search(cfg["drop"], name, re.I):
            continue
        keep[name] = d
        role[name] = "leaf" if re.search(cfg["leaf"], name, re.I if not cfg["leaf"].startswith("^") else 0) else "wood"
    wood_names = sorted(k for k in keep if role[k] == "wood")
    leaf_names = sorted(k for k in keep if role[k] == "leaf")
    assert wood_names, (stem, "no wood", list(parts))
    cat = lambda names, a: np.concatenate([keep[k][a] for k in names]) if names else np.zeros((0, 3, 3 if a != "UV" else 2))  # noqa: E731
    wP, wN, wU = (cat(wood_names, a) for a in ("P", "N", "UV"))
    wM = np.concatenate([np.full(len(keep[k]["P"]), i, np.int32) for i, k in enumerate(wood_names)])
    lP, lN, lU = (cat(leaf_names, a) for a in ("P", "N", "UV"))
    lM = (np.concatenate([np.full(len(keep[k]["P"]), i, np.int32) for i, k in enumerate(leaf_names)])
          if leaf_names else np.zeros(0, np.int32))
    # ground and centre: the trunk's own vertices (root tips and anything under the ground are cut)
    wv = wP.reshape(-1, 3)
    zmin, zmax = wv[:, 2].min(), max(wv[:, 2].max(), lP.reshape(-1, 3)[:, 2].max() if len(lP) else 0.0)
    band = wv[wv[:, 2] < zmin + 0.08 * (zmax - zmin)]
    cx, cy = float(np.median(band[:, 0])), float(np.median(band[:, 1]))
    allv = np.concatenate([wv, lP.reshape(-1, 3)]) if len(lP) else wv
    crown_r = float(np.percentile(np.hypot(allv[:, 0] - cx, allv[:, 1] - cy), 90))
    near = wv[np.hypot(wv[:, 0] - cx, wv[:, 1] - cy) < max(0.06 * crown_r, 0.15 * (zmax - zmin) * 0.1)]
    z0 = float(np.percentile(near[:, 2], 2)) if len(near) > 20 else float(zmin)
    s = cfg["h"] / (zmax - z0)
    sink = 0.12                          # m the base is clamped to under the ground

    def fix(P):
        P = (P - np.array([cx, cy, z0])) * s
        return P
    wP, lP = fix(wP), fix(lP)
    for a in (wP, lP):
        a[:, :, 2] = np.maximum(a[:, :, 2], -sink)

    def cut(P, *rest):                 # triangles wholly under the ground (their corners all clamped) go
        keep_ = ~np.all(P[:, :, 2] <= -sink + 1e-9, axis=1)
        return (P[keep_],) + tuple(r[keep_] for r in rest)
    wP, wN, wU, wM = cut(wP, wN, wU, wM)
    if len(lP):
        lP, lN, lU, lM = cut(lP, lN, lU, lM)
    isl = islands(lP) if len(lP) else np.zeros(0, np.int32)
    woods = []
    wI = islands(wP)
    for t, keep in zip(WOOD_TRIS, (2.0, 1.5, 1.25)):
        woods.append(decimate(wP, wN, wU, wM, len(wood_names), t, wI, keep))
    # measures
    v = wP.reshape(-1, 3)
    trunk = v[(v[:, 2] > 1.0) & (v[:, 2] < 2.5)]
    trunk_r = (float(np.clip(np.percentile(np.hypot(trunk[:, 0], trunk[:, 1]), 40), 0.15, 1.2))
               if len(trunk) > 8 else 0.3)
    crown_base = float(np.percentile(lP.reshape(-1, 3)[:, 2], 4)) if len(lP) else cfg["h"] * 0.4
    allv = np.concatenate([v, lP.reshape(-1, 3)]) if len(lP) else v
    meta = dict(stem=stem, species=cfg["species"], n=cfg["n"], height=float(allv[:, 2].max()),
                trunk_r=trunk_r, crown_base=crown_base, crown_r=float(np.percentile(np.hypot(allv[:, 0], allv[:, 1]), 95)),
                scale=float(s), wood_mats=wood_names, leaf_mats=leaf_names, src_tris=int(len(wP) + len(lP)),
                src_wood=int(len(wP)), src_leaf=int(len(lP)))
    arrays = {"leaf_P": lP, "leaf_N": lN, "leaf_UV": lU, "leaf_M": lM, "leaf_island": isl}
    for i, (P, N, UV, M) in enumerate(woods):
        arrays.update({f"wood{i}_P": P, f"wood{i}_N": N, f"wood{i}_UV": UV, f"wood{i}_M": M})
    os.makedirs(os.path.join(OUT, stem), exist_ok=True)
    np.savez_compressed(os.path.join(OUT, stem + ".npz"), **arrays)
    for kind, names in (("wood", wood_names), ("leaf", leaf_names)):
        for i, name in enumerate(names):
            img = override.get(name) if name in override else material_image(mats.get(name))
            if img is not None and kind == "leaf" and cfg.get("black_key"):
                # (the model's leaf atlas has no alpha at all: leaves on black. The mask is the brightness.)
                lum = img[:, :, :3].max(axis=2).astype(np.float32)
                img = img.copy()
                img[:, :, 3] = (np.clip((lum - 10.0) / 14.0, 0, 1) * 255 + 0.5).astype(np.uint8)
            if img is None:
                img = np.full((4, 4, 4), 128, np.uint8)
                img[:, :, 3] = 255
            write_png(os.path.join(OUT, stem, f"{kind}{i}.png"), img)
    json.dump(meta, open(os.path.join(OUT, stem + ".json"), "w"), indent=1)
    return meta


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    files = []
    for s in SOURCES:
        if os.path.isdir(s):
            files += [os.path.join(s, f) for f in sorted(os.listdir(s)) if f.lower().endswith((".glb", ".gltf"))]
        else:
            files.append(s)
    report = [m for m in (process(f) for f in files) if m]
    print("@@JSON@@", json.dumps(report))
