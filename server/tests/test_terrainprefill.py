"""The game's packed terrain textures made by the server (terrainprefill.py; 2026-11-14: 12 s and 5 s freezes at
128 mph, the game packing bngEarthGroundRock's textures on its main thread)."""
import contextlib
import errno
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import weakref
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
WINTER_LUA = ROOT / "mod" / "beamng_earth" / "lua" / "ge" / "extensions" / "beamngEarth" / "winterlook.lua"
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


class StoredPhotoTest(unittest.TestCase):
    def test_png_unfiltered_rows_and_strided_input(self):
        import zlib
        a = np.arange(129 * 260 * 3, dtype=np.uint8).reshape(129, 260, 3)[::-1, ::-1]
        with mock.patch.object(terraincache, "PHOTO_PNG", True):
            data = terraincache.stored_photo(a)
        with Image.open(io.BytesIO(data)) as image:
            np.testing.assert_array_equal(np.asarray(image), a)
        self.assertEqual(data[37:41], b"IDAT")
        self.assertEqual(data[41:-16], zlib.compress(b"".join(b"\0" + r.tobytes() for r in a), 0))

    def test_png_invalid_channels(self):
        with self.assertRaises(ValueError):
            terraincache.stored_png(np.empty((2, 3, 4), dtype=np.uint8))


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

    def test_prefill_and_photo_ledger_use_the_same_checked_size(self):
        import terrainpacks
        for px in (1, 3, 4, 7, 1024, 2048, 4096):
            self.assertEqual(tp.expected_size(px), terrainpacks.ours_size(px))
        for px in (0, 2**32 - 1):
            with self.assertRaises(ValueError):
                terrainpacks.ours_size(px)

    def test_fresh_checks_both_dimensions_size_and_exact_timestamp(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "test.dds"
            data = bytearray(tp.expected_size(7))
            self.assertEqual(len(data), 244)
            data[:4] = b"DDS "
            data[12:20] = (7).to_bytes(4, "little") * 2
            path.write_bytes(data)
            os.utime(path, ns=(1700000000123456789,) * 2)
            timestamp = path.stat().st_mtime
            self.assertTrue(tp.fresh(path, 7, timestamp))
            self.assertFalse(tp.fresh(path, 7, timestamp + 0.000001))
            for offset in (0, 12, 16):
                bad = data.copy()
                bad[offset] ^= 1
                path.write_bytes(bad)
                self.assertFalse(tp.fresh(path, 7, 0))
            path.write_bytes(data[:-1])
            self.assertFalse(tp.fresh(path, 7, 0))
            with self.assertRaises(ValueError):
                tp.expected_size(0)
            self.assertFalse(tp.fresh(path, 0, 0))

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


class SnowLookTest(unittest.TestCase):
    """The winter snow look's packs (winterlook.lua, stock textures of Automation Test Track): the game packed the four
    itself at the first swap with snow, 8.5 to 12.5 s of standstill (11 runs, 2026-12; tq 799 A)."""

    def setUp(self):
        self.materials = json.loads(LEVEL_JSON.read_text())
        self.text, self.winter = TERRAIN_LUA.read_text(), WINTER_LUA.read_text()

    @unittest.skipUnless(LUAJIT, "luajit")
    def test_the_look_is_covered(self):
        """winterlook.snowLook() as luajit evaluates it, on the snow layer: every pack is in wanted(), and they are the
        ones the server's word is about (snow_packs)."""
        out = subprocess.run([LUAJIT, str(ROOT / "mod" / "tests" / "dump_snow_look.lua")], capture_output=True,
                             text=True, check=True, timeout=60).stdout
        rows = [ln.split("\t") for ln in out.splitlines()]
        name, = [r[1] for r in rows if r[0] == "material"]
        look = {r[1]: r[2] for r in rows if r[0] == "field"}
        self.assertEqual(len(look), 8)
        px = tp.level_slot_px(self.materials)
        need = [p.key for slot in ("Detail", "Macro")
                for p in tp.slot_packs({**self.materials[name], **look}, slot, px[slot])]
        self.assertEqual(len(need), 4)
        want = tp.wanted(self.materials, self.text, winter_text=self.winter)
        self.assertEqual([k for k in need if k not in want], [], "the snow look is not prefilled")
        self.assertEqual(sorted(p.key for p in tp.snow_packs(self.materials, self.winter)), sorted(need))
        self.assertEqual(tp.lua_snow(self.winter), (name, look), "the parse agrees with luajit")

    def test_the_keys_the_game_missed(self):
        """The game's own log lines, "cache not found" (weather-1228, swap2)."""
        packs = tp.snow_packs(self.materials, self.winter)
        self.assertEqual({p.key for p in packs}, {"02f8f7c4be2af441", "aebaab4604eb0587", "00c34de88f5aa445",
                                                  "d6ea65f4491e7fda"})
        self.assertEqual({p.px for p in packs}, {1024})

    def test_a_level_without_the_snow_material(self):
        """terrain.lua makes one the level's JSON lacks (the level ground's fields, M.LOOKS on top): the same four."""
        lacks = {n: v for n, v in self.materials.items() if n != "bngEarthGroundSnow"}
        self.assertEqual({p.key for p in tp.snow_packs(lacks, self.winter, self.text)},
                         {p.key for p in tp.snow_packs(self.materials, self.winter)})

    def test_only_added(self):
        """No other pack changes with the snow look, and without its text it asks for nothing."""
        dry, snowy = (tp.wanted(self.materials, self.text, winter_text=t) for t in ("", self.winter))
        self.assertEqual(set(snowy) - set(dry), {p.key for p in tp.snow_packs(self.materials, self.winter)})
        self.assertEqual({k: (p.sources, p.px, p.dxgi) for k, p in dry.items()},
                         {k: (snowy[k].sources, snowy[k].px, snowy[k].dxgi) for k in dry})
        self.assertEqual(set(tp.wanted(self.materials, self.text)), set(dry), "winter off: as before")

    def test_right_after_the_wet_look(self):
        want = tp.wanted(self.materials, self.text, winter_text=self.winter)
        wet = set().union(*tp.wet_layer_keys(self.materials, self.text, 2048).values())
        snow = {p.key for p in tp.snow_packs(self.materials, self.winter)}
        keys = tp.order(want, 2048, wet, snow)
        self.assertEqual(set(keys[:len(wet)]), wet)
        self.assertEqual(set(keys[len(wet):len(wet) + 4]), snow)


class WetOrderTest(unittest.TestCase):
    """The wet look's packs at the photo size in use first and their readiness; the other sizes' base packs last."""

    def setUp(self):
        self.materials = json.loads(LEVEL_JSON.read_text())
        self.text = TERRAIN_LUA.read_text()
        self.want = tp.wanted(self.materials, self.text)

    def is_other_base(self, k, px, want=None):
        p = (want or self.want)[k]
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

    # the run where the game packed 18 of our textures itself, 57.6 s, 15 of them before the first block
    # (gamecheck-1608-look/h2, 2026-12-27): 48 packs were done by then, these stood behind them, sorted by key
    LATE = """dc3d279d972ed4a1 e18fe4e23df9f1b1 ccbec2f6e13597e3 ea333d259aac8fda eb698e4b5a66584b d8785e1e701e05d6
        d7fa3bf9b2901ad3 f43b7c75c21df4a2 c765baf03dfd42f5 e5de0feed4c7faa0 f8dbc0133325c3b6 f240072c4a95900c
        cd1895fc311a6950 b7073544e4e5a735 a2830fe01c0dadb0 c5ca0445f33b8b60 a83d155b65ca27e3 e66953b5622790fb"""

    def test_the_first_areas_textures_come_early(self):
        """The level's own ground, then what most land blocks list, before the seldom ones and the stand-ins for files
        that are normally there (tq 799 E)."""
        winter = WINTER_LUA.read_text()
        for text in ("", winter):
            want = tp.wanted(self.materials, self.text, winter_text=text)
            wet = set().union(*tp.wet_layer_keys(self.materials, self.text, 2048).values())
            snow = {p.key for p in tp.snow_packs(self.materials, text)}
            keys = tp.order(want, 2048, wet, snow)
            self.assertEqual(sorted(keys), sorted(want), "the same packs")
            pos = {k: i for i, k in enumerate(keys)}
            late = [pos[k] for k in self.LATE.split()]
            self.assertLess(max(late), 48, "all done before that first block")
            dirt = [pos[k] for k, p in want.items() if "beamngEarthDirt" in p.names and k not in wet
                    and not self.is_other_base(k, 2048, want)]
            n = len(wet) + len(snow)
            self.assertEqual(sorted(dirt), list(range(n, n + len(dirt))), "the level's own ground right after")
            spare = [pos[k] for k, p in want.items() if not p.names and k not in wet | snow]
            others = [pos[k] for k in keys if self.is_other_base(k, 2048, want)]
            self.assertTrue(spare)
            self.assertLess(max(spare), min(others))
            self.assertGreater(min(spare), max(late))

    def test_a_blocks_own_materials_first(self):
        """What a block that is about to be shown lists goes ahead of the rest."""
        golf = frozenset({"bngEarthGroundGolfGreen", "bngEarthGroundPavers"})
        keys = tp.order(self.want, 2048, first=golf)
        mine = {k for k, p in self.want.items() if p.names & (golf | {tp.LEVEL_GROUND})
                and not self.is_other_base(k, 2048)}
        self.assertEqual(set(keys[:len(mine)]), mine)

    def test_common_names_are_ground_layers(self):
        self.assertLessEqual(set(tp.COMMON) | {tp.LEVEL_GROUND}, set(self.materials))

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

    def test_layer_keys_of_a_level_without_the_paved_layers(self):
        """Made by terrain.lua then (the level ground's base maps, M.LOOKS on top): the same packs, not half of them."""
        lk = tp.wet_layer_keys(self.materials, self.text, 2048)
        lacks = {n: v for n, v in self.materials.items() if n not in lk}
        self.assertEqual(tp.wet_layer_keys(lacks, self.text, 2048), lk)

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


class FirstAreaTest(unittest.TestCase):
    def test_a_blocks_materials_go_first(self):
        """earthd: what a block sent to a game lists, for prefill's first()."""
        import types
        import earthd
        s = types.SimpleNamespace(ground_first=frozenset())
        earthd.Server.ground_listed(s, [["bngEarthGroundBrick", "COBBLESTONE"], ["beamngEarthDirt", "DIRT"]])
        self.assertEqual(s.ground_first, {"bngEarthGroundBrick", "beamngEarthDirt"})
        kept = s.ground_first
        earthd.Server.ground_listed(s, [["bngEarthGroundBrick", "COBBLESTONE"]])
        self.assertIs(s.ground_first, kept)
        earthd.Server.ground_listed(types.SimpleNamespace(), [["x", "y"]])          # (the tests' stand-ins)

    def test_the_terrain_message_names_them(self):
        """Every block's message to a game goes through Connection.terrain_msg: its materials are asked for there."""
        import types
        import earthd
        conn = earthd.Connection.__new__(earthd.Connection)
        conn.s = types.SimpleNamespace(vfs_dir="v", layout=types.SimpleNamespace(block=1024), ground_first=frozenset(),
                                       note_base=lambda k, b: None)
        info = dict(ter="a.ter", heightmap="a.png", layers=[f"a_m{i}.png" for i in range(9)], mats=[0, 2], zBase=0,
                    maxHeight=128, q=1 / 512)
        with mock.patch.object(earthd.Connection, "far_cover", lambda *_a: {}):
            m = conn.terrain_msg(("a1", 0.0, 0.0), info)
        self.assertTrue(m["materials"])
        self.assertEqual(conn.s.ground_first, {n for n, *_ in m["materials"]})


class PrefillFixture(unittest.TestCase):
    """A game, a user folder and a mod with small textures."""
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

    ATT = "/levels/automation_test_track/art/terrains/"

    def snow_setup(self, px=None, drop=()):
        """The stock map's zip with small snow textures; -> winterlook.lua's text for them."""
        rng = np.random.default_rng(3)
        n = px or self.PX
        d = self.game / "content" / "levels"
        d.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(d / "automation_test_track.zip", "w") as z:
            for stem in ("t_snow", "t_macro_snow"):
                for suf, ch in (("_b", 3), ("_ao", 1), ("_r", 1), ("_nm", 3)):
                    if stem + suf not in drop:
                        a = rng.integers(0, 256, (n, n, ch), np.uint8)
                        z.writestr(f"{self.ATT[1:]}{stem}{suf}.png", _png(a[..., 0] if ch == 1 else a))
        self.materials["bngEarthGroundSnow"] = dict(self.materials["mat"])
        return WINTER_LUA.read_text()

    def failing(self, error, *keys):
        """staging.replace failing with error for these keys' files."""
        real = tp.staging.replace

        def replace(tmp, path):
            if any(k in path for k in keys):
                raise error
            real(tmp, path)
        return mock.patch.object(tp.staging, "replace", replace)

    WET_LUA = ("M.WET_LAYERS = { '^bngEarthGroundAsphalt' }\nM.WET_BLACK = 'blk.png'\nM.WET_FIELDS = {\n"
               "  [1] = {\n    { 'baseColorMacroTex', M.WET_BLACK },\n  },\n}\n")

    def blk(self):
        hdir = self.mod / "levels" / "beamng_earth" / "art" / "terrains"
        (hdir / "blk.png").write_bytes(_png(np.zeros((self.PX, self.PX), np.uint8)))

    def wet_setup(self):
        """A paved layer (the fixture's material as bngEarthGroundAsphalt) whose wet step puts the level's blk.png on
        its macro colour: one wet pack (blk, blk, blk, the macro AO)."""
        self.blk()
        self.materials = {"bngEarthGroundAsphalt": self.materials["mat"], "set": self.materials["set"]}


class PrefillTest(PrefillFixture):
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

    def test_native_pack_and_all_mips(self):
        """The kernels against NumPy: a pack of mirrored (strided) images and every mip of it upside down, each level
        paced and held for once; the sources untouched."""
        kernel = tp._prefill_kernel()
        rng = np.random.default_rng(179)
        images = [rng.integers(0, 256, (128, 128, 3), np.uint8)[:, ::-1] for _ in range(4)]
        originals = [img.copy() for img in images]
        for kind in ("color", "pack"):
            with self.subTest(kind):
                with mock.patch.object(kernel, "terrain_pack_rgba", wraps=kernel.terrain_pack_rgba) as pack:
                    actual = tp.pack_image(kind, images)
                    pack.assert_called_once()
                if kind == "color":
                    expected = np.dstack((images[0], images[3][..., 0]))
                else:
                    expected = np.dstack([img[..., c] for img, c in zip(images, (0, 0, 0, 1))])
                self.assertTrue(actual.flags.c_contiguous)
                np.testing.assert_array_equal(actual, expected)
                events = []
                with mock.patch.object(tp.pacer, "pace", lambda: events.append("pace")), \
                        mock.patch.object(tp.pacer, "hold", lambda: events.append("hold")), \
                        mock.patch.object(kernel, "terrain_box_mip", wraps=kernel.terrain_box_mip) as half:
                    levels = tp.box_mips(actual[::-1])
                    self.assertEqual(half.call_count, 7)
                self.assertEqual(events, ["pace", "hold"] * 7)
                self.assertEqual([len(level) for level in levels], [128, 64, 32, 16, 8, 4, 2, 1])
                expected = expected[::-1]
                for level in levels:
                    self.assertEqual(level.dtype, np.uint8)
                    np.testing.assert_array_equal(level, expected)
                    n = len(level)
                    if n > 1:
                        sums = expected.reshape(n // 2, 2, n // 2, 2, 4).sum(axis=(1, 3))
                        expected = ((sums + 2) >> 2).astype(np.uint8)
        for original, image in zip(originals, images):
            np.testing.assert_array_equal(original, image)

    def test_native_prefill_guards(self):
        kernel = tp._prefill_kernel()
        a = np.zeros((2, 2, 3), np.uint8)
        with self.assertRaises(ValueError):
            tp.pack_image("pack", [a, a, a, a[:1]])
        with self.assertRaises(ValueError):
            kernel.terrain_box_mip(a)
        with mock.patch.object(kernel, "TERRAIN_PREFILL_ABI", 0):
            with self.assertRaisesRegex(tp.fast.NativeMissing, "TERRAIN_PREFILL_ABI"):
                tp.pack_image("color", [a] * 4)

    def test_decoded_sources_are_freed_before_the_encode(self):
        """Up to three 4096 px RGB images (48 MB each) were held through a pack's paced encode, which takes seconds."""
        decoded, held = [], []
        channels, dds_bytes = tp.channels, tp.dds_bytes

        def decode(data, px):
            im = channels(data, px)
            decoded.append(weakref.ref(im))
            return im

        def encode(p, rgba):
            held.append(sum(im() is not None for im in decoded))
            return dds_bytes(p, rgba)
        with mock.patch.object(tp, "channels", decode), mock.patch.object(tp, "dds_bytes", encode):
            self.assertEqual(len(self.run_prefill()["written"]), 4)
        self.assertGreaterEqual(len(decoded), 8)
        self.assertEqual(held, [0] * 4)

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

    def test_snow_look_from_the_stock_maps_zip(self):
        winter = self.snow_setup()
        with mock.patch.object(tp.snowcover, "ON", False):
            self.assertEqual(len(self.run_prefill()["written"]), 4, "Winter off: the ground's own packs alone")
        snow = {p.key for p in tp.snow_packs(self.materials, winter)}
        r = self.run_prefill(winter_text=winter)            # (Winter switched on later: a new server start)
        self.assertEqual((set(r["written"]), r["fresh"], r["skipped"]), (snow, 4, []))
        for k in snow:
            self.assertTrue(tp.fresh(str(self.cache / (k + ".dds")), self.PX, 0))

    def test_winter_switch_reads_the_mods_own_file(self):
        """prefill takes winterlook.lua from the mod while Winter is on, and only then."""
        winter = self.snow_setup()
        f = self.mod / tp.WINTER_LUA
        f.parent.mkdir(parents=True)
        f.write_text(winter)
        for on, n in ((False, 4), (True, 4)):
            with self.subTest(on=on), mock.patch.object(tp.snowcover, "ON", on):
                self.assertEqual(len(self.run_prefill()["written"]), n)
        self.assertEqual(len(list(self.cache.glob("*.dds"))), 8)

    def test_no_stock_map_or_another_one(self):
        """A game without the stock map, with another version of it or a damaged zip: the rest is written as ever."""
        zp = self.game / "content" / "levels" / "automation_test_track.zip"
        cases = {"no map": (lambda: zp.unlink(), ["source missing"] * 4),
                 "a texture gone": (lambda: self.snow_setup(drop=("t_snow_b",)), ["source missing"]),
                 "another size": (lambda: self.snow_setup(px=32), ["source not 16 px 8-bit"] * 4),
                 "damaged": (lambda: zp.write_bytes(b"no zip"), ["source missing"] * 4)}
        for name, (change, why) in cases.items():
            with self.subTest(name):
                winter = self.snow_setup()
                change()
                shutil.rmtree(self.cache, ignore_errors=True)
                r = self.run_prefill(winter_text=winter)
                self.assertEqual(sorted(w for _, w in r["skipped"]), why)
                self.assertEqual((len(r["written"]), r["failed"]), (8 - len(why), []))

    def test_our_level_comes_from_our_mod(self):
        """/levels/beamng_earth/ is never read from the game's archives, whatever lies there."""
        with zipfile.ZipFile(self.zip.parents[2] / "beamng_earth.zip", "w") as z:
            z.writestr(tp.FLAT_H[1:], b"theirs")
        d = self.game / "content" / "levels"
        d.mkdir(parents=True)
        shutil.move(self.zip.parents[2] / "beamng_earth.zip", d / "beamng_earth.zip")
        src = tp.Sources(str(self.user), str(self.game), str(self.mod))
        self.addCleanup(src.close)
        self.assertEqual(src.read(tp.FLAT_H), _png(self.height))
        self.assertIsNone(src.read(tp.LEVEL_TERRAINS + "none.png"))
        self.assertEqual(src._zips, {}, "no archive opened for it")

    def test_a_mod_that_replaces_the_stock_snow(self):
        winter = self.snow_setup()
        (self.user / "mods").mkdir()
        with zipfile.ZipFile(self.user / "mods" / "snow.zip", "w") as z:
            z.writestr(self.ATT[1:] + "t_snow_b.png", b"x")
        r = self.run_prefill(winter_text=winter)
        self.assertEqual([w for _, w in r["skipped"]], ["source replaced by a mod or the user folder"])
        self.assertEqual(len(r["written"]), 7)

    def test_one_failed_write_leaves_the_others(self):
        """A file another program holds costs its own pack, never the rest of the run (tq 799 D): one warning with the
        count, no temporary file left, and the next run writes it."""
        keys = tp.order(tp.wanted(self.materials, base_sizes=()))
        made = {}
        with self.failing(PermissionError(13, "held", "secret/path"), *keys[:2]), \
                self.assertLogs(tp.log, "WARNING") as logs:
            r = self.run_prefill(made=made)
        self.assertEqual(sorted(r["written"]), sorted(keys[2:]), r)
        self.assertEqual([k for k, _ in r["failed"]], keys[:2])
        self.assertEqual(len(logs.records), 1, "one line, not one a pack")
        self.assertIn(" 2 ", logs.records[0].getMessage())
        self.assertNotIn("secret", logs.records[0].getMessage(), "no path in the line")
        left = [f for _, _, files in os.walk(self.tmp.name) for f in files if ".tmp" in f]
        self.assertEqual(left, [])
        self.assertEqual({k for k, m in made.items() if m is None}, set(keys[:2]))
        r = self.run_prefill(made=made)
        self.assertEqual((sorted(r["written"]), r["fresh"], r["failed"]), (sorted(keys[:2]), 2, []))
        self.assertEqual(sorted(made), sorted(keys))
        self.assertTrue(all(tp.stands(str(self.user), k, m) for k, m in made.items()), "what a hello looks for")

    def test_an_error_that_names_a_path(self):
        """Players' reports carry the log's end: an error's own text (a path, a user name) stays out of it."""
        with mock.patch.object(tp, "dds_bytes", mock.Mock(side_effect=ValueError("/home/secret/x"))), \
                self.assertLogs(tp.log, "INFO") as logs:
            self.run_prefill()
        self.assertNotIn("secret", " ".join(logs.output))
        self.assertIn("ValueError", " ".join(logs.output))

    def test_a_full_disk_ends_the_run(self):
        """No space: the packs after it would be encoded for nothing. Told once, the wet look's layers too."""
        import errno
        self.wet_setup()
        got, encoded, real = [], [], tp.dds_bytes
        with self.failing(OSError(errno.ENOSPC, "no space"), ".dds"), self.assertLogs(tp.log, "WARNING"), \
                mock.patch.object(tp, "dds_bytes", lambda *a: encoded.append(1) or real(*a)):
            r = self.run_prefill(lua_text=self.WET_LUA, active_px=self.PX,
                                 on_wet_ready=lambda px, ls: got.append((px, ls)))
        self.assertEqual((r["written"], len(r["failed"]), len(encoded)), ([], 1, 1))
        self.assertEqual(got, [(self.PX, [])], "the paved layers stay dry")

    def test_the_snow_looks_word(self):
        """All four verified, or not ready: on_snow_ready once a run, never from the wet look's run alone (tq 799)."""
        winter = self.snow_setup()

        def word(**kw):
            got = []
            self.run_prefill(on_snow_ready=got.append, **{"winter_text": winter, **kw})
            return got
        self.assertEqual(word(only_wet=True, active_px=self.PX), [])
        self.assertEqual(word(), [True], "written")
        self.assertEqual(word(), [True], "there already")
        self.assertEqual(word(winter_text=""), [False], "no snow look: nothing verified")
        with mock.patch.object(tp, "ENABLED", False):
            self.assertEqual(word(), [], "no prefill: no word, so not ready")
        k = sorted(p.key for p in tp.snow_packs(self.materials, winter))[0]
        (self.cache / (k + ".dds")).unlink()
        with self.failing(PermissionError(13, "held"), k):
            self.assertEqual(word(), [False], "one could not be written")
        (self.user / "mods").mkdir()
        with zipfile.ZipFile(self.user / "mods" / "snow.zip", "w") as z:
            z.writestr(self.ATT[1:] + "t_snow_b.png", b"x")
        self.assertEqual(word(), [False], "a mod's own snow texture: that pack is the game's to make")

    def test_the_snow_looks_word_needs_all_four(self):
        """Codex on 4fa8162b9: a level without the snow layer's material gave the word for the two colour packs alone,
        and the game packed the two others of the material terrain.lua makes. Now those too; no word for fewer."""
        winter, got = self.snow_setup(), []
        four = {p.key for p in tp.snow_packs(self.materials, winter)}
        f = self.materials.pop("bngEarthGroundSnow")
        looks = "M.LOOKS = {\n  bngEarthGroundSnow = look('d/t_d', 4, 'm/t_m', 32, 0.12),\n}\n"
        self.run_prefill(winter_text=winter, lua_text=looks, on_snow_ready=got.append)
        self.assertEqual((got, len(four)), ([True], 4))
        self.assertEqual([k for k in four if not (self.cache / (k + ".dds")).exists()], [], "said, but not there")
        for drop, n in (("height", 2), ("heightMacro", 3)):
            with self.subTest(drop), mock.patch.object(tp.snowcover, "ON", True), \
                    self.assertLogs(tp.log, "WARNING") as logs:
                got.clear()
                self.materials["bngEarthGroundSnow"] = {k: v for k, v in f.items() if not k.startswith(drop)}
                self.run_prefill(winter_text=winter, lua_text=looks, on_snow_ready=got.append)
                self.assertEqual(got, [False])
                self.assertIn(f"{n} of the snow look's 4", "\n".join(logs.output))

    def test_no_word_for_a_pack_that_is_gone_again(self):
        """The folder cleared between a look's first pack and its last one: written, but not there when it is said."""
        winter = self.snow_setup()
        real, n, got, made = tp.write, [], [], {}

        def write(path, *a):
            n.append(1)
            if len(n) == 4:
                shutil.rmtree(self.cache)
                self.cache.mkdir(parents=True)
            real(path, *a)
        with mock.patch.object(tp, "write", write):
            r = self.run_prefill(winter_text=winter, on_snow_ready=got.append, made=made)
        self.assertEqual(got, [False])
        self.assertEqual(sorted(w for _k, w in r["failed"]), ["gone again"] * 3, "counted, so the log says why")
        self.assertEqual([made[k] for k, _w in r["failed"]], [None] * 3, "and made again at the next look")

    def test_no_word_from_a_run_cut_short(self):
        """stop() ends the run before a look's packs are through: the run after it says the word, this one nothing."""
        winter = self.snow_setup()
        self.blk()
        self.materials["bngEarthGroundAsphalt"] = self.materials.pop("mat")
        wet = set().union(*tp.wet_layer_keys(self.materials, self.WET_LUA, self.PX, ()).values())
        for packs, want in ((1, []), (len(wet) + 1, ["wet"])):
            with self.subTest(packs=packs):
                shutil.rmtree(self.cache, ignore_errors=True)
                asked, got = [], []
                r = self.run_prefill(lua_text=self.WET_LUA, winter_text=winter, active_px=self.PX,
                                     on_wet_ready=lambda *_a: got.append("wet"),
                                     on_snow_ready=lambda _ok: got.append("snow"),
                                     stop=lambda: asked.append(1) or len(asked) > packs)
                self.assertEqual((r["cut"], len(r["written"]), got), (True, packs, want))

    def test_a_pack_left_to_the_game_is_not_made(self):
        """made: what the server answers for. A pack a mod's texture took over since is the game's."""
        made = {}
        self.run_prefill(made=made)
        self.assertEqual(len(made), 4)
        (self.user / "mods").mkdir()
        with zipfile.ZipFile(self.user / "mods" / "ground.zip", "w") as z:
            z.writestr("assets/materials/terrain/d/t_d_b.png", b"x")
        r = self.run_prefill(made=made)
        (k, why), = r["skipped"]
        self.assertIn("replaced", why)
        self.assertNotIn(k, made)
        self.assertEqual(len(made), 3)

    def test_stands(self):
        made = {}
        self.run_prefill(made=made)
        k, m = sorted(made.items())[0]
        f = self.cache / (k + ".dds")
        self.assertTrue(tp.stands(str(self.user), k, m))
        now = f.stat().st_mtime
        os.utime(self.zip, (now + 5, now + 5))
        self.assertFalse(tp.stands(str(self.user), k, m), "its source is newer now")
        os.utime(self.zip, (now - 5, now - 5))
        self.assertTrue(tp.stands(str(self.user), k, m))
        f.unlink()
        self.assertFalse(tp.stands(str(self.user), k, m))

    def test_a_held_prefill_does_not_sleep_the_wait_again(self):
        """pace() after hold(): the wait behind a teleport's first block is no busy time (18 s of sleep after a 6 s
        block at duty 0.25), the work before and after it is, all of it."""
        clock, slept = [100.0], []
        held = [6.0]

        def wait(s):
            slept.append(s)
            clock[0] += s

        def hold(*_a):
            clock[0] += held[0]
        with mock.patch.object(tp.pacer.time, "perf_counter", lambda: clock[0]), \
                mock.patch.object(tp.pacer._exit, "wait", wait), mock.patch.object(tp.pacer, "hold", hold):
            tp.pacer.enable(0.25)
            self.addCleanup(tp.pacer.enable, 1.0)
            for held[0] in (6.0, 0.0):          # (a wait, and none: the same share)
                del slept[:]
                for _ in range(10):
                    clock[0] += 0.02
                    tp.pacer.pace()
                    tp.hold()
                self.assertAlmostEqual(sum(slept), 3 * 0.06 * 3, places=6)
                clock[0] += 0.04                # (0.02 s left over from the ten, and this: one more slice)
                tp.pacer.pace()
                self.assertAlmostEqual(sum(slept), 3 * 0.24, places=6)

    def test_first_asked_again_while_it_runs(self):
        """A block's materials named in the middle of a run: their packs are the next ones, each still made once."""
        extra = {k: v.replace("/materials/terrain/", "/materials/extra/") for k, v in
                 tp.look_fields("d/t_d", "m/t_m").items()}
        with zipfile.ZipFile(self.zip) as a, zipfile.ZipFile(self.zip.with_name("extra.zip"), "w") as b:
            for n in a.namelist():
                b.writestr(n.replace("/terrain/", "/extra/"), a.read(n))
        self.materials = {"z": self.materials["mat"], "a": {"class": "TerrainMaterial", **extra},
                          "set": self.materials["set"]}
        want = tp.wanted(self.materials, base_sizes=())
        self.assertEqual(len(want), 8)
        done, real = [], tp.write

        def write(path, *a):
            done.append(os.path.basename(path)[:-4])
            real(path, *a)
        name, = want[tp.order(want)[-1]].names          # (the material of the last pack, asked for after the first)
        with mock.patch.object(tp, "write", write):
            r = self.run_prefill(first=lambda: frozenset({name} if done else ()))
        self.assertEqual((sorted(done), len(r["written"])), (sorted(want), 8))
        mine = {k for k, p in want.items() if name in p.names} - {done[0]}
        self.assertEqual(set(done[1:1 + len(mine)]), mine, "right after the one in work")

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

    def test_wet_ready_not_for_a_part(self):
        """A paved layer whose own fields give fewer packs than its wet step binds, or none, is not ready."""
        self.wet_setup()
        f = self.materials["bngEarthGroundAsphalt"]
        for drop in (("normalMacroTex",), ("normalMacroTex", "aoMacroTex")):
            with self.subTest(drop):
                self.materials["bngEarthGroundAsphalt"] = {k: v for k, v in f.items() if k not in drop}
                self.assertEqual(self.run_wet()[1], [(self.PX, [])])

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


class ServerGroundPacksTest(PrefillFixture):
    """earthd's side with the real prefill: at its first start after an update the game moves its user folder's content
    away, with the packs the server has written by then (tq547run, 2026-12-15: 28 s of the game packing them itself). A
    game's hello says what is there now, and has the rest made again, the looks that wait for a word first (tq 799)."""

    def setUp(self):
        super().setUp()
        import functools
        import threading
        import types
        import earthd
        self.earthd, self.E, self.threading = earthd, earthd.Server, threading
        self.winter = self.snow_setup()
        self.materials["bngEarthGroundAsphalt"] = self.materials.pop("mat")
        self.blk()

        class Stand(types.SimpleNamespace):         # (a server without a world: earthd's own methods on it)
            def __getattr__(self, n):
                return getattr(earthd.Server, n).__get__(self)
        self.s = Stand(wet_lock=threading.Lock(), wet_ready={}, wet_version=0, snow_ready=None, loop=None,
                       connections=[], base_px=self.PX, near_visual="", ground_dirs=(str(self.user), str(self.game)),
                       ground_lock=threading.Lock(), ground_packs={}, ground_asked=False, ground_waits=False,
                       ground_back=False, ground_first=frozenset())
        self.wet = set().union(*tp.wet_layer_keys(self.materials, self.WET_LUA, self.PX, ()).values())
        self.snow = {p.key for p in tp.snow_packs(self.materials, self.winter)}
        self.all = set(tp.wanted(self.materials, self.WET_LUA, (), self.winter))
        self.assertEqual((len(self.wet), len(self.snow), len(self.all)), (2, 4, 9))
        self.did, self.now, self.most, self.runs = [], 0, 0, 0
        self.pause_at, self.inside, self.go = None, threading.Event(), threading.Event()
        real_write, real_prefill = tp.write, tp.prefill

        def write(path, *a):
            k = os.path.basename(path)[:-4]
            real_write(path, *a)
            self.did.append(k)
            if self.pause_at == len(self.did):
                self.inside.set()
                self.go.wait(20)

        def prefill(*a, **kw):
            self.now += 1
            self.runs += 1
            self.most = max(self.most, self.now)
            try:
                return functools.partial(real_prefill, materials=self.materials, lua_text=self.WET_LUA,
                                         winter_text=self.winter, mod_src=str(self.mod), duty=1.0,
                                         base_sizes=())(*a, **kw)
            finally:
                self.now -= 1
        for mod, name, fn in ((tp, "write", write), (tp, "prefill", prefill), (tp.snowcover, "ON", True),
                              (earthd.terraintexmod, "ensure", lambda *_a: self.did.append("squares")),
                              (earthd, "BASE_SIZES", (self.PX, 32))):
            m = mock.patch.object(mod, name, fn)
            m.start()
            self.addCleanup(m.stop)

    def word(self):
        m = self.E.wet_packs_msg(self.s)[1]
        return m["ready"], m.get("snow")

    READY = {"16": ["bngEarthGroundAsphalt"]}

    def started(self, fn):
        """The threads fn started."""
        before = set(self.threading.enumerate())
        fn()
        return [t for t in self.threading.enumerate() if t not in before]

    def hello(self):
        return self.started(lambda: self.E.ground_packs_check(self.s))

    def settled(self, threads):
        for t in threads:
            t.join(20)
            self.assertFalse(t.is_alive())

    def paused(self, at):
        """A first prefill that waits right after its at-th written pack ("squares" counts)."""
        self.pause_at = at
        t = self.threading.Thread(target=self.s._ground_textures, args=self.s.ground_dirs)
        t.start()
        self.assertTrue(self.inside.wait(20))
        return t

    def files(self):
        return {f.name[:-4] for f in self.cache.glob("*.dds")}

    def test_the_squares_before_the_snow(self):
        """terraintex's PNGs do not wait for the snow packs: the mod looks for them once, before the first block."""
        self.assertEqual(self.word(), ({}, False))
        self.s._ground_textures(*self.s.ground_dirs)
        self.assertEqual((set(self.did[:2]), self.did[2], set(self.did[3:7])), (self.wet, "squares", self.snow))
        self.assertEqual((self.files(), self.word()), (self.all, (self.READY, True)))

    def test_cleared_while_the_prefill_runs(self):
        first = self.paused(8)                      # (wet, squares, snow, one more)
        self.assertEqual(self.word(), (self.READY, True))
        shutil.rmtree(self.cache)                   # (the game's clean-up, then its mod's hellos)
        threads = self.hello()
        self.assertEqual(self.word(), ({}, False), "this hello's answer already")
        threads += self.hello() + self.hello()
        self.assertEqual(len(threads), 1, "one look waits, however many hellos")
        words = []
        for n in ("wet_packs_ready", "snow_packs_ready"):
            real = getattr(self.s, n)
            setattr(self.s, n, lambda *a, real=real: (words.append((a, self.files())), real(*a)))
        self.go.set()
        self.settled([first] + threads)
        again = self.did[8:]
        self.assertEqual((set(again[:2]), again[2], set(again[3:7])), (self.wet, "squares", self.snow),
                         "the wet look's, then the snow look's, before what the run had left")
        self.assertEqual((self.files(), self.word(), self.most), (self.all, (self.READY, True), 1))
        self.assertEqual(sorted(again), sorted([*self.all, "squares"]), "each made once more")
        self.assertTrue(words)
        for a, there in words:
            self.assertLessEqual(self.wet if len(a) == 2 else self.snow, there, "nothing said that is not there")

    def client(self, loop=True):
        """A connected game that was told the state now. loop: the server's event loop runs (each call at once)."""
        class Loop:
            def is_closed(self):
                return False

            def call_soon_threadsafe(self, fn):
                fn()
        self.s.loop = Loop() if loop else None
        c = mock.Mock(spec=["send"], s=self.s, sent=[])
        c.send = c.sent.append
        c.wet_packs_due = lambda: self.earthd.Connection.wet_packs_due(c)
        c.wet_sent = self.E.wet_packs_msg(self.s)[0]
        self.s.connections.append(c)
        return c

    def unseen_here(self, k):
        """terrainprefill.stands: one failed look at pack k, on this thread (the hello's) alone."""
        real, here = tp.stands, self.threading.current_thread()
        return mock.patch.object(tp, "stands", lambda u, q, m: not (
            q == k and self.threading.current_thread() is here) and real(u, q, m))

    def looks(self):
        """(a snow pack, the words without it), (a wet pack, the words without it)"""
        return ("snow", min(self.snow), (self.READY, False)), ("wet", min(self.wet), ({}, True))

    def test_one_failed_look_at_a_hello(self):
        """The hello could not read a file (a virus scanner), the prefill's thread can: nothing is gone, and the word
        that was taken back comes again (it stayed away until the server's next start)."""
        self.s._ground_textures(*self.s.ground_dirs)
        for look, k, without in self.looks():
            with self.subTest(look), self.unseen_here(k):
                with self.s.ground_lock:
                    threads = self.hello()
                    self.assertEqual(self.word(), without)
                self.settled(threads)
                self.assertEqual(self.word(), (self.READY, True))
        n = self.runs
        self.settled(self.hello())
        self.assertEqual((self.runs, self.files()), (n, self.all), "and no more")

    def test_a_pack_away_and_back_before_the_look(self):
        self.s._ground_textures(*self.s.ground_dirs)
        for look, k, without in self.looks():
            f = self.cache / (k + ".dds")
            with self.subTest(look):
                with self.s.ground_lock:
                    f.rename(f.with_suffix(".away"))
                    threads = self.hello()
                    self.assertEqual(self.word(), without)
                    f.with_suffix(".away").rename(f)
                self.settled(threads)
                self.assertEqual(self.word(), (self.READY, True))

    def test_one_failed_look_while_the_prefill_runs(self):
        """... and it comes before that run's next pack, not after the minute the run may take."""
        for i in (0, 1):
            with self.subTest(self.looks()[i][0]):
                shutil.rmtree(self.cache, ignore_errors=True)
                self.did.clear()
                self.inside.clear()
                self.go.clear()
                self.s.wet_ready, self.s.snow_ready = {}, None
                self.s.ground_packs.clear()
                first = self.paused(8)
                _look, k, without = self.looks()[i]
                with self.unseen_here(k):
                    threads = self.hello()
                    self.assertEqual(self.word(), without)
                    c = self.client()
                    there = []
                    c.send = lambda m: there.append((m["ready"], m["snow"], len(self.files())))
                    self.go.set()
                    self.settled([first] + threads)
                self.assertEqual(there, [(self.READY, True, 7)], "told once, two packs before the end")
                self.assertEqual((self.files(), self.did.count("squares"), self.most), (self.all, 2, 1))
                self.s.connections.clear()

    def test_a_word_that_cannot_come_is_no_loop(self):
        """A real reason: one more run at each hello, which logs it, and the word at the first hello after it is gone."""
        zpath = self.game / "content" / "levels" / "automation_test_track.zip"
        good, mods = zpath.read_bytes(), self.user / "mods"
        t = zpath.stat().st_mtime

        def broken(data):
            zpath.write_bytes(data)
            os.utime(zpath, (t, t))

        def modded():
            mods.mkdir()
            with zipfile.ZipFile(mods / "snow.zip", "w") as z:
                z.writestr(self.ATT[1:] + "t_snow_b.png", b"x")
        nothing = contextlib.nullcontext
        real, one = tp.stands, min(self.snow)
        cases = (
            ("a mod's texture", modded, lambda: shutil.rmtree(mods), nothing, "replaced by a mod"),
            ("the stock map unreadable", lambda: broken(b"no zip"), lambda: broken(good), nothing, "source missing"),
            ("a full disk", None, None, lambda: self.failing(OSError(errno.ENOSPC, "No space left on device"), one),
             "No space left"),
            ("gone when it is said", None, None,
             lambda: mock.patch.object(tp, "stands", lambda u, k, m: k != one and real(u, k, m)), "gone again"),
            ("off", None, None, lambda: mock.patch.object(tp, "ENABLED", False), "terrain prefill: off"),
            ("no game folder", lambda: setattr(self.s, "ground_dirs", (str(self.user), None)),
             lambda: setattr(self.s, "ground_dirs", (str(self.user), str(self.game))), nothing, "terrain prefill: off"),
        )
        for what, begin, end, during, why in cases:
            with self.subTest(what):
                shutil.rmtree(self.cache, ignore_errors=True)
                self.s.wet_ready, self.s.snow_ready = {}, None
                self.s.ground_packs.clear()
                begin and begin()
                with during():
                    with self.assertLogs("earthd", "INFO") as logs:
                        self.s._ground_textures(*self.s.ground_dirs)
                    self.assertIn(why, "\n".join(logs.output))
                    self.assertIs(self.word()[1], False)
                    for _ in range(2):
                        n, v = self.runs, self.s.wet_version
                        with self.assertLogs("earthd", "INFO") as logs:
                            self.settled(self.hello())
                        self.assertIn(why, "\n".join(logs.output))
                        self.assertEqual((self.runs - n, self.word()[1]), (2, False), "one try: its two parts")
                        self.assertEqual(self.s.wet_version, v, "nothing new to say")
                end and end()
                self.settled(self.hello())
                self.assertEqual((self.word(), self.files()), ((self.READY, True), self.all))
                n = self.runs
                self.settled(self.hello())
                self.assertEqual(self.runs, n, "and no more")

    def test_no_paved_layer_verified(self):
        """The wet look's word with no layer in it (the game's archive held by another program at the start): one more
        run at the next hello too, Winter off or on."""
        good, t = self.zip.read_bytes(), self.zip.stat().st_mtime
        with mock.patch.object(tp.snowcover, "ON", False):
            for data, ready, runs in ((b"no zip", [], 2), (b"no zip", [], 2), (good, self.READY["16"], 2),
                                      (good, self.READY["16"], 0)):
                self.zip.write_bytes(data)
                os.utime(self.zip, (t, t))
                n = self.runs
                self.settled(self.hello())
                self.assertEqual((self.word()[0], self.runs - n), ({"16": ready}, runs))

    def test_a_run_that_fails_says_it_at_the_next_hello(self):
        """An error between the prefill's two parts: the snow look's word is still due."""
        def broken(*_a):
            raise RuntimeError("test")
        with mock.patch.object(self.earthd.terraintexmod, "ensure", broken), self.assertRaises(RuntimeError):
            self.s._ground_textures(*self.s.ground_dirs)
        self.assertEqual(self.word(), (self.READY, False))
        self.settled(self.hello())
        self.assertEqual(self.word(), (self.READY, True))

    def test_the_games_hear_a_word_taken_back(self):
        """Not only the game whose hello it was: every connected one, at once through the loop or at its next pose."""
        self.s._ground_textures(*self.s.ground_dirs)
        for look, k, (ready, snow) in self.looks():
            for loop in (True, False):
                with self.subTest(look, loop=loop):
                    c = self.client(loop)
                    v = self.s.wet_version
                    with self.s.ground_lock:
                        (self.cache / (k + ".dds")).unlink()
                        threads = self.hello()
                        self.assertEqual(self.s.wet_version, v + 1)
                        if not loop:
                            self.assertEqual(c.sent, [])
                            c.wet_packs_due()           # (its next pose)
                        self.assertEqual(c.sent, [{"type": "wet_packs", "ready": ready, "snow": snow}])
                    self.settled(threads)
                    c.wet_packs_due()
                    self.assertEqual(c.sent[1:], [{"type": "wet_packs", "ready": self.READY, "snow": True}])
                    self.s.connections.clear()

    def test_a_connected_game_gets_the_snow_word(self):
        """The whole way: a server, a game's hello over the socket, the packs made, 'wet_packs' with the snow word."""
        import test_server
        h = test_server.ServerHarness("setUp")
        with mock.patch.object(tp.snowcover, "ON", False), mock.patch.dict(os.environ, {"BNGEARTH_GAME_DIR": ""}):
            h.setUp()
            self.addCleanup(h.tearDown)
            for t in self.threading.enumerate():
                if t.name == "terraintex":
                    t.join(20)                          # (its own prefill: no game folder)
        h.server.loop, h.server.base_px, h.server.ground_dirs = h.loop, self.PX, self.s.ground_dirs
        with h.server.ground_lock:                      # (the answer to hello before the packs)
            h.c.send({"type": "hello", "protocol": 4, "format": h.MOD_FORMAT, "modVersion": "0.4.0"})
            m, _ = h.c.until(lambda m: m["type"] == "hello", 10)
            self.assertIs(m["snowPacks"], False)
            self.assertNotIn("16", m["wetPacks"])
        m, _ = h.c.until(lambda m: m["type"] == "wet_packs" and m["snow"], 20)
        self.assertEqual(m["ready"]["16"], self.READY["16"])
        self.assertLessEqual(self.wet | self.snow, self.files())
        self.settled([t for t in self.threading.enumerate() if t.name == "groundcheck"])

    def test_nothing_gone_nothing_done(self):
        self.s.ground_back = True                   # (a word taken back before this run: it gives both anyway)
        first = self.paused(4)
        threads = self.hello()
        self.go.set()
        self.settled([first] + threads)
        v = self.s.wet_version
        self.settled(self.hello())
        self.assertEqual(sorted(self.did), sorted([*self.all, "squares"]))
        self.assertEqual((self.s.wet_version, self.word()), (v, (self.READY, True)), "nothing said again")

    def test_a_new_game_start_after_the_run(self):
        """A folder cleared later, or a source changed by a game update: this hello says no, the packs come again."""
        self.s._ground_textures(*self.s.ground_dirs)
        ahead = time.time() + 5
        for what, change in (("cleared", lambda: shutil.rmtree(self.cache)),
                             ("a newer source", lambda: os.utime(self.zip, (ahead, ahead)))):
            with self.subTest(what), self.s.ground_lock:
                change()
                threads = self.hello()
                self.assertEqual(self.word()[0], {})
            self.settled(threads)
            self.assertEqual((self.files(), self.word()), (self.all, (self.READY, True)))
        n = len(self.did)
        self.settled(self.hello())
        self.assertEqual(len(self.did), n, "and no more")

    def test_only_the_snow_looks_are_gone(self):
        self.s._ground_textures(*self.s.ground_dirs)
        (self.cache / (min(self.snow) + ".dds")).unlink()
        with self.s.ground_lock:
            threads = self.hello()
            self.assertEqual(self.word(), (self.READY, False), "the paved layers stay as they are")
        self.settled(threads)
        self.assertEqual((self.did[-2:], self.word()), (["squares", min(self.snow)], (self.READY, True)))

    def test_a_pack_that_cannot_be_written_is_no_loop(self):
        k = min(self.all - self.wet - self.snow)
        with self.failing(PermissionError(13, "held", str(self.user)), k), self.assertLogs(tp.log, "WARNING"):
            self.s._ground_textures(*self.s.ground_dirs)
            v = self.s.wet_version
            self.settled(self.hello())
        self.assertEqual(self.did.count("squares"), 2, "one more try at a hello")
        self.assertEqual((self.s.wet_version, self.word()), (v, (self.READY, True)), "the looks have theirs")
        self.settled(self.hello())
        self.settled(self.hello())
        self.assertEqual((self.did.count("squares"), self.files()), (3, self.all), "made at the next, then no more")

    def test_another_photo_size_while_it_runs(self):
        """One prefill at a time (the size's own one ran beside it), and the new size's wet look does not wait for the
        whole run."""
        first = self.paused(4)
        threads = self.started(lambda: self.E.set_base_px(self.s, 32))
        self.assertEqual(len(threads), 1)
        said = []
        real = self.s.wet_packs_ready
        self.s.wet_packs_ready = lambda px, ls=None: (said.append((px, len(self.did))), real(px, ls))
        self.go.set()
        self.settled([first] + threads)
        self.assertEqual((self.most, said[0]), (1, (32, 4)), "before the next pack")
        self.assertEqual(set(self.word()[0]), {"16", "32"})
        self.assertEqual(sorted(k for k in self.did if k != "squares"), sorted(self.all), "each once")

    def test_an_empty_word_is_due_when_its_size_comes_back(self):
        """Codex on 4fa8162b9: one failed look at the end of a size's run left its word empty; the next size's run
        found the file again, and back at the first size nothing ran: dry roads until another hello."""
        real, k, bad = tp.stands, min(self.wet), []
        for p in (mock.patch.object(self.earthd, "BASE_SIZES", (self.PX, 32, 64)),
                  mock.patch.object(tp, "stands", lambda u, q, m: not (q == k and self.runs in bad) and real(u, q, m))):
            p.start()
            self.addCleanup(p.stop)

        def size(px):
            n = self.runs
            self.settled(self.started(lambda: self.E.set_base_px(self.s, px)))
            return self.runs - n            # (a run has two parts)
        self.s.base_px = 32
        self.s._ground_textures(*self.s.ground_dirs)
        bad.append(self.runs + 2)                   # (the size's second part: its first one gave the word)
        self.assertEqual(size(16), 2)
        self.assertEqual(self.word()[0], {"16": [], "32": self.READY["16"]})
        self.assertEqual(size(64), 2)
        self.assertNotIn(None, self.s.ground_packs.values(), "the file is there again")
        self.assertEqual(size(16), 2)
        self.assertEqual(self.word(), ({n: self.READY["16"] for n in ("16", "32", "64")}, True))
        self.assertEqual((size(64), size(16)), (0, 0), "and no more")
        self.s.wet_ready[32] = None
        self.assertEqual(size(32), 0, "no gate: nothing to wait for")
        bad.extend(range(self.runs + 1, self.runs + 100))       # (a reason that stays)
        self.s.wet_ready[64] = []
        for px, did in ((64, 2), (32, 0), (64, 2)):
            self.assertEqual(size(px), did, "one try at a size change")
        self.assertEqual(self.word()[0]["64"], [])

    def test_winter_off_says_nothing_of_snow(self):
        with mock.patch.object(tp.snowcover, "ON", False):
            self.s._ground_textures(*self.s.ground_dirs)
            self.assertEqual(self.E.wet_packs_msg(self.s)[1], {"type": "wet_packs", "ready": self.READY})
        self.assertIs(self.s.snow_ready, None)

    def test_the_log_names_no_folder(self):
        """Players' reports carry the end of server.log: counts and texture names, no path and no user name."""
        with self.assertLogs("earthd", "INFO") as logs:
            with self.failing(PermissionError(13, "held", str(self.user)), max(self.all - self.wet - self.snow)):
                self.s._ground_textures(*self.s.ground_dirs)
            shutil.rmtree(self.cache)
            self.settled(self.hello())
        text = "\n".join(logs.output)
        for part in ("could not be written", "made again", "snow look's packs ready", "wet look's packs"):
            self.assertIn(part, text)
        for part in (self.tmp.name, os.path.basename(self.tmp.name), "/user", "\\"):
            self.assertNotIn(part, text)

    def test_a_hello_asks(self):
        text = (ROOT / "server" / "earthd.py").read_text()
        i = text.index("self.s.check_user_dir(self, msg.get(\"userPath\"))")
        self.assertIn("Server.ground_packs_check(self.s)", text[i:i + 300])
        self.assertIn('m["snowPacks"] = wm["snow"]', text[i:])
        core = (ROOT / "mod" / "beamng_earth" / tp.TERRAIN_LUA).with_name("core.lua").read_text()
        self.assertIn("terrain.setWetReady(msg.wetPacks, msg.snowPacks)", core)
        self.assertIn("terrain.setWetReady(msg.ready, msg.snow)", core)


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
