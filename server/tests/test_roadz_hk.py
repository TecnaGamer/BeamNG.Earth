"""Hong Kong's road heights (roadz "hk", roadzhk.py; GitHub #1078): the LiDAR sheet reader, the Transport Department
lines' levels / route numbers / names, ground from the DTM and decks from the DSM (none under a higher deck), the
source's bounds and off switch, the sheets kept on disk, and plans with its heights kept out of every share. Synthetic
fixtures only: a generated tiled TIFF in a zip and hand-written ArcGIS answers."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fast  # noqa: E402
import geodesy  # noqa: E402
import hkdtm  # noqa: E402
import hklidar  # noqa: E402
import mapcells  # noqa: E402
import plancache  # noqa: E402
import roadz  # noqa: E402
import roadzhk  # noqa: E402
from hklidarfixtures import tiff_zip  # noqa: E402

NATIVE = fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= roadz.NATIVE
KEY = mapcells.cell_of(22.383, 114.208)         # Shek Mun, Sha Tin
LAT0, LON0 = KEY.center()
X0, Y0 = 840000.0, 826000.0                     # the fixture's HK1980 Grid origin


def feature(oid, level, ref, name, xy):
    """A TD line as the service answers it (lon / lat), at xy metres east / north of the fixture's origin."""
    xy = np.asarray(xy, np.float64)
    ll = np.c_[LON0 + xy[:, 0] / 1e5, LAT0 + xy[:, 1] / 1.1e5]
    attrs = {"OBJECTID": oid, "ELEVATION": level, "ROUTE_NUM": ref, "STREET_ENAME": name}
    return {"attributes": attrs, "geometry": {"paths": [ll.tolist()]}}


def fixture_grid(lat, lon):
    """The fixture's HK1980 Grid of feature()'s lon / lat: its metres from (X0, Y0) to the micrometre (the LiDAR
    pixels' edges are whole metres, and its lines run along them)."""
    return (X0 + np.round((np.asarray(lon, np.float64) - LON0) * 1e5, 6),
            Y0 + np.round((np.asarray(lat, np.float64) - LAT0) * 1.1e5, 6))


def setUpModule():
    patch = mock.patch.object(roadzhk, "hkdtm", SimpleNamespace(grid=fixture_grid))
    patch.start()
    unittest.addModuleCleanup(patch.stop)


# a ground road, a deck crossing over it, a higher deck crossing over that, a tunnel (metres east / north of X0, Y0)
FEATURES = [feature(1, 0, None, "SHA TIN ROAD", [[20, 50], [180, 50]]),
            feature(2, 1, 2, "-99", [[100, 10], [100, 190]]),
            feature(3, 2, 2.0, "TATE'S CAIRN HIGHWAY", [[60, 121], [140, 121]]),
            feature(4, -1, None, "-99", [[20, 150], [80, 150]])]


def grids():
    """(DTM, DSM) of the fixture, 1 m pixels over 200 x 200 m: the ground a plane, the decks 20 m and 30 m, a bus 4 m
    tall on the lower deck's centreline, a hole in the DTM."""
    x = np.arange(200) + 0.5
    dtm = np.tile((10.0 + 0.01 * x).astype(np.float32), (200, 1))
    north = Y0 + 200 - (np.arange(200) + 0.5)[:, None] - Y0
    dsm = dtm.copy()
    dsm[:, 96:104] = 20.0
    dsm[(north[:, 0] >= 117) & (north[:, 0] <= 125), 56:144] = 30.0
    dsm[(north[:, 0] >= 160) & (north[:, 0] <= 170), 99:101] = 24.0
    dtm[(north[:, 0] >= 45) & (north[:, 0] <= 55), 150:160] = -9999.0
    return dtm, dsm


class FakeFetcher:
    """The CSDI services for the fixture: the TD lines, the sheet index (two sheets a layer, side by side) and the
    sheets. Counts the sheet downloads and keeps the TD queries."""

    def __init__(self):
        dtm, dsm = grids()
        self.zips = {}
        self.sheets = {0: [], 1: []}
        for layer, kind, a in ((0, "dtm", dtm), (1, "dsm", dsm)):
            for name, c0 in (("7SE12A", 0), ("7SE12B", 100)):
                url = f"https://bulkdata.csdi.gov.hk/cedd/lidar/2020{kind}/{name}(e839n827,e840n827).zip"
                self.zips[urllib.parse.quote(urllib.parse.urlsplit(url).path)] = tiff_zip(
                    a[:, c0:c0 + 100], X0 + c0, Y0 + 200)
                ring = [[X0 + c0, Y0], [X0 + c0 + 100, Y0], [X0 + c0 + 100, Y0 + 200], [X0 + c0, Y0 + 200]]
                self.sheets[layer].append({"attributes": {"TILE_NAME": name, "URL": url},
                                           "geometry": {"rings": [ring]}})
        self.downloads = []
        self.td = []

    def get(self, url, **_kw):
        u = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        if u.hostname == "bulkdata.csdi.gov.hk":
            self.downloads.append(u.path)
            body = self.zips[u.path]
        elif "td_rcd" in u.path:
            self.td.append(q)
            d = {"features": FEATURES}
        else:
            d = {"features": self.sheets[int(u.path.rsplit("/", 2)[-2])]}
        return SimpleNamespace(body=body if u.hostname == "bulkdata.csdi.gov.hk" else json.dumps(d).encode())


def by_name(ln, name):
    j = [i for i in range(len(ln)) if str(ln.name[i]) == name]
    return [(ln.lonlat[ln.off[i]:ln.off[i + 1]], ln.z[ln.off[i]:ln.off[i + 1]], int(ln.level[i]), str(ln.ref[i]))
            for i in j]


def east_north(lonlat):
    return (lonlat[:, 0] - LON0) * 1e5, (lonlat[:, 1] - LAT0) * 1.1e5


@unittest.skipUnless(NATIVE, "earthfast roadz kernels")
class LinesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.fetcher = FakeFetcher()
        self.ln = roadz.RoadZ(self.dir, self.fetcher, None).lines("hk", KEY)

    def test_levels_route_numbers_and_names(self):
        rows = {(lv, ref, nm) for nm in ("SHA TIN ROAD", "", "TATE'S CAIRN HIGHWAY")
                for _ll, _z, lv, ref in by_name(self.ln, nm)}
        self.assertEqual(rows, {(0, "", "SHA TIN ROAD"), (1, "2", ""), (2, "2", "TATE'S CAIRN HIGHWAY"), (-1, "", "")})

    def test_ground_from_the_dtm_under_a_deck_too(self):
        (ll, z, _lv, _ref), = by_name(self.ln, "SHA TIN ROAD")
        e, _n = east_north(ll)
        self.assertLessEqual(np.diff(e).max(), roadzhk.STEP_M + 1e-6)
        hole = (e > 149) & (e < 159)
        np.testing.assert_allclose(z[~hole], 10.0 + 0.01 * (np.round(e[~hole]) + 0.5), atol=1e-4)
        self.assertTrue(np.isnan(z[hole]).all(), "where the DTM has none")
        self.assertTrue(np.isfinite(z[np.abs(e - 100) < 5]).all(), "the DTM has no decks: the road under one keeps it")

    def test_decks_from_the_dsm_none_under_a_higher_deck(self):
        lower = [r for r in by_name(self.ln, "") if r[2] == 1]
        (ll, z, _lv, _ref), = lower
        _e, n = east_north(ll)
        under = np.abs(n - 121) <= roadzhk.OCCLUDE_M
        self.assertTrue(np.isnan(z[under]).all(), "its DSM is the higher deck's")
        np.testing.assert_allclose(z[~under], 20.0, err_msg="the deck's surface, not the bus on it")
        (_ll, z2, _lv, _ref), = by_name(self.ln, "TATE'S CAIRN HIGHWAY")
        np.testing.assert_allclose(z2, 30.0)
        tunnel = [r for r in by_name(self.ln, "") if r[2] < 0]
        self.assertTrue(np.isnan(tunnel[0][1]).all(), "a tunnel keeps the portal inference")

    def test_a_speckled_deck_reads_its_surface(self):
        """A viaduct's DSM with gaps to the ground under it (a third of its pixels): the deck's height, not the
        ground's (the 25th percentile of 5 reads across took the ground at Tsing Sha Highway)."""
        xy = np.c_[np.zeros(30), np.arange(30) * 4.0]
        line = roadzhk.TdLine(1, "", "", xy * 0, xy)
        runs = roadzhk.stations([line], lambda ll: np.ones(len(ll), bool))

        def dsm(x, y):
            gap = (np.floor(x * 2) * 5 + np.floor(y * 2)) % 3 == 0
            return np.where(gap, 10.0, 20.0)
        (_ll, z, _lv, _ref, _name), = roadzhk.rows([line], runs, None, dsm)
        np.testing.assert_allclose(z, 20.0)

    def test_sheets_kept_for_the_next_cell(self):
        n = len(self.fetcher.downloads)
        self.assertEqual(n, 4, "two DTM sheets and the two DSM sheets under the decks")
        rz = roadz.RoadZ(self.dir, self.fetcher, None)
        rz._hk(KEY)
        self.assertEqual(len(self.fetcher.downloads), n, "read from the kept sheets")

    def test_kept_sheets_capped(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(hklidar, "SHEETS_MB", 0.0):
            roadz.RoadZ(d, FakeFetcher(), None)._hk(KEY)
            left = [f for _dp, _dn, fs in os.walk(d) for f in fs if f.endswith(".zip")]
        self.assertEqual(left, [])


def deck_profile(dsm):
    """(north, z) of the stations of a 120 m deck line up the y axis (x = 0) through rows(), the DSM dsm(x, y)."""
    xy = np.c_[np.zeros(31), np.arange(31) * 4.0]
    line = roadzhk.TdLine(1, "", "", xy * 0, xy)
    runs = roadzhk.stations([line], lambda ll: np.ones(len(ll), bool))
    (_ll, z, _lv, _ref, _name), = roadzhk.rows([line], runs, None, dsm)
    return runs[0][2][:, 1], z


def rough(x, y):
    """Ground beside a deck as the DSM has it under trees and on a hillside: 5 to 13 m, a different height a pixel."""
    return 5.0 + 8.0 * ((np.floor(x * 2) * 7919 + np.floor(y * 2) * 104729) % 1000) / 1000.0


@unittest.skipUnless(NATIVE, "earthfast roadz kernels")
class DeckSurfaceTest(unittest.TestCase):
    """A deck's height along its line is one surface of the DSM, not a median of the reads across it."""

    def test_clean_deck_reads_its_height(self):
        y, z = deck_profile(lambda x, y: np.where(np.abs(x) <= 4.0, 20.0 + 0.03 * y, 5.0))
        np.testing.assert_allclose(z, 20.0 + 0.03 * y, atol=0.05)

    def test_line_near_the_edge_of_a_wide_deck(self):
        y, z = deck_profile(lambda x, y: np.where((x >= -3.0) & (x <= 5.0), 20.0 + 0.06 * y, 5.0))
        np.testing.assert_allclose(z, 20.0 + 0.06 * y, atol=0.1)

    def test_narrow_sloping_deck_beside_rough_ground(self):
        """A 3.2 m slip road with its line 0.3 m inside one edge and ground like a hillside beside it: the deck at
        every station (the median of the reads across took the ground, whose reads were most of them)."""
        y, z = deck_profile(lambda x, y: np.where((x >= -0.3) & (x <= 2.9), 20.0 + 0.06 * y, rough(x, y)))
        np.testing.assert_allclose(z, 20.0 + 0.06 * y, atol=0.1)

    def test_higher_surface_over_part_of_the_corridor_is_no_step(self):
        """A deck 10 m higher (or a barrier wall) over half the corridor for 40 m of the line: the profile stays on
        the lower deck, or has a gap, and never jumps to the other surface and back."""
        def dsm(x, y):
            over = (x >= -2.0) & (y >= 40.0) & (y <= 80.0)
            return np.where(over, 30.0, np.where(np.abs(x) <= 6.0, 20.0, 5.0))
        y, z = deck_profile(dsm)
        ok = np.isfinite(z)
        self.assertLessEqual(np.abs(np.diff(z[ok])).max(), 0.6, "a step of more than the grade a bridge has")
        clear = (y < 36.0) | (y > 84.0)
        np.testing.assert_allclose(z[clear], 20.0, atol=0.1)
        np.testing.assert_allclose(z[ok], 20.0, atol=0.1, err_msg="the lower deck's surface, or none")


class SourceTest(unittest.TestCase):
    def test_bounds_and_off_switch(self):
        self.assertIn("hk", roadz.sources_at(22.38, 114.2))
        self.assertNotIn("hk", roadz.sources_at(22.19, 113.55), "Macau")
        self.assertTrue(roadz.hk_cell(KEY))
        self.assertFalse(roadz.hk_cell(mapcells.cell_of(48.85, 2.35)))
        with mock.patch.object(roadz, "HK_ON", False):
            self.assertNotIn("hk", roadz.sources_at(22.38, 114.2))
            self.assertNotIn(roadz.HK_CELLS, roadz.hk_tags(KEY))

    def test_credited_where_its_lines_are_kept(self):
        import credits
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(roadz.hk_credited_near(d, LAT0, LON0, 2000.0))
            rz = roadz.RoadZ(d, FakeFetcher(), None)
            rz.lines("hk", KEY)
            self.assertTrue(roadz.hk_credited_near(d, LAT0, LON0, 2000.0))
            self.assertFalse(roadz.hk_credited_near(d, LAT0 + 0.1, LON0, 2000.0), "no cell kept there")
            with mock.patch.object(roadz, "HK_ON", False):
                self.assertFalse(roadz.hk_credited_near(d, LAT0, LON0, 2000.0))
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "CREDITS.md"),
                  encoding="utf-8") as fh:
            self.assertIn(f'"Road heights: {credits.full_label("roadz:hk")}"', fh.read())
        self.assertTrue(credits.line({"roadz:hk"}).startswith("Road heights: HK Gov"))

    @unittest.skipUnless(NATIVE, "earthfast roadz kernels")
    def test_observed_deck_on_our_datum(self):
        """A map bridge over the fixture's lower deck takes its LiDAR height less the LiDAR's ground over our DEM."""
        with tempfile.TemporaryDirectory() as d:
            rz = roadz.RoadZ(d, FakeFetcher(), SimpleNamespace(dem=SimpleNamespace(
                sample=lambda la, lo, z: np.full(np.shape(la), 8.0))))
            ll = np.array([[LON0 + 100 / 1e5, LAT0 + 20 / 1.1e5], [LON0 + 100 / 1e5, LAT0 + 100 / 1.1e5]])
            frame = geodesy.EnuFrame(LAT0, LON0)
            e, n, _ = frame.geodetic_to_enu(np.linspace(ll[0, 1], ll[1, 1], 30), np.full(30, ll[0, 0]), 0.0)
            with mock.patch.object(roadz, "sources_at", lambda lat, lon, lidar=None: ["hk"]):
                info = {}
                z = rz.observed(frame, np.c_[e, n], 4.0, 1, "", info)
        self.assertEqual(info["source"], "hk")
        self.assertAlmostEqual(info["offset"], 11.0 - 8.0, delta=0.5)
        np.testing.assert_allclose(z, 20.0 - info["offset"], atol=1e-6)


class DenseLineTest(unittest.TestCase):
    """The service draws some curves in vertices far closer than the LiDAR's pixels: a cell keeps them
    VERTEX_MIN_M apart or more."""

    @staticmethod
    def arc(r, n):
        t = np.linspace(0.0, np.pi / 2, n)
        return np.c_[100.0 + r * np.cos(t), 50.0 + r * np.sin(t)]

    def test_vertices_no_closer_than_the_pixels(self):
        xy = self.arc(40.0, 20001)                  # 62.8 m of curve, a vertex every 3 mm
        k = roadzhk._spaced(xy)
        step = np.hypot(*np.diff(xy[k], axis=0).T)
        self.assertEqual((k[0], k[-1]), (0, len(xy) - 1))
        self.assertTrue((np.diff(k) > 0).all())
        self.assertGreaterEqual(step[:-1].min(), roadzhk.VERTEX_MIN_M - 0.01)
        self.assertLess(step.max(), roadzhk.VERTEX_MIN_M + 0.01)
        self.assertLess(len(k), 130)

    def test_the_line_stays_where_it_was(self):
        xy = self.arc(8.0, 20001)                   # a tight slip road
        kept = xy[roadzhk._spaced(xy)]
        mid = (kept[:-1] + kept[1:]) / 2
        self.assertLess(np.abs(np.hypot(mid[:, 0] - 100.0, mid[:, 1] - 50.0) - 8.0).max(), 0.005)

    def test_ordinary_lines_untouched(self):
        for xy in ([[0, 0], [30, 0]], [[0, 0], [0.5, 0], [9, 0], [9, 4]], [[0, 0], [0.2, 0]]):
            np.testing.assert_array_equal(roadzhk._spaced(np.asarray(xy, np.float64)), np.arange(len(xy)))

    def test_a_line_of_one_place_keeps_its_ends(self):
        np.testing.assert_array_equal(roadzhk._spaced(np.zeros((500, 2))), [0, 499])

    def test_a_dense_line_among_ordinary_ones(self):
        xy = self.arc(40.0, 5001)
        lines = roadzhk.parse_td([feature(9, 1, None, "RAMP", xy),
                                  feature(1, 0, None, "SHA TIN ROAD", [[20, 50], [180, 50]])])
        k = roadzhk._spaced(xy)
        self.assertEqual([len(ln.xy) for ln in lines], [len(k), 2])
        np.testing.assert_allclose(lines[0].xy, xy[k] + [X0, Y0], atol=1e-5)
        np.testing.assert_allclose(lines[0].ll, np.c_[LON0 + xy[k, 0] / 1e5, LAT0 + xy[k, 1] / 1.1e5], rtol=0,
                                   atol=1e-12)

    def test_grid_metres_of_the_lon_lat(self):
        """PROJ's EPSG:4326 -> EPSG:2326 of two places (test_hkdtm's reference): no second copy asked of the service."""
        f = {"attributes": {"OBJECTID": 1, "ELEVATION": 0}, "geometry": {"paths": [[[114.208, 22.383],
                                                                                   [114.18145, 22.37767]]]}}
        with mock.patch.object(roadzhk, "hkdtm", hkdtm):
            (line,) = roadzhk.parse_td([f])
        np.testing.assert_allclose(line.xy, [[839473.3990, 827087.0747], [836739.2280, 826496.5293]], atol=1e-3)

    @unittest.skipUnless(NATIVE, "earthfast roadz kernels")
    def test_the_service_asked_once_a_cell_for_fewer_vertices(self):
        with tempfile.TemporaryDirectory() as d:
            fetcher = FakeFetcher()
            roadz.RoadZ(d, fetcher, None).lines("hk", KEY)
        (q,) = fetcher.td
        self.assertEqual(q["outSR"], "4326")
        self.assertGreater(float(q["maxAllowableOffset"]), 0.0)
        self.assertLess(float(q["maxAllowableOffset"]) * 111320.0, 0.05, "under the LiDAR's pixel by far")

    @unittest.skipUnless(NATIVE, "earthfast roadz kernels")
    def test_a_dense_cell_of_before_not_read(self):
        with tempfile.TemporaryDirectory() as d:
            stale = os.path.join(d, "roadz", f"v{roadz.VERSION}", "hk2", str(KEY.z), str(KEY.x), f"{KEY.y}.npz")
            os.makedirs(os.path.dirname(stale))
            ll = np.c_[LON0 + np.arange(5) / 1e4, np.full(5, LAT0)]
            roadz.Lines.build([(ll, np.full(5, 99.0), 0, "", "DENSE")]).save(stale)
            ln = roadz.RoadZ(d, FakeFetcher(), None).lines("hk", KEY)
        self.assertEqual(by_name(ln, "DENSE"), [])
        self.assertTrue(by_name(ln, "SHA TIN ROAD"))


@unittest.skipUnless(NATIVE, "earthfast roadz kernels")
class StaleCellTest(unittest.TestCase):
    """Cells built when a deck was the median of the reads across it are on users' disks: not read again."""

    def test_cell_of_the_median_estimator_not_read(self):
        with tempfile.TemporaryDirectory() as d:
            stale = os.path.join(d, "roadz", f"v{roadz.VERSION}", "hk", str(KEY.z), str(KEY.x), f"{KEY.y}.npz")
            os.makedirs(os.path.dirname(stale))
            ll = np.c_[LON0 + np.arange(5) / 1e4, np.full(5, LAT0)]
            roadz.Lines.build([(ll, np.full(5, 99.0), 1, "", "STALE")]).save(stale)
            fetcher = FakeFetcher()
            ln = roadz.RoadZ(d, fetcher, None).lines("hk", KEY)
        self.assertEqual(by_name(ln, "STALE"), [])
        self.assertTrue(by_name(ln, "SHA TIN ROAD"), "built from the LiDAR again")
        self.assertTrue(fetcher.downloads)


class GatedFetcher(FakeFetcher):
    """The sheets' downloads (bulkdata.csdi.gov.hk) held until the test opens the gate, GATE_S at most (a run that
    waits for its sheets still ends, late: its test red, not hung); sheets_done counts the downloads that finished.
    Whether a run waited for its sheets is then a count, not a time (it was a 0.5 s sleep a sheet and a 0.45 s bound
    on the run, which a loaded gate missed by 11 ms)."""
    GATE_S = 5.0

    def __init__(self):
        super().__init__()
        self.gate = threading.Event()
        self.sheets_done = 0
        self._lock = threading.Lock()

    def get(self, url, **kw):
        if urllib.parse.urlsplit(url).hostname != "bulkdata.csdi.gov.hk":
            return super().get(url, **kw)
        self.gate.wait(self.GATE_S)
        try:
            return super().get(url, **kw)
        finally:
            with self._lock:
                self.sheets_done += 1


@unittest.skipUnless(NATIVE, "earthfast roadz kernels")
class ColdCellTest(unittest.TestCase):
    """A cold cell's sheets are waited for as the lidar's are (gap_answers): the inference within LIDAR_GAPS_WAIT_S for
    the rest of the run and nothing planned on it kept, while the read goes on; the next run measures."""

    def observe(self, rz):
        ll = np.array([[LON0 + 100 / 1e5, LAT0 + 20 / 1.1e5], [LON0 + 100 / 1e5, LAT0 + 100 / 1.1e5]])
        frame = geodesy.EnuFrame(LAT0, LON0)
        e, n, _ = frame.geodetic_to_enu(np.linspace(ll[0, 1], ll[1, 1], 30), np.full(30, ll[0, 0]), 0.0)
        with mock.patch.object(roadz, "sources_at", lambda lat, lon, lidar=None: ["hk"]):
            return rz.observed(frame, np.c_[e, n], 4.0, 1, "")

    def test_inference_meanwhile_measured_next_run(self):
        import revisit
        md = SimpleNamespace(dem=SimpleNamespace(sample=lambda la, lo, z: np.full(np.shape(la), 8.0)))
        fetcher = GatedFetcher()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(roadz, "LIDAR_GAPS_WAIT_S", 0.2):
            with mock.patch.dict(os.environ, {roadz.SESSION_ENV: "run1"}):
                rz = roadz.RoadZ(d, fetcher, md)
                l0 = revisit.thread_lidar_faults()
                self.assertIsNone(self.observe(rz))
                # (the sheets cannot finish before the gate opens: a run that waited for them returns only after
                # GATE_S, with them done)
                self.assertEqual(fetcher.sheets_done, 0, "waited for the sheets")
                fetcher.gate.set()
                self.assertGreater(revisit.thread_lidar_faults(), l0, "planned on the inference: not kept")
                for t in threading.enumerate():
                    if t.name == "roadz-gaps":
                        t.join()
                self.assertTrue(os.path.exists(rz._path("hk", KEY)), "read on to the end")
                self.assertIsNone(self.observe(rz), "the run's decision")
            with mock.patch.dict(os.environ, {roadz.SESSION_ENV: "run2"}):
                z = self.observe(roadz.RoadZ(d, fetcher, md))
        self.assertIsNotNone(z)
        self.assertEqual(len(fetcher.downloads), 4, "each sheet once")


class NotSharedTest(unittest.TestCase):
    """Plans with Hong Kong's heights stay on this computer: no world-bundle marker, no BeamMP upload, no baked pack,
    and a revisit key of their own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pc = plancache.PlanCache(os.path.join(tmp.name, "plans"), "w0s0")
        self.pc.persist = (tmp.name, (plancache.FRAMES, "w0s0", {}))
        self.paris = tuple(mapcells.cell_of(48.85, 2.35))

    def store(self, key):
        with mock.patch("mpshare.note_built") as noted, mock.patch("revisit.store", return_value=True):
            self.assertTrue(self.pc.store(key, [], [], [], [], persist=True))
        return os.path.exists(self.pc._path(key) + ".complete"), noted.called

    def test_hong_kong_plans_not_shared(self):
        self.assertEqual(self.store(tuple(KEY)), (False, False))
        self.assertEqual(self.store(self.paris), (True, True))
        # (Paris has photo road-surface tags now, which keep it out of packs: none here, so only Hong Kong is excluded)
        with mock.patch("bakepack.find", return_value=b"baked") as find, \
                mock.patch("roadsurf.cell_tags", return_value=()):
            self.assertIsNone(self.pc._baked(tuple(KEY)))
            self.assertIsNotNone(self.pc._baked(self.paris))
            self.assertEqual(find.call_count, 1)

    def test_own_revisit_key(self):
        on = self.pc._revisit_key(tuple(KEY))
        with mock.patch.object(roadz, "HK_ON", False):
            self.assertNotEqual(self.pc._revisit_key(tuple(KEY)), on)
            paris = self.pc._revisit_key(self.paris)
        self.assertEqual(self.pc._revisit_key(self.paris), paris)

    def test_plans_of_the_median_estimator_not_reused(self):
        import revisit
        terrain = tuple(t for t in roadz.hk_tags(KEY) if t.startswith("hkdtm"))
        median = revisit.format_key("plans", plancache.plans_format(), *self.pc.persist[1], tuple(KEY), "hk1", *terrain)
        self.assertNotEqual(self.pc._revisit_key(tuple(KEY)), median)

    def test_share_tools_turn_it_off(self):
        # (r279-flip3 #5: at the run's start, prepare_env(), not at import; its order is test_hkdtm's and
        # test_experimental's; a hand-set "on" overridden: what they plan goes to other players)
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
        for d, m in (("server", "sharehelper"), ("tools", "bake_area")):
            with self.subTest(tool=m):
                sys.path.insert(0, os.path.join(root, d))
                try:
                    mod = __import__(m)
                finally:
                    sys.path.remove(os.path.join(root, d))
                self.assertEqual(mod.prepare_env({"BNE_ROADZ_HK": "on"})["BNE_ROADZ_HK"], "off")


if __name__ == "__main__":
    unittest.main()
