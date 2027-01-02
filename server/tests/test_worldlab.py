"""tools/worldlab on a small made-up capture: what the replay shows and hides, what the renderer draws where, what the
checks find (and do not find on a sound world), the report, the browser replay, and what a capture refuses to touch."""
import base64
import contextlib
import errno
import gzip
import hashlib
import io
import json
import math
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import warnings
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "tools" / "worldlab", ROOT / "server"):
    sys.path.insert(0, str(p))
import capture  # noqa: E402
import cdae  # noqa: E402
import checks  # noqa: E402
import drive  # noqa: E402
import faults  # noqa: E402
import geodesy  # noqa: E402
import geotiles  # noqa: E402
import heightmap  # noqa: E402
import pack  # noqa: E402
import pr  # noqa: E402
import raster  # noqa: E402
import replay  # noqa: E402
import report  # noqa: E402
import roads  # noqa: E402
import scene  # noqa: E402
import surfaces  # noqa: E402
import vegetation  # noqa: E402

LAT, LON = 40.0, -100.0
V = capture.VFS + "s1/"
LUA = ROOT / "mod" / "beamng_earth" / "lua" / "ge" / "extensions" / "beamngEarth"
N, BASE = 256, 100.0        # the block: 256 samples of 1 m round the origin, flat at 110 m
Z = 110.0


def lua_number(s, names=None):
    """A Lua number, or `a - b` of two, names being those of the module's."""
    a, *b = ((names or {}).get(w.strip(), w) for w in s.split(" - "))
    return float(a) - sum(float(v) for v in b)


def sheet(half, z=0.0, material="bngEarthFar_v3", **kw):
    """A flat square's shape file, 2 x half wide, facing up."""
    p = np.array([[-half, -half, z], [half, -half, z], [half, half, z], [-half, half, z]], float)
    return cdae.encode(p, np.array([[0, 1, 2], [0, 2, 3]]), material=material, **kw)


def box(half, h, material="bne_bld_facade"):
    p = raster.BOX * [half, half, h]
    return cdae.encode(p, raster.BOX_T, material=material)


class World:
    """Builds a capture folder message by message, as capture.Recorder writes one."""

    def __init__(self, root, name="cap", settled=True):
        self.dir, self.user, self.t = os.path.join(root, name), os.path.join(root, name + "-user"), 0.0
        os.makedirs(os.path.join(self.user, V.strip("/")))
        os.makedirs(self.dir)
        self.rec = capture.Recorder(self.dir, self.user)
        self.meta = {"format": capture.FORMAT, "lat": LAT, "lon": LON, "settled": settled, "seconds": 9.0, "drive": {}}
        self.n = 0

    def file(self, data, ext="cdae", name=None):
        self.n += 1
        path = V + (name or f"f{self.n}.{ext}")
        with open(os.path.join(self.user, path.lstrip("/")), "wb") as f:
            f.write(data)
        return path

    def add(self, m, way="in", dt=1.0):
        self.t += dt
        now = capture.time.monotonic
        self.rec.t0 = now() - self.t
        self.rec.add(m, way)

    def written(self, name):
        """The session path of a file one of the server's own writers makes in the session's folder: (folder, path)."""
        return os.path.join(self.user, V.strip("/"), name), V + name

    def block(self, z=None, holes=None, paved=None, masks=False):
        """holes: a bool grid; the block then has the engine's terrain file too, by the server's writer. paved: a bool grid of the
        ground that is asphalt, the rest grass, in that file or (masks) only as pictures, one a material."""
        self.last = z, holes
        z = np.full((N, N), Z) if z is None else z
        q = np.round((z - BASE) * 65536 / 100.0).astype(np.uint16)
        buf = io.BytesIO()
        Image.fromarray(q[::-1]).save(buf, "PNG")
        out = {"cx": 0.0, "cy": 0.0, "heightmap": self.file(buf.getvalue(), "png"), "size": N, "squareSize": 1.0,
               "zBase": BASE, "maxHeight": 100.0}
        if holes is not None:
            self.n += 1
            path, out["ter"] = self.written(f"hm_{self.n}.ter")
            heightmap.write_ter(path, q, np.where(holes, heightmap.TER_HOLE, 0).astype(np.uint8), ["Grass"], [0])
        if paved is not None:
            out["materials"] = [["bngEarthGroundGrass", "GRASS"], ["bngEarthGroundAsphalt", "ASPHALT_OLD"]]
            if masks:
                out["layers"] = []
                for m in (~paved, paved):
                    buf = io.BytesIO()
                    Image.fromarray(np.where(m, 255, 0).astype(np.uint8)[::-1]).save(buf, "PNG")
                    out["layers"].append(self.file(buf.getvalue(), "png"))
            else:
                self.n += 1
                path, out["ter"] = self.written(f"hm_{self.n}.ter")
                heightmap.write_ter(path, q, paved.astype(np.uint8), [m for m, _ in out["materials"]], [0, 1])
        return out

    def anchor(self, z=None, holes=None):
        self.add({"type": "hello", "nearVisual": "detail", "sessionId": "s1", "mapPort": 4711})
        self.add({"type": "anchor_ready", "requestId": 1, "anchorId": 1, "lat": LAT, "lon": LON, "groundZ": Z,
                  "terrain": self.block(z, holes)})
        self.add({"type": "commit_anchor", "anchorId": 1}, "out")
        self.add({"type": "commit_terrain", "anchorId": 1, "cx": 0.0, "cy": 0.0}, "out")
        self.pose()

    def pose(self, x=0.0, y=0.0):
        self.add({"type": "pose", "anchorId": 1, "x": x, "y": y, "z": Z, "lat": LAT, "lon": LON}, "out", 0.0)

    def far(self, key, x, y, half, z=Z, show=True, level=0, **kw):
        self.add({"type": "far_tile", "anchorId": 1, "key": key, "level": level, "shape": self.file(sheet(half)),
                  "pos": [x, y, z], "err": 0.5, **kw})
        if show:
            self.add({"type": "far_swap", "anchorId": 1, "add": [key], "remove": []})

    def surround(self):
        """Four tiles that meet the block's edges and reach past the hole check's radius."""
        for i, (x, y) in enumerate(((-1064, 0), (1064, 0), (0, 1064), (0, -1064))):
            hx, hy = (936, 2000) if y == 0 else (128, 936)
            p = np.array([[-hx, -hy, 0], [hx, -hy, 0], [hx, hy, 0], [-hx, hy, 0]], float)
            shape = self.file(cdae.encode(p, np.array([[0, 1, 2], [0, 2, 3]]), material="bngEarthFar_v3"))
            photo = io.BytesIO()
            Image.new("RGB", (8, 8), (90, 120, 60)).save(photo, "PNG")
            self.add({"type": "far_tile", "anchorId": 1, "key": f"3_{i}_0", "level": 3, "shape": shape, "pos": [x, y, Z],
                      "err": 0.5, "texture": self.file(photo.getvalue(), "png")})
            self.add({"type": "far_swap", "anchorId": 1, "add": [f"3_{i}_0"], "remove": []})

    def road(self, key, parts, typ="roads_tile", rows=None, slots=None, listed=None, **kw):
        """parts: {what: (shape bytes, pos)}; a skin's pos is in the anchor's world, a tile's in its key's frame."""
        data = {w: {"shape": self.file(b), "pos": list(p), "pivot": p[2]} for w, (b, p) in parts.items()}
        if rows:
            data["props"] = rows
        data.update(listed or {})
        self.add({"type": typ, "anchorId": 1, "key": key, "data": data, "slots": slots or {}, **kw})

    def done(self):
        self.rec.close()
        capture.write_meta(self.dir, self.meta)
        with open(os.path.join(self.dir, "server.log"), "w") as f:
            f.write("12:00:00 INFO earthd: ready\n")
        return scene.Capture(self.dir)


def centre_key():
    return geotiles.key(*geotiles.tile_of(LAT, LON))


def local(key, x, y, z):
    """A point of the anchor's world in a geotile's own frame."""
    r, t = scene.placement((LAT, LON), scene.frame_of(None, key), z)
    return list(r @ np.array([x, y, z]) + t)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def world(self, name="cap", **kw):
        return World(self.tmp, name, **kw)

    def sound(self, name="cap", holes=None):
        w = self.world(name)
        w.anchor(holes=holes)
        w.surround()
        for i in range(-1, 2):
            for j in range(-1, 2):
                cx, cy = geotiles.tile_of(LAT, LON)
                key = geotiles.key(cx + i, cy + j)
                w.road(key, {"bld": (box(5, 8), local(key, 30, 40, Z))} if not i and not j else {})
                w.road(key, {"road": (sheet(4, material="asphalt"), (0, 0, Z + 0.02))} if not i and not j else {}, "roads_skin")
        return w

    def ids(self, sc):
        return {o.id for o in sc.objs}


class ReplayTest(Base):
    def test_far_tiles_wait_for_their_swap(self):
        w = self.world()
        w.anchor()
        w.far("0_9_9", 900, 900, 50, show=False)
        held = w.t
        w.add({"type": "far_swap", "anchorId": 1, "add": ["0_9_9"], "remove": []})
        shown = w.t
        w.add({"type": "far_remove", "anchorId": 1, "key": "0_9_9"})
        cap = w.done()
        self.assertEqual(self.ids(scene.Scene(cap, held)), set())
        self.assertEqual(self.ids(scene.Scene(cap, shown)), {"far:1/0_9_9"})
        self.assertEqual(self.ids(scene.Scene(cap)), set())

    def test_generation_swap_is_all_or_nothing(self):
        for end, z in (("swap_end", 130.0), ("swap_abort", 110.0)):
            w = self.world(end)
            w.anchor()
            w.add({"type": "swap_begin", "gen": 4})
            w.add({"type": "terrain_refresh", "anchorId": 1, "swap": 4, **w.block(np.full((N, N), 130.0))})
            mid = w.t
            w.add({"type": end, "gen": 4})
            cap = w.done()
            sc = scene.Scene(cap, mid)
            self.assertAlmostEqual(sc.ground(0, 0)[0], 110.0, 2)
            self.assertEqual(sc.swaps_waiting, [4])
            self.assertAlmostEqual(scene.Scene(cap).ground(0, 0)[0], z, 2)

    def test_block_hides_and_sinks_far_tiles(self):
        w = self.world()
        w.anchor()
        w.far("0_0_0", 0, 0, 50)            # inside the block
        w.far("0_1_0", 128, 0, 50)          # across its edge
        w.far("0_2_0", 300, 0, 50)          # beyond it
        sc = scene.Scene(w.done())
        got = {o.id: (o.cover, round(o.dz, 3)) for o in sc.objs}
        self.assertEqual(got, {"far:1/0_1_0": ("partial", -0.9), "far:1/0_2_0": ("none", 0.0)})
        self.assertEqual(sc.covered, 1)

    def test_a_geotile_sits_where_its_frame_is(self):
        key = centre_key()
        w = self.world()
        w.anchor()
        w.road(key, {"bld": (box(5, 8), local(key, 30, 40, Z))})
        sc = scene.Scene(w.done())
        lo, hi = sc.objs[0].box(sc)
        np.testing.assert_allclose((lo + hi) / 2, [30, 40, Z + 4], atol=0.01)

    def test_one_level_of_detail_per_building(self):
        cx, cy = geotiles.tile_of(LAT, LON)
        near, away = geotiles.key(cx, cy), geotiles.key(cx + 1, cy)
        w = self.world()
        w.anchor()
        for k in (near, away):
            w.add({"type": "bldfar_tile", "anchorId": 1, "key": k, "data": {"shape": w.file(box(5, 8)), "pos": [0, 0, Z]}})
        w.road(near, {})
        sc = scene.Scene(w.done())
        self.assertEqual(self.ids(sc), {f"farF:{away}"})

    def test_a_pooled_file_is_kept_as_it_was(self):
        w = self.world()
        w.anchor()
        key = centre_key()
        for h in (8, 20):
            slot = w.file(box(5, h), name="slot_00001.cdae")
            w.add({"type": "roads_tile", "anchorId": 1, "key": key, "slots": {"bld": [slot, h]},
                   "data": {"bld": {"shape": V + "x.cdae", "pos": local(key, 0, 0, Z), "pivot": Z}}})
        cap = w.done()
        first = scene.Scene(cap, w.t - 1)
        for sc, h in ((first, 8), (scene.Scene(cap), 20)):
            lo, hi = sc.objs[0].box(sc)
            self.assertAlmostEqual(hi[2] - lo[2], h, 2)

    def test_bc1(self):
        red, blue = 0xF800, 0x001F
        block = struct.pack("<HHI", red, blue, 0x55555554)      # one red texel, the rest blue
        px = scene.bc1_image(block, 4, 4)
        self.assertEqual(px[0, 0].tolist(), [255, 0, 0])
        self.assertEqual(px[3, 3].tolist(), [0, 0, 255])


    def test_a_road_tile_with_other_content_drops_its_skin(self):
        key, skin = centre_key(), {"road": (sheet(4), (0, 0, Z))}
        w = self.world()
        w.anchor()
        w.road(key, {"bld": (box(5, 8), local(key, 30, 40, Z))}, h="a")
        w.road(key, skin, "roads_skin")
        w.road(key, {"bld": (box(5, 9), local(key, 30, 40, Z))}, h="a")      # (the same content said again: kept as it is)
        same = w.t
        w.road(key, {"bld": (box(5, 9), local(key, 30, 40, Z))}, h="b")
        new = w.t
        w.road(key, skin, "roads_skin")
        cap = w.done()
        sc = scene.Scene(cap, same)
        self.assertEqual(self.ids(sc), {f"roads:{key}:bld", f"skin:{key}:road"})
        self.assertAlmostEqual(np.ptp([o for o in sc.objs if o.what == "bld"][0].world(sc)[:, 2]), 8.0, 2)
        self.assertEqual(self.ids(scene.Scene(cap, new)), {f"roads:{key}:bld"})
        self.assertEqual(self.ids(scene.Scene(cap)), {f"roads:{key}:bld", f"skin:{key}:road"})

    def test_exact_shapes_change_only_the_parts_they_name(self):
        key, at = centre_key(), local(centre_key(), 0, 0, Z)
        w = self.world()
        w.anchor()
        deck = w.file(box(5, 2), name="slot_00009.cdae")         # (a tile's exact shapes are in the pool as x:<part>)
        w.road(key, {"deck": (box(5, 1), at), "tunnel": (box(5, 1), at)}, exact={"deck": V + "gone.cdae"}, slots={"x:deck": [deck, 1]})
        first = w.t
        w.add({"type": "roads_exact", "anchorId": 1, "key": key, "parts": {"tunnel": w.file(box(5, 3))}})
        both = w.t
        w.add({"type": "roads_exact", "anchorId": 1, "key": key, "parts": {"deck": False}})
        w.add({"type": "roads_exact", "anchorId": 2, "key": key, "parts": {"tunnel": False}})       # (not the origin yet)
        w.add({"type": "anchor_ready", "requestId": 2, "anchorId": 2, "lat": LAT, "lon": LON, "terrain": w.block()})
        w.add({"type": "commit_anchor", "anchorId": 2}, "out")
        moved = w.t
        w.add({"type": "roads_exact", "anchorId": 2, "key": key, "parts": {"tunnel": False}})
        cap = w.done()

        def tall(t):
            sc = scene.Scene(cap, t)
            return {o.what: round(float(np.ptp(o.world(sc)[:, 2]))) for o in sc.objs}
        self.assertEqual([tall(t) for t in (first, both, moved, None)],
                         [{"deck": 2, "tunnel": 1}, {"deck": 2, "tunnel": 3}, {"deck": 1, "tunnel": 3}, {"deck": 1, "tunnel": 1}])

    def test_the_parts_are_the_mods(self):
        """Every part the mod's Lua shows is known here by its kind, so nothing new is dropped or misnamed unnoticed."""
        lua = (LUA / "roads.lua").read_text(encoding="utf-8")
        lists = {n: re.search(rf"^{re.escape(n)}\s*=\s*\{{(.*?)\}}", lua, re.M | re.S).group(1)
                 for n in ("M.CONTENT_WHATS", "M.SKIN_WHATS", "M.SIGN_WHATS", "local WHATS", "M.BOUNDARY_WHATS")}
        mods = {w for text in lists.values() for w in re.findall(r"'(\w+)'", text)}
        self.assertGreater(len(mods), 25)
        self.assertEqual({w for w in mods if scene.part_kind(w) == "other"}, set())
        self.assertEqual(set(scene.KIND_OF) - mods, set())       # (none left here that the mod no longer has)
        for w in re.findall(r"local what = '(\w+)'\.\.i|and '\w+' or \('(\w+)'\.\.i\)|= '(\w+)'\.\.i end", lua):
            self.assertNotEqual(scene.part_kind(max(w) + "7"), "other")
        self.assertEqual({k for k in ("rail2", "bank", "buscol", "deckCol3", "cliff", "cliffCol12", "rsigns")
                          if scene.part_kind(k) == "other"}, set())


class WrittenTest(Base):
    """Files as the server's own writers make them, so the readers here follow the formats."""

    def test_a_terrain_hole_is_a_hole(self):
        holes = np.zeros((N, N), bool)
        holes[150:156, 170:178] = True
        cap = self.sound(holes=holes).done()
        sc = scene.Scene(cap)
        x, y = -128 + 173.5, -128 + 152.5
        self.assertTrue(np.isnan(sc.ground(x, y)[0]))
        self.assertAlmostEqual(sc.ground(x, y + 6)[0], Z, 2)
        self.assertTrue(np.isnan(sc.block.height(-127.5, 0)[0]))         # (the ring round every block)
        for step in (100, 400):                                          # (near, and where the block is drawn coarser)
            v = raster.draw_scene(sc, raster.View(*scene.camera_at(sc, f"top:{step}")[:2], size=(200, 200), ortho=step),
                                  only=["terrain"])
            k = 100 / step
            self.assertIsNone(raster.pick(v, sc, 100 + x * k, 100 - y * k), step)
            self.assertEqual(raster.pick(v, sc, 100 + x * k, 100 - (y + 12) * k)["kind"], "terrain", step)
        found = checks.run(cap)
        self.assertEqual([(f["check"], f["severity"], f["count"]) for f in found], [("ground", "warning", 48)])
        self.assertIn("tunnel or an underpass", found[0]["title"])

    def test_a_tunnel_in_the_hole_is_no_finding(self):
        holes = np.zeros((N, N), bool)
        holes[150:156, 170:178] = True
        w, key = self.sound(holes=holes), centre_key()
        w.road(key, {"tunnel": (box(8, 7), local(key, 46, 25, Z - 6))}, h="t")
        w.road(key, {}, "roads_skin")
        self.assertEqual(checks.run(w.done()), [])

    def test_vines_have_ten_numbers_a_row(self):
        """A tile with vines (vegetation.TILT_STRIDE), written flat: every item where it was put, the vines tilted."""
        key = centre_key()
        g = [vegetation.GROUPS.index(n) for n in ("deciduous", "conifer")]
        rows = [[g[i % 2], 10.0 * i, 5.0, Z, 90.0, 1.0, 6.0, 0.5] + ([20.0, 0.0] if i == 2 else [0.0, 0.0]) for i in range(4)]
        w = self.world()
        w.anchor()
        frame = scene.frame_of(None, key)
        path, _ = vegetation.write_tile(os.path.join(w.user, V.strip("/")), V.rstrip("/"), 1, 0, 0, rows, flat=True,
                                        geo={"key": key, "frame": frame, "pivot": Z})
        w.add({"type": "veg_tile", "anchorId": 1, "key": key, "path": path})
        sc = scene.Scene(w.done())
        r = sc.rows[0]
        self.assertEqual([r.groups[i] for i in r.group], ["deciduous", "conifer"] * 2)
        np.testing.assert_allclose(r.pos, [[10.0 * i, 5.0, Z] for i in range(4)])
        up = r.axes(sc)[:, :, 2]
        np.testing.assert_allclose(up[[0, 1, 3]], [[0, 0, 1]] * 3, atol=1e-3)
        self.assertAlmostEqual(np.degrees(np.arccos(up[2, 2])), 20.0, 1)

    def test_split_rails(self):
        """A long railway's tile, by roads.write_tile: its track comes in more than one shape, each drawn."""
        n = 40000
        P = np.zeros((2 * n, 3))
        P[::2, 0] = P[1::2, 0] = np.linspace(-60, 60, n)
        P[1::2, 1], P[:, 2] = 2.0, Z + 1
        k = np.arange(0, 2 * n - 2, 2)
        T = np.concatenate([np.c_[k, k + 2, k + 1], np.c_[k + 1, k + 2, k + 3]])
        T = T[np.argsort(P[T].mean(1)[:, 0], kind="stable")]
        mesh = (P, T, P[:, :2], ["bne_rail_ballast"], np.zeros(len(T), int))
        w = self.world()
        w.anchor()
        path, _ = roads.write_tile(os.path.join(w.user, V.strip("/")), V.rstrip("/"), 1, 0, 0, [], rail_mesh=mesh)
        w.add({"type": "roads_tile", "anchorId": 1, "key": "0_0", "path": path})
        sc = scene.Scene(w.done())
        got = {o.what: o.kind for o in sc.objs}
        self.assertEqual({k: got.get(k) for k in ("rail", "rail2", "railcol", "railcol2")},
                         {"rail": "rail", "rail2": "rail", "railcol": "collision", "railcol2": "collision"})
        drawn = np.concatenate([o.world(sc) for o in sc.objs if o.kind == "rail"])
        np.testing.assert_allclose([drawn[:, 0].min(), drawn[:, 0].max()], [-60, 60], atol=0.01)


class RenderTest(Base):
    def setUp(self):
        super().setUp()
        self.sc = scene.Scene(self.sound().done())

    def view(self, spec, size=(200, 200), **kw):
        eye, target, half = scene.camera_at(self.sc, spec)
        return raster.draw_scene(self.sc, raster.View(eye, target, size=size, ortho=half), **kw)

    def test_stretched_ground(self):
        # Sky, flat ground, a steep slope and a degenerate triangle.
        pos = np.array([[0., 0., 0.], [0., 1., 0.], [1., 0., 0.], [1., 0., 5.]])
        tris = np.array([[0, 1, 2], [0, 1, 3], [0, 0, 1]])
        item = raster.Item('wall', 'terrain', pos, tris)
        view = SimpleNamespace(items=[item], owner=np.array([[-1, 0, 0, 0]]),
                               tri=np.array([[-1, 0, 1, 2]]))
        np.testing.assert_array_equal(raster.stretched_ground(view), [[False, False, True, False]])
        np.testing.assert_array_equal(raster.stretched_ground(view, 1., 2.), [[False, True, False, False]])
        pos[3, 2] = .75  # exactly 1.25 times the footprint
        np.testing.assert_array_equal(raster.stretched_ground(view, 1.25, 2.), [[False, False, True, False]])
        np.testing.assert_array_equal(raster.stretched_ground(view, 1., 1.25), [[False, True, False, False]])

        pos[3] = [0., 0., -8.]  # vertical LOD skirt
        np.testing.assert_array_equal(raster.ground_stretch(view), [[0., 1., np.inf, 0.]])
        np.testing.assert_array_equal(raster.stretched_ground(view), [[False, False, True, False]])

        vertical = np.isinf(raster.ground_stretch(view))
        item.uv = pos[:, :2].copy()
        np.testing.assert_array_equal(raster.collapsed_uvs(view, vertical), vertical)
        item.uv[3] = [1., 0.]
        self.assertFalse(raster.collapsed_uvs(view, vertical).any())

    def test_wrapped_rock_uv_and_tint(self):
        eye, target, half = scene.camera_at(self.sc, 'top:100')
        view = raster.View(eye, target, size=(24, 24), ortho=half)
        pos = np.array([[-50., -50., Z], [50., -50., Z], [0., 50., Z]])
        tris = np.array([[0, 1, 2]])
        tex = np.array([[[100, 200, 0], [0, 0, 255]]], dtype='u1')
        item = raster.Item('face', 'cliff', pos, tris, uv=np.full((3, 2), .25), image=tex,
                           vertex_colours=np.tile([255, 64, 255], (3, 1)), wrap=True)
        view.draw(item, pos, tris)
        original = raster.picture(view, self.sc)[0]
        r, g, b = map(int, original[12, 12])
        self.assertTrue(r > g > b and b == 0)
        item.uv += [-10., 42.]
        np.testing.assert_allclose(raster.picture(view, self.sc)[0], original, atol=1)

        ground = np.full_like(original, 200)
        uv2 = np.full((3, 2), .5)
        item.opacity = (uv2, np.array([0., 1.]))
        for u, alpha in ((0., 0.), (.5, .5), (1., 1.)):
            uv2[:, 0] = u
            result = raster.picture(view, self.sc, underlay=ground)[0][12, 12]
            expected = np.sqrt(alpha * original[12, 12].astype(float)**2 + (1 - alpha) * 200**2)
            np.testing.assert_allclose(result, expected, atol=1)

    def test_mixed_rock_and_satellite_ground(self):
        eye, target, half = scene.camera_at(self.sc, 'top:100')
        view = raster.View(eye, target, size=(24, 24), ortho=half)
        pos = np.array([[-60., -60., Z], [60., -60., Z], [60., 60., Z], [-60., 60., Z]])
        tris = np.array([[0, 1, 2], [0, 2, 3]])
        item = raster.Item('tile', 'ground', pos, tris, uv=np.zeros((4, 2)),
                           image=np.array([[[255, 0, 0]]]), names=(['photo', 'bne_sheer_ground'], np.arange(2)))
        fade = np.ones((4, 2))
        maps = (np.array([[[0, 255, 0]]]), np.array([0., 1.]))
        item.rock_blend = (1, np.full((4, 3), 128), fade, maps)
        view.draw(item, pos, tris)
        view.tri[view.owner < 0] = 1000  # indices outside this tile belong to other geometry
        ground, weight = raster.ground_opacity(view, item, view.owner == 0)
        self.assertTrue(ground.any() and np.allclose(weight, 1.))
        img = raster.picture(view, self.sc)[0]
        self.assertGreater(img[ground, 1].min(), 150)
        self.assertGreater(img[view.tri == 0, 0].min(), 200)
        fade[:, 0] = 0.
        fallback = raster.picture(view, self.sc)[0]
        self.assertTrue(np.all(fallback[ground, 0] == fallback[ground, 1]))
        np.testing.assert_array_equal(img[~ground], fallback[~ground])

    def test_pick_names_what_is_there(self):
        v = self.view("top:100")            # (1 px = 1 m; north up)
        got = raster.pick(v, self.sc, 130, 60)
        self.assertEqual((got["id"], got["kind"], got["material"]), (f"roads:{centre_key()}:bld", "building", "bne_bld_facade"))
        np.testing.assert_allclose(got["world"], [30.5, 39.5, Z + 8], atol=0.6)
        np.testing.assert_allclose(self.sc.world_of(got["lat"], got["lon"]), got["world"][:2], atol=0.02)
        self.assertEqual(raster.pick(v, self.sc, 100, 100)["kind"], "road")
        self.assertEqual(raster.pick(v, self.sc, 20, 180)["kind"], "terrain")

    def test_nearer_hides_farther(self):
        k = centre_key()
        got = raster.pick(self.view("eye:40.0,-100.0,4,36.87,0"), self.sc, 100, 100)     # towards the building
        self.assertEqual(got["id"], f"roads:{k}:bld")
        self.assertAlmostEqual(got["distance_m"], 43.0, delta=2.0)
        self.assertNotEqual((raster.pick(self.view("eye:40.0,-100.0,4,36.87,0", hide=["building"]), self.sc, 100, 100) or {}).get("id"),
                            f"roads:{k}:bld")

    def test_modes_and_holes(self):
        v = self.view("top:100", only=["building"])
        self.assertIsNone(raster.pick(v, self.sc, 100, 100))
        for mode in raster.MODES:
            img, _ = raster.picture(v, self.sc, mode, wire=True)
            self.assertEqual(img.shape, (200, 200, 3), mode)
            self.assertEqual(tuple(img[100, 100]), raster.HOLE, mode)
        self.assertNotEqual(tuple(img[60, 130]), raster.HOLE)

    def test_ground_through_the_camera(self):
        v = self.view("drive:0")            # (triangles that reach behind the eye are clipped, not dropped or smeared)
        self.assertEqual(raster.pick(v, self.sc, 100, 199)["kind"], "road")
        self.assertIsNone(raster.pick(v, self.sc, 100, 20))


    def test_a_barrier_lies_along_its_road(self):
        """Degrees in the rows, and the tile's own turn: guardrails.py's basis when it is there, else the yaw."""
        key = centre_key()
        x, y, z = local(key, 40, -40, Z)
        c, s = np.cos(np.radians(30)), np.sin(np.radians(30))
        for row in ([0, x, y, z, 30.0, 0, 0.9, 0.5, c, s, 0, -s, c, 0, 0, 0, 1], [0, x, y, z, 30.0, 0, 0.9, 0.5]):
            w = self.world(f"b{len(row)}")
            w.anchor()
            w.add({"type": "roads_tile", "anchorId": 1, "key": key,
                   "data": {"guardrails": {"groups": ["guardrail"], "items": [row]}}})
            self.sc = scene.Scene(w.done())
            turn = np.degrees(np.arctan2(*scene.placement(scene.frame_of(None, key), (LAT, LON), Z)[0][[1, 0], 0]))
            v = self.view("top:10@%.8f,%.8f" % self.sc.latlon_of(40, -40), only=["barrier"])
            j, i = np.nonzero(v.owner >= 0)
            d = np.linalg.svd(np.c_[i - i.mean(), j.mean() - j], full_matrices=False)[2][0]
            self.assertAlmostEqual(np.degrees(np.arctan2(d[1], d[0])) % 180, 30.0 + turn, delta=2.0)

    def test_rivers_and_puddles(self):
        w = self.sound("wet")
        w.add({"type": "sea", "anchorId": 1, "tiles": [], "rivers": [["R1", "stream", 1.2, [[-50, -50, Z + 1, 6, 1], [50, -50, Z + 1, 6, 1]]]]})
        w.road(centre_key(), {"road": (sheet(4), (0, 0, Z)), "puddle": (sheet(3), (0, 0, Z + 0.1))}, "roads_skin")
        self.sc = scene.Scene(w.done())
        v = self.view("top:100")
        self.assertEqual(raster.pick(v, self.sc, 100, 150)["id"], "sea:R1")
        self.assertEqual(raster.pick(v, self.sc, 100, 156)["kind"], "terrain")
        self.assertEqual(raster.pick(v, self.sc, 100, 100)["kind"], "road")        # (puddles show in the wet only)
        self.assertEqual(raster.pick(self.view("top:100", show=["puddle"]), self.sc, 100, 100)["kind"], "puddle")


class ChecksTest(Base):
    def found(self, cap, t=None):
        return {(f["check"], f["severity"]): f for f in checks.run(cap, t)}

    def test_a_sound_world_has_no_findings(self):
        self.assertEqual(checks.run(self.sound().done()), [])

    def test_edge_compares_the_join_and_still_finds_steps_on_a_curve(self):
        for spacing in (1., 2.):
            def hill(x, y):
                return .017 * (x * x + y * y)

            y, x = np.indices((64, 64)) * spacing
            b = SimpleNamespace(src=1, n=64, s=spacing, x0=0., y0=0., z=hill(x, y), holes=None)
            sc = SimpleNamespace(block=b, origin=1, near_visual="terrain", ground=hill,
                                 latlon_of=lambda x, y: (y, x))
            self.assertFalse(checks._block_edge(sc))
            for side in range(4):
                def step(x, y):
                    outside = (y < 0, y >= b.n * b.s, x < 0, x >= b.n * b.s)
                    return hill(x, y) + outside[side]
                sc.ground = step
                result, = checks._block_edge(sc)
                self.assertEqual(result["severity"], "warning")
                self.assertGreater(result["examples"][0]["step_m"], .8)

    def test_hole(self):
        w = self.sound()
        w.add({"type": "far_swap", "anchorId": 1, "add": [], "remove": ["3_2_0"]})
        f = self.found(w.done())[("ground", "error")]
        for e in f["examples"]:
            self.assertGreater(e["lat"], LAT)       # (the northern tile went)
            self.assertIn("camera", e)

    def test_ground_drawn_twice(self):
        w = self.sound()
        w.far("0_5_5", 800, 0, 400, z=Z + 1)
        f = self.found(w.done())[("ground", "warning")]
        self.assertEqual(f["examples"][0]["objects"], ["far:1/0_5_5", "far:1/3_1_0"])

    def test_missing_and_broken_files(self):
        w = self.sound()
        w.add({"type": "far_tile", "anchorId": 1, "key": "0_7_7", "level": 0, "shape": V + "gone.cdae", "pos": [0, 0, Z]})
        w.road("s1_1", {"exits": (b"not a shape", (0, 0, Z))})
        got = self.found(w.done())
        self.assertEqual(got[("missing-files", "error")]["examples"][0]["path"], V + "gone.cdae")
        self.assertEqual(got[("shapes", "error")]["examples"][0]["id"], "roads:1/s1_1:exits")

    def test_buried_road_and_floating_road(self):
        for z, word in ((Z - 0.5, "under"), (Z + 2.0, "above")):
            w = self.sound(word)
            w.road(centre_key(), {"road": (sheet(10, material="asphalt"), (0, 0, z))}, "roads_skin")
            f = self.found(w.done())[("roads", "warning")]
            self.assertIn(word, f["title"])
            self.assertAlmostEqual(f["examples"][0]["worst_m"], z - Z, 2)

    def test_a_road_on_a_deck_does_not_float(self):
        key = centre_key()
        w = self.sound()
        w.road(key, {"deck": (sheet(12, material="deck"), local(key, 0, 0, Z + 5))})
        w.road(key, {"road": (sheet(10, material="asphalt"), (0, 0, Z + 5.05))}, "roads_skin")
        self.assertNotIn(("roads", "warning"), self.found(w.done()))

    def test_a_road_far_from_the_deck_or_tunnel_at_its_place(self):
        """A deck 5 m up holds up nothing 3 m under it, a tunnel nothing above its roof."""
        key = centre_key()
        for name, part, at, road in (("deck", sheet(12), Z + 5, Z + 2), ("tunnel", box(12, 4), Z - 20, Z + 2)):
            w = self.sound(name)
            w.road(key, {name: (part, local(key, 0, 0, at))}, h=name)
            w.road(key, {"road": (sheet(10), (0, 0, road))}, "roads_skin")
            self.assertIn(("roads", "warning"), self.found(w.done()), name)

    def test_a_world_without_road_tiles(self):
        for want, sev in (([9, 9], "error"), (None, "error"), ([0, 0], "warning")):
            w = self.world(f"bare{want}")
            w.anchor()
            w.surround()
            if want:
                w.add({"type": "load_progress", "anchorId": 1, "roads": want, "far": [2, 2]})
            self.assertIn(("near-detail", sev), self.found(w.done()), want)

    def test_an_early_look_does_not_miss_what_is_on_its_way(self):
        w = self.world()
        w.anchor()
        w.surround()
        w.add({"type": "load_progress", "anchorId": 1, "roads": [0, 9], "far": [2, 2]})
        early = w.t
        w.road(centre_key(), {"road": (sheet(4), (0, 0, Z))})
        w.add({"type": "load_progress", "anchorId": 1, "roads": [9, 9], "far": [2, 2]})
        cap = w.done()
        got = {(f["check"], f["severity"]): f["title"] for f in checks.run(cap, early)}
        self.assertNotIn(("near-detail", "error"), got)
        self.assertIn("still loading (done / wanted: {'roads': [0, 9]})", got[("session", "warning")])

    def test_the_old_origins_count_is_not_the_new_ones(self):
        w = self.world()
        w.anchor()
        w.surround()
        w.add({"type": "load_progress", "anchorId": 1, "roads": [9, 9], "far": [2, 2]})
        w.add({"type": "anchor_ready", "requestId": 2, "anchorId": 2, "lat": LAT, "lon": LON, "groundZ": Z, "terrain": w.block()})
        w.add({"type": "commit_anchor", "anchorId": 2}, "out")
        moved = w.t
        w.add({"type": "load_progress", "anchorId": 2, "roads": [0, 9], "far": [2, 2]})
        later = w.t
        w.add({"type": "load_progress", "anchorId": 2, "roads": [9, 9], "far": [2, 2]})
        cap = w.done()
        for t, said in ((moved, "nothing counted yet"), (later, "{'roads': [0, 9]}")):
            got = self.found(cap, t)
            self.assertIn(said, got[("session", "warning")]["title"])
            self.assertNotIn(("near-detail", "error"), got)

    def test_an_early_look_at_far_ground_on_its_way(self):
        """No far tile there yet, in a capture that settles later: a warning; one that never came: an error."""
        for came in (True, False):
            w = self.world(f"early{came}")
            w.anchor()
            w.add({"type": "load_progress", "anchorId": 1, "roads": [0, 0], "far": [0, 8]})
            early = w.t
            if came:
                w.surround()
            w.add({"type": "load_progress", "anchorId": 1, "roads": [0, 0], "far": [8, 8]})
            cap = w.done()
            self.assertIn(("ground", "warning"), self.found(cap, early))
            self.assertNotIn(("ground", "error"), self.found(cap, early))
            self.assertEqual(("ground", "error") in self.found(cap), not came)

    def test_captures_of_other_versions(self):
        cap = self.sound().done()
        for n, ends in ((1, False), (capture.FORMAT, False), (capture.FORMAT + 1, True)):
            capture.write_meta(cap.path, dict(cap.meta, format=n))
            with mock.patch("sys.stderr", io.StringIO()) as said:
                if ends:
                    with self.assertRaisesRegex(SystemExit, "newer worldlab"):
                        scene.Capture(cap.path)
                else:
                    scene.Capture(cap.path)
            self.assertEqual("older worldlab" in said.getvalue(), n == 1)

    def test_what_is_not_drawn_is_said(self):
        w, key = self.sound(), centre_key()
        w.road(key, {"newpart": (box(1, 1), local(key, 0, 0, Z))}, h="n")
        w.road(key, {}, "roads_skin")
        w.add({"type": "turbines_tile", "anchorId": 1, "key": "g15_1_1", "data": {"turbines": [{"x": 0, "y": 0, "z": 0}] * 3}})
        w.road(geotiles.key(*np.add(geotiles.tile_of(LAT, LON), 5)), {}, h="f",
               listed={"fuel": [{"id": 1}, {"id": 2}], "park": [[0, 0, Z, 0]] * 4})
        w.road("s0_0", {}, rows={"groups": ["lampglow"], "items": [[0, 0, 0, Z + 7, 0, 1, 1, 0.5]] * 2})
        got = self.found(w.done())
        self.assertEqual(got[("left-out", "info")]["examples"], [
            {"what": "parking spots (where the game may put cars)", "count": 4}, {"what": "wind turbines", "count": 3},
            {"what": "gas and charging stations (canopies, pumps)", "count": 2}])
        self.assertEqual(got[("left-out", "warning")]["examples"], [{"part": "newpart", "count": 1}])
        self.assertEqual(got[("items", "info")]["examples"], [{"groups": "lampglow 2"}])

    def test_a_server_that_never_started(self):
        out = os.path.join(self.tmp, "dead")
        os.makedirs(out)
        capture.write_meta(out, {"format": capture.FORMAT, "lat": LAT, "lon": LON, "settled": False, "error": "the server did not start"})
        cap = scene.Capture(out)
        self.assertEqual([f["severity"] for f in checks.run(cap)], ["error", "error"])
        self.assertIn("did not start", report.text(report.build(cap)))

    def test_a_capture_that_never_settled(self):
        for progress, said in ({"roads": [3, 9]}, "{'roads': [3, 9]}"), ({"roads": [9, 9]}, "files still did"), (None, "had not said"):
            cap = self.sound(f"cap{len(said)}").done()
            cap.meta.update(settled=False, progress=progress)
            self.assertIn(said, self.found(cap)[("session", "warning")]["title"])

    def test_an_upright_or_broken_triangle_has_no_height(self):
        pos = np.array([[0, 0, 0], [4, 0, 0], [4, 0, 5], [0, 4, 0], [2, 0, 0], [2, 0, 0]], float)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            z = scene.drop_heights(pos, np.array([[0, 1, 2], [0, 4, 5], [0, 1, 3]]), np.array([1.0, 9.0]), np.array([0.0, 9.0]))
        self.assertEqual((z[0], np.isnan(z[1])), (0.0, True))

    def test_floating_poles(self):
        key = centre_key()
        w = self.sound()
        rows = [[0, *local(key, 10 * i, -20, Z + (4 if i < 4 else 0)), 0, 1, 8, 0.5] for i in range(8)]
        w.road(key, {}, rows={"groups": ["streetlight"], "items": rows})
        f = self.found(w.done())[("items", "warning")]
        self.assertEqual((f["count"], f["examples"][0]["group"]), (4, "streetlight"))

    def test_an_unfinished_capture_says_so(self):
        w = self.world(settled=False)
        w.anchor()
        w.add({"type": "load_progress", "anchorId": 1, "roads": [3, 9], "far": [2, 2]})
        got = self.found(w.done())
        self.assertIn("'roads': [3, 9]", got[("session", "warning")]["title"])
        self.assertIn(("ground", "warning"), got)       # (a hole is no error while tiles are still coming)

    def test_cache_pressure_and_road_waits(self):
        cap = self.sound().done()
        with open(os.path.join(cap.path, "server.log"), "a") as f:
            def warning(msg):
                f.write("2026-12-27 01:00:00,000 WARNING earthd." + msg + "\n")

            warning("cache: cache: evicted 3 least recently used files")
            warning("stackdump: road geotile (1, 2) of anchor 1 not ready after 90 s (process 1)")
            f.flush()
            got = self.found(cap)
            self.assertNotIn(("log", "warning"), got)
            warning("cache: cache: the disk has 1.89 GB free, under its reserve: the cache is cut back to 0.00 GB")
            warning("roads: road geotile (1, 2) of anchor 1: not ready after 90 s (4 in flight, 34 sent)")
            warning("roads: roads tile (3, 4) of anchor 1: not ready after 60 s (2 tiles in flight, 3 sent)")
        got = [e for e in checks.run(cap, only=["log"]) if e["severity"] == "warning"]
        self.assertEqual([e["count"] for e in got], [1, 2])
        self.assertIn("90 s", got[1]["examples"][0]["text"])

    def test_log(self):
        w = self.sound()
        cap = w.done()
        with open(os.path.join(cap.path, "server.log"), "a") as f:
            f.write("Traceback (most recent call last):\n  File \"x.py\", line 3, in y\nKeyError: 7\n"
                    "2026-12-27 01:00:00,000 ERROR earthd: block (1, 2) failed\nTraceback (most recent call last):\n"
                    "  File \"x.py\", line 3, in y\nconcurrent.futures._base.CancelledError\n"
                    "2026-12-27 01:00:01,000 ERROR earthd: no such thing\n2026-12-27 01:00:02,000 INFO earthd: ready\n")
        got = self.found(cap)
        self.assertEqual([e["text"] for e in got[("log", "error")]["examples"]],
                         ["KeyError: 7", "2026-12-27 01:00:01,000 ERROR earthd: no such thing"])
        self.assertEqual(got[("log", "info")]["count"], 1)       # (called off: no error, one entry with its traceback)


class DriveTest(Base):
    """A two-lane road along y = 10 across a flat block, and what is put in its way (its lanes: y = 8.25 and 11.75)."""
    ROAD = {"a": [-60, 10, Z, 3.5], "b": [0, 10, Z, 3.5], "c": [60, 10, Z, 3.5]}

    def drive(self, z=None, holes=None, parts=None, rows=None, nodes=None, near=None, edge=(0, 1, 1, 15.0, 1.0, 3.5), tiles=2,
              edges=("ab", "bc"), lines=(), minor=(), models=(), more=None, **kw):
        w, key = self.world(f"cap{len(os.listdir(self.tmp))}"), centre_key()
        w.anchor(z, holes)
        cx, cy = geotiles.tile_of(LAT, LON)
        for i in range(-tiles, tiles + 1):
            for j in range(-tiles, tiles + 1):
                k = geotiles.key(cx + i, cy + j)
                w.road(k, {n: (b, local(key, *at)) for n, (b, at) in (parts or {}).items()} if k == key else {},
                       rows=rows if k == key else None,
                       listed={"b3dmr": [{**m, "shape": w.file(m["shape"]), "pos": local(key, *m["pos"])} for m in models]} if k == key else None)
                w.road(k, {}, "roads_skin")
        graph = {"nodes": nodes or self.ROAD, "lines": list(lines),
                 "edges": [[a, b, *edge] for a, b in edges] + [[a, b, 0, 1, 1, 5.0, 0.4, 1.75] for a, b in minor]}
        if more:
            more(w)
        w.add({"type": "navgraph", "anchorId": 1, "path": w.file(json.dumps(graph).encode(), "json")})
        return drive.run(w.done(), near=near, **kw)

    def kinds(self, r):
        return {f["check"]: (f["severity"], f["examples"][0]["vehicle"]) for f in r["findings"]}

    def grid(self, fn):
        y, x = np.mgrid[0:N, 0:N] - N / 2.0
        return fn(x, y)

    def test_a_flat_road(self):
        r = self.drive()
        self.assertEqual(r["findings"], [])
        for v in ("car", "truck"):
            self.assertAlmostEqual(r["vehicles"][v]["driven_km"], 0.24, 2)
        self.assertEqual(self.drive(edge=(0, 1, 1, 5.0, 0.2, 3.5))["vehicles"]["truck"],
                         {**drive.ZERO, "not_sent_km": 0.12})
        near = self.drive(near=(LAT, LON, 20.0))["vehicles"]["car"]["driven_km"]
        self.assertTrue(0.05 < near < 0.08, near)

    def test_a_hole_and_what_fills_it(self):
        holes = np.zeros((N, N), bool)
        holes[130:146, 138:144] = True
        r = self.drive(holes=holes)
        self.assertEqual(self.kinds(r), {"hole": ("error", "car, truck")})
        x, _ = scene.Scene(scene.Capture(os.path.join(self.tmp, "cap0"))).world_of(*(r["findings"][0]["examples"][0][k] for k in ("lat", "lon")))
        self.assertTrue(9 < x < 17, x)
        plate = {"road": (sheet(12), (13, 10, Z)), "bld": (sheet(12), (13, 10, Z)), "bldcol": (sheet(2), (13, 40, Z))}
        self.assertIn("hole", self.kinds(self.drive(holes=holes, parts=plate)))         # (all only drawn there)
        self.assertEqual(self.drive(holes=holes, parts={"deck": (sheet(12), (13, 10, Z))})["findings"], [])
        plate = {"deck": (sheet(12), (13, 10, Z)), "deckCol1": (sheet(2), (13, 40, Z))}
        self.assertIn("hole", self.kinds(self.drive(holes=holes, parts=plate)))         # (the deck's own collider has a gap)

    def plates(self, spans, z):
        """A part: a piece of road 10 m wide from x to x of each span, z over the ground (or a function of x)."""
        p = np.array([[x, y, z(x) if callable(z) else z] for a, b in spans for x, y in ((a, -5), (b, -5), (b, 5), (a, 5))], float)
        t = np.array([[4 * k + i for i in tri] for k in range(len(spans)) for tri in ((0, 1, 2), (0, 2, 3))])
        return cdae.encode(p, t, material="asphalt"), (0, 10, Z)

    def versus(self, a, b, **kw):
        """The road faults of two worlds (drive()'s arguments) against each other."""
        caps = []
        for world in (a, b):
            name = f"cap{len(os.listdir(self.tmp))}"
            self.drive(**world)
            caps.append(scene.Capture(os.path.join(self.tmp, name)))
        self.both = [c.path for c in caps]
        return faults.compare(*caps, **kw)

    def said(self, d):
        """{state: {kind: severity}} of what is not the same."""
        return {s: {p["check"]: p["severity"] for p in ps} for s, ps in d["faults"].items() if ps and s != "same"}

    KERB = (box(0.5, 1.0), (20.0, 8.25, Z))

    def test_compare_drives_the_same(self):
        d = self.versus({"parts": {"barrier": self.KERB}}, {"parts": {"barrier": self.KERB}})
        self.assertEqual(self.said(d), {})
        self.assertGreater(d["counts"]["same"]["error"], 0)
        self.assertFalse(faults.failed(d))
        # the same road told the other way round, and in other pieces
        turned = {"parts": {"barrier": self.KERB}, "edges": ("cb", "ba")}
        self.assertEqual(self.said(self.versus({"parts": {"barrier": self.KERB}}, turned)), {})
        self.assertEqual(self.said(self.versus({}, {})), {})

    def test_compare_a_road_told_from_its_other_end(self):
        """A side road, or other names of its nodes, turns a road round: a ledge from the one side is a drop from the other."""
        ledge = {"z": self.grid(lambda x, y: np.where(x > 20, Z + 2.0, Z))}
        gap = {"parts": {"deck": self.plates(((-70, 10), (40, 70)), 10.0)}}
        high = {k: [*v[:2], Z + 10, 3.5] for k, v in self.ROAD.items()}
        pit = {"holes": self.grid(lambda x, y: (x > 10) & (x < 30) & (np.abs(y - 10) < 6))}
        for world, road in ((ledge, self.ROAD), (pit, self.ROAD), (gap, high)):
            there = {**world, "nodes": road}
            d = self.versus(there, {**world, "nodes": {"a": road["c"], "b": road["b"], "c": road["a"]}})
            self.assertEqual(self.said(d), {}, world.keys())
            self.assertGreater(d["counts"]["same"]["error"], 0)
            self.assertEqual(d["vehicles"]["a"], d["vehicles"]["b"])       # (what is driven both ways counts once)
        # cut in two at another place, before a junction: the lead through it is not as long
        nodes = {"w": [-60.1, 10, Z, 3.5], "m": [-20, 10, Z, 3.5], "j": [0, 10, Z, 3.5], "e": [60, 10, Z, 3.5], "s": [0, -50, Z, 3.5]}
        slit = {"holes": self.grid(lambda x, y: (x > 10) & (x < 40) & (np.abs(y - 10) < 6)), "nodes": nodes,
                "parts": {"deck": self.plates(((5, 20), (20.7, 45)), 0.0)}}
        d = self.versus({**slit, "edges": ("js", "je", "wj")}, {**slit, "edges": ("js", "je", "wm", "mj")})
        self.assertEqual(self.said(d), {})

    def test_compare_where_side_roads_come_and_go(self):
        """The two halves of a road can run away from each other in the one graph and be one road in the other."""
        nodes = {"m": [-60, 10, Z, 3.5], "a": [20, 10, Z, 3.5], "z": [60, 10, Z, 3.5], "s": [20, 60, Z, 3.5]}
        split = {"nodes": nodes, "edges": ("am", "az", "as")}
        one = {"nodes": {"m": nodes["m"], "n": nodes["a"], "z": nodes["z"]}, "edges": ("mn", "nz")}
        pit = {"holes": self.grid(lambda x, y: (x > 5) & (x < 35) & (np.abs(y - 10) < 6))}
        wall = {"parts": {"barrier": (box(0.5, 1.0), (30.5, 8.25, Z))}}         # (where a lead ends)
        for world, kind in ((pit, "hole"), (wall, "blocked")):
            self.assertEqual(self.said(self.versus(split, {**one, **world})), {"new": {kind: "error"}})
            d = self.versus({**one, **wall}, {**split, **wall})
            self.assertEqual((self.said(d), d["counts"]["same"]["error"] > 0), ({}, True))
        # a side road at the mouth of a tunnel that was not built: a lane begins inside it
        ends = {"a": [-60, 10, Z, 3.5], "p": [-34, 10, Z, 3.5], "q": [34, 10, Z, 3.5], "c": [60, 10, Z, 3.5], "s": [-34, -50, Z, 3.5]}
        bored = {"nodes": ends, "lines": [[-34.0, 10.0, 34.0, 10.0, 1.0, 15.0]]}
        self.assertEqual(self.said(self.versus({**bored, "edges": ("ap", "qc")}, {**bored, "edges": ("ap", "qc", "sp")})), {})

    def test_compare_roads_over_each_other(self):
        """Two decks, a street over a tunnel, a ramp whose deck is not there: which road a fault is on, whichever way it runs."""
        def decks(up, low):
            return {"nodes": {up[0]: [-70, 10, Z + 10, 3.5], up[1]: [70, 10, Z + 10, 3.5],
                              low[0]: [-70, 10, Z, 3.5], low[1]: [70, 10, Z, 3.5]}, "edges": ("ab", "dc"),
                    "parts": {"deck": self.plates(((-80, 20),), 10.0), "deck2": self.plates(((20, 80),), 12.0)}}
        d = self.versus(decks("ab", "dc"), decks("ba", "cd"), vehicles=("car",))
        self.assertEqual((self.said(d), d["counts"]["same"]["error"]), ({}, 1))

        def ramp(foot, top):
            return {"nodes": {foot: [-70, 10, Z, 3.5], "b": [0, 10, Z + 5, 3.5], top: [70, 10, Z + 10, 3.5]},
                    "parts": {"barrier": (box(0.5, 1.2), (45, 8.25, Z))}}
        for pair in ((ramp("c", "a"), ramp("a", "c")), (ramp("a", "c"), ramp("c", "a"))):
            self.assertEqual(self.said(self.versus(*pair, vehicles=("car",))), {})

        def street(over, floors):
            ends = {"a": [-60, 10, Z, 3.5], "p": [-34, 10, Z, 3.5], "q": [34, 10, Z, 3.5], "c": [60, 10, Z, 3.5],
                    "u": [-60, 10, Z + 9, 3.5], "v": [60, 10, Z + 9, 3.5]}
            return {"nodes": ends, "edges": ("ap", "qc", "uv"), "holes": self.grid(lambda x, y: (np.abs(x) <= 32) & (np.abs(y - 10) < 8)),
                    "lines": [[-34.0, 10.0, 0.0, 10.0, 1.0, 15.0], [0.0, 10.0, 34.0, 10.0, 1.0, 15.0]],
                    "parts": {"tunnel": self.plates(floors, 0.0), "deck": self.plates(over, 9.0)}}
        gap, whole, open_street = ((-32, -10), (10, 32)), ((-70, 70),), ((-70, -6), (6, 70))
        self.assertEqual(self.said(self.versus(street(whole, gap), street(open_street, gap))), {"new": {"hole": "error"}})
        self.assertEqual(self.said(self.versus(street(open_street, ((-32, 32),)), street(open_street, gap))), {"new": {"hole": "error"}})

    def test_compare_a_new_fault_beside_an_old_one(self):
        """`drive` makes one place of what is near together: a bank by an old kerb must not go for the kerb."""
        old = {"barrier": self.KERB}
        for new, state, what in (((box(0.5, 2.4), (26.0, 8.25, Z)), "worse", "blocked"),        # higher, on the same lane
                                 ((box(0.5, 1.0), (32.0, 8.25, Z)), "new", "blocked"),          # as high, further on
                                 ((box(0.5, 1.0), (20.0, 11.75, Z)), "new", "blocked")):        # as high, on the other lane
            d = self.versus({"parts": old}, {"parts": {**old, "barrier2": new}})
            self.assertEqual(self.said(d).get(state, {}).get(what), "error", (new[1], self.said(d)))
            self.assertNotIn("fixed", self.said(d))
            self.assertTrue(faults.failed(d))
            back = self.versus({"parts": {**old, "barrier2": new}}, {"parts": old})
            self.assertEqual(self.said(back).get({"new": "fixed", "worse": "better"}[state], {}).get(what), "error")
            self.assertFalse(faults.failed(back))
        # something else in the way, lower than what was there: new too
        d = self.versus({"parts": {"barrier": (box(0.5, 2.4), (20.0, 8.25, Z))}},
                        {"parts": {"barrier": (box(0.5, 2.4), (20.0, 8.25, Z)), "bld": (box(0.5, 1.0), (24.0, 8.25, Z))}})
        self.assertEqual(self.said(d)["new"]["blocked"], "error")
        # the lanes of a narrow road are nearer together than LANE_M
        narrow = {"edge": (0, 1, 1, 15.0, 1.0, 1.9)}
        one, two = (box(0.3, 1.0), (20.0, 8.7, Z)), (box(0.3, 1.0), (20.0, 11.3, Z))
        d = self.versus({**narrow, "parts": {"barrier": one}}, {**narrow, "parts": {"barrier": one, "barrier2": two}})
        self.assertEqual(self.said(d), {"new": {"blocked": "error"}})
        # a higher one on the minor road that goes on from there does not make it a warning
        minor = {"edges": ("ab",), "minor": ()}
        nodes = {**self.ROAD, "b": [0, 10, Z, 3.5]}
        walls = {"barrier": (box(0.5, 1.0), (-1.0, 8.25, Z)), "barrier2": (box(0.5, 1.2), (1.0, 8.25, Z))}
        d = self.versus({"nodes": nodes, **minor, "minor": ("bc",)}, {"nodes": nodes, **minor, "minor": ("bc",), "parts": walls}, vehicles=("car",))
        self.assertTrue(faults.failed(d), self.said(d))
        # a short hole near a long one, and a wall just before it
        def pit(*spans):
            return self.grid(lambda x, y: np.any([(x > a) & (x < b) for a, b in spans], axis=0) & (np.abs(y - 10) < 6))
        d = self.versus({"holes": pit((10, 40))}, {"holes": pit((10, 40), (4, 7))})
        self.assertEqual(self.said(d), {"new": {"hole": "error"}})
        d = self.versus({"holes": pit((20, 30))}, {"holes": pit((20, 30)), "parts": {"barrier": (box(0.1, 1.0), (20.6, 8.25, Z))}})
        self.assertEqual(self.said(d)["new"]["blocked"], "error")
        # one that begins on a minor road and goes on over the major one
        roads = {"nodes": {"c": [-60, 10, Z, 3.5], "b": [0, 10, Z, 3.5], "a": [60, 10, Z, 3.5], "s": [0, 60, Z, 3.5]},
                 "edges": ("bc",), "minor": ("ab", "bs")}
        d = self.versus(roads, {**roads, "holes": pit((-20, 20))}, vehicles=("car",))
        self.assertTrue(faults.failed(d), self.said(d))
        # and another kind: a hole by the kerb
        holes = self.grid(lambda x, y: (np.abs(x - 27) < 2) & (np.abs(y - 8) < 5))
        d = self.versus({"parts": old}, {"parts": old, "holes": holes})
        self.assertEqual(self.said(d)["new"]["hole"], "error")
        self.assertIn("blocked 1", d["faults"]["new"][0]["a_has"])

    def test_compare_sizes(self):
        def hole(length):
            return {"holes": self.grid(lambda x, y: (x > 10) & (x < 10 + length) & (np.abs(y - 10) < 6))}
        worse = self.versus(hole(5), hole(20))
        p = worse["faults"]["worse"][0]
        self.assertEqual((p["check"], p["severity"]), ("hole", "error"))
        self.assertTrue(p["missing_m_a"] < 8 < 18 < p["missing_m_b"] < 23, p)
        self.assertEqual(self.said(self.versus(hole(20), hole(5))), {"better": {"hole": "error"}})
        self.assertEqual(self.said(self.versus(hole(20), hole(20.9))), {})
        self.assertEqual(self.said(self.versus(hole(20), {})), {"fixed": {"hole": "error"}})

        # one that begins in the old one and goes on far past it
        def pit(a, b):
            return {"holes": self.grid(lambda x, y: (x > a) & (x < b) & (np.abs(y - 10) < 6))}
        self.assertEqual(self.said(self.versus(pit(-20, 20), pit(0, 55))), {"worse": {"hole": "error"}})
        self.assertEqual(self.said(self.versus(pit(10, 30), pit(20, 30))), {"better": {"hole": "error"}})

        def bridge(b):                                  # (the fall is as deep, the gap is not as long)
            return {"nodes": {k: [*v[:2], Z + 10, 3.5] for k, v in self.ROAD.items()}, "parts": {"deck": self.plates(((-70, 10), (b, 70)), 10.0)}}
        p = self.versus(bridge(13), bridge(40))["faults"]["worse"][0]
        self.assertEqual((p["check"], p["severity"], p["missing_m_a"], p["missing_m_b"]), ("drop", "error", 3.0, 30.0))

        def under_one_wheel(b):
            return {"holes": self.grid(lambda x, y: (x > 10) & (x < b) & (y > 2) & (y < 8.3))}
        p = self.versus(under_one_wheel(13), under_one_wheel(40))["faults"]["worse"][0]
        self.assertTrue(p["check"] == "hole" and p["missing_m_a"] < 4 and p["missing_m_b"] > 25, p)

        # a road that is only drawn, for longer
        dip, drawn = self.grid(lambda x, y: Z - np.interp(np.abs(x - 20), [0, 26], [3.2, 0])), self.plates(((-70, 70),), 0.02)
        p = self.versus({"z": dip, "parts": {"road": drawn, "deck": self.plates(((14, 70),), 0.0)}},
                        {"z": dip, "parts": {"road": drawn}})["faults"]["worse"][0]
        self.assertTrue(p["check"] == "hole" and p["missing_m_a"] < 15 and p["missing_m_b"] > 30, p)

        def roof(z):                                    # (the lower it is the worse)
            return {"parts": {"deck": self.plates(((10, 20),), z)}, "vehicles": ("truck",)}
        self.assertEqual(self.said(self.versus(roof(3.6), roof(3.0), vehicles=("truck",)))["worse"]["low"], "warning")
        self.assertEqual(self.said(self.versus(roof(3.0), roof(3.6), vehicles=("truck",)))["better"]["low"], "warning")

    def test_compare_says_what_was_not_driven(self):
        """A fault where the other capture did not drive is neither new nor fixed."""
        far = {"parts": {"barrier": self.KERB}, "tiles": 0}
        cut = self.grid(lambda x, y: (x > 40) & (x < 50))

        def west(w):
            cx, cy = geotiles.tile_of(LAT, LON)
            for kind in ("roads_tile", "roads_skin"):
                w.road(geotiles.key(cx - 1, cy), {}, kind)
        d = self.versus({"tiles": -1, "more": west}, far)
        self.assertGreater(d["vehicles"]["a"]["car"]["driven_km"], 0)
        self.assertEqual(self.said(d), {"only_b": {"blocked": "error"}})
        self.assertIn("not judged there", d["faults"]["only_b"][0]["why"])
        self.assertFalse(d["counts"]["new"]["error"])
        # at the edge of a tile, and a hole that goes on over it
        cx, cy = geotiles.tile_of(LAT, LON)
        edge = next(x for x in np.arange(-60, 60, 0.25) if geotiles.tile_of(LAT, LON + x / 85394.0)[0] >= cx)

        def east(w):
            for i in range(0, 3):
                for j in range(-2, 3):
                    for kind in ("roads_tile", "roads_skin"):
                        w.road(geotiles.key(cx + i, cy + j), {}, kind)
        part = {"tiles": -1, "more": east}
        wall = {"z": self.grid(lambda x, y: np.where(np.abs(x - edge + 1) < 0.6, Z + 1.2, Z))}
        self.assertEqual({s: ps.get("blocked") for s, ps in self.said(self.versus(wall, {**wall, **part})).items()}, {"only_a": "error"})
        self.assertFalse(faults.failed(self.versus({**wall, **part}, wall)))
        pit = {"holes": self.grid(lambda x, y: (np.abs(x - edge) < 15) & (np.abs(y - 10) < 6))}
        for pair in (({**pit, **part}, pit), (pit, {**pit, **part})):       # (the same, or not to be told)
            self.assertLessEqual(set(self.said(self.versus(*pair))), {"only_a", "only_b"})
        # (and of a road that a does not have, nothing is said of how much of it was missing)
        high = {k: [*v[:2], Z + 10, 3.5] for k, v in self.ROAD.items()}
        d = self.versus({"nodes": high, "edges": ("bc",), "parts": {"deck": self.plates(((-80, 80),), 10.0)}},
                        {"nodes": high, "parts": {"deck": self.plates(((-80, -50), (-30, 80)), 10.0)}})
        p = next(p for p in d["faults"]["new"] if p["check"] == "drop")
        self.assertEqual((p["missing_m_b"], "missing_m_a" in p), (20.0, False))
        # a road that only became fit for the truck
        low = {"parts": {"deck": self.plates(((30, 40),), 2.0)}}
        d = self.versus({"edges": ("ab",), "minor": ("bc",)}, low)
        self.assertEqual(self.said(d)["new"]["blocked"], "error")
        self.assertIn("truck", next(p for p in d["faults"]["new"] if p["check"] == "blocked")["vehicle"])
        # a tunnel that was not built is no floor that was missing
        ends = {"a": [-60, 10, Z, 3.5], "p": [-34, 10, Z, 3.5], "q": [34, 10, Z, 3.5], "c": [60, 10, Z, 3.5]}
        caps = []
        for make in (lambda: self.drive(nodes=ends, edges=("ap", "qc"), lines=[[-34.0, 10.0, 34.0, 10.0, 1.0, 15.0]]),
                     lambda: self.tunnel((-32, -10), (10, 32))):
            caps.append(os.path.join(self.tmp, f"cap{len(os.listdir(self.tmp))}"))
            make()
        d = faults.compare(*map(scene.Capture, caps))
        self.assertEqual((self.said(d), d["faults"]["only_b"][0]["why"]), ({"only_b": {"hole": "error"}}, "the tunnel was not built there"))
        # under a floor that is missing there nothing is fixed; and that it is missing is new
        wall = {"barrier": (box(0.5, 1.0), (45.0, 8.25, Z))}
        d = self.versus({"parts": wall}, {"parts": wall, "holes": self.grid(lambda x, y: (x > 30) & (x < 58))})
        self.assertEqual(self.said(d)["new"]["hole"], "error")
        self.assertNotIn("fixed", self.said(d))
        # a road that was not there: its faults are new
        d = self.versus({"edges": ("ab",), "holes": cut}, {"holes": cut})
        self.assertEqual(self.said(d), {"new": {"hole": "error"}})
        self.assertIn("no road", d["faults"]["new"][0]["why"])

    def test_compare_drives_command(self):
        self.versus({}, {"parts": {"barrier": self.KERB}})
        a, b = self.both
        for args, code in (((a, b), 0), ((a, b, "--drive"), 1), ((b, a, "--drive"), 0), ((a, b, "--drive", "--near", f"{LAT},{LON},10"), 0),
                           ((a, b, "--drive", "--vehicle", "car"), 1)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(worldlab_main().main(["compare", *args]), code, args)
            self.assertEqual("road faults" in out.getvalue(), "--drive" in args)
            with contextlib.redirect_stdout(out := io.StringIO()):
                worldlab_main().main(["compare", *args, "--json"])
            self.assertEqual("drive" in json.loads(out.getvalue()), "--drive" in args)
        with self.assertRaises(SystemExit):
            worldlab_main().main(["compare", a, b, "--vehicle", "car"])

    def test_a_floor_that_goes_on_higher_up(self):
        """No floor for 50 m and a plate over the gap, from its edge on: the ledge and the fall at its end are both told."""
        holes = np.zeros((N, N), bool)
        holes[130:146, 108:158] = True
        for high in (0.4, 0.5, 1.2, 2.4):
            f = self.drive(holes=holes, parts={"deck": self.plates(((-20, 30),), high)}, vehicles=("car",))["findings"]
            got = {x["check"]: [e.get("height_m") or e.get("drop_m") for e in x["examples"]] for x in f if x["severity"] == "error"}
            self.assertEqual(got, {"drop": [high], "blocked": [high]})

    def test_nothing_to_judge(self):
        r = self.drive(edge=(0, 1, 1, 5.0, 0.2, 3.5), vehicles=("truck",))
        self.assertIn("NOTHING WAS JUDGED", drive.text(r))
        self.assertNotIn("NOTHING WAS JUDGED", drive.text(self.drive()))
        cap = os.path.join(self.tmp, "cap0")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual([worldlab_main().main(["drive", cap, "--vehicle", v]) for v in ("truck", "car")], [1, 0])

    def test_a_fall_is_told_once(self):
        """Off a broken bridge 10 m up: not what stands on the ground below; and it goes on where the bridge does."""
        high = {n: [x, y, Z + 10, w] for n, (x, y, _, w) in self.ROAD.items()}
        below, on = {"barrier": (box(0.5, 1.0), (10, 8.25, Z))}, {"barrier": (box(0.5, 1.0), (40, 8.25, Z + 10))}
        gap = {"deck": self.plates(((-70, 0), (20, 70)), 10.0)}
        f = self.drive(parts={**gap, **below}, nodes=high)["findings"]
        self.assertEqual([(x["check"], x["severity"], x["count"]) for x in f], [("drop", "error", 1)])
        self.assertEqual(self.kinds(self.drive(parts={**gap, **on}, nodes=high)),
                         {"drop": ("error", "car, truck"), "blocked": ("error", "car, truck")})
        f = self.drive(parts=below, nodes=high)["findings"]             # no bridge at all: the ground is not the road
        self.assertEqual([x["check"] for x in f], ["graph"])
        self.assertAlmostEqual(f[0]["examples"][0]["surface_minus_graph_m"], -10.0, 1)

    def test_back_on_the_road(self):
        """A wheel that got off the road, over a ledge or up a wall, does not stay off it."""
        for h, x in ((0.6, 70), (2.5, 70)):             # a ledge at a bridge's start; then a gap in it
            up = {"a": [-60, 10, Z, 3.5], "b": [-40, 10, Z + h, 3.5], "c": [x, 10, Z + h, 3.5]}
            f = self.drive(parts={"deck": self.plates(((-40, 10), (20, 75)), h)}, nodes=up)["findings"]
            at = {x["check"]: x["count"] for x in f if x["severity"] == "error"}
            self.assertEqual(at.get("blocked", 0) + at.get("drop", 0), 2, (h, at))
            self.assertAlmostEqual(max(e["drop_m"] for x in f if x["check"] == "drop" for e in x["examples"]), h, 1)
        bank = self.grid(lambda x, y: Z + np.clip(np.minimum(x - 10, 5.0), 0, None) * (x < 30))
        r = self.drive(bank, parts={"deck": self.plates(((8, 32),), 0.0)})          # (the road goes on under it)
        self.assertNotIn("drop", self.kinds(r))
        self.assertEqual(self.kinds(r)["blocked"][0], "error")

    def test_a_bridge_that_is_not_all_there(self):
        high = {n: [x, y, Z + 10, w] for n, (x, y, _, w) in self.ROAD.items()}
        for span in ((-70, 0), (0, 70)):                # its end or its beginning, whichever way the lane runs
            f = self.drive(parts={"deck": self.plates((span,), 10.0)}, nodes=high)["findings"]
            self.assertEqual((f[0]["check"], f[0]["severity"], f[0]["examples"][0]["drop_m"]), ("drop", "error", 10.0), span)
        p = np.array([[-70, -2.4, 10], [70, -2.4, 10], [70, 5, 10], [-70, 5, 10]], float)       # one wheel over its side
        side = {"deck": (cdae.encode(p, np.array([[0, 1, 2], [0, 2, 3]]), material="asphalt"), (0, 10, Z)),
                "barrier": (box(1.0, 1.0), (40, 8.4, Z + 10))}
        r = self.drive(parts=side, nodes=high)
        self.assertEqual(self.kinds(r)["drop"][0], "error")
        self.assertIn("blocked", {**self.kinds(r), **{k: 1 for f in r["findings"] for e in f["examples"] for k in e.get("also", "").split(", ")}})
        dip = self.grid(lambda x, y: Z - np.interp(np.abs(x - 30), [0, 26], [3.2, 0]))        # drawn, not solid; gentle sides
        self.assertEqual(self.kinds(self.drive(dip, parts={"road": self.plates(((-70, 70),), 0.02)}))["hole"], ("error", "car, truck"))
        self.assertNotIn("hole", self.kinds(self.drive(dip, parts={"road": self.plates(((-70, 70),), 0.02), "deck": self.plates(((0, 60),), 0.0)})))

    def test_places(self):
        """What is on a street is not told under what is on a service road beside it, nor a bridge's under its underpass."""
        holes = np.zeros((N, N), bool)
        holes[146:152, 144:152] = True
        r = self.drive(holes=holes, parts={"barrier": (box(0.5, 1.0), (20, 8.25, Z))}, minor=("st",),
                       nodes={**self.ROAD, "s": [-60, 21, Z, 1.75], "t": [60, 21, Z, 1.75]})
        self.assertEqual(self.kinds(r), {"blocked": ("error", "car, truck")})
        self.assertIn("hole", r["findings"][0]["examples"][0]["also"])
        self.assertLess(r["findings"][0]["examples"][0]["samples"], 20)         # (of the lanes, not points of the thing)
        holes = np.zeros((N, N), bool)
        holes[132:144, 140:146] = True
        r = self.drive(holes=holes, parts={"deck": self.plates(((-70, 10), (20, 70)), 10.0)}, edges=("ab", "bc", "de"), nodes={
            **{n: [x, y, Z + 10, w] for n, (x, y, _, w) in self.ROAD.items()}, "d": [15, -60, Z, 3.5], "e": [15, 60, Z, 3.5]})
        self.assertEqual({k: v[0] for k, v in self.kinds(r).items()}, {"hole": "error", "drop": "error"})

    def test_what_is_solid_of_what_is_placed(self):
        model = {"shape": box(2, 3), "pos": (20, 8.25, Z)}
        self.assertEqual(self.kinds(self.drive(models=[model])), {"blocked": ("error", "car, truck")})
        self.assertEqual(self.drive(models=[{**model, "col": False}])["findings"], [])

        def items(kind, group, *row, stride=8):
            return lambda w: w.add({"type": kind, "anchorId": 1, "key": centre_key(), "slots": {}, "path": w.file(json.dumps(
                {"groups": [group], "stride": stride, "flat": [0, *row]}).encode(), "json")})
        for group, solid in (("poplar", True), ("leafoff_n", True), ("rock", True), ("shrub", False), ("tuft", False)):
            r = self.drive(more=items("veg_tile", group, *local(centre_key(), 20, 8.25, Z), 0, 1, 8, 0.5))
            self.assertEqual(self.kinds(r), {"item": ("warning", "car, truck")} if solid else {}, group)
        lua = (LUA / "trees.lua").read_text(encoding="utf-8")
        said = lua[lua.index("M.NO_COLLIDE = {"):]
        self.assertEqual(set(re.findall(r"(\w+) = true", said[:said.index("}")])), drive.NO_COLLIDE)

    def tunnel(self, *floors, road=((-32, 32),), roof=None, **kw):
        """The road through a hill 12 m high from x = -30 to 30, its tunnel's floor from x to x of `floors`."""
        hill = self.grid(lambda x, y: Z + 12.0 * ((x >= -30) & (x <= 30)))
        holes = np.zeros((N, N), bool)
        for i in (N // 2 - 31, N // 2 + 30):                # (the squares of the hill's two faces: the portals)
            holes[130:146, i] = True
        ends = {"a": [-60, 10, Z, 3.5], "p": [-34, 10, Z, 3.5], "q": [34, 10, Z, 3.5], "c": [60, 10, Z, 3.5]}
        parts = {"tunnel": self.plates(floors, 0.0), "road": self.plates(road, 0.02)}
        if roof is not None:
            parts["deck"] = self.plates(((-5, 5),), roof)
        return self.drive(hill, holes, parts, nodes=ends, edges=("ap", "qc"),
                          lines=[[-34.0, 10.0, 0.0, 10.0, 1.0, 15.0], [0.0, 10.0, 34.0, 10.0, 1.0, 15.0]], **kw)

    def test_a_tunnel(self):
        r = self.tunnel((-32, 32))
        self.assertEqual(r["findings"], [])
        self.assertAlmostEqual(r["vehicles"]["car"]["tunnel_km"], 2 * 0.068, 2)             # (both lanes of the road that leads in)
        r = self.tunnel((-32, -10), (10, 32))               # 20 m of its floor gone, the drawn road still there
        self.assertEqual(self.kinds(r), {"hole": ("error", "car, truck")})
        self.assertAlmostEqual(r["vehicles"]["car"]["tunnel_without_floor_km"], 2 * 0.020, 2)
        self.assertEqual(self.kinds(self.tunnel((-32, 0), (1, 32))), {"hole": ("error", "car, truck")})        # a slot of 1 m
        self.assertEqual(self.tunnel((-32, 0), (0.3, 32))["findings"], [])                  # (a wheel rolls over this one)
        r = self.tunnel((-34, -33), near=(LAT, LON, 25.0))          # no floor, and the lane begins in it
        self.assertEqual(self.kinds(r), {"hole": ("error", "car, truck")})
        self.assertAlmostEqual(r["vehicles"]["car"]["tunnel_without_floor_km"], 0.09, 2)
        hill = self.grid(lambda x, y: Z + np.clip(20.0 - 0.5 * np.abs(x), 0, 12))       # not built: the way is over the hill
        ends = {"a": [-60, 10, Z, 3.5], "p": [-34, 10, Z + 3, 3.5], "q": [34, 10, Z + 3, 3.5], "c": [60, 10, Z, 3.5]}
        v = self.drive(hill, nodes=ends, edges=("ap", "qc"), lines=[[-34.0, 10.0, 34.0, 10.0, 1.0, 15.0]])["vehicles"]["car"]
        self.assertEqual((v["tunnel_km"], v["tunnel_without_floor_km"]), (0.0, 0.14))

    def test_nothing_but_the_ends_of_a_tunnel_not_built(self):
        """The hill in its place, with a sidewalk and a post on it, is no road of the tunnel's."""
        hill = self.grid(lambda x, y: Z + np.clip(20.0 - 0.5 * np.abs(x), 0, 12))
        ends = {"a": [-60, 10, Z, 3.5], "p": [-34, 10, Z + 3, 3.5], "q": [34, 10, Z + 3, 3.5], "c": [60, 10, Z, 3.5]}
        parts = {"walkcol": self.plates(((-3, 0), (6, 9)), 12.1), "barrier": (box(0.4, 1.0), (2, 10, Z + 12))}
        r = self.drive(hill, nodes=ends, edges=("ap", "qc"), lines=[[-34.0, 10.0, 34.0, 10.0, 1.0, 15.0]], parts=parts)
        self.assertEqual(r["vehicles"]["car"]["tunnel_km"], 0.0)
        at = [abs(e["lon"] - LON) * 85394 for f in r["findings"] for e in f["examples"]]
        self.assertGreater(min(at), 30.0, r["findings"])            # (the hill's feet, where the road runs into it)

    def test_a_tunnels_open_ramp(self):
        """Bare ground that runs level onto a tunnel's floor is judged, however long; the tunnel's lane has no graph height."""
        ledge = self.grid(lambda x, y: Z + 0.6 * (np.abs(x + 12) < 2))
        ends = {"a": [-60, 10, Z, 3.5], "p": [-34, 10, Z, 3.5], "q": [34, 10, Z, 3.5], "c": [60, 10, Z, 3.5]}
        r = self.drive(ledge, nodes=ends, edges=("ap", "qc"), lines=[[-34.0, 10.0, 34.0, 10.0, 1.0, 15.0]],
                       parts={"tunnel": self.plates(((0, 70),), 0.05)})
        self.assertIn("step", self.kinds(r))
        r = self.drive(ledge, nodes=ends, edges=("ap", "qc"), lines=[[-34.0, 10.0, 34.0, 10.0, 1.0, 15.0]])         # (no floor at all)
        self.assertEqual(r["findings"], [])

    def test_a_portal_under_a_hill(self):
        """The graph's node at a tunnel's mouth has the height of the hill 9 m over the road, the portal's roof is near it.
        The car goes in on the road, through the tunnel on its floor, and out; only the node's height is told."""
        hill = self.grid(lambda x, y: Z + 9.0 * (np.abs(x) < 30))
        ends = {"a": [-60, 10, Z, 3.5], "p": [-34, 10, Z + 8.6, 3.5], "q": [34, 10, Z + 8.6, 3.5], "c": [60, 10, Z, 3.5]}
        bore = {"nodes": ends, "edges": ("ap", "qc"), "lines": [[-34.0, 10.0, 34.0, 10.0, 1.0, 15.0]]}
        floor, roof = {"deck": self.plates(((-34, 34),), 0.05)}, {"tunnel": self.plates(((-36, 36),), 7.0)}
        r = self.drive(hill, parts={**floor, **roof}, **bore)
        self.assertEqual({k: v[0] for k, v in self.kinds(r).items()}, {"graph": "warning"}, r["findings"])
        self.assertEqual((r["vehicles"]["car"]["tunnel_km"], r["vehicles"]["car"]["tunnel_without_floor_km"]), (0.14, 0.0))
        # begun at the very portal: on the road too
        near = self.drive(hill, parts={**floor, **roof}, near=(LAT, LON - 34 / 85280, 14.0), **bore)
        self.assertEqual(set(self.kinds(near)) - {"graph"}, set(), near["findings"])
        # a floor that is not there is found missing, the hill over it is none
        gap = {"deck": self.plates(((-34, -10), (10, 34)), 0.05)}
        r = self.drive(hill, holes=self.grid(lambda x, y: np.abs(x) < 12), parts={**gap, **roof}, **bore)
        self.assertIn("hole", self.kinds(r))

    def test_bore_floor(self):
        def floor(faces, graph=(), n=40, outside=0.0):
            road = [[(outside, 0, True)]] * 10
            bore, told = np.r_[[False] * 10, [True] * n, [False] * 10], np.full(n + 20, np.nan)
            told[9:9 + len(graph)] = graph
            return drive.bore_floor(bore, np.ones(n + 20, bool), road + faces + road, {1, 2}, {2}, told).tolist()[10:-10]
        lined = [(9.0, 0, True), (6.5, 1, True), (6.0, 1, False), (0.0, 2, True), (-1.0, 2, False)]
        self.assertEqual(floor([lined] * 40), [0.0] * 40)
        gap = floor([lined] * 10 + [[(9.0, 0, True)]] * 4 + [lined] * 26)
        self.assertEqual((gap[9], np.isnan(gap[10:14]).all(), gap[14]), (0.0, True, 0.0))
        deeper = [(-3.0, 1, True), (-3.5, 1, False), (-9.0, 2, True)]           # (a wide one crosses under it, the hill's height outside)
        self.assertEqual(floor([lined] * 9 + [lined + deeper] * 22 + [lined] * 9, [9.0]), [0.0] * 40)
        crossing = [*lined, (-6.0, 1, True), (-12.0, 2, True)]
        self.assertEqual(floor([lined] * 15 + [crossing] * 10 + [lined] * 15), [0.0] * 40)
        two = [(12.5, 1, False), (6.0, 2, True), (5.5, 2, False), (0.0, 2, True)]
        self.assertEqual(floor([two] * 40), [0.0] * 40)
        self.assertEqual(floor([two] * 40, [6.2], outside=6.0), [6.0] * 40)     # (the road outside is at the upper deck)
        under = [*lined, (-3.0, 1, True), (-3.5, 1, False), (-8.0, 1, True)]        # (a tunnel close under it, its deck not under us)
        self.assertEqual(floor([under] * 8 + [[f for f in under if f[1] != 1 or f[0] < 0]] * 4 + [under] * 28)[20:], [0.0] * 20)
        roof = [(5.0, 1, True), (4.5, 1, False), (2.0, 1, True), (1.5, 1, False), (0.0, 2, True), (-1.0, 2, False)]
        self.assertEqual(floor([roof] * 30 + [lined] * 10), [0.0] * 40)         # (a crossing one's roof between floor and roof)
        bare = [(6.5, 1, True), (6.0, 1, False), (0.0, 1, True), (-0.5, 1, False)]
        self.assertEqual(floor([bare] * 40), [0.0] * 40)                # (no deck: the lining's own floor)
        self.assertEqual(floor([bare] * 15 + [bare + deeper] * 10 + [bare] * 15), [0.0] * 40)          # (nor where one crosses)
        self.assertTrue(np.isnan(floor([[]] * 100 + [lined] * 40 + [[]] * 100, n=240)).all())          # (only one that crosses)
        split = [[f for f in two if k not in range(14, 26) or f[0] != 0.0] for k in range(40)]          # (its lower deck has a gap)
        self.assertEqual([h for h in floor(split, [0.1]) if h == h], [0.0] * 28)
        self.assertTrue(np.isnan(floor([[(9.0, 0, True)]] * 40)).all())         # (only the hill)

    def test_a_long_open_ramp(self):
        """High over the tunnel's floor, but down to it: judged like any road. Not so the hill beside no ramp."""
        slope = self.grid(lambda x, y: Z + np.interp(x, [-80, 0], [9, 0]))
        ledge = slope + self.grid(lambda x, y: 0.6 * (np.abs(x + 60) < 2))
        way = {"nodes": {"a": [-100, 10, Z + 9, 3.5], "p": [-80, 10, Z + 9, 3.5], "q": [60, 10, Z, 3.5], "c": [90, 10, Z, 3.5]},
               "edges": ("ap", "qc"), "lines": [[-80.0, 10.0, 60.0, 10.0, 1.0, 15.0]],
               "parts": {"deck": self.plates(((0, 60),), 0.05), "tunnel": self.plates(((0, 60),), 7.0)}}
        r = self.drive(slope, **way)
        self.assertEqual((r["findings"], r["vehicles"]["car"]["tunnel_without_floor_km"]), ([], 0.0))
        self.assertIn("step", self.kinds(self.drive(ledge, **way)))

    def test_what_crosses_a_tunnel_is_not_its_floor(self):
        hill = self.grid(lambda x, y: Z + 9.0 * (np.abs(x) < 20))

        def bore(node, **more):
            ends = {"a": [-60, 10, Z, 3.5], "p": [-22, 10, Z + node, 3.5], "q": [22, 10, Z + node, 3.5], "c": [60, 10, Z, 3.5]}
            return self.drive(more.pop("ground", hill), nodes=ends, edges=("ap", "qc"), lines=[[-22.0, 10.0, 22.0, 10.0, 1.0, 15.0]], **more)
        # a wide tunnel under it, with the hill's height at the nodes, and where only its middle is looked at
        under = {"deck": self.plates(((-24, 24),), 0.05), "deckCol2": self.plates(((-17, 17),), -6.5),
                 "tunnel": self.plates(((-24, 24),), 6.5), "tunnel2": self.plates(((-18, 18),), -1.0)}
        self.assertEqual(set(self.kinds(bore(8.6, parts=under))), {"graph"})
        self.assertEqual(bore(0.0, parts=under, near=(LAT, LON, 17.0))["findings"], [])
        # a gap in its own deck there is a fall onto the other one, though that is as long as what is looked at
        gap = {**under, "deck": self.plates(((-24, -2), (2, 24)), 0.05)}
        self.assertIn("drop", self.kinds(bore(0.0, parts=gap, holes=self.grid(lambda x, y: np.abs(x) < 24), near=(LAT, LON, 17.0))))
        # an underpass on the ground under a bridge with two decks
        over = {"deck": self.plates(((-12, 12),), 6.0), "deckCol2": self.plates(((-12, 12),), 12.0)}
        self.assertEqual(bore(0.0, parts=over, ground=self.grid(lambda x, y: Z + 0.0 * x))["findings"], [])

    def test_a_road_drawn_high_over_a_tunnels_mouth(self):
        """Its nodes are right and it has nothing solid: a fault, not a wrong height of the graph."""
        nodes = {"a": [-60, 10, Z, 3.5], "p": [-34, 10, Z, 3.5], "q": [34, 10, Z + 3.5, 3.5], "c": [60, 10, Z + 3.5, 3.5]}
        r = self.drive(nodes=nodes, edges=("ap", "qc"), lines=[[-34.0, 10.0, 34.0, 10.0, 1.0, 15.0]],
                       parts={"deck": self.plates(((-34, 34),), 0.05), "tunnel": self.plates(((-34, 34),), 6.5), "road": self.plates(((34, 62),), 3.5)})
        self.assertIn("hole", self.kinds(r))

    def test_the_far_side_of_a_gap_on_a_slope(self):
        """It is higher as the road is, not a deck that begins in the air: one fall, not two."""
        nodes = {"a": [-60, 10, Z + 8.0, 3.5], "b": [0, 10, Z + 12.8, 3.5], "c": [60, 10, Z + 17.6, 3.5]}
        r = self.drive(nodes=nodes, parts={"deck": self.plates(((-65, -20), (22, 65)), lambda x: 12.8 + 0.08 * x)})
        self.assertEqual([len(f["examples"]) for f in r["findings"] if f["check"] == "drop"], [1], r["findings"])

    def test_the_road_goes_on_at_another_height(self):
        """The tunnel's floor ends 11 m under the bridge that takes over: told as such, not as the few steps down to the ground."""
        nodes = {"a": [-60, 10, Z, 3.5], "p": [-34, 10, Z, 3.5], "q": [34, 10, Z + 11, 3.5], "c": [90, 10, Z + 11, 3.5]}
        r = self.drive(self.grid(lambda x, y: Z - 2.0 * (x > 36)), nodes=nodes, edges=("ap", "qc"), lines=[[-34.0, 10.0, 34.0, 10.0, 1.0, 15.0]],
                       parts={"deck": self.plates(((-36, 36),), 0.05), "deckCol2": self.plates(((44, 95),), 11.0), "tunnel": self.plates(((-36, 36),), 7.0)})
        self.assertGreater(max(e["drop_m"] for f in r["findings"] if f["check"] == "drop" for e in f["examples"]), 10.0)

    def test_a_bridge_that_ends_before_the_edge_of_the_world(self):
        high = {"a": [-60, 10, Z + 8, 3.5], "b": [0, 10, Z + 8, 3.5], "c": [200, 10, Z + 8, 3.5]}
        self.assertIn("drop", self.kinds(self.drive(parts={"deck": self.plates(((-70, 40),), 8.0)}, nodes=high)))

    def test_a_bridge_of_a_tile_that_has_not_come(self):
        """Its road is up there and its deck is not: nothing to judge as far as the edge, an error elsewhere."""
        west = (geotiles.tile_of(LAT, LON)[0] / 2 ** 16 * 180 - 180 - LON) * math.radians(6378137.0) * math.cos(math.radians(LAT))
        self.assertTrue(-30 < west < -20)
        high = {"a": [-100, 10, Z + 8, 3.5], "b": [0, 10, Z + 8, 3.5], "c": [60, 10, Z + 8, 3.5]}
        span = {"deck": self.plates(((west + 20, 70),), 8.0)}
        self.assertEqual(self.drive(parts=span, nodes=high, tiles=0)["findings"], [])
        self.assertIn("drop", self.kinds(self.drive(parts=span, nodes=high)))
        # a road on the ground, its graph somewhat off, is there
        off = {"a": [-100, 10, Z + 1.7, 3.5], "b": [0, 10, Z + 1.7, 3.5], "c": [60, 10, Z + 1.7, 3.5]}
        self.assertIn("blocked", self.kinds(self.drive(parts={"barrier": (box(0.5, 1.0), (20.0, 8.25, Z))}, nodes=off, tiles=0)))

    def test_follow(self):
        """One wheel, sample by sample: (height, object) of what is under it, the highest first."""
        def follow(hits, graph, floors=()):
            z, _, events = drive.follow(hits, np.asarray(graph, float), np.ones(len(hits), bool), frozenset(floors))
            return z.tolist(), [(k, i, round(v, 2), o) for k, i, v, o in events]
        n = 40
        # the graph lies nearer to the ground under the deck: the wheel stays on the deck, and begins on it
        self.assertEqual(follow([[(0.45, 1), (0.0, 0)]] * n, [-0.05] * n), ([0.45] * n, []))
        self.assertEqual(follow([[(0.0, 1)]] * 9 + [[(1.8, 1), (0.0, 0)]] * n, [0.0] * 9 + [1.8] * n)[0][-1], 1.8)
        # a bank half a metre high in front, a deep underpass under it: no fall
        self.assertEqual(follow([[(0.0, 0)]] * 20 + [[(0.52, 0), (-3.2, 1)]] * 20, [0.0] * n)[1], [("blocked", 20, 0.52, 0)])
        self.assertEqual(follow([[(0.0, 1)]] * 20 + [[(2.4, 2), (-0.6, 0)]] * 20, [0.0] * n)[1], [("drop", 20, 0.6, 0)])      # (a roof over it)
        # in a tunnel, beyond a gap: its deck, though the roof is a tunnel's shape and the deck is not
        z, events = follow([[(0.0, 2)]] * 10 + [[(6.0, 0)]] * 10 + [[(5.0, 2), (0.1, 1)]] * 20, [np.nan] * n, {2})
        self.assertEqual((z[-1], [e[0] for e in events]), (0.1, ["hole"]))
        # ... and its floor, not its roof; but in the upper one of two tunnels, the upper floor
        def beyond(*under):
            return follow([[(0.0, 2)]] * 10 + [[(9.0, 0)]] * 10 + [list(under)] * 20, [np.nan] * n, {1, 2})[0][-1]
        self.assertEqual(beyond((2.6, 2), (-2.4, 1)), -2.4)
        self.assertEqual(beyond((0.1, 1), (-5.0, 1)), 0.1)
        # one fall over three samples is one, as deep as all of it
        z, events = follow([[(0.0, 0)]] * 10 + [[(-0.6, 0)], [(-1.4, 0)]] + [[(-2.0, 0)]] * 28, [0.0] * n)
        self.assertEqual((z[-1], events), (-2.0, [("drop", 12, 2.0, 0)]))
        # the graph changes to the upper one of two floors that were there all along: put on it, no ledge
        z, events = follow([[(0.0, 1), (-3.0, 0)]] * n, [-3.0] * 20 + [0.0] * 20)
        self.assertEqual((z[19], z[20], [e[:2] for e in events]), (-3.0, 0.0, [("seat", 20)]))

    def test_the_way_back_onto_the_road(self):
        """A lane whose graph climbs off the surface it is on, and is put on the one at the graph's height: no step, no slope."""
        nodes = {"a": [-60, 10, Z, 3.5], "b": [0, 10, Z, 3.5], "c": [40, 10, Z + 2.0, 3.5], "d": [70, 10, Z + 2.0, 3.5]}
        r = self.drive(nodes=nodes, edges=("ab", "bc", "cd"), parts={"deck": self.plates(((20, 80),), 2.0)})
        self.assertLessEqual(set(self.kinds(r)), {"graph", "low", "blocked"}, r["findings"])

    def test_one_wheel_against_a_bank(self):
        """Ground high over the road under one wheel is a bank, no fall; and what is told is of the floor both are on."""
        bank = self.grid(lambda x, y: Z + 4.0 * (np.abs(y - 7.0) < 0.9))
        k = self.kinds(self.drive(bank))
        self.assertNotIn("drop", k)
        self.assertEqual(k["blocked"][0], "error")

    def test_a_tunnels_place_is_not_the_streets_over_it(self):
        ev = [{"kind": k, "x": 0.0, "y": 0.0, "z": z, "value": 1.0, "drivability": 1.0, "vehicle": "car", "road": k, "lane": None, "i": 0}
              for k, z in (("hole", -8.0), ("drop", 0.0))]
        self.assertEqual({k: len(v) for k, v in drive._places({e["kind"]: [e] for e in ev}).items()}, {"hole": 1, "drop": 1})
        with mock.patch.object(drive, "_places", side_effect=lambda e: self.assertTrue(
                all(np.isfinite(x["z"]) for v in e.values() for x in v)) or {}) as seen:
            self.tunnel((-32, -10), (10, 32))
        self.assertIn("hole", seen.call_args.args[0])

    def test_a_tunnels_roof(self):
        for h, want in ((0.42, {"blocked": ("error", "car, truck")}), (3.8, {"low": ("warning", "truck")}), (4.3, {})):
            r = self.tunnel((-32, 32), roof=h)
            self.assertEqual(self.kinds(r), want, h)
        r = self.tunnel((-32, 32), roof=0.42)
        self.assertEqual(r["findings"][0]["examples"][0]["from_m"], 0.42)
        # its camera: in the lane, 2 m over the floor, 10 m under the hill
        lat, lon, height, heading, pitch = map(float, r["findings"][0]["examples"][0]["camera"].removeprefix("eye:").split(","))
        self.assertAlmostEqual(height, 2.0 - 12.0, 1)
        self.assertTrue(heading in (90, 270) and -20 < pitch < 0, (heading, pitch))

    def test_what_stands_in_the_lane(self):
        wall = {"barrier": (box(0.5, 1.0), (20, 8.25, Z))}
        f = self.drive(parts=wall)["findings"]
        self.assertEqual([(x["check"], x["severity"], x["count"]) for x in f], [("blocked", "error", 1)])
        self.assertEqual(f[0]["examples"][0]["on"], f"roads:{centre_key()}:barrier")
        self.assertEqual(self.drive(parts={"barrier": (box(0.5, 1.0), (20, 14.5, Z))})["findings"], [])        # (beside it)
        service = self.drive(parts=wall, edge=(0, 1, 1, 5.0, 0.4, 3.5))
        self.assertEqual(self.kinds(service), {"blocked": ("warning", "car")})
        post = {"groups": ["streetlight"], "items": [[0, *local(centre_key(), 20, 8.25, Z), 0, 1, 8, 0]]}
        self.assertEqual(self.kinds(self.drive(rows=post)), {"item": ("warning", "car, truck")})

    def test_a_low_bridge_stops_the_truck_only(self):
        r = self.drive(parts={"deck": (sheet(6), (20, 10, Z + 3.0))})
        self.assertEqual(self.kinds(r), {"low": ("warning", "truck")})
        self.assertAlmostEqual(r["findings"][0]["examples"][0]["height_m"], 3.0, 1)
        self.assertEqual(self.drive(parts={"deck": (sheet(6), (20, 10, Z + 4.5))})["findings"], [])

    def test_the_shape_of_the_road(self):
        def one(fn, **kw):
            return self.kinds(self.drive(self.grid(fn), **kw))
        slope = {n: [x, y, Z + 0.25 * (x + 128), h] for n, (x, y, _, h) in self.ROAD.items()}
        self.assertEqual(one(lambda x, y: Z + 0.25 * (x + 128), nodes=slope), {"grade": ("warning", "truck")})
        self.assertEqual(one(lambda x, y: Z + 0.18 * (y - 10)), {"lean": ("warning", "truck")})
        self.assertEqual(one(lambda x, y: Z + 0.3 * (x > 20))["step"], ("warning", "car, truck"))
        self.assertEqual(one(lambda x, y: Z + 3.0 * (x > 20))["blocked"][0], "error")
        self.assertEqual(one(lambda x, y: Z - 2.0 * (x > 20))["drop"][0], "error")
        hump = self.grid(lambda x, y: Z + 0.6 * np.exp(-(x - 20) ** 2 / 50))
        self.assertEqual(self.kinds(self.drive(hump)), {})
        self.assertEqual(set(self.kinds(self.drive(hump, edge=(0, 1, 1, 30.0, 1.0, 3.5)))), {"crest"})

    def test_a_slope_goes_on_past_the_worlds_edge(self):
        nodes = {n: [x, 10, Z + 0.17 * (x + 128), 3.5] for n, x in (("a", 0), ("b", 60), ("c", 200))}
        r = self.drive(self.grid(lambda x, y: Z + 0.17 * (x + 128)), nodes=nodes)
        self.assertEqual(r["findings"], [])
        self.assertGreater(r["vehicles"]["truck"]["not_there_km"], 0.1)

    def test_the_graph_off_the_ground(self):
        up = {n: [x, y, z + 5, h] for n, (x, y, z, h) in self.ROAD.items()}
        r = self.drive(nodes=up)
        self.assertEqual(set(self.kinds(r)), {"graph"})
        self.assertEqual(r["findings"][0]["examples"][0]["surface_minus_graph_m"], -5.0)

    def test_only_what_has_come_is_judged(self):
        holes = np.zeros((N, N), bool)
        holes[130:146, :] = True
        r = self.drive(holes=holes, tiles=-1)
        self.assertEqual((r["findings"], r["vehicles"]["car"]["driven_km"]), ([], 0.0))
        self.assertGreater(r["vehicles"]["car"]["not_there_km"], 0.2)
        with self.assertRaisesRegex(SystemExit, "no AI road graph"):
            self.drive(t=4.5)

    def test_the_grounds_diagonals(self):
        z = np.full((N, N), 0.0)
        z[100, 101] = z[100, 102] = 1.0         # (two squares side by side, a corner of each up)
        b = SimpleNamespace(x0=0.0, y0=0.0, s=1.0, z=z, holes=None)
        self.assertEqual(drive.terrain_height(b, np.array([100.5, 101.5]), np.array([100.5, 100.5])).tolist(), [0.0, 0.5])

    def test_roads_run_from_junction_to_junction(self):
        at = {"a": (0, 0), "b": (50, 0), "c": (100, 0), "d": (50, 50), "r": (0, 90), "s": (30, 90), "t": (15, 110)}
        g = {"nodes": {n: [*p, 0.0, 3.0] for n, p in at.items()},
             "edges": [[a, b, 0, 1, 1, 10, 1.0, 3.0] for a, b in ("ab", "bc", "bd", "rs", "st", "tr")]}
        got = sorted("".join(n) for n, _ in drive.chains(g))
        self.assertEqual(len(got), 4)
        self.assertEqual({frozenset(n) for n in got}, {frozenset("abc"), frozenset("bd"), frozenset("rst")})     # (ab leads on to c)

    def test_solid_parts_are_the_mods(self):
        lua = (LUA / "roads.lua").read_text(encoding="utf-8")
        rule = lua[lua.index("local function geoRenderOnly"):]
        rule = rule[:rule.index("\nend")]
        for piece in ("what == 'deck' and parts.deckCol1", "M.isCliff(what) or M.isCliffStrip(what)", "M.isHedge(what)", "what == 'wire'", "what == 'signs'",
                      "parts.bldcol ~= nil and what:sub(1, 3) == 'bld'", "hasRailCol(parts) and isRailDrawn(what)"):
            self.assertIn(piece, rule)          # (changed there: change drive.solid_part too)
        for what, parts, solid in (("deck", "deck", True), ("deck", "deck deckCol1", False), ("deckCol2", "deck deckCol2", True),
                                   ("walk", "walk", True), ("walk", "walk walkcol", False), ("walkcol", "walkcol", True),
                                   ("bld2", "bld2 bldcol", False), ("bldcol", "bldcol", True), ("rail", "rail railcol2", False),
                                   ("railcol2", "railcol2", True), ("tunnel", "", True), ("barrier", "", True), ("road", "", False),
                                   ("wire", "", False), ("speeds", "", False), ("cliff2", "", False), ("cliffStrip1", "", False),
                                   ("cliffCol1", "", True), ("buscol", "", True),
                                   ("boundary2", "", True), ("hedge", "", False), ("hedge3", "", False)):
            self.assertEqual(drive.solid_part(what, set(parts.split())), solid, (what, parts))


class ReportTest(Base):
    def test_write_counts_cover_only_the_driving_interval(self):
        def point(t, n):
            return dict(t=t, write_bytes=n, wchar=n+1, syscw=n//10, cancelled_write_bytes=0)
        samples = [point(5.1, 100), point(15.2, 140), point(21, 200)]
        drive = {"started_s": 5, "seconds": 10}
        got = report.write_counts(samples, drive)
        self.assertEqual(got["write_bytes"], 200)
        self.assertEqual(got["drive"]["write_bytes"], 40)
        self.assertEqual(got["drive"]["syscw"], 4)
        self.assertNotIn("drive", report.write_counts(samples[1:], drive))
        self.assertNotIn("drive", report.write_counts([point(5, 200), point(15, 140)], drive))
        self.assertEqual(report.write_counts([{"t": 5}], drive), {})

    def test_motion_cpu_and_missing_elevation(self):
        usage = [dict(t=i, write_bytes=0, cancelled_write_bytes=0, syscw=0, wchar=0, cpu_s=i*2)
                 for i in (1, 2, 4, 6)]
        drive = dict(started_s=2, seconds=2)
        self.assertEqual(report.write_counts(usage, drive)["drive"]["cpu_s"], 4)
        usage[2]["cpu_s"] = 1
        self.assertNotIn("cpu_s", report.write_counts(usage, drive)["drive"])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(report.missing_elevation(tmp), {})
            with open(os.path.join(tmp, "server.log"), "w") as f:
                f.write("dem.DemUnavailable: DEM tile 5/12/3: offline\n" * 2)
                f.write("DemUnavailable: DEM tile 5/32/3: invalid\n")
                f.write("INFO earthd.dem: offline elevation input 16/14890/25065\n")
            self.assertEqual(report.missing_elevation(tmp), {"5/12/3": 2, "16/14890/25065": 1})

    def test_separate_archive_misses_from_provisional_road_plans(self):
        cap = self.sound("coverage").done()
        folder = Path(cap.path)
        message = "earthd.cip: cip {0}: Unavailable: {0}: outside the build's coverage: from the sources\n"
        (folder / "server.log").write_text(message.format("14/4830/6155") * 2 +
                                           message.format("14/16384/0") + message.format("13/2/4"))
        trace = folder / "jobtrace"
        trace.mkdir(exist_ok=True)
        rows = [dict(ev="plan", whole=whole, cell=cell) for cell, whole in
                [("14_4825_6160", False), ("14/4825/6160", False), ("14_4823_6159", True),
                 ("14_16384_1", False), ("invalid", False)]]
        (trace / "jt-test.jsonl").write_text("\n".join(map(json.dumps, rows)))
        result = report.build(cap)
        server = result["server"]
        self.assertEqual(server["outside_cip"], {"14/4830/6155": 2})
        self.assertNotIn("missing_elevation", server)
        self.assertEqual(server["plans"]["provisional_cells"], ["14/4825/6160"])
        self.assertIn("Provisional road cells  14/4825/6160", report.text(result))
        self.assertIn("Cells outside CIP coverage (1)", report.text(result))

    def test_ground_materials_use_names_and_skip_holes(self):
        a = SimpleNamespace(ground=np.array([[0, 1, 255, 0]], np.uint8), materials=["grass", "dirt"])
        b = SimpleNamespace(ground=np.array([[1, 0, 0, 0]], np.uint8), materials=["dirt", "grass"])
        self.assertEqual(report.material_delta(a, b), {"changed": 1, "compared": 3})
        b.ground = None
        self.assertIsNone(report.material_delta(a, b))

    def test_compare_drive_counters_and_builder_work(self):
        a, b = [self.sound(name).done() for name in ("a", "b")]
        for cap in (a, b):
            cap.meta.update(seconds=12, drive=dict(started_s=3, seconds=5, heading=10, speed=11))
            samples = []
            for t, cpu in ((3, 10), (8, 16), (12, 30)):
                row = dict(t=t, cpu_s=cpu, procs=2, rss_mb=128)
                if cap is a:
                    row.update(write_bytes=1000000 if t < 12 else 4000000,
                               cancelled_write_bytes=0, syscw=2, wchar=10)
                samples.append(json.dumps(row))
            (Path(cap.path) / "usage.jsonl").write_text("\n".join(samples))
        jt = Path(a.path) / "jobtrace"
        jt.mkdir(exist_ok=True)
        rows = [dict(ev="plan", mine=mine, whole=mine, wall=8, cpu=7) for mine in (True, False)]
        (jt / "jt-sample.jsonl").write_text("\n".join(map(json.dumps, rows)))
        d = json.loads(json.dumps(report.compare(a, b)))
        first, second = d["performance"]
        self.assertEqual(d["server_cpu_s"], [30, 30])
        self.assertEqual(first["plans"]["builder_cpu_s"], 7)
        self.assertEqual(first["writes"]["drive"]["write_bytes"], 0)
        self.assertNotIn("writes", second)
        self.assertEqual(second["motion"], dict(from_s=3, to_s=8, cpu_s=6))
        self.assertEqual(first["tiles"]["road surfaces"], 9)
        text = report.compare_text(d)
        self.assertIn("writes while driving  0.00 -> n/a MB", text)
        self.assertIn("gross server writes  4.00 -> n/a MB", text)
        self.assertNotIn("drive heading", text)
        b.meta["drive"]["speed"] = 24
        self.assertIn("drive heading", report.compare_text(report.compare(a, b)))
        self.assertIn("server CPU while driving", report.text(report.build(b)))

    def test_cpu_only_motion_rejects_missing_or_reversed_samples(self):
        drive = dict(started_s=2, seconds=4)
        samples = [dict(t=2, cpu_s=11), dict(t=6, cpu_s=10)]
        self.assertIsNone(report._motion_cpu(samples, drive))
        self.assertIsNone(report._motion_cpu(samples[1:], drive))
        self.assertIsNone(report._motion_cpu(samples, {}))

    def test_sent_again_unchanged(self):
        w = self.sound()
        key, skin = centre_key(), {"road": (sheet(4, material="asphalt"), (0, 0, Z + 0.02))}
        w.road(key, skin, "roads_skin", skinReceipt="c0ffeedecaf12345")
        w.road(key, {"road": (sheet(5, material="asphalt"), (0, 0, Z + 0.02))}, "roads_skin")
        r = report.build(w.done())
        self.assertEqual(r["loading"]["road surfaces"]["sent_again"], {"tiles": 1, "messages": 2, "unchanged": 1})
        self.assertEqual(r["on_screen"]["building"]["triangles"], len(raster.BOX_T))
        self.assertIn("road surfaces", report.text(r))

    def test_other_items_are_not_unchanged(self):
        w = self.sound()
        for x in (1.0, 1.0, 2.0):
            w.add({"type": "veg_tile", "anchorId": 1, "key": centre_key(), "slots": {}, "path": w.file(
                json.dumps({"groups": ["oak"], "stride": 8, "flat": [0, x, 0, Z, 0, 1, 5, 0.5]}).encode(), "json")})
        self.assertEqual(report.build(w.done())["loading"]["vegetation"]["sent_again"], {"tiles": 1, "messages": 2, "unchanged": 1})

    def test_compare_sees_photos_colours_and_items(self):
        caps = []
        for name in "ab":
            w = self.sound(name)
            photo = io.BytesIO()
            Image.new("RGB", (4, 4), (200, 0, 0) if name == "a" else (0, 0, 200)).save(photo, "PNG")
            w.far("0_5_5", 700, 700, 20, texture=w.file(photo.getvalue(), "png"))
            colour = np.full((4, 4), 255 if name == "a" else 90, np.uint8)
            p = np.array([[-5, -5, 0], [5, -5, 0], [5, 5, 0], [-5, 5, 0]], float)
            w.road("s0_0", {"exits": (cdae.encode(p, np.array([[0, 1, 2], [0, 2, 3]]), material="sign", colors=colour), (50, 50, Z))},
                   rows={"groups": ["pole"], "items": [[0, 60, 60, Z, 0 if name == "a" else 90, 1, 8, 0.5]]})
            caps.append(w.done())
        d = report.compare(*caps)
        self.assertEqual({c["id"]: c["in"] for c in d["changed"]}, {"far:1/0_5_5": ["photo"], "roads:1/s0_0:exits": ["colours"]})
        self.assertEqual(d["items"]["prop"]["tiles_changed"], 1)
        self.assertEqual(d["objects"]["ground"]["changed_in"], {"photo": 1})
        self.assertEqual((d["changed_total"], d["unsettled"]), (2, []))
        with mock.patch.object(report, "MOST_CHANGED", 1):
            d = report.compare(*caps)
        self.assertEqual((len(d["changed"]), d["changed_total"]), (1, 2))
        self.assertNotIn("WARNING", report.compare_text(json.loads(json.dumps(d))))
        off, on = {"BNE_WET_ROADS": "off"}, {"BNE_WINTER": "on"}
        fixed, july = dict(capture.STEADY), {**capture.STEADY, "seasonDate": "07-01"}
        for days, (settings, switches, extra), want in (
                (("26", "27"), ({}, on, []), True), (("26", "26"), ({}, on, []), False), (("26", "27"), (fixed, off, []), False),
                (("26", "27"), (july, {}, []), False), (("26", "27"), (fixed, on, []), True), (("26", "27"), (fixed, {"BNE_WET_ROADS": "on"}, []), True),
                (("26", "27"), (fixed, {"BNE_WINTER": "heavy"}, []), False), (("26", "27"), ({}, off, ["--season", "fall"]), False),
                (("26", "27"), ({}, off, ["--season=auto"]), True), (("26", "27"), (fixed, None, []), True)):
            for c, d in zip(caps, days):
                c.meta.update(started=f"2026-12-{d}T23:00:00Z", settings=settings, switches=switches, extra=extra)
            self.assertEqual("made on different days" in report.compare_text(report.compare(*caps)), want, (days, settings, switches, extra))
        for c in caps:
            for k in ("started", "switches", "extra"):
                c.meta.pop(k)
        caps[0].meta.update(map_release="2026-11-18.0", settings={})
        caps[1].meta.update(map_release="2026-12-16.0", settled=False, settings={"expRoadRevamp": True}, experimental=["expRoadRevamp"])
        said = report.compare_text(report.compare(*caps)).splitlines()
        self.assertIn("settings changed: none", said[0])
        self.assertIn("expRoadRevamp=True; switches on: expRoadRevamp", said[1])
        self.assertIn("b had not finished loading", said[2])
        self.assertEqual(said[3], "map data: Overture 2026-11-18.0 / 2026-12-16.0")

    def test_compare(self):
        a, w = self.sound("a").done(), self.sound("b")
        w.road(centre_key(), {"bld": (box(5, 12), local(centre_key(), 30, 40, Z))}, h="taller")
        w.road(centre_key(), {"road": (sheet(4, material="asphalt"), (0, 0, Z + 0.02))}, "roads_skin")
        z = np.full((N, N), Z)
        z[10, 20] += 0.5
        w.add({"type": "terrain_refresh", "anchorId": 1, **w.block(z)})
        same = report.compare(a, a)
        self.assertEqual((same["changed"], same["terrain"]["changed_samples"]), ([], 0))
        d = report.compare(a, w.done())
        self.assertEqual([c["id"] for c in d["changed"]], [f"roads:{centre_key()}:bld"])
        self.assertAlmostEqual(d["changed"][0]["max_move_m"], 4.0, 2)
        self.assertEqual(d["terrain"]["changed_samples"], 1)
        self.assertAlmostEqual(d["terrain"]["max_m"], 0.5, 2)
        report.compare_text(d)


class SurfacesTest(Base):
    """Two worlds with a street along y = 10 on flat ground, held against each other square by square."""
    KEY = centre_key()

    def made(self, z=None, holes=None, parts=None, skin=None, more=(), settled=True, tiles=1):
        """parts, skin: {what: (shape bytes, place)} of the middle tile; more: [(key, parts)] of others; tiles: 0 leaves the ones
        round it out."""
        w = self.world(f"cap{len(os.listdir(self.tmp))}", settled=settled)
        w.anchor(z, holes)
        cx, cy = geotiles.tile_of(LAT, LON)
        more = dict(more)
        for i in range(-tiles, tiles + 1):
            for j in range(-tiles, tiles + 1):
                k = geotiles.key(cx + i, cy + j)
                own = more.get(k, parts or {} if k == self.KEY else {})
                w.road(k, {n: (b, local(k, *at)) for n, (b, at) in own.items()})
                w.road(k, skin or {} if k == self.KEY else {}, "roads_skin")
        return w.done()

    def versus(self, a, b, near=None):
        self.scenes = [scene.Scene(self.made(**w)) for w in (a, b)]
        d = surfaces.compare(*self.scenes, near)
        json.dumps(d)
        surfaces.text(d)
        return d

    def at(self, p):
        return self.scenes[0].world_of(p["lat"], p["lon"])

    def told(self, d):
        return {k: (v["places"], v["m2"], v["road_m2"]) for k, v in d["m2"].items()}

    @staticmethod
    def slab(x0, x1, y0=5, y1=15, z=0.0, thick=None, cuts=1):
        """A piece of floor (with an underside, `thick` lower), in so many pieces."""
        e = np.linspace(x0, x1, cuts + 1)
        p, t = [], []
        for a, b in zip(e[:-1], e[1:]):
            for h, turn in ((0.0, 1), (thick, -1)):
                if h is not None:
                    n = len(p)
                    p += [(a, y0, z - h), (b, y0, z - h), (b, y1, z - h), (a, y1, z - h)]
                    t += [(n, n + 1, n + 2)[::turn], (n, n + 2, n + 3)[::turn]]
        return cdae.encode(np.array(p, float), np.array(t), material="asphalt"), (0, 0, Z)

    def test_the_same_floor_in_other_pieces(self):
        deck = {"deck": self.slab(-20, 20, z=6, thick=1)}
        d = self.versus({"parts": deck}, {"parts": deck})
        self.assertEqual((d["judged"], d["places"], d["looked_at_m2"]), (True, [], 0.0))
        other = {"deckCol1": self.slab(-20, 4, z=6, thick=1, cuts=5), "deckCol2": self.slab(4, 20, z=6, thick=1, cuts=3), "deck": self.slab(40, 41, z=0)}
        d = self.versus({"parts": deck}, {"parts": other})
        self.assertEqual(d["places"], [])
        self.assertGreater(d["looked_at_m2"], 350)
        self.assertIn("no floor, drawn road or headroom", surfaces.text(d))

    def test_a_tunnels_floor_taken_out(self):
        """The floor of a tunnel under the ground, from x = 8 to 16, under a road still drawn."""
        def tunnel(*spans):
            p, t = [], []
            for a, b, h, turn in [(a, b, -12.0, 1) for a, b in spans] + [(-50, 50, -7.0, -1)]:
                n = len(p)
                p += [(a, 5, h), (b, 5, h), (b, 15, h), (a, 15, h)]
                t += [(n, n + 1, n + 2)[::turn], (n, n + 2, n + 3)[::turn]]
            return cdae.encode(np.array(p, float), np.array(t), material="tiles"), (0, 0, Z)
        skin = {"road": self.slab(-50, 50, 6, 14, z=-11.95)}
        d = self.versus({"parts": {"tunnel": tunnel((-50, 50))}, "skin": skin}, {"parts": {"tunnel": tunnel((-50, 8), (16, 50))}, "skin": skin})
        self.assertEqual(self.told(d), {"floor_lost": (1, 80.0, 64.0)})
        p = d["places"][0]
        x, y = self.at(p)
        self.assertTrue(11 < x < 13 and 9 < y < 11, (x, y))
        self.assertEqual((p["length_m"], p["nothing_below_m2"], p["on"]), (10.0, 80.0, f"roads:{self.KEY}:tunnel"))
        # the camera stands in the tunnel and looks at it
        for sc, hidden, seen in zip(self.scenes, ("road", "road"), ("tunnel", None)):
            eye, to, half = scene.camera_at(sc, p["camera"])
            self.assertAlmostEqual(eye[2], Z - 10, 1)
            v = raster.draw_scene(sc, raster.View(eye, to, size=(201, 201), fov=60, ortho=half), hide=[hidden])
            got = raster.pick(v, sc, 100, 100)
            self.assertEqual(got and got["kind"], seen)
            if got:
                self.assertLess(math.dist(sc.world_of(got["lat"], got["lon"]), (x, y)), 2.5)

    def test_a_bridge_taken_out(self):
        d = self.versus({"parts": {"deck": self.slab(-20, 20, z=4.5, thick=0.5)}, "skin": {"road": self.slab(-20, 20, 6, 14, z=4.52)}}, {})
        self.assertEqual(self.told(d), {"floor_lost": (1, 400.0, 320.0), "road_lost": (1, 320.0, 320.0), "headroom_gained": (1, 400.0, 0.0)})
        lost, _, room = d["places"]
        self.assertAlmostEqual(lost["above_next_m"], 4.5, 1)
        self.assertEqual((room["room_m_a"], room["room_m_b"], room["under"]), (4.0, surfaces.HIGH_M, f"roads:{self.KEY}:deck"))

    def test_less_room(self):
        street = {"skin": {"road": self.slab(-60, 60, 6, 14, z=0.02)}}
        def over(z, **kw):
            return {"parts": {"deck": self.slab(-5, 5, 0, 20, z=z + 1, thick=1)}, **street, **kw}
        d = self.versus(over(4.6), over(3.9))
        self.assertEqual(set(d["m2"]), {"headroom_lost", "floor_lowered"})
        p = next(p for p in d["places"] if p["change"] == "headroom_lost")
        self.assertEqual((p["m2"], p["road_m2"], p["room_m_a"], p["room_m_b"]), (200.0, 80.0, 4.6, 3.9))
        # so low that nobody can stand there, and something on the road
        self.assertEqual(self.told(self.versus(over(4.6), over(0.4)))["headroom_lost"], (1, 80.0, 80.0))
        d = self.versus(street, {**street, "parts": {"barrier": (box(1.5, 1.0), (20, 10, Z))}})
        self.assertEqual(self.told(d), {"headroom_lost": (1, 9.0, 9.0)})
        self.assertEqual(d["places"][0]["room_m_b"], 0.0)

    def test_the_ground(self):
        """Raised a little and far, lowered, and opened: ground that is 6 m higher is still the ground."""
        z = np.full((N, N), Z)
        z[60:71, 60:71] += 0.2
        z[60:71, 90:101] += 6.0
        z[90:101, 60:71] -= 1.0
        holes = np.zeros((N, N), bool)
        pit = holes.copy()
        pit[150:156, 150:158] = True
        d = self.versus({"holes": holes}, {"z": z, "holes": pit})
        self.assertEqual({k: v["places"] for k, v in d["m2"].items()}, {"floor_lost": 1, "floor_lowered": 1, "floor_raised": 2})
        lost, low, *up = d["places"]
        self.assertEqual((lost["m2"], lost["nothing_below_m2"], lost["on"]), (48.0, 48.0, "terrain"))
        self.assertEqual(low["most_m"], -1.0)
        self.assertEqual(sorted(p["most_m"] for p in up), [0.2, 6.0])

    def seen(self, p, k):
        """(what is in the middle of the picture of a place's camera in capture k, how far that is from the place)."""
        sc = self.scenes[k]
        eye, to, half = scene.camera_at(sc, p.get("camera_a", p["camera"]) if k == 0 else p["camera"])
        got = raster.pick(raster.draw_scene(sc, raster.View(eye, to, size=(101, 101), fov=60, ortho=half)), sc, 50, 50)
        return got and got["kind"], got and math.dist(sc.world_of(got["lat"], got["lon"]), self.at(p))

    def test_the_ground_that_comes_up_to_a_bridge(self):
        """A bridge that became a bank: its ground is higher, not lost."""
        z = np.full((N, N), Z)
        z[128:150, 100:140] = Z + 5.5
        road = {"road": self.slab(-20, 8, 6, 14, z=6.02)}
        d = self.versus({"parts": {"deck": self.slab(-20, 8, z=6, thick=0.5)}, "skin": road}, {"z": z, "skin": road})
        self.assertNotIn("floor_lost", d["m2"])
        self.assertEqual({p["most_m"] for p in d["places"] if p["change"] == "floor_raised"}, {5.5})
        self.assertAlmostEqual(next(p["most_m"] for p in d["places"] if p["change"] == "floor_lowered"), -0.5, 1)
        # one that is lost under the ground
        z[128:150, 100:140] = Z + 12
        d = self.versus({"parts": {"deck": self.slab(-20, 8, z=6, thick=0.5)}, "skin": road}, {"z": z})
        p = next(p for p in d["places"] if p["change"] == "floor_lost")
        self.assertEqual((p["m2"], p["under_ground_m2"]), (280.0, 280.0))
        self.assertNotIn("nothing_below_m2", p)

    def test_a_road_and_its_ground(self):
        """A road on a deck 1 m over the ground, all 1 m higher: the ground under it, now with room, is not where the road went."""
        def road(h):
            return {"parts": {"deck": self.slab(-20, 20, z=h)}, "skin": {"road": self.slab(-20, 20, z=h + 0.02)}}
        d = self.versus(road(0.9), road(1.9))
        self.assertEqual(self.told(d)["floor_raised"], (1, 400.0, 400.0))
        self.assertEqual((set(d["m2"]), d["m2"]["headroom_gained"]["road_m2"]), ({"floor_raised", "headroom_gained"}, 0.0))

    def test_two_surfaces_of_one_deck(self):
        """0.3 m apart, and all 0.3 m higher: what was on top is still, and nothing hangs over the road."""
        def deck(h):
            return {"parts": {"deck": self.slab(-20, 20, z=6 + h), "walk": self.slab(-20, 20, 4, 16, z=6.3 + h)},
                    "skin": {"road": self.slab(-20, 20, 6, 14, z=6.32 + h)}}
        for h in (0.2, 0.3, 0.5):
            d = self.versus(deck(0), deck(h))
            self.assertEqual(set(d["m2"]), {"floor_raised"}, h)
            self.assertEqual({p["most_m"] for p in d["places"]}, {h})

    def test_a_stack_that_moved(self):
        """Three decks 5.4 m apart, all up by more than half of that; and a ramp close over the ground, both up."""
        def decks(h):
            p = np.concatenate([[[x, y, 6 + 5.4 * n + h] for x, y in ((-20, 5), (20, 5), (20, 15), (-20, 15))] for n in range(3)])
            return {"parts": {"deck": (cdae.encode(p, np.array([[4 * n + k for k in t] for n in range(3) for t in ((0, 1, 2), (0, 2, 3))])), (0, 0, Z))}}
        for h in (1.0, 2.9, -2.9):
            d = self.versus(decks(0), decks(h))
            word = "floor_raised" if h > 0 else "floor_lowered"
            self.assertEqual(d["m2"][word]["m2"], 1200.0)
            self.assertEqual({p["most_m"] for p in d["places"] if p["change"] == word}, {h})
            self.assertEqual({k for k in d["m2"] if k.startswith("floor")}, {word})

        def ramp(h):
            return {"z": np.full((N, N), Z + h), "parts": {"deck": self.slab(-20, 20, z=0.5 + h)}, "skin": {"road": self.slab(-20, 20, 0, 20, z=0.3 + h)}}
        d = self.versus(ramp(0), ramp(1))
        self.assertEqual({k for k in d["m2"] if not k.startswith("road")}, {"floor_raised"})
        self.assertEqual({p["most_m"] for p in d["places"] if p["change"] == "floor_raised"}, {1.0})

    def test_a_road_that_stayed(self):
        """Another floor goes from over it to under it."""
        def two(h):
            return {"parts": {"deck": self.slab(-20, 20, z=6), "walk": self.slab(-20, 20, z=6 + h)}, "skin": {"road": self.slab(-20, 20, z=6.02)}}
        d = self.versus(two(1.1), two(-1.2))
        self.assertEqual(self.told(d)["floor_lowered"], (1, 400.0, 0.0))
        self.assertAlmostEqual(next(p["most_m"] for p in d["places"] if p["change"] == "floor_lowered"), -2.3, 2)

    def test_a_road_that_moved_against_its_floor(self):
        def road(h, over):
            return {"parts": {"deck": self.slab(-20, 20, z=6 + h)}, "skin": {"road": self.slab(-20, 20, 6, 14, z=6 + h + over)}}
        self.assertEqual(set(self.versus(road(0, 0.02), road(2, 0.05))["m2"]), {"floor_raised"})
        d = self.versus(road(0, 0.02), road(2, 0.22))
        self.assertEqual(next(p["most_m"] for p in d["places"] if p["change"] == "road_raised"), 0.2)

    def test_a_floor_built_over(self):
        """A low street that got lower still, with a new floor on what is over it: its room was lost, whatever is up there."""
        skin = {"road": self.slab(-20, 20, 6, 14, z=0.02)}
        d = self.versus({"parts": {"bld": self.slab(-20, 20, z=1.4, thick=0.5)}, "skin": skin},
                        {"parts": {"tunnel": self.slab(-20, 20, z=1.4, thick=1.25)}, "skin": skin})
        self.assertEqual(self.told(d), {"headroom_lost": (1, 320.0, 320.0), "floor_gained": (1, 400.0, 0.0)})
        self.assertEqual(d["places"][0]["room_m_b"], 0.15)
        self.assertIn("tunnel", d["places"][0]["under"])

    def test_moved(self):
        """The least that is told; the same file at another height; the most, its place, and the most on the road."""
        def deck(h):
            return {"parts": {"deck": (sheet(5), (0, 10, Z + 6 + h))}}
        self.assertEqual(self.told(self.versus(deck(0), deck(0.04))), {})
        self.assertEqual(self.told(self.versus(deck(0), deck(0.07)))["floor_raised"], (1, 100.0, 0.0))
        self.assertEqual(self.versus(deck(0), deck(2))["places"][0]["most_m"], 2.0)
        x = np.arange(N) - N / 2
        z = np.tile(Z + np.clip(0.4 * (np.abs(x) - 4), 0.2, 4.0), (N, 1)).T        # (0.2 m under the road, up to 4 m beside it)
        d = self.versus({"skin": {"road": self.slab(-60, 60, -4, 4, z=0.02)}}, {"z": z, "skin": {"road": self.slab(-60, 60, -4, 4, z=0.22)}})
        p = max(d["places"], key=lambda p: p["m2"])
        self.assertEqual((p["change"], p["most_m"], p["most_on_road_m"]), ("floor_raised", 4.0, 0.2))
        self.assertTrue(0.2 < p["mean_m"] < 4.0)
        self.assertGreater(abs(self.at(p)[1]), 13)

    def test_a_building_on_the_road(self):
        street = {"skin": {"road": self.slab(-60, 60, 6, 14, z=0.02)}}
        for what, high in (("bldcol", 8.0), ("bld", 3.0), ("rail", 0.8)):
            for base in (0.0, 0.004, 0.1):
                there = {**street, "parts": {what: (box(3, high), (20, 10, Z + base)), "walkcol": self.slab(60, 61)}}
                d = self.versus(street, there)
                self.assertEqual(self.told(d), {"headroom_lost": (1, 36.0, 36.0)}, (what, base))
                self.assertLessEqual(d["places"][0]["room_m_b"], 0.1 if base else 0.0)
        d = self.versus({}, {"parts": {"bldcol": (box(3, 8.0), (20, 40, Z))}})         # (no floor on its roof)
        self.assertEqual(self.told(d), {"headroom_lost": (1, 36.0, 0.0)})
        self.assertEqual(self.told(self.versus(there, street)), {"headroom_gained": (1, 36.0, 36.0)})

    def test_what_becomes_of_a_floor(self):
        """The same faces as a building's: the next solid thing is at the floor's own height."""
        roof = self.slab(-5, 5, z=6)
        d = self.versus({"parts": {"deck": roof}}, {"parts": {"bld": roof}})
        self.assertEqual(next(p["above_next_m"] for p in d["places"] if p["change"] == "floor_lost"), 0.0)

    def test_cameras(self):
        """What was changed is in the middle of the picture, in both captures: ground deep under what it was, a deck high up with
        no floor beside it, and behind a wall."""
        x = np.arange(N) - N / 2
        dish = Z - np.clip(12 - np.hypot(*np.meshgrid(x - 20, x + 10)), 0, 5)
        d = self.versus({}, {"z": dish})
        self.assertEqual(d["places"][0]["most_m"], -5.0)
        for k in (0, 1):
            self.assertLess(self.seen(d["places"][0], k)[1], 1.0)
        d = self.versus({"parts": {"deck": self.slab(-3, 3, 7, 13, z=40)}}, {"parts": {"walkcol": self.slab(60, 61)}})
        self.assertEqual(self.seen(d["places"][0], 0)[0], "deck")
        self.assertLess(self.seen(d["places"][0], 0)[1], 1.0)
        walls = cdae.encode(np.array([(a, b, h) for a, b in ((-6, 3), (6, 3), (6, 17), (-6, 17)) for h in (0, 30)], float),
                            np.array([t for k in range(4) if k != 2 for t in ((2 * k, 2 * k + 1, (2 * k + 2) % 8), (2 * k + 1, (2 * k + 3) % 8, (2 * k + 2) % 8))]),
                            material="bne_bld_facade"), (0, 0, Z)
        d = self.versus({"parts": {"bld": walls}}, {"parts": {"bld": walls, "deck": self.slab(-2, 2, 8, 12, z=0.5)}})
        p = next(p for p in d["places"] if p["change"] == "floor_raised")
        self.assertEqual(self.seen(p, 1)[0], "deck")
        self.assertLess(self.seen(p, 1)[1], 1.5)
        self.assertNotIn("no_clear_view", p)
        # not from under the ground: it came up over the road by 8 m in b
        d = self.versus({"parts": {"deck": self.slab(-20, 20, z=2, thick=0.2)}}, {"z": np.full((N, N), Z + 8.0)})
        p = next(p for p in d["places"] if p["change"] == "floor_lost")
        self.assertEqual(p["no_clear_view"], "b")
        self.assertEqual(self.seen(p, 0)[0], "deck")
        # a house whose collision shape is smaller than it is drawn
        tall = {"bld": (box(4, 30), (0, 10, Z)), "bldcol": self.slab(60, 61)}
        d = self.versus({"parts": tall}, {"parts": {**tall, "deck": self.slab(-2, 2, 8, 12, z=0.5)}})
        self.assertEqual({p.get("no_clear_view") for p in d["places"]}, {"ab"})
        lid = {"bld": (box(6, 3), (0, 10, Z))}                                         # (nothing can look in)
        d = self.versus({"parts": lid}, {"parts": {**lid, "deck": self.slab(-2, 2, 8, 12, z=0.5)}})
        self.assertEqual({p.get("no_clear_view") for p in d["places"]}, {"ab"})

    def test_what_was_not_looked_at(self):
        deck = {"parts": {"deck": self.slab(124.5, 126.5, z=6)}}
        self.assertIn("2 triangles", surfaces.text(self.versus(deck, {})))
        d = self.versus(deck, {}, near=(LAT + 0.01, LON, 50.0))
        self.assertFalse(d["judged"])
        self.assertIn("NOTHING WAS JUDGED", surfaces.text(d))
        d = self.versus(deck, {}, near=(LAT, LON + 0.0014, 50.0))
        self.assertTrue(d["judged"])
        self.assertIn("the rest was not looked at", surfaces.text(d))

    def test_the_drawn_road(self):
        def skin(z, a=-20, b=20):
            return {"road": self.slab(a, b, 6, 14, z=z)}
        self.assertEqual(self.told(self.versus({"skin": skin(0.02)}, {"skin": skin(0.02, 0)})), {"road_lost": (1, 160.0, 160.0)})
        self.assertEqual(self.told(self.versus({"skin": skin(0.02)}, {"skin": skin(0.42)})), {"road_raised": (1, 320.0, 320.0)})
        # with its floor it is the floor that is told
        d = self.versus({"skin": skin(4.02), "parts": {"deck": self.slab(-20, 20, z=4)}}, {"skin": skin(4.42), "parts": {"deck": self.slab(-20, 20, z=4.4)}})
        self.assertEqual(self.told(d), {"floor_raised": (1, 400.0, 320.0), "headroom_gained": (1, 400.0, 0.0)})

    def test_narrow_and_small(self):
        """A strip half a metre wide is told on the road, and only counted off it."""
        deck, skin = self.slab(-20, 20, z=6), {"road": self.slab(-20, 20, 6, 14, z=6.02)}
        cut = {"deckCol1": self.slab(-20, 2, z=6), "deckCol2": self.slab(2.5, 20, z=6)}
        d = self.versus({"parts": {"deck": deck}, "skin": skin}, {"parts": {**cut, "deck": deck}, "skin": skin})
        self.assertEqual(self.told(d), {"floor_lost": (1, 4.0, 4.0)})
        self.assertEqual(d["too_small_m2"], 1.0)
        d = self.versus({"parts": {"deck": deck}}, {"parts": {**cut, "deck": deck}})
        self.assertEqual((d["places"], d["too_small_m2"]), ([], 5.0))

    def test_a_tile_on_its_way(self):
        """What a tile brings is not lost while that tile has not come, and is when the world says it has loaded."""
        cx, cy = geotiles.tile_of(LAT, LON)
        a = {"parts": {"deck": self.slab(-20, 20, z=6)}}
        d = self.versus(a, {"tiles": -1, "settled": False})
        self.assertEqual((d["places"], d["not_judged_m2"]), ([], 400.0))
        self.assertIn("400 m2 not judged", surfaces.text(d))
        d = self.versus({"tiles": -1, "settled": False}, a)
        self.assertEqual((d["places"], d["not_judged_m2"]), ([], 400.0))
        d = self.versus({**a, "tiles": 0}, {"tiles": -1})
        self.assertEqual(self.told(d)["floor_lost"], (1, 400.0, 0.0))

    def test_another_origin(self):
        a = {"parts": {"deck": self.slab(-20, 20, z=6)}}
        one = scene.Scene(self.made(**a))
        with mock.patch.object(sys.modules[__name__], "LON", LON + 0.0004):
            east = geodesy.EnuFrame(LAT, LON).geodetic_to_enu(LAT, LON - 0.0004, 0.0)[0]
            two = scene.Scene(self.made(parts={"deck": self.slab(-20 + east, 20 + east, z=6)}))
            gone = scene.Scene(self.made())
        self.assertNotEqual(one.origin, two.origin)
        d = surfaces.compare(one, two)
        self.assertEqual(d["places"], [])
        self.assertIn("different origins", d["notes"][0])
        d = surfaces.compare(one, gone)
        self.assertEqual(d["m2"]["floor_lost"]["places"], 1)
        self.assertAlmostEqual(d["m2"]["floor_lost"]["m2"], 400.0, delta=10)
        x, y = one.world_of(d["places"][0]["lat"], d["places"][0]["lon"])
        self.assertTrue(abs(x) < 2 and abs(y - 10) < 2, (x, y))

    def test_nothing_to_judge(self):
        w = self.world("none")
        w.add({"type": "hello", "sessionId": "s1"})
        d = surfaces.compare(scene.Scene(self.made()), scene.Scene(w.done()))
        self.assertFalse(d["judged"])
        self.assertIn("NOTHING WAS JUDGED", surfaces.text(d))

    def test_command(self):
        a, b = self.made(parts={"deck": self.slab(-20, 20, z=6)}), self.made()
        for args, told in (((), True), (("--near", f"{LAT},{LON},30"), True), (("--near", f"{LAT},{LON + 0.001},20"), False)):
            with contextlib.redirect_stdout(out := io.StringIO()):
                self.assertEqual(worldlab_main().main(["compare", a.path, b.path, *args]), 0)
            self.assertEqual("floor lost" in out.getvalue(), told)
            with contextlib.redirect_stdout(out := io.StringIO()):
                worldlab_main().main(["compare", a.path, b.path, "--json", *args])
            self.assertEqual("floor_lost" in json.loads(out.getvalue())["surfaces"]["m2"], told)


def worldlab_main():
    import importlib.util
    spec = importlib.util.spec_from_file_location("worldlab_main", ROOT / "tools" / "worldlab" / "__main__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class CaptureTest(Base):
    def test_repeat_profile_reuses_only_the_path_and_refuses_an_existing_folder(self):
        cache = os.path.join(self.tmp, "cache")
        with mock.patch.object(tempfile, "gettempdir", return_value=self.tmp):
            with capture.capture_user(cache, True) as first:
                Path(first, "game.txt").write_text("live")
                with self.assertRaisesRegex(SystemExit, "already exists"):
                    with capture.capture_user(cache, True):
                        self.fail("concurrent captures shared game files")
                with capture.capture_user(cache + "-other", True) as other:
                    self.assertNotEqual(other, first)
                self.assertEqual(Path(first, "game.txt").read_text(), "live")
            self.assertFalse(os.path.exists(first))
            with self.assertRaisesRegex(RuntimeError, "stopped"):
                with capture.capture_user(os.path.join(cache, "."), True) as second:
                    self.assertEqual(second, first)
                    self.assertEqual(os.listdir(second), [])
                    raise RuntimeError("stopped")
            self.assertFalse(os.path.exists(first))
            os.mkdir(first)
            Path(first, "keep").touch()
            with self.assertRaisesRegex(SystemExit, "already exists"):
                with capture.capture_user(cache, True):
                    self.fail("reused a pre-existing directory")
            self.assertTrue(Path(first, "keep").exists())

    def test_repeat_profile_is_opt_in_and_needs_a_persistent_cache(self):
        cli = worldlab_main()
        args = ["capture", "--pack", "test.zip", "--out", self.tmp]
        self.assertFalse(cli.parser().parse_args(args).repeat_profile)
        with self.assertRaisesRegex(SystemExit, "repeat-profile"):
            cli.do_capture(cli.parser().parse_args(args + ["--repeat-profile"]))

    def test_folders_it_will_not_touch(self):
        out = os.path.join(self.tmp, "out")
        with self.assertRaises(SystemExit):
            capture.check_folders(os.path.expanduser(capture.PLAYER_CACHE), out)
        with self.assertRaises(SystemExit):
            capture.check_folders(os.path.join(self.tmp, "c"), os.path.expanduser(capture.PLAYER_CACHE + "/x"))
        os.makedirs(out)
        mine = os.path.join(out, "notes.txt")
        Path(mine).write_text("mine")
        for force in (False, True):
            with self.assertRaises(SystemExit):
                capture.check_folders(os.path.join(self.tmp, "c"), out, force)
        Path(out, "meta.json").write_text("{}")
        Path(out, "blobs").mkdir()
        with self.assertRaises(SystemExit):
            capture.check_folders(os.path.join(self.tmp, "c"), out)
        capture.check_folders(os.path.join(self.tmp, "c"), out, True)
        self.assertEqual(os.listdir(out), ["notes.txt"])

    def test_the_recorder_reads_only_the_session_folder(self):
        w = self.world()
        secret = os.path.join(self.tmp, "secret.txt")
        Path(secret).write_text("no")
        w.add({"type": "x", "path": capture.VFS + "../../../secret.txt"})
        w.rec.close()
        self.assertEqual(os.listdir(w.rec.blobs), [])
        self.assertEqual(w.rec.missing, 1)

    def player(self, sent, **kw):
        return capture.Player(SimpleNamespace(send=sent.append), SimpleNamespace(add=lambda *a: None, start=lambda: None),
                              SimpleNamespace(**kw), capture.Settings(capture.SERVER))

    def test_post_drive_wait_respects_global_timeout_and_can_extend_past_two_minutes(self):
        cli = worldlab_main()
        args = ["capture", "1", "2", "--out", self.tmp, "--drive", "1"]
        self.assertEqual(cli.parser().parse_args(args).settle_after_drive, 120)
        for invalid in ("-1", "inf", "nan"):
            with self.assertRaisesRegex(SystemExit, "settle-after-drive"):
                cli.do_capture(cli.parser().parse_args(args + ["--settle-after-drive", invalid]))
        for wait, timeout, speed, expected in [(3, 10, 0, 4), (300, 200, 1, 200), (300, 500, 1, 301)]:
            t = [0.]
            player = self.player([], drive_at=0, drive_s=1, speed=speed, heading=0, stop_after=None,
                                 timeout=timeout, settle_after_drive=wait)
            player.now = lambda: t[0]
            player.rec.last_file = 0
            player.pose = player.follow = lambda *args: None

            def tick(timeout):
                t[0] += 1
                raise TimeoutError

            player.recv = tick
            with (mock.patch.object(capture, "session_tool", return_value=SimpleNamespace(
                    loaded=lambda progress: False, QUIET_S=1)),
                  mock.patch.object(capture.time, "monotonic", side_effect=lambda: t[0])):
                self.assertFalse(player.run())
            self.assertEqual(t[0], expected)

    def test_skin_receipts_only_after_the_files_were_recorded(self):
        w = self.world()
        token = "c0ffeedecaf12345"
        msg = dict(type="roads_skin", key=centre_key(), anchorId=1, skinReceipt=token,
                   path=capture.VFS + "missing.json")
        player = self.player([])
        player.rec, player.c.recv = w.rec, lambda timeout: msg
        player.recv(1)
        self.assertFalse(player.skin_receipts)
        msg["path"] = w.file(b"{}", "json")
        player.recv(1)
        self.assertEqual(player.skin_receipts, {(1, centre_key()): token})
        w.rec.close()

    def test_the_player_answers_a_generation_swap(self):
        sent = []
        self.player(sent).on({"type": "swap_end", "gen": 3})
        self.assertEqual(sent, [{"type": "swap_done", "gen": 3, "ok": True}])

    def test_the_teleport_is_the_mods(self):
        """core.lua teleportTo: the origin on its grid, the car's place and the first block in that frame."""
        self.assertEqual(capture.snap_anchor(39.2834, -76.5934), (39.28, -76.59))
        self.assertEqual(capture.snap_anchor(69.6512, 179.999), (69.65, -180.0))      # (the longitude's step is 0.02 there)
        lua = (LUA / "geodesy.lua").read_text(encoding="utf-8")
        self.assertIn("M.SNAP_DEG = 0.01\nM.SNAP_MAX_LAT = 85.0\n", lua)
        follow = (LUA / "follow.lua").read_text(encoding="utf-8")
        for big, tag in ((True, "1024"), (False, "512")):
            said = [lua_number(re.search(rf"^M\.{n}_{tag} = (\d+ - M\.EDGE\S+|[\d.]+)", follow, re.M).group(1),
                               {"M.EDGE_MARGIN_1024": 600, "M.EDGE_MARGIN_512": 250})
                    for n in ("GRID", "PREPARE_DIST", "COMMIT_DIST", "REACH", "LOOKAHEAD_S", "MIN_LEAD")]
            self.assertEqual(tuple(said), capture.FOLLOW[big])
        self.assertEqual([capture.follow_target(*a) for a in ((0, 0), (300, -70), (0, 0, 20, 0), (0, 0, 0, 100))],
                         [(0.0, 0.0), (256.0, -128.0), (256.0, 0.0), (0.0, 256.0)])
        sent = []
        p = self.player(sent, lat=39.2834, lon=-76.5934, timeout=1)
        p.wait = lambda types, *a: {"type": types[0], "anchorId": 1, "lat": 39.28, "lon": -76.59, "squareSize": 1, "blockSize": 1024}
        p.begin({"type": "hello"})
        ask = next(m for m in sent if m["type"] == "prepare_anchor")
        self.assertEqual((ask["lat"], ask["lon"], ask["cx"], ask["cy"]), (39.28, -76.59, -256.0, 384.0))
        np.testing.assert_allclose([ask["px"], ask["py"]], [p.x, p.y])
        np.testing.assert_allclose([p.x, p.y], [-293.4, 377.5], atol=1.0)

    def test_follow_does_not_request_an_extra_block_while_approaching_the_new_centre(self):
        sent = []
        p = self.player(sent)
        p.aid, p.block = 1, (0., 384., 1024.)
        p._origin = lambda *args: False
        # 24 m/s north, just committed the block at y=384. A symmetric distance
        # check alone requests y=512, even though the player is driving into 384.
        for p.y in (249., 256., 384., 512.):
            p.follow(0., 24.)
        self.assertFalse(sent)
        p.y = 513.
        p.follow(0., 24.)
        self.assertEqual([m["cy"] for m in sent], [768.])
        self.assertTrue(capture.centre_ahead(0, 0, 0, 3, 0, 384))
        for args in ((0, 2, 0, 384), (0, -24, 0, 384), (24, 0, 0, 384),
                     (0, 51.2, 0, 384), (0, 24, 0, 385), (0, 24, 0, 384, True)):
            self.assertFalse(capture.centre_ahead(0, 0, *args))

    def test_the_origin_moves_as_the_mods(self):
        """rebase.lua: asked for 300 m before the distance, shown at it, asked again 5 s after an error, and again when
        the block that came is not round the car."""
        lua = (LUA / "rebase.lua").read_text(encoding="utf-8")
        self.assertEqual([float(capture._lua_assigned(lua, n)) for n in ("PREFETCH_MARGIN", "RETRY_S", "LATENCY_S", "LEAD_EXTRA_S", "STALE_DIST_1024",
                                                                         "STALE_DIST_512", "KEEP_EDGE_512")],
                         [capture.REBASE_ASK_M, capture.RETRY_S, 1.0, capture.REBASE_LEAD_S, capture.STALE_M[True], capture.STALE_M[False],
                          capture.KEEP_EDGE_M])
        import geodesy
        sent, clock = [], [100.0]
        p = self.player(sent)
        p.aid, p.anchor, p.block = 1, geodesy.EnuFrame(LAT, LON), (14592.0, 0.0, 1024.0)

        def go(x, dt=1.0):
            p.x = x
            clock[0] += dt
            p.follow(30.0, 0.0)
            return [m for m in sent if m.get("purpose") == "rebase"]

        def ready(ask, **terrain):
            t = {"cx": ask["cx"], "cy": ask["cy"], "size": 1024, "squareSize": 1, **terrain}
            p.on({"type": "anchor_ready", "requestId": ask["requestId"], "anchorId": 2, "lat": ask["lat"], "lon": ask["lon"], "terrain": t})
        with mock.patch.object(capture.time, "monotonic", lambda: clock[0]):
            self.assertEqual(go(14699.0), [])
            ask, = go(14701.0)
            self.assertEqual((ask["lat"], ask["lon"]), capture.snap_anchor(ask["lat"], ask["lon"]))
            p.on({"type": "anchor_error", "requestId": ask["requestId"]})
            self.assertEqual(len(go(14750.0, 4.0)), 1)
            ask = go(14780.0, 1.5)[1]
            ready(ask)
            self.assertEqual((len(go(14999.0)), p.aid), (2, 1))
            go(15001.0)
            self.assertEqual(p.aid, 2)
            self.assertLess(max(abs(p.x - ask["cx"]), abs(p.y - ask["cy"])), 260)
            self.assertIn({"type": "commit_anchor", "anchorId": 2}, sent)
            p.aid, p.anchor, p.block = 3, geodesy.EnuFrame(LAT, LON), (14592.0, 0.0, 1024.0)
            p.y = 0.0
            ask = go(14800.0)[2]
            ready(ask, cx=ask["cx"] + 1024.0)
            go(15001.0)
            self.assertEqual((p.aid, len(go(15002.0))), (3, 4))

    def test_only_settings_a_capture_reads(self):
        def of(**given):
            return capture.Settings(capture.SERVER, given)
        s = of(quality="ultra", terrainDetail="low")
        self.assertEqual((s.after_hello()[-1]["buildingScale"], s.after_hello()[-1]["lodScale"]), (1.5, 0.75))
        self.assertEqual(s.given, {"quality": "ultra", "terrainDetail": "low"})
        user = tempfile.mkdtemp(dir=self.tmp)
        of(quality="low").write(user)
        with open(os.path.join(user, "settings", "beamngEarth.json"), encoding="utf-8") as f:
            self.assertEqual({k: v for k, v in json.load(f).items() if k in ("groundGrid", "viewDistanceKm", "quality")},
                             {"groundGrid": "2", "viewDistanceKm": 40, "quality": "low"})
        with mock.patch("sys.stderr", io.StringIO()) as said:
            self.assertEqual([of(**{k: v}).values[k] for k, v in (("rebaseDistance", "50"), ("rebaseDistance", 9e9), ("viewDistanceKm", 0), ("lodPx", 9))],
                             [2000, 16000, 1, 8])
        self.assertIn("out of the mod's range", said.getvalue())
        for bad in ({"quality": "auto"}, {"quality": "custom"}, {"clouds": "false"}, {"trees": "low"}, {"lodPx": "nan"},
                    {"seasonDate": "13-01"}, {"viewDistanceKm": 20, "viewDistanceMode": "horizon"}, {"expWinter": "false", "expLeafCycle": "true"},
                    {**capture.STEADY, "expLocalSnow": "true"}, {"roadSigns": "false", "expNlRoadSigns": "true"}):
            with self.assertRaises(SystemExit):
                of(**bad)
        self.assertEqual(of(teleportPriority="true").given, {"teleportPriority": True})     # (the server reads it, no game needed)
        self.assertEqual(of(expWinter="true", expLocalSnow="true").given, {"expWinter": True, "expLocalSnow": True})
        with mock.patch("sys.stderr", io.StringIO()) as said:                   # (alone it would do nothing)
            self.assertEqual(of(viewDistanceKm=20).after_hello()[-1]["viewM"], 20000)
            self.assertEqual(of(quality="high", viewDistanceKm=20).given["viewDistanceMode"], "fixed")
        self.assertIn("viewDistanceMode set to fixed", said.getvalue())
        self.assertEqual(of(quality="low", viewDistanceKm=20).after_hello()[-1]["viewM"], 20000)

    def test_the_settings_are_a_new_players(self):
        s = capture.Settings(capture.SERVER)
        out = {m["type"]: m for m in s.after_hello()}
        self.assertEqual(out["graphics"], {"type": "graphics", "lodScale": 1.0, "treeScale": 1.0, "buildingScale": 1.0, "photoPx": 2048,
                                           "viewM": 0, "lodPx": 0, "rimSkirt": False})
        self.assertTrue(out["direction_signs"]["on"] and out["road_signs"]["on"] and out["town_signs"]["on"])
        self.assertFalse(s.values["expRoadRevamp"])
        core = (LUA / "core.lua").read_text(encoding="utf-8")
        for t in out:
            self.assertIn(f"type = '{t}'", core)
        quick = capture.Settings(capture.SERVER, {"viewDistanceMode": "fixed", "viewDistanceKm": "8", "terrainDetail": "high"})
        self.assertEqual((quick.after_hello()[-1]["viewM"], quick.after_hello()[-1]["lodScale"]), (8000, 1.3))
        for bad in ({"noSuch": "1"}, {"terrainDetail": "huge"}, {"roadSigns": "3"}, {"viewDistanceKm": "far"}):
            with self.assertRaises(SystemExit):
                capture.Settings(capture.SERVER, bad)

    def capture_args(self, *argv, run=False):
        """The command line's own parse of `capture LAT LON ... argv`; run: and the capture."""
        a = worldlab_main().parser().parse_args(["capture", str(LAT), str(LON), "--out", os.path.join(self.tmp, "out"),
                                                 "--cache", os.path.join(self.tmp, "cache"), *argv])
        return capture.capture(a) if run else a

    def test_the_command_lines_settings(self):
        def of(*argv):
            return capture.Settings(capture.SERVER, capture.chosen(self.capture_args(*argv)))
        quick = {"viewDistanceMode": "fixed", "viewDistanceKm": capture.QUICK_VIEW_KM}
        self.assertEqual(of().given, {})
        self.assertEqual(of("--quick").given, quick)
        self.assertEqual(of("--quick").after_hello()[-1]["viewM"], capture.QUICK_VIEW_KM * 1000)
        self.assertEqual(of("--quick", "--setting", "viewDistanceMode=horizon").after_hello()[-1]["viewM"], 0)
        self.assertEqual(of("--steady").given, capture.STEADY)
        self.assertEqual(of("--steady", "--revamped-roads", "--setting", "seasonDate=07-01").given,
                         {**capture.STEADY, "seasonDate": "07-01", "expRoadRevamp": True})
        for gb, want in ((64, "4"), (17, "4"), (8, None), (12, None)):          # (Max RAM is only ever lowered)
            with mock.patch("sys.stderr", io.StringIO()) as said:
                self.assertEqual(of("--small", "--env", f"BNGE_TOTAL_GB={gb}").given, {**quick, **({"maxRamGb": want} if want else {})}, gb)
                self.assertEqual("left at auto" in said.getvalue(), want is None)
        self.assertEqual(of("--small", "--env", "BNGE_TOTAL_GB=64", "--setting", "maxRamGb=6").given["maxRamGb"], "6")
        other = tempfile.mkdtemp(dir=self.tmp)                                  # (another checkout's own rule)
        for mb, want in ((2000.0, None), (9000.0, "4")):
            Path(other, "budget.py").write_text(f"def limit_mb(setting): return {mb}", encoding="utf-8")
            self.assertEqual(capture.small_ram(other, {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}), want)

    def test_the_switches_are_a_players(self):
        """start.py's own code puts the switches into the server's environment; one set by hand stays."""
        import experimental
        clean = {k: v for k, v in os.environ.items() if not k.startswith("BNE_")}
        for given, extra in (({}, {}), ({"expRoadRevamp": True}, {"BNE_WINTER": "off"})):
            user = tempfile.mkdtemp(dir=self.tmp)
            capture.Settings(capture.SERVER, given).write(user)
            env, ids, release, _why = capture.server_env(capture.SERVER, user, dict(clean, BNGE_OVERTURE_RELEASE="2026-10-21.0", **extra),
                                                         ["--cache-dir", self.tmp, "--offline"])
            self.assertEqual((release, env["BNGE_OVERTURE_RELEASE"]), ("2026-10-21.0",) * 2)
            want = experimental.apply(dict(extra), user)
            self.assertEqual(ids, want)
            self.assertEqual("expRoadRevamp" in ids, bool(given))
            self.assertEqual(env.get("BNE_ROADSYS"), "surface" if given else None)
            self.assertEqual(env["BNE_WINTER"], extra.get("BNE_WINTER", "on"))
            self.assertNotIn("BNGEARTH_RESTARTABLE", env)
        # (the release's pick is told --extra's options too: --offline among them asks no network)
        with mock.patch.object(capture.subprocess, "run", side_effect=RuntimeError("not run")) as run, self.assertRaises(RuntimeError):
            self.capture_args("--extra=--offline", run=True)
        self.assertEqual(run.call_args_list[0].args[0][-3:], ["--cache-dir", os.path.join(self.tmp, "cache"), "--offline"])
        # (the release as start.py picks it: offline with nothing kept, the build's own)
        import overturepick
        user = tempfile.mkdtemp(dir=self.tmp)
        capture.Settings(capture.SERVER, capture.STEADY).write(user)
        env, ids, release, why = capture.server_env(capture.SERVER, user, {k: v for k, v in clean.items() if k != "BNGE_OVERTURE_RELEASE"},
                                                    ["--cache-dir", self.tmp, "--offline"])
        self.assertEqual((release, env["BNGE_OVERTURE_RELEASE"], bool(why)), (overturepick.RELEASE, overturepick.RELEASE, True))
        self.assertEqual({i for i in ids if re.search("Winter|Wet|Snow|Leaf|RoadState", i)}, set())       # (--steady)
        self.assertEqual(capture.switches_of({"BNE_A": "1", "BNE_X_TOKEN": "s", "PATH": "p"}), {"BNE_A": "1", "BNE_X_TOKEN": "(set)"})
        plain = {"A": "1", "BNE_UNDERPASS": "on", "BNE_ROAD_PASSAGE": "off", "PATH": "/bin", "BNE_PATCH": "1", "URL": "https://a.example/x@2"}
        hidden = {"my_password": "s", "X_AUTH": "s", "CREDS": "s", "cookie": "s", "GH_PAT": "s", "https_proxy": "s", "URL": "http://me:pw@a.example/"}
        self.assertEqual(capture.without_secrets(plain), plain)
        self.assertEqual(capture.without_secrets(hidden), dict.fromkeys(hidden, "(set)"))
        self.assertEqual(capture.options_without_secrets(["--trees", "off", "--api-key", "s", "--auth=s", "--url", "http://me:pw@a", "--season=fall"]),
                         ["--trees", "off", "--api-key", "(set)", "--auth=(set)", "--url", "(set)", "--season=fall"])

    def test_the_commit_and_what_is_not_in_it(self):
        root = os.path.join(self.tmp, "repo")
        for d in ("server", "docs"):
            os.makedirs(os.path.join(root, d))
            Path(root, d, "a.txt").write_text("a")

        def git(*a):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", "-C", root, *a],
                           check=True, capture_output=True)
        git("init", "-q")
        git("add", "-A")
        git("commit", "-q", "-m", "a")
        server = os.path.join(root, "server")
        state = capture.git_state(server)
        self.assertRegex(state["commit"], r"^[0-9a-f]{40}$")
        Path(root, "docs", "a.txt").write_text("b")
        self.assertEqual(capture.git_state(server), {**state, "dirty": False})
        self.assertTrue(capture.git_state(server, ("docs",))["dirty"])
        Path(server, "a.txt").write_text("b")
        self.assertEqual(capture.git_state(server), {**state, "dirty": True})

    def test_an_older_captures_secrets_are_not_shown(self):
        cap = self.sound().done()
        path = os.path.join(cap.path, "meta.json")
        meta = {**cap.meta, "env": {"GH_PAT": "hush"}, "switches": {"BNE_SRC": "http://me:hush@a.example"}, "extra": ["--auth=hush"]}
        Path(path).write_text(json.dumps(meta), encoding="utf-8")
        old = scene.Capture(cap.path)
        other = self.sound("other").done()
        self.assertNotIn("hush", json.dumps([report.build(old), report.compare(old, other)], default=str))
        self.assertIn("GH_PAT", json.dumps(report.build(old), default=str))

    def test_extra_cannot_name_the_players_cache(self):
        for bad in ("--cache-dir=/x", "--cache-d", "--user-dir", "--port=1"):
            with self.assertRaises(SystemExit):
                capture.check_extra(["--off", bad])
        capture.check_extra(["--trees", "off", "--season", "fall"])

    def test_shutdown_skips_exited_workers_and_vanished_threads(self):
        import netclient

        def children(path):
            if path.endswith("/17/children"):
                return io.StringIO("23 24 ")
            raise FileNotFoundError(path)

        with mock.patch.object(os, "listdir", return_value=["15", "16", "17"]), \
                mock.patch("builtins.open", children):
            self.assertEqual(netclient._children(15), [23, 24])
        for state, live in (("R", True), ("S", True), ("Z", False), ("X", False)):
            with mock.patch("builtins.open", mock.mock_open(read_data=f"23 (worker) pool) {state} 1")):
                self.assertEqual(netclient._running(23), live)

    @unittest.skipUnless(os.path.isdir("/proc/self/task"), "Linux only")
    def test_usage_counts_workers_of_any_thread_and_ended_ones(self):
        import netclient
        code = ("import subprocess, sys, threading\n"
                "def go():\n"
                "    subprocess.run([sys.executable, '-c', 'import time\\nt = time.process_time() + 0.6\\n"
                "while time.process_time() < t: pass\\nprint(1, flush=True)\\ninput()'])\n"
                "    print(2, flush=True)\n"
                "    input()\n"
                "t = threading.Thread(target=go); t.start(); t.join()\n")
        p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        try:
            u = capture.Usage(p.pid, os.devnull, time.monotonic)
            self.assertEqual(p.stdout.readline(), "1\n")
            busy = u.sample()
            if os.path.exists(f"/proc/{p.pid}/task/{p.pid}/children"):
                # WorldLab must wait for the same worker before deleting the session.
                worker, = netclient._children(p.pid)
                self.assertTrue(netclient._running(worker))
            p.stdin.write("\n")
            p.stdin.flush()
            self.assertEqual(p.stdout.readline(), "2\n")
            after = u.sample()
            self.assertEqual(netclient._children(p.pid), [])
        finally:
            p.kill()
            p.stdin.close()
            p.wait(10)
        self.assertEqual((busy["procs"], after["procs"]), (2, 1))
        self.assertGreaterEqual(busy["cpu_s"], 0.5)
        self.assertGreaterEqual(after["cpu_s"], busy["cpu_s"])
        self.assertTrue(0 < busy["pss_mb"] <= busy["rss_mb"])


class ViewTest(Base):
    def setUp(self):
        super().setUp()
        w = self.sound()
        slot = w.file(box(5, 9), name="slot_00002.cdae")
        key = centre_key()
        w.add({"type": "roads_tile", "anchorId": 1, "key": key, "slots": {"bld": [slot, 2]},
               "data": {"bld": {"shape": V + "gone.cdae", "pos": local(key, 30, 40, Z), "pivot": Z}}})
        self.sc = scene.Scene(w.done())
        self.srv = replay.serve(self.sc)
        self.port = self.srv.server_address[1]
        t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def ask(self, path, host=None, **headers):
        s = socket.create_connection(("127.0.0.1", self.port), 10)
        self.addCleanup(s.close)
        head = {"Host": host or f"127.0.0.1:{self.port}", **headers}
        s.sendall((f"GET {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in head.items()) + "\r\n").encode())
        f = s.makefile("rb")
        status, size = int(f.readline().split()[1]), 0
        while (line := f.readline().strip()):
            if line.lower().startswith(b"content-length:"):
                size = int(line.split(b":")[1])
        return status, f.read(size), s, f

    def test_only_its_own_page_and_files(self):
        self.assertEqual(self.ask("/index.html")[0], 200)
        self.assertEqual(self.ask("/")[0], 302)
        self.assertEqual(self.ask("/index.html", host="evil.example")[0], 403)
        up = {"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Key": "eA=="}
        self.assertEqual(self.ask("/ws", **up)[0], 403)
        self.assertEqual(self.ask("/ws", Origin="http://evil.example", **up)[0], 403)
        for p in ("/../Cargo.toml", "/%2e%2e/Cargo.toml", "/data/../meta.json", "/data/%2e%2e%2fmeta.json"):
            self.assertEqual(self.ask(p)[0], 404, p)

    def test_the_page_is_given_the_world(self):
        key = base64.b64encode(b"0123456789abcdef").decode()
        origin = f"http://127.0.0.1:{self.port}"
        status, _, s, f = self.ask("/ws", Upgrade="websocket", Connection="Upgrade", Origin=origin, **{"Sec-WebSocket-Key": key})
        self.assertEqual(status, 101)

        def send(m):
            d, mask = json.dumps(m).encode(), b"\x01\x02\x03\x04"
            s.sendall(bytes([129, 128 | 126]) + struct.pack(">H", len(d)) + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(d)))

        def recv():
            n = f.read(2)[1]
            n = struct.unpack(">H", f.read(2))[0] if n == 126 else struct.unpack(">Q", f.read(8))[0] if n == 127 else n
            return json.loads(f.read(n))
        self.assertEqual(recv()["type"], "_connected")
        send({"type": "hello", "pad": "x" * 200})
        hello = recv()
        self.assertEqual((hello["type"], hello.get("mapPort")), ("hello", None))
        send({"type": "prepare_anchor", "requestId": 7, "lat": 0.0, "lon": 0.0, "purpose": "teleport", "pad": "x" * 200})
        self.assertEqual(recv()["type"], "anchor_error")
        send({"type": "prepare_anchor", "requestId": 8, "lat": LAT, "lon": LON, "purpose": "teleport", "pad": "x" * 200})
        ready = recv()
        self.assertEqual((ready["type"], ready["requestId"]), ("anchor_ready", 8))
        got = []
        while (m := recv())["type"] != "status":
            got.append(m)
        self.assertEqual({k for m in got if m["type"] == "far_swap" for k in m["add"]}, {f"3_{i}_0" for i in range(4)})
        tile = next(m for m in got if m["type"] == "roads_tile" and m["key"] == centre_key())
        self.assertNotIn("slots", tile)
        for p in (tile["data"]["bld"]["shape"], ready["terrain"]["heightmap"]):
            status, body, *_ = self.ask("/data/" + p[len(capture.VFS):])
            self.assertEqual(status, 200)
            if p.endswith(".cdae"):         # (as the page reads it: not compressed; the pooled file's content)
                self.assertFalse(cdae.is_packed(body))
                self.assertAlmostEqual(np.ptp(scene.decode_shape(body).pos[:, 2]), 9.0, 3)

    def test_photos_the_page_can_read(self):
        head = bytearray(148)
        head[:4], head[84:88], head[128:132] = b"DDS ", b"DX10", struct.pack("<I", 72)
        got = replay.plain_dds(bytes(head) + b"12345678")
        self.assertEqual((len(got), got[84:88], got[128:]), (136, b"DXT1", b"12345678"))


class PrTest(Base):
    """`worldlab pr`: which two commits, what of a change it can judge, and that nothing but a judged world passes."""
    ROAD, drive, tunnel, grid = DriveTest.ROAD, DriveTest.drive, DriveTest.tunnel, DriveTest.grid
    plates, KERB = DriveTest.plates, {"parts": {"wall": DriveTest.KERB}}

    def git(self, *args):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        r = subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@localhost", *args], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def commit(self, **files):
        for name, body in files.items():
            path = Path(self.repo, name.replace("__", "/").replace("_dot_", "."))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def made(self):
        """A repository: dev, and a branch off it with one change of the server's."""
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        self.git("init", "-q", "-b", "dev")
        self.first = self.commit(server__a_dot_py="1", docs__x_dot_md="1")
        self.git("checkout", "-q", "-b", "mine")
        self.mine = self.commit(server__a_dot_py="2")

    def captured(self, *floors, **world):
        """A recording of drive()'s world, or of tunnel()'s with these floors, its block shaped for the roads (raw: not yet)."""
        n, raw, ground = len(os.listdir(self.tmp)), world.pop("raw", False), {k: world.pop(k) for k in ("paved", "masks") if k in world}

        more = world.pop("more", lambda w: None)

        def shaped(w):
            more(w)
            if not raw:
                w.add({"type": "terrain_refresh", "anchorId": 1, **w.block(*w.last, **ground)})
        (self.tunnel if floors else self.drive)(*floors, more=shaped, **world)
        return os.path.join(self.tmp, f"cap{n}")

    def pr(self, *worlds, packs=("p.zip",), out="out", **kw):
        """pr.run with these captures, two a pack, in place of the server's."""
        caps = iter(worlds)

        def capture_(pack_, sha, tree, side, path, timeout, say):
            self.assertEqual(Path(tree, "server", "a.py").read_text(), {self.first: "1"}.get(side["commit"], "2"))
            w = next(caps)
            if isinstance(w, Exception):
                raise w
            shutil.rmtree(path, True)
            shutil.copytree(w, path)
            return 1.0
        for p in packs:
            Path(self.tmp, p).write_bytes(b"x")
        a = SimpleNamespace(**{"base": "dev", "head": "HEAD", "pack": [os.path.join(self.tmp, p) for p in packs], "out": os.path.join(self.tmp, out),
                               "build": False, "no_pictures": True, "timeout": 1.0, **kw})
        with mock.patch.object(pr, "capture", capture_), contextlib.redirect_stderr(io.StringIO()):
            code, r = pr.run(a, root=self.repo)
        self.assertEqual(json.loads(Path(a.out, "report.json").read_text()), json.loads(json.dumps(r)))
        self.assertEqual((r["exit"], r["verdict"]), (code, pr.SAYS[code]))
        pr.text(r, a.out)
        self.assertFalse(os.path.exists(os.path.join(a.out, "checkouts")))
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        return code, r

    def test_the_base_is_where_the_change_left_it(self):
        self.made()
        self.git("checkout", "-q", "dev")
        later = self.commit(server__b_dot_py="other work")
        self.git("checkout", "-q", "mine")
        two = pr.sides("dev", "HEAD", self.repo)
        self.assertEqual((two["base"]["commit"], two["head"]["commit"], two["notes"]), (self.first, self.mine, []))
        self.assertEqual(pr.changed(self.first, self.mine, self.repo), {"world": ["server/a.py"]})
        # the branch took the later dev in, and only the remote's branch here has it
        self.git("update-ref", "refs/remotes/origin/dev", later)
        self.git("merge", "-q", "--no-edit", later)
        self.git("branch", "-f", "dev", self.first)
        two = pr.sides("dev", "HEAD", self.repo)
        self.assertEqual((two["base"]["commit"], two["base"]["ref"]), (later, "origin/dev"))
        self.assertEqual(two["notes"], [])
        # a fork's dev that has part of the change already
        self.git("update-ref", "refs/remotes/upstream/dev", self.first)
        self.assertRegex(pr.sides("dev", "HEAD", self.repo)["notes"][0], "held against origin/dev; since upstream/dev the head has .* more commit")
        for base, head, why in (("nope", "HEAD", "--base nope: no such commit"), ("dev", "nope", "--head nope: no such commit"), ("dev", "--all", "no such commit")):
            with self.assertRaisesRegex(pr.Unsure, why):
                pr.sides(base, head, self.repo)
        self.git("checkout", "-q", "--orphan", "alone")
        self.commit(server__a_dot_py="3")
        with self.assertRaisesRegex(pr.Unsure, "no commit in common"):
            pr.sides("dev", "HEAD", self.repo)

    def test_the_checkout_as_it_is(self):
        self.made()
        Path(self.repo, "server", "a.py").write_text("3")
        Path(self.repo, "server", "new.py").write_text("4")
        Path(self.repo, "stray.txt").write_text("5")
        before = self.git("status", "--porcelain"), self.git("rev-parse", "HEAD")
        self.assertRegex(pr.sides("dev", "HEAD", self.repo)["notes"][0], "not committed")
        two = pr.sides("dev", ".", self.repo)
        self.assertEqual(two["notes"][0], "1 new file not in git and in this: server/new.py")
        self.assertRegex(two["notes"][1], "1 new file not in git and not in this either: stray.txt")
        self.assertEqual(len(two["notes"]), 2)
        self.assertEqual(pr.sides("dev", ".", self.repo)["head"], two["head"])                # (the same files: the same commit)
        self.assertEqual(self.git("show", two["head"]["commit"] + ":server/a.py"), "3")
        self.assertEqual(pr.changed(self.first, two["head"]["commit"], self.repo), {"world": ["server/a.py", "server/new.py"]})
        self.assertEqual((self.git("status", "--porcelain"), self.git("rev-parse", "HEAD")), before)
        self.git("add", "stray.txt")                    # (staged: it is in)
        self.assertEqual(pr.sides("dev", ".", self.repo)["notes"], two["notes"][:1])
        self.assertEqual(self.git("show", pr.sides("dev", ".", self.repo)["head"]["commit"] + ":stray.txt"), "5")
        self.git("reset", "-q")
        self.git("checkout", "-q", "--", ".")
        # a file written again at the same size in the second of the index: git tells by the index's time that it has to look
        path = Path(self.repo, "server", "a.py")
        path.write_text("5")
        self.git("add", str(path))
        index = Path(self.repo, ".git", "index")
        with open(path, "r+") as f:
            f.write("7")
        for p in (path, index):
            os.utime(p, (path.stat().st_atime, int(index.stat().st_mtime)))
        time.sleep(1.1)
        self.assertEqual(self.git("show", pr.sides("dev", ".", self.repo)["head"]["commit"] + ":server/a.py"), "7")
        self.git("checkout", "-q", "HEAD", "--", ".")
        os.remove(os.path.join(self.repo, "server", "new.py"))
        self.assertEqual(pr.sides("dev", ".", self.repo)["head"]["commit"], self.mine)

    def test_what_a_file_reaches(self):
        lua = "mod/beamng_earth/lua/ge/extensions/beamngEarth/"
        for path, to in (("server/roads.py", "world"), ("server/earthfast.abi3.so", "world"), ("server/tests/test_a.py", None), ("docs/A.md", None),
                         (".cargo/config.toml", "kernel"), ("native/rust-toolchain.toml", "kernel"), (pr.CLIENT, "world"), (pr.PACKAGES, "packages"),
                         ("README.md", None), ("tools/worldlab/pr.py", None), ("native/roadsys/src/lib.rs", "kernel"), ("native/launcher/src/lib.rs", "kernel"), ("native/earthfast/README.md", None),
                         ("native/viewer/src/main.rs", None), (lua + "settings.lua", "world"), (lua + "roads.lua", "world"), (lua + "follow.lua", "game"), (lua + "rebase.lua", "world"),
                         ("mod/texture_sources/textures.json", "world"),
                         ("mod/beamng_earth/art/x.dds", "world"), ("mod/tests/test_a.lua", None), ("somewhere/new.txt", "world")):
            self.assertEqual(pr.reach(path), to, path)
        for path in (*pr._read_of_mod(), pr.CLIENT, pr.PACKAGES, pr.BUILDER):
            self.assertTrue((ROOT / path).is_file(), path)
        cargo = (ROOT / "native" / "earthfast" / "Cargo.toml").read_text()
        own = {f"native/{n}/" for n in re.findall(r'path\s*=\s*"\.\./(\w+)"', cargo)}
        self.assertEqual(set(pr.KERNEL), own | {"native/earthfast/"})

    def test_only_a_judged_world_passes(self):
        self.made()
        good, kerb = self.captured(), self.captured(**self.KERB)
        code, r = self.pr(good, good)
        self.assertEqual((code, r["places"][0]["why"], r["places"][0]["same_world"]), (pr.PASS, [], True))
        code, r = self.pr(good, kerb)
        self.assertEqual((code, r["places"][0]["verdict"]), (pr.FAULT, "new fault"))
        self.assertRegex(r["places"][0]["why"][0], "^1 new road error: blocked 1$")
        self.assertEqual(self.pr(kerb, kerb)[0], pr.PASS)               # (an old one)
        self.assertEqual(self.pr(kerb, good)[0], pr.PASS)
        late = self.captured()
        meta = json.loads(Path(late, "meta.json").read_text())
        Path(late, "meta.json").write_text(json.dumps({**meta, "settled": False}))
        for a, b in ((late, good), (good, late), (late, kerb)):
            code, r = self.pr(a, b)
            self.assertEqual(code, pr.UNSURE)
            self.assertRegex(r["places"][0]["why"][0], "^(base|head): the world did not settle")
        Path(late, "meta.json").write_text(json.dumps({**meta, "error": "RuntimeError: gone"}))
        self.assertEqual(self.pr(good, late)[0], pr.UNSURE)
        Path(late, "meta.json").write_text(json.dumps({**meta, "pack": {"file": "p", "sha256": "", "asked": ["example.com"], "asked_total": 1}}))
        self.assertEqual(self.pr(good, late)[0], pr.UNSURE)             # (it wanted what the pack has not)
        nothing = self.captured(near=None, tiles=0, nodes={k: [v[0] + 90, v[1] + 90, *v[2:]] for k, v in self.ROAD.items()})
        self.assertEqual(self.pr(good, nothing)[0], pr.UNSURE)
        self.assertEqual(self.pr(good, pr.Unsure("no capture: x"))[1]["places"][0]["why"], ["head: no capture: x"])
        code, r = self.pr(good, ValueError("odd"))
        self.assertEqual((code, r["places"][0]["why"]), (pr.UNSURE, ["the tool failed: ValueError: odd"]))
        code, r = self.pr(good, self.captured(raw=True))
        self.assertEqual(code, pr.UNSURE)
        self.assertRegex(r["places"][0]["why"][0], "^head: the terrain block is the first one")
        # more than one place: a fault anywhere is the change's, and one that was not judged is no pass
        two = {"packs": ("p.zip", "q.zip")}
        self.assertEqual(self.pr(good, late, good, kerb, **two)[0], pr.FAULT)
        self.assertEqual(self.pr(good, good, good, late, **two)[0], pr.UNSURE)
        self.assertEqual(self.pr(good, good, good, good, **two)[0], pr.PASS)

    def test_a_tunnel_that_lost_its_floor(self):
        self.made()
        code, r = self.pr(self.captured((-32, 32)), self.captured((-32, -10), (10, 32)), no_pictures=False)
        self.assertEqual(code, pr.FAULT, r["places"][0]["why"])
        self.assertIn("hole", r["places"][0]["why"][0])
        pics = r["places"][0]["pictures"]
        self.assertEqual([p["what"] for p in pics if p["what"] != "floor_lost"][:4], ["top", "driver", "driver_back", "hole"])
        self.assertEqual(sum(p["what"] == "tunnel_mouth" for p in pics), 2)
        self.assertTrue(all(p["changed"] > 0.003 for p in pics if p["what"] in ("hole", "tunnel_mouth")), pics)
        for p in pics:
            rows = 2 if p["what"] in ("hole", "floor_lost", "tunnel_mouth") else 1             # (the drawn road hides the hole: the solid world under it)
            with Image.open(p["path"]) as im:
                self.assertEqual(im.size, (2 * pr.SIZE[0] + pr.GAP, rows * pr.SIZE[1]))
        # the camera it names shows the same
        cap = scene.Scene(scene.Capture(r["places"][0]["captures"]["head"]))
        p = next(p for p in pics if p["what"] == "tunnel_mouth")
        eye, to, _ = scene.camera_at(cap, p["camera_head"])
        img = raster.picture(raster.draw_scene(cap, raster.View(eye, to, size=pr.SIZE)), cap)[0]
        drawn = np.asarray(Image.open(p["path"]))[40:pr.SIZE[1], pr.SIZE[0] + pr.GAP:]
        self.assertLess((np.abs(img[40:].astype(int) - drawn).max(2) > pr.OTHER).mean(), 0.03)

    def test_cameras_under_decks(self):
        over = {"parts": {"deck": (sheet(12), (0, 10, Z + 6))}}
        got = pr.views(scene.Scene(scene.Capture(self.captured(**over))))
        self.assertEqual([k for k, *_ in got], ["driver", "driver_back", "deck"])
        for _, _, eye, to in got[2:]:
            self.assertAlmostEqual(eye[2], Z + pr.SEAT_M, 1)
            self.assertAlmostEqual(abs(eye[0]), 24.0, 0)
            self.assertLess(abs(to[0]), abs(eye[0]))
        # a bridge with nothing but ground under it: from there
        low = self.grid(lambda x, y: Z - 8.0 * (np.abs(x) < 40))
        got = pr.views(scene.Scene(scene.Capture(self.captured(z=low, parts={"deck": self.plates(((-45, 45),), 0.0)}))))
        self.assertEqual([n for _, n, *_ in got], ["driver", "driver_back", "beside_deck"])
        self.assertAlmostEqual(got[2][2][2], Z - 6.0, 1)

    def test_what_it_does_not_try(self):
        self.made()
        for files, kw, why in (({"docs__x_dot_md": "2"}, {}, "nothing to judge"), ({"native__roadsys__a_dot_rs": "1"}, {}, "--build"),
                               ({"server__a_dot_py": "2"}, {"head": "gone"}, "no such commit")):
            self.git("checkout", "-q", "-B", "other", self.first)
            self.commit(**files)
            code, r = self.pr(**kw)
            self.assertEqual((code, r["places"]), (pr.UNSURE, []))
            self.assertRegex(r["why"][0], why)
        self.git("checkout", "-q", "mine")
        self.commit(**{"mod__beamng_earth__lua__x_dot_lua": "1"})
        good = self.captured()
        code, r = self.pr(good, good)
        self.assertEqual(code, pr.PASS)
        self.assertRegex(r["notes"][0], "1 changed file only the game runs")
        self.assertRegex(self.pr(packs=("p.zip", "../" + os.path.basename(self.tmp) + "/p.zip"))[1]["why"][0], "two packs of one name")
        other = os.path.join(self.tmp, "full")
        os.makedirs(other)
        Path(other, "mine.txt").write_text("x")
        with self.assertRaisesRegex(SystemExit, "not empty"):
            self.pr(out="full")
        self.assertEqual(os.listdir(other), ["mine.txt"])

    def test_other_packages_are_not_judged(self):
        """Both sides run with the packages installed here: a change of their versions is no pass, and a fault is still one."""
        self.made()
        good, kerb = self.captured(), self.captured(**self.KERB)
        self.commit(server__requirements_dot_txt="numpy>=9")
        code, r = self.pr(good, good)
        self.assertEqual((code, r["places"][0]["verdict"]), (pr.UNSURE, "pass"))
        self.assertRegex(r["why"][0], "^server/requirements.txt changed")
        self.assertEqual(self.pr(good, kerb)[0], pr.FAULT)
        self.git("checkout", "-q", "-B", "other", self.first)
        self.commit(server__requirements_dot_txt="numpy>=9")
        code, r = self.pr()
        self.assertEqual((code, r["places"], len(r["why"])), (pr.UNSURE, [], 2))

    def test_pictures_that_cannot_be_drawn(self):
        self.made()
        good, kerb = self.captured(), self.captured(**self.KERB)
        with mock.patch.object(pr, "pictures", side_effect=ValueError("odd")):
            for head, verdict in ((kerb, pr.FAULT), (good, pr.PASS)):
                code, r = self.pr(good, head, no_pictures=False)
                self.assertEqual((code, r["places"][0]["notes"][-1]), (verdict, "the pictures could not be drawn: ValueError: odd"))

    def test_an_error_that_comes_far_more_often(self):
        self.made()

        def world(n):
            path = self.captured()
            Path(path, "server.log").write_text("2026-01-02 03:04:05,678 ERROR x: tile failed\n" * n)
            return path
        for was, now, told in ((1, 10, True), (1, 9, False), (20, 199, False), (20, 200, True), (50, 1, False)):
            code, r = self.pr(world(was), world(now))
            self.assertEqual((code, [f"came {was} -> {now} times" in n for n in r["places"][0]["notes"]]), (pr.PASS, [True] * told), (was, now))

    def test_the_other_code_gets_no_keys(self):
        self.made()
        keys = {"MYSQL_PWD": "x", "AZURE_STORAGE_CONNECTION_STRING": "x", "ALL_PROXY": "me:pw@host:1", "DBPWD": "x", "DB_PW": "x", "GITHUBPAT": "x", "JWT": "x", "AZURE_SAS": "x", "SLACK_HOOK_URL": "x", "DATABASE_DSN": "x", "CONN": "Server=a;Password=b", "GIT_CONFIG_PARAMETERS": "'http.extraheader=x'",
                "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraheader", "GIT_CONFIG_VALUE_0": "x"}
        env = {**keys, "PWD": "/here", "OLDPWD": "/there", "GH_TOKEN": "t", "AWS_SECRET_ACCESS_KEY": "k", "SSH_AUTH_SOCK": "/s", "DB_URL": "db://me:pw@host/x", "http_proxy": "http://me:pw@host:1",
               "HTTPS_PROXY": "http://host:1", "NO_PROXY": "a.org", "BNE_UNDERPASS": "0", "GIT_DIR": "/g", "CARGO_HOME": "/c"}
        with mock.patch.dict(os.environ):
            for k in [k for k in os.environ if k.upper().endswith("PROXY")]:       # (this machine's own)
                del os.environ[k]
            os.environ.update(env)
            got = {k.upper(): v for k, v in pr.theirs().items() if k.upper() in {n.upper() for n in env}}
            self.assertEqual(got, {"NO_PROXY": "a.org", "BNE_UNDERPASS": "0", "CARGO_HOME": "/c", "HTTPS_PROXY": "http://host:1", "PWD": "/here", "OLDPWD": "/there"})
            # git still runs with it, and says which commit a capture is of
            with mock.patch.dict(os.environ, pr.theirs(), clear=True):
                self.assertEqual(capture.git_state(os.path.join(self.repo, "server"))["commit"], self.mine)
            # a capture and a build, the two that run it, are given that one
            given = []

            def child(cmd, everyone=False, env=None):
                given.append(env)
                return 9, "no"
            tree = os.path.join(self.tmp, "tree")
            os.makedirs(os.path.join(tree, "native", "earthfast"))
            with mock.patch.object(pr, "child", child):
                with self.assertRaisesRegex(pr.Unsure, "no capture"):
                    pr.capture("p.zip", "s", tree, {"commit": "a" * 40, "code": "1", "kernel": "x"}, os.path.join(self.tmp, "cap"), 5.0, lambda s: None)
                with self.assertRaisesRegex(pr.Unsure, "does not build"):
                    pr._build(tree, "a" * 40, os.path.join(self.tmp, "kernels", "key", "x.so"), lambda s: None)
            self.assertEqual(given, [pr.theirs(), {**pr.theirs(), "CARGO_TARGET_DIR": os.path.join(tree, "native", "earthfast", "target")}])
        said = os.path.join(self.tmp, "env")
        pr.child([sys.executable, "-c", "import os, sys; open(sys.argv[1], 'w').write(str('GH_TOKEN' in os.environ))", said],
                 env={k: v for k, v in os.environ.items() if k != "GH_TOKEN"})
        self.assertEqual(Path(said).read_text(), "False")

    def test_two_builds_at_once(self):
        """They share cargo's folder: the second waits for the first, and takes the kernel it made if it is the same one."""
        lock, order, name = threading.Lock(), [], "earthfast.pyd" if sys.platform == "win32" else "earthfast.abi3.so"

        def build(tree, commit, kept, say):
            self.assertTrue(lock.acquire(blocking=False), "two builds at once")
            order.append(commit[0])
            time.sleep(0.5)
            os.makedirs(os.path.dirname(kept))
            Path(kept).write_text(commit[0])
            lock.release()
        said, trees = [], {n: os.path.join(self.tmp, n) for n in ("a1", "a2", "b1")}
        for t in trees.values():
            os.makedirs(os.path.join(t, "server"))
        with mock.patch.object(pr, "KERNEL_CACHE", os.path.join(self.tmp, "kernels")), mock.patch.object(pr, "_build", build), \
                mock.patch.object(pr, "git", side_effect=lambda *a, **k: a[-1]), mock.patch.object(pr.shutil, "which", side_effect=lambda n: n if n == "cargo" else None):
            with ThreadPoolExecutor(3) as pool:
                made = [f.result(30) for f in [pool.submit(pr.build_kernel, t, n[0] * 40, said.append) for n, t in trees.items()]]
        self.assertEqual(sorted(order), ["a", "b"])
        self.assertEqual({n: Path(t, "server", name).read_text() for n, t in trees.items()}, {"a1": "a", "a2": "a", "b1": "b"})
        self.assertEqual((made[0] == made[1], made[0] == made[2]), (True, False))
        self.assertIn(len(said), (1, 2))                # (each that waited says so once)
        with mock.patch.dict(sys.modules, {"fcntl": SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=mock.Mock(side_effect=OSError(errno.ENOLCK, "no locks")))}):
            if os.name == "posix":
                with self.assertRaisesRegex(OSError, "no locks"), pr.alone(self.tmp, said.append):
                    pass

    def test_a_kernel_hangs_on_its_builder_and_a_capture_on_the_kernel(self):
        self.made()
        flags = {"native__roadsys__a_dot_rs": "1", "tools__build_native_dot_py": "1"}
        for change, same in (({"docs__x_dot_md": "3"}, True), ({"tools__build_native_dot_py": "2"}, False),
                             ({"native___dot_cargo__config_dot_toml": "2"}, False), ({"rust-toolchain": "2"}, False), ({"native__roadsys__a_dot_rs": "2"}, False)):
            self.git("checkout", "-q", "-B", "other", self.mine)
            one, two = self.commit(**flags), self.commit(**change)

            def build(tree, commit, kept, say):
                os.makedirs(os.path.dirname(kept))
                Path(kept).write_text(commit)
            with mock.patch.object(pr, "KERNEL_CACHE", os.path.join(self.tmp, "kernels")), mock.patch.object(pr, "_build", build), \
                    mock.patch.object(pr.shutil, "which", side_effect=lambda n: n if n == "cargo" else None):
                keys = [pr.build_kernel(self.repo, c, lambda s: None) for c in (one, two)]
                run, version = subprocess.run, "2"

                def rustc(cmd, **kw):
                    return SimpleNamespace(stdout=version) if cmd[0] == "rustc" else run(cmd, **kw)
                with mock.patch.object(pr.shutil, "which", return_value="x"), mock.patch.object(pr.subprocess, "run", rustc):
                    other = pr.build_kernel(self.repo, one, lambda s: None)
                    version = "3"
                    self.assertEqual(len({keys[0], other, pr.build_kernel(self.repo, one, lambda s: None)}), 3)
                    # --out in the kernels' own folder: it does not wait for itself
                    version = "4"
                    with pr.alone(pr.KERNEL_CACHE):
                        pr.build_kernel(self.repo, one, self.fail)
            self.assertEqual(keys[0] == keys[1], same, change)
            shutil.rmtree(os.path.join(self.tmp, "kernels"))
            self.git("clean", "-qfd")
        good = self.captured()
        with mock.patch.object(pr, "build_kernel", side_effect=["k1", "k2"]):
            two = self.pr(good, good, build=True)[1]
        self.assertEqual((two["base"]["kernel"], two["head"]["kernel"]), ("built k1", "built k2"))

    def test_an_older_kernel_is_not_taken_for_the_new_one(self):
        """The builder takes what lies in target/fast, also when cargo was set to put the new one somewhere else."""
        tree, kernels = os.path.join(self.tmp, "tree"), os.path.join(self.tmp, "kernels")
        os.makedirs(os.path.join(tree, "native", "earthfast"))
        old = [Path(kernels, "target", "fast", n) for n in ("libearthfast.so", "earthfast.dll", "libearthfast.dylib")]
        old[0].parent.mkdir(parents=True)
        for p in old:
            p.write_text("old")

        def child(cmd, everyone=False, env=None):
            self.assertEqual([p.exists() for p in old], [False] * 3)
            self.assertNotIn("CARGO_BUILD_TARGET", env)
            return 1, "no"
        with mock.patch.object(pr, "child", child), mock.patch.dict(os.environ, {"CARGO_TARGET_DIR": "/x", "CARGO_BUILD_TARGET": "y"}), \
                self.assertRaisesRegex(pr.Unsure, "does not build"):
            pr._build(tree, "a" * 40, os.path.join(kernels, "key", "x.so"), lambda s: None)

    def test_a_repository_in_the_checkout(self):
        """git takes a link to it, not its files."""
        self.made()
        for f in ("server/new.py", "server/sub/m.py"):
            Path(self.repo, f).parent.mkdir(exist_ok=True)
            Path(self.repo, f).write_text("1")
        whole, self.repo = self.repo, os.path.join(self.repo, "server", "sub")
        self.git("init", "-q")
        self.commit(x="1")
        self.repo = whole
        notes = pr.sides("dev", ".", self.repo)["notes"]
        self.assertEqual(notes[0], "1 new file not in git and in this: server/new.py")
        self.assertRegex(notes[1], "not in this either: server/sub/ ")

    def test_verdict(self):
        zero = {"car": {**drive.ZERO, "driven_km": 1.0}}

        def d(counts=(), a=None, b=None, road=0, tunnel=0, floor=0, undrawn=0, unpaved=0):
            n = {s: {"error": 0, "warning": 3} for s in faults.STATES}
            for s, k in dict(counts).items():
                n[s]["error"] = k
            return {"vehicles": {"a": {"car": {**zero["car"], **(a or {})}}, "b": {"car": {**zero["car"], **(b or {})}}}, "counts": n,
                    "gone": {"car": {"road_m": road, "floor_m": floor, "tunnel_m": tunnel, "undrawn_m": undrawn, "unpaved_m": unpaved, "unpaved_at": [LAT, LON],
                                     "at": [LAT, LON], "undrawn_at": [LAT, LON]}},
                    "faults": {s: [{"check": "drop", "severity": "error"}] * v["error"] for s, v in n.items()}}
        for what, code in ((d(), pr.PASS), (d({"same": 4, "fixed": 2, "better": 1, "only_a": 1}), pr.PASS), (d({"new": 1}), pr.FAULT), (d({"worse": 1}), pr.FAULT),
                           (d({"only_b": 1}), pr.UNSURE), (d({"only_b": 1, "new": 1}), pr.FAULT), (d(b={"driven_km": 0.0}), pr.UNSURE),
                           (d(a={"driven_km": 0.0}), pr.UNSURE), (d(road=100), pr.UNSURE), (d(road=5), pr.PASS), (d(b={"not_there_km": 9.0}), pr.PASS),
                           (d(road=50, tunnel=50), pr.FAULT), (d(road=50, floor=50), pr.FAULT), (d(road=15, floor=15), pr.PASS), (d(undrawn=50), pr.UNSURE), (d(unpaved=50), pr.UNSURE), (d(unpaved=15), pr.PASS), (d(undrawn=15), pr.PASS), (d(b={"tunnel_without_floor_km": 0.01}), pr.PASS)):
            got, why = pr.judge(what, [])
            self.assertEqual((got, bool(why)), (code, code != pr.PASS), what)

    def test_errors_of_check(self):
        """One is new by what it is about, not by how many there are."""
        def f(check, *ex, **kw):
            return checks.finding(check, "error", f"{len(ex)} of these", len(ex), ex, **kw)

        def new(before, after):
            return [(e["count"], len(e["examples"])) for e in pr.new_errors(before, after)]
        one, other = {"id": "roads:a:deck"}, {"id": "roads:b:deck"}
        self.assertEqual(new([], [f("shapes", one)]), [(1, 1)])
        self.assertEqual(new([f("shapes", one)], [f("shapes", one)]), [])
        self.assertEqual(new([f("shapes", one, other)], [f("shapes", one)]), [])
        self.assertEqual(new([f("shapes", one)], [f("shapes", other)]), [(1, 1)])
        a, b = {"line": 3, "text": "ERROR roads: tile 35332_49538 took 7 s", "times": 1}, {"line": 9, "text": "ERROR roads: no decks", "times": 1}
        self.assertEqual(new([f("log", a)], [f("log", {**a, "text": "ERROR roads: tile 1_2 took 81 s", "times": 5})]), [])
        self.assertEqual(new([f("log", a)], [f("log", b)]), [(1, 1)])
        gone = [{"message": k, "type": "roads_tile", "path": f"/temp/s{k}/deck_{k}.cdae"} for k in range(3)]
        self.assertEqual(new([f("missing-files", *gone[:2])], [f("missing-files", *gone[1:])]), [])
        self.assertEqual(new([f("missing-files", *gone[:2])], [f("missing-files", *gone)]), [(1, 1)])
        here, there = {"lat": LAT, "lon": LON}, {"lat": LAT + 0.01, "lon": LON}
        self.assertEqual(new([f("ground", here)], [f("ground", {**here, "lat": LAT + 0.0001})]), [])
        self.assertEqual(new([f("ground", here)], [f("ground", there)]), [(1, 1)])
        self.assertEqual(new([f("ground", here)], [{**f("ground", here), "count": 40}]), [(40, 1)])
        self.assertEqual(new([], [f("pack", one), {**f("shapes", one), "severity": "warning"}]), [])

    def test_roads_that_are_gone(self):
        """A road that is not there has no fault to tell: neither a pass nor the change's fault."""
        self.made()
        good = self.captured()
        half = self.captured(edges=("ab",))
        code, r = self.pr(good, half)
        self.assertEqual(code, pr.UNSURE)
        self.assertRegex(r["places"][0]["why"][0], "^1[01]\\d m of lanes the car drove in the base have no road")
        self.assertEqual(self.pr(half, good)[0], pr.PASS)
        self.assertEqual(self.pr(good, self.captured(edge=(0, 1, 1, 15.0, 0.2, 3.5)))[0], pr.UNSURE)            # (a truck is not sent there any more)
        moved = {k: [x, y + 6, *more] for k, (x, y, *more) in self.ROAD.items()}
        self.assertEqual(self.pr(good, self.captured(nodes=moved))[0], pr.PASS)         # (beside its old place)
        up = {k: [x, y, z + 6, w] for k, (x, y, z, w) in self.ROAD.items()}             # (on a deck in its place now)
        deck = {"deck": self.plates(((-70, 70),), 6.0)}
        self.assertEqual(self.pr(good, self.captured(nodes=up, parts=deck))[0], pr.PASS)
        both = self.captured(nodes={**self.ROAD, **{k + "2": v for k, v in up.items()}}, parts=deck, edges=("ab", "bc", ("a2", "b2"), ("b2", "c2")))
        self.assertEqual(self.pr(good, both)[0], pr.PASS)
        self.assertEqual(self.pr(both, good)[0], pr.UNSURE)             # (the street under the bridge is not the bridge)
        # a bridge that was missing, with the car on the street under it, is back
        nodes = {k: [x, y, z + 6, w] for k, (x, y, z, w) in self.ROAD.items()}
        ramps = {"parts": {"deck": self.plates(((-70, -30), (30, 70)), 6.0)}, "nodes": nodes}
        whole = {"parts": {"deck": self.plates(((-70, 70),), 6.0)}, "nodes": nodes}
        self.assertEqual(self.pr(self.captured(**ramps), self.captured(**whole))[0], pr.PASS)
        self.assertEqual(self.pr(self.captured(**whole), self.captured(**ramps))[0], pr.FAULT)
        # the tunnel is a hill again
        code, r = self.pr(self.captured((-32, 32)), self.captured((-60, -59)))
        self.assertEqual(code, pr.FAULT, r["places"][0]["why"])

    def test_a_road_that_lost_its_floor(self):
        """From end to end: no wheel falls, because none was ever on it."""
        self.made()
        high = {k: [x, 10, Z + 8, 3.5] for k, x in zip("abmnc", (-100, -50, 0, 50, 100))}
        world = {"nodes": high, "edges": ("ab", "bm", "mn", "nc")}
        deck = self.plates(((-120, 120),), 8.0)
        good = self.captured(parts={"deck": deck}, **world)
        self.assertEqual(self.pr(good, good)[0], pr.PASS)
        for parts in ({}, {"road": self.plates(((-120, 120),), 8.02)}):         # (its drawn road gone or still there)
            code, r = self.pr(good, self.captured(parts=parts, **world))
            self.assertEqual(code, pr.FAULT, parts.keys())
            self.assertIn("have no floor any more", " ".join(r["places"][0]["why"]))
        # over a valley a car can drive through: the wheels are on its ground, not on the road
        valley = self.grid(lambda X, Y: Z - np.clip((40 - np.abs(X)) * 0.3, 0, 8))
        world = {"z": valley, "nodes": {k: [x, 10, Z, 3.5] for k, (x, *_) in high.items()}, "edges": ("ab", "bm", "mn", "nc")}
        self.assertEqual(self.pr(self.captured(parts={"deck": self.plates(((-45, 45),), 0.0)}, **world), self.captured(**world))[0], pr.FAULT)

    def test_a_drawn_road_that_is_gone(self):
        """The ground under it still carries the wheels, but there is no road to be seen."""
        self.made()

        def world(z=None):
            nodes = {**self.ROAD, "x": [9000, 0, Z, 3.5], "y": [9100, 0, Z, 3.5]}             # (one far outside: its lanes are not judged)
            return self.captured(parts={} if z is None else {"road": self.plates(((-120, 120),), z)}, nodes=nodes, edges=("ab", "bc", "xy"))
        good, none = world(0.02), world()
        self.assertEqual(self.pr(good, world(0.05))[0], pr.PASS)
        for bad in (none, world(-0.5), world(-0.02)):   # (not there, or under the ground)
            code, r = self.pr(good, bad)
            self.assertEqual(code, pr.UNSURE)
            self.assertRegex(r["places"][0]["why"][0], "^2\\d\\d m of lanes the car drives in both worlds had a drawn road")
        self.assertEqual((self.pr(none, good)[0], self.pr(none, none)[0]), (pr.PASS, pr.PASS))

    def test_a_road_with_only_its_lines_left(self):
        """Lines are no road where there was a surface under them; where there was none, they are what is drawn of the road."""
        self.made()

        def world(asphalt=None, line=None, material="asphalt"):
            """A road 10 m wide, and a line 1 m wide under the wheels all along it, each so high over the ground."""
            p, t, m = [], [], []
            for z, half, k in ((asphalt, 5, 0), (line, 0.5, 1)):
                if z is not None:
                    t += [[len(p) + i for i in tri] for tri in ((0, 1, 2), (0, 2, 3))]
                    p += [[x, y + (-1.75 if k else 0), z] for x, y in ((-120, -half), (120, -half), (120, half), (-120, half))]
                    m += [k, k]
            road = cdae.encode(np.array(p, float), np.array(t), material=[material, "line_white"], tri_materials=np.array(m))
            return self.captured(parts={"road": (road, (0, 10, Z))}, nodes=self.ROAD)
        good, line = world(0.02, 0.025), world(None, 0.025)
        for bad in (line, world(-0.015, 0.025)):
            code, r = self.pr(good, bad)
            self.assertEqual(code, pr.UNSURE)
            self.assertRegex(r["places"][0]["why"][0], "^2\\d\\d m of lanes the car drives in both worlds had a drawn road")
        self.assertEqual((self.pr(line, line)[0], self.pr(line, good)[0]), (pr.PASS, pr.PASS))
        self.assertEqual(self.pr(line, world(None, -0.02))[0], pr.UNSURE)
        # another material, or no paint on the asphalt, is no fault, and is told
        for other, told in ((world(0.02, 0.025, "grass"), "asphalt 2400 -> 0, grass 0 -> 2400"), (world(0.02), "line_white 240 -> 0")):
            code, r = self.pr(good, other)
            self.assertEqual((code, r["places"][0]["notes"]), (pr.PASS, ["m2 of the drawn roads by material: " + told]))
            self.assertIn(told, pr.text(r, "out"))

    def test_a_road_that_is_gone_in_patches(self):
        """Its other half, or its next piece, is near, and is no help to the wheels on the ground."""
        self.made()
        half, bands = (lambda x, y: y < 0), (lambda x, y: x % 24 < 12)

        def drawn(sunk=lambda x, y: False):
            p = [[x + i, y + j, -0.02 if sunk(x + 6, y + 2.5) else 0.02] for x in range(-120, 120, 12) for y in (-5, 0) for i, j in ((0, 0), (12, 0), (12, 5), (0, 5))]
            t = [[4 * k + i for i in tri] for k in range(len(p) // 4) for tri in ((0, 1, 2), (0, 2, 3))]
            return self.captured(parts={"road": (cdae.encode(np.array(p, float), np.array(t), material="asphalt"), (0, 10, Z))}, nodes=self.ROAD)

        def paved(grass=lambda x, y: x != x):
            return self.captured(paved=self.grid(lambda X, Y: (np.abs(Y - 10) < 8) & ~grass(X, Y - 10)))
        for world, why in ((drawn, "had a drawn road"), (paved, "are on paved ground")):
            good = world()
            self.assertEqual(self.pr(good, world())[0], pr.PASS)
            for bad in (half, bands, lambda x, y: x % 24 >= 12):
                code, r = self.pr(good, world(bad))
                self.assertEqual(code, pr.UNSURE)
                self.assertRegex(r["places"][0]["why"][0], "^1[0-4]\\d m of lanes the car drives in both worlds " + why)

    def test_a_road_that_lost_its_edges(self):
        """The middle of the lanes, 1.75 m from the road's, is sound, and the outer wheels are 0.8 m and more further out."""
        self.made()

        def drawn(sunk_from=9.0):
            p = [[x, y + j, -0.02 if abs(y + 0.1) > sunk_from else 0.02] for y in np.arange(50) * 0.2 - 5       # (strips 0.2 m wide)
                 for x, j in ((-120, 0), (120, 0), (120, 0.2), (-120, 0.2))]
            t = [[4 * k + i for i in tri] for k in range(50) for tri in ((0, 1, 2), (0, 2, 3))]
            return self.captured(parts={"road": (cdae.encode(np.array(p), np.array(t), material="asphalt"), (0, 10, Z))}, nodes=self.ROAD)

        def paved(half=8.0):
            return self.captured(paved=self.grid(lambda X, Y: np.abs(Y - 10) < half))
        for world, narrow, wide, why in ((drawn, 2.2, 3.4, "had a drawn road"), (paved, 2.5, 4, "are on paved ground")):
            good = world()
            code, r = self.pr(good, world(narrow))
            self.assertEqual(code, pr.UNSURE)
            self.assertRegex(r["places"][0]["why"][0], "^[12]\\d\\d m of lanes the car drives in both worlds " + why)
            code, r = self.pr(good, world(wide))                # (no wheel goes there)
            self.assertEqual(code, pr.PASS)
        good, narrow = (self.captured(paved=self.grid(lambda X, Y: np.abs(X - 10) < half), nodes={k: [10, v[0], *v[2:]] for k, v in self.ROAD.items()})
                        for half in (8, 2.5))                   # (a road to the north, its left lane's outer wheel)
        self.assertEqual((self.pr(good, good)[0], self.pr(good, narrow)[0]), (pr.PASS, pr.UNSURE))
        self.assertRegex(r["places"][0]["notes"][0], r"^m2 of paved ground: \d+ -> \d+$")

    def test_a_drawn_road_and_lanes_that_moved(self):
        self.made()

        def world(moved=0.0, sunk=lambda x: False):
            p = [[x + i, j, -0.02 if sunk(x) else 0.02] for x in range(-120, 120, 12) for i, j in ((0, -5), (12, -5), (12, 5), (0, 5))]
            t = [[4 * k + i for i in tri] for k in range(20) for tri in ((0, 1, 2), (0, 2, 3))]
            nodes = {k: [v[0], v[1] + moved, *v[2:]] for k, v in self.ROAD.items()}
            return self.captured(parts={"road": (cdae.encode(np.array(p, float), np.array(t), material="asphalt"), (0, 10, Z))}, nodes=nodes)
        good = world()
        self.assertEqual([self.pr(good, world(m))[0] for m in (0.4, 1.0)], [pr.PASS] * 2)
        self.assertEqual(self.pr(good, world(0.4, lambda x: x % 24 < 12))[0], pr.UNSURE)
        # no wheel of the car within 0.7 m of where one was: is there some within 8 m?
        ground = [self.captured(paved=np.full((N, N), on), nodes={k: [v[0], v[1] + moved, *v[2:]] for k, v in self.ROAD.items()})
                  for on, moved in ((True, 0.0), (True, 0.775), (False, 0.775))]
        for a, sound, bad in ((good, world(0.775), world(0.775, lambda x: True)), ground):
            self.assertEqual(self.pr(a, sound)[0], pr.PASS)
            self.assertRegex(self.pr(a, bad)[1]["places"][0]["why"][0], r"^2\d\d m of lanes the car drives")

    def test_a_line_that_moved_a_little(self):
        """The middle of a lane may just touch it before, and now only further on."""
        self.made()

        def world(off):
            """A line that winds 0.6 m to both sides of the lane's middle, 96 m long a wave."""
            x = np.arange(-120.0, 121.0, 2.0)
            y = 0.6 * np.sin(x * 2 * np.pi / 96) - 1.75 + off
            p = np.concatenate([np.c_[x, y - 0.25, x * 0 + 0.02], np.c_[x, y + 0.25, x * 0 + 0.02]])
            n = len(x)
            t = [tri for i in range(n - 1) for tri in ((i, i + 1, n + i + 1), (i, n + i + 1, n + i))]
            return self.captured(parts={"road": (cdae.encode(p, np.array(t), material="line_white"), (0, 10, Z))}, nodes=self.ROAD)
        good = world(0)
        self.assertEqual((self.pr(good, world(0.7))[0], self.pr(good, world(-5))[0]), (pr.PASS, pr.UNSURE))

    def test_what_the_server_does_not_send_any_more(self):
        self.made()
        far = {"type": "brfar_tile", "anchorId": 1, "key": "far"}
        good, less = (self.captured(more=(lambda w, on=on: w.add(far) if on else None)) for on in (True, False))
        code, r = self.pr(good, less)
        self.assertEqual((code, r["places"][0]["notes"]), (pr.PASS, ["the head's server sent nothing of these kinds any more: brfar_tile"]))
        self.assertEqual(self.pr(less, good)[1]["places"][0]["notes"], [])

    def test_a_road_whose_paving_is_gone(self):
        """A road on the ground is painted into the terrain block, not drawn: grass in its place has no fault and moves no surface."""
        self.made()
        road = self.grid(lambda X, Y: np.abs(Y - 10) < 8)
        deck = {"deck": self.plates(((-120, 120),), 0.3)}
        for masks in (False, True):                     # (told by the engine's terrain file, or by the masks)
            good, grass = (self.captured(paved=p, masks=masks) for p in (road, ~road))
            self.assertEqual((self.pr(good, good)[0], self.pr(grass, good)[0]), (pr.PASS, pr.PASS))
            code, r = self.pr(good, grass)
            self.assertEqual(code, pr.UNSURE)
            self.assertRegex(r["places"][0]["why"][0], "^2\\d\\d m of lanes the car drives in both worlds are on paved ground in the base and on other")
        self.assertEqual(self.pr(good, self.captured(paved=road, masks=False))[0], pr.PASS)
        self.assertEqual(self.pr(good, self.captured(paved=~road, parts=deck))[0], pr.PASS)              # (on a deck now)

    def test_a_tunnel_that_became_a_road_over_the_hill(self):
        self.made()
        far, long = 60.0, 70.0                          # (the tunnel's mouths, the hill's feet)

        def ground(X):
            return Z + np.clip((long - np.abs(X)) * 0.3, 0, 12)

        def cut(X, Y, a, b):
            return (np.abs(Y - 10) < 8) & (np.abs(X) > a) & (np.abs(X) < b)
        hill = self.grid(lambda X, Y: ground(X))
        base = self.captured(z=np.where(self.grid(lambda X, Y: cut(X, Y, far, 1e3)), Z, hill), holes=self.grid(lambda X, Y: cut(X, Y, far - 2, far + 2)),
                             nodes={"a": [-110, 10, Z, 3.5], "p": [-far, 10, Z, 3.5], "q": [far, 10, Z, 3.5], "c": [110, 10, Z, 3.5]}, edges=("ap", "qc"),
                             lines=[[-far, 10.0, far, 10.0, 1.0, 15.0]], parts={"tunnel": self.plates(((-far - 3, far + 3),), 0.0)})
        self.assertEqual(self.pr(base, base)[0], pr.PASS)
        over = {k: [x, 10, float(ground(x)), 3.5] for k, x in zip("auvwyc", (-110, -long, -30, 30, long, 110))}
        code, r = self.pr(base, self.captured(z=hill, nodes=over, edges=("au", "uv", "vw", "wy", "yc")))
        self.assertEqual(code, pr.FAULT)
        self.assertIn("of tunnel lanes the car drove in the base are not built any more", " ".join(r["places"][0]["why"]))

    def test_the_same_line_of_the_log(self):
        """What a run gives other numbers, folders and turns is the same error; another file or another message is not."""
        def errors(*lines):
            path = self.captured()
            Path(path, "server.log").write_text("".join(f"2026-01-02 03:04:05,678 {n}\n" for n in lines))
            return checks.run(scene.Capture(path), whole=True)

        def new(before, after):
            return [e["count"] for e in pr.new_errors(errors(*before), errors(*after)) if e["check"] == "log"]
        a, b = "ERROR roads: rail of the tile at (-152.9, 33.1) failed", "ERROR roads: rail of the tile at (152.9, 33.1) failed"
        self.assertEqual((new([a, b], [b, a]), new([a], [b, b])), ([], []))
        lost = "ERROR x: [Errno 2] No such file or directory: '{}/server/{}.json'"
        mine, theirs = lost.format("/o/checkouts/base", "deck"), lost.format("/home/me/a longer/way/checkouts/head", "deck")
        self.assertEqual(new([mine], [lost.format("/o/a/longer/way/checkouts/head", "deck")]), [])
        self.assertEqual(new([mine], [lost.format("/o/checkouts/head", "roof")]), [1])
        self.assertEqual(new(["ERROR x: /tmp/wl-abcdefgh went"], ["ERROR x: /tmp/wl-zyxwvuts went"]), [])
        self.assertEqual(new(["ERROR x: https://a.org/t.png"], ["ERROR x: https://b.org/t.png"]), [1])
        self.assertEqual(new([], [theirs, a]), [2])
        said = next(f for f in checks.run(scene.Capture(self.captured_log(a))) if f["check"] == "log")
        self.assertEqual(set(said["examples"][0]), {"line", "text", "times"})

    def captured_log(self, line):
        path = self.captured()
        Path(path, "server.log").write_text(line + "\n")
        return path

    def test_a_capture_is_used_again(self):
        good, out, ran = self.captured(), os.path.join(self.tmp, "base"), []
        side, did = {"commit": "a" * 40, "code": "1", "kernel": "checked in"}, {}

        def server(cmd, **kw):
            ran.append(cmd)
            self.assertFalse(os.path.exists(out))
            if did.get("nothing"):
                return 1, "Traceback\nImportError: broken\n"
            shutil.copytree(good, out)
            meta = json.loads(Path(out, "meta.json").read_text())
            Path(out, "meta.json").write_text(json.dumps({**meta, "server": {"commit": did["commit"]}, "pack": {"sha256": did["sha"]}}))
            return 0, ""

        def take(commit="a", sha="s", whole=(), **kw):
            did.clear()
            did.update({"commit": commit * 40, "sha": sha, **kw})
            n = len(ran)
            with mock.patch.object(pr, "child", server), mock.patch.object(pr, "unwhole", return_value=list(whole)):
                s = pr.capture("p.zip", sha, "tree", {**side, "commit": commit * 40, "code": {"a": "1", "b": "1", "c": "2"}[commit]}, out, 5.0, lambda s: None)
            return s, len(ran) - n
        self.assertEqual(take(), (9.0, 1))
        self.assertEqual(ran[0][ran[0].index("--server-dir") + 1], os.path.join("tree", "server"))
        self.assertEqual(take(), (0.0, 0))
        self.assertEqual(take("b"), (0.0, 0))           # (another commit of the same code)
        self.assertEqual(take("c"), (9.0, 1))
        self.assertEqual(take("c", "t"), (9.0, 1))
        self.assertEqual(take("c", "t", ["the world did not settle"]), (9.0, 1))
        with mock.patch.dict(os.environ, {"BNE_SOME_SWITCH": "0"}):             # (the server gets it)
            self.assertEqual((take("c", "t"), take("c", "t")), ((9.0, 1), (0.0, 0)))
        self.assertEqual(take("c", "t"), (9.0, 1))
        with mock.patch.object(pr.importlib.metadata, "distributions", return_value=[SimpleNamespace(name="numpy", version="9")]):         # (upgraded)
            self.assertEqual((take("c", "t"), take("c", "t")), ((9.0, 1), (0.0, 0)))
        self.assertEqual(take("c", "t"), (9.0, 1))
        with mock.patch.dict(side, {"kernel": "built x"}):
            self.assertEqual((take("c", "t"), take("c", "t")), ((9.0, 1), (0.0, 0)))
        self.assertEqual(take("c", "t"), (9.0, 1))
        shutil.rmtree(out)                              # (somebody deleted it, its note is still there)
        self.assertEqual(take("c", "t"), (9.0, 1))
        # one that ends before it made anything is not judged by what was there
        with self.assertRaisesRegex(pr.Unsure, "no capture: ImportError: broken"):
            take("a", nothing=True)
        self.assertFalse(os.path.exists(out + ".json"))
        with self.assertRaisesRegex(pr.Unsure, "the capture is of bbbb"):
            did_commit = {"commit": "b" * 40}
            with mock.patch.dict(did, did_commit), mock.patch.object(pr, "child", server), mock.patch.object(pr, "unwhole", return_value=[]):
                did.update(sha="s", nothing=False)
                pr.capture("p.zip", "s", "tree", side, out, 5.0, lambda s: None)

    def test_the_code_a_capture_hangs_on(self):
        self.made()
        docs = self.commit(docs__x_dot_md="other", tools__y_dot_py="1", server__tests__t_dot_py="1")
        self.assertEqual(pr.code_of(self.mine, self.repo), pr.code_of(docs, self.repo))
        self.assertNotEqual(pr.code_of(self.mine, self.repo), pr.code_of(self.first, self.repo))

    def test_it_leaves_others_alone(self):
        self.made()
        away, good = os.path.join(self.tmp, "away"), self.captured()
        self.git("worktree", "add", "-q", "--detach", away, self.first)
        os.rename(away, away + "2")                     # (another checkout of theirs, on a drive that is not there now)
        with self.assertRaises(AssertionError):         # (pr()'s own look at the list, which has it)
            self.pr(good, good)
        self.assertIn("/away ", self.git("worktree", "list"))          # (git writes / on Windows too)
        self.git("worktree", "prune")
        index = Path(self.repo, ".git", "index").read_bytes()           # (from a hook, git points at the user's index)
        with mock.patch.dict(os.environ, {"GIT_INDEX_FILE": os.path.join(self.repo, ".git", "index"), "GIT_DIR": os.path.join(self.repo, ".git")}):
            pr.sides("dev", ".", self.repo)
            with pr.checkouts({"base": self.first}, os.path.join(self.tmp, "o"), self.repo) as t:
                self.assertEqual(Path(t["base"], "server", "a.py").read_text(), "1")
        self.assertEqual(Path(self.repo, ".git", "index").read_bytes(), index)
        # two at once in one folder
        os.makedirs(os.path.join(self.tmp, "busy"))
        with pr.alone(os.path.join(self.tmp, "busy")):
            with self.assertRaisesRegex(SystemExit, "another"):
                self.pr(good, good, out="busy")
        self.assertEqual(self.pr(good, good, out="busy")[0], pr.PASS)

    @unittest.skipUnless(os.name == "posix", "signals")
    def test_a_stopped_run_lets_its_capture_clean_up(self):
        said = os.path.join(self.tmp, "said")
        code = ("import sys, time\ntry:\n    open(sys.argv[1], 'w').write('up')\n    time.sleep(60)\nfinally:\n    time.sleep(0.3)\n"
                "    open(sys.argv[1], 'w').write('clean')\n")
        script = (f"import signal, sys\nsys.path[:0] = {[str(ROOT / 'tools' / 'worldlab')]!r}\nimport __main__ as me, importlib.util as u\n"
                  f"s = u.spec_from_file_location('wl', {str(ROOT / 'tools' / 'worldlab' / '__main__.py')!r}); wl = u.module_from_spec(s); s.loader.exec_module(wl)\n"
                  f"import pr\npr.run = lambda a, say: pr.child([sys.executable, '-c', {code!r}, {said!r}])\n"
                  "sys.exit(wl.main(['pr', '--pack', 'x', '--out', 'y']))\n")
        for sign in (signal.SIGTERM, signal.SIGHUP):    # (a cancelled job, a closed terminal)
            p = subprocess.Popen([sys.executable, "-c", script], stderr=subprocess.DEVNULL)
            self.addCleanup(p.kill)
            end = time.monotonic() + 20
            while not (os.path.exists(said) and Path(said).read_text()) and time.monotonic() < end:
                time.sleep(0.05)
            p.send_signal(sign)
            self.assertEqual((sign, p.wait(20)), (sign, 130))
            self.assertEqual(Path(said).read_text(), "clean")
            os.remove(said)

    @unittest.skipUnless(os.name == "posix", "signals")
    def test_one_that_does_not_stop_is_ended_with_its_server(self):
        """After STOP_S, or at the second Ctrl+C: nothing it started stays."""
        ids = os.path.join(self.tmp, "ids")
        deaf = "import signal, time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        code = deaf + (f"import os, subprocess, sys\np = subprocess.Popen([sys.executable, '-c', {deaf + 'time.sleep(60)'!r}])\n"
                       "open(sys.argv[1] + '.new', 'w').write(f'{os.getpid()} {p.pid}')\nos.replace(sys.argv[1] + '.new', sys.argv[1])\ntime.sleep(60)\n")
        for stop_s, times in ((1, 1), (60, 2)):
            script = (f"import sys\nsys.path[:0] = {[str(ROOT / 'tools' / 'worldlab')]!r}\nimport pr\npr.STOP_S = {stop_s}\n"
                      f"try:\n    pr.child([sys.executable, '-c', {code!r}, {ids!r}])\nexcept KeyboardInterrupt:\n    sys.exit(130)\n")
            p = subprocess.Popen([sys.executable, "-c", script], stderr=subprocess.DEVNULL)
            self.addCleanup(p.kill)
            end = time.monotonic() + 30
            while not os.path.exists(ids) and time.monotonic() < end:
                time.sleep(0.05)
            started = [int(n) for n in Path(ids).read_text().split()]
            for n in range(times):
                time.sleep(0.5 * bool(n))
                p.send_signal(signal.SIGINT)
            self.assertEqual(p.wait(20), 130)

            def there(pid):
                try:
                    os.kill(pid, 0)
                    state = Path(f"/proc/{pid}/stat")
                    return not (state.exists() and state.read_text().rpartition(")")[2].split()[0] == "Z")
                except (OSError, IndexError):
                    return False
            end = time.monotonic() + 10
            while any(map(there, started)) and time.monotonic() < end:
                time.sleep(0.05)
            self.assertEqual([n for n in started if there(n)], [])
            os.remove(ids)

    def test_a_vendored_crate_is_built_anew(self):
        """cargo would take the other side's build of it: it has the same identity in both checkouts, and goes by the files' times."""
        crate = Path(self.tmp, "tree", "native", "earthfast")
        for f in ("vendor/tj/src/lib.rs", "src/lib.rs"):
            (crate / f).parent.mkdir(parents=True)
            (crate / f).write_text("x")
            os.utime(crate / f, (1e9, 1e9))
        times = []

        def child(*_, **__):
            times.extend((crate / f).stat().st_mtime > 1e9 for f in ("vendor/tj/src/lib.rs", "src/lib.rs"))
            return 1, "no"
        with mock.patch.object(pr, "KERNEL_CACHE", os.path.join(self.tmp, "kernels")), mock.patch.object(pr, "child", child), \
                mock.patch.object(pr, "git", return_value="0"), mock.patch.object(pr.shutil, "which", side_effect=lambda n: n if n == "cargo" else None), \
                self.assertRaisesRegex(pr.Unsure, "does not build"):
            pr.build_kernel(os.path.join(self.tmp, "tree"), "0" * 40, lambda s: None)
        self.assertEqual(times, [True, False])

    def test_exit_status_of_the_command(self):
        main = worldlab_main().main
        args = ["pr", "--pack", "p.zip", "--out", os.path.join(self.tmp, "out")]
        for did, code in (({"return_value": (1, {"verdict": "new fault", "exit": 1, "why": [], "notes": [], "places": []})}, 1), ({"side_effect": SystemExit("--out: no")}, 2),
                          ({"side_effect": ValueError("odd")}, 2)):
            with mock.patch.object(pr, "run", **did), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(args), code)
        for flag in ([], ["--json"]):                   # (piped into something that stops reading)
            r = {"verdict": "new fault", "exit": 1, "why": ["x" * 99] * 9999, "notes": [], "places": []}
            read, write = os.pipe()
            os.close(read)
            with mock.patch.object(pr, "run", return_value=(1, r)), contextlib.redirect_stdout(io.TextIOWrapper(io.FileIO(write, "w"))) as out:
                self.assertEqual(main(args + flag), 1)
            with contextlib.suppress(OSError):
                out.close()
        # nobody reads what it says on the way, and it is refused, breaks, is stopped or has a verdict
        def run(a, say):
            say("building")
            if isinstance(did, BaseException):
                raise did
            return did, {"verdict": pr.SAYS[did], "exit": did, "why": [], "notes": [], "places": []}
        for did, code in ((SystemExit("--out: no"), 2), (ValueError("odd"), 2), (KeyboardInterrupt(), 130), (1, 1), (2, 2)):
            read, write = os.pipe()
            os.close(read)
            err = io.TextIOWrapper(io.FileIO(write, "w"))
            with mock.patch.object(pr, "run", run), contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), code, did)
            with contextlib.suppress(OSError):
                err.close()
        # the same as a process of its own, whose last flush counts too, and with a stream that was closed before it began
        code = f"import sys; sys.path[:0] = {[str(ROOT / 'tools' / 'worldlab'), str(ROOT / 'server')]!r}; import runpy, pr\n" \
               "def run(a, say):\n    [say('building') for _ in range(9)]\n    return 1, {'verdict': 'new fault', 'exit': 1, 'why': ['x' * 99] * 999, 'notes': [], 'places': []}\n" \
               f"pr.run = run; sys.argv = ['worldlab', *{args!r}, *sys.argv[1:]]\n" \
               "if 'shut' in sys.argv: sys.argv.remove('shut'); sys.stderr = None\n" \
               f"runpy.run_path({str(ROOT / 'tools' / 'worldlab')!r}, run_name='__main__')"
        for gone in ("stdout", "stderr"):
            read, write = os.pipe()
            os.close(read)
            kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, gone: write}
            self.assertEqual(subprocess.run([sys.executable, "-c", code], **kw).returncode, 1, gone)
            os.close(write)
        done = subprocess.run([sys.executable, "-c", code, "--json", "shut"], capture_output=True, text=True)
        self.assertEqual((done.returncode, json.loads(done.stdout)["verdict"]), (1, "new fault"))
        # a name the output's code page does not have
        r = {"verdict": "new fault", "exit": 1, "why": ["\u0418\u0432\u0430\u043d"], "notes": [], "places": []}
        out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with mock.patch.object(pr, "run", return_value=(1, r)), contextlib.redirect_stdout(out):
            self.assertEqual(main(args), 1)
        self.assertIn(b"\\u0418", out.buffer.getvalue())


class CommandTest(Base):
    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = worldlab_main().main(list(argv))
        return code, out.getvalue()

    def test_commands(self):
        cap = self.sound().done().path
        before = {p: hashlib.sha256(Path(cap, p).read_bytes()).hexdigest() for p in ("meta.json", "messages.jsonl")}
        code, out = self.run_cli("render", cap, "--camera", "top:50", "--mode", "look,kind", "--size", "64x64", "--json")
        made = json.loads(out)
        self.assertEqual((code, [m["mode"] for m in made]), (0, ["look", "kind"]))
        with Image.open(made[0]["path"]) as rendered:
            self.assertEqual(rendered.size, (64, 64))
        code, out = self.run_cli("pick", cap, "32", "32", "--camera", "top:50", "--size", "64x64", "--json")
        self.assertEqual(json.loads(out)["kind"], "road")
        self.assertEqual(self.run_cli("check", cap), (0, "nothing found\n"))
        self.assertEqual(json.loads(self.run_cli("compare", cap, cap, "--json")[1])["changed"], [])
        self.assertTrue(json.loads(self.run_cli("report", cap, "--json")[1])["settled"])
        with self.assertRaisesRegex(SystemExit, "no AI road graph"):
            self.run_cli("drive", cap, "--vehicle", "car", "--near", f"{LAT},{LON}")
        self.assertEqual({p: hashlib.sha256(Path(cap, p).read_bytes()).hexdigest() for p in before}, before)

    def test_render_empty_view_warns_or_fails_before_writing(self):
        cap = self.sound().done().path
        args = ("render", cap, "--camera", f"top:50@{LAT + 0.2},{LON}", "--size", "64x64", "--json")
        with self.assertRaisesRegex(SystemExit, "sees no geometry"):
            self.run_cli(*args, "--require-visible")
        self.assertFalse(list(Path(cap, "renders").glob("*.png")))
        with contextlib.redirect_stderr(io.StringIO()) as warn:
            code, out = self.run_cli(*args)
        self.assertIn("sees no geometry", warn.getvalue())
        self.assertEqual((code, json.loads(out)[0]["empty_pixels"]), (0, 4096))
        code, _ = self.run_cli("render", cap, "--camera", "top:50", "--size", "64x64", "--require-visible")
        self.assertEqual(code, 0)

    def test_check_fails_on_an_error(self):
        w = self.sound()
        w.road("s1_1", {"exits": (b"not a shape", (0, 0, Z))})
        self.assertEqual(self.run_cli("check", w.done().path, "--only", "shapes")[0], 1)


class PackTest(Base):
    """Map data packs, on a made-up cache of a few bytes a file."""
    REL, BUILD, GEN, H32, AT = "2026-12-16.0", "0" * 16, "20261227T064731Z-0d36", "ab" * 16, "2026_12_22T12_54_49Z"
    PIN = b'"483d-5565"\n29176553563\n1.5\n'

    def raw(self):
        cip = f"mapdata/raw/cip/{self.REL}/{self.BUILD}"
        return {
            "dem/mapterhorn/0.0.13/12/1/2.webp": "mapterhorn", "dem/mapterhorn/0.0.13/12/1/_misses": "mapterhorn",
            "dem/mapterhorn/0.0.13/download_urls.json": "mapterhorn", f"dem/mtarchive/v2/{self.H32}/leaf/10_20": "mapterhorn",
            "dem/mtarchive/v2/bindings.json": "index", "cdn/cdn.json": "index", "imagery/bngs2/9/1/2.jpg": "s2-esa",
            "imagery/eox2016/14/1/2.jpg": "s2-eox", f"{cip}/cells/index.json": "cip", f"{cip}/cells/tiles/14/3/4.cip": "cip",
            f"mapdata/raw/bnwt/{self.REL}/transportation/tiles/12/1/2.bnwt": "overture", "mapdata/raw/osmtags/pinned": "osm",
            f"mapdata/raw/osmtags/{self.H32}_5565/3.blk": "osm", "mapdata/raw/worldcover/v200-2021/N36W099/0.blk": "worldcover",
            "mapdata/raw/chm/v2-ml3/23/404": "canopy", f"pagesdata/fra/{self.AT}/29_48.json.gz": "fra",
            f"pagesdata/osmtags/{self.AT}/tiles/9_-1.otg": "osm", "pagesdata/routes/manifest.json": "osm", f"pagesdata/routes/{self.H32 * 2}.sqlite": "osm",
            "airports/ourairports/current.json": "ourairports",
            f"airports/ourairports/{self.GEN}/airports.csv": "ourairports", f"airports/ourairports/{self.GEN}/runways.csv": "ourairports"}

    MADE = ("VERSION", "index.tsv", "telemetry_id", "blocks/02/x.npz", "plans/a/b.npz", "dem/decoded/v5m3/12/1/2.npy", "imagery/fin1-aa/9/1/2.jpg",
            "mapdata/v2/x/y.npz", "airports/run/a.pickle", "netgate/a.gate", "revisit/a", "dem/mapterhorn/0.0.13/_misses_migrated",
            "roadz/v3/a.npz", "pagesdata/session/x.json", "pagesdata/routes/verified.json",
            "mapdata/raw/route-candidates-v2/-830_400.json")

    def cache(self, more=(), **contents):
        root = tempfile.mkdtemp(dir=self.tmp)
        for p in [*self.raw(), *more]:
            data = contents.get(p.rsplit("/", 1)[-1].split(".")[0]) or (
                self.PIN if p.endswith("pinned") else json.dumps({"gen": self.GEN, "checked": 1, "attempt": 1}).encode()
                if p.endswith("current.json") else b"{}" if p.endswith(".json") else b"" if p.endswith((".cip", "404"))
                else gzip.compress(p.encode(), mtime=0) if p.endswith(".gz") else p.encode())
            os.makedirs(os.path.dirname(os.path.join(root, p)), exist_ok=True)
            Path(root, p).write_bytes(data)
        return root

    def pack(self, cache=None, **about):
        cache, path = cache or self.cache(), os.path.join(tempfile.mkdtemp(dir=self.tmp), "p.zip")
        pack.write(path, cache, pack.select(cache), {"lat": 38.85, "lon": -98.2, "radius_km": 8.0, "overture_release": self.REL,
                                                     "cip_build": self.BUILD, **about})
        return path

    def test_what_goes_in(self):
        self.assertEqual(pack.select(self.cache(self.MADE)), self.raw())          # (empty files too: they say nothing is there)
        self.assertEqual(set(self.raw().values()) - set(pack.SOURCES), set())
        for p in ("decisions/a.npz", "gravity/egm2008.tar.bz2", "dem/aws-terrarium/7/1/2.png", "seacarve/bathy/a.tif", "threedmr_cache/1.glb",
                  "mapdata/raw/osmtags/unreachable", "roadz/v3/ept/a.laz", f"airports/ourairports/{self.GEN}/x.pickle", "something/new.bin",
                  "pagesdata/routes/x.sqlite", f"pagesdata/routes/route_relations-{self.H32 * 2}.sqlite.gz"):
            with self.assertRaisesRegex(pack.Refused, re.escape(p)):
                pack.select(self.cache([p]))
        with self.assertRaisesRegex(pack.Refused, "one build, not of 2"):
            pack.builds([f"mapdata/raw/cip/{self.REL}/{b * 16}/cells/index.json" for b in "01"])
        import cip
        import mapcells
        key, prov = mapcells.CellKey(14, 3, 4), {"datasets": [{"dataset": "Esri Community Maps", "license": "CC-BY-4.0", "features": 3},
                                                              {"dataset": "x", "license": "Secret-1.0", "features": 1}]}
        cache = self.cache(**{"4": b"cell"})
        with mock.patch.object(cip, "cell_sections", return_value=[("q", 1), ("m:roads", 1)]), \
                mock.patch.object(cip, "decode_cell", return_value={"m:roads": {"provenance": json.dumps(prov)}}) as read:
            for d, licence, ok in (("x", "Secret-1.0", False), ("USGS Lidar", "LicenseRef-Public-Domain-US", True), ("x", "LicenseRef-Public-Domain-US", False)):
                prov["datasets"][1].update(dataset=d, license=licence)
                read.return_value = {"m:roads": {"provenance": json.dumps(prov)}}
                with contextlib.nullcontext() if ok else self.assertRaisesRegex(pack.Refused, re.escape(f"{licence} ({d})")):
                    self.assertEqual(len(pack.cell_data(cache, pack.select(cache))), 2)
            prov["datasets"].pop()
            read.return_value = {"m:roads": {"provenance": json.dumps(prov)}, "m:water": {}}
            data = pack.cell_data(cache, pack.select(cache))
            self.assertEqual(data, [{"dataset": "Esri Community Maps", "licence": "CC-BY-4.0", "features": 3}])
            # road heights: USGS's go in, another country's do not
            import fra
            for name, usa, ok in (("z:lidar", True, True), ("z:lidar", False, False), ("z:hk3", True, False), ("z:ign", False, False)):
                with mock.patch.object(cip, "cell_sections", return_value=[("m:roads", 1), (name, 1)]), mock.patch.object(fra, "in_us", return_value=usa), \
                        contextlib.nullcontext() if ok else self.assertRaisesRegex(pack.Refused, "road heights " + name):
                    pack.cell_data(cache, pack.select(cache))
        with zipfile.ZipFile(self.pack(cell_data=data, overture={"places": "Data from Meta."})) as z:
            text = z.read("ATTRIBUTION.txt").decode()
        self.assertIn("- Esri Community Maps: CC-BY-4.0", text)
        self.assertIn("- places: Data from Meta.", text)
        with zipfile.ZipFile(self.pack(cell_data=data)) as z:           # (CC BY asks for no text)
            self.assertEqual([n for n in z.namelist() if not n.startswith("files/")], list(pack.FIXED))
        self.assertEqual((read.call_args.args[0], read.call_args.args[2]), (key, ["m:roads"]))

    def test_there_and_back(self):
        cache, to = self.cache(), tempfile.mkdtemp(dir=self.tmp)
        path = self.pack(cache)
        self.assertEqual(Path(path).read_bytes(), Path(self.pack(cache)).read_bytes())
        m = pack.unpack(path, to)
        self.assertEqual((m["lat"], m["radius_km"], sorted(m["sources"])), (38.85, 8.0, sorted(set(self.raw().values()))))
        self.assertTrue(all(v["licence"] for v in m["sources"].values()))
        self.assertEqual(sorted(pack.files_in(to)), sorted(self.raw()))
        dated = {"mapdata/raw/osmtags/pinned", "airports/ourairports/current.json"}
        for p in set(self.raw()) - dated:
            self.assertEqual(Path(to, p).read_bytes(), Path(cache, p).read_bytes(), p)
        etag, size, when = Path(to, "mapdata/raw/osmtags/pinned").read_text().split("\n")[:3]
        now = json.loads(Path(to, "airports/ourairports/current.json").read_text())
        self.assertEqual((etag, size, now["gen"]), ('"483d-5565"', "29176553563", self.GEN))
        for t in (float(when), now["checked"], now["attempt"]):         # (as if just asked: they would be asked again else)
            self.assertLess(abs(time.time() - t), 60)
        with zipfile.ZipFile(path) as z:
            self.assertIn("© OpenStreetMap contributors", z.read("ATTRIBUTION.txt").decode())

    def test_the_licence_texts_go_with_it(self):
        data = [{"dataset": d, "licence": v, "features": 1} for d, v in (("Foursquare", "Apache-2.0"), ("meta", "CDLA-Permissive-2.0"), ("x", "CC0-1.0"))]
        apache, cdla, notice = (f"licences/{x}.txt" for x in ("Apache-2.0", "CDLA-Permissive-2.0", pack.NOTICE))
        says = {apache: b"Version 2.0, January 2004", cdla: b"Community Data License Agreement - Permissive - Version 2.0", notice: b"Foursquare Labs, Inc. All rights reserved."}
        for some, names in ((data, [apache, cdla, notice]), (data[:1], [apache, notice]), ([{**data[0], "dataset": "y"}], [apache]), (data[1:], [cdla]), (data[2:], [])):
            path = self.pack(cell_data=some)
            pack.unpack(path, tempfile.mkdtemp(dir=self.tmp))
            with zipfile.ZipFile(path) as z:
                self.assertEqual(sorted(n for n in z.namelist() if n.startswith("licences/")), names)
                for n in names:
                    self.assertIn(says[n], z.read(n))
        self.assertEqual(set(pack.TEXT_GOES_WITH) - pack.LICENCES, set())
        # what is left to whoever publishes it
        deep = "dem/mapterhorn/0.0.13/13/1/2.webp", f"dem/mtarchive/v2/{'0' * 32}/leaf/1_2"
        self.assertEqual(pack.before_publishing(["dem/mapterhorn/0.0.13/12/13/14.webp"], data), [])
        self.assertIn("NOTICE of y", *pack.before_publishing([], [{**data[0], "dataset": "y"}]))
        for p in deep:
            self.assertTrue(pack.source_of(p))
            self.assertIn("zoom 13", *pack.before_publishing([p], []))

    def test_packs_that_are_not_opened(self):
        good = self.pack(cell_data=[{"dataset": "Foursquare", "licence": "Apache-2.0", "features": 1}])
        with zipfile.ZipFile(good) as z:
            parts = {i.filename: z.read(i) for i in z.infolist()}
        tile = "dem/mapterhorn/0.0.13/12/1/2.webp"

        def changed(fn, how=zipfile.ZIP_DEFLATED):
            files, m = dict(parts), json.loads(parts["manifest.json"])
            fn(files, m, next(f for f in m["files"] if f["path"] == tile))
            files.setdefault("manifest.json", b"")
            files["manifest.json"] = json.dumps(m).encode()
            path = os.path.join(tempfile.mkdtemp(dir=self.tmp), "bad.zip")
            with zipfile.ZipFile(path, "w", how) as z:
                for n, d in files.items():
                    z.writestr(n, d)
            return path

        def renamed(to):
            def fn(files, m, f):
                files["files/" + to] = files.pop("files/" + tile)
                f["path"] = to
            return fn

        def holding(name, data):
            def fn(files, m, _):
                f = next(f for f in m["files"] if f["path"] == name)
                files["files/" + name] = data
                f.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
            return fn
        gen = lambda g: holding("airports/ourairports/current.json", json.dumps({"gen": g}).encode())  # noqa: E731
        bad = {
            "up": renamed("dem/mapterhorn/../12/1/2.webp"), "absolute": renamed("/etc/passwd"), "drive": renamed("C:/x.webp"),
            "backslash": renamed("dem\\mapterhorn/0.0.13/12/1/2.webp"), "a pickle": renamed(f"airports/ourairports/{self.GEN}/parsed.v5.pickle"),
            "a result": renamed("plans/a.npz"), "a dot at the end": renamed("dem/mapterhorn/0.0.13/12/1./2.webp"),
            "wrong bytes": lambda files, m, f: files.update({"files/" + tile: b"x" * f["bytes"]}),
            "wrong size": lambda files, m, f: f.update(bytes=f["bytes"] + 1),
            "one more": lambda files, m, f: files.update({"files/x": b""}), "one less": lambda files, m, f: files.pop("files/" + tile),
            "twice": lambda files, m, f: m["files"].append(dict(f)), "in other case": lambda files, m, f: m["files"].append({**f, "path": tile.upper()}),
            "another source": lambda files, m, f: f.update(source="osm"), "a source of its own": lambda files, m, f: f.update(source=None),
            "format": lambda files, m, f: m.update(format=9), "place": lambda files, m, f: m.update(lat="38"), "far off": lambda files, m, f: m.update(lat=91),
            "release": lambda files, m, f: m.update(overture_release="x"), "build": lambda files, m, f: m.update(cip_build="1" * 16),
            "too big a file": lambda files, m, f: f.update(bytes=pack.MOST_FILE + 1),
            "too big a JSON file": holding("cdn/cdn.json", b"[" + b" " * pack.MOST_JSON + b"]"),
            "a JSON file too deep": holding("cdn/cdn.json", b"[" * 200_000 + b"]" * 200_000),
            "too many files": lambda files, m, f: m["files"].extend({**f, "path": f"dem/mapterhorn/0.0.13/12/1/{i}.webp"} for i in range(10, 10 + pack.MOST_FILES)),
            "less than nothing": lambda files, m, f: f.update(bytes=-1),
            "a gzip bomb": holding(f"pagesdata/fra/{self.AT}/29_48.json.gz", gzip.compress(b"{}" + b" " * (1 << 20)) * 4),
            "half a gzip file": holding(f"pagesdata/fra/{self.AT}/29_48.json.gz", gzip.compress(b"{}" * 99)[:-9]),
            "no credits": lambda files, m, f: files.update({"ATTRIBUTION.txt": b""}),
            "no notice": lambda files, m, f: files.pop(f"licences/{pack.NOTICE}.txt"), "no licence text": lambda files, m, f: files.pop("licences/Apache-2.0.txt"),
            "another licence text": lambda files, m, f: files.update({"licences/Apache-2.0.txt": files["licences/Apache-2.0.txt"] + b"x"}),
            "a licence text too many": lambda files, m, f: files.update({"licences/MIT.txt": b"x"}),
            "data sets of no kind": lambda files, m, f: m.update(cell_data=[1]), "no sources": lambda files, m, f: m.pop("sources"),
            "a licence taken out": lambda files, m, f: m["sources"]["osm"].update(licence=""),
            "a share": gen("\\\\evil\\share\\x"), "a folder up": gen("..\\..\\y"), "a folder not there": gen("20200101T000000Z-00"),
            "a path in a list": holding("dem/mapterhorn/0.0.13/download_urls.json", b'{"items": [{"name": "../../x"}]}'),
            "no JSON": holding("cdn/cdn.json", b"x"), "a pin": holding("mapdata/raw/osmtags/pinned", b"../x\n1\n1\n")}
        for why, fn in bad.items():
            with self.subTest(why), self.assertRaises(pack.Refused), mock.patch.object(pack, "MOST_FILE", 2 << 20):
                pack.unpack(changed(fn), tempfile.mkdtemp(dir=self.tmp))
        for how in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
            with self.assertRaisesRegex(pack.Refused, "does not write"):
                pack.unpack(changed(lambda files, m, f: None, how), tempfile.mkdtemp(dir=self.tmp))
        # a manifest of another size than the zip's directory says: no more of it is read than may be
        liar = Path(good).read_bytes()
        at = liar.rindex(b"PK\x01\x02", 0, liar.rindex(b"manifest.json"))
        Path(self.tmp, "liar.zip").write_bytes(liar[:at + 24] + struct.pack("<I", 100) + liar[at + 28:])
        with self.assertRaises(pack.Refused):
            pack.unpack(os.path.join(self.tmp, "liar.zip"), tempfile.mkdtemp(dir=self.tmp))
        pack.unpack(changed(lambda files, m, f: None), tempfile.mkdtemp(dir=self.tmp))
        Path(self.tmp, "x.zip").write_bytes(b"no zip")
        with self.assertRaises(pack.Refused):
            pack.unpack(os.path.join(self.tmp, "x.zip"), self.tmp)

    def test_a_capture_from_one(self):
        """It starts the server without a network, on a new cache with the pack's files alone, for its builds."""
        path, out = self.pack(None, env={"BNE_EVIL": "1"}, extra=["--port=1"]), os.path.join(self.tmp, "out")
        seen = {}

        def capture_(a):
            seen.update(vars(a), files=sorted(pack.files_in(a.cache)))
            os.makedirs(a.out)
            return {"settled": True}
        a = worldlab_main().parser().parse_args(["capture", "--pack", path, "--out", out, "--setting", "roads=false"])
        with mock.patch.object(capture, "capture", side_effect=capture_), mock.patch.object(pack, "decode") as decode:
            meta = pack.capture(a)
        self.assertEqual((decode.call_args.args[0], decode.call_args.args[2:]), (seen["cache"], (capture.SERVER, seen["own_env"])))
        self.assertEqual((seen["lat"], seen["lon"], seen["offline"], seen["files"]), (38.85, -98.2, True, sorted(self.raw())))
        self.assertEqual((seen["own_env"]["BNGE_OVERTURE_RELEASE"], seen["own_env"]["BNE_V2_CIP_BUILD"]), (self.REL, self.BUILD))
        self.assertRegex(seen["own_env"]["https_proxy"], r"^http://127\.0\.0\.1:\d+$")
        self.assertEqual(seen["setting"][-1], "roads=false")
        self.assertNotIn("EVIL", json.dumps([seen["env"], seen["own_env"]]))
        self.assertNotIn("--port=1", seen["extra"])
        self.assertFalse(os.path.exists(seen["cache"]))
        self.assertEqual((meta["pack"]["asked_total"], meta["pack"]["sha256"]), (0, hashlib.sha256(Path(path).read_bytes()).hexdigest()))
        given = capture.chosen(SimpleNamespace(**seen))
        self.assertEqual((given["models3dmr"], given["viewDistanceKm"], given["seasonDate"]), ("false", "8.0", "10-15"))
        capture.Settings(capture.SERVER, {k: v for k, v in given.items() if k != "roads"})          # (the mod has them all)
        for wrong in (["--cache", self.tmp], ["1", "2"]):
            with self.assertRaises(SystemExit):
                pack.capture(worldlab_main().parser().parse_args(["capture", *wrong, "--pack", path, "--out", out + "2"]))
        self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith("wl-")], [])

    def test_an_older_capture_is_kept_until_the_new_one_is_sure(self):
        old = self.sound("old").done().path
        os.makedirs(os.path.join(old, "renders"))
        Path(old, "renders", "a.png").write_bytes(b"x")
        good = self.pack()
        for file, more in (("nope.zip", []), (good, ["--setting", "bogus=1"])):
            with self.assertRaises(SystemExit), mock.patch.object(pack, "decode"):
                pack.capture(worldlab_main().parser().parse_args(["capture", "--pack", file, "--out", old, "--force", *more]))
            self.assertTrue(os.path.isfile(os.path.join(old, "messages.jsonl")) and os.path.isdir(os.path.join(old, "blobs")), file)
        a = pack._args(worldlab_main().parser().parse_args(["capture", "--out", "x", "--setting", "viewDistanceMode=horizon"]), "x", "c", 1.0, 2.0, 8.0)
        self.assertEqual(capture.Settings(capture.SERVER, capture.chosen(a)).values["viewDistanceMode"], "horizon")

    def test_the_land_cover_is_decoded_first(self):
        """By the server's own code, from raw files alone and with no network; what is not there is left out."""
        import mapdata
        import netfetch
        sys.path.insert(0, str(ROOT / "server" / "tests"))
        import mapfixtures as mf
        online, cache = tempfile.mkdtemp(dir=self.tmp), tempfile.mkdtemp(dir=self.tmp)
        mapdata.MapData(online, netfetch.Fetcher(transport=mf.Transport(mf.rasters()))).cell(mf.CELL, ("landcover", "canopy"))
        raw = [p for p in pack.files_in(online) if pack.source_of(p)]
        self.assertEqual({pack.source_of(p) for p in raw}, {"worldcover", "canopy"})
        for p in raw:
            os.makedirs(os.path.dirname(os.path.join(cache, p)), exist_ok=True)
            shutil.copy2(os.path.join(online, p), os.path.join(cache, p))
        lon0, lat0, lon1, lat1 = mf.CELL.bounds()
        m = {"lat": (lat0 + lat1) / 2, "lon": (lon0 + lon1) / 2, "radius_km": 0.1}
        env = {"HTTPS_PROXY": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9"}
        self.assertEqual(pack.decode(cache, m, capture.SERVER, env), 2)
        off = mapdata.MapData(cache, netfetch.Fetcher(offline=True))
        self.assertTrue(off.has(mf.CELL, "landcover") and off.has(mf.CELL, "canopy"))
        self.assertEqual(pack.select(cache), {p: pack.source_of(p) for p in raw})       # (what it made never gets into a pack)
        with self.assertRaisesRegex(pack.Refused, "could not be decoded"):
            pack.decode(cache, m, self.tmp, env)

    def test_the_proxy_that_refuses(self):
        import urllib.error
        import urllib.request
        net = pack.NoNetwork()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": net.env()["HTTP_PROXY"]}))
            with self.assertRaises(urllib.error.HTTPError) as e:
                opener.open("http://a.invalid/x?key=1", timeout=10)
            e.exception.close()
            self.assertEqual(net.asked, ["GET http://a.invalid/x"])
        finally:
            net.close()

    def traced(self, *records, log="", name="cap", **meta):
        w = self.sound(name)
        w.meta.update(pack={"asked_total": 0}, **meta)
        cap = w.done()
        os.makedirs(os.path.join(cap.path, "jobtrace"))
        Path(cap.path, "jobtrace", "jt-1.jsonl").write_text("".join(json.dumps({"t": i, **r}) + "\n" for i, r in enumerate(records)))
        with open(os.path.join(cap.path, "server.log"), "a") as f:
            f.write(log)
        return cap

    def test_what_was_missing(self):
        good = [{"ev": "mem", "trace_dropped": 0}, {"ev": "queue"}, {"ev": "queue"}, {"ev": "dispatch"}, {"ev": "finish"}, {"ev": "plan", "cell": "a", "whole": False},
                {"ev": "plan", "cell": "a", "whole": True}, {"ev": "roadgeo", "gx": 1, "gy": 2, "got": True, "short": True},
                {"ev": "roadgeo", "gx": 1, "gy": 2, "got": True, "short": False}]         # (built again whole: all is there)
        self.assertEqual(checks.run(self.traced(*good, name="good"), only=["pack"]), [])
        no = {"ev": "netfault", "err": "Offline", "host": "a.example", "fault": False}
        for i, (more, kw, said) in enumerate((
                ([no], {}, "downloads the server wanted"), ([{"ev": "net", "host": "b.example", "ok": False}], {}, "went out all the same"),
                ([], {"pack": {"asked_total": 1, "asked": ["GET x"]}}, "went out all the same"), ([{"ev": "dispatch"}], {}, "still at work"),
                ([{"ev": "plan", "cell": "a", "whole": False}], {}, "road plans made short"),
                ([{"ev": "roadgeo", "gx": 1, "gy": 2, "got": True, "short": True}], {}, "road tiles made short"),
                ([{"ev": "mem", "trace_dropped": 3}], {}, "lines were lost"),
                ([{"ev": "dropped", "n": 3}], {}, "lines were lost"), ([{"ev": "cap"}], {}, "file was full"), ([], {"settled": False}, "did not settle"),
                ([], {"log": "2026-12-27 06:00:00,1 INFO cdn: no switch file (x): off\n"}, "a poorer source"))):
            log = kw.pop("log", "")
            cap = self.traced(*good, *more, log=log, name=f"bad{i}")
            cap.meta.update(kw)
            f = checks.run(cap, only=["pack"])
            self.assertEqual([(x["severity"], said in x["title"]) for x in f], [("error", True)], (said, f))
        self.assertIn("nobody knows", checks.run(self.traced(name="none"), only=["pack"])[0]["title"])
        self.assertEqual(checks.run(self.sound("plain").done(), only=["pack"]), [])         # (an ordinary capture)

    def test_the_same_world(self):
        def world(name, *more):
            w = self.sound(name)
            w.add({"type": "navgraph", "anchorId": 1, "path": w.file(json.dumps({"nodes": {}, "edges": list(more)}).encode(), "json")})
            return w
        a = world("a").done()
        self.assertEqual(report.differences(a, world("b").done()), [])
        self.assertEqual(report.differences(a, world("c", 1).done()), ["1 navgraph message"])
        w = world("d")
        w.far("0_5_5", 700, 700, 20)
        self.assertEqual(report.differences(a, w.done()), ["1 ground objects"])
        for i, m in enumerate(({"type": "deck_spans", "spans": [1]}, {"type": "sea", "tiles": [[1]]}, {"type": "something_new", "x": 1})):
            w = world(f"m{i}")
            w.add({"anchorId": 1, **m})
            self.assertEqual(report.differences(a, w.done()), [f"1 {m['type']} message"])
        photos = []
        for i, data in enumerate((b"one", b"other", b"one")):
            w = world(f"p{i}")
            w.add({"type": "block_base", "anchorId": 1, "cx": 0.0, "cy": 0.0, "base": w.file(data, "jpg"), "baseSize": 1024.0})
            photos.append(w.done())
        self.assertEqual((report.differences(photos[0], photos[1]), report.differences(photos[0], photos[2])), (["1 block_base message"], []))
        z = np.full((N, N), Z)
        z[10, 20] += 0.5
        w = world("e")
        w.add({"type": "terrain_refresh", "anchorId": 1, **w.block(z)})
        self.assertEqual(report.differences(a, w.done()), ["1 heights and 0 holes of the terrain block", "1 terrain_refresh message"])

    def test_making_one(self):
        """Online until nothing new comes, then two captures from the pack that are whole and the same as the online one."""
        made, new = [], [["dem/mapterhorn/0.0.13/12/1/9.webp"], [], []]

        def capture_(a, other=()):
            n = len(made)
            made.append((a.offline, a.own_env.get("BNE_V2_CIP_BUILD"), sorted(pack.files_in(a.cache))))
            if not a.offline:
                src = self.cache(new[n] if n < len(new) else ())
                shutil.copytree(src, a.cache, dirs_exist_ok=True)
                os.makedirs(os.path.join(a.cache, "plans"), exist_ok=True)
                Path(a.cache, "plans", "x.npz").write_bytes(b"")
            cap = self.traced({"ev": "queue"}, {"ev": "finish"}, *other, name=f"m{time.monotonic_ns()}")
            shutil.copytree(cap.path, a.out)
            return {**cap.meta}

        def make(**kw):
            made.clear()
            out = os.path.join(tempfile.mkdtemp(dir=self.tmp), "k.zip")
            a = worldlab_main().parser().parse_args(["pack", "38.85", "-98.2", "--out", out])
            with mock.patch.object(capture, "capture", side_effect=lambda b: capture_(b, **kw)), mock.patch.object(pack, "decode"), \
                    mock.patch.object(pack, "cell_data", return_value=[{"dataset": "Foursquare", "licence": "Apache-2.0", "features": 1}]), \
                    mock.patch.object(capture, "git_state", return_value={"commit": "c", "dirty": False}):
                return out, pack.make(a, say=lambda s: None)
        out, m = make()
        raw = sorted([*self.raw(), "dem/mapterhorn/0.0.13/12/1/9.webp"])
        self.assertEqual(made, [(False, None, []), (False, self.BUILD, raw), *[(True, self.BUILD, raw)] * 2])
        self.assertEqual((m["files"], len(m["before_you_publish"]), os.listdir(os.path.dirname(out))), (len(raw), 1, ["k.zip"]))
        with self.assertRaisesRegex(SystemExit, "is there already"):
            pack.make(SimpleNamespace(out=out))
        for place in ((91.0, 0.0, 8.0), (1.0, 181.0, 8.0), (1.0, 1.0, 0.5), (1.0, 1.0, 60.0)):
            with self.assertRaisesRegex(SystemExit, "a place on the map"):
                pack.make(SimpleNamespace(out=out + "2", **dict(zip(("lat", "lon", "radius"), place))))
        with self.assertRaisesRegex(SystemExit, "smaller --radius"):            # (up there the map's cells are small)
            pack.make(SimpleNamespace(out=out + "2", lat=80.0, lon=10.0, radius=30.0))
        with self.assertRaisesRegex(pack.Refused, "its job trace is not whole"):
            make(other=[{"ev": "cap"}])
        with self.assertRaisesRegex(pack.Refused, r"downloads failed: a\.example \(1\)"):
            make(other=[{"ev": "netfault", "err": "Timeout", "host": "a.example", "fault": True, "stage": "logical"}])
        with mock.patch.object(report, "differences", return_value=["3 road objects"]), self.assertRaisesRegex(pack.Refused, "3 road objects"):
            make()


class PackGzipMembers(unittest.TestCase):
    def test_a_file_of_very_many_members_is_refused_at_once(self):
        """Empty members add nothing to the size, but each copied the rest of the file: a small pack hung for hours."""
        import pack
        one = gzip.compress(b"")
        self.assertTrue(pack._gz_fits(gzip.compress(b"heights" * 1000)))
        self.assertTrue(pack._gz_fits(one * pack.MOST_MEMBERS))
        self.assertFalse(pack._gz_fits(one * (pack.MOST_MEMBERS + 1)))
        began = time.monotonic()
        self.assertFalse(pack._gz_fits(one * 1_000_000))
        self.assertLess(time.monotonic() - began, 5)


if __name__ == "__main__":
    unittest.main()
