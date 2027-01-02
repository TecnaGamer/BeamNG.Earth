"""A capture replayed into what the mod would be showing: every mesh, ground tile and prop at its place in the current
anchor's world, at any moment of the recording. Pure reading: no server, no game.

The mod's rules are followed where they decide what is on the screen: far tiles held until their swap group shows them,
the generation swap's staged messages committed together, a road geotile's content placed rigidly at its pivot
(geotile.lua), and each building shown by one level of detail only (roads.lua farGeoHidden). The engine's part is not
modelled: its fades, culling and LOD switches, the frames a load takes, collision.
"""
import bisect
import collections
import functools
import io
import json
import math
import os
import re
import sys

import numpy as np

SERVER = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "server")
if SERVER not in sys.path:
    sys.path.insert(0, SERVER)

GEO_KEY = re.compile(r"^[gm](\d+)_(-?\d+)_(-?\d+)$")
# what each part of a road tile is ("bld": {shape, pos}); the names are the mod's lists (roads.lua CONTENT_WHATS, SKIN_WHATS,
# SIGN_WHATS, the deck pieces and the cliffs; test_worldlab compares them). A part named nowhere here is drawn as "other"
KIND_OF = {"deck": "deck", "bld": "building", "bld2": "building", "bld3": "building", "bld4": "building", "wire": "wire",
           "tunnel": "tunnel", "rail": "rail", "rail2": "rail", "rail3": "rail", "barrier": "barrier", "signs": "sign",
           "exits": "sign", "mileposts": "sign", "merges": "sign", "speeds": "sign", "dirs": "sign", "rsigns": "sign",
           "autobahn": "sign", "road": "road", "walk": "sidewalk", "puddle": "puddle", "bank": "snowbank",
           "bldcol": "collision", "walkcol": "collision", "railcol": "collision", "railcol2": "collision",
            "railcol3": "collision", "buscol": "collision",
            "boundary": "fence", "boundary2": "fence", "boundary3": "fence", "boundary4": "fence",
            "hedge": "hedge", "hedge2": "hedge", "hedge3": "hedge", "hedge4": "hedge",
            "hedgeStock": "hedge", "hedgeStock2": "hedge", "hedgeStock3": "hedge", "hedgeStock4": "hedge",
            # (an imported bridge's approaches, a skin part: drawn, and their own collision mesh. Like a deck they rise off
            # the ground and carry the road)
            "modelRamp": "deck", "modelRampCol": "collision"}
DRAWN_ROADS = ("road", "modelRamp")     # the parts with a road's drawn surface, never solid themselves
NUMBERED = re.compile(r"(deckCol|railcolS|railcolX|cliffCol|cliffStrip|cliff)\d*")
NUMBERED_KIND = {"deckCol": "collision", "railcolS": "collision", "railcolX": "collision", "cliffCol": "collision", "cliffStrip": "cliff", "cliff": "cliff"}
FAR_KINDS = {"bldfar": "F", "bldsky": "S", "brfar": "B", "bldpack": "P", "bldhz": "H"}
FAR_KIND_OF = {"F": "far building", "P": "far building", "S": "skyline", "H": "skyline", "B": "far bridge"}
# what a road tile lists for the mod to place that has no shape in the message: said, not drawn (left_out)
LISTED = {"turbines": "wind turbines", "wells": "oil wells' pump jacks", "chunks": "roads as the game's DecalRoads",
          "fuel": "gas and charging stations (canopies, pumps)", "park": "parking spots (where the game may put cars)"}
TER_HOLE = 255              # (heightmap.TER_HOLE: a square of the .ter with no ground)


def part_kind(what):
    m = NUMBERED.fullmatch(what)
    return NUMBERED_KIND[m.group(1)] if m else KIND_OF.get(what, "other")


def parts_of(data):
    """{part: its entry} of a road tile's or a skin's data: everything in it with a shape and a place."""
    return {k: e for k, e in data.items() if isinstance(e, dict) and isinstance(e.get("shape"), str)
            and isinstance(e.get("pos"), list) and len(e["pos"]) >= 3}


# --- the capture on disk ------------------------------------------------------------------------------------------------
class Capture:
    """A folder capture.py wrote. records: [{"t", "d", "m", "f"}] in order."""

    def __init__(self, path):
        self.path = os.path.abspath(os.path.expanduser(path))
        meta = os.path.join(self.path, "meta.json")
        if not os.path.isfile(meta):
            raise SystemExit(f"{self.path}: not a worldlab capture (no meta.json)")
        with open(meta, encoding="utf-8") as f:
            self.meta = json.load(f)
        import capture
        self.meta = capture.known(self.meta)
        self.format = self.meta.get("format") or 0
        if self.format > capture.FORMAT:
            raise SystemExit(f"{self.path}: made by a newer worldlab (format {self.format}, this one reads up to {capture.FORMAT})")
        if self.format < capture.FORMAT:
            print(f"{self.path}: made by an older worldlab (format {self.format}, now {capture.FORMAT}): it may not be the world a "
                  "player gets, and says less of how it was made; capture the place again to compare it", file=sys.stderr)
        self.records = []
        self.torn = 0
        messages = os.path.join(self.path, "messages.jsonl")
        if os.path.isfile(messages):        # (none: the server never started, meta.json says why)
            with open(messages, encoding="utf-8") as f:
                for line in f:
                    try:
                        self.records.append(json.loads(line))
                    except ValueError:      # (a run that was killed: its last line)
                        self.torn += 1
        self._shapes = {}

    @property
    def end(self):
        return self.records[-1]["t"] if self.records else 0.0

    def blob_path(self, name):
        if not re.fullmatch(r"[0-9a-f]{64}(\.[a-z0-9]{1,8})?", name or ""):
            raise ValueError(f"not a blob name: {name!r}")
        return os.path.join(self.path, "blobs", name)

    def blob(self, name):
        with open(self.blob_path(name), "rb") as f:
            return f.read()

    def size(self, name):
        try:
            return os.path.getsize(self.blob_path(name))
        except (OSError, ValueError):
            return 0

    def json_of(self, rec):
        """A message's data: carried in it, or its file."""
        m = rec["m"]
        if isinstance(m.get("data"), dict):
            return m["data"]
        name = (rec.get("f") or {}).get(m.get("path"))
        if not name:
            return None
        try:
            return json.loads(self.blob(name))
        except (OSError, ValueError):
            return None

    def shape(self, name):
        """The decoded Shape of a .cdae blob, or its error as a string."""
        got = self._shapes.get(name)
        if got is None:
            try:
                got = decode_shape(self.blob(name))
            except Exception as exc:        # (any damage: said about the shape, not a crash of the whole tool)
                got = f"{type(exc).__name__}: {exc}"
            self._shapes[name] = got
        return got

    def image(self, name, want=512):
        """An RGB(A) array (h, w, 3 or 4) of an image blob, near `want` px for a DDS with mipmaps; None if unreadable."""
        try:
            data = self.blob(name)
            if data[:4] == b"DDS ":
                return dds_image(data, want)
            from PIL import Image
            im = Image.open(io.BytesIO(data))
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGB")
            im.thumbnail((2048, 2048))
            return np.asarray(im)
        except Exception:
            return None


class Shape:
    """A decoded .cdae's drawn triangles: positions (n, 3) float32, tris (m, 3) counter-clockwise, tri_mat (m,) into
    materials (names, -1: none), uv and uv2 (n, 2) or None, colors (n, 4) uint8 or None; lods: triangles per detail level."""

    __slots__ = ("pos", "tris", "tri_mat", "materials", "uv", "uv2", "colors", "lods", "bad_index", "bad_pos")

    @property
    def bounds(self):
        return (self.pos.min(0), self.pos.max(0)) if len(self.pos) else (np.zeros(3), np.zeros(3))



def decode_shape(data):
    import cdae
    s = cdae.decode(data)
    objects = np.frombuffer(s["objects"][2], "<i4").reshape(s["objects"][0], -1)
    pos, tris, mats, uvs, cols, lods, nv = [], [], [], [], [], collections.Counter(), 0
    uv2s = []
    out = Shape()
    out.bad_index = out.bad_pos = 0
    drawn, collision = [], []
    for row in objects:
        name = s["names"][row[0]] if 0 <= row[0] < len(s["names"]) else ""
        levels = [m for m in s["meshes"][row[2]:row[2] + row[1]]]
        for k, m in enumerate(levels):
            if m["type"] == 0:
                lods[k] += m["indices"][0] // 3
        full = next((m for m in levels if m["type"] == 0 and m["verts"][0] > 0), None)
        if full is not None:
            (collision if re.match(r"colmesh|collision", name, re.I) else drawn).append(full)
    for m in drawn or collision:            # (a collision-only shape: its mesh, so it can be drawn on request)
        n = m["verts"][0]
        v = np.frombuffer(m["verts"][2], "<f4").reshape(n, -1)[:, :3]
        idx = np.frombuffer(m["indices"][2], "<u4").astype(np.int64)
        for start, count, flags in np.frombuffer(m["primitives"][2], "<i4").reshape(-1, 3):
            t = idx[start:start + count]
            t = t[:len(t) // 3 * 3].reshape(-1, 3)[:, ::-1]        # (stored clockwise: cdae.py)
            ok = (t < n).all(1)
            out.bad_index += int((~ok).sum())
            tris.append(t[ok] + nv)
            mats.append(np.full(int(ok.sum()), -1 if flags & cdae.PRIM_NO_MATERIAL else flags & cdae.PRIM_MATERIAL_MASK,
                                np.int32))
        pos.append(v)
        uvs.append(np.frombuffer(m["tverts"][2], "<f4").reshape(-1, 2) if m["tverts"][0] == n else None)
        uv2s.append(np.frombuffer(m["tverts2"][2], "<f4").reshape(-1, 2) if m["tverts2"][0] == n else None)
        cols.append(np.frombuffer(m["colors"][2], "u1").reshape(-1, 4) if m["colors"][0] == n else None)
        nv += n
    out.pos = np.concatenate(pos) if pos else np.zeros((0, 3), "f4")
    out.tris = np.concatenate(tris) if tris else np.zeros((0, 3), np.int64)
    out.tri_mat = np.concatenate(mats) if mats else np.zeros(0, np.int32)
    finite = np.isfinite(out.pos).all(1)
    out.bad_pos = int((~finite).sum())
    if out.bad_pos:
        keep = finite[out.tris].all(1)
        out.tris, out.tri_mat = out.tris[keep], out.tri_mat[keep]
        out.pos = np.where(finite[:, None], out.pos, 0.0).astype("f4")
    out.materials = [m["name"] for m in s["materials"]]
    out.uv = _joined(uvs, pos, 2, "f4", 0)
    out.uv2 = _joined(uv2s, pos, 2, "f4", 0)
    out.colors = _joined(cols, pos, 4, "u1", 255)
    out.lods = dict(sorted(lods.items()))
    return out


def _joined(parts, pos, cols, dtype, fill):
    if not any(p is not None for p in parts):
        return None
    return np.concatenate([p if p is not None else np.full((len(v), cols), fill, dtype)
                           for p, v in zip(parts, pos)])


# --- DDS ----------------------------------------------------------------------------------------------------------------
BC1 = {70, 71, 72}


def dds_image(data, want=512):
    """The mip nearest `want` px (at least it, where there is one) of a DDS as an (h, w, 3) array: BC1 decoded here
    (Pillow refuses its sRGB variant), the rest by Pillow."""
    import struct
    h, w = struct.unpack_from("<II", data, 12)
    mips = max(1, struct.unpack_from("<I", data, 28)[0])
    four, at = data[84:88], 128
    dxgi = None
    if four == b"DX10":
        dxgi, at = struct.unpack_from("<I", data, 128)[0], 148
    if four == b"DXT1" or dxgi in BC1:
        while mips > 1 and max(w, h) // 2 >= want:
            at += max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * 8
            w, h, mips = max(1, w // 2), max(1, h // 2), mips - 1
        return bc1_image(data[at:], w, h)
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("RGB")
    im.thumbnail((want * 2, want * 2))
    return np.asarray(im)


def bc1_image(data, w, h):
    bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
    b = np.frombuffer(data, "u1", bw * bh * 8).reshape(-1, 8)
    ends = b[:, :4].copy().view("<u2").astype(np.int32)
    rgb = np.stack([(ends >> 11) * 255 // 31, (ends >> 5 & 63) * 255 // 63, (ends & 31) * 255 // 31], -1)
    a, c = rgb[:, 0], rgb[:, 1]
    four = (ends[:, 0] > ends[:, 1])[:, None]
    pal = np.stack([a, c, np.where(four, (2 * a + c) // 3, (a + c) // 2), np.where(four, (a + 2 * c) // 3, 0)], 1)
    bits = b[:, 4:].copy().view("<u4")[:, 0]
    sel = (bits[:, None] >> (2 * np.arange(16, dtype=np.uint32))) & 3
    px = pal[np.arange(len(b))[:, None], sel].reshape(bh, bw, 4, 4, 3)
    return px.transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 3)[:h, :w].astype(np.uint8)


# --- placement ------------------------------------------------------------------------------------------------------------
def parse_key(key):
    m = GEO_KEY.match(str(key))
    return tuple(int(v) for v in m.groups()) if m else None


def frame_of(frame, key):
    """(lat, lon) of a geotile's own frame: its message's, else its key's centre."""
    if isinstance(frame, (list, tuple)) and len(frame) >= 2:
        return float(frame[0]), float(frame[1])
    k = parse_key(key)
    if not k:
        return None
    import geotiles
    return geotiles.centre(k[1], k[2], k[0])


def placement(src, dst, pivot=0.0, px=0.0, py=0.0):
    """(R (3, 3), t (3,)): the rigid move of the world of frame src into dst's, exact at (px, py, pivot), as the mod
    places a tile (geotile.lua's rigid part: a TSStatic cannot shear)."""
    if src == dst:
        return np.eye(3), np.zeros(3)
    import geotiles
    r, t, _c = geotiles._ef().geo_placement(src[0], src[1], dst[0], dst[1], float(px), float(py), float(pivot))
    return np.asarray(r, np.float64).reshape(3, 3), np.asarray(t, np.float64)


# --- the scene ------------------------------------------------------------------------------------------------------------
class Obj:
    """One mesh on screen. id: short and stable within the capture ("roads:g17_1_2:bld"); src: its frame (lat, lon);
    pos: its shape's place in that frame; t: when its message came; rec: that message's index."""

    def __init__(self, oid, kind, blob, src, pos, pivot, t, rec, key, what, level=None, texture=None):
        self.id, self.kind, self.blob, self.src, self.pos = oid, kind, blob, src, np.asarray(pos, np.float64)
        self.pivot, self.t, self.rec, self.key, self.what = float(pivot or 0.0), t, rec, key, what
        self.level, self.texture = level, texture
        self.solid = True                       # (of a model from 3dmr.eu: its `col`)
        self.dz, self.cover = 0.0, "none"       # a far tile's drop under the drawn terrain block (Scene._cover)

    def world(self, scene):
        """The shape's vertices in the scene's world, float64 (n, 3)."""
        s = scene.cap.shape(self.blob)
        if isinstance(s, str):
            return np.zeros((0, 3))
        r, t = placement(self.src, scene.origin, self.pivot)
        return (s.pos.astype(np.float64) + self.pos) @ r.T + t + [0.0, 0.0, self.dz]

    def box(self, scene):
        got = scene.boxes.get(self.id)
        if got is None:
            v = self.world(scene)
            got = scene.boxes[self.id] = (v.min(0), v.max(0)) if len(v) else None
        return got


class Rows:
    """Placed items (trees, street furniture, barriers): the mod draws the game's own shapes there, which are not in a
    capture. group (n,) into groups; pos (n, 3) in frame src; yaw (degrees), height, rank. items: rows, or one flat list
    of `stride` numbers a row: 8 (group, x, y, z, yaw, scale, height, rank), 10 with a vine's pitch and roll after them
    (vegetation.TILT_STRIDE), 17 with a guard rail's or a rock's own three axes (guardrails.py)."""

    def __init__(self, oid, kind, groups, items, src, pivot, t, rec, key, stride=8):
        self.id, self.kind, self.groups, self.src, self.pivot = oid, kind, list(groups or []), src, float(pivot or 0.0)
        self.t, self.rec, self.key = t, rec, key
        stride = max(8, int(stride or 8))
        if items and isinstance(items[0], (list, tuple)):
            a = np.zeros((len(items), stride))
            for i, r in enumerate(items):
                r = r[:stride]
                a[i, :len(r)] = [v if isinstance(v, (int, float)) else 0.0 for v in r]
        else:
            whole = len(items) // stride * stride
            a = np.asarray(items[:whole], np.float64).reshape(-1, stride)
        self.group, self.pos, self.yaw = a[:, 0].astype(int), a[:, 1:4], a[:, 4]
        self.height, self.rank, self.more = a[:, 6], a[:, 7], a[:, 8:]

    def world(self, scene):
        r, t = placement(self.src, scene.origin, self.pivot)
        return self.pos @ r.T + t

    def axes(self, scene):
        """(n, 3, 3): each item's x, y and z axes in the scene's world, in its columns (trees.lua makeItem)."""
        r, _ = placement(self.src, scene.origin, self.pivot)
        a, n = np.radians(self.yaw), len(self.yaw)
        out = np.zeros((n, 3, 3))
        turn = a + math.atan2(r[1, 0], r[0, 0])         # (geotile.yawOf: an upright item turns with its tile)
        out[:, 0, 0], out[:, 1, 0] = np.cos(turn), np.sin(turn)
        out[:, 0, 1], out[:, 1, 1], out[:, 2, 2] = -np.sin(turn), np.cos(turn), 1.0
        if self.more.shape[1] >= 9:
            own = (self.more[:, :9] != 0).any(1)            # (a row without its axes: upright, by its yaw)
            out[own] = r[None] @ self.more[own, :9].reshape(-1, 3, 3).transpose(0, 2, 1)
        elif self.more.shape[1] >= 2:
            p, q = np.radians(self.more[:, 0]), np.radians(self.more[:, 1])
            tilted = (self.more[:, :2] != 0).any(1)
            fwd = np.stack([np.cos(p) * np.cos(a), np.cos(p) * np.sin(a), np.sin(p)], 1)
            side = np.stack([-np.cos(q) * np.sin(a), np.cos(q) * np.cos(a), np.sin(q)], 1)
            side -= (side * fwd).sum(1, keepdims=True) * fwd
            side /= np.linalg.norm(side, axis=1, keepdims=True)
            out[tilted] = (r[None] @ np.stack([fwd, side, np.cross(fwd, side)], 2))[tilted]
        return out


class Block:
    """The physics terrain block: z[gy, gx], gy from the south, at (x0 + gx s, y0 + gy s) in frame src."""

    def __init__(self, cap, rec, t, index, src):
        files = rec.get("f") or {}
        self.t, self.rec, self.src, self.terrain = t, index, src, None
        m = rec["m"]
        self.msg = tr = m.get("terrain") if m["type"] == "anchor_ready" else m
        self.cx, self.cy = float(tr["cx"]), float(tr["cy"])
        self.s = float(tr.get("squareSize") or 2.0)
        self.base = files.get(tr.get("base")) if tr.get("base") else None
        self.base_size = tr.get("baseSize")
        self.layers = [files.get(p) for p in tr.get("layers") or []]
        self.materials = [x[0] if isinstance(x, list) else x for x in tr.get("materials") or []]
        self.graded = m["type"] != "anchor_ready"
        self.cap, self.blob, self.ter = cap, files.get(tr.get("heightmap")), files.get(tr.get("ter"))
        self.cut_banks = files.get(tr.get("cutBanks"))
        self.n = int(tr.get("size") or 1024)

    @functools.cached_property
    def z(self):
        from PIL import Image
        if not self.blob:
            return None
        try:
            im = Image.open(self.cap.blob_path(self.blob))
            q = np.asarray(im).astype(np.float64)
        except (OSError, ValueError):
            return None
        return float(self.msg["zBase"]) + q[::-1] * float(self.msg["maxHeight"]) / 65536.0

    @functools.cached_property
    def holes(self):
        """(n, n) bool, True where the square north-east of a sample has no ground: a tunnel's mouth, an underpass, and
        the block's outermost ring. Only the engine's own terrain file has them (heightmap.write_ter); None without it."""
        if not self.ter:
            return None
        try:
            data = self.cap.blob(self.ter)
            n = int.from_bytes(data[1:5], "little")
            layers = np.frombuffer(data, "u1", n * n, 5 + 2 * n * n).reshape(n, n)
        except (OSError, ValueError):
            return None
        return layers == TER_HOLE if self.z is not None and layers.shape == self.z.shape else None

    @functools.cached_property
    def ground(self):
        """(n, n) of the ground material's index in self.materials, for the square north-east of a sample; None if it was not
        told. From the engine's terrain file, else from the masks, one a material."""
        from PIL import Image
        try:
            if self.ter:
                data = self.cap.blob(self.ter)
                n = int.from_bytes(data[1:5], "little")
                return np.frombuffer(data, "u1", n * n, 5 + 2 * n * n).reshape(n, n)
            if self.layers and all(self.layers):
                masks = []
                for blob in self.layers:
                    with Image.open(self.cap.blob_path(blob)) as im:
                        masks.append(np.asarray(im.convert("L")))
                return np.argmax(masks, 0)[::-1].astype(np.uint8)
        except (OSError, ValueError):
            pass
        return None

    @functools.cached_property
    def opened(self):
        """The holes made on purpose, the ring left out: (rows j, columns i) of their squares."""
        if self.holes is None:
            return np.zeros(0, int), np.zeros(0, int)
        j, i = np.nonzero(self.holes[1:-1, 1:-1])
        return j + 1, i + 1

    @property
    def x0(self):
        return self.cx - self.n * self.s / 2

    @property
    def y0(self):
        return self.cy - self.n * self.s / 2

    def height(self, x, y):
        """Bilinear heights at world points (NaN off the block and in its holes)."""
        z = self.z
        x, y = np.atleast_1d(np.asarray(x, np.float64)), np.atleast_1d(np.asarray(y, np.float64))
        out = np.full(x.shape, np.nan)
        if z is None:
            return out
        fx, fy = (x - self.x0) / self.s, (y - self.y0) / self.s
        n = z.shape[0]
        ok = (fx >= 0) & (fy >= 0) & (fx < n - 1) & (fy < n - 1)
        i, j = np.floor(fx[ok]).astype(int), np.floor(fy[ok]).astype(int)
        u, v = fx[ok] - i, fy[ok] - j
        out[ok] = ((z[j, i] * (1 - u) + z[j, i + 1] * u) * (1 - v) + (z[j + 1, i] * (1 - u) + z[j + 1, i + 1] * u) * v)
        if self.holes is not None:
            k = np.nonzero(ok)[0]
            out[k[self.holes[j, i]]] = np.nan
        return out


class Scene:
    """What is on screen at time t of a capture (None: its end)."""

    def __init__(self, cap, t=None):
        self.cap, self.t = cap, cap.end if t is None else float(t)
        self.anchors, self.aid = {}, None       # aid -> (lat, lon)
        self.ground_z = None
        self.objs, self.rows, self.block = [], [], None
        self.rail_routes = {}                   # {road tile: (its railRoutes, frame, pivot)} (solid railway rails)
        self.water, self.rivers, self.swaps_waiting, self.boxes = [], [], [], {}
        self.left_out = collections.Counter()   # {what: how many}: sent to be shown, not drawn by this tool
        self.pose, self.near_visual, self.covered = None, "detail", 0
        self.missing, self.unplaced = [], []    # (message index, path): files named but absent; tiles nothing can place
        self._replay()

    @property
    def origin(self):
        return self.anchors.get(self.aid)

    # --- replay ---
    def _replay(self):
        self.far, self.held, self.road, self.farg, self.anchor_road = {}, {}, {}, {}, {}
        self.veg, self.turbines, self.blocks, self.retex = {}, {}, {}, {}
        staged = {}
        times = [r["t"] for r in self.cap.records]
        last = bisect.bisect_right(times, self.t)
        for i, rec in enumerate(self.cap.records[:last]):
            m = rec["m"]
            for p, blob in (rec.get("f") or {}).items():
                if blob is None:
                    self.missing.append((i, p))
            typ, gen = m.get("type"), m.get("swap")
            if rec["d"] == "out":
                self._sent(m)
            elif typ == "swap_begin":
                staged[m.get("gen")] = []
            elif typ == "swap_end":
                for j, r in staged.pop(m.get("gen"), []):
                    self._got(j, r)
            elif typ == "swap_abort":
                staged.pop(m.get("gen"), None)
            elif gen is not None and gen in staged:
                staged[gen].append((i, rec))
            else:
                self._got(i, rec)
        self.swaps_waiting = [g for g, v in staged.items() if v]
        self._assemble()

    def _sent(self, m):
        typ = m["type"]
        if typ == "commit_anchor":
            self.aid = m["anchorId"]
        elif typ == "commit_terrain":
            b = self.blocks.get((m["anchorId"], m["cx"], m["cy"]))
            if b is not None:
                self.block = b
        elif typ == "pose":
            self.pose = m

    def _got(self, i, rec):
        m = rec["m"]
        typ, aid = m.get("type"), m.get("anchorId")
        files = rec.get("f") or {}
        if typ == "hello":
            self.near_visual = m.get("nearVisual") or self.near_visual
        elif typ == "anchor_ready":
            self.anchors[aid] = (float(m["lat"]), float(m["lon"]))
            self.ground_z = m.get("groundZ")
            if m.get("terrain"):
                self._block(i, rec, aid)
        elif typ in ("terrain_ready", "terrain_refresh"):
            b = self._block(i, rec, aid)
            if typ == "terrain_refresh" and self.block is not None and b.src == self.block.src \
                    and (b.cx, b.cy) == (self.block.cx, self.block.cy):
                self.block = b
        elif typ == "block_base":
            b = self.blocks.get((aid, m["cx"], m["cy"]))
            if b is not None:
                b.base, b.base_size = files.get(m.get("base")), m.get("baseSize")
        elif typ == "far_tile":
            self.held[self._fkey(aid, m["key"])] = (i, rec)
        elif typ == "far_swap":
            for k in m.get("add") or []:
                fk = self._fkey(aid, k)
                if fk in self.held:
                    self.far[fk] = self.held.pop(fk)
            for k in m.get("remove") or []:
                self.far.pop(self._fkey(aid, k), None)
        elif typ == "far_remove":
            fk = self._fkey(aid, m["key"])
            if self.held.pop(fk, None) is None:
                self.far.pop(fk, None)
        elif typ == "far_retex":
            self.retex[self._fkey(aid, m["key"])] = files.get(m.get("texture"))
        elif typ == "roads_tile":
            if parse_key(m["key"]):
                self._road_tile(i, rec)
            else:
                self.anchor_road[(aid, m["key"])] = (i, rec)
        elif typ == "roads_skin":
            if m["key"] in self.road:
                self.road[m["key"]]["skin"] = (i, rec)
            else:
                self.unplaced.append((i, f"roads_skin of {m['key']}: no road tile"))
        elif typ == "roads_exact":
            if m["key"] in self.road and aid == self.aid:       # (one for another origin is not taken, roads.lua onExact)
                for what, path in (m.get("parts") or {}).items():      # (only the parts it names; none: the tile's own)
                    self.road[m["key"]]["exact"][what] = (path, (i, rec), what) if path else None
        elif typ == "roads_drop":
            self.road.pop(m["key"], None)
            self.anchor_road.pop((aid, m["key"]), None)
        elif typ == "veg_tile":
            self.veg[self._tkey(aid, m["key"])] = (i, rec)
        elif typ == "veg_drop":
            self.veg.pop(self._tkey(aid, m["key"]), None)
        elif typ == "turbines_tile":
            self.turbines[m["key"]] = (i, rec)
        elif typ == "turbines_drop":
            self.turbines.pop(m["key"], None)
        elif typ == "sea":
            self.water = [(aid, w) for w in m.get("tiles") or [] if isinstance(w, list) and len(w) >= 5]
            self.rivers = [(aid, w) for w in m.get("rivers") or []
                           if isinstance(w, list) and len(w) >= 4 and isinstance(w[3], list) and len(w[3]) >= 2]
        else:
            base, _, act = str(typ).rpartition("_")
            if base in FAR_KINDS:
                if act == "tile":
                    self.farg[(FAR_KINDS[base], m["key"])] = (i, rec)
                elif act == "drop":
                    self.farg.pop((FAR_KINDS[base], m["key"]), None)
            elif any(p.endswith(".cdae") for p in files):
                self.left_out[f"{typ} messages"] += 1

    def _road_tile(self, i, rec):
        """A road geotile (roads.lua onGeoTile): with the content it has already, nothing changes; with other content
        all of the old one goes, its skin too, until its own comes."""
        m = rec["m"]
        h = m.get("h") or (self.cap.json_of(rec) or {}).get("h")
        old = self.road.get(m["key"])
        if old and h and old["h"] == h:
            return
        self.road[m["key"]] = {"at": (i, rec), "h": h, "skin": None,
                               "exact": {w: (p, (i, rec), f"x:{w}") for w, p in (m.get("exact") or {}).items() if p}}

    def _block(self, i, rec, aid):
        b = Block(self.cap, rec, rec["t"], i, self.anchors.get(aid))
        self.blocks[(aid, b.cx, b.cy)] = b
        return b

    @staticmethod
    def _fkey(aid, key):            # (global far tiles, "m<z>_x_y", belong to no anchor)
        return (0 if parse_key(key) else aid, key)

    @staticmethod
    def _tkey(aid, key):
        return (0 if parse_key(key) else aid, key)

    # --- what the replay left, as placed objects ---
    def _file(self, rec, path, slot=None):
        """The blob of a part: its pooled shape when the message has one, else its own path."""
        f = rec.get("f") or {}
        if isinstance(slot, list) and slot and f.get(slot[0]):
            return f[slot[0]]
        return f.get(path)

    def _add(self, oid, kind, blob, src, pos, pivot, at, key, what, **kw):
        if blob is None or src is None:
            return
        self.objs.append(Obj(oid, kind, blob, src, pos, pivot, at[1]["t"], at[0], key, what, **kw))

    def _assemble(self):
        for (aid, key), at in self.far.items():
            m, f = at[1]["m"], at[1].get("f") or {}
            src = frame_of(m.get("frame"), key) if not aid else self.anchors.get(aid)
            tex = self.retex.get((aid, key)) or f.get(m.get("texture"))
            pos = m.get("pos") or [0, 0, 0]
            self._add(f"far:{key}" if not aid else f"far:{aid}/{key}", "ground", f.get(m["shape"]), src, pos,
                      pos[2] if not aid else 0.0, at, key, "far", level=m.get("level"), texture=tex)
        self._cover()
        for key, r in self.road.items():
            self._road(key, r)
        for (aid, key), at in self.anchor_road.items():
            data = self.cap.json_of(at[1]) or {}
            src = self.anchors.get(aid)
            slots = at[1]["m"].get("slots") or {}
            for what, e in parts_of(data).items():
                self._add(f"roads:{aid}/{key}:{what}", part_kind(what), self._file(at[1], e["shape"], slots.get(what)), src,
                          e["pos"], 0.0, at, key, what)
            self._props(f"{aid}/{key}", data, src, 0.0, at, key)
        for at in self.turbines.values():
            self._listed(self.cap.json_of(at[1]) or {})
        self._far_geo()
        for (aid, key), at in self.veg.items():
            data = self.cap.json_of(at[1]) or {}
            m = at[1]["m"]
            src = frame_of(m.get("frame") or data.get("frame"), key) if not aid else self.anchors.get(aid)
            items, stride = data.get("flat"), data.get("stride")
            if not isinstance(items, list):
                items = data.get("items") or []
                stride = max((len(it) for it in items), default=8)
            if src and items:
                self.rows.append(Rows(f"veg:{key}", "vegetation", data.get("groups"), items, src,
                                      m.get("pivot") or data.get("pivot"), at[1]["t"], at[0], key, stride))

    def _cover(self):
        """Far tiles against the drawn terrain block (farfield.lua coverOf, coverTarget): one inside it is hidden, one
        along its north or east edge goes under the block's floor, one across its edge is sunk by the server's exact
        sink, else by its error bound."""
        b = self.block
        if b is None or b.src != self.origin or self.near_visual == "mesh":
            return
        x0, y0, x1, y1, e = b.x0, b.y0, b.x0 + b.n * b.s, b.y0 + b.n * b.s, 0.05
        exact, kept = b.msg.get("cover") or {}, []
        for o in self.objs:
            m, box = self.cap.records[o.rec]["m"], o.box(self)
            if box is None or not (box[0][0] < x1 - e and x0 + e < box[1][0] and box[0][1] < y1 - e and y0 + e < box[1][1]):
                kept.append(o)
                continue
            if box[0][0] < x0 - e or box[0][1] < y0 - e or box[1][0] > x1 + e or box[1][1] > y1 + e:
                o.cover = "partial"
                sink = exact.get(o.key)
                o.dz = -(max(float(sink), 0.3) if sink is not None else 1.2 * float(m.get("err") or 0.0) + 0.3)
            elif box[1][0] > x1 - e or box[1][1] > y1 - e:
                o.cover = "edge"
                o.dz = min(-float(m.get("sink") or 0.0), float(b.msg["zBase"]) - 0.5 - float(box[1][2]))
            else:
                self.covered += 1
                continue
            self.boxes.pop(o.id, None)
            kept.append(o)
        self.objs = kept

    def _props(self, name, data, src, pivot, at, key):
        for what, kind, stride in (("props", "prop", 8), ("guardrails", "barrier", 17), ("talus", "rock", 17)):
            block = data.get(what)
            if isinstance(block, dict) and block.get("items") and src:
                self.rows.append(Rows(f"{what}:{name}", kind, block.get("groups"), block["items"], src, pivot, at[1]["t"],
                                      at[0], key, stride))
        self._listed(data)

    def _listed(self, data):
        for what, n in LISTED.items():
            if isinstance(data.get(what), list) and data[what]:
                self.left_out[n] += len(data[what])

    def rail_piece(self, key, what):
        """[(junction, side)] a tile's switch rail is solid for (railparts.lua), or None (another part)."""
        got = self.rail_routes.get(key)
        k = int(what[8:]) - 1 if got and what.startswith("railcolS") else -1
        return got[0]["pieces"][k] if 0 <= k < len(got[0]["pieces"]) else None

    def _road(self, key, r):
        at = r["at"]
        data = self.cap.json_of(at[1]) or {}
        src = frame_of(at[1]["m"].get("frame") or data.get("frame"), key)
        slots = at[1]["m"].get("slots") or {}
        pivots = []
        for what, e in parts_of(data).items():
            if not what.startswith(("deckCol", "railcolS", "railcolX")):       # (the deck once, not its pieces too)
                pivots.append(float(e.get("pivot") or 0.0))
            blob, where = self._file(at[1], e["shape"], slots.get(what)), at
            path, erec, slot = r["exact"].get(what) or (None, None, None)
            if path:                        # (made for one origin, and kept after it moves until the server says else)
                got = self._file(erec[1], path, (erec[1]["m"].get("slots") or {}).get(slot))
                if got:
                    blob, where = got, erec
            self._add(f"roads:{key}:{what}", part_kind(what), blob, src, e["pos"], e.get("pivot"), where, key, what)
        pivot = sum(pivots) / len(pivots) if pivots else 0.0
        if isinstance(data.get("railRoutes"), dict) and src is not None:
            self.rail_routes[key] = (data["railRoutes"], src, pivot)
        self._props(key, data, src, pivot, at, key)
        for n, e in enumerate(data.get("b3dmr") or []):         # (3D models from 3dmr.eu)
            blob = (at[1].get("f") or {}).get(e.get("shape")) if isinstance(e, dict) else None
            if blob and blob.endswith(".cdae") and isinstance(e.get("pos"), list):
                bld = parts_of(data).get("bld") or {}
                x, y, z = (e["pos"] + [0.0])[:3]
                self._add(f"roads:{key}:b3dmr{n}", "collision" if "_deck" in e["shape"] else "building", blob, src, [x, y, z],
                          0.0 if e.get("bridge") else bld.get("pivot") if bld else pivot, at, key, "b3dmr")     # (a bridge: as its approaches, roads.lua)
                self.objs[-1].solid = "_deck" in e["shape"] or e.get("col") is not False
            else:
                self.left_out["models from 3dmr.eu"] += 1
        if r["skin"]:
            sat = r["skin"]
            skin = self.cap.json_of(sat[1]) or {}
            asrc = self.anchors.get(sat[1]["m"].get("anchorId"))
            sslots = sat[1]["m"].get("slots") or {}
            for what, e in parts_of(skin).items():
                self._add(f"skin:{key}:{what}", part_kind(what), self._file(sat[1], e["shape"], sslots.get(what)), asrc,
                          e["pos"], 0.0, sat, key, what)
            self._listed(skin)

    def _near_buildings(self, key):
        return key in self.road

    def _square_filled(self, sq):
        z, x, y = parse_key(sq)
        n = 2 ** (17 - z)
        return all(("F", k) in self.farg or self._near_buildings(k)
                   for k in (f"g17_{x * n + i}_{y * n + j}" for j in range(n) for i in range(n)))

    def _far_geo(self):
        """The far buildings, skyline, packs, horizon and far bridges, by roads.lua farGeoHidden's one-owner rule
        (every part counted as made at once)."""
        parts = {}
        for (kind, key), at in self.farg.items():
            data = self.cap.json_of(at[1]) or {}
            if kind in ("B", "H"):
                ps = {k: v for k, v in (data.get("parts") or {}).items() if isinstance(v, dict) and v.get("shape")}
            else:
                ps = {"shape": data} if isinstance(data.get("shape"), str) else {}
            parts[(kind, key)] = (at, data, ps)

        def square(k, up):
            z, x, y = parse_key(k)
            return f"g{z - up}_{x >> up}_{y >> up}"
        filled = functools.lru_cache(maxsize=None)(self._square_filled)

        def pack(sq):
            return bool(parts.get(("P", sq), (0, 0, None))[2]) and not filled(sq)

        def sky(sq):
            return bool(parts.get(("S", sq), (0, 0, None))[2]) and not pack(sq) and not filled(sq)

        def horizon(sq):
            h = parts.get(("H", square(sq, 3)))
            return bool(h and sq in h[2]) and not (("P", sq) in parts or sky(sq) or filled(sq))
        for (kind, key), (at, data, ps) in parts.items():
            if parse_key(key) is None:
                self.unplaced.append((at[0], f"far tile {key}: not a geotile key"))
                continue
            src = frame_of(at[1]["m"].get("frame") or data.get("frame"), key)
            slots = at[1]["m"].get("slots") or {}
            for sub, e in ps.items():
                if kind == "F":
                    sq = square(key, 2)
                    hidden = self._near_buildings(key) or pack(sq) or sky(sq) or horizon(sq)
                elif kind == "P":
                    hidden = not pack(key)
                elif kind == "S":
                    hidden = not sky(key)
                elif kind == "H":
                    hidden = not horizon(sub)
                else:
                    r = self.road.get(sub)
                    hidden = bool(r and r["skin"])
                if not hidden and isinstance(e.get("pos"), list):
                    self._add(f"far{kind}:{key}" + ("" if sub == "shape" else f":{sub}"), FAR_KIND_OF[kind],
                              self._file(at[1], e["shape"], slots.get(sub)), src, e["pos"], e.get("pivot"), at, key,
                              kind)

    # --- the player's place ---
    def world_of(self, lat, lon):
        """(x, y) of a place in the scene's world."""
        import geodesy
        e, n, _ = geodesy.EnuFrame(*self.origin).geodetic_to_enu(lat, lon, 0.0)
        return float(e), float(n)

    def latlon_of(self, x, y):
        import geodesy
        la, lo, _ = geodesy.EnuFrame(*self.origin).enu_to_geodetic(float(x), float(y), 0.0)
        return float(la), float(lo)

    def block_offset(self):
        """(R, t) of the block's frame into the scene's world."""
        return placement(self.block.src, self.origin)

    def ground(self, x, y):
        """The drawn ground's height at world points: the block, else the finest far tile over each (NaN: a hole)."""
        x, y = np.atleast_1d(np.asarray(x, np.float64)), np.atleast_1d(np.asarray(y, np.float64))
        z = np.full(x.shape, np.nan)
        if self.block is not None and self.block.src == self.origin:
            z = self.block.height(x, y)
        for o in sorted((o for o in self.objs if o.kind == "ground"), key=lambda o: o.level if o.level is not None else 99):
            todo = np.isnan(z)
            if not todo.any():
                break
            b = o.box(self)
            if b is None:
                continue
            q = np.nonzero(todo & (x >= b[0][0]) & (x <= b[1][0]) & (y >= b[0][1]) & (y <= b[1][1]))[0]
            if len(q):
                z[q] = drop_heights(o.world(self), self.cap.shape(o.blob).tris, x[q], y[q])
        return z


def surfaces_over(pos, tris, x, y):
    """Every triangle over or under each (x, y): yields (points' indices, triangles' indices, heights there), a bounded
    number at a time. Exact per triangle; the points are sorted so each triangle meets only those near it. An upright
    triangle has no height over a point."""
    if not len(tris) or not len(x):
        return
    order = np.argsort(x, kind="stable")
    xs, ys = x[order], y[order]
    p = pos[tris]
    lo, hi = p.min(1), p.max(1)
    keep = np.nonzero((hi[:, 0] >= xs[0]) & (lo[:, 0] <= xs[-1]) & (hi[:, 1] >= ys.min()) & (lo[:, 1] <= ys.max()))[0]
    p, lo, hi = p[keep], lo[keep], hi[keep]
    a, b = np.searchsorted(xs, lo[:, 0] - 1e-6, "left"), np.searchsorted(xs, hi[:, 0] + 1e-6, "right")
    n = b - a
    start = 0
    while start < len(p):           # (pairs in chunks: bounded memory)
        stop = max(start + 1, int(np.searchsorted(np.cumsum(n[start:]), 4_000_000)) + start)
        m = n[start:stop]
        tri = np.repeat(np.arange(start, min(stop, len(p))), m)
        pt = np.repeat(a[start:stop] - np.r_[0, np.cumsum(m)[:-1]], m) + np.arange(int(m.sum()))
        ok = (ys[pt] >= lo[tri, 1] - 1e-6) & (ys[pt] <= hi[tri, 1] + 1e-6)
        tri, pt = tri[ok], pt[ok]
        q = p[tri]
        d = (q[:, 1, 1] - q[:, 2, 1]) * (q[:, 0, 0] - q[:, 2, 0]) + (q[:, 2, 0] - q[:, 1, 0]) * (q[:, 0, 1] - q[:, 2, 1])
        flat = np.abs(d) > 1e-9
        q, d, pt, tri = q[flat], d[flat], pt[flat], tri[flat]
        u = ((q[:, 1, 1] - q[:, 2, 1]) * (xs[pt] - q[:, 2, 0]) + (q[:, 2, 0] - q[:, 1, 0]) * (ys[pt] - q[:, 2, 1])) / d
        v = ((q[:, 2, 1] - q[:, 0, 1]) * (xs[pt] - q[:, 2, 0]) + (q[:, 0, 0] - q[:, 2, 0]) * (ys[pt] - q[:, 2, 1])) / d
        w = 1 - u - v
        inside = (u >= -1e-6) & (v >= -1e-6) & (w >= -1e-6)
        z = u * q[:, 0, 2] + v * q[:, 1, 2] + w * q[:, 2, 2]
        yield order[pt[inside]], keep[tri[inside]], z[inside]
        start = stop


def drop_heights(pos, tris, x, y, best="max"):
    """The surface's height over each (x, y): the highest (or "min" lowest) triangle there, or the one nearest to each
    height in `best` (an array); NaN where there is none."""
    ref = None if isinstance(best, str) else np.asarray(best, np.float64)
    out = np.full(len(x), -np.inf if isinstance(best, str) and best == "max" else np.inf)
    for pt, _, z in surfaces_over(pos, tris, x, y):
        if ref is None:
            (np.maximum if best == "max" else np.minimum).at(out, pt, z)
        else:
            far_first = np.argsort(-np.abs(z - ref[pt]), kind="stable")        # (the nearest written last)
            pt, z = pt[far_first], z[far_first]
            closer = np.abs(z - ref[pt]) < np.abs(out[pt] - ref[pt])
            out[pt[closer]] = z[closer]
    return np.where(np.isfinite(out), out, np.nan)


def camera_at(scene, spec):
    """(eye, target, half: None or an orthographic view's half width) of a camera spec; heights are above the
    ground there, distances in metres:
      drive | drive:HEADING                          the driver's seat at the player
      chase | chase:HEADING                          behind and above the car
      orbit:DIST,AZIMUTH,ELEVATION[@LAT,LON]         looking at the player (or a place) from there
      top:HALF[@LAT,LON]                             straight down over a square of 2 x HALF (orthographic)
      eye:LAT,LON,HEIGHT,HEADING,PITCH               anywhere
    """
    name, _, rest = spec.partition(":")
    rest, _, place = rest.partition("@")
    p = scene.pose or {}
    x, y = float(p.get("x") or 0.0), float(p.get("y") or 0.0)
    try:
        v = [float(s) for s in rest.split(",")] if rest else []
        if place:
            x, y = scene.world_of(*(float(s) for s in place.split(",")))
        if name == "eye":
            lat, lon, h, heading, pitch = v
            x, y = scene.world_of(lat, lon)
    except (ValueError, TypeError):
        raise SystemExit(f"camera {spec!r}: see `worldlab render --help`") from None

    def ground(px, py):
        g = scene.ground(px, py)[0]
        return float(g) if np.isfinite(g) else float(scene.ground_z or 0.0)

    def ahead(e, heading, pitch):
        a, b = math.radians(heading), math.radians(pitch)
        return e + 100.0 * np.array([math.sin(a) * math.cos(b), math.cos(a) * math.cos(b), math.sin(b)])
    z = ground(x, y)
    if name == "drive":
        e = np.array([x, y, z + 1.4])
        return e, ahead(e, v[0] if v else 0.0, 0.0), None
    if name == "chase":
        a = math.radians(v[0] if v else 0.0)
        ex, ey = x - 12 * math.sin(a), y - 12 * math.cos(a)
        return np.array([ex, ey, max(z, ground(ex, ey)) + 5.0]), np.array([x, y, z + 1.5]), None
    if name == "eye":
        e = np.array([x, y, z + h])
        return e, ahead(e, heading, pitch), None
    if name == "orbit":
        d, az, el = (v + [400.0, 200.0, 35.0][len(v):])[:3]
        a, b = math.radians(az), math.radians(el)
        c = np.array([x, y, z])
        return c + d * np.array([math.sin(a) * math.cos(b), math.cos(a) * math.cos(b), math.sin(b)]), c, None
    if name == "top":
        half = v[0] if v else 300.0
        return np.array([x, y, z + 5000.0]), np.array([x, y, z]), half
    raise SystemExit(f"camera {spec!r}: one of drive, chase, orbit, top, eye")
