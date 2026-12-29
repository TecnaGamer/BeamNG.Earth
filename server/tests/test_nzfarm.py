"""New Zealand's farm fences and shelter belts (nzfarm.py) and the LINZ layers they read (linz.py)."""
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import buildings as B  # noqa: E402
import linz  # noqa: E402
import mapdata  # noqa: E402
import revisit  # noqa: E402
import nzfarm  # noqa: E402

BELTS = {"features": [{"geometry": {"type": "LineString", "coordinates": [[176.5700, -40.0120], [176.5710, -40.0120]]}}]}
FENCES = {"features": [{"geometry": {"type": "LineString", "coordinates": [[176.5700, -40.0100], [176.5702, -40.0100]]}},
                       {"geometry": {"type": "MultiLineString", "coordinates": [[[176.5701, -40.0102], [176.5703, -40.0102]]]}}]}


class LinzTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.calls = []

        def request(layer_id, s, w, n, e):
            self.calls.append(layer_id)
            return BELTS if layer_id == linz.LAYERS["belts"] else FENCES

        patches = [mock.patch.object(linz, "ON", True), mock.patch.object(linz, "_KEY", "SECRETKEY123"),
                   mock.patch.object(linz, "_request", request)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def get(self, layer="fences"):
        return linz.lines(self.tmp.name, layer, -40.0125, 176.5695, -40.0095, 176.5715)

    def test_lines_are_read_once_and_kept(self):
        got = self.get()
        self.assertEqual(len(got), 2, "a line and a multi-line's part")
        self.assertEqual(got[0].shape, (2, 2))
        n = len(self.calls)
        self.assertEqual(len(self.get()), 2)
        self.assertEqual(len(self.calls), n, "the second read is from the cache")

    def test_the_key_is_never_in_a_path(self):
        self.get()
        for root, _dirs, files in os.walk(self.tmp.name):
            self.assertNotIn("SECRETKEY123", root + "".join(files))

    def test_a_failed_request_keeps_nothing(self):
        with mock.patch.object(linz, "_request", side_effect=OSError("down")), \
                mock.patch.object(linz, "_failed_at", [0.0]):
            self.assertEqual(self.get(), [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "linz")) and any(
            f for _r, _d, fs in os.walk(os.path.join(self.tmp.name, "linz")) for f in fs))

    def test_a_damaged_block_is_asked_again(self):
        self.get()
        for root, _dirs, files in os.walk(self.tmp.name):
            for f in files:
                with open(os.path.join(root, f), "r+b") as h:
                    h.truncate(20)
        n = len(self.calls)
        self.assertEqual(len(self.get()), 2)
        self.assertGreater(len(self.calls), n)

    def test_nothing_without_a_key_or_outside_new_zealand(self):
        with mock.patch.object(linz, "ON", False):
            self.assertEqual(self.get(), [])
        self.assertEqual(linz.lines(self.tmp.name, "fences", 51.0, 0.0, 51.1, 0.1), [])


class SafetyTest(unittest.TestCase):
    def test_no_redirect_is_followed_and_a_huge_answer_is_refused(self):
        self.assertIsNone(linz._NoRedirect().redirect_request(mock.Mock(), None, 302, "Found", {}, "https://other.example/"))

        class Huge:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return b" " * (n if n > 0 else 10)
        fake = mock.Mock()
        fake.open.return_value = Huge()
        with mock.patch.object(linz, "_OPENER", fake), mock.patch.object(linz, "_KEY", "K"), \
                mock.patch.object(linz, "MAX_BYTES", 100):
            with self.assertRaises(ValueError):
                linz._request(50268, 0, 0, 1, 1)
        self.assertTrue(fake.open.call_args[0][0].startswith("https://data.linz.govt.nz/services;key="))


class KeyTest(unittest.TestCase):
    def read(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "linz_api_key.txt")
            with open(path, "wb") as f:
                f.write(data)
            with mock.patch.object(linz, "KEY_FILES", (path,)), mock.patch.dict(os.environ, {"LINZ_API_KEY": ""}):
                return linz._read_key()

    def test_a_key_file_in_another_encoding_does_not_stop_the_start(self):
        self.assertEqual(self.read("abc123".encode("utf-16")), "")
        self.assertEqual(self.read("abc123".encode("utf-8-sig")), "abc123")

    def test_a_refused_key_switches_linz_off_for_the_run(self):
        for code in (401, 403):
            refused = urllib.error.HTTPError("https://data.linz.govt.nz", code, "no", {}, None)
            with tempfile.TemporaryDirectory() as d, mock.patch.object(linz, "ON", True), \
                    mock.patch.object(linz, "_rejected_at", [0.0]), mock.patch.object(linz, "_failed_at", [0.0]), \
                    mock.patch.object(linz, "_request", side_effect=refused) as request:
                before = revisit.faults()
                self.assertEqual(linz.lines(d, "fences", -40.0125, 176.5695, -40.0095, 176.5715), [])
                self.assertFalse(linz.ON)
                self.assertFalse(linz.active())
                self.assertGreater(revisit.faults(), before, "the build that asked is not kept")
                linz.lines(d, "belts", -40.0125, 176.5695, -40.0095, 176.5715)
                self.assertEqual(request.call_count, 1, "not asked again")


class VersionsTest(unittest.TestCase):
    def test_linz_is_in_the_cache_keys_only_while_on(self):
        with tempfile.TemporaryDirectory() as d:
            md = mapdata.MapData(d)
            with mock.patch.object(linz, "ON", False):
                off = md.versions()
            with mock.patch.object(linz, "ON", True):
                on = md.versions()
                with mock.patch.object(linz, "VERSION", linz.VERSION + 1):
                    newer = md.versions()
        self.assertNotIn("linz", off)
        self.assertEqual(on, dict(off, linz=linz.VERSION))
        self.assertNotEqual(on, newer)


class CreditTest(LinzTest):
    def test_linz_is_credited_where_its_data_is_on_disk_only(self):
        bounds = (176.5695, -40.0125, 176.5715, -40.0095)
        with mock.patch.object(linz, "_credit_memo", {}):
            self.assertFalse(linz.credited(self.tmp.name, bounds), "nothing fetched yet")
            self.get()
            linz._credit_memo.clear()
            self.assertTrue(linz.credited(self.tmp.name, bounds))
            linz._credit_memo.clear()
            self.assertFalse(linz.credited(self.tmp.name, (0.0, 51.0, 0.1, 51.1)), "outside New Zealand")

    def test_blocks_with_nothing_in_them_are_not_credited(self):
        bounds = (176.5695, -40.0125, 176.5715, -40.0095)
        with mock.patch.object(linz, "_credit_memo", {}), \
                mock.patch.object(linz, "_request", lambda *a: {"features": []}):
            self.assertEqual(self.get(), [])
            self.assertFalse(linz.credited(self.tmp.name, bounds))


class FenceTest(unittest.TestCase):
    def test_posts_every_span_and_strainers_at_the_ends_and_bends(self):
        xy = np.array([[0.0, 0.0], [40.0, 0.0], [40.0, 30.0]])
        st, strain = nzfarm._stations(xy)
        self.assertTrue((np.diff(st) <= nzfarm.SPAN_M + 1e-6).all())
        self.assertAlmostEqual(st[0], 0.0)
        self.assertAlmostEqual(st[-1], 70.0)
        self.assertTrue(strain[0] and strain[-1])
        bend = np.flatnonzero(np.abs(st - 40.0) < 1e-6)
        self.assertEqual(len(bend), 1)
        self.assertTrue(strain[bend[0]])

    def test_a_bend_between_two_posts_is_in_its_place_along_the_line(self):
        for xy in ([[0.0, 0.0], [13.0, 0.0], [13.0, 7.0]], [[0.0, 0.0], [1.5, 0.0], [1.5, 30.0]]):
            xy = np.array(xy)
            st, strain = nzfarm._stations(xy)
            self.assertTrue((np.diff(st) > 0).all(), st)
            self.assertIn(xy[1].tolist(), nzfarm._along(xy, st[strain]).tolist())

    def test_a_wide_road_keeps_a_wider_gap(self):
        fence = nzfarm.Fence(np.array([[5.0, 7.5], [95.0, 7.5]]), "t", "linz")
        import geodesy
        z = np.zeros((0, 2))
        seg = nzfarm._segments([np.array([[0.0, 0.0], [100.0, 0.0]])])
        for half, drawn in ((3.0, 1), (7.0, 0)):
            got = nzfarm.tile_meshes(geodesy.EnuFrame(-40.0, 176.5), (0.0, 0.0, 256.0, 256.0), [fence],
                                     lambda la, lo: np.zeros(np.shape(la)), seg + (np.array([half]),),
                                     (z, z, np.zeros(0)), [], None, self.mats())
            self.assertEqual(len(got), drawn, half)

    def test_a_road_fence_looks_the_same_from_two_frames_and_is_drawn_once(self):
        import geodesy
        ll = np.array([[176.5000005, -40.0], [176.503, -40.001]])
        looks = []
        for frame in (geodesy.EnuFrame(-40.0, 176.5), geodesy.EnuFrame(-40.002, 176.503)):
            e, n, _u = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], np.zeros(2))
            road = (np.column_stack([e, n]), 3.0, "secondary")
            got = nzfarm.roadside_fences(frame, [road, road], (-1e4, -1e4, 1e4, 1e4), None)
            self.assertEqual(len(got), 2, "one a side")
            looks.append([(f.ident, f.wires, f.post) for f in got])
        self.assertEqual(*looks)

    def test_a_long_fence_is_split_under_the_index_limit(self):
        zig = np.array([[5.0 + 240.0 * (k % 2), 5.0 + 4.0 * k] for k in range(40)])
        fence = nzfarm.Fence(zig, "t", "linz")
        import geodesy
        z = np.zeros((0, 2))
        got = nzfarm.tile_meshes(geodesy.EnuFrame(-40.0, 176.5), (0.0, 0.0, 256.0, 256.0), [fence],
                                 lambda la, lo: np.zeros(np.shape(la)), (z, z, np.zeros(0)), (z, z, np.zeros(0)), [], None,
                                 self.mats())
        self.assertGreater(len(got), 1)
        self.assertTrue(all(len(p[0]) <= nzfarm.MAX_PARTS_VERTS for p in got))

    def test_a_fence_has_five_or_seven_wires(self):
        wires = {len(nzfarm.Fence(np.zeros((2, 2)), f"f{i}", "linz").wires) for i in range(60)}
        self.assertEqual(wires, {5, 7})

    def mats(self):
        looks = B._Looks("test")
        mat = lambda rgb: looks[B.custom_look(B.LOOKS[B.SOFFIT_MAT][0], rgb)]
        return mat, mat((0.6, 0.6, 0.6))

    def build(self, rings=(), roads=None, y=10.0):
        fence = nzfarm.Fence(np.array([[5.0, y], [95.0, y]]), "t", "linz")
        z = np.zeros((0, 2))
        seg = nzfarm._segments(roads) if roads else (z, z, np.zeros(0))
        import geodesy
        frame = geodesy.EnuFrame(-40.0, 176.5)
        return nzfarm.tile_meshes(frame, (0.0, 0.0, 256.0, 256.0), [fence], lambda la, lo: np.full(np.shape(la), 3.0),
                                  seg, (z, z, np.zeros(0)), list(rings), None, self.mats()), fence

    def test_a_tile_gets_a_mesh_standing_on_the_ground(self):
        parts, fence = self.build()
        self.assertEqual(len(parts), 1)
        P = np.asarray(parts[0][0]).reshape(-1, 3)
        self.assertGreater(len(P), 100)
        self.assertAlmostEqual(float(P[:, 2].min()), 3.0 - nzfarm.POST_SINK, places=2)
        self.assertLessEqual(float(P[:, 2].max()), 3.0 + nzfarm.STRAINER_H + 0.01)
        self.assertTrue(((P[:, 0] > 4.0) & (P[:, 0] < 96.0)).all())

    def test_a_building_or_a_road_leaves_a_gap(self):
        whole = len(np.asarray(self.build()[0][0][0]))
        ring_cut = len(np.asarray(self.build(rings=[(40.0, 5.0, 60.0, 15.0)])[0][0][0]))
        road_cut = len(np.asarray(self.build(roads=[np.array([[50.0, -20.0], [50.0, 60.0]])])[0][0][0]))
        self.assertLess(ring_cut, whole)
        self.assertLess(road_cut, whole)

    def test_the_other_tile_draws_nothing_of_a_fence_outside_it(self):
        fence = nzfarm.Fence(np.array([[300.0, 10.0], [380.0, 10.0]]), "t", "linz")
        import geodesy
        z = np.zeros((0, 2))
        got = nzfarm.tile_meshes(geodesy.EnuFrame(-40.0, 176.5), (0.0, 0.0, 256.0, 256.0), [fence],
                                 lambda la, lo: np.zeros(np.shape(la)), (z, z, np.zeros(0)), (z, z, np.zeros(0)), [], None,
                                 self.mats())
        self.assertEqual(got, [])


class BeltTest(unittest.TestCase):
    def test_trees_stand_along_a_belt_inside_the_cell_and_the_same_each_time(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(linz, "ON", True), \
                mock.patch.object(linz, "_KEY", "K1"), mock.patch.object(linz, "_request", lambda *a: BELTS):
            bounds = (176.5695, -40.0125, 176.5715, -40.0115)
            a = nzfarm.belt_items(d, bounds)
            b = nzfarm.belt_items(d, bounds)
            half = nzfarm.belt_items(d, (176.5695, -40.0125, 176.5705, -40.0115))
        np.testing.assert_array_equal(a, b)
        self.assertGreater(len(a), 15)                  # (85 m of belt, a tree each 4 m)
        self.assertTrue(((a[:, 2] >= nzfarm.BELT_H[0]) & (a[:, 2] <= nzfarm.BELT_H[1])).all())
        self.assertTrue((half[:, 0] < 176.5705).all() and 0 < len(half) < len(a))


if __name__ == "__main__":
    unittest.main()
