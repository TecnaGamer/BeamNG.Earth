"""bgsigns: Bulgaria's С7 bend boards and rail beacons (Наредба № РД-02-21-1 от 2023), the Transliteration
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


class MeshTest(unittest.TestCase):
    def test_signs_are_drawn(self):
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


class TileTest(unittest.TestCase):
    def test_a_rural_bends_posts(self):
        rural, town = (roads.Spec(7.0, "paved", urban, "primary", False) for urban in (False, True))
        self.assertTrue(bgsigns.bend_posts([("a", rural, bend(100.0, 90.0))]))
        self.assertEqual(bgsigns.bend_posts([("a", town, bend(100.0, 90.0))]), [], "no С7 in a town")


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
                                  [("r", sp, self.ROAD)], None, rail_lines=[self.RAIL])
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
                                              lambda la, lo: np.zeros_like(la), [("r", sp, road)], None,
                                              rail_lines=[rail], country_at=at)
        self.assertIsNotNone(build(lambda la, lo: "BG"))
        self.assertIsNotNone(build(lambda la, lo: None), "no border data there: kept")
        self.assertIsNone(build(lambda la, lo: "RO"), "across the border: none")
        part = build(lambda la, lo: "BG" if lo * 1e5 < 120.0 else "RO")
        self.assertIsNotNone(part)
        self.assertLess(float(part[0][:, 0].max()), 125.0, "only the Bulgarian side's")

    def test_no_place_name_boards_of_its_own(self):
        """With Town signs off it drew its own boards at the town edges, and a tile whose place names were not on disk
        was built again at every visit: a road into a town gets nothing here, and no fault."""
        from unittest import mock
        import revisit
        import signstream
        sp = roads.Spec(7.0, "paved", False, "primary", False)
        line = np.array([[0.0, 0.0], [1000.0, 0.0]])
        context = mock.Mock(urban=lambda la, lo: np.asarray(lo) * 1e5 >= 400.0)
        with mock.patch.object(bgsigns, "roads_near", return_value=[("r", sp, line)]), \
                mock.patch.object(bgsigns, "rail_crossings", return_value=[]), \
                mock.patch.object(roads, "tile_bbox", return_value=(0.0, -50.0, 1000.0, 50.0)), \
                mock.patch.object(signstream.log, "warning") as warned, mock.patch.object(revisit, "fault") as fault:
            self.assertIsNone(signstream._bulgaria(self.Frame, 0, 0, lambda la, lo: np.zeros_like(la), context, [],
                                                   False))
        warned.assert_not_called()
        fault.assert_not_called()

    def test_a_failed_tile_is_not_kept(self):
        from unittest import mock
        import signstream
        with mock.patch.object(bgsigns, "roads_near", side_effect=RuntimeError("boom")), \
                mock.patch.object(signstream, "_short") as short:
            self.assertIsNone(signstream._bulgaria(self.Frame, 0, 0, None, None, [], False))
        short.assert_called_once()


if __name__ == "__main__":
    unittest.main()
