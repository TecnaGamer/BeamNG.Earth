"""tools/worldlab on a small made-up capture: what the replay shows and hides, what the renderer draws where, what the
checks find (and do not find on a sound world), the report, the browser replay, and what a capture refuses to touch."""
import base64
import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import shutil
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
import geotiles  # noqa: E402
import heightmap  # noqa: E402
import pack  # noqa: E402
import raster  # noqa: E402
import replay  # noqa: E402
import report  # noqa: E402
import roads  # noqa: E402
import scene  # noqa: E402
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

    def block(self, z=None, holes=None):
        """holes: a bool grid; the block then has the engine's terrain file too, by the server's writer."""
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
                 for n in ("M.CONTENT_WHATS", "M.SKIN_WHATS", "M.SIGN_WHATS", "local WHATS")}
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
        g = [vegetation.groups_list().index(n) for n in ("deciduous", "conifer")]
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


class ReportTest(Base):
    def test_sent_again_unchanged(self):
        w = self.sound()
        key, skin = centre_key(), {"road": (sheet(4, material="asphalt"), (0, 0, Z + 0.02))}
        w.road(key, skin, "roads_skin")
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
        for days, steady, want in ((("26", "27"), (0, 0), True), (("26", "26"), (0, 0), False), (("26", "27"), (1, 1), False),
                                   (("26", "27"), (1, 0), True)):
            for c, d, st in zip(caps, days, steady):
                c.meta.update(started=f"2026-12-{d}T23:00:00Z", settings=dict(capture.STEADY) if st else {})
            self.assertEqual("made on different days" in report.compare_text(report.compare(*caps)), want, (days, steady))
        for c in caps:
            c.meta.pop("started")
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


def worldlab_main():
    import importlib.util
    spec = importlib.util.spec_from_file_location("worldlab_main", ROOT / "tools" / "worldlab" / "__main__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class CaptureTest(Base):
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
                                           "viewM": 0, "lodPx": 0})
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
        import budget
        quick = {"viewDistanceMode": "fixed", "viewDistanceKm": capture.QUICK_VIEW_KM}
        self.assertEqual(of().given, {})
        self.assertEqual(of("--quick").given, quick)
        self.assertEqual(of("--quick").after_hello()[-1]["viewM"], capture.QUICK_VIEW_KM * 1000)
        self.assertEqual(of("--quick", "--setting", "viewDistanceMode=horizon").after_hello()[-1]["viewM"], 0)
        self.assertEqual(of("--steady").given, capture.STEADY)
        self.assertEqual(of("--steady", "--revamped-roads", "--setting", "seasonDate=07-01").given,
                         {**capture.STEADY, "seasonDate": "07-01", "expRoadRevamp": True})
        limit = budget.limit_mb
        for gb, want in ((64, "4"), (17, "4"), (8, None), (12, None)):          # (Max RAM is only ever lowered)
            with mock.patch.object(budget, "limit_mb", lambda gb_=None, setting=None, gb=gb: limit(gb, setting)), \
                    mock.patch("sys.stderr", io.StringIO()) as said:
                self.assertEqual(of("--small").given, {**quick, **({"maxRamGb": want} if want else {})}, gb)
                self.assertEqual("left at auto" in said.getvalue(), want is None)
        self.assertEqual(of("--small", "--setting", "maxRamGb=6").given["maxRamGb"], "6")
        # (a process of its own, as the command line's: nothing else has put the server's folder on the path)
        p = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ROOT / 'tools' / 'worldlab')!r}); "
                            "import capture; print(capture.small_ram())"], capture_output=True, text=True, cwd=self.tmp)
        self.assertIn(p.stdout.strip(), ("4", "None"), p.stderr)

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

    @unittest.skipUnless(os.path.isdir("/proc/self/task"), "Linux only")
    def test_usage_counts_workers_of_any_thread_and_ended_ones(self):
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
            p.stdin.write("\n")
            p.stdin.flush()
            self.assertEqual(p.stdout.readline(), "2\n")
            after = u.sample()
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
        self.assertEqual(Image.open(made[0]["path"]).size, (64, 64))
        code, out = self.run_cli("pick", cap, "32", "32", "--camera", "top:50", "--size", "64x64", "--json")
        self.assertEqual(json.loads(out)["kind"], "road")
        self.assertEqual(self.run_cli("check", cap), (0, "nothing found\n"))
        self.assertEqual(json.loads(self.run_cli("compare", cap, cap, "--json")[1])["changed"], [])
        self.assertTrue(json.loads(self.run_cli("report", cap, "--json")[1])["settled"])
        self.assertEqual({p: hashlib.sha256(Path(cap, p).read_bytes()).hexdigest() for p in before}, before)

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
            f"pagesdata/osmtags/{self.AT}/tiles/9_-1.otg": "osm", "airports/ourairports/current.json": "ourairports",
            f"airports/ourairports/{self.GEN}/airports.csv": "ourairports", f"airports/ourairports/{self.GEN}/runways.csv": "ourairports"}

    MADE = ("VERSION", "index.tsv", "telemetry_id", "blocks/02/x.npz", "plans/a/b.npz", "dem/decoded/v5m3/12/1/2.npy", "imagery/fin1-aa/9/1/2.jpg",
            "mapdata/v2/x/y.npz", "airports/run/a.pickle", "netgate/a.gate", "revisit/a", "dem/mapterhorn/0.0.13/_misses_migrated",
            "roadz/v3/a.npz", "pagesdata/session/x.json")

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
                  "mapdata/raw/osmtags/unreachable", "roadz/v3/ept/a.laz", f"airports/ourairports/{self.GEN}/x.pickle", "something/new.bin"):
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

    def test_packs_that_are_not_opened(self):
        good = self.pack()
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
            "no credits": lambda files, m, f: files.update({"ATTRIBUTION.txt": b""}), "no sources": lambda files, m, f: m.pop("sources"),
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


if __name__ == "__main__":
    unittest.main()
