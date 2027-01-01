"""Real road heights (roadz.py, earthfast roadz kernels; docs/research/2026-10-28-3d-road-data.md): source parsing,
matching a map road to a source's 3D lines, profile cleaning, the lidar deck fit, the datum fit, and the overrides in
BridgeProfiles / TunnelProfiles / grading with today's inference as the fallback."""
import os
import struct
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fast  # noqa: E402
import grading  # noqa: E402
import lidarz  # noqa: E402
import mapcells  # noqa: E402
import roads  # noqa: E402
import roadz  # noqa: E402
import revisit  # noqa: E402
from test_approaches import overpass, flat_elev, FLAT  # noqa: E402
from test_roads import FRAME  # noqa: E402
from test_grading import FakeMD  # noqa: E402

ef = fast._ef
NATIVE = fast.AVAILABLE and getattr(ef, "VERSION", 0) >= roadz.NATIVE


class ParseTest(unittest.TestCase):
    def test_ign(self):
        feats = [
            {"properties": {"position_par_rapport_au_sol": "1", "cpx_numero": "A75", "fictif": False},
             "geometry": {"type": "LineString", "coordinates": [[3.02, 44.07, 676.1], [3.021, 44.071, -1000]]}},
            {"properties": {"position_par_rapport_au_sol": "-1", "nom_collaboratif_gauche": "Tunnel X"},
             "geometry": {"type": "MultiLineString", "coordinates": [[[3.0, 44.0, 10.0], [3.001, 44.0, 11.0]]]}},
            {"properties": {"position_par_rapport_au_sol": "0", "fictif": True},
             "geometry": {"type": "LineString", "coordinates": [[3.0, 44.0, 1.0], [3.1, 44.0, 2.0]]}},
        ]
        rows = roadz.parse_ign(feats)
        self.assertEqual(len(rows), 2, "the fictitious link is left out")
        ll, z, lvl, ref, name = rows[0]
        self.assertEqual((lvl, ref), (1, "A75"))
        self.assertAlmostEqual(z[0], 676.1)
        self.assertTrue(np.isnan(z[1]), "Z -1000 is none")
        self.assertEqual((rows[1][2], rows[1][4]), (-1, "Tunnel X"))

    def test_nvdb(self):
        objs = [{"geometri": {"wkt": "LINESTRING Z (59.90242713 10.75914291 -0.602, 59.90257539 10.75902247 -1.442)",
                              "medium": "U"},
                 "vegsystemreferanse": {"vegsystem": {"vegkategori": "E", "nummer": 18}}},
                {"geometri": {"wkt": "LINESTRING Z (59.9 10.7 5.0, 59.91 10.7 6.0)", "medium": "L"}},
                {"geometri": {"wkt": "LINESTRING Z (59.9 10.7 5.0, 59.91 10.7 6.0)"}}]
        rows = roadz.parse_nvdb(objs)
        self.assertEqual([r[2] for r in rows], [-1, 1, 0])
        self.assertAlmostEqual(rows[0][0][0, 0], 10.75914291, msg="WKT is lat lon: lon first here")
        self.assertAlmostEqual(rows[0][1][1], -1.442)
        self.assertEqual(rows[0][3], "E18")

    def test_lines_roundtrip(self):
        ln = roadz.Lines.build([(np.array([[0.0, 0.0], [1.0, 1.0]]), np.array([1.0, np.nan]), 1, "A6", "Rue")],
                               corrected=True)
        path = os.path.join(os.environ.get("TMPDIR", "/tmp"), f"roadz_test_{os.getpid()}.npz")
        try:
            ln.save(path)
            back = roadz.Lines.load(path)
        finally:
            if os.path.exists(path):
                os.remove(path)
        self.assertEqual(len(back), 1)
        self.assertTrue(back.corrected)
        self.assertEqual((str(back.ref[0]), str(back.name[0]), int(back.level[0])), ("A6", "Rue", 1))
        self.assertTrue(np.isnan(back.z[1]))


class NameTest(unittest.TestCase):
    def test_refs(self):
        self.assertEqual(roadz.refs_of("A 75"), {"a75"})
        self.assertEqual(roadz.refs_of("E18"), {"e18"})

    def test_name_ok(self):
        self.assertTrue(roadz.name_ok("", "Rue de Rivoli", ""))
        self.assertTrue(roadz.name_ok("Rue de Rivoli", "rue de rivoli", ""))
        self.assertTrue(roadz.name_ok("Boulevard Périphérique", "Bd Peripherique Interieur", ""))
        self.assertFalse(roadz.name_ok("Rue de Rivoli", "Avenue Kleber", ""), "two names, no word shared")
        self.assertTrue(roadz.name_ok("Autoroute du Soleil", "", "A6"), "a number alone contradicts no name")
        self.assertFalse(roadz.name_ok("A 75", "", "A6"), "two road numbers that differ")
        self.assertTrue(roadz.name_ok("E 18", "", "E18"))


class DatumTest(unittest.TestCase):
    def test_offset(self):
        dem = np.linspace(50, 80, 200)
        got = roadz.datum_fit(dem + 1.3 + np.sin(np.arange(200)) * 0.1, dem)
        self.assertEqual(got[0], 1.0)
        self.assertAlmostEqual(got[1], 1.3, places=1)

    def test_feet(self):
        dem = np.linspace(50, 80, 200)
        got = roadz.datum_fit(dem / 0.3048, dem)
        self.assertEqual(got[0], 0.3048)
        self.assertAlmostEqual(got[1], 0.0, places=3)

    def test_spread_refused(self):
        rng = np.random.default_rng(1)
        self.assertIsNone(roadz.datum_fit(rng.uniform(0, 100, 300), np.full(300, 50.0)))
        self.assertIsNone(roadz.datum_fit(np.ones(5), np.ones(5)), "too few points")


@unittest.skipUnless(NATIVE, "earthfast roadz kernels")
class KernelTest(unittest.TestCase):
    def test_match_parallel_and_direction(self):
        # a source line 3 m north of the map road, rising 1 m in 100 m; a crossing line (north-south) at 2 m is not it
        q = np.c_[np.arange(0.0, 101.0, 10.0), np.zeros(11)]
        qdir = np.tile([1.0, 0.0], (11, 1))
        seg = np.array([[0.0, 3.0, 100.0, 3.0], [50.0, -50.0, 50.0, 50.0]])
        segz = np.array([[10.0, 11.0], [99.0, 99.0]])
        z, d = ef.roadz_match(q, qdir, seg, segz, np.array([1, 1], np.uint8), 6.0, 0.85)
        np.testing.assert_allclose(z, 10.0 + q[:, 0] / 100.0, atol=1e-9)
        np.testing.assert_allclose(d, 3.0, atol=1e-9)
        z2, _ = ef.roadz_match(q, qdir, seg, segz, np.array([0, 1], np.uint8), 6.0, 0.85)
        self.assertTrue(np.isnan(z2).all(), "the parallel one not allowed (level / name), the crossing one too steep")
        z3, _ = ef.roadz_match(q, qdir, seg, segz, np.array([1, 1], np.uint8), 2.0, 0.85)
        self.assertTrue(np.isnan(z3).all(), "out of reach")

    def test_clean_spike_and_gap(self):
        s = np.arange(0.0, 200.0, 4.0)
        z = 20.0 + 0.03 * s
        z[10] += 6.0                     # a spike (a sign gantry)
        z[20:24] = np.nan                # 16 m of nothing
        out = ef.profile_clean(s, z, 0.12, 1.5, 20.0, 30.0, 0.0)
        np.testing.assert_allclose(out, 20.0 + 0.03 * s, atol=1e-9)

    def test_clean_long_gap_stays(self):
        s = np.arange(0.0, 200.0, 4.0)
        z = np.full(len(s), 5.0)
        z[10:30] = np.nan
        out = ef.profile_clean(s, z, 0.12, 1.5, 20.0, 30.0, 0.0)
        self.assertTrue(np.isnan(out[10:30]).all())

    def test_deck_from_points(self):
        # a 120 m deck: ground at 0 (seen beside / under it), the road surface rising 0 -> 3.5 m -> 0 over its length
        # (9 % at most), cars 1.5 m over it at a few stations, an upper deck 9 m over it across 15 m of it
        rng = np.random.default_rng(3)
        line = np.c_[np.linspace(0, 120, 31), np.zeros(31)]
        x = rng.uniform(0, 120, 12000)
        y = rng.uniform(-6, 6, 12000)
        deck = 3.5 * np.sin(np.pi * x / 120.0)
        z = deck + rng.normal(0, 0.03, len(x))
        cls = np.full(len(x), 1, np.uint8)
        car = (np.abs(y) < 1.5) & ((x % 30) < 4)
        z[car] += 1.5
        up = (x > 50) & (x < 65) & (rng.uniform(0, 1, len(x)) < 0.6)
        z[up] = deck[up] + 9.0
        cls[up] = 17
        gx = rng.uniform(0, 120, 3000)
        g = np.c_[gx, rng.uniform(-6, 6, 3000), np.zeros(3000)]
        pts = np.ascontiguousarray(np.vstack([np.c_[x, y, z], g]))
        cl = np.concatenate([cls, np.full(3000, 2, np.uint8)])
        s, zz, cnt = ef.deck_lidar(line, pts, cl, 6.0, 4.0, 0.10, 3, 24.0, 0.0)
        want = 3.5 * np.sin(np.pi * s / 120.0)
        ok = np.isfinite(zz)
        self.assertGreater(ok.mean(), 0.8)
        mid = ok & (s > 15) & (s < 105)
        self.assertLess(float(np.abs(zz[mid] - want[mid]).max()), 0.25, "the deck, not the cars, the upper deck "
                                                                         "or the ground under it")

    def test_blend(self):
        s = np.arange(0.0, 101.0, 1.0)
        z = np.full(len(s), 8.0)
        out = ef.deck_blend(s, z, 7.0, float("nan"), 0.04, 10.0, 0.5)
        self.assertAlmostEqual(out[0], 7.0)
        self.assertAlmostEqual(out[-1], 8.0)
        self.assertLessEqual(float(np.abs(np.diff(np.diff(out))).max()), 0.04 * 1.0 + 1e-9)

    def test_las_plain(self):
        # a LAS 1.2 point format 0 file of two points (no compression)
        hdr = bytearray(227)
        hdr[0:4] = b"LASF"
        hdr[24], hdr[25] = 1, 2
        struct.pack_into("<H", hdr, 94, 227)
        struct.pack_into("<I", hdr, 96, 227)
        struct.pack_into("<I", hdr, 100, 0)
        hdr[104] = 0
        struct.pack_into("<H", hdr, 105, 20)
        struct.pack_into("<I", hdr, 107, 2)
        struct.pack_into("<3d", hdr, 131, 0.01, 0.01, 0.01)
        struct.pack_into("<3d", hdr, 155, 1000.0, 2000.0, 0.0)
        pts = b""
        for (x, y, z, c) in ((100, 200, 550, 2), (5000, 200, 900, 17)):
            rec = bytearray(20)
            struct.pack_into("<3i", rec, 0, x, y, z)
            rec[15] = c
            pts += bytes(rec)
        xyz, cls = ef.las_decode(bytes(hdr) + pts, [-1e9, -1e9, 1e9, 1e9])
        np.testing.assert_allclose(xyz, [[1001.0, 2002.0, 5.5], [1050.0, 2002.0, 9.0]])
        self.assertEqual(list(cls), [2, 17])
        xyz2, _ = ef.las_decode(bytes(hdr) + pts, [0.0, 0.0, 1010.0, 1e9])
        self.assertEqual(len(xyz2), 1, "the box")
        with self.assertRaises(ValueError):
            ef.las_decode(b"nope" * 100, [0, 0, 1, 1])



def las_bytes(points):
    """A LAS 1.2 point format 0 file (no compression) of points [(x, y, z, class)] in 0.01 units at (1000, 2000, 0)."""
    hdr = bytearray(227)
    hdr[0:4] = b"LASF"
    hdr[24], hdr[25] = 1, 2
    struct.pack_into("<H", hdr, 94, 227)
    struct.pack_into("<I", hdr, 96, 227)
    struct.pack_into("<I", hdr, 100, 0)
    hdr[104] = 0
    struct.pack_into("<H", hdr, 105, 20)
    struct.pack_into("<I", hdr, 107, len(points))
    struct.pack_into("<3d", hdr, 131, 0.01, 0.01, 0.01)
    struct.pack_into("<3d", hdr, 155, 1000.0, 2000.0, 0.0)
    out = bytes(hdr)
    for (x, y, z, c) in points:
        rec = bytearray(20)
        struct.pack_into("<3i", rec, 0, x, y, z)
        rec[15] = c
        out += bytes(rec)
    return out


class PartsTest(unittest.TestCase):
    """A cell's lidar read keeps each node's points on disk as they come (2026-11-06): a read dropped this run goes on
    from there next time instead of downloading every node again (a busy cell was dropped at every visit)."""

    def test_a_second_read_takes_the_nodes_from_disk(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            asked = []

            def provider():
                rz = roadz.RoadZ(d, None)
                rz._fetch = lambda url, headers=None, lane=None: asked.append(url) or las_bytes(
                    [(100, 200, 550, 2), (5000, 200, 900, 17)])
                return rz
            key = mapcells.CellKey(14, 4683, 6266)
            boxes = [(1000.0, 2000.0, 1060.0, 2010.0)]
            a = provider()._read("USGS_X", ["0-0-0-0", "1-0-0-0"], boxes, key)
            self.assertEqual(len(asked), 2)
            b = provider()._read("USGS_X", ["0-0-0-0", "1-0-0-0"], boxes, key)
            self.assertEqual(len(asked), 2, "the second read from disk")
            np.testing.assert_array_equal(a[0], b[0])
            np.testing.assert_array_equal(a[1], b[1])
            provider()._read("USGS_X", ["0-0-0-0"], [(1000.0, 2000.0, 1070.0, 2010.0)], key)
            self.assertEqual(len(asked), 3, "other boxes (another bridge, a changed map) read their own")

    def test_a_node_two_cells_share_is_read_once(self):
        """Neighbouring cells' boxes share EPT nodes: a node this process read for one cell is not downloaded again for
        the next (RoadZ._node_bytes), each cell's points its own boxes'."""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            asked = []
            rz = roadz.RoadZ(d, None)
            rz._fetch = lambda url, headers=None, lane=None: asked.append(url) or las_bytes(
                [(100, 200, 550, 2), (5000, 200, 900, 17)])
            a = rz._read("USGS_X", ["0-0-0-0", "1-0-0-0"], [(1000.0, 2000.0, 1010.0, 2010.0)],
                         mapcells.CellKey(14, 4683, 6266))
            b = rz._read("USGS_X", ["1-0-0-0", "2-0-0-0"], [(1000.0, 2000.0, 1070.0, 2010.0)],
                         mapcells.CellKey(14, 4684, 6266))
            self.assertEqual(sorted(u.rsplit("/", 1)[-1] for u in asked), ["0-0-0-0.laz", "1-0-0-0.laz", "2-0-0-0.laz"])
            self.assertEqual(rz.stats.get("shared"), 1)
            self.assertEqual(len(a[0]), 2)              # (one point a node in the first cell's box)
            self.assertEqual(len(b[0]), 4)              # (both in the second's)

    def _parts(self, d, key, name="USGS_X"):
        import glob
        # (the salt's folder inside the cell's: tq557 iso-F; the cell's whole file removes them all)
        return sorted(glob.glob(os.path.join(d, "roadz", f"v{roadz.VERSION}", "eptparts", str(key).replace("/", "_"),
                                             "iso1", name, "*", "*.npz")))

    def test_a_node_another_process_reads_is_waited_for(self):
        """The main process's warm and a block process read the same cell: a node the other one has claimed (its
        lock file) is not downloaded again; its part file is taken once written."""
        import shutil
        import subprocess
        import tempfile
        import threading
        with tempfile.TemporaryDirectory() as d:
            asked = []
            rz = roadz.RoadZ(d, None)
            rz._fetch = lambda url, headers=None, lane=None: asked.append(url) or las_bytes(
                [(100, 200, 550, 2), (5000, 200, 900, 17)])
            key = mapcells.CellKey(14, 4683, 6266)
            boxes = [(1000.0, 2000.0, 1060.0, 2010.0)]
            nodes = ["0-0-0-0", "1-0-0-0"]
            a = rz._read("USGS_X", nodes, boxes, key)
            p0, p1 = self._parts(d, key)
            keep = os.path.join(d, "keep.npz")
            shutil.copy(p1, keep)
            os.remove(p0)
            os.remove(p1)
            with open(p1 + ".lock", "w") as fh:         # (held by a live process: this one's parent)
                fh.write(f"1 0 {os.getppid()}")

            def other():
                time.sleep(0.3)
                shutil.copy(keep, p1 + ".tmp")
                os.replace(p1 + ".tmp", p1)
                os.remove(p1 + ".lock")
            t = threading.Thread(target=other)
            t.start()
            import xproc
            xproc._cancel_proc[0] = lambda: True    # (a job's cancel check: not the read's business)
            rz._raw.clear()                         # (as another process: nothing of this one's memory)
            try:
                b = rz._read("USGS_X", nodes, boxes, key)
            finally:
                xproc._cancel_proc[0] = None
            t.join()
            self.assertEqual(len(asked), 3, "node 1 waited for, not read again")
            np.testing.assert_array_equal(a[0], b[0])
            np.testing.assert_array_equal(a[1], b[1])
            # a holder that died: its claim taken over at once
            os.remove(p1)
            dead = subprocess.Popen([sys.executable, "-c", "pass"])
            dead.wait()
            with open(p1 + ".lock", "w") as fh:
                fh.write(f"1 0 {dead.pid}")
            t0 = time.monotonic()
            rz._raw.clear()
            c = rz._read("USGS_X", nodes, boxes, key)
            self.assertLess(time.monotonic() - t0, 5.0)
            self.assertEqual(len(asked), 4)
            np.testing.assert_array_equal(a[0], c[0])
            self.assertFalse(os.path.exists(p1 + ".lock"))

    def test_a_cell_another_process_built_is_taken_from_disk(self):
        """Another process wrote the cell's file (and removed its parts) while this one read its nodes: the cell is
        read from that file, not built again."""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            rz = roadz.RoadZ(d, None)
            key = mapcells.CellKey(14, 4683, 6266)
            final = rz._path("lidar", key)
            os.makedirs(os.path.dirname(final), exist_ok=True)
            done = roadz.Lines.build([], corrected=True)

            def fetch(url, headers=None, lane=None):
                with open(final + ".gaps.json", "w") as fh:
                    fh.write("[]")
                done.save(final)                        # (the other process's, mid-read)
                return las_bytes([(100, 200, 550, 2)])
            rz._fetch = fetch
            rz._lidar = lambda k: rz._read("USGS_X", ["0-0-0-0", "1-0-0-0"], [(1000.0, 2000.0, 1060.0, 2010.0)], k)
            roadz.LIDAR_FETCH_THREADS, old = 1, roadz.LIDAR_FETCH_THREADS
            try:
                got = rz.lines("lidar", key)
            finally:
                roadz.LIDAR_FETCH_THREADS = old
            self.assertEqual(len(got), 0)
            self.assertEqual(got.gaps, [])

    def test_a_cell_built_whole_removes_only_this_epochs_parts(self):
        """tq557 Codex r8 P2-1: a cell measured whole removes its partial node reads of this epoch (eptparts/<cell>/
        iso1/...) only: a release before's interrupted measurement (eptparts/<cell>/USGS_X/...) and another epoch's
        claims stay where they are (no deletion of old files; another release may be measuring the cell)."""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            rz = roadz.RoadZ(d, None)
            key = mapcells.CellKey(14, 4683, 6266)
            cell = os.path.join(d, "roadz", f"v{roadz.VERSION}", "eptparts", str(key).replace("/", "_"))
            old = os.path.join(cell, "USGS_X", "0123456789abcdef", "0-0-0-0.npz")      # (pre-epoch layout)
            other = os.path.join(cell, "iso0", "USGS_X", "0123456789abcdef", "1-0-0-0.npz.lock")
            for f in (old, other):
                os.makedirs(os.path.dirname(f), exist_ok=True)
                with open(f, "wb") as fh:
                    fh.write(b"old")
            rz._fetch = lambda url, headers=None, lane=None: las_bytes([(100, 200, 550, 2)])
            read = []

            def lidar(k):
                read.append(rz._read("USGS_X", ["0-0-0-0", "1-0-0-0"], [(1000.0, 2000.0, 1060.0, 2010.0)], k))
                self.assertTrue(self._parts(d, k), "(this epoch's parts written by the read)")
                return roadz.Lines.build([], corrected=True)
            rz._lidar = lidar
            roadz.LIDAR_FETCH_THREADS, keep = 1, roadz.LIDAR_FETCH_THREADS
            try:
                rz.lines("lidar", key)
            finally:
                roadz.LIDAR_FETCH_THREADS = keep
            self.assertTrue(read)
            self.assertTrue(os.path.exists(rz._path("lidar", key)), "(the cell written whole)")
            self.assertEqual(self._parts(d, key), [], "this epoch's parts removed")
            self.assertFalse(os.path.exists(os.path.join(cell, revisit.ISO_TAG)))
            with open(old, "rb") as fh:
                self.assertEqual(fh.read(), b"old", "a release before's partial measurement kept")
            self.assertTrue(os.path.exists(other), "another epoch's claim kept")

class FakeDem:
    def __init__(self, z):
        self.z = z

    def sample(self, la, lo, zoom):
        return np.full(np.shape(la), self.z, np.float64)


class FakeMDem:
    def __init__(self, z):
        self.dem = FakeDem(z)


def provider_with(lines, src="ign", dem=FLAT):
    """A RoadZ whose cells all hold `lines` (no network) on a flat DEM at `dem`."""
    rz = roadz.RoadZ(None, object(), FakeMDem(dem))
    rz.enabled = True
    rz.lines = lambda s, key: lines if s == src else roadz.Lines.build([])
    return rz


@unittest.skipUnless(NATIVE, "earthfast roadz kernels")
class ObservedTest(unittest.TestCase):
    def setUp(self):
        self.old = roadz.sources_at
        roadz.sources_at = lambda lat, lon, lidar=None: ["ign"]

    def tearDown(self):
        roadz.sources_at = self.old

    def src_line(self, xs, ys, zs, level, ref="", name=""):
        la, lo, _ = FRAME.enu_to_geodetic(np.asarray(xs, float), np.asarray(ys, float), 0.0)
        return (np.c_[lo, la], np.asarray(zs, float), level, ref, name)

    def test_relative_to_source_ground(self):
        # the source's datum is 1.5 m over ours (its ground roads say so): the deck comes out 1.5 m lower than its Z
        bridge = self.src_line(np.linspace(-35, 35, 15), np.full(15, 2.0), np.full(15, FLAT + 1.5 + 6.0), 1)
        ground = self.src_line(np.linspace(-200, -35, 20), np.full(20, 2.0), np.full(20, FLAT + 1.5), 0)
        rz = provider_with(roadz.Lines.build([bridge, ground]))
        xy = np.c_[np.linspace(-35, 35, 36), np.zeros(36)]
        info = {}
        z = rz.observed(FRAME, xy, 4.0, 1, "", info)
        self.assertIsNotNone(z)
        np.testing.assert_allclose(z, FLAT + 6.0, atol=1e-6)
        self.assertAlmostEqual(info["offset"], 1.5)
        self.assertIsNone(rz.observed(FRAME, xy, 4.0, -1), "no tunnel there")

    def test_a_missing_swiss_cell_leaves_the_next_source(self):
        # (BD TOPO's box reaches over Switzerland and CH_BOUNDS over France's border: a Swiss cell not to be had now,
        # its host down, must not cost a French border cell its BD TOPO heights for the run)
        roadz.sources_at = lambda lat, lon, lidar=None: ["tlm", "ign"]
        bridge = self.src_line(np.linspace(-35, 35, 15), np.full(15, 2.0), np.full(15, FLAT + 6.0), 1)
        ground = self.src_line(np.linspace(-200, -35, 20), np.full(20, 2.0), np.full(20, FLAT), 0)
        rz = provider_with(roadz.Lines.build([bridge, ground]))
        rz.lines = lambda s, key: None if s == "tlm" else roadz.Lines.build([bridge, ground])
        info = {}
        z = rz.observed(FRAME, np.c_[np.linspace(-35, 35, 36), np.zeros(36)], 4.0, 1, "", info)
        self.assertIsNotNone(z)
        self.assertEqual(info["source"], "ign")
        np.testing.assert_allclose(z, FLAT + 6.0, atol=1e-6)
        rz.lines = lambda s, key: None
        self.assertIsNone(rz.observed(FRAME, np.c_[np.linspace(-35, 35, 36), np.zeros(36)], 4.0, 1),
                          "BD TOPO's cell missing too: the inference, as before")

    def test_level_must_agree(self):
        ground = self.src_line(np.linspace(-200, 200, 40), np.zeros(40), np.full(40, FLAT), 0)
        rz = provider_with(roadz.Lines.build([ground]))
        xy = np.c_[np.linspace(-35, 35, 36), np.zeros(36)]
        self.assertIsNone(rz.observed(FRAME, xy, 4.0, 1), "a ground road gives no deck height")
        self.assertIsNotNone(rz.observed(FRAME, xy, 4.0, 0))

    def test_deck_of_another_tier_crossing_overhead(self):
        """A deck one tier up crosses this sloping bridge at a shallow angle, and hides its own line's heights under
        it: the stations nearest the upper line do not take its heights (a 10 m tent on the lower deck, whose own
        heights the grade rule dropped for it)."""
        x = np.linspace(-300, 300, 121)
        own = self.src_line(x, np.full(121, 2.0), np.where(np.abs(x) < 30, np.nan, FLAT + 12.0 - 0.02 * x), 1)
        upper = self.src_line(np.linspace(-150, 150, 31), np.linspace(-40, 40, 31), np.full(31, FLAT + 22.0), 2)
        ground = self.src_line(np.linspace(-500, -300, 20), np.full(20, 2.0), np.full(20, FLAT), 0)
        rz = provider_with(roadz.Lines.build([own, upper, ground]))
        q = np.linspace(-300, 300, 201)
        z = rz.observed(FRAME, np.c_[q, np.zeros(201)], 4.0, 1)
        self.assertIsNotNone(z)
        ok = np.isfinite(z)
        np.testing.assert_allclose(z[ok], FLAT + 12.0 - 0.02 * q[ok], atol=0.05)
        self.assertGreater(ok.mean(), 0.85, "the deck's own heights either side of the crossing stay")

    def test_road_that_changes_tier_keeps_both(self):
        """A road up to a higher tier and down again over 150 m is its own: nothing is dropped."""
        xs = (np.linspace(-300, -75, 46), np.linspace(-75, 75, 31), np.linspace(75, 300, 46))
        zs = (np.linspace(FLAT + 6.0, FLAT + 12.0, 46), np.full(31, FLAT + 12.0), np.linspace(FLAT + 12.0, FLAT + 6.0, 46))
        decks = [self.src_line(x, np.full(len(x), 2.0), z, t) for x, z, t in zip(xs, zs, (1, 2, 1))]
        ground = self.src_line(np.linspace(-500, -300, 20), np.full(20, 2.0), np.full(20, FLAT), 0)
        rz = provider_with(roadz.Lines.build(decks + [ground]))
        q = np.linspace(-300, 300, 201)
        z = rz.observed(FRAME, np.c_[q, np.zeros(201)], 4.0, 1)
        np.testing.assert_allclose(z, np.interp(q, np.concatenate(xs), np.concatenate(zs)), atol=0.05)

    def test_a_cell_without_lidar_leaves_the_rest_of_a_long_bridge(self):
        """GitHub #1584: a road system's run of kilometres keeps its heights where one cell's lidar is missing (asked
        with partial), but for the points in reach of that cell; without partial the whole part is the inference's."""
        roadz.sources_at = lambda lat, lon, lidar=None: ["lidar"]
        x = np.linspace(-3000, 3000, 1501)
        deck = roadz.Lines.build([self.src_line(x, np.zeros(1501), np.full(1501, FLAT + 9.0), 1)])
        q = np.linspace(-2900, 2900, 1451)
        xy = np.c_[q, np.zeros(1451)]
        la, lo, _ = FRAME.enu_to_geodetic(q, np.zeros(1451), 0.0)
        own = [mapcells.cell_of(float(a), float(o)) for a, o in zip(la, lo)]
        gone = own[-1]
        self.assertGreater(len(set(own)), 2)
        for skipped in (False, True):           # (its file not to be had; this run's decision to go without it)
            rz = provider_with(deck)
            rz._rail_topped = lambda key, ln: None
            rz.lines = lambda s, key: None if key == gone else deck
            rz.gap_answers = lambda keys, src="lidar": {k: None if skipped and k == gone else [] for k in keys}
            self.assertIsNone(rz.observed(FRAME, xy, 4.0, 1))
            z = rz.observed(FRAME, xy, 4.0, 1, partial=True)
            out = np.array([k == gone for k in own])
            self.assertTrue(np.isnan(z[out]).all())
            self.assertGreater(np.isfinite(z[~out]).mean(), 0.98)
            np.testing.assert_allclose(z[np.isfinite(z)], FLAT + 9.0, atol=1e-6)
            rz.lines = lambda s, key: None
            self.assertIsNone(rz.observed(FRAME, xy, 4.0, 1, partial=True))

    def test_off(self):
        bridge = self.src_line(np.linspace(-35, 35, 15), np.zeros(15), np.full(15, 20.0), 1)
        rz = provider_with(roadz.Lines.build([bridge]))
        rz.enabled = False
        self.assertIsNone(rz.observed(FRAME, np.c_[np.linspace(-35, 35, 36), np.zeros(36)], 4.0, 1))


@unittest.skipUnless(NATIVE and hasattr(ef, "rail_deck_ends"), "needs earthfast with rail_deck_ends")
class RailToppedTest(unittest.TestCase):
    """A bridge under an elevated railway: the lidar's top is the track (Chicago's Lake Street, GitHub #1785)."""
    KEY = mapcells.cell_of(41.8857, -87.6457)

    def _topped(self, z_street, rail_dx=0.0, ground=181.0, dem=None):
        """_rail_topped of a street bridge in two parts 80 m long together, heights 181.4 and z_street, a railway above
        the ground along it rail_dx (degrees of latitude) beside."""
        from types import SimpleNamespace
        from unittest import mock
        lon = -87.6457 + np.arange(0, 41, 4) / 82900.0
        a, b = np.c_[lon, np.full(11, 41.8857)], np.c_[lon + 40 / 82900.0, np.full(11, 41.8857)]
        rail = np.array([[-87.6500, 41.8857 + rail_dx], [-87.6400, 41.8857 + rail_dx]])
        ln = roadz.Lines.build([(a, np.full(11, 181.4), 1, "", ""), (b, np.full(11, z_street), 1, "", "")], True)
        feats = SimpleNamespace(attrs={"subtype": np.array(["rail"], object), "class": np.array(["subway"], object)})
        md = SimpleNamespace(cell=lambda *a_, **k_: SimpleNamespace(layers={"roads": feats}))
        prov = roadz.RoadZ.__new__(roadz.RoadZ)
        prov.md = md
        with mock.patch.object(roads, "tag_level_ranges", lambda f, i: [(0.0, 1.0, "bridge")]), \
                mock.patch.object(roads, "_parts_by_level_new", lambda f, i, want, rngs=None: [rail]), \
                mock.patch.object(roadz.RoadZ, "_bridge_parts",
                                  lambda self, key, feats=None: [(a, 6.0, 1.0), (b, 6.0, 1.0)]), \
                mock.patch.object(roadz.RoadZ, "_dem_raw", dem or (lambda self, la, lo: np.full(len(la), ground))):
            return prov._rail_topped(self.KEY, ln)

    def test_the_tracks_over_the_street_are_not_its_bridge(self):
        self.assertEqual(self._topped(187.8).tolist(), [False, True])

    def test_a_bridge_level_with_its_street_is_kept(self):
        self.assertIsNone(self._topped(182.5))

    def test_a_railway_beside_the_bridge_changes_nothing(self):
        self.assertIsNone(self._topped(187.8, rail_dx=15 / 111320.0))

    def test_an_answer_from_a_failed_ground_read_is_not_kept(self):
        """(the review of PR 2161) The elevation short once: that call's answer alone; the next call reads it again."""
        from unittest import mock
        import revisit
        for lidar in (False, True):
            ln = [None]
            build = roadz.Lines.build

            def once(*a, **k):
                ln[0] = ln[0] or build(*a, **k)
                return ln[0]

            def failing(prov, la, lo):
                if lidar:
                    revisit.fault(lidar=True)
                else:
                    revisit.fault()
                return np.full(len(la), np.nan)
            with mock.patch.object(roadz.Lines, "build", once):
                self.assertIsNone(self._topped(187.8, dem=failing))
                self.assertNotIn("_rail_topped", ln[0].__dict__)
                self.assertEqual(self._topped(187.8).tolist(), [False, True])
                self.assertEqual(self._topped(187.8, dem=failing).tolist(), [False, True])     # (kept: not read again)

    def test_no_ground_height_keeps_the_measurement(self):
        self.assertIsNone(self._topped(187.8, ground=np.nan))


class StubProvider:
    """observed() from a function of the part's arc length (geodetic heights), for the override tests."""

    def __init__(self, fn, level=1):
        self.fn, self.level, self.enabled, self.calls = fn, level, True, 0

    def observed(self, frame, xy, half, level, name="", info=None):
        self.calls += 1
        if level != self.level or self.fn is None:
            return None
        xy = np.asarray(xy, np.float64)[:, :2]
        s = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        return self.fn(xy, s)


def solve_overpass():
    f = overpass()
    bp = roads.BridgeProfiles(FRAME, lambda key: f, flat_elev)
    parts = bp.parts([f], (-100, -100, 100, 100))
    _fid, _spec, xy, z, _lon = parts[0]
    return np.asarray(xy, np.float64)[:, :2], np.asarray(z, np.float64)


@unittest.skipUnless(NATIVE, "earthfast roadz kernels")
class BridgeOverrideTest(unittest.TestCase):
    def setUp(self):
        self.old = roadz.PROVIDER

    def tearDown(self):
        roadz.PROVIDER = self.old

    def test_fallback_is_the_inference(self):
        roadz.PROVIDER = None
        xy0, z0 = solve_overpass()
        roadz.PROVIDER = StubProvider(None)
        xy1, z1 = solve_overpass()
        np.testing.assert_allclose(z1, z0, atol=1e-12)

    def test_measured_deck_used(self):
        roadz.PROVIDER = None
        xy, z0 = solve_overpass()
        s0 = np.r_[0.0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
        bump = 0.6 * np.sin(np.pi * s0 / s0[-1])

        def fn(xy_, s):
            zu = np.interp(s, s0, z0 + bump)
            la, lo, h = FRAME.enu_to_geodetic(xy_[:, 0], xy_[:, 1], zu)
            return np.asarray(h, np.float64)
        roadz.PROVIDER = StubProvider(fn)
        _xy, z1 = solve_overpass()
        np.testing.assert_allclose(z1, z0 + bump, atol=0.02)
        self.assertAlmostEqual(z1[0], z0[0], places=6, msg="the abutments keep the graded road's height")
        self.assertAlmostEqual(z1[-1], z0[-1], places=6)

    def test_a_deck_solved_without_its_lidar_is_said_short(self):
        """A cell whose lidar the run had when it asked (gap_answers), and whose kept file is found stale when a
        planning process solves its deck (lines removes the file and leaves the cell to the server's prefetch, with no
        word of its own): the deck is the inference's, and its asker is faulted, so nothing made from it is kept; as
        after a failed read and the run's decision to go without the cell."""
        bp = roads.BridgeProfiles(FRAME, lambda key: None, flat_elev)
        k = ("d", 0)
        line = np.c_[np.linspace(-100.0, 100.0, 51), np.zeros(51)]
        pool = {k: (types.SimpleNamespace(width=9.0), line, 0.0, 1.0, 51, "")}
        solved = np.full(51, FLAT + 4.0)
        la, lo, _ = FRAME.enu_to_geodetic(line[:, 0], line[:, 1], 0.0)
        deck = roadz.Lines.build([(np.c_[lo, la], np.full(51, FLAT + 6.0), 1, "", "")])
        deck.lidarz = ("lkey", "item", b"record")
        pad = 40.0 / 111320.0
        keys = [str(c) for c in mapcells.cells_for_points(la, lo, pad, 2.0 * pad)]

        def lidar(key, cdn_only=False):
            raise roadz._NoProduct(str(key)) if cdn_only else OSError("offline")

        there, stale, failed, decided = "there", "stale", "failed read", "decided without"
        for case in (there, stale, failed, decided):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(roadz, "sources_at", lambda a, o, lidar=None: ["lidar"]), \
                    mock.patch.dict(os.environ, {roadz.PREFETCH_ENV: "1"}), \
                    mock.patch.object(lidarz, "kept_ok", lambda rz, key, lines: case != stale):
                rz = roadz.PROVIDER = roadz.RoadZ(None, object(), FakeMDem(FLAT))
                rz.enabled = True
                rz._rail_topped = lambda key, ln: None
                files = {c: os.path.join(tmp, c.replace("/", "_") + ".npz") for c in keys}
                for c in keys:
                    rz._off[("gapans", "lidar", c)] = None if case == decided else []
                    if case in (there, stale):
                        deck.save(files[c])
                        with open(files[c] + ".gaps.json", "w", encoding="utf-8") as fh:
                            fh.write("[]")
                with mock.patch.object(rz, "_path", lambda src, key, network=True: files[str(key)]), \
                        mock.patch.object(rz, "_lidar", side_effect=lidar) as read, revisit.scope() as reads:
                    z = bp._observed([k], pool, [line], [solved])[0]
                self.assertEqual([c.kwargs for c in read.call_args_list],
                                 {there: [], stale: [{"cdn_only": True}], failed: [{}], decided: []}[case])
                if case == there:
                    self.assertGreater(float(np.median(z)), FLAT + 5.0)
                    self.assertTrue(reads.kept_until()[0])
                else:
                    np.testing.assert_allclose(z, solved, atol=1e-9)
                    self.assertFalse(reads.kept_until()[0])

    def test_wild_measurement_refused(self):
        roadz.PROVIDER = None
        xy, z0 = solve_overpass()

        def fn(xy_, s):
            return np.where((s > 30) & (s < 34), FLAT + 30.0, FLAT + 6.0)
        roadz.PROVIDER = StubProvider(fn)
        _xy, z1 = solve_overpass()
        np.testing.assert_allclose(z1, z0, atol=1e-9, err_msg="steeper than OBS_MAX_GRADE: the solve stays")

    def test_lower_deck_under_a_higher_one_keeps_its_solve(self):
        # the lidar sees the upper deck's top: a lower deck under it took that height and lay inside it (the Bay
        # Bridge's two decks both 61.9 m, solved 52.3 / 60.7, Discord 2026-11-10); a deck beside it keeps its measurement
        import types
        bp = roads.BridgeProfiles(FRAME, lambda key: None, flat_elev)
        line = np.c_[np.linspace(0.0, 200.0, 51), np.zeros(51)]
        spec = types.SimpleNamespace(width=18.0)
        lower, upper, beside = ("lo", 0), ("up", 0), ("bs", 0)
        pool = {lower: (spec, line, 0.0, 1.0, 51, ""), upper: (spec, line + [0.4, 0.0], 0.0, 2.0, 51, ""),
                beside: (spec, line + [0.0, 40.0], 0.0, 1.0, 51, "")}
        z = np.full(51, FLAT + 4.0)
        roadz.PROVIDER = StubProvider(lambda xy_, s: np.full(len(xy_), FLAT + 6.0))
        out = bp._observed([lower], pool, [line], [z])
        np.testing.assert_allclose(out[0], z, atol=1e-9, err_msg="under the upper deck: the solve")
        out2 = bp._observed([beside], pool, [line + [0.0, 40.0]], [z])
        self.assertGreater(float(np.median(out2[0])), FLAT + 5.0, "a deck beside it: measured (off its solve, FLAT + 4)")

    @unittest.skipUnless(hasattr(fast._ef, "survey_older"), "earthfast surveyage.rs")
    def test_a_deck_measured_on_the_road_it_crosses_is_newer_than_its_survey(self):
        """GitHub #2156: a new bridge over a motorway between two ditches. The survey, flown before it, has the motorway where
        the deck now is; over the ditches that is 2.7 m up, which counted as a deck. One measured over the motorway stays."""
        import types

        def elev(la, lo):
            x = np.asarray(FRAME.geodetic_to_enu(la, lo, 0.0)[0], np.float64)
            return FLAT - 2.6 * ((np.abs(x - 14.0) < 8.0) | (np.abs(x - 186.0) < 8.0))
        bp = roads.BridgeProfiles(FRAME, lambda key: None, elev)
        k = ("new", 0)
        line = np.c_[np.linspace(0.0, 200.0, 101), np.zeros(101)]
        pool = {k: (types.SimpleNamespace(width=9.0), line, 0.0, 1.0, 101, "")}
        z = FLAT + 7.0 * np.sin(np.pi * np.linspace(0.0, 1.0, 101))
        roadz.PROVIDER = StubProvider(lambda xy_, s: np.full(len(xy_), FLAT + 0.1))
        np.testing.assert_allclose(bp._observed([k], pool, [line], [z])[0], z, atol=1e-9, err_msg="the solve")
        roadz.PROVIDER = StubProvider(lambda xy_, s: FLAT + 5.5 * np.sin(np.pi * s / s[-1]))
        self.assertLess(float(bp._observed([k], pool, [line], [z])[0].max()), FLAT + 6.0, "measured over the motorway")

    def test_short_deck_spike_refused(self):
        # a deck of three points (4.4 m: a culvert's bridge) measured 5 m over its ends in the middle keeps the solve:
        # the grade check skipped parts this short, and the spike stood across the road as a tent (GitHub #1066)
        import types
        bp = roads.BridgeProfiles(FRAME, lambda key: None, flat_elev)
        k = ("culvert", 0)
        pool = {k: (types.SimpleNamespace(width=9.0), None, 0.0, 1.0, 3, "")}
        line = np.c_[[0.0, 2.2, 4.4], [0.0, 0.0, 0.0]]
        z = np.array([FLAT, FLAT - 0.2, FLAT - 0.4])
        roadz.PROVIDER = StubProvider(lambda xy_, s: FLAT + np.where(np.abs(s - 2.2) < 0.1, 5.2, 0.0) - 0.2 * s / 2.2)
        out = bp._observed([k], pool, [line], [z])
        np.testing.assert_allclose(out[0], z, atol=0.05)


@unittest.skipUnless(NATIVE, "earthfast roadz kernels")
class GradingOverrideTest(unittest.TestCase):
    def setUp(self):
        self.old = roadz.PROVIDER

    def tearDown(self):
        roadz.PROVIDER = self.old

    def test_plan_takes_measured_heights(self):
        line = np.c_[np.linspace(0, 400, 101), np.zeros(101)]
        la, lo, _ = FRAME.enu_to_geodetic(line[:, 0], line[:, 1], 0.0)
        spec = roads.road_specs(overpass())[1]       # (a motorway)
        p0 = grading.plan_roads(FRAME, [(np.c_[lo, la], spec)], flat_elev, cuts=False)[0]
        p1 = grading.plan_roads(FRAME, [(np.c_[lo, la], spec)], flat_elev, cuts=False,
                                obs=lambda xy, sp: np.full(len(xy), FLAT + 2.0))[0]
        np.testing.assert_allclose(p0.z, FLAT, atol=1e-9)
        self.assertGreater(float(np.median(p1.z)), FLAT + 1.9, "the measured profile, not the DEM's")
        p2 = grading.plan_roads(FRAME, [(np.c_[lo, la], spec)], flat_elev, cuts=False, obs=lambda xy, sp: None)[0]
        np.testing.assert_allclose(p2.z, p0.z, atol=1e-12, err_msg="nothing measured: the DEM")

    def test_a_survey_older_than_the_ramp_is_not_used(self):
        """An approach measured 6 m under our elevation was flown before its embankment was built (GitHub #1731); one
        measured over the ground, or low at a few stations only, is the ramp's own."""
        line = np.c_[np.linspace(0, 200, 51), np.zeros(51)]
        la, lo, _ = FRAME.enu_to_geodetic(line[:, 0], line[:, 1], 0.0)
        spec = roads.road_specs(overpass())[1]

        def median_z(height, approach=True):
            def obs(xy, sp):
                return height(xy)
            obs.approach = approach
            p = grading.plan_roads(FRAME, [(np.c_[lo, la], spec)], flat_elev, cuts=False, obs=obs)[0]
            return float(np.median(p.z)) - FLAT
        self.assertAlmostEqual(median_z(lambda xy: np.full(len(xy), FLAT - 6.0)), 0.0, places=6)
        self.assertAlmostEqual(median_z(lambda xy: np.where(xy[:, 0] < 80, FLAT - 6.0, np.nan)), 0.0, places=6)
        self.assertGreater(median_z(lambda xy: np.full(len(xy), FLAT + 3.0)), 2.7)
        self.assertGreater(median_z(lambda xy: np.where(xy[:, 0] < 20, FLAT - 6.0, FLAT + 3.0)), 2.7)
        self.assertLess(median_z(lambda xy: np.full(len(xy), FLAT - 1.0)), -0.9, "a dip of its own")
        self.assertLess(median_z(lambda xy: np.full(len(xy), FLAT - 6.0), approach=False), -5.9,
                        "coarse elevation: the survey is the better height")

    def test_only_the_lidars_approaches_are_checked_for_age(self):
        g = grading._Planner(FRAME, FakeMD(overpass()), flat_elev)
        cell = mapcells.cell_of(float(FRAME.lat0), float(FRAME.lon0))
        for coarse in (False, True):
            roadz.PROVIDER = StubProvider(lambda xy, s: np.full(len(xy), 99.0), level=0)
            roadz.PROVIDER.lidar = True
            g.dem = type("D", (), {"coarse_at": staticmethod(lambda la, lo, c=coarse: c)})()
            self.assertEqual(getattr(g._obs(cell), "approach", False), not coarse)

    def test_ground_override_only_on_coarse_elevation(self):
        g = grading._Planner(FRAME, FakeMD(overpass()), flat_elev)
        roadz.PROVIDER = StubProvider(lambda xy, s: np.full(len(xy), 99.0), level=0)
        g.dem = type("D", (), {"coarse_at": staticmethod(lambda la, lo: False)})()
        self.assertIsNone(g._obs(mapcells.cell_of(float(FRAME.lat0), float(FRAME.lon0))))
        g.dem = type("D", (), {"coarse_at": staticmethod(lambda la, lo: True)})()
        self.assertIsNotNone(g._obs(mapcells.cell_of(float(FRAME.lat0), float(FRAME.lon0))))

    def test_measured_abutment_not_raised(self):
        # the overpass's abutments would be raised for the motorway's clearance (test_approaches); a measured deck
        # whose ends sit on the ground says they are not
        f = overpass()
        g = grading._Planner(FRAME, FakeMD(f), flat_elev)
        line = np.c_[np.linspace(-35, 35, 36), np.zeros(36)]
        roadz.PROVIDER = None
        self.assertIsNotNone(g._end_lift(line[0]), "the inference raises it")
        g2 = grading._Planner(FRAME, FakeMD(f), flat_elev)
        roadz.PROVIDER = StubProvider(lambda xy, s: FLAT + 7.0 * np.sin(np.pi * s / s[-1]))
        self.assertIsNone(g2._end_lift(line[0]), "measured at the ground there: no ramp")
        g3 = grading._Planner(FRAME, FakeMD(f), flat_elev)
        roadz.PROVIDER = StubProvider(lambda xy, s: np.full(len(xy), FLAT + 2.0))
        got = g3._end_lift(line[0])
        self.assertAlmostEqual(got[0], 2.0, places=6, msg="measured 2 m up: raised 2 m")


    @unittest.skipUnless(hasattr(fast._ef, "survey_older_at"), "earthfast surveyage.rs")
    def test_a_deck_on_the_motorway_it_crosses_is_not_measured_over_a_ditch(self):
        """GitHub #2156 (_measured_over): 4 m over a ditch beside the motorway but on the ground at the motorway itself."""
        g = grading._Planner(FRAME, FakeMD(overpass()), flat_elev)
        line = np.c_[np.linspace(-35, 35, 36), np.zeros(36)]
        way = np.c_[np.zeros(2), [-500.0, 500.0]]
        cs = [{"ground": [(way, 6.0, "motorway")], "ground_link": [False]}]

        def ground(p):
            return FLAT - 4.0 * (np.abs(np.asarray(p)[:, 0] - 25.0) < 4.0)
        roadz.PROVIDER = StubProvider(lambda xy, s: np.full(len(xy), FLAT + 0.2))
        self.assertAlmostEqual(g._measured_over(line, ground), 4.2, places=6)
        self.assertEqual(g._measured_over(line, ground, cs), 0.0)
        roadz.PROVIDER = StubProvider(lambda xy, s: np.full(len(xy), FLAT + 6.0))
        self.assertAlmostEqual(g._measured_over(line, ground, cs), 10.0, places=6, msg="a deck over the motorway")


@unittest.skipUnless(NATIVE, "earthfast roadz kernels")
class TunnelOverrideTest(unittest.TestCase):
    def test_floor_only_deeper_and_inside(self):
        tp = object.__new__(roads.TunnelProfiles)
        tp.frame = FRAME
        xy = np.c_[np.arange(0.0, 201.0, 4.0), np.zeros(51)]
        s = xy[:, 0].copy()
        floor = np.full(len(s), 10.0)
        secs = [(0, 5, 0), (5, 45, 2), (45, 50, 0)]
        spec = roads.road_specs(overpass())[0]
        pool = {("t", 0): (spec, xy, 0.0, -1.0, 51, "")}
        old = roadz.PROVIDER
        try:
            roadz.PROVIDER = StubProvider(lambda xy_, s_: np.full(len(xy_), 4.0), level=-1)
            out = tp._observed_floor(("t", 0), pool, xy, s, floor, secs)
            self.assertAlmostEqual(out[5], 10.0, msg="the portal keeps the hull's floor")
            self.assertAlmostEqual(out[0], 10.0, msg="the open section is left")
            self.assertLess(float(out[25]), 4.2, "deeper in the middle, as measured")
            roadz.PROVIDER = StubProvider(lambda xy_, s_: np.full(len(xy_), 30.0), level=-1)
            out = tp._observed_floor(("t", 0), pool, xy, s, floor, secs)
            np.testing.assert_allclose(out, floor, err_msg="never over the ground's hull")
        finally:
            roadz.PROVIDER = old

    def test_ends_at_a_joint_come_to_one_measured_height(self):
        # (Tromsø: the car park's arms end 2 m short of the roundabout in the map and kept their solved height, 1.4 m
        # over the ring's measured one. The ring here is measured at 4 m, the arms are not)
        tp = object.__new__(roads.TunnelProfiles)
        tp.frame = FRAME
        x = np.arange(0.0, 201.0, 4.0)
        lines = {("back", 0): np.c_[-x, x * 0], ("ring", 0): np.c_[x, x * 0], ("on", 0): np.c_[200.0 + x, x * 0], ("arm", 0): np.c_[x * 0, x + 2.0]}
        spec = roads.road_specs(overpass())[0]
        pool = {k: (spec, xy, 0.0, -1.0, len(xy), "") for k, xy in lines.items()}
        floor = np.full(len(x), 10.0)
        secs = [(0, len(x) - 1, 2)]
        laid = {k: (None, None, (True, k[0] == "ring"), floor, secs) for k in lines}
        # (joints: 0 the ring's two pieces, the arm 2 m beside it; 1 the ring's and the next part's)
        jends = {("back", 0): (0, 5), ("ring", 0): (0, 1), ("on", 0): (1, 2), ("arm", 0): (3, 4)}
        old = roadz.PROVIDER
        try:
            roadz.PROVIDER = StubProvider(lambda xy_, s_: np.where(np.abs(xy_[:, 1]) < 0.1, 4.0, np.nan), level=-1)
            measured, meet = tp._measured_joints(laid, pool, jends, {0: 2, 1: 2, 2: 1, 3: 1, 4: 1, 5: 1})
            self.assertAlmostEqual(meet["ring", 0][0], 4.0, places=3)
            self.assertAlmostEqual(meet["arm", 0][0], 4.0, places=3, msg="over the gap")
            self.assertTrue(np.isnan(meet["arm", 0][1]), "a portal: its own height")
            out = {k: tp._observed_floor(k, pool, xy, x.copy(), floor, secs, laid[k][2],
                                         False if measured[k] is None else measured[k], meet[k]) for k, xy in lines.items()}
        finally:
            roadz.PROVIDER = old
        for a_, b_ in ((out["ring", 0][0], out["arm", 0][0]), (out["ring", 0][-1], out["on", 0][0])):
            self.assertAlmostEqual(float(a_), float(b_), delta=0.02)
            self.assertAlmostEqual(float(a_), 4.0, delta=0.05)
        # (mapped 1 m from the ring's end: past _solve's 0.5 m, within the network's CHAIN_JOIN_M)
        pool["arm", 0] = (spec, np.c_[x * 0, x + 1.0], 0.0, -1.0, len(x), "")
        try:
            roadz.PROVIDER = StubProvider(lambda xy_, s_: np.where(np.abs(xy_[:, 1]) < 0.1, 4.0, np.nan), level=-1)
            near = tp._measured_joints(laid, pool, jends, {0: 2, 1: 2, 2: 1, 3: 1, 4: 1, 5: 1})[1]
        finally:
            roadz.PROVIDER = old
        self.assertEqual(near["arm", 0][0], near["ring", 0][0])
        self.assertAlmostEqual(near["arm", 0][0], 4.0, places=3)
        self.assertTrue(np.isnan(near["arm", 0][1]))
        self.assertAlmostEqual(float(out["arm", 0][-1]), 10.0, places=6)
        self.assertLess(float(np.abs(np.diff(out["arm", 0])).max()), 0.6, "eased down, no step")

    def test_an_arm_keeps_the_rings_height_while_their_lanes_overlap(self):
        # (Tromsø's upper roundabout: the survey lets an arm fall from the joint on, its floor 0.3 to 0.4 m under the
        # ring's where the ring's edge still reached into its lane: a car stopped there)
        tp = object.__new__(roads.TunnelProfiles)
        tp.frame = FRAME
        x = np.arange(0.0, 81.0, 4.0)
        lines = {("back", 0): np.c_[-x, x * 0], ("ring", 0): np.c_[x, x * 0], ("arm", 0): np.c_[x * 0.92, x * 0.392]}
        spec = roads.road_specs(overpass())[0]
        pool = {k: (spec, xy, 0.0, -1.0, len(xy), "") for k, xy in lines.items()}
        floor, secs = np.full(len(x), 10.0), [(0, len(x) - 1, 2)]
        laid = {k: [None, None, (True, False), floor.copy(), secs, False] for k in lines}
        jends = {("back", 0): (0, 1), ("ring", 0): (0, 2), ("arm", 0): (0, 3)}
        fall = lambda xy_, s_: np.where(xy_[:, 1] > 0.1, 4.0 - 0.03 * np.minimum(xy_[:, 0], 60.0), 4.0)     # noqa: E731
        old = roadz.PROVIDER
        try:
            roadz.PROVIDER = StubProvider(fall, level=-1)
            measured, meet = tp._measured_joints(laid, pool, jends, {0: 3, 1: 1, 2: 1, 3: 1})
            out = {k: tp._observed_floor(k, pool, xy, x.copy(), laid[k][3], secs, laid[k][2], measured[k], meet[k])
                   for k, xy in lines.items()}
        finally:
            roadz.PROVIDER = old
        beside = lines["arm", 0][:, 1] < spec.width             # (the lanes overlap: as wide as each other)
        self.assertGreater(int(beside.sum()), 3)
        ring = np.interp(lines["arm", 0][:, 0], x, out["ring", 0])
        self.assertLess(float(np.abs(out["arm", 0] - ring)[beside].max()), 0.1)
        self.assertLess(float(out["arm", 0].min()), 3.3, "down to its own height once it is clear")
        self.assertLess(float(np.abs(np.diff(out["arm", 0][:10])).max()), 0.081 * 4.0, "no steeper than 8 % (its portal at 10 m aside)")
        # (and nothing puts it back: bridges' ramps are tied to their road, a levelled arm is not)
        self.assertEqual(tp._obs_tl.levelled, {("arm", 0)})
        order = list(lines)
        zs, xys = [out[k] for k in order], [lines[k] for k in order]
        specs = [types.SimpleNamespace(width=w, link=False) for w in (spec.width, spec.width, spec.width - 1.0)]
        kept = roads._tie_beside(xys, zs, specs, levelled=[k in tp._obs_tl.levelled for k in order])
        np.testing.assert_array_equal(kept[2], zs[2])


@unittest.skipUnless(NATIVE, "earthfast roadz kernels")
class FloorAsDevTest(unittest.TestCase):
    """INVARIANT (tq259 round 18, the joint floor rule CUT): the tunnel floor is dev's (bb9014a92) rule in EVERY road
    system mode: off / shadow / heights / structures / surface solve and publish the same floor bytes on any network
    (TunnelProfiles._solve -> per part _observed_floor with the network's joint flags; no mode flag read on the way).
    But for bores side by side in surface mode (roads.LEVEL_BORES, test_tunnels.LevelBores); none here are.
    Off is dev's code path (its _solve / _chain_pins / _observed_floor AST-equal dev's, the record block aside)."""

    MODES = ("off", "shadow", "heights", "structures", "surface")
    A, B, C = [(-300.0, 0.0), (0.0, 0.0)], [(0.0, 0.0), (300.0, 0.0)], [(0.0, 0.0), (0.0, 250.0)]
    REMOVED = ("section_runs", "chain_end_nodes", "observed_targets", "observed_apply")
    REMOVED_METHODS = ("_part_sections", "_joint_targets", "_observed_measure")

    def run_mode(self, mode, ways, measured, opens=(), force=False, chain_pins=True, approach=False):
        """(solved floors, chunk bytes) of tunnel ways meeting at (0, 0) in a round hill under BNE_ROADSYS=mode (the
        roadsys flags as roadsys.py derives them): a ground road out of each far end, approach: one at the joint too;
        measured(xy, s) the source's floor (NaN: none); opens: the ways whose joint vertex is made open; force: covered
        within 60 m of the joint."""
        from unittest import mock
        import roadsys
        from test_roads import features, LON, LAT, M_LON, M_LAT
        lines = [list(w) for w in ways]
        for w in ways:
            far = w[-1] if np.hypot(*w[0]) < 1e-6 else w[0]
            lines.append([far, (far[0] + 60.0 * np.sign(far[0]), far[1] + 60.0 * np.sign(far[1]))])
        if approach:
            lines.append([(0.0, 0.0), (0.0, -80.0)])
        f = features(lines, ["trunk"] * len(lines), flags=[(i, "is_tunnel") for i in range(len(ways))])

        def elev(la, lo):
            e, n = (np.asarray(lo) - LON) * M_LON, (np.asarray(la) - LAT) * M_LAT
            return 10.0 + np.maximum(0.0, 60.0 - np.hypot(e, n) * 0.25)
        tp = roads.TunnelProfiles(FRAME, lambda key: f, elev)
        orig_cover, orig_solve = roads.TunnelProfiles._cover_roads, roads.TunnelProfiles._solve
        fars = [w[-1] if np.hypot(*w[0]) < 1e-6 else w[0] for w in ways]
        solved = []

        def cover(self_, xy, s, kinds, ground, *a, **kw):
            k = np.array(orig_cover(self_, xy, s, kinds, ground, *a, **kw))
            if force:
                k[np.hypot(xy[:, 0], xy[:, 1]) < 60.0] = 2
            j = 0 if np.hypot(*xy[0, :2]) < 1e-3 else len(k) - 1
            d = [float(np.hypot(*(xy[-1 if j == 0 else 0, :2] - np.asarray(fp)))) for fp in fars]
            if min(d) < 2.0 and int(np.argmin(d)) in opens and k.any():
                k[j] = 0
            return k

        def solve(self_, comp, *a, **kw):
            out = orig_solve(self_, comp, *a, **kw)
            solved.append(tuple((str(k), np.asarray(z, np.float64).tobytes()) for k, z in zip(comp, out or ())))
            return out
        flags = {"MODE": mode, "SHADOW": mode == "shadow", "SURFACE": mode == "surface",
                 "STRUCTURES": mode in ("structures", "surface"), "HEIGHTS": mode in ("heights", "structures", "surface")}
        old = roadz.PROVIDER
        roadz.PROVIDER = StubProvider(measured, level=-1)
        try:
            # (the import-time switches roads.py derives from the mode too, as a process started in that mode has them)
            consts = {"UNDERWATER_BOX": flags["SURFACE"], "TUNNEL_CANON": True,
                      "MOUTH_HANDOVER": flags["SURFACE"] and flags["STRUCTURES"]}
            with mock.patch.multiple(roadsys, **flags), mock.patch.multiple(roads, **consts), \
                    mock.patch.object(roads, "CHAIN_PINS", chain_pins), \
                    mock.patch.object(roads.TunnelProfiles, "_cover_roads", cover), \
                    mock.patch.object(roads.TunnelProfiles, "_solve", solve):
                ch = roads._tunnel_chunks(tp, [f], (-400.0, -400.0, 400.0, 400.0))
        finally:
            roadz.PROVIDER = old
        return solved, [np.asarray(c["n"], np.float64).tobytes() for c in ch]

    def assert_as_off(self, msg, *a, **kw):
        base = self.run_mode("off", *a, **kw)
        self.assertTrue(base[0], ("no tunnel solved",) + msg)
        for mode in self.MODES[1:]:
            got = self.run_mode(mode, *a, **kw)
            self.assertEqual(got[0], base[0], ("solved floor differs from off's (dev's)", mode) + msg)
            self.assertEqual(got[1], base[1], ("published chunks differ from off's (dev's)", mode) + msg)

    def test_codex_round16_17_joints_as_dev(self):
        # (the joints the floor rule had classed: a one-sample open section at the pinned joint either way, a ground
        # road at the joint, a side unmeasured, unequal measurements: every mode as off)
        flat = lambda xy, s: np.full(len(xy), 4.0)          # noqa: E731
        half = lambda xy, s: np.where(xy[:, 0] > 1.0, np.nan, 4.0)  # noqa: E731
        uneq = lambda xy, s: np.where(xy[:, 0] > 0.5, 6.0, np.where(xy[:, 0] < -0.5, 3.0, np.nan))  # noqa: E731
        for ways in ((self.A, self.B), (self.A, self.B[::-1]), (self.A[::-1], self.B)):
            for meas in (flat, half, uneq):
                for opens in ((), (0,), (1,)):
                    self.assert_as_off((ways, opens), ways, meas, opens=opens)
            self.assert_as_off((ways, "approach"), ways, flat, force=True, approach=True)

    def test_random_networks_every_mode_as_dev(self):
        rng = np.random.default_rng(2591818)
        for it in range(16):
            ways = [self.A, self.B] + ([self.C] if rng.integers(0, 2) else [])
            ways = [w[::-1] if rng.integers(0, 2) else w for w in ways]
            opens = tuple(i for i in range(len(ways)) if rng.integers(0, 3) == 0)
            lev, amp, gap = float(rng.uniform(-5, 15)), float(rng.uniform(0, 3)), int(rng.integers(-1, 3))

            def meas(xy, s, lev=lev, amp=amp, gap=gap):
                z = lev + amp * np.sin(s / 40.0)
                sel = (xy[:, 0] < -1.0, xy[:, 0] > 1.0, xy[:, 1] > 1.0)
                return np.where(sel[gap], np.nan, z) if gap >= 0 else z
            self.assert_as_off((it, ways, opens, lev, amp, gap), ways, meas, opens=opens,
                               force=bool(rng.integers(0, 3) == 0), chain_pins=bool(rng.integers(0, 4)),
                               approach=bool(rng.integers(0, 4) == 0))

    def test_no_mode_flag_on_the_floor_path(self):
        # (static: the floor path reads no road-system mode flag, as on dev; the cut's helpers are gone)
        import ast
        import inspect
        import textwrap
        for fn in (roads.TunnelProfiles._solve, roads.TunnelProfiles._observed_floor, roads.TunnelProfiles._chain_pins):
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            read = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                    and isinstance(n.value, ast.Name) and n.value.id == "roadsys"}
            self.assertFalse(read & {"MODE", "SHADOW", "SURFACE", "STRUCTURES", "HEIGHTS"}, (fn.__name__, read))
        for name in self.REMOVED:
            self.assertFalse(hasattr(roads, name), name)
        for name in self.REMOVED_METHODS:
            self.assertFalse(hasattr(roads.TunnelProfiles, name), name)



@unittest.skipUnless(NATIVE, "earthfast roadz kernels")
class MeasuredRampFromPlanTest(unittest.TestCase):
    """The approach ramp to a measured deck end rises from the road's plan, not from the ground under the end point
    (Charles Street over I-83 in Baltimore: the deck's end over the cut's slope, 2.7 m lower than the street, the
    street raised 2.2 m over its plan to the deck's measured height counted from the slope, a 2.5 m step there)."""

    def setUp(self):
        self.old = roadz.PROVIDER

    def tearDown(self):
        roadz.PROVIDER = self.old

    def lifted(self, measured):
        f = overpass()
        spec = roads.road_specs(f)[0]
        xy = np.c_[np.linspace(-400, -35, 120), np.zeros(120)]
        la, lo, _ = FRAME.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
        plan = grading.plan_roads(FRAME, [(np.c_[lo, la], spec)], flat_elev, cuts=False)[0]

        def cut_elev(la_, lo_):         # (the ground falls 3 m into a cut right under the deck's end)
            e, n, _ = FRAME.geodetic_to_enu(np.asarray(la_, np.float64), np.asarray(lo_, np.float64), 0.0)
            return np.where(np.abs(np.asarray(e) + 35.0) < 1.0, FLAT - 3.0, FLAT)
        g = grading._Planner(FRAME, FakeMD(f), cut_elev)
        roadz.PROVIDER = StubProvider(lambda xy_, s: np.full(len(xy_), measured))
        plans = [("cross", plan)]
        g._lift_approaches(mapcells.cell_of(float(FRAME.lat0), float(FRAME.lon0)), plans, [spec])
        return float(plans[0][1].z[-1])

    def test_ramp_from_the_plan(self):
        self.assertLess(abs(self.lifted(FLAT + 0.2) - FLAT), 0.05, "measured at the street's height: not raised")
        self.assertAlmostEqual(self.lifted(FLAT + 2.0), FLAT + 2.0, delta=0.05, msg="raised to the deck's end")


if __name__ == "__main__":
    unittest.main()


class SlowGapsTest(unittest.TestCase):
    """gap_answers: after one cell's lidar missed LIDAR_GAPS_WAIT_S, the next cells wait LIDAR_GAPS_SLOW_WAIT_S at most
    (each call waited the full time anew: 43 s of one cold Denver road tile)."""

    def test_second_call_waits_less(self):
        import tempfile
        import time
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(roadz, "LIDAR_GAPS_WAIT_S", 0.6), \
                mock.patch.object(roadz, "LIDAR_GAPS_SLOW_WAIT_S", 0.1), \
                mock.patch.object(roadz, "sources_at", lambda la, lo, lidar=None: ["lidar"]):
            rz = roadz.RoadZ(d, object())
            rz.enabled = rz.lidar = True
            rz.lines = lambda src, key: time.sleep(3)       # (a slow lidar read: never in time)
            import threading
            joins, real_join = [], threading.Thread.join

            def join(th, timeout=None):
                if th.name == "roadz-gaps":
                    joins.append(timeout)       # (the wait budget gap_answers gave: not the wall clock, which a
                return real_join(th, timeout)   # loaded runner stretches: Windows CI 0.516 s for a 0.1 s budget)
            with mock.patch.object(threading.Thread, "join", join):
                t0 = time.monotonic()
                first = rz.gap_answers([(14, 1, 1)])
                t1 = time.monotonic()
                second = rz.gap_answers([(14, 2, 2)])
                t2 = time.monotonic()
        self.assertEqual(list(first.values()), [None])
        self.assertEqual(list(second.values()), [None])
        self.assertEqual(len(joins), 2)
        self.assertGreater(joins[0], 0.3)
        # (the budget is end - now with end = t0 + 0.6: when the clock has not ticked since t0 (Windows' ~15 ms tick), the
        # float difference is 0.6000000000000227: 1e-6 of rounding room, as for the second join)
        self.assertLessEqual(joins[0], 0.6 + 1e-6)
        self.assertLessEqual(joins[1], 0.1 + 1e-6, "the second cell waited the full time again")
        self.assertGreaterEqual(t1 - t0, 0.55)
        self.assertLess(t2 - t1, 2.5, "the second cell waited for the slow read itself")


class ArchiveNamespaceTest(unittest.TestCase):
    """tq557 iso-A (b, Codex r4 P1-2): a cell's lidar measurement (and Germany's decks: the same "lidar" source) is
    measured along the roads' bridge ranges and widths, the decision archive's answers among them with it on: its
    file is kept under the revisit namespace (a folder of its own past the DEM's), so an archive-on run's is never read
    by an archive-off run nor the other way; namespace (): the path of before. The other sources (Hong Kong's, the
    surveys') are measured from their own data: their paths unchanged."""

    def setUp(self):
        import shutil
        import tempfile
        from unittest import mock
        import revisit
        self.mock, self.revisit = mock, revisit
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {roadz.SESSION_ENV: f"w{time.monotonic_ns()}"})
        p.start()
        self.addCleanup(p.stop)
        self.key = mapcells.CellKey(14, 1, 2)
        self.built = []

    def ns(self, ns):
        return self.mock.patch.object(self.revisit, "namespace", lambda cache_dir=None: ns)

    def provider(self, tag):
        rz = roadz.RoadZ(self.tmp, None)

        def lidar(key, cdn_only=False):
            self.built.append(tag)
            ln = roadz.Lines.build([], corrected=True)
            ln.gaps = [(tag, (0.0, 0.0), (1.0, 1.0))]
            return ln
        rz._lidar = lidar
        rz._short_fit = lambda mk: None
        return rz

    def test_default_path_unchanged(self):
        with self.ns(()):
            rz = roadz.RoadZ(self.tmp, None)
            src = "lidar" if roads.LIDAR_GAPS_ON else "lidar-nogaps"
            self.assertEqual(rz._path("lidar", self.key),
                             os.path.join(rz.lidar_root(), "iso1", src, "14", "1", "2.npz"),
                             "namespace (): as before under the salt's folder (tq557 iso-F)")
            for s in ("hk", "ign", "nvdb"):
                p = rz._path(s, self.key)
                with self.ns(("dec", 1)):
                    self.assertEqual(rz._path(s, self.key), p, f"{s}: its own data, one path")
        with self.ns(("dec", 1)):
            on = roadz.RoadZ(self.tmp, None)._path("lidar", self.key)
        with self.ns(("decseen", 1)):
            seen = roadz.RoadZ(self.tmp, None)._path("lidar", self.key)
        self.assertEqual(len({on, seen, rz._path("lidar", self.key)}), 3)
        self.assertEqual(os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(on)))), src,
                         "the source's folder name kept (CIP's roadz_files reads it)")

    def test_files_of_before_the_salt_not_read(self):
        """tq557 iso-F (Codex r7 P1-2): a cell's lidar answer where e65e78b81 kept it (namespace (): <dem>/<src>/...,
        no salt folder) is never read: measured again; the file stays."""
        src = "lidar" if roads.LIDAR_GAPS_ON else "lidar-nogaps"
        with self.ns(()):
            rz = self.provider("old")
            rz.lines("lidar", self.key)
            old = os.path.join(rz.lidar_root(), src, "14", "1", "2.npz")
            os.makedirs(os.path.dirname(old), exist_ok=True)
            new = rz._path("lidar", self.key)
            self.assertNotEqual(new, old)
            for ext in ("", ".gaps.json"):
                if os.path.exists(new + ext):
                    os.replace(new + ext, old + ext)
            got = self.provider("new").lines("lidar", self.key)
        self.assertEqual([g[0] for g in got.gaps], ["new"], "measured again")
        self.assertEqual(self.built, ["old", "new"])
        self.assertTrue(os.path.exists(old), "nothing deleted")

    def test_session_decisions_of_before_the_salt_not_read(self):
        """tq557 iso-F (Codex designF P2-1): a session's elevated-stretch answer where e65e78b81 kept it (the same
        session id, <src>_<z>_<x>_<y>.json) is never taken: this session decides its own."""
        import xproc
        rz = roadz.RoadZ(self.tmp, None)
        new = rz._decision("lidar", self.key)
        self.assertTrue(new.endswith("lidar_14_1_2.iso1.json"), new)
        old = os.path.join(os.path.dirname(new), "lidar_14_1_2.json")
        xproc.decide(old, {"gaps": [["old", [0.0, 0.0], [1.0, 1.0]]]})
        self.assertIs(rz._committed("lidar", self.key), ..., "nothing decided this epoch")
        self.assertEqual(rz._decide(self.key, [("new", (0.0, 0.0), (1.0, 1.0))]), [("new", (0.0, 0.0), (1.0, 1.0))])
        self.assertTrue(os.path.exists(old), "nothing deleted")

    def test_archive_on_and_off_never_read_each_other(self):
        for ns, tag in ((("dec", 1), "on"), ((), "off"), (("dec", 1), "on"), ((), "off")):
            with self.subTest(ns=ns), self.ns(ns):
                got = self.provider(tag).lines("lidar", self.key)
                self.assertEqual([g[0] for g in got.gaps], [tag], "its own namespace's measurement")
        self.assertEqual(self.built, ["on", "off"], "each measured once, then read from its own file")

    def test_german_deck_path_and_decseen_round_trip(self):
        """tq557 iso-C (Codex r5 P3): a German cell's measured decks (the "lidar" source as "dedecks-<build>"): its
        file under the namespace's folder past the DEM's, the source's folder name kept the last but two; namespace
        (): db446ba51's path. A decseen run's measurement kept and read back by a decseen run, never by a () or an
        archive-on run, nor the other way."""
        import dedom
        m = self.mock
        tail = "" if roads.LIDAR_GAPS_ON else "-nogaps"
        src = "dedecks-b7" + tail
        seen, on = ("decseen", self.revisit.DEC_EPOCH), ("dec", self.revisit.DEC_EPOCH)
        with m.patch.object(roadz, "DE_ON", True), m.patch.object(dedom, "service_at", lambda la, lo: "nrw"), \
                m.patch.object(dedom, "identity", lambda network=True: "b7"):
            with self.ns(()):
                rz = roadz.RoadZ(self.tmp, None)
                plain = rz._path("lidar", self.key)
                self.assertEqual(plain, os.path.join(rz.lidar_root(), "iso1", src, "14", "1", "2.npz"),
                                 "() as db446ba51, under the salt's folder (tq557 iso-F)")
            with self.ns(seen):
                p = roadz.RoadZ(self.tmp, None)._path("lidar", self.key)
                self.assertEqual(p, os.path.join(rz.lidar_root(), "iso1", "ns-decseen-%d" % seen[1], src, "14", "1",
                                                 "2.npz"))
            self.assertEqual(os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(p)))), src)
            for ns, tag in ((seen, "seen"), ((), "off"), (on, "on"), (seen, "seen"), ((), "off"), (on, "on")):
                with self.subTest(ns=ns), self.ns(ns):
                    got = self.provider(tag).lines("lidar", self.key)
                    self.assertEqual([g[0] for g in got.gaps], [tag], "its own namespace's measurement")
            self.assertEqual(self.built, ["seen", "off", "on"], "each measured once, then read from its own file")
            self.assertTrue(os.path.exists(p) and os.path.exists(plain), "the decseen and the () files on disk")


class PrefetchWantsTest(unittest.TestCase):
    """The server's lidar prefetch (RoadZ.prefetch) and the cells planning asked for: read, and kept used, so a place
    visited again plans on its lidar and is kept (the terrain blocks, the plans, the road tiles: revisit.py)."""

    def setUp(self):
        import shutil
        import tempfile
        from unittest import mock
        self.mock = mock
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {roadz.SESSION_ENV: f"w{time.monotonic_ns()}"})
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(roadz, "sources_at", lambda la, lo, lidar=None: ["lidar"])
        p.start()
        self.addCleanup(p.stop)

    def provider(self):
        rz = roadz.RoadZ(self.tmp, object())
        rz.enabled = rz.lidar = True
        return rz

    def wait_idle(self, rz, n, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            st = rz._pf()
            with st["cv"]:
                if len(st["done"]) + len(st["failed"]) >= n and not st["busy"]:
                    return
            time.sleep(0.02)
        self.fail("the prefetch did not finish")

    def test_cells_planning_asked_for_read_past_the_far_limit(self):
        """A cell a planning process asked for (a want file) is read up to PREFETCH_WANT_FAR_M from the player, not
        dropped at PREFETCH_FAR_M with the cells queued round the player: planning near the player asks for the deck
        ends' cells 8-16 km out, and those were never read, so the place was never kept (Fells Point, a 16 GB Windows
        PC with no late pool, 2026-11-14). A want past PREFETCH_WANT_FAR_M still goes (a teleport far away)."""
        rz = self.provider()
        read = []
        rz.lines = lambda src, key: read.append((key.x, key.y)) or roadz.Lines.build([])
        mid = (roadz.PREFETCH_FAR_M + roadz.PREFETCH_WANT_FAR_M) / 2
        dist = {1: 10.0, 2: mid, 3: mid, 4: roadz.PREFETCH_WANT_FAR_M * 2}
        with self.mock.patch.object(roadz, "PREFETCH_CELLS", 1), self.mock.patch.object(roadz, "PREFETCH_POLL_S", 0.05):
            rz._want("lidar", mapcells.CellKey(14, 2, 0))     # (asked by planning, past PREFETCH_FAR_M)
            rz._want("lidar", mapcells.CellKey(14, 4, 0))     # (asked by planning, past PREFETCH_WANT_FAR_M)
            rz.prefetch([mapcells.CellKey(14, 1, 0), mapcells.CellKey(14, 3, 0)], where=lambda k: dist[k.x])
            self.wait_idle(rz, 2)
            time.sleep(0.2)
        self.assertEqual(sorted(read), [(1, 0), (2, 0)])
        self.assertEqual(rz.prefetch_state(mapcells.CellKey(14, 2, 0)), "done", "the cell planning asked for")
        self.assertIsNone(rz.prefetch_state(mapcells.CellKey(14, 3, 0)), "past PREFETCH_FAR_M, not asked: dropped")
        self.assertIsNone(rz.prefetch_state(mapcells.CellKey(14, 4, 0)), "past PREFETCH_WANT_FAR_M: dropped")

    def test_a_wanted_cell_whose_read_failed_is_tried_again(self):
        """A wanted cell keeps its far limit when queued again after a failed read (no planning process asks twice:
        its decision for the run is made)."""
        rz = self.provider()
        tries = []

        def lines(src, key):
            tries.append(key.x)
            return None if tries.count(2) == 1 and key.x == 2 else roadz.Lines.build([])
        rz.lines = lines
        mid = (roadz.PREFETCH_FAR_M + roadz.PREFETCH_WANT_FAR_M) / 2
        with self.mock.patch.object(roadz, "PREFETCH_CELLS", 1), self.mock.patch.object(roadz, "PREFETCH_POLL_S", 0.05), \
                self.mock.patch.object(roadz, "PREFETCH_RETRY_S", 0.0):
            rz._want("lidar", mapcells.CellKey(14, 2, 0))
            rz.prefetch([mapcells.CellKey(14, 1, 0)], where=lambda k: 10.0 if k.x == 1 else mid)
            end = time.monotonic() + 5.0
            while time.monotonic() < end and rz.prefetch_state(mapcells.CellKey(14, 2, 0)) != "done":
                time.sleep(0.02)
        self.assertEqual(rz.prefetch_state(mapcells.CellKey(14, 2, 0)), "done")
        self.assertEqual(tries.count(2), 2, "read again after the failed read")

    def _failing_want(self, fail):
        """A wanted cell 8-24 km out whose every read fails (fail(): what the stub does); -> (provider, reads)."""
        rz = self.provider()
        reads = []

        def lines(src, key):
            reads.append(key.x)
            if key.x != 2:          # (the cells round the player: read)
                return roadz.Lines.build([])
            fail()
            return None
        rz.lines = lines
        return rz, reads

    def _run_want(self, rz, reads, cell, until, timeout=5.0):
        mid = (roadz.PREFETCH_FAR_M + roadz.PREFETCH_WANT_FAR_M) / 2
        rz._want("lidar", cell)
        rz.prefetch([mapcells.CellKey(14, 1, 0)], where=lambda k: 10.0 if k.x == 1 else mid)
        end = time.monotonic() + timeout
        while time.monotonic() < end and not until():
            time.sleep(0.02)
        time.sleep(0.3)         # (no more reads after it)

    def test_a_wanted_cell_that_keeps_failing_is_left_until_asked_again(self):
        """A wanted cell whose read keeps failing is read PREFETCH_WANT_TRIES times, then left (dropped past
        PREFETCH_FAR_M as any cell): with no limit it was read again every minute while the player stayed within
        24 km (Codex review of 99cf7113). A planning process asking again renews the want."""
        rz, reads = self._failing_want(lambda: None)
        cell = mapcells.CellKey(14, 2, 0)
        with self.mock.patch.object(roadz, "PREFETCH_CELLS", 1), \
                self.mock.patch.object(roadz, "PREFETCH_POLL_S", 0.05), \
                self.mock.patch.object(roadz, "PREFETCH_RETRY_S", 0.0), \
                self.mock.patch.object(roadz, "PREFETCH_WANT_TRIES", 3):
            self._run_want(rz, reads, cell, lambda: rz.prefetch_state(cell) is None and reads.count(2) >= 3)
            self.assertEqual(reads.count(2), 3, "read PREFETCH_WANT_TRIES times, then left")
            self.assertIsNone(rz.prefetch_state(cell), "dropped past PREFETCH_FAR_M once the want ended")
            rz._want("lidar", cell)         # (asked again: renewed)
            rz.prefetch([mapcells.CellKey(14, 3, 0)], where=lambda k: 10.0 if k.x == 3 else
                        (roadz.PREFETCH_FAR_M + roadz.PREFETCH_WANT_FAR_M) / 2)
            end = time.monotonic() + 5.0
            while time.monotonic() < end and reads.count(2) < 6:
                time.sleep(0.02)
            time.sleep(0.3)
        self.assertEqual(reads.count(2), 6, "a renewed want is read again, as many times")

    def test_a_404_ends_the_want_at_once(self):
        """A read that found no data there (netfetch.NotFound) ends the want: not read again."""
        import netfetch

        def fail():
            roadz._tl.failed = netfetch.NotFound("no such node")
        rz, reads = self._failing_want(fail)
        cell = mapcells.CellKey(14, 2, 0)
        with self.mock.patch.object(roadz, "PREFETCH_CELLS", 1), \
                self.mock.patch.object(roadz, "PREFETCH_POLL_S", 0.05), \
                self.mock.patch.object(roadz, "PREFETCH_RETRY_S", 0.0):
            self._run_want(rz, reads, cell, lambda: reads.count(2) >= 1 and rz.prefetch_state(cell) is None)
        self.assertEqual(reads.count(2), 1)
        self.assertIsNone(rz.prefetch_state(cell))

    def test_a_want_not_asked_again_expires(self):
        """A want older than PREFETCH_WANT_KEEP_S is a cell like the rest: dropped past PREFETCH_FAR_M unread."""
        rz = self.provider()
        reads = []
        rz.lines = lambda src, key: reads.append(key.x) or roadz.Lines.build([])
        cell = mapcells.CellKey(14, 2, 0)
        with self.mock.patch.object(roadz, "PREFETCH_CELLS", 1), \
                self.mock.patch.object(roadz, "PREFETCH_POLL_S", 0.05), \
                self.mock.patch.object(roadz, "PREFETCH_WANT_KEEP_S", -1.0):
            self._run_want(rz, reads, cell, lambda: 1 in reads and rz.prefetch_state(cell) is None)
        self.assertEqual(reads, [1])
        self.assertIsNone(rz.prefetch_state(cell))

    def test_a_cell_read_from_disk_is_marked_used(self):
        """A lidar cell read from disk (in a worker: the download cache's index never hears of it) gets its mtime
        now, the cache's last use for files this server's own process did not read (cache.Cache.scan): one read on
        every visit was as old as its download and among the first evicted when the disk ran short."""
        rz = self.provider()
        ln = roadz.Lines.build([], corrected=True)
        p = rz._path("lidar", mapcells.CellKey(14, 1, 2))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        ln.save(p)
        with open(p + ".gaps.json", "w", encoding="utf-8") as fh:
            fh.write("[]")
        old = time.time() - 30 * 86400
        for f in (p, p + ".gaps.json"):
            os.utime(f, (old, old))
        got = rz.lines("lidar", mapcells.CellKey(14, 1, 2))
        self.assertIsNotNone(got)
        for f in (p, p + ".gaps.json"):
            self.assertGreater(os.path.getmtime(f), time.time() - 600, f"{os.path.basename(f)} not marked used")
