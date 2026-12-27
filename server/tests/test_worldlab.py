"""tools/worldlab on a small made-up capture: what the replay shows and hides, what the renderer draws where, what the
checks find (and do not find on a sound world), the report, the browser replay, and what a capture refuses to touch."""
import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "tools" / "worldlab", ROOT / "server"):
    sys.path.insert(0, str(p))
import capture  # noqa: E402
import cdae  # noqa: E402
import checks  # noqa: E402
import geotiles  # noqa: E402
import raster  # noqa: E402
import replay  # noqa: E402
import report  # noqa: E402
import scene  # noqa: E402

LAT, LON = 40.0, -100.0
V = capture.VFS + "s1/"
N, BASE = 256, 100.0        # the block: 256 samples of 1 m round the origin, flat at 110 m
Z = 110.0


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
        self.meta = {"format": 1, "lat": LAT, "lon": LON, "settled": settled, "seconds": 9.0, "drive": {}}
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

    def block(self, z=None):
        z = np.full((N, N), Z) if z is None else z
        q = np.round((z - BASE) * 65536 / 100.0).astype(np.uint16)
        buf = io.BytesIO()
        Image.fromarray(q[::-1]).save(buf, "PNG")
        return {"cx": 0.0, "cy": 0.0, "heightmap": self.file(buf.getvalue(), "png"), "size": N, "squareSize": 1.0,
                "zBase": BASE, "maxHeight": 100.0}

    def anchor(self, z=None):
        self.add({"type": "hello", "nearVisual": "detail", "sessionId": "s1", "mapPort": 4711})
        self.add({"type": "anchor_ready", "requestId": 1, "anchorId": 1, "lat": LAT, "lon": LON, "groundZ": Z,
                  "terrain": self.block(z)})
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

    def road(self, key, parts, typ="roads_tile", rows=None, slots=None):
        """parts: {what: (shape bytes, pos)}; a skin's pos is in the anchor's world, a tile's in its key's frame."""
        data = {w: {"shape": self.file(b), "pos": list(p), "pivot": p[2]} for w, (b, p) in parts.items()}
        if rows:
            data["props"] = rows
        self.add({"type": typ, "anchorId": 1, "key": key, "data": data, "slots": slots or {}})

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

    def sound(self, name="cap"):
        w = self.world(name)
        w.anchor()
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


class ChecksTest(Base):
    def found(self, cap):
        return {(f["check"], f["severity"]): f for f in checks.run(cap)}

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
            f.write("Traceback (most recent call last):\n  File \"x.py\", line 3, in y\nKeyError: 7\n")
        self.assertEqual(self.found(cap)[("log", "error")]["examples"][0]["text"], "KeyError: 7")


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

    def test_compare(self):
        a, w = self.sound("a").done(), self.sound("b")
        w.road(centre_key(), {"bld": (box(5, 12), local(centre_key(), 30, 40, Z))})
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

    def test_the_player_answers_a_generation_swap(self):
        sent = []
        p = capture.Player(SimpleNamespace(send=sent.append), SimpleNamespace(add=lambda *a: None), SimpleNamespace())
        p.on({"type": "swap_end", "gen": 3})
        self.assertEqual(sent, [{"type": "swap_done", "gen": 3, "ok": True}])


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
        import importlib.util
        spec = importlib.util.spec_from_file_location("worldlab_main", ROOT / "tools" / "worldlab" / "__main__.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = mod.main(list(argv))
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


if __name__ == "__main__":
    unittest.main()
