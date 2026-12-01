"""bgsigns: Bulgaria's С7 bend boards and Д11 / Д12 town signs (Наредба № РД-02-21-1 от 2023), the Transliteration
Act's Latin names."""
import json
import math
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bgsigns  # noqa: E402
import roads  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def bend(radius, turn_deg, lead=200.0, tail=200.0, step=2.0):
    """A straight, a left bend of radius turning turn_deg, a straight (x east, y north)."""
    pts = [(x, 0.0) for x in np.arange(-lead, 0.0, step)]
    a = np.linspace(0.0, math.radians(turn_deg), max(3, int(radius * math.radians(turn_deg) / step)))
    pts += [(radius * math.sin(t), radius - radius * math.cos(t)) for t in a]
    end, h = np.array(pts[-1]), a[-1]
    pts += [tuple(end + s * np.array([math.cos(h), math.sin(h)])) for s in np.arange(step, tail, step)]
    return np.array(pts)


class TransliterationTest(unittest.TestCase):
    def test_the_acts_table_and_its_rules(self):
        for bg, latin in (("София", "Sofia"), ("Стара Загора", "Stara Zagora"), ("Шумен", "Shumen"),
                          ("Щръклево", "Shtraklevo"), ("Вършец", "Varshets"), ("Горна Оряховица", "Gorna Oryahovitsa"),
                          ("Кюстендил", "Kyustendil"), ("Козлодуй", "Kozloduy"), ("Ихтиман", "Ihtiman"),
                          ("Цар Калоян", "Tsar Kaloyan"), ("Джебел", "Dzhebel"), ("Дъбрава", "Dabrava")):
            self.assertEqual(bgsigns.translit(bg), latin)
        self.assertEqual(bgsigns.translit("България"), "Bulgaria", "Art. 6")
        self.assertEqual(bgsigns.translit("Ия"), "Ia", "final ия: ia (Art. 5 (2))")
        self.assertEqual(bgsigns.translit("Ияново"), "Iyanovo", "not at the end: и-я")
        self.assertEqual(bgsigns.translit("ЖАБА"), "ZHABA")

    def test_every_letter_of_a_name_is_in_the_atlas(self):
        glyphs = bgsigns.lettering()["glyphs"]
        for name in ("Стара Загора", "Велико Търново", "Гоце Делчев", "Ѝ"):
            self.assertTrue(all(c in glyphs for c in name + bgsigns.translit(name)), name)


class C7Test(unittest.TestCase):
    def test_a_dangerous_bend(self):
        got = bgsigns.bends(bend(100.0, 90.0))
        self.assertEqual(len(got), 1)
        s0, s1, r, sign = got[0]
        self.assertAlmostEqual(r, 100.0, delta=8.0)
        self.assertEqual(sign, 1)
        self.assertAlmostEqual(s0, 200.0, delta=10.0)
        self.assertAlmostEqual(s1 - s0, 100.0 * math.pi / 2, delta=12.0)

    def test_not_dangerous(self):
        self.assertEqual(bgsigns.bends(bend(300.0, 90.0)), [], "R > 200 m")
        self.assertEqual(bgsigns.bends(bend(150.0, 25.0)), [], "turns less than 30°")
        self.assertEqual(bgsigns.bends(np.array([[0.0, 0.0], [500.0, 0.0]])), [])

    def test_spacing_is_annex_23s(self):
        self.assertEqual(bgsigns.sc_of(100.0), 20.0)
        self.assertEqual(bgsigns.sc_of(150.0), 25.0, "interpolated")
        self.assertEqual(bgsigns.sc_of(20.0), 6.0)
        posts = bgsigns.c7_posts(bend(100.0, 90.0), 7.0)
        gaps = np.hypot(*np.diff(np.array([q for q, _, _ in posts]), axis=0).T)
        self.assertTrue(7 <= len(posts) <= 9, len(posts))
        self.assertTrue(np.allclose(gaps, gaps.mean(), rtol=0.05) and 17.0 < gaps.mean() < 23.0, gaps)

    def test_posts_stand_outside_the_bend_facing_each_way(self):
        xy = bend(100.0, 90.0)
        centre = np.array([0.0, 100.0])
        for q, boards, outside in bgsigns.c7_posts(xy, 7.0):
            self.assertAlmostEqual(np.hypot(*(q - centre)), 100.0 + 3.5 + bgsigns.C7_SIDE_M + 0.05, delta=1.5,
                                   msg="0.50 m past the edge line, on the outside")
            self.assertEqual(len(boards), 2, "a two-way road: one board each way")
            (fa, aa), (fb, ab) = boards
            self.assertAlmostEqual(float(np.dot(fa, fb)), 0.0, places=6, msg="at a right angle")
            self.assertEqual({aa, ab}, {-1, 1}, "the road turns left one way, right the other")
            self.assertLess(float(np.dot(fa, outside)), 0.0, "towards the road")
        one = bgsigns.c7_posts(xy, 7.0, oneway=True, direction=1)
        self.assertTrue(all(len(b) == 1 and b[0][1] == -1 for _, b, _ in one), "one-way: one board, pointing left")


class TownTest(unittest.TestCase):
    LINE = np.array([[0.0, 0.0], [1000.0, 0.0]])

    def built(self, start, end):
        p, s = bgsigns._resample(self.LINE, bgsigns.TOWN_STEP_M)
        return (s >= start) & (s < end)

    def test_town_edges(self):
        self.assertEqual(bgsigns.town_edges(self.LINE, self.built(400.0, 900.0)), [(400.0, 1)])
        self.assertEqual(bgsigns.town_edges(self.LINE, self.built(0.0, 600.0)), [(600.0, -1)], "leaving: in against")
        self.assertEqual(bgsigns.town_edges(self.LINE, self.built(400.0, 460.0)), [], "a short run is not a town")
        flicker = self.built(400.0, 900.0)
        flicker[50:53] = False
        self.assertEqual(bgsigns.town_edges(self.LINE, flicker), [(400.0, 1)], "a gap in the land cover is bridged")
        self.assertEqual(bgsigns.town_edges(self.LINE, self.built(60.0, 900.0)), [], "too little road outside it")
        speckle = self.built(400.0, 900.0)
        speckle[20:26] = [True, False, True, False, True, False]
        speckle[60:66] = [False, True, False, True, False, True]
        self.assertEqual(bgsigns.town_edges(self.LINE, speckle), [(400.0, 1)], "speckled land cover: one edge")

    def test_d11_and_d12(self):
        got = bgsigns.town_signs(self.LINE, 7.0, "primary", False, 1, self.built(400.0, 900.0),
                                 lambda q: "Стара Загора" if q[0] > 400 else "")
        self.assertEqual(sorted(g["kind"] for g in got), ["d11", "d12"])
        d11 = next(g for g in got if g["kind"] == "d11")
        np.testing.assert_allclose(d11["travel"], [1.0, 0.0])
        np.testing.assert_allclose(d11["point"], [400.0 - bgsigns.TOWN_BEFORE_M, -3.5 - bgsigns.TOWN_SIDE_M],
                                   err_msg="before the built-up area, on the right")
        d12 = next(g for g in got if g["kind"] == "d12")
        self.assertGreater(d12["point"][1], 0.0, "the traffic coming out: its right")
        self.assertEqual(d11["latin"], "Stara Zagora", "a republican road: in Latin too")
        local = bgsigns.town_signs(self.LINE, 5.0, "unclassified", False, 1, self.built(400.0, 900.0),
                                   lambda q: "Ряхово")
        self.assertEqual({g["latin"] for g in local}, {""}, "a municipal road: Cyrillic only")
        self.assertEqual(bgsigns.town_signs(self.LINE, 7.0, "primary", False, 1, self.built(400.0, 900.0),
                                            lambda q: ""), [], "no place known: no sign")
        oneway = bgsigns.town_signs(self.LINE, 7.0, "primary", True, 1, self.built(400.0, 900.0), lambda q: "Х")
        self.assertEqual([g["kind"] for g in oneway], ["d11"])


class MeshTest(unittest.TestCase):
    def test_signs_are_drawn(self):
        m = bgsigns.Mesh((0.0, 0.0, 0.0))
        m.town({"kind": "d12", "point": np.zeros(2), "travel": np.array([0.0, 1.0]), "name": "Стара Загора",
                "latin": "Stara Zagora"}, 0.0, 0.0)
        p, t, uv, mats, mi = m.result()
        self.assertEqual(mats, bgsigns.MATERIALS)
        self.assertEqual(set(mi.tolist()), {bgsigns.WHITE, bgsigns.RED, bgsigns.METAL, bgsigns.LETTERS, bgsigns.BLACK})
        face = [k for k in range(len(t)) if mi[k] == bgsigns.WHITE]
        self.assertGreater(p[t[face].ravel(), 2].min(), bgsigns.TOWN_BOTTOM_M - 0.01, "its lower edge 1.5 m up")
        m = bgsigns.Mesh((0.0, 0.0, 0.0))
        m.c7(np.zeros(2), [(np.array([-0.7071, -0.7071]), -1), (np.array([0.7071, -0.7071]), 1)],
             np.array([0.0, 1.0]), 0.0, 0.0)
        p, t, uv, mats, mi = m.result()
        for k in np.flatnonzero(mi == bgsigns.RED):
            a, b, c = p[t[k]]
            n = np.cross(b - a, c - a)
            self.assertGreater(abs(n[0]) + abs(n[1]), 0.0)
        red = p[t[mi == bgsigns.RED].ravel()]
        self.assertTrue(1.2 - 1e-6 <= red[:, 2].min() and red[:, 2].max() <= 1.8 + 1e-6, "1.2 m up, 0.6 m board")

    def test_merge(self):
        a = (np.zeros((3, 3)), np.array([[0, 1, 2]]), np.zeros((3, 2)), ["x", "y"], np.array([1]))
        b = (np.ones((3, 3)), np.array([[0, 1, 2]]), np.zeros((3, 2)), ["y", "z"], np.array([1]))
        p, t, uv, mats, mi = bgsigns.merge(a, b)
        self.assertEqual(mats, ["x", "y", "z"])
        self.assertEqual(t.tolist(), [[0, 1, 2], [3, 4, 5]])
        self.assertEqual(mi.tolist(), [1, 2])
        self.assertIs(bgsigns.merge(None, b), b)

    def test_materials_are_in_the_mod(self):
        path = ROOT / "mod" / "beamng_earth" / "levels" / "beamng_earth" / "art" / "shapes" / "beamngEarth" / \
            "roadside" / "exit.materials.json"
        with open(path, encoding="utf-8") as f:
            mats = json.load(f)
        self.assertLessEqual(set(bgsigns.MATERIALS), set(mats))
        atlas = mats["bne_bg_letters_black"]["Stages"][0]["opacityMap"]
        self.assertTrue(atlas.endswith(".dds"), "the game loads only DDS (tools/mod_textures_dds.py)")
        # (made at install from its lossless source: modtextures' manifest and mod/texture_sources)
        import sys
        sys.path.insert(0, str(ROOT))
        import modtextures
        rel = atlas.lstrip("/")
        self.assertIn(rel, modtextures.manifest(), atlas)
        self.assertTrue((ROOT / "mod" / "texture_sources" / rel).with_suffix(".webp").exists(), atlas)


class TileTest(unittest.TestCase):
    def test_rows_of_a_rural_bend_and_a_town(self):
        class Frame:
            enu_to_geodetic = staticmethod(lambda x, y, z: (np.asarray(y) * 1e-5, np.asarray(x) * 1e-5, z))
        sp = roads.Spec(7.0, "paved", False, "primary", False)
        line = np.array([[0.0, 0.0], [1000.0, 0.0]])
        urban = lambda la, lo: np.asarray(lo) * 1e5 >= 400.0     # noqa: E731
        posts, towns = bgsigns.rows([("a", sp, bend(100.0, 90.0)), ("b", sp, line)], Frame, urban,
                                    lambda la, lo: "Ихтиман")
        self.assertTrue(posts)
        self.assertEqual(sorted(t["kind"] for t in towns), ["d11", "d12"])
        self.assertEqual(towns[0]["latin"], "Ihtiman")
        town_road = roads.Spec(7.0, "paved", True, "primary", False)
        posts, _ = bgsigns.rows([("a", town_road, bend(100.0, 90.0))], Frame, None, None)
        self.assertEqual(posts, [], "no С7 in a town")


class RailBeaconTest(unittest.TestCase):
    ROAD = np.array([[0.0, 0.0], [600.0, 0.0]])
    RAIL = np.array([[300.0, -100.0], [300.0, 100.0]])

    def test_two_way_rural_crossing_gets_12_beacons(self):
        sp = roads.Spec(7.0, "paved", False, "primary", False)
        got = bgsigns.rail_beacons([("r", sp, self.ROAD)], [self.RAIL])
        self.assertEqual(len(got), 12)
        verge = sp.width / 2.0 + bgsigns.RAIL_SIDE_M
        fwd = [(p, f, st, sd) for p, f, st, sd in got if f[0] < 0]
        rev = [(p, f, st, sd) for p, f, st, sd in got if f[0] > 0]
        self.assertEqual(len(fwd), 6)
        self.assertEqual(len(rev), 6)
        self.assertEqual(sorted((round(float(p[0])), st, sd) for p, _, st, sd in fwd),
                         [(60, 3, -1), (60, 3, 1), (140, 2, -1), (140, 2, 1), (220, 1, -1), (220, 1, 1)])
        self.assertEqual(sorted((round(float(p[0])), st, sd) for p, _, st, sd in rev),
                         [(380, 1, -1), (380, 1, 1), (460, 2, -1), (460, 2, 1), (540, 3, -1), (540, 3, 1)])
        for p, f, _st, sd in fwd:
            np.testing.assert_allclose(f, [-1.0, 0.0])
            self.assertAlmostEqual(float(p[1]), -sd * verge)
        for p, f, _st, sd in rev:
            np.testing.assert_allclose(f, [1.0, 0.0])
            self.assertAlmostEqual(float(p[1]), sd * verge)

    def test_one_way_road_gets_6_beacons(self):
        sp_pos = roads.Spec(6.5, "paved", False, "primary", True, dir=1)
        got_pos = bgsigns.rail_beacons([("r", sp_pos, self.ROAD)], [self.RAIL])
        self.assertEqual(len(got_pos), 6)
        self.assertTrue(all(f[0] < 0 and p[0] < 300.0 for p, f, _, _ in got_pos))

        sp_neg = roads.Spec(6.5, "paved", False, "primary", True, dir=-1)
        got_neg = bgsigns.rail_beacons([("r", sp_neg, self.ROAD)], [self.RAIL])
        self.assertEqual(len(got_neg), 6)
        self.assertTrue(all(f[0] > 0 and p[0] > 300.0 for p, f, _, _ in got_neg))

    def test_multi_track_crossing_deduplicated_per_approach(self):
        sp = roads.Spec(7.0, "paved", False, "secondary", False)
        rail2 = np.array([[310.0, -100.0], [310.0, 100.0]])
        got = bgsigns.rail_beacons([("r", sp, self.ROAD)], [self.RAIL, rail2])
        self.assertEqual(len(got), 12)
        fwd_x = sorted({round(float(p[0])) for p, f, _, _ in got if f[0] < 0})
        rev_x = sorted({round(float(p[0])) for p, f, _, _ in got if f[0] > 0})
        self.assertEqual(fwd_x, [60, 140, 220], "approach +1 uses nearest track at 300 m")
        self.assertEqual(rev_x, [390, 470, 550], "approach -1 uses nearest track at 310 m")

    def test_urban_excluded(self):
        sp_urban = roads.Spec(7.0, "paved", True, "primary", False)
        self.assertEqual(bgsigns.rail_beacons([("r", sp_urban, self.ROAD)], [self.RAIL]), [])

        class Frame:
            enu_to_geodetic = staticmethod(lambda x, y, z: (np.asarray(y) * 1e-5, np.asarray(x) * 1e-5, z))

        sp_rural = roads.Spec(7.0, "paved", False, "primary", False)
        urban = lambda la, lo: np.asarray(lo) * 1e5 < 100.0  # noqa: E731
        got = bgsigns.rail_beacons([("r", sp_rural, self.ROAD)], [self.RAIL], urban=urban, frame=Frame)
        self.assertEqual(len(got), 10, "60 m beacons inside urban area are skipped")

    def test_beacon_mesh_materials_and_mirrored_slopes(self):
        def build(side):
            m = bgsigns.Mesh((0.0, 0.0, 0.0))
            m.beacon(np.zeros(2), np.array([-1.0, 0.0]), 3, side, 0.0, 0.0)
            p, t, uv, mats, mi = m.result()
            self.assertEqual(mats, bgsigns.MATERIALS)
            self.assertTrue(np.all(np.isfinite(p)))
            self.assertTrue(np.all(np.isfinite(uv)))
            self.assertEqual(set(mi.tolist()), {bgsigns.WHITE, bgsigns.RED, bgsigns.METAL})
            return p, t, mi

        p_r, t_r, mi_r = build(1)
        p_l, t_l, mi_l = build(-1)
        red_r = p_r[t_r[mi_r == bgsigns.RED].ravel()]
        red_l = p_l[t_l[mi_l == bgsigns.RED].ravel()]
        self.assertEqual(int((mi_r == bgsigns.RED).sum()), 6, "3 stripes = 6 triangles")
        self.assertEqual(int((mi_l == bgsigns.RED).sum()), 6)
        # Facing (-1, 0): viewer's right is (0, -1), viewer's left is (0, +1).
        # Right verge (side +1) slopes down toward carriageway (viewer's left): z(viewer's right) > z(viewer's left).
        self.assertGreater(red_r[red_r[:, 1] < 0, 2].mean(), red_r[red_r[:, 1] > 0, 2].mean())
        # Left verge (side -1) slopes down toward carriageway (viewer's right): z(viewer's left) > z(viewer's right).
        self.assertGreater(red_l[red_l[:, 1] > 0, 2].mean(), red_l[red_l[:, 1] < 0, 2].mean())

    def test_build_tile_places_beacons(self):
        class Frame:
            enu_to_geodetic = staticmethod(lambda x, y, z: (np.asarray(y) * 1e-5, np.asarray(x) * 1e-5, z))
            geodetic_to_enu = staticmethod(lambda la, lo, z: (np.asarray(lo) * 1e5, np.asarray(la) * 1e5, z))

        sp = roads.Spec(7.0, "paved", False, "primary", False)
        mesh = bgsigns.build_tile(Frame, (0.0, -50.0, 250.0, 50.0), lambda la, lo: np.zeros_like(la),
                                  [("r", sp, self.ROAD)], None, None, rail_lines=[self.RAIL])
        self.assertIsNotNone(mesh)
        _p, _t, _uv, _mats, mi = mesh
        self.assertEqual(set(mi.tolist()), {bgsigns.WHITE, bgsigns.RED, bgsigns.METAL})



class ReviewTest(unittest.TestCase):
    """Review of PR #1509."""

    class Frame:
        enu_to_geodetic = staticmethod(lambda x, y, z: (np.asarray(y) * 1e-5, np.asarray(x) * 1e-5, z))
        geodetic_to_enu = staticmethod(lambda la, lo, z: (np.asarray(lo) * 1e5, np.asarray(la) * 1e5, z))

    def test_signs_only_inside_bulgaria(self):
        """The anchor's country picks the tile's signs: one reaching over the border drew Bulgarian boards there."""
        sp = roads.Spec(7.0, "paved", False, "primary", False)
        road = np.array([[0.0, 0.0], [600.0, 0.0]])
        rail = RailBeaconTest.RAIL
        build = lambda at: bgsigns.build_tile(self.Frame, (0.0, -50.0, 250.0, 50.0),  # noqa: E731
                                              lambda la, lo: np.zeros_like(la), [("r", sp, road)], None, None,
                                              rail_lines=[rail], country_at=at)
        self.assertIsNotNone(build(lambda la, lo: "BG"))
        self.assertIsNotNone(build(lambda la, lo: None), "no border data there: kept")
        self.assertIsNone(build(lambda la, lo: "RO"), "across the border: none")
        part = build(lambda la, lo: "BG" if lo * 1e5 < 120.0 else "RO")
        self.assertIsNotNone(part)
        self.assertLess(float(part[0][:, 0].max()), 125.0, "only the Bulgarian side's")

    def test_places_not_on_disk_yet_fault_the_build(self):
        """A place cell not ready gave "" (no town signs) and the tile was kept without them."""
        from types import SimpleNamespace
        from unittest import mock
        import placenames
        import revisit
        pn = mock.Mock()
        pn.ready.return_value = False
        with mock.patch.object(placenames, "PlaceNames", return_value=pn), \
                mock.patch.object(revisit, "fault") as fault:
            place = bgsigns.places(SimpleNamespace(cache_dir="/nonexistent-bg-test"))
            self.assertEqual(place(42.69, 23.32), "")
        fault.assert_called_once_with(here=True)
        bgsigns._place_names.pop("/nonexistent-bg-test", None)

    def test_a_failed_tile_is_not_kept(self):
        from unittest import mock
        import signstream
        with mock.patch.object(bgsigns, "roads_near", side_effect=RuntimeError("boom")), \
                mock.patch.object(signstream, "_short") as short:
            self.assertIsNone(signstream._bulgaria(None, self.Frame, 0, 0, None, None, [], False))
        short.assert_called_once()


class PavingToolTest(unittest.TestCase):
    def test_overpass_through_netfetch(self):
        """Review of PR #1509: the tool asked Overpass with urllib, past netfetch's gate, backoff and size limit."""
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location("build_bg_yellow_paving",
                                                      ROOT / "tools" / "build_bg_yellow_paving.py")
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        self.assertNotIn("urllib.request", (ROOT / "tools" / "build_bg_yellow_paving.py").read_text(encoding="utf-8"))
        fx = mock.Mock()
        fx.get.return_value.body = b'{"elements": []}'
        self.assertEqual(tool.query(fx), {"elements": []})
        u, = fx.get.call_args.args
        self.assertTrue(u.startswith(tool.OVERPASS + "?data="))
        self.assertEqual(fx.get.call_args.kwargs.get("max_bytes"), tool.MAX_BYTES)
        pol = tool.fetcher().policies["overpass-api.de"]
        self.assertGreaterEqual(pol.timeout, 160.0)
        self.assertFalse(pol.interactive_only)


if __name__ == "__main__":
    unittest.main()
