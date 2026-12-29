"""A software renderer for worldlab's scenes: numpy only, no GPU, window or game. Every pixel remembers the object and
the triangle it shows, so a picture can be asked what is at a point, and drawn again in other colours at no cost.

It shows shapes, places and textures of the ground, not the game's look: no shadows, sky, wetness or material maps, a
flat colour per material name, stand-ins where the mod puts the game's own shapes (trees, street furniture)."""
import colorsys
import math
import re
import zlib

import numpy as np

import scene as scenemod

SKY = (176, 200, 222)
HOLE = (255, 0, 255)
NEAR = 0.3
# flat colours by material name (native/viewer/web/materials.js RULES, the ones earthd's own shapes use)
RULES = [(re.compile(p, re.I), c) for p, c in (
    (r"glass|window", (150, 176, 190)), (r"line_yellow|yellow", (232, 193, 44)),
    (r"line_white|marking|crossing|zebra|stop_?line|arrow|white", (242, 242, 242)), (r"tactile", (217, 184, 74)),
    (r"puddle|water", (60, 98, 130)), (r"crack|spot|drain|gutter", (58, 58, 60)),
    (r"edge_dirt|dirt|gravel|soil|mud", (138, 115, 80)), (r"curb|sidewalk|walk|plaza|concrete|pave", (181, 178, 170)),
    (r"asphalt|road|tarmac|runway|parking", (74, 74, 77)), (r"roof_flat", (140, 140, 140)),
    (r"roof_slate", (90, 95, 102)), (r"roof_shingle", (110, 79, 60)), (r"roof_metal", (154, 163, 168)),
    (r"roof", (122, 90, 72)), (r"bld|facade|siding|stucco|shop|marble|brick", (205, 192, 176)),
    (r"wire|cable", (30, 30, 30)), (r"bridge|deck", (156, 154, 148)), (r"rail", (91, 74, 58)),
    (r"guide|exit|sign", (31, 107, 58)), (r"metal|steel|pole", (141, 146, 150)), (r"grass|lawn", (93, 125, 59)))]
DECAL = re.compile(r"line_|marking|crossing|arrow|tactile|puddle|crack|spot|edge_dirt|drain|gutter|tramline|tyre|skid", re.I)
KINDS = {"ground": (134, 148, 106), "terrain": (186, 160, 104), "road": (52, 54, 66), "sidewalk": (212, 206, 190),
         "puddle": (70, 120, 190), "building": (222, 134, 74), "far building": (176, 122, 170),
         "skyline": (120, 90, 170), "deck": (214, 64, 64), "far bridge": (240, 128, 128), "tunnel": (150, 60, 20),
         "rail": (120, 72, 48), "wire": (20, 20, 20), "sign": (20, 140, 90), "vegetation": (62, 150, 62),
         "prop": (240, 200, 40), "barrier": (170, 200, 220), "water": (50, 110, 200),
         "cliff": (112, 100, 92), "rock": (150, 140, 130), "snowbank": (236, 240, 244), "other": (150, 250, 210),
         "collision": (255, 80, 200)}
NOT_IN_SIGHT = {"collision": "--collision", "puddle": "--wet"}     # drawn only when asked (the mod shows puddles in the wet)
TREES = re.compile(r"decid|conif|oak|pine|palm|tree|beech|aspen|birch|spruce|fir|tropic|euca|redwood|juniper|cypress|willow|maple", re.I)
MODES = ("look", "kind", "object", "level", "load", "material", "height", "normal")


def rule_colour(name):
    for pat, c in RULES:
        if pat.search(name):
            return c
    return (168, 168, 168)


def hash_colour(name):
    h = zlib.crc32(str(name).encode())
    return tuple(int(255 * v) for v in colorsys.hsv_to_rgb((h % 997) / 997, 0.55 + (h >> 10) % 40 / 100,
                                                           0.65 + (h >> 17) % 35 / 100))


def ramp(t):
    """Early (blue) through green and yellow to late (red), t in 0..1."""
    t = np.clip(np.nan_to_num(np.asarray(t, np.float64)), 0, 1)
    stops = np.array([[40, 70, 200], [40, 170, 190], [90, 190, 80], [240, 200, 50], [215, 50, 40]], np.float64)
    x = t * (len(stops) - 1)
    i = np.minimum(x.astype(int), len(stops) - 2)
    return stops[i] + (stops[i + 1] - stops[i]) * (x - i)[..., None]


class View:
    """A camera and its buffers: owner (H, W) an index into items (-1: nothing), tri the triangle in it, depth."""

    def __init__(self, eye, target, size=(1280, 720), fov=60.0, ortho=None):
        self.w, self.h = int(size[0]), int(size[1])
        self.eye, self.ortho = np.asarray(eye, np.float64), ortho
        f = np.asarray(target, np.float64) - self.eye
        f /= max(np.linalg.norm(f), 1e-9)
        up = np.array([0.0, 0.0, 1.0]) if abs(f[2]) < 0.999 else np.array([0.0, 1.0, 0.0])
        r = np.cross(f, up)
        r /= np.linalg.norm(r)
        self.rot = np.stack([r, np.cross(r, f), f])
        self.focal = self.h / 2 / math.tan(math.radians(fov) / 2)
        self.depth = np.full((self.h, self.w), np.inf)
        self.owner = np.full((self.h, self.w), -1, np.int32)
        self.tri = np.zeros((self.h, self.w), np.int32)
        self.bary = np.zeros((self.h, self.w, 2), np.float32)
        self.items = []             # what was drawn: Item

    def to_camera(self, p):
        return (np.asarray(p, np.float64) - self.eye) @ self.rot.T

    def screen(self, c):
        """Camera points to (x px, y px, key): key is smaller for nearer, and linear on the screen."""
        if self.ortho:
            k = self.h / 2 / self.ortho
            return self.w / 2 + c[:, 0] * k, self.h / 2 - c[:, 1] * k, c[:, 2]
        iz = 1.0 / c[:, 2]
        return self.w / 2 + c[:, 0] * iz * self.focal, self.h / 2 - c[:, 1] * iz * self.focal, -iz

    def sees(self, lo, hi):
        """Could a world box be on screen? (conservative)"""
        q = np.array([[a, b, c] for a in (lo[0], hi[0]) for b in (lo[1], hi[1]) for c in (lo[2], hi[2])])
        c = self.to_camera(q)
        if (c[:, 2] < NEAR).all():
            return False
        if self.ortho:
            ax, ay = np.full(8, self.ortho * self.w / self.h), np.full(8, self.ortho)
        else:
            d = np.maximum(c[:, 2], 0.0)
            ax, ay = d * self.w / 2 / self.focal, d * self.h / 2 / self.focal
        return not ((c[:, 0] > ax).all() or (c[:, 0] < -ax).all() or (c[:, 1] > ay).all() or (c[:, 1] < -ay).all())

    def draw(self, item, pos, tris, bias=None):
        """Rasterise world triangles as `item`; bias (per triangle, m toward the eye) lays a decal over its road."""
        self.items.append(item)
        me = len(self.items) - 1
        if not len(tris):
            return
        c = self.to_camera(pos)
        T = c[tris]
        ids = np.arange(len(tris))
        W = np.broadcast_to(np.eye(3), (len(tris), 3, 3))
        front = T[:, :, 2] > NEAR
        whole, some = front.all(1), front.any(1) & ~front.all(1)
        parts = [(T[whole], ids[whole], W[whole])]
        if some.any():
            parts += _clip(T[some], ids[some], front[some])
        for t, i, w in parts:
            if len(t):
                self._fill(me, t, i, w, bias)

    def _fill(self, me, T, ids, W, bias):
        n = len(T)
        x, y, key = self.screen(T.reshape(-1, 3))
        x, y, key = x.reshape(n, 3), y.reshape(n, 3), key.reshape(n, 3)
        x0, x1 = np.ceil(np.clip(x.min(1), 0, self.w) - 0.5), np.floor(np.clip(x.max(1), -1, self.w) - 0.5)
        y0, y1 = np.ceil(np.clip(y.min(1), 0, self.h) - 0.5), np.floor(np.clip(y.max(1), -1, self.h) - 0.5)
        x1, y1 = np.minimum(x1, self.w - 1), np.minimum(y1, self.h - 1)
        area = (x[:, 1] - x[:, 0]) * (y[:, 2] - y[:, 0]) - (x[:, 2] - x[:, 0]) * (y[:, 1] - y[:, 0])
        ok = np.nonzero((x1 >= x0) & (y1 >= y0) & (np.abs(area) > 1e-9))[0]     # (it covers a pixel's centre row)
        if not len(ok):
            return
        x0, y0 = x0[ok].astype(int), y0[ok].astype(int)
        nx, ny = x1[ok].astype(int) - x0 + 1, y1[ok].astype(int) - y0 + 1
        cells = nx * ny
        order = np.argsort(cells, kind="stable")
        at, total = 0, np.cumsum(cells[order])
        while at < len(order):
            done = total[at - 1] if at else 0
            to = max(at + 1, int(np.searchsorted(total, done + 3_000_000, "right")))
            q = order[at:to]
            at = to
            m = cells[q]
            rep = np.repeat(np.arange(len(q)), m)
            off = np.arange(int(m.sum())) - np.repeat(np.r_[0, np.cumsum(m)[:-1]], m)
            px, py = x0[q][rep] + off % nx[q][rep], y0[q][rep] + off // nx[q][rep]
            k = ok[q][rep]
            fx, fy, a = px + 0.5, py + 0.5, area[k]
            b1 = ((fx - x[k, 0]) * (y[k, 2] - y[k, 0]) - (x[k, 2] - x[k, 0]) * (fy - y[k, 0])) / a
            b2 = ((x[k, 1] - x[k, 0]) * (fy - y[k, 0]) - (fx - x[k, 0]) * (y[k, 1] - y[k, 0])) / a
            b0 = 1.0 - b1 - b2
            hit = (b0 >= -1e-9) & (b1 >= -1e-9) & (b2 >= -1e-9)
            k, px, py = k[hit], px[hit], py[hit]
            if not len(k):
                continue
            b = np.stack([b0[hit], b1[hit], b2[hit]], 1)
            z = (b * key[k]).sum(1)
            shown = z
            if bias is not None:
                shift = bias[ids[k]]
                shown = z - shift if self.ortho else 1.0 / np.minimum(1.0 / z + shift, -1e-6)
            flat = py * self.w + px
            near = shown < self.depth.ravel()[flat]
            k, b, flat, shown = k[near], b[near], flat[near], shown[near]
            far_first = np.lexsort((k, -shown))         # (the nearest written last; ties to the later triangle)
            k, b, flat, shown = k[far_first], b[far_first], flat[far_first], shown[far_first]
            if not self.ortho:          # perspective-correct weights
                b = b * -key[k]
                b /= b.sum(1, keepdims=True)
            b = np.einsum("nk,nkj->nj", b, W[k])        # (a clipped piece's corners in its whole triangle)
            self.depth.ravel()[flat] = shown
            self.owner.ravel()[flat] = me
            self.tri.ravel()[flat] = ids[k]
            self.bary.reshape(-1, 2)[flat] = b[:, :2]


def _clip(T, ids, front):
    """Triangles that cross the near plane as the one or two pieces in front of it: [(corners, ids, corner weights)]."""
    out = []
    eye = np.eye(3)
    for count in (1, 2):
        pick = front.sum(1) == count
        if not pick.any():
            continue
        t, i, f = T[pick], ids[pick], front[pick]
        lone = np.argmax(f, 1) if count == 1 else np.argmin(f, 1)
        r = np.arange(len(t))
        a, b, c = t[r, lone], t[r, (lone + 1) % 3], t[r, (lone + 2) % 3]
        wa, wb, wc = eye[lone], eye[(lone + 1) % 3], eye[(lone + 2) % 3]
        zn = NEAR * 1.0001
        u = ((zn - a[:, 2]) / (b[:, 2] - a[:, 2]))[:, None]
        v = ((zn - a[:, 2]) / (c[:, 2] - a[:, 2]))[:, None]
        ab, ac, wab, wac = a + (b - a) * u, a + (c - a) * v, wa + (wb - wa) * u, wa + (wc - wa) * v
        if count == 1:
            out.append((np.stack([a, ab, ac], 1), i, np.stack([wa, wab, wac], 1)))
        else:
            out.append((np.stack([ab, b, c], 1), i, np.stack([wab, wb, wc], 1)))
            out.append((np.stack([ab, c, ac], 1), i, np.stack([wab, wc, wac], 1)))
    return out


class Item:
    """Something drawn: its id and kind, and what shading and picking need (positions, triangles, colours)."""

    def __init__(self, oid, kind, pos, tris, t=0.0, colours=None, level=None, uv=None, image=None, names=None, obj=None,
                 sub=None, vertex_colours=None, normals=None, wrap=False):
        self.id, self.kind, self.pos, self.tris, self.t = oid, kind, pos, tris, t
        self.colours, self.level, self.uv, self.image, self.names = colours, level, uv, image, names
        self.vertex_colours, self.normals, self.wrap = vertex_colours, normals, wrap
        self.opacity = None
        self.rock_blend = None
        self.obj, self.sub = obj, sub           # sub: per triangle, which row of a Rows


# --- a scene into a view --------------------------------------------------------------------------------------------------
BOX = np.array([[-1, -1, 0], [1, -1, 0], [1, 1, 0], [-1, 1, 0], [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]], float)
BOX_T = np.array([[0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7], [4, 5, 6], [4, 6, 7]])


def _crown(sides=6):
    a = np.arange(sides) * 2 * math.pi / sides
    ring = np.c_[np.cos(a), np.sin(a), np.zeros(sides)]
    v = np.vstack([[0, 0, 0.18], ring + [0, 0, 0.45], [0, 0, 1.0]])
    k = np.arange(sides)
    t = np.vstack([np.c_[np.zeros(sides, int), (k + 1) % sides + 1, k + 1], np.c_[k + 1, (k + 1) % sides + 1,
                                                                                np.full(sides, sides + 1)]])
    trunk = BOX * [0.12, 0.12, 0.3]
    return np.vstack([v, trunk]), np.vstack([t, BOX_T + len(v)]), len(t)


CROWN, CROWN_T, CROWN_N = _crown()


def draw_rows(view, scene, rows, max_m):
    """Trees as a crown on a trunk, everything else as a slim box of its height (a barrier: a low box along it), each
    turned and tilted as the mod places it."""
    p, axes = rows.world(scene), rows.axes(scene)
    if not len(p):
        return
    names = [rows.groups[g] if 0 <= g < len(rows.groups) else "?" for g in rows.group]
    glow = np.array([n in ("lampglow", "lamplens") for n in names])
    d = np.hypot(p[:, 0] - view.eye[0], p[:, 1] - view.eye[1])
    keep = np.nonzero(~glow & ((d <= max_m) | bool(view.ortho)))[0]
    tree = np.array([bool(TREES.search(names[k])) or rows.kind == "vegetation" for k in keep], bool)
    for idx, base, faces, crown in ((keep[tree], CROWN, CROWN_T, True), (keep[~tree], BOX, BOX_T, False)):
        if not len(idx):
            continue
        h = np.maximum(rows.height[idx], 0.2)
        wide = np.maximum(0.32 * h, 0.2) if crown else np.full(len(idx), 0.18)
        along = wide
        if rows.kind == "barrier":      # (the jersey barrier's model runs along its y axis; signs and posts come here too)
            jersey = np.array([names[k].startswith("jersey") for k in idx])
            post = np.array([names[k].startswith("se_") or names[k] == "kantstolpe" for k in idx])
            along, wide = np.where(post | jersey, wide, 1.5), np.where(jersey, 1.5, wide)
        q = base[None] * np.stack([along, wide, h], 1)[:, None]
        pos = q @ axes[idx].transpose(0, 2, 1) + p[idx][:, None]
        tris = (faces[None] + np.arange(len(idx))[:, None, None] * len(base)).reshape(-1, 3)
        col = np.tile(np.array(KINDS[rows.kind], np.uint8), (len(tris), 1))
        if crown:
            tone = 0.8 + 0.4 * (rows.rank[idx] * 7 % 1.0)
            col = np.clip(np.array([70, 104, 48])[None] * np.repeat(tone, len(faces))[:, None], 0, 255).astype(np.uint8)
            col[np.tile(np.arange(len(faces)) >= CROWN_N, len(idx))] = (90, 70, 54)
        sub = np.repeat(idx, len(faces))
        view.draw(Item(rows.id, rows.kind, pos.reshape(-1, 3), tris, rows.t, colours=col, obj=rows, sub=sub),
                  pos.reshape(-1, 3), tris)


PATCH = 64
SURFACE = [(re.compile(p, re.I), c) for p, c in (
    ("asphalt", (78, 78, 82)), ("cobble|brick|sett", (128, 112, 104)), ("concrete|walk", (170, 168, 160)),
    ("lawn", (104, 142, 70)), ("forest", (74, 92, 52)), ("grass", (122, 138, 78)), ("sand", (206, 188, 140)),
    ("rock", (128, 122, 116)), ("mud", (92, 74, 54)), ("loose|gravel", (164, 146, 116)), ("snow", (236, 240, 244)),
    ("crop|field", (158, 150, 84)), ("dirt", (140, 116, 84)))]


def surface_image(cap, block):
    """The block's ground materials as a colour image (north row first), from its layer masks; None without them."""
    from PIL import Image
    out = None
    for name, blob in zip(block.materials, block.layers):
        try:
            mask = np.asarray(Image.open(cap.blob_path(blob)).convert("L")) if blob else None
        except (OSError, ValueError):
            mask = None
        if mask is None:
            continue
        if out is None:
            out = np.empty(mask.shape + (3,), np.uint8)
            out[:] = KINDS["terrain"]
        out[mask > 127] = next((c for p, c in SURFACE if p.search(name)), hash_colour(name))
    return out


def draw_block(view, scene, full_block=False):
    """The terrain block, a patch at a time, coarser with the distance; its base photo when the server sent one."""
    b = scene.block
    z = b.z if b is not None else None
    if z is None:
        return
    r, t = scene.block_offset()
    n = z.shape[0]
    size = b.base_size if isinstance(b.base_size, (int, float)) and b.base_size > 0 else n * b.s
    image = scene.cap.image(b.base, 2048) if b.base else None
    if image is None:           # (no photo yet, or none: the ground materials the server painted)
        image, size = surface_image(scene.cap, b), n * b.s
    pos, tris, count = [], [], 0
    oj, oi = b.opened
    first = 0 if b.holes is None else 1     # (the block's outermost ring has no ground)
    for j in range(0, n - 1, PATCH):
        for i in range(0, n - 1, PATCH):
            i1, j1 = min(i + PATCH, n - 1), min(j + PATCH, n - 1)
            sq = z[j:j1 + 1, i:i1 + 1]
            lo = np.array([b.x0 + i * b.s, b.y0 + j * b.s, sq.min()])
            hi = np.array([b.x0 + i1 * b.s, b.y0 + j1 * b.s, sq.max()])
            c = np.array([[x, y, w] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for w in (lo[2], hi[2])]) @ r.T + t
            if not view.sees(c.min(0), c.max(0)):
                continue
            if full_block:
                step = 1
            elif view.ortho:
                step = max(1, min(8, int(2 * view.ortho / view.h / b.s)))
            else:
                d = max(np.linalg.norm(np.maximum(np.maximum(c.min(0) - view.eye, view.eye - c.max(0)), 0)), 1.0)
                step = 1 if d < 150 else 2 if d < 400 else 4
            step = 1 << int(math.log2(step))
            inside = (oj >= j) & (oj < j1) & (oi >= i) & (oi < i1)
            if inside.any():
                step = 1            # (a hole is a few squares wide: a coarser grid would close it)
            i0, j0 = max(i, first), max(j, first)
            gx, gy = np.unique(np.r_[np.arange(i0, i1, step), i1]), np.unique(np.r_[np.arange(j0, j1, step), j1])
            X, Y = np.meshgrid(gx, gy)
            pos.append(np.c_[b.x0 + X.ravel() * b.s, b.y0 + Y.ravel() * b.s, z[Y.ravel(), X.ravel()]])
            w = len(gx)
            a = (np.arange(len(gy) - 1)[:, None] * w + np.arange(w - 1)[None]).ravel() + count
            if inside.any():
                a = a[~b.holes[j0:j1, i0:i1].ravel()]
            # Torque alternates the terrain diagonal (farfield.torque_split45).
            # A uniform split can hide or expose a bank on a saddle.
            sw_ne = ((X.ravel()[a-count] // step ^ Y.ravel()[a-count] // step) & 1) == 0
            tris += [np.c_[a, a + 1, a + w + sw_ne],
                     np.c_[a + ~sw_ne, a + w + 1, a + w]]
            count += len(pos[-1])
    if not pos:
        return
    local, tris = np.concatenate(pos), np.concatenate(tris)
    uv = np.c_[(local[:, 0] - b.cx) / size + 0.5, 0.5 - (local[:, 1] - b.cy) / size] if image is not None else None
    item = Item("terrain", "terrain", local @ r.T + t, tris, b.t, uv=uv, image=image, obj=b)
    item.colours = np.tile(np.array(KINDS["terrain"], np.uint8), (len(tris), 1))
    view.draw(item, item.pos, tris)


def draw_scene(scene, view, only=None, hide=(), rows_m=1200.0, show=(), rock_maps=None, full_block=False):
    """Everything on screen at the scene's time into view. only / hide: kinds (KINDS), or parts of object ids; show: the
    kinds of NOT_IN_SIGHT to draw all the same."""
    def wanted(oid, kind):
        def said(words):
            return any(w == kind or (w in oid and w not in KINDS) for w in words)
        if kind in NOT_IN_SIGHT and kind not in show and not (only and kind in only):
            return False
        return (not only or said(only)) and not said(hide)
    if wanted("terrain", "terrain"):
        draw_block(view, scene, full_block)
    for o in scene.objs:
        if not wanted(o.id, o.kind):
            continue
        s = scene.cap.shape(o.blob)
        box = o.box(scene) if not isinstance(s, str) else None
        if box is None or not view.sees(*box):
            continue
        names = s.materials or ["?"]
        pal = np.array([rule_colour(n) for n in names] + [(168, 168, 168)], np.uint8)
        col = pal[np.where((s.tri_mat >= 0) & (s.tri_mat < len(names)), s.tri_mat, len(names))]
        if s.colors is not None and o.kind in ("building", "far building", "skyline"):
            col = (col.astype(np.uint16) * s.colors[s.tris[:, 0], :3] // 255).astype(np.uint8)
        image = scene.cap.image(o.texture) if o.texture else None
        pos = o.world(scene)
        decal = np.array([bool(DECAL.search(n)) for n in names] + [False])
        base = {"road": 0.03, "sidewalk": 0.02, "puddle": 0.05, "ground": -0.05}.get(o.kind, 0.0)
        bias = np.where(decal[np.where(s.tri_mat < len(names), s.tri_mat, len(names))], base + 0.03, base)
        item = Item(o.id, o.kind, pos, s.tris, o.t, colours=col, level=o.level, uv=s.uv if image is not None else None,
                    image=image, names=(names, s.tri_mat), obj=o)
        if o.kind == 'ground' and 'bne_sheer_ground' in names:
            item.uv = s.uv
            item.rock_blend = (names.index('bne_sheer_ground'), s.colors[:, :3], s.uv2, rock_maps)
        view.draw(item, pos, s.tris, bias if bias.any() else None)
    for k, (aid, w) in enumerate(scene.water):
        src = scene.anchors.get(aid)
        if src is None or not wanted(f"sea:{w[0]}", "water"):
            continue
        r, t = scenemod.placement(src, scene.origin)
        x, y, z, half = float(w[1]), float(w[2]), float(w[3]), float(w[4]) / 2
        q = np.array([[x - half, y - half, z], [x + half, y - half, z], [x + half, y + half, z], [x - half, y + half, z]])
        if len(w) >= 7:             # (each square tilted with the Earth's curve)
            q[:, 2] -= (q[:, 0] - x) * float(w[5]) + (q[:, 1] - y) * float(w[6])
        q = q @ r.T + t
        if view.sees(q.min(0), q.max(0)):
            tr = np.array([[0, 1, 2], [0, 2, 3]])
            view.draw(Item(f"sea:{w[0]}", "water", q, tr, colours=np.tile(np.array([52, 92, 122], np.uint8), (2, 1))), q, tr)
    for aid, (key, _kind, _flow, nodes, *_) in scene.rivers:
        src = scene.anchors.get(aid)
        if src is None or not wanted(f"sea:{key}", "water"):
            continue
        r, t = scenemod.placement(src, scene.origin)
        a = np.array([v[:4] for v in nodes], np.float64)        # (x, y, z, width: a ribbon along the centreline)
        d = np.gradient(a[:, :2], axis=0)
        side = np.c_[-d[:, 1], d[:, 0]] / np.maximum(np.linalg.norm(d, axis=1), 1e-9)[:, None] * a[:, 3:4] / 2
        q = np.concatenate([np.c_[a[:, :2] - side, a[:, 2]], np.c_[a[:, :2] + side, a[:, 2]]]) @ r.T + t
        k, m = np.arange(len(a) - 1), len(a)
        if view.sees(q.min(0), q.max(0)):
            tr = np.r_[np.c_[k, k + 1, k + 1 + m], np.c_[k, k + 1 + m, k + m]]
            view.draw(Item(f"sea:{key}", "water", q, tr, colours=np.tile(np.array([52, 92, 122], np.uint8), (len(tr), 1))), q, tr)
    for rows in scene.rows:
        if wanted(rows.id, rows.kind):
            draw_rows(view, scene, rows, rows_m)
    return view


# --- the picture ----------------------------------------------------------------------------------------------------------
def positions(view):
    """World position of each pixel's surface, (H, W, 3); NaN where there is none."""
    out = np.full((view.h, view.w, 3), np.nan)
    for i, it in enumerate(view.items):
        m = view.owner == i
        if m.any():
            out[m] = _at(view, it, m, it.pos)
    return out


def _at(view, item, m, values):
    b = view.bary[m].astype(np.float64)
    v = values[item.tris[view.tri[m]]]
    return v[:, 0] * b[:, :1] + v[:, 1] * b[:, 1:2] + v[:, 2] * (1 - b[:, :1] - b[:, 1:2])


def opacity_at(view, item, mask):
    """Sample the streamed second-UV fade for visible pixels in mask."""
    uv2, opacity = item.opacity
    u = _at(view, item, mask, uv2)[:, 0]
    return _opacity(u, opacity)


def _opacity(u, opacity):
    return np.interp(u * len(opacity) - .5, np.arange(len(opacity)), opacity)


def ground_stretch(view):
    """Area per horizontal footprint, zero off ground and infinite on vertical skirts."""
    out = np.zeros(view.owner.shape)
    for i in np.unique(view.owner):
        if i < 0:
            continue
        item = view.items[i]
        mask = view.owner == i
        ids, remap = np.unique(view.tri[mask], return_inverse=True)
        a, b, c = item.pos[item.tris[ids]].transpose(1, 0, 2)
        normals = np.cross(b - a, c - a)
        area = np.linalg.norm(normals, axis=1)
        footprint = np.abs(normals[:, 2])
        stretch = np.divide(area, footprint, out=np.full_like(area, np.inf), where=footprint > 0)
        stretch[area == 0] = 0
        out[mask] = stretch[remap]
    return out


def collapsed_uvs(view, mask):
    """Test actual UV area separately from geometric slope on vertical LOD stitching."""
    out = np.zeros_like(mask)
    for i in np.unique(view.owner[mask]):
        if i < 0:
            continue
        item = view.items[i]
        pixels = mask & (view.owner == i)
        if item.uv is None:
            out[pixels] = True
            continue
        a, b, c = item.uv[item.tris[view.tri[pixels]]].transpose(1, 0, 2)
        u, v = b - a, c - a
        out[pixels] = u[:, 0] * v[:, 1] == u[:, 1] * v[:, 0]
    return out


def stretched_ground(view, factor=4., below=None):
    """Where top-down texture area expands by at least factor, optionally below an upper limit."""
    stretch = ground_stretch(view)
    select = (stretch > 0) & (stretch >= factor)
    return select if below is None else select & (stretch < below)


def _repeat(tex, uv):
    h, w = tex.shape[:2]
    px = (uv % 1.0) * [w, h] - .5
    x, y = np.floor(px).astype(int).T
    u, v = (px - np.floor(px)).T[:, :, None]
    xx, yy = (x + 1) % w, (y + 1) % h
    return ((1 - v) * ((1 - u) * tex[y, x, :3] + u * tex[y, xx, :3])
            + v * ((1 - u) * tex[yy, x, :3] + u * tex[yy, xx, :3]))


def ground_opacity(view, item, mask):
    material, _, fade, maps = item.rock_blend
    rock = mask.copy()
    rock[mask] = item.names[1][view.tri[mask]] == material
    if maps is None:
        return rock, np.zeros(rock.sum())
    return rock, _opacity(_at(view, item, rock, fade)[:, 0], maps[1])


def picture(view, scene, mode="look", wire=False, underlay=None):
    """(image (H, W, 3) uint8, legend [(label, colour)]) in one of MODES."""
    img = np.empty((view.h, view.w, 3), np.float64)
    img[:] = HOLE if view.ortho else SKY
    legend = {}
    drawn = [int(i) for i in np.unique(view.owner) if i >= 0]
    t1 = max([view.items[i].t for i in drawn] + [1e-6])
    zs = positions(view)[..., 2] if mode == "height" else None
    if mode == "height" and np.isfinite(zs).any():
        z0, z1 = np.nanpercentile(zs, 1), max(np.nanpercentile(zs, 99), np.nanpercentile(zs, 1) + 0.5)
        legend = {f"{z0 + (z1 - z0) * k / 4:.1f} m": tuple(ramp(k / 4.0).astype(int)) for k in range(5)}
    for i in drawn:
        it, m = view.items[i], view.owner == i
        if it.rock_blend is not None and underlay is not None and mode == "look":
            img[m] = underlay[m]
            continue
        tri = view.tri[m]
        p = it.pos[it.tris[tri]]
        n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
        toward = ((view.eye - p[:, 0]) * n).sum(1)
        n[toward < 0] *= -1                         # (both sides drawn)
        if it.normals is not None:
            n = _at(view, it, m, it.normals)
        light = 0.62 + 0.38 * np.clip(n @ np.array([0.45, -0.35, 0.82]), 0, 1)
        if mode == "kind":
            c = np.array(KINDS.get(it.kind, (168, 168, 168)), float)
            legend[it.kind] = tuple(int(v) for v in c)
        elif mode == "object":
            c = np.array(hash_colour(it.id), float)
        elif mode == "level":
            lv = it.level
            c = ramp((lv + 2) / 10.0) if lv is not None else np.array([120.0, 120.0, 120.0])
            legend[f"L{lv}" if lv is not None else "not a far tile"] = tuple(int(v) for v in c)
        elif mode == "load":
            c = ramp(it.t / t1)
            legend = {f"{t1 * k / 4:.1f} s": tuple(ramp(k / 4.0).astype(int)) for k in range(5)}
        elif mode == "material" and it.names:
            names, tm = it.names
            pal = np.array([hash_colour(x) for x in names] + [(168, 168, 168)], float)
            k = np.where((tm[tri] >= 0) & (tm[tri] < len(names)), tm[tri], len(names))
            c = pal[k]
            for x in np.unique(k)[:40]:
                if x < len(names) and not names[x].startswith("bngEarthFar"):
                    legend[names[x]] = tuple(int(v) for v in pal[x])
        elif mode == "height":
            c = ramp((zs[m] - z0) / (z1 - z0))
        elif mode == "normal":
            c, light = (n + 1) * 127.5, np.ones(len(n))
        else:
            c = it.colours[tri].astype(float) if it.colours is not None else np.array([168.0] * 3)
            if it.vertex_colours is not None:
                c = _at(view, it, m, it.vertex_colours)
            if it.image is not None and it.uv is not None:
                uv = _at(view, it, m, it.uv)
                h, w = it.image.shape[:2]
                if it.wrap:
                    # Repeated rock charts. Filter across wrap boundaries and
                    # approximate the material's sRGB vertex tint.
                    sampled = _repeat(it.image, uv)
                    c = sampled if it.vertex_colours is None else sampled * (c / 255.)
                else:
                    c = it.image[np.clip((uv[:, 1] * h).astype(int), 0, h - 1), np.clip((uv[:, 0] * w).astype(int), 0, w - 1), :3]
                light = 0.8 + 0.2 * light
        img[m] = np.broadcast_to(c, (len(tri), 3)) * light[:, None]
        if it.rock_blend is not None and mode == "look":
            rock, weight = ground_opacity(view, it, m)
            _, colours, _, maps = it.rock_blend
            base = _at(view, it, rock, colours)
            if maps is not None:
                layer = _repeat(maps[0], _at(view, it, rock, it.uv)) * (base * (1.6 / 255))
                base = np.sqrt(base**2 * (1 - weight[:, None]) + layer**2 * weight[:, None])
            img[rock] = base * light[rock[m], None]
        if it.opacity is not None and underlay is not None and mode == "look":
            alpha = opacity_at(view, it, m)[:, None]
            # Approximate linear-light compositing of the visible layer over the ground.
            img[m] = np.sqrt(alpha * img[m]**2 + (1 - alpha) * underlay[m].astype(float)**2)
    if wire:
        o, t = view.owner, view.tri
        edge = np.zeros(o.shape, bool)
        edge[:, 1:] |= (o[:, 1:] != o[:, :-1]) | (t[:, 1:] != t[:, :-1])
        edge[1:] |= (o[1:] != o[:-1]) | (t[1:] != t[:-1])
        img[edge & (o >= 0)] = img[edge & (o >= 0)] * 0.45
    return np.clip(img, 0, 255).astype(np.uint8), sorted(legend.items()) if mode == "kind" else list(legend.items())


def pick(view, scene, x, y):
    """What pixel (x, y) shows: a dict for people and agents (None: the sky, or a hole)."""
    x, y = int(x), int(y)
    if not (0 <= x < view.w and 0 <= y < view.h):
        raise SystemExit(f"pixel {x},{y} is outside the {view.w}x{view.h} picture")
    i = int(view.owner[y, x])
    if i < 0:
        return None
    it = view.items[i]
    m = np.zeros((view.h, view.w), bool)
    m[y, x] = True
    p, k = _at(view, it, m, it.pos)[0], int(view.tri[y, x])
    corners = it.pos[it.tris[k]]
    n = np.cross(corners[1] - corners[0], corners[2] - corners[0])
    up = abs(n[2]) / max(np.linalg.norm(n), 1e-12)
    lat, lon = scene.latlon_of(p[0], p[1])
    out = {"id": it.id, "kind": it.kind, "world": [round(float(v), 2) for v in p], "lat": round(lat, 7), "lon": round(lon, 7),
           "distance_m": round(float(np.linalg.norm(p - view.eye)), 1), "slope_deg": round(math.degrees(math.acos(min(1.0, up))), 1),
           "triangle": k, "arrived_s": it.t}
    if it.names:
        names, tm = it.names
        out["material"] = names[tm[k]] if 0 <= tm[k] < len(names) else None
    if it.level is not None:
        out["level"] = it.level
    if it.obj is not None and hasattr(it.obj, "rec"):
        out["message"] = it.obj.rec
    if getattr(it.obj, "blob", None):
        out["blob"] = it.obj.blob
    if it.sub is not None:
        r, s = it.obj, int(it.sub[k])
        g = int(r.group[s])
        out.update(group=r.groups[g] if 0 <= g < len(r.groups) else None, row=s, height_m=round(float(r.height[s]), 2),
                   stand_in=True)
    return out


def save(path, img, legend=(), title=""):
    from PIL import Image, ImageDraw
    im = Image.fromarray(img)
    if legend or title:
        d = ImageDraw.Draw(im, "RGBA")
        lines = ([(title, None)] if title else []) + [(str(a), tuple(b)) for a, b in list(legend)[:24]]
        w = max(d.textlength(a) for a, _ in lines) + 30
        d.rectangle([4, 4, 4 + w, 10 + 14 * len(lines)], fill=(0, 0, 0, 165))
        for i, (a, b) in enumerate(lines):
            if b:
                d.rectangle([10, 10 + 14 * i, 20, 18 + 14 * i], fill=b)
            d.text((26 if b else 10, 7 + 14 * i), a, fill=(255, 255, 255))
    im.save(path)
