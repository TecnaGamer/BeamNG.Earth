"""The game's packed terrain textures made by the server (terrainprefill.py; 2026-11-14: 12 s and 5 s freezes at
128 mph, the game packing bngEarthGroundRock's textures on its main thread)."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bc7  # noqa: E402
import terraincache  # noqa: E402
import terrainprefill as tp  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
LEVEL_JSON = ROOT / "mod" / "beamng_earth" / "levels" / "beamng_earth" / "art" / "terrains" / "main.materials.json"
TERRAIN_LUA = ROOT / "mod" / "beamng_earth" / tp.TERRAIN_LUA
LUAJIT = shutil.which("luajit")
# the first 148 bytes of the game's own cache file e6fcfabef688536b.dds (bngEarthGroundRock's detail colour, written
# by BeamNG.drive 0.40 on 2026-11-14: 1024², 11 mips, DXGI_BC7_UNORM)
GAME_HEADER = bytes.fromhex(
    "444453207c00000007100a00000400000004000000001000010000000b000000" + "00" * 44
    + "2000000004000000445831300000000000000000000000000000000000000000081040000000000000000000000000000000000062000000"
    + "03000000000000000100000000000000")


def _png(a):
    b = io.BytesIO()
    Image.fromarray(np.asarray(a, np.uint8)).save(b, "PNG")
    return b.getvalue()


class KeysTest(unittest.TestCase):
    def test_rock_keys(self):
        """The four keys the game missed for bngEarthGroundRock (its log, 2026-11-14), from the path rules."""
        # (the stock colour maps: the layer's look when the server's zero-mean copies are missing, still prefilled)
        f = tp.with_stock_colour(tp.look_fields("rock/t_dirt_rocky/t_dirt_rocky", "rock/macro_rocky/t_macro_rocky"))
        keys ={p.what.split()[-2] + " " + p.kind: p.key for s in ("Detail", "Macro") for p in tp.slot_packs(f, s, 1024)}
        self.assertEqual(keys, {"detail color": "e6fcfabef688536b", "macro color": "fd2b60672cc54aae",
                                "detail pack": "67b10910fce45348", "macro pack": "9a3c37a62b7067cb"})
        level = tp.wanted(json.loads(LEVEL_JSON.read_text()), base_sizes=())
        for k in keys.values():
            self.assertIn(k, level, "the level's rock material")
        d = "/assets/materials/terrain/rock/t_dirt_rocky/t_dirt_rocky"
        self.assertEqual(tp.key((d + "_b.png",) * 3 + (d + "_ao.png",)), "e6fcfabef688536b")
        self.assertEqual(terraincache.base_key(d + "_b.png", d + "_ao.png"), "e6fcfabef688536b", "terraincache's rule")

    def test_base_slot_at_each_photo_size(self):
        """The level's flat base maps (terrain.lua baseMapFor): 2048 the plain names, sRGB colour, linear pack."""
        w = tp.wanted(json.loads(LEVEL_JSON.read_text()), base_sizes=(1024, 2048, 4096))
        base = {(p.px, p.kind): p for p in w.values() if " base " in p.what}
        self.assertEqual(sorted(base), [(n, k) for n in (1024, 2048, 4096) for k in ("color", "pack")])
        # (the game's own two 2048 files, 2026-11-14)
        self.assertEqual(base[2048, "color"].key, "32704c6398ec8cb6")
        self.assertEqual(base[2048, "pack"].key, "6c8c4a0c4f73bb93")
        self.assertEqual(base[2048, "color"].dxgi, bc7.DXGI_BC7_UNORM_SRGB)
        self.assertEqual(base[2048, "pack"].dxgi, bc7.DXGI_BC7_UNORM)
        self.assertTrue(base[4096, "pack"].sources[0].endswith("bngEarth_base_r_4096.png"))
        self.assertTrue(all(p.dxgi == bc7.DXGI_BC7_UNORM for p in w.values() if " base " not in p.what),
                        "detail / macro colour is linear in the game's cache")

    def test_header_is_the_games(self):
        self.assertEqual(bc7.header(1024, 1024, 11, bc7.DXGI_BC7_UNORM), GAME_HEADER)
        self.assertEqual(tp.expected_size(1024), 1398276, "the game's file size")


class CoverageTest(unittest.TestCase):
    """Every look terrain.lua can put on a TerrainMaterial has its packed textures in wanted()."""

    @staticmethod
    def lua_rows():
        out = subprocess.run([LUAJIT, str(ROOT / "mod" / "tests" / "dump_ground_looks.lua")], capture_output=True,
                             text=True, check=True, timeout=60).stdout
        rows = {}
        for line in out.splitlines():
            table, name, field, value = line.split("\t")
            rows.setdefault(table, {}).setdefault(name, {})[field] = value
        return rows

    @staticmethod
    def uncovered(rows, materials, want):
        """[(table, material, pack)] of the looks whose packs are not in want: a LOOKS entry stands for itself when the
        level does not define that material (made at runtime), a TILE_FALLBACK one over the level's material."""
        level = {n: v for n, v in materials.items() if isinstance(v, dict) and v.get("class") == "TerrainMaterial"}
        px = tp.level_slot_px(materials)
        miss = []
        for table, looks in rows.items():
            for name, f in looks.items():
                if table == "LOOKS" and name in level:
                    f = level[name]
                elif table == "TILE_FALLBACK":
                    f = {**level.get(name, {}), **f}
                for slot in ("Detail", "Macro"):
                    for p in tp.slot_packs(f, slot, px[slot]):
                        if p.key not in want:
                            miss.append((table, name, p.what.strip() or slot, p.kind))
        return miss

    @unittest.skipUnless(LUAJIT, "luajit")
    def test_every_look_covered(self):
        rows = self.lua_rows()
        self.assertIn("bngEarthGroundRock", rows["LOOKS"])
        self.assertIn("bngEarthGroundCobble", rows["TILE_FALLBACK"])
        materials = json.loads(LEVEL_JSON.read_text())
        want = tp.wanted(materials, TERRAIN_LUA.read_text(), base_sizes=())
        self.assertEqual(self.uncovered(rows, materials, want), [],
                         "a ground look of terrain.lua is not prefilled: define its material in the level "
                         "(tools/make_level_assets.py), or make terrainprefill.lua_looks read it")
        # a look terrain.lua would make at runtime, not in the level: caught
        extra = {"LOOKS": {"bngEarthGroundNew": tp.look_fields("x/new/t_new", "x/macro/t_macro")}}
        self.assertEqual(len(self.uncovered(extra, materials, want)), 4)

    def test_wet_steps_covered(self):
        """The wet look's steps (terrain.lua M.WET_FIELDS on the paved layers) are prefilled: the first damp and wet
        swap froze the game 12.4 s on the Steam Deck, the game packing them (broker wl2-wl6, 2026-11-28)."""
        text = TERRAIN_LUA.read_text()
        layers, steps = tp.lua_wet(text)
        self.assertIn("^bngEarthGroundAsphalt", layers)
        self.assertEqual(sorted(steps), [1, 2])
        self.assertEqual(steps[1]["roughnessBaseTex"], "bngEarth_base_h.png")
        self.assertEqual(steps[2]["baseColorMacroTex"], "beamngEarth_flat_1024.png")
        materials = json.loads(LEVEL_JSON.read_text())
        asphalt = materials["bngEarthGroundAsphalt"]
        want = tp.wanted(materials, text)
        px = tp.level_slot_px(materials)
        for step, fields in steps.items():
            g = dict(asphalt)
            g.update({k: tp.LEVEL_TERRAINS + v for k, v in fields.items()})
            for p in tp.slot_packs(g, "Macro", px["Macro"]):
                self.assertIn(p.key, want, f"wet {step} macro {p.kind}")
            for n in tp.BASE_SIZES:
                gb = {k: tp.base_map_for(v, n) if k.endswith("BaseTex") else v for k, v in g.items()}
                for p in tp.slot_packs(gb, "Base", n):
                    self.assertIn(p.key, want, f"wet {step} base {n} {p.kind}")
        dry = tp.wanted(materials, text.replace("M.WET_FIELDS", "M.WET_FIELDS_X"))
        self.assertGreater(len(want), len(dry), "the wet steps add packs of their own")

    @unittest.skipUnless(LUAJIT, "luajit")
    def test_wet_sources_from_evaluated_lua(self):
        """The packs the wet look's binds really ask for (terrain.lua applyWet evaluated under luajit, on each paved
        layer of the level and each paved fallback look over it, at each photo size and wet step) are all in wanted()."""
        materials = json.loads(LEVEL_JSON.read_text())
        text = TERRAIN_LUA.read_text()
        level = {n: v for n, v in materials.items() if isinstance(v, dict) and v.get("class") == "TerrainMaterial"}
        fallback = self.lua_rows().get("TILE_FALLBACK", {})
        mats = [(n, {k: v for k, v in f.items() if isinstance(v, str)}) for n, f in sorted(level.items())]
        mats += [(n, {**{k: v for k, v in level.get(n, {}).items() if isinstance(v, str)}, **f})
                 for n, f in sorted(fallback.items())]

        def lua_str(v):
            return "[==[" + str(v) + "]==]"
        with tempfile.NamedTemporaryFile("w", suffix=".lua", delete=False) as fh:
            fh.write("return {\n" + "".join(
                "{ name = %s, fields = { %s } },\n" % (lua_str(n), ", ".join(f"[ {lua_str(k)} ] = {lua_str(v)}"
                                                                           for k, v in sorted(f.items())))
                for n, f in mats) + "}\n")
            tmp = fh.name
        try:
            out = subprocess.run([LUAJIT, str(ROOT / "mod" / "tests" / "dump_wet_looks.lua"), tmp], capture_output=True,
                                 text=True, check=True, timeout=60).stdout
        finally:
            os.unlink(tmp)
        binds = {}
        for line in out.splitlines():
            px, step, i, field, value = line.split("\t")
            binds.setdefault((int(px), int(step), int(i)), {})[field] = value
        self.assertTrue(binds, "no paved layer evaluated")
        want = tp.wanted(materials, text)
        px_slot = tp.level_slot_px(materials)
        checked = 0
        for (px, step, i), f in sorted(binds.items()):
            name = mats[i - 1][0]
            packs = [p for p in tp.slot_packs(f, "Macro", px_slot["Macro"]) + tp.slot_packs(f, "Base", px)
                     if not (p.kind == "color" and "base" in p.what)]      # (the base colour: the block's photo)
            for p in packs:
                self.assertIn(p.key, want, f"{name} at {px} px, wet {step}: {p.kind} {p.sources}")
                checked += 1
        self.assertGreater(checked, 0)

    @unittest.skipUnless(LUAJIT, "luajit")
    def test_parse_matches_lua(self):
        """lua_looks' fields of the look() / golfLook() entries are what luajit evaluates (the path rules agree)."""
        rows = self.lua_rows()
        parsed = tp.lua_looks(TERRAIN_LUA.read_text())
        self.assertEqual(set(parsed["TILE_FALLBACK"]), set(rows["TILE_FALLBACK"]))
        self.assertGreaterEqual(len(parsed["LOOKS"]), 10)
        for table in ("LOOKS", "TILE_FALLBACK"):
            for name, f in parsed[table].items():
                self.assertEqual(f, rows[table][name], f"{table}.{name}")


class WetOrderTest(unittest.TestCase):
    """The wet look's packs at the photo size in use first and their readiness; the other sizes' base packs last."""

    def setUp(self):
        self.materials = json.loads(LEVEL_JSON.read_text())
        self.text = TERRAIN_LUA.read_text()
        self.want = tp.wanted(self.materials, self.text)

    def is_other_base(self, k, px):
        p = self.want[k]
        return " base " in f" {p.what} " and p.px != px

    def test_order(self):
        for px in tp.BASE_SIZES:
            wet = set().union(*tp.wet_layer_keys(self.materials, self.text, px).values())
            self.assertTrue(wet)
            keys = tp.order(self.want, px, wet)
            self.assertEqual(set(keys[:len(wet)]), wet, f"the wet packs at {px} px first")
            pos = {k: i for i, k in enumerate(keys)}
            others = [pos[k] for k in keys if self.is_other_base(k, px)]
            self.assertTrue(others)
            self.assertTrue(all(pos[k] < min(others) for k in keys if not self.is_other_base(k, px)),
                            "the other photo sizes' base packs last")
        self.assertEqual(tp.order(self.want), sorted(self.want), "no size: by key as before")

    def test_ready_without_prefill(self):
        got = []
        with mock.patch.object(tp, "ENABLED", False):
            tp.prefill("/nowhere", "/nowhere", active_px=2048, on_wet_ready=lambda px, ls: got.append((px, ls)))
        self.assertEqual(got, [(2048, None)], "no prefill: no gate, the wet look as before, at once")

    def test_layer_keys(self):
        lk = tp.wet_layer_keys(self.materials, self.text, 2048)
        self.assertIn("bngEarthGroundAsphalt", lk)
        self.assertTrue(all(lk.values()))
        for ks in lk.values():
            self.assertTrue(ks <= set(self.want), "every layer's wet keys are prefilled")

    def test_channels_16_bit(self):
        z = io.BytesIO()
        Image.fromarray(np.zeros((8, 8), np.uint16)).save(z, "PNG")
        got = tp.channels(z.getvalue(), 8)
        self.assertIsNotNone(got)
        self.assertEqual(got.shape, (8, 8, 3))
        self.assertFalse(got.any(), "the all-zero map: black")
        nz = io.BytesIO()
        Image.fromarray(np.full((8, 8), 300, np.uint16)).save(nz, "PNG")
        self.assertIsNone(tp.channels(nz.getvalue(), 8), "a nonzero 16-bit map: left to the game")
        shipped = (ROOT / "mod" / "beamng_earth" / "levels" / "beamng_earth" / "art" / "terrains"
                   / "beamngEarth_flat_1024.png").read_bytes()
        got = tp.channels(shipped, 1024)
        self.assertIsNotNone(got, "the shipped black map")
        self.assertFalse(got.any())

    def test_foreground_gate_inside_a_pack(self):
        holds = []
        img = np.zeros((256, 256, 4), np.uint8)
        with mock.patch.object(tp.pacer, "hold", lambda *a, **k: holds.append(1)):
            tp.dds_bytes(tp.Pack("pack", ("a", "b", "c", "c"), 256, False, "t"), img)
        self.assertGreaterEqual(len(holds), 8, "held between mip levels and bands, not only between packs")


class ServerWetReadyTest(unittest.TestCase):
    """earthd: the paved layers whose wet packs are ready reach every connection, once per change, and a change that
    came before the server had a loop or between hello and the first pose is not lost (Codex round 2 on b6ac08398)."""

    def setUp(self):
        import threading
        import types
        import earthd
        self.earthd, self.types = earthd, types
        self.s = types.SimpleNamespace(wet_lock=threading.Lock(), wet_ready={}, wet_version=0, loop=None,
                                       connections=[])
        self.s._send_wet_ready = lambda: earthd.Server._send_wet_ready(self.s)

    def conn(self):
        c = self.types.SimpleNamespace(s=self.s, sent=[])
        c.send = c.sent.append
        c.wet_packs_due = lambda: self.earthd.Connection.wet_packs_due(c)
        self.s.connections.append(c)
        return c

    def test_ready_sent_once(self):
        class Loop:
            def is_closed(self):
                return False

            def call_soon_threadsafe(self, fn):
                fn()
        self.s.loop = Loop()
        c = self.conn()
        c.wet_sent = 0
        self.earthd.Server.wet_packs_ready(self.s, 2048, ["bngEarthGroundAsphalt"])
        self.earthd.Server.wet_packs_ready(self.s, 2048, ["bngEarthGroundAsphalt"])
        self.earthd.Server.wet_packs_ready(self.s, 1024, None)
        self.assertEqual([m["ready"] for m in c.sent], [{"2048": ["bngEarthGroundAsphalt"]},
                                                        {"1024": "all", "2048": ["bngEarthGroundAsphalt"]}])
        self.earthd.Server.wet_packs_ready(self.types.SimpleNamespace(), 2048)    # (no lock: the tests' namespaces)

    def test_after_hello_before_any_tile(self):
        # hello's snapshot: nothing ready; the prefill finishes before the server has a loop (no broadcast)
        c = self.conn()
        c.wet_sent, hello = self.earthd.Server.wet_packs_msg(self.s)
        self.assertEqual(hello["ready"], {})
        self.earthd.Server.wet_packs_ready(self.s, 2048, ["bngEarthGroundAsphalt"])
        self.assertEqual(c.sent, [], "no loop: nothing sent yet")
        self.earthd.Connection.wet_packs_due(c)        # (the connection's next pose)
        self.assertEqual(c.sent, [{"type": "wet_packs", "ready": {"2048": ["bngEarthGroundAsphalt"]}}])
        self.earthd.Connection.wet_packs_due(c)
        self.assertEqual(len(c.sent), 1, "once")

    def test_loop_set_before_connections(self):
        text = (ROOT / "server" / "earthd.py").read_text()
        i_loop = text.index("server.loop = loop")
        i_serve = text.index("srv = await protocol.start_server(")
        self.assertLess(i_loop, i_serve, "the loop registered before the server accepts connections")


class SourceAssemblyTest(unittest.TestCase):
    def test_release_before_next_read_and_normal_alias(self):
        import weakref
        p = tp.Pack("pack", ("rough", "height", "normal", "normal"), 8, False, "")
        values = {"rough": 1, "height": 2, "normal": 3}
        live = []

        def check_released():
            self.assertTrue(all(ref() is None for ref in live))

        def decode(path, px, compact, red_only):
            check_released()
            self.assertTrue(compact)
            self.assertEqual(red_only, path != "normal")
            rgb = np.full((px, px, 3), values[path], np.uint8)
            rgb[:, :, 1] += 1
            live.append(weakref.ref(rgb))
            return rgb

        src = mock.Mock()
        src.read.side_effect = lambda path: path
        with mock.patch.object(tp, "channels", decode), mock.patch.object(tp.pacer, "pace", check_released):
            got = tp._collect_sources(p, src)
        self.assertEqual(src.read.call_count, 3)
        np.testing.assert_array_equal(got, np.broadcast_to([1, 2, 3, 4], (8, 8, 4)))

    def test_streamed_color_and_material_match_rgb_for_all_input_modes(self):
        paths = ("a", "b", "n", "n")
        for mode in ("L", "LA", "P", "RGB", "RGBA"):
            for kind in ("pack", "color"):
                with self.subTest(mode=mode, kind=kind):
                    images = {}
                    for offset, path in enumerate(dict.fromkeys(paths)):
                        rgb = np.arange(8 * 8 * 3, dtype=np.uint8).reshape(8, 8, 3) + offset
                        image = Image.fromarray(rgb).convert(mode)
                        data = io.BytesIO()
                        image.save(data, "PNG")
                        images[path] = data.getvalue()
                    src = mock.Mock()
                    src.read.side_effect = images.__getitem__
                    p = tp.Pack(kind, paths, 8, False, "")
                    expected = tp.pack_image(kind, [tp.channels(images[path], 8) for path in paths])
                    with mock.patch.object(tp.pacer, "pace"):
                        np.testing.assert_array_equal(tp._collect_sources(p, src), expected)

    def test_alias_and_failed_decodes(self):
        src = mock.Mock()
        p = tp.Pack("color", ("a",) * 4, 8, False, "")
        rgb = np.broadcast_to(np.array([9, 8, 7], np.uint8), (8, 8, 3))
        with mock.patch.object(tp, "channels", return_value=rgb), mock.patch.object(tp.pacer, "pace") as pace:
            got = tp._collect_sources(p, src)
            np.testing.assert_array_equal(got, np.broadcast_to([9, 8, 7, 9], (8, 8, 4)))
            pace.assert_called_once_with()
        src.read.assert_called_once_with("a")
        p = tp.Pack("color", ("a", "a", "a", "b"), 8, False, "")
        with mock.patch.object(tp, "channels", side_effect=[None, rgb]), mock.patch.object(tp.pacer, "pace") as pace:
            self.assertIsNone(tp._collect_sources(p, src))
            self.assertEqual(pace.call_count, 2)
            src.read.side_effect = OSError("unreadable")
            with self.assertRaisesRegex(OSError, "unreadable"):
                tp._collect_sources(p, src)
            self.assertEqual(pace.call_count, 2)


class PrefillTest(unittest.TestCase):
    PX = 16

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.user, self.game, self.mod = t / "user", t / "game", t / "mod"
        self.user.mkdir()
        n = self.PX
        rng = np.random.default_rng(7)

        def blocks(ch):     # (each 4 x 4 block one random value per channel: BC7 keeps a flat block nearly exactly)
            a = rng.integers(0, 256, (n // 4, n // 4, ch), np.uint8).repeat(4, 0).repeat(4, 1)
            return a[..., 0] if ch == 1 else a
        self.src = {"_b": blocks(3), "_ao": blocks(1), "_r": blocks(1), "_nm": blocks(3)}
        zdir = self.game / "content" / "assets" / "materials"
        zdir.mkdir(parents=True)
        with zipfile.ZipFile(zdir / "terrain.zip", "w") as z:
            for stem in ("d/t_d", "m/t_m"):
                for suf, a in self.src.items():
                    z.writestr(f"assets/materials/terrain/{stem}{suf}.png", _png(a))
        self.zip = zdir / "terrain.zip"
        self.height = np.full((n, n), 128, np.uint8)
        hdir = self.mod / "levels" / "beamng_earth" / "art" / "terrains"
        hdir.mkdir(parents=True)
        (hdir / "bngEarth_flat_h_1024.png").write_bytes(_png(self.height))
        mat = {"class": "TerrainMaterial", **tp.look_fields("d/t_d", "m/t_m")}
        self.materials = {"mat": mat, "set": {"class": "TerrainMaterialTextureSet", "detailTexSize": [n, n],
                                              "macroTexSize": [n, n]}}
        self.cache = Path(terraincache.cache_dir(str(self.user)))
        old = time.time() - 86400
        os.utime(self.zip, (old, old))

    def tearDown(self):
        self.tmp.cleanup()

    def run_prefill(self, **kw):
        args = dict(materials=self.materials, lua_text="", mod_src=str(self.mod), duty=1.0, base_sizes=())
        args.update(kw)
        return tp.prefill(str(self.user), str(self.game), **args)

    def levels(self, path):
        data = path.read_bytes()
        self.assertEqual(data[:148], bc7.header(self.PX, self.PX, 5, bc7.DXGI_BC7_UNORM))
        out, off, n = [], 148, self.PX
        while n:
            sz = max(1, n // 4) ** 2 * 16
            out.append(bc7.decode(data[off:off + sz], n, n).astype(np.int32))
            off, n = off + sz, n // 2
        self.assertEqual(off, len(data))
        return out

    def test_channels_and_mips(self):
        r = self.run_prefill()
        want = {p.key: p for p in tp.wanted(self.materials, base_sizes=()).values()}
        self.assertEqual(sorted(r["written"]), sorted(want))
        self.assertEqual(len(want), 4)
        s = {k: v.astype(np.int32) for k, v in self.src.items()}
        for k, p in want.items():
            top = self.levels(self.cache / (k + ".dds"))
            if p.kind == "color":
                exp = np.dstack([s["_b"], s["_ao"]])
            else:
                exp = np.dstack([s["_r"], self.height, s["_nm"][..., 0], s["_nm"][..., 1]])
            err = np.abs(top[0] - exp).mean((0, 1))
            self.assertTrue((err < 3).all(), (p, err))
            for c in range(4):                                 # each channel closest to its own source
                others = [np.abs(top[0][..., c] - exp[..., o]).mean() for o in range(4) if o != c]
                if exp[..., c].std() > 1:
                    self.assertLess(err[c], min(others), (p, c))
            mean = exp.reshape(-1, 4).mean(0)
            self.assertTrue((np.abs(top[-1][0, 0] - mean) < 6).all(), "1x1 mip = the mean")

    def test_box_mips(self):
        a = np.zeros((4, 4, 4), np.uint8)
        a[:2, :2] = 10
        a[0, 0] = 13
        chain = tp.box_mips(a)
        self.assertEqual([m.shape[0] for m in chain], [4, 2, 1])
        self.assertEqual(int(chain[1][0, 0, 0]), 11)       # (13 + 10 + 10 + 10 + 2) >> 2
        self.assertEqual(int(chain[2][0, 0, 0]), 3)

    def test_encode_paced_same_bytes(self):
        img = np.random.default_rng(1).integers(0, 256, (64, 2048, 4), np.uint8)
        self.assertEqual(tp.encode_paced(img), bc7.encode(img))

    def test_fresh_not_rewritten_outdated_is(self):
        self.assertEqual(len(self.run_prefill()["written"]), 4)
        again = self.run_prefill()
        self.assertEqual((again["written"], again["fresh"]), ([], 4), "up to date: nothing written")
        k = sorted(p.key for p in tp.wanted(self.materials, base_sizes=()).values())
        f0 = self.cache / (k[0] + ".dds")
        st = f0.stat()
        os.utime(f0, (self.zip.stat().st_mtime - 10,) * 2)  # older than the game's archive: outdated
        f1 = self.cache / (k[1] + ".dds")
        f1.write_bytes(f1.read_bytes()[:-16])                 # the wrong size
        r = self.run_prefill()
        self.assertEqual(sorted(r["written"]), sorted(k[:2]))
        self.assertGreater(f0.stat().st_mtime, self.zip.stat().st_mtime)
        self.assertEqual(f0.stat().st_size, st.st_size)

    def test_future_source(self):
        """A source dated ahead of the clock: the cache file is dated after it (else the game would pack again)."""
        ahead = time.time() + 3600
        os.utime(self.zip, (ahead, ahead))
        self.run_prefill()
        for f in self.cache.iterdir():
            self.assertGreater(f.stat().st_mtime, ahead)
        self.assertEqual(self.run_prefill()["written"], [])

    def test_off(self):
        self.assertEqual(tp.prefill(None, str(self.game), materials=self.materials)["written"], [])
        self.assertEqual(tp.prefill(str(self.user), None, materials=self.materials)["written"], [])
        with mock.patch.object(terraincache, "NO_PACK", True):
            self.assertEqual(self.run_prefill()["written"], [])
        with mock.patch.object(tp, "ENABLED", False):
            self.assertEqual(self.run_prefill()["written"], [])
        self.assertFalse(self.cache.exists())

    def test_wrong_size_or_missing_source_left_to_the_game(self):
        self.materials["set"]["detailTexSize"] = [32, 32]     # the sources are 16: the game resizes, not us
        self.materials["mat"]["baseColorMacroTex"] = "/assets/materials/terrain/m/gone_b.png"
        r = self.run_prefill()
        self.assertEqual(len(r["written"]), 1, r)             # the macro pack only
        self.assertEqual(sorted(w for _, w in r["skipped"]), ["source missing", "source not 32 px 8-bit",
                                                               "source not 32 px 8-bit"])

    WET_LUA = ("M.WET_LAYERS = { '^bngEarthGroundAsphalt' }\nM.WET_BLACK = 'blk.png'\nM.WET_FIELDS = {\n"
               "  [1] = {\n    { 'baseColorMacroTex', M.WET_BLACK },\n  },\n}\n")

    def wet_setup(self):
        """A paved layer (the fixture's material as bngEarthGroundAsphalt) whose wet step puts the level's blk.png on
        its macro colour: one wet pack (blk, blk, blk, the macro AO)."""
        hdir = self.mod / "levels" / "beamng_earth" / "art" / "terrains"
        (hdir / "blk.png").write_bytes(_png(np.zeros((self.PX, self.PX), np.uint8)))
        self.materials = {"bngEarthGroundAsphalt": self.materials["mat"], "set": self.materials["set"]}

    def run_wet(self):
        got = []
        r = self.run_prefill(lua_text=self.WET_LUA, active_px=self.PX, on_wet_ready=lambda px, ls: got.append((px, ls)))
        return r, got

    def test_wet_ready_only_verified(self):
        """A size is reported with the paved layers whose wet packs are on disk: written or fresh (Codex round 2)."""
        self.wet_setup()
        r, got = self.run_wet()
        self.assertEqual(got, [(self.PX, ["bngEarthGroundAsphalt"])], r)
        r, got = self.run_wet()             # (fresh now)
        self.assertEqual(got, [(self.PX, ["bngEarthGroundAsphalt"])], r)

    def test_wet_override_keeps_the_layer_dry(self):
        """A wet source some mod replaces: the pack is left to the game and the layer is NOT reported ready (the mod
        keeps it dry rather than the game packing it mid-drive); a mod the mod manager has off does not count."""
        self.wet_setup()
        mods = self.user / "mods"
        mods.mkdir()
        with zipfile.ZipFile(mods / "blackpack.zip", "w") as z:
            z.writestr("levels/beamng_earth/art/terrains/blk.png", _png(np.zeros((self.PX, self.PX), np.uint8)))
        r, got = self.run_wet()
        self.assertEqual(got, [(self.PX, [])], r)
        self.assertTrue(any("replaced" in w for _k, w in r["skipped"]), r)
        (mods / "db.json").write_text(json.dumps({"mods": {"blackpack": {"active": False}}}))
        r, got = self.run_wet()
        self.assertEqual(got, [(self.PX, ["bngEarthGroundAsphalt"])], "a disabled mod is not mounted: " + str(r))

    def test_sources_replaced_by_a_mod_or_the_user_folder_left_to_the_game(self):
        """A stock texture a mounted mod (zip or unpacked) or a loose user-folder file replaces in the game's VFS: its
        packs are not written (the key is the path alone: stock pixels would pass for the replacement's). Our own mod's
        files do not count (Codex review 2026-11-14)."""
        mods = self.user / "mods"
        (mods / "repo").mkdir(parents=True)
        with zipfile.ZipFile(mods / "repo" / "texturepack.zip", "w") as z:
            z.writestr("assets/materials/terrain/d/t_d_b.png", _png(self.src["_b"]))
        own = mods / "unpacked" / tp.MOD_NAME / "assets" / "materials" / "terrain" / "m"
        own.mkdir(parents=True)
        (own / "t_m_b.png").write_bytes(_png(self.src["_b"]))
        (mods / "multiplayer").mkdir()
        with zipfile.ZipFile(mods / "multiplayer" / "earth_mp.zip", "w") as z:    # (a BeamMP server's copy of ours)
            z.writestr("lua/ge/extensions/beamngEarth/core.lua", "")
            z.writestr("assets/materials/terrain/m/t_m_nm.png", _png(self.src["_nm"]))
        r = self.run_prefill()
        replaced = [k for k, w in r["skipped"] if "replaced" in w]
        self.assertEqual(len(replaced), 1, r)                 # the detail colour pack (t_d_b); our mod's t_m_b counts not
        self.assertEqual(len(r["written"]), 3, r)
        loose = self.user / "assets" / "materials" / "terrain" / "m"
        loose.mkdir(parents=True)
        (loose / "t_m_r.png").write_bytes(_png(self.src["_r"]))
        for f in self.cache.glob("*.dds"):
            f.unlink()
        r = self.run_prefill()
        self.assertEqual(len([k for k, w in r["skipped"] if "replaced" in w]), 2, r)   # + the macro pack (t_m_r)
        self.assertEqual(len(r["written"]), 2, r)
        lvl = self.user / "levels" / "beamng_earth" / "art" / "terrains"      # a loose level height replacement:
        lvl.mkdir(parents=True)                                               # both normal packs read it
        (lvl / "bngEarth_flat_h_1024.png").write_bytes(_png(self.height))
        for f in self.cache.glob("*.dds"):
            f.unlink()
        r = self.run_prefill()
        self.assertEqual(len([k for k, w in r["skipped"] if "replaced" in w]), 3, r)   # detail colour + both packs
        self.assertEqual(len(r["written"]), 1, r)                                       # the macro colour only


def _zip_bytes(names, deflate_member=None, compress=zipfile.ZIP_STORED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compress) as z:
        for n in names:
            z.writestr(n, (b"pixels " * 400) if n == deflate_member else b"x")
    return buf.getvalue()


def zlib_corrupt(raw, member, skip=0):
    """The zip's bytes with member's compressed data replaced by 0xff past skip header bytes (deflate: BTYPE 11,
    zlib.error; LZMA with skip 9: LZMAError; Zstandard: ZstdError)."""
    import struct
    zi = zipfile.ZipFile(io.BytesIO(raw)).getinfo(member)
    n, m = struct.unpack_from("<HH", raw, zi.header_offset + 26)
    at = zi.header_offset + 30 + n + m + skip
    k = zi.compress_size - skip
    return raw[:at] + b"\xff" * k + raw[at + k:]


class OverlayZipTest(unittest.TestCase):
    """tq273: a mod zip whose entry list zipfile cannot read must not stop the prefill, and must never count as 'no
    overlay' (Codex r273 P2). Round 3 (Codex r273b): there is no lenient reader of our own; whatever zipfile raises
    listing a mounted mod zip (a name flagged UTF-8 that is not, a damaged directory, MemoryError) makes every
    /assets/materials/ and /levels/ source count as replaced, the same whatever order the mods folder is walked in."""

    ODD = "assets/materials/it\u2019s.png"           # (flag 0x800, UTF-8 e2 80 99 -> 0x91: no UTF-8)

    def odd_zip(self, names):
        raw = _zip_bytes(names)
        self.assertEqual(raw.count(b"\xe2\x80\x99"), 2)
        return raw.replace(b"\xe2\x80\x99", b"\x91zz")     # (local + central name)

    def mods(self, d, files):
        os.makedirs(os.path.join(d, "mods", "sub"), exist_ok=True)
        for name, raw in files.items():
            with open(os.path.join(d, "mods", name), "wb") as f:
                f.write(raw)

    def test_odd_name_zip_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            self.mods(d, {"odd.zip": self.odd_zip([self.ODD, "assets/materials/terrain/Rock_d.png", "lua/x.lua"]),
                          "sub/good.zip": _zip_bytes(["levels/some/art/a.png"])})
            with self.assertRaises(UnicodeDecodeError):
                zipfile.ZipFile(os.path.join(d, "mods", "odd.zip"))
            src = tp.Sources(d, None)
            idx = src._overlay_index()
            self.assertIn("levels/some/art/a.png", idx, "the good zip beside it is still read")
            self.assertTrue(src._overlay_unknown, "the odd zip's files are unknown")
            self.assertTrue(src.overridden("/assets/materials/terrain/Rock_d.png"))
            self.assertTrue(src.overridden("/assets/materials/terrain/Grass_d.png"), "fail closed: any material")
            self.assertTrue(src.overridden("/levels/beamng_earth/art/x.png"))
            self.assertFalse(src.overridden("/temp/beamng_earth/x.png"), "the server's own squares still fill")
            self.assertFalse(hasattr(tp, "zip_names_tolerant"), "no lenient central-directory reader of our own")

    def test_any_listing_error_fails_closed(self):
        from unittest import mock
        real = zipfile.ZipFile

        def flaky(path, *a, **kw):
            if os.path.basename(str(path)) == "big.zip":
                raise MemoryError("a directory too large to hold")
            return real(path, *a, **kw)
        with tempfile.TemporaryDirectory() as d:
            self.mods(d, {"big.zip": _zip_bytes(["levels/x/y.png"]),
                          "sub/fine.zip": _zip_bytes(["levels/other/b.png"])})
            with mock.patch.object(tp.zipfile, "ZipFile", flaky):
                src = tp.Sources(d, None)
                self.assertIn("levels/other/b.png", src._overlay_index())
            self.assertTrue(src._overlay_unknown)
            self.assertTrue(src.overridden("/assets/materials/terrain/Grass_d.png"))

    def test_unreadable_zip_fails_closed(self):
        good = _zip_bytes(["assets/materials/terrain/Rock_d.png", "levels/some/art/a.png"])
        cut = good[:good.index(b"PK\x01\x02") + 10]       # (truncated inside its central directory)
        size = int.from_bytes(good[-10:-6], "little")       # (the end record's directory size, 4 too large)
        bad_cd = good[:-10] + (size + 4).to_bytes(4, "little") + good[-6:]
        for name, raw in (("cut.zip", cut), ("junk.zip", b"not a zip at all"),
                          ("cd.zip", bad_cd)):
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                self.mods(d, {name: raw, "sub/fine.zip": _zip_bytes(["levels/other/b.png"])})
                src = tp.Sources(d, None)
                self.assertIn("levels/other/b.png", src._overlay_index())
                self.assertTrue(src._overlay_unknown)
                self.assertTrue(src.overridden("/assets/materials/terrain/Grass_d.png"))
                self.assertTrue(src.overridden("/levels/beamng_earth/art/x.png"))
                self.assertFalse(src.overridden("/temp/beamng_earth/x.png"), "the server's own squares still fill")
                self.assertFalse(src.overridden("/art/x.png"))

    def test_off_mod_unreadable_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            self.mods(d, {"broken.zip": b"junk", "db.json": json.dumps({"mods": {"broken": {"active": False}}})
                          .encode()})
            src = tp.Sources(d, None)
            self.assertFalse(src.overridden("/levels/a/b.png"), "a mod the game has off is not mounted")

    def test_corrupt_stock_member_skips_one_pack(self):
        methods = [("deflate", zipfile.ZIP_DEFLATED, 0), ("lzma", zipfile.ZIP_LZMA, 9)]
        if hasattr(zipfile, "ZIP_ZSTANDARD"):       # (Python 3.14)
            methods.append(("zstd", zipfile.ZIP_ZSTANDARD, 0))
        for name, method, skip in methods:
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                mat = os.path.join(d, "game", "content", "assets", "materials")
                os.makedirs(mat)
                raw = _zip_bytes(["assets/materials/terrain/a.png", "assets/materials/terrain/b.png"],
                                 deflate_member="assets/materials/terrain/a.png", compress=method)
                with open(os.path.join(mat, "terrain.zip"), "wb") as f:
                    f.write(zlib_corrupt(raw, "assets/materials/terrain/a.png", skip))
                src = tp.Sources(d, os.path.join(d, "game"))
                self.assertIsNone(src.read("/assets/materials/terrain/a.png"), "a damaged member: no source")
                self.assertEqual(src.read("/assets/materials/terrain/b.png"), b"x")
                src.close()


if __name__ == "__main__":
    unittest.main()
