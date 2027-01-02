"""Local weather S1 (PLAN_FINAL S-1 to S-4): the snow field's kernels (earthfast snowobs.rs, snowfield.rs) and the photos'
S1 tables (snowlook.rs). The snow rule (the user, 2026-11-27): snow only where real data says it snowed or lies."""
import os
import sys
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast  # noqa: E402

NATIVE = 655
NF = 14
MISSING = -2 ** 31
F = {"t": 0, "td": 1, "p": 3, "swe": 4, "wind": 5, "sw": 6, "ts": 7, "depth": 9, "rh": 10, "hour": 11, "month": 12,
     "cloud": 13}
# a golden hash of snowfield.rs selftest(1, 24): the same number on Linux and Windows (the kernel is integer-only)
SELFTEST = 16759692160481620274     # (Linux release build, 2026-11-27)
# ... and of snowice.rs selftest(1, 24) (its GOLDEN is the same number)
ICE_SELFTEST = 18160971306896616766  # (Linux and Windows release builds, 2026-12-28)


def window(spec, depth_mm=0, month=1):
    """Hourly records [n, NF]: spec = [(hours, t 0.01 degC, precip 0.01 mm/h, snow share permille)]."""
    out = []
    for n, t, p, share in spec:
        for _ in range(n):
            r = [MISSING] * NF
            r[F["t"]], r[F["td"]], r[F["p"]] = t, t - 200, p
            r[F["swe"]] = p * share // 1000 * 7 // 10
            r[F["wind"]], r[F["sw"]], r[F["ts"]], r[F["rh"]] = 20, 150, t, 70
            r[F["hour"]], r[F["month"]], r[F["cloud"]] = 12, month, 30
            r[F["depth"]] = depth_mm if not out else 0
            out.append(r)
    return np.array(out, np.int32)


def need():
    fast.require(NATIVE, "the snow field (S1)")
    return fast._ef


class TableTest(unittest.TestCase):
    def test_mild_winter_no_snowfall_no_snow(self):
        """Atlanta-like: ten dry January days at +6 degC, the maps bare: no row with snow."""
        ef = need()
        f = window([(246, 600, 0, 0)])
        bare = np.array([[20, 0, 20, 0]] * 5, np.int64)
        k, rows, _st, _runs = ef.snowfield_table(f, 239, 100, 3375, 50, 350, [(100, 0)], bare, -1, bare, -1)
        self.assertEqual(k, -1)
        self.assertTrue(all(r[1] == 0 and r[3] == 0 and r[5] == 0 for r in rows), rows)

    def test_rows_on_the_absolute_grid(self):
        ef = need()
        self.assertEqual(ef.snowfield_rows(1820, 4300), (11, 20))
        k, rows, _st, _runs = ef.snowfield_table(window([(246, -500, 0, 0)]), 239, 2000, 3900, 1820, 4300,
                                                 [(2000, 0)])
        self.assertEqual([r[0] for r in rows], list(range(1650, 4501, 150)))

    def test_dry_spell_keeps_observed_snow_on_the_peaks(self):
        """No snowfall in the window and no model snow, the maps white from 2,700 m: thin observed cover there."""
        ef = need()
        f = window([(246, 300, 0, 0)])
        k0, n = ef.snowfield_rows(1200, 4000)
        z = (k0 + np.arange(n)) * 150
        obs = np.array([[0, 6, 0, 6] if h >= 2700 else [6, 0, 6, 0] for h in z], np.int64)
        k, rows, _st, runs = ef.snowfield_table(f, 239, 1500, 4600, 1200, 4000, [(1500, 0)], obs, k0, obs, k0)
        self.assertTrue(all(r[:3] == [0, 0, 0] for r in runs))
        # (the maps' rows read 150 m higher: snowfield.rs OBS_SHIFT_ROWS, P-A's bias correction)
        self.assertEqual(ef.snowfield_line(k, rows, 0)[0], 2775)
        self.assertTrue(all((r[2] > 0) == (r[0] >= 2850) for r in rows), rows)
        k, rows, _st, _ = ef.snowfield_table(f, 239, 1500, 4600, 1200, 4000, [(1500, 0)], obs, k0, obs, k0,
                                             fusion=(499, 750, False, 500, 0, 2000))
        self.assertEqual(ef.snowfield_line(k, rows, 0)[0], 2625)

    def test_bins_settle(self):
        """A one-bin move shows only when it held two evaluations (S-7); the states round-trip."""
        ef = need()
        f = window([(240, -500, 0, 0), (6, -500, 40, 1000)], depth_mm=30)
        k, rows, st, _ = ef.snowfield_table(f, 245, 1000, 4600, 900, 1200, [(1000, 30)])
        self.assertTrue(all(len(s) == 10 for s in st))
        k2, rows2, st2, _ = ef.snowfield_table(f, 245, 1000, 4600, 900, 1200, [(1000, 30)], prev=st)
        self.assertEqual(rows, rows2)

    def test_selftest_deterministic(self):
        ef = need()
        a = ef.snowfield_selftest(1, 24)
        self.assertEqual(a, ef.snowfield_selftest(1, 24))
        if SELFTEST is not None:
            self.assertEqual(a, SELFTEST)


class ObsTest(unittest.TestCase):
    def test_projection_and_snowline(self):
        ef = need()
        r, c = ef.snowobs_ims_pixels(np.array([90.0, -10.0, 45.0]), np.array([0.0, 0.0, -80.0]))
        self.assertEqual((int(r[0]), int(c[0])), (12288, 12288))
        self.assertEqual(int(r[1]), -1)
        self.assertEqual(int(c[2]), 12288)          # 80 W runs straight down from the pole
        counts = np.array([[5, 0, 5, 0], [5, 0, 5, 0], [0, 5, 0, 5]], np.int64)
        self.assertEqual(ef.snowobs_snowline(counts, 10, 0), (1725, 0, 15))

    def test_classes(self):
        ef = need()
        self.assertEqual(list(ef.snowobs_classes(np.array([0, 1, 2, 3, 4], np.uint8), "ims")), [0, 0, 1, 0, 2])
        self.assertEqual(list(ef.snowobs_classes(np.array([0, 34, 35, 100, 250, 239], np.uint8), "ndsi")),
                         [1, 1, 2, 2, 0, 0])


class IceKernelTest(unittest.TestCase):
    """snowice.rs through its bindings (its rules: its own tests)."""

    def test_rows_and_maps(self):
        ef = need()
        f = window([(246, 200, 0, 0)])                  # +2 degC at 1,500 m, ten days
        k, rows, _st, _runs = ef.snowfield_table(f, 239, 1500, 3987, 1500, 3500, [(1500, 0)])
        at = (f, 239, 23, 1500, 3987, k, rows)          # (11 PM UTC: the 216 hours to midnight)
        ice, lakes = ef.snowice_rows(*at)
        self.assertEqual(lakes, (False, -1, 0), "no map")
        self.assertEqual([r[0] * 150 for r in ice], [r[0] for r in rows])
        self.assertEqual((ice[0][1:], ice[-1][1]), ((0, 0), 8), "the valley open, the alpine lake frozen")
        for (_, s0, w0), (_, s1, w1) in zip(ice, ice[1:]):
            self.assertTrue(s0 <= s1 and w0 <= w1, ice)
        o, o_lakes = ef.snowice_rows(*at, [(50, 9, 0), (49, 9, 0)], 51)
        self.assertTrue(all(w == 0 for _, _, w in o))
        self.assertEqual(o_lakes, (True, 0, 50))
        self.assertTrue(all(w >= 6 for _, _, w in ef.snowice_rows(*at, [(50, 0, 9), (49, 0, 9)], 51)[0]))
        got, lakes = ef.snowice_rows(*at, [(50, 9, 0), (49, 0, 9)], 51, None, ice)
        self.assertEqual((got, lakes), (ice, (True, -1, 0)), "the maps disagree")
        # a day without its map: what they said before, five days long; then the model's
        self.assertEqual(ef.snowice_rows(*at, [(52, 9, 0)], 53, o_lakes, o), (o, o_lakes))
        self.assertEqual(ef.snowice_rows(*at, [], 55, o_lakes, o), (o, o_lakes))
        self.assertEqual(ef.snowice_rows(*at, [], 56, o_lakes, o)[1], (True, -1, 0))
        # the same all day long
        g = np.vstack([f, f[:1]])
        self.assertEqual([ef.snowice_rows(g, u, u - 216, 1500, 3987, k, rows)[0] for u in (216, 227, 239)], [ice] * 3)
        for bad in ((f, 246, 0), (f, 239, 24)):
            with self.assertRaises(ValueError):
                ef.snowice_rows(*bad, 1500, 3987, k, rows)

    def test_map_pixels(self):
        ef = need()
        win = np.array([[1, 3, 3], [2, 4, 0]], np.uint8)
        at = [(10, 20), (10, 21), (10, 22), (11, 20), (11, 21), (9, 20), (12, 20), (10, 23), (10, 19)]
        r, c = (np.array(v, np.int64) for v in zip(*at))
        self.assertEqual(ef.snowice_ims(win, 10, 20, r, c, np.full(len(at), 183, np.int32)), (1, 2))
        self.assertEqual(ef.snowice_ims(win, 10, 20, r, c, np.array([2] + [183] * 8, np.int32)), (0, 2), "the sea")
        with self.assertRaises(ValueError):
            ef.snowice_ims(win, 10, 20, r, c[1:], np.zeros(len(at), np.int32))

    def test_ice_selftest(self):
        ef = need()
        a = ef.snowice_selftest(1, 24)
        self.assertEqual(a, ef.snowice_selftest(1, 24))
        self.assertEqual(a, ICE_SELFTEST, "write it into ICE_SELFTEST and snowice.rs GOLDEN, on both platforms alike")


class LookTest(unittest.TestCase):
    """The photos read an S1 table by the texel's aspect (the kernel's pole / equator runs) and never beyond a table's
    own relief when another table reaches the height."""

    def look(self, u, tables, idx, ci0=0, cj0=0, lat=40.0, lon=-89.0):
        ef = need()
        import snowcover
        n, g = u.shape[0], 9
        geo = (np.full((g, g), lat), np.full((g, g), lon), np.zeros((g, g)), np.full((g, g), 1e9), np.zeros((g, g)))
        t = np.zeros((len(tables), max(len(x) for x in tables), snowcover.S1_COLS), np.int32)
        counts = np.zeros((len(tables), 17), np.int32)
        for i, rows in enumerate(tables):
            t[i, :len(rows), :len(rows[0])] = rows     # (no lake ice)
            counts[i, 0] = len(rows)
        field = (0.25, ci0, cj0, np.array(idx, np.int32), t, counts)
        size = 1000.0
        return ef.SnowLook((-500.0, -500.0, size), (lat, lon), u.astype(np.float64), (-500.0, -500.0, size / (n - 1)),
                           geo, field, snowcover.PARAMS)

    def test_aspect_from_the_table(self):
        # 150-300 m: white facing the pole, bare facing the equator
        rows = [(0, 0, 0, 0, 0, 0), (150, 8, 3, 0, 0, 0), (300, 8, 3, 0, 0, 0), (450, 8, 3, 8, 3, 0)]
        n = 65
        v = np.linspace(100, 350, n)
        north = np.tile(v[:, None], (1, n))            # rising north: facing the equator (south)
        south = north[::-1].copy()                     # falling north: facing the pole
        ci, cj = int((-89.0 + 180) / 0.25), int((90 - 40.0) / 0.25)
        a = self.look(north, [rows], [[0]], ci, cj)
        b = self.look(south, [rows], [[0]], ci, cj)
        ys = np.array([0.0])
        xs = np.zeros(1)
        # the same height (225 m) on each slope: the middle of each grid
        ca = int(a.sample(xs, ys)[0][0])
        cb = int(b.sample(xs, ys)[0][0])
        self.assertGreater(cb, 200, "white facing the pole")
        self.assertLess(ca, 120, "barer facing the equator")

    def test_no_table_beyond_its_relief(self):
        # two cells side by side: a lowland one (rows to 300 m, bare) and a mountain one (white above 1,000 m); a texel
        # at 2,000 m on their border takes the mountain's table only (the lowland has no ground there)
        low = [(0, 0, 0, 0, 0, 0), (150, 0, 0, 0, 0, 0), (300, 0, 0, 0, 0, 0)]
        mtn = [(900, 0, 0, 0, 0, 0), (1050, 8, 4, 8, 4, 0), (3000, 8, 4, 8, 4, 0)]
        lat, lon = 40.0, -89.0
        ci, cj = int((lon + 180) / 0.25), int((90 - lat) / 0.25)
        # the texel on the cells' border: lon at the boundary between ci and ci + 1
        lon_b = (ci + 1) * 0.25 - 180.0
        u = np.full((9, 9), 2000.0)
        lk = self.look(u, [low, mtn], [[0, 1]], ci, cj, lat=(90 - (cj + 0.5) * 0.25), lon=lon_b)
        c = int(lk.sample(np.zeros(1), np.zeros(1))[0][0])
        self.assertGreater(c, 240, c)


class CoverTest(unittest.TestCase):
    """snowcover carries S1 tables to the look with their own key; W2's keys stay what they were."""

    def test_s1_field_through_snowcover(self):
        need()
        import importlib
        import geodesy
        import snowcover
        old = os.environ.get("BNE_WINTER")
        os.environ["BNE_WINTER"] = "on"
        try:
            importlib.reload(snowcover)
            sc = snowcover
            lat, lon = 39.875, -88.875          # (a cell's centre: its neighbours have no table)
            ci, cj = int((lon + 180) / 0.25), int((90 - lat) / 0.25)
            rows = ((0, 0, 0, 0, 0, 0), (150, 8, 3, 0, 0, 0), (300, 8, 3, 0, 0, 0), (450, 8, 3, 8, 3, 0))
            sc.set_provider(lambda s, w, n, e: sc.Field(0.25, cells={(ci, cj): sc.Table(rows, sc.NO_ROAD, 0)}))
            frame = geodesy.EnuFrame(lat, lon)
            sp = sc.spec_for_square(frame, -500, -500, 1000)
            self.assertIsNotNone(sp)
            self.assertEqual(sp.field[4].shape, (1, 4, 8))
            v = np.linspace(100, 350, 65)
            facing_eq = np.tile(v[:, None], (1, 65))
            facing_pole = facing_eq[::-1].copy()
            look = lambda u: sc.look(sp, frame, -500, -500, 1000, u, -500, -500, 1000 / 64)
            ce = int(look(facing_eq).sample(np.zeros(1), np.zeros(1))[0][0])
            cp = int(look(facing_pole).sample(np.zeros(1), np.zeros(1))[0][0])
            self.assertGreater(cp, 200)
            self.assertLess(ce, 120)
            # the same cover as a W2 table: another key
            sc.set_provider(lambda s, w, n, e: sc.Field(0.25, cells={(ci, cj): sc.Table(((150, 8, 3, 0),), sc.NO_ROAD,
                                                                                       0)}))
            self.assertNotEqual(sc.spec_for_square(frame, -500, -500, 1000).sig, sp.sig)
        finally:
            snowcover.set_provider(None)
            if old is None:
                os.environ.pop("BNE_WINTER", None)
            else:
                os.environ["BNE_WINTER"] = old
            importlib.reload(snowcover)


class FieldFakes:
    """A fake DEM, fake Open-Meteo answers and fake IMS windows for snowfield.SnowField."""

    T0 = 1768910400             # 2026-01-20 12:00 UTC

    class Dem:
        """A 3,500 m peak at (39.875, -105.125) on a 1,500 m plain."""

        def sample(self, la, lo, zoom):
            la, lo = np.broadcast_arrays(np.asarray(la, float), np.asarray(lo, float))
            d2 = ((la - 39.875) / 0.1) ** 2 + ((lo + 105.125) / 0.1) ** 2
            return (1500.0 + 2000.0 * np.exp(-d2)).astype(np.float32)

    def om(self, n, t, p, depth_m=0.0):
        times = [self.T0 - 3600 * (240 - i) for i in range(247)]
        h = {"time": times, "temperature_2m": [t] * 247, "dew_point_2m": [t - 3] * 247,
             "precipitation": [p] * 247, "snowfall_water_equivalent": [p * 0.7 if t < 0 else 0.0] * 247,
             "wind_speed_10m": [2.0] * 247, "shortwave_radiation": [150.0] * 247, "soil_temperature_0cm": [t] * 247,
             "snow_depth": [depth_m] + [0.0] * 246, "relative_humidity_2m": [70.0] * 247, "cloud_cover": [30.0] * 247}
        return [{"hourly": h, "elevation": 1500.0, "utc_offset_seconds": 0} for _ in range(n)]

    def field(self, t, p, ims_class, depth_m=0.0, cap=None, near_km=30.0, far_km=60.0):
        need()
        import tempfile
        import snowfield
        import urllib.parse
        self.calls = []
        self.now = self.T0

        def fetch_json(url, kind="background"):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            n = len(q["latitude"][0].split(","))
            self.calls.append(n)
            # (as Open-Meteo answers: the forecast hours count from the current one, which is the first of them)
            a, b = 240 - int(q["past_hours"][0]), 240 + int(q["forecast_hours"][0])
            return [dict(one, hourly={k: v[a:b] for k, v in one["hourly"].items()}) for one in self.om(n, t, p, depth_m)]

        def reader(_body, boxes):
            return [np.full((b[1] - b[0] + 1, b[3] - b[2] + 1), ims_class, np.uint8) for b in boxes]

        d = tempfile.mkdtemp(prefix="snowfield-test-")
        self.addCleanup(__import__("shutil").rmtree, d, True)
        old = (snowfield.NEAR_KM, snowfield.FAR_KM, snowfield.WEIGHT_CAP)
        snowfield.NEAR_KM, snowfield.FAR_KM = near_km, far_km
        if cap is not None:
            snowfield.WEIGHT_CAP = cap
        self.addCleanup(lambda: setattr(snowfield, "NEAR_KM", old[0]) or setattr(snowfield, "FAR_KM", old[1])
                        or setattr(snowfield, "WEIGHT_CAP", old[2]))
        return snowfield, snowfield.SnowField(self.Dem(), fetch_json, lambda url: b"ims", d,
                                              clock=lambda: self.now, ims_reader=reader)

    @staticmethod
    def run_ring(f, lat, lon, ring="near"):
        st = f.update(lat, lon, ring)
        return f.publish(st) if st is not None else []

    def gibs(self, f, viirs_bare=True):
        """GIBS answers: the colour map, a bare clear VIIRS day (NDSI 0 everywhere), no MODIS; IMS's file as given."""
        import io
        from PIL import Image
        cmap = (b'<ColorMaps><ColorMap><Entries><ColorMapEntry rgb="0,255,0" sourceValue="[0]"/>'
                b'<ColorMapEntry rgb="0,191,255" sourceValue="[250]"/></Entries></ColorMap></ColorMaps>')
        im = Image.new("P", (512, 512), 0)
        im.putpalette([0, 255, 0, 0, 191, 255] + [0] * (254 * 3))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        tile = buf.getvalue()
        f.fetch_bytes = lambda url: cmap if url.endswith(".xml") else tile if "VIIRS" in url else \
            None if "MODIS" in url else b"ims"


class FieldTest(FieldFakes, unittest.TestCase):
    """snowfield.SnowField (stage A glue) with the fakes. update() stages, publish() takes effect
    (snow.Service._publish on the event loop)."""

    def test_rings_nearest_first(self):
        import snowfield
        near, far = snowfield.rings(39.9, -105.1, 30.0, 60.0)
        self.assertEqual(near[0], snowfield.cell_of(39.9, -105.1))
        self.assertTrue(far)
        self.assertFalse(set(near) & {c for v in far.values() for c in v})

    def test_mild_and_bare_is_no_snow(self):
        sf, f = self.field(6.0, 0.0, 2)
        self.assertTrue(f.due(39.9, -105.1))
        changed = self.run_ring(f, 39.9, -105.1, "near") + self.run_ring(f, 39.9, -105.1, "far")
        self.assertIsNone(f.provider(39.0, -106.0, 41.0, -104.0))
        self.assertEqual(changed, [])
        self.assertEqual(len(self.calls), 2)        # (the near ring and the far ring: one request each)
        self.assertFalse(f.due(39.9, -105.1))

    def test_observed_snow_without_snowfall_is_thin_cover(self):
        sf, f = self.field(2.0, 0.0, 4)
        st = f.update(39.9, -105.1)
        # staged: nothing drawn changes until it is published
        self.assertIsNone(f.provider(39.0, -106.0, 41.0, -104.0))
        self.assertTrue(f.publish(st))
        fld = f.provider(39.0, -106.0, 41.0, -104.0)
        self.assertIsNotNone(fld)
        t = next(iter(fld.cells.values()))
        self.assertTrue(all(len(r) == 8 for r in t.rows))
        self.assertTrue(any(r[2] in (1, 2) for r in t.rows))
        # nothing to do again within the hour: no request
        n = len(self.calls)
        self.assertEqual(self.run_ring(f, 39.9, -105.1), [])
        self.assertEqual(len(self.calls), n)

    def cell_rows(self, sf, f):
        self.run_ring(f, 39.9, -105.1)
        return f.cells[sf.cell_of(39.9, -105.1)].table.rows

    def test_valley_open_and_alpine_lake_frozen_in_one_cell(self):
        sf, f = self.field(2.0, 0.0, 4)
        rows = self.cell_rows(sf, f)
        self.assertEqual(rows[0][6:], (0, 0), rows)
        self.assertEqual(rows[-1][6], 8, rows)
        self.assertTrue(0 < rows[-1][7] <= 8, rows)
        c = f.cells[sf.cell_of(39.9, -105.1)]
        self.assertEqual([r[1:] for r in c.ice], [r[6:] for r in rows], "published with the table, for the next hour")

    OPEN = staticmethod(lambda r, c: np.where((r + c) % 2, 1, 4))      # white land round open water

    def maps_of(self, f, days):
        """The IMS windows of f by day of January 2026: days[day] a class (or a class by window row and column: a
        function), no file for the others."""
        f.fetch_bytes = lambda url: next((b"%d" % d for d in days if f"ims2026{d:03d}_" in url), None)

        def reader(body, boxes):
            c = days[int(body)]
            return [c(*np.mgrid[b[0]:b[1] + 1, b[2]:b[3] + 1]).astype(np.uint8) if callable(c) else
                    np.full((b[1] - b[0] + 1, b[3] - b[2] + 1), c, np.uint8) for b in boxes]
        f.ims_reader = reader
        f.ims.clear()

    def test_one_missing_day_moves_no_wide_lake(self):
        sf, f = self.field(-6.0, 0.0, 0, depth_m=0.5)
        days = {18: self.OPEN, 19: self.OPEN}
        self.maps_of(f, days)
        om = f.fetch_json

        def later(url, kind="background"):          # (the same weather, up to the clock's hour)
            off = int(self.now - self.T0)
            return [dict(o, hourly=dict(o["hourly"], time=[t + off for t in o["hourly"]["time"]])) for o in om(url, kind)]
        f.fetch_json = later
        wide = lambda: {r[7] for r in self.cell_rows(sf, f)}
        c = lambda: f.cells[sf.cell_of(39.9, -105.1)]
        self.assertEqual((wide(), c().table.ice, c().lakes[:2]), ({0}, 1, (True, 0)))
        # the 20th's map never comes; the 21st's does, alone, then the 22nd's
        for hours, day in ((24, None), (24, 21), (24, 22)):
            self.now += hours * 3600.0
            if day is not None:
                days[day] = self.OPEN
            self.maps_of(f, days)
            self.assertEqual(wide(), {0}, day)
        # the host is down: the last answer for five days from its map, then the model's
        self.maps_of(f, {})
        for _ in range(4):
            self.now += 24 * 3600.0
            self.assertEqual(wide(), {0})
        self.now += 24 * 3600.0
        self.assertTrue(all(w > 0 for w in wide()), wide())

    def test_a_gap_between_the_maps(self):
        """The lakes take the newest two maps had; the snow's two-day rule only two days in a row."""
        sf, f = self.field(-6.0, 0.0, 0, depth_m=0.5)
        self.maps_of(f, {17: self.OPEN, 19: self.OPEN})
        seen = []
        real = f._counts
        f._counts = lambda cell, win, k0, n: seen.append(win is not None) or real(cell, win, k0, n)
        self.assertEqual({r[7] for r in self.cell_rows(sf, f)}, {0})
        self.assertEqual(set(zip(seen[::2], seen[1::2])), {(True, False)})
        del seen[:]
        self.maps_of(f, {18: self.OPEN, 19: self.OPEN})
        self.now += 3600.0
        self.cell_rows(sf, f)
        self.assertEqual(set(zip(seen[::2], seen[1::2])), {(True, True)})

    def test_a_lake_seen_open_past_its_cell(self):
        """A great lake's cell on the maps, open; the cells round it without a lake: the photos' ice in its middle, at
        its cell's edges and corners (snowlook.rs wide_ice) is the maps', and theirs the model's."""
        import geodesy
        import snowcover
        sf, f = self.field(-20.0, 0.0, 0, depth_m=0.5, near_km=45.0, far_km=46.0)
        f.dem = SimpleNamespace(sample=lambda la, lo, zoom: np.full(np.broadcast(la, lo).shape, 1500.0, np.float32))
        key = sf.cell_of(39.875, -105.125)
        s, w, n, e = sf.cell_box(*key)

        def lake(r, c):
            # (half of its cell's own pixels: the others are white land)
            pr, pc = fast._ef.snowobs_ims_pixels(*(a.ravel() for a in np.meshgrid(
                np.linspace(s + 0.02, n - 0.02, 60), np.linspace(w + 0.02, e - 0.02, 60))))
            at = {q for q in zip(pr.tolist(), pc.tolist()) if sum(q) % 2}
            return np.reshape([1 if q in at else 4 for q in zip(r.ravel().tolist(), c.ravel().tolist())], r.shape)
        self.maps_of(f, {18: lake, 19: lake})
        self.run_ring(f, 39.875, -105.125)
        t = {k: c.table for k, c in f.cells.items() if c.table is not None}
        around = [(key[0] + i, key[1] + j) for i in (-1, 0, 1) for j in (-1, 0, 1) if (i, j) != (0, 0)]
        self.assertEqual((t[key].ice, {r[7] for r in t[key].rows}), (1, {0}))
        self.assertEqual({t[k].ice for k in around}, {0})
        self.assertTrue(all(r[7] >= 6 for k in around for r in t[k].rows), "the model's, in hard frost")
        with mock.patch.multiple(snowcover, ON=True, MODE="real"), \
                mock.patch.object(snowcover, "_provider", f.provider), \
                mock.patch.object(snowcover, "_packs", None):
            field = f.provider(s, w, n, e)
            win = snowcover._window(field, s, w, n, e)
            self.assertEqual(sorted(set(win[5][:, 16].tolist())), [0, 1], "in the spec's counts, so in its key")

            def white(la, lo):
                """The mean of a lake 3 km wide at (la, lo), of dark water in the photo, all of the pack's water."""
                frame, size = geodesy.EnuFrame(la, lo), 3000.0
                wsh = (np.full((40, 40), 250, np.uint8), la + 0.08, lo - 0.08, 0.004, 250.0, 255)
                sp = snowcover.Spec(("snow", "x"), win, False, wsh=wsh)
                lk = snowcover.look(sp, frame, -1500.0, -1500.0, size, np.full((33, 33), 1500.0), -1500.0, -1500.0,
                                    size / 32)
                return float(lk.apply(np.full((64, 64, 3), (30, 40, 60), np.uint8)).mean())
            for la, lo in ((39.875, -105.125), (s + 0.01, -105.125), (39.875, e - 0.01), (n - 0.005, w + 0.005),
                           (s - 0.02, -105.125)):
                self.assertLess(white(la, lo), 40, (la, lo))
            self.assertGreater(white(s - 0.125, -105.125), 120, "in the middle of the cell without a lake")

    def shore(self, lake_snow, ims=1, land=4, near_km=45.0, size=3000.0):
        """A great lake's cell (its middle 40.125, -105.125) on the maps, open (ims 1) or frozen (3), its land lying snow
        lake_snow m deep (land: the maps' class of it); the cells round it white, in hard frost, without a lake on the
        maps. Returns (snowfield, the field, the lake cell's key, spec(la, lo), pic(la, lo)): the spec and the mean of a
        texture there that is all dark water, the pack's too. near_km 22: the lake's cell is in the far ring."""
        import geodesy
        import snowcover
        sf, f = self.field(-20.0, 0.0, 0, depth_m=0.5, near_km=near_km, far_km=46.0)
        f.dem = SimpleNamespace(sample=lambda la, lo, zoom: np.full(np.broadcast(la, lo).shape, 1500.0, np.float32))
        key = sf.cell_of(40.125, -105.125)
        s, w, n, e = sf.cell_box(*key)
        om = f.fetch_json

        def by_place(url, kind="background"):
            import urllib.parse
            la = [float(v) for v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["latitude"][0].split(",")]
            out = om(url, kind)
            for a, o in zip(la, out):
                if a > s:
                    o["hourly"]["snow_depth"] = [lake_snow] + o["hourly"]["snow_depth"][1:]
            return out
        f.fetch_json = by_place
        pr, pc = fast._ef.snowobs_ims_pixels(*(a.ravel() for a in np.meshgrid(
            np.linspace(s + 0.02, n - 0.02, 60), np.linspace(w + 0.02, e - 0.02, 60))))
        inside = set(zip(pr.tolist(), pc.tolist()))
        north = np.asarray(fast._ef.snowobs_ims_pixels(np.array([s]), np.array([-105.125]))[0])[0]

        def maps(r, c):
            near = np.reshape([(ims if sum(q) % 2 else land) if q in inside else 0 for q in
                               zip(r.ravel().tolist(), c.ravel().tolist())], r.shape)
            return np.where(near > 0, near, np.where(r < north, land, 4))
        self.maps_of(f, {18: maps, 19: maps})

        from tests.test_snowcover import LookTest
        patches = (mock.patch.multiple(snowcover, ON=True, MODE="real"),
                   mock.patch.object(snowcover, "_provider", f.provider),
                   mock.patch.object(snowcover, "_packs", LookTest.water_packs(
                       lambda la, lo: np.full(np.broadcast(la, lo).shape, 250))))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        at = lambda la, lo: (geodesy.EnuFrame(la, lo), -size / 2, -size / 2, size)
        spec = lambda la, lo=-105.125: snowcover.spec_for_square(*at(la, lo), roads=False)

        def pic(la, lo=-105.125, sp=None):
            sp = spec(la, lo) if sp is None else sp
            photo = np.full((64, 64, 3), (30, 40, 60), np.uint8)
            lk = snowcover.look(sp, *at(la, lo), np.full((33, 33), 1500.0), -size / 2, -size / 2, size / 32)
            out = None if lk is None else lk.apply(photo)
            return float((photo if out is None else out).mean())
        return sf, f, key, spec, pic

    EDGE = (40.08, 40.05, 40.03, 40.01, 39.99, 39.97)       # north to south over the lake cell's edge at 40.0

    def test_an_open_lake_without_snow_keeps_the_frost_next_door_out(self):
        """The maps' lake has no snow table (its own forcing has none, or the maps see its land bare): the renderer still
        knows that the maps see it open, on both sides of its cell's edge."""
        import snowcover
        for name, snow, land in (("no snow in its forcing", 0.0, 2), ("the maps see bare land", 0.05, 2)):
            sf, f, key, spec, pic = self.shore(snow, land=land)
            self.run_ring(f, 39.875, -105.125)
            self.assertFalse(snowcover._has_cover(f.cells[key].table), name)
            self.assertTrue(f.cells[key].lakes[:2] == (True, 0), name)
            south = f.cells[(key[0], key[1] + 1)]
            self.assertTrue(snowcover._has_cover(south.table) and all(r[7] >= 6 for r in south.table.rows), name)
            for la in self.EDGE:
                self.assertLess(pic(la), 45, (name, la))
            self.assertGreater(pic(39.875), 120, "a lake in the middle of the cell without one on the maps")

    def test_a_frozen_lake_without_snow_holds_past_its_edge(self):
        """... and seen frozen it is not opened by a mild cell next door that has the snow."""
        import snowcover
        sf, f, key, spec, pic = self.shore(0.0, ims=3, land=2)
        self.run_ring(f, 39.875, -105.125)
        self.assertFalse(snowcover._has_cover(f.cells[key].table))
        frozen = pic(39.98)
        south = f.cells[(key[0], key[1] + 1)]
        for k, c in f.cells.items():
            if k[1] > key[1] and c.table is not None:
                c.table = c.table._replace(rows=tuple(r[:6] + (0, 0) for r in c.table.rows))
        self.assertTrue(snowcover._has_cover(south.table))
        self.assertGreater(pic(39.98), 120)
        self.assertAlmostEqual(pic(39.98), frozen, delta=1.0)
        self.assertLess(pic(39.875), 45, "the middle of the cell next door: its own")

    def test_a_ring_that_comes_late(self):
        """The lake's cell is in the far ring: until it is in, nothing is known of a lake there, and the near ring's model
        ice is not drawn on it. Both orders of the rings end in the same specs and pictures, with and without snow in the
        lake's cell; a spec changes exactly when its picture does."""
        import snowcover
        for snow, land in ((0.5, 4), (0.0, 2)):
            ends = []
            for order in (("near", "far"), ("far", "near")):
                sf, f, key, spec, pic = self.shore(snow, land=land, near_km=22.0)
                self.run_ring(f, 39.875, -105.125, order[0])
                self.assertEqual(f.cells[key].made > 0, order[0] == "far")
                before = {la: (spec(la), pic(la)) for la in self.EDGE + (39.875,)}
                for la in self.EDGE:
                    self.assertLess(before[la][1], 45, (snow, order, la, "the first ring alone"))
                if order[0] == "near":
                    self.assertGreater(before[39.875][1], 120)
                old = f.provider(0, 0, 0, 0)
                changed = self.run_ring(f, 39.875, -105.125, order[1])
                self.assertIn(key if order[1] == "far" else (key[0], key[1] + 1), changed)
                new = f.provider(0, 0, 0, 0)
                end = {}
                for la, (sp, was) in before.items():
                    now, is_ = spec(la), pic(la)
                    if la in self.EDGE:
                        self.assertLess(is_, 45, (snow, order, la))
                    box = snowcover.box_of(__import__("geodesy").EnuFrame(la, -105.125), -1500.0, -1500.0, 3000.0)
                    same = snowcover.key_parts(sp) == snowcover.key_parts(now)
                    self.assertEqual(snowcover.look_changes(old, new, box, False), not same, (snow, order, la))
                    if same:
                        self.assertEqual(was, is_)
                    end[la] = (snowcover.key_parts(now), is_)
                ends.append(end)
            self.assertEqual(ends[0], ends[1], snow)

    def far_tiles(self, boxes):
        """A Server of far tiles over boxes {name: (south, west, north, east)}, its snow_changed the real one's."""
        import earthd
        where = {}
        srv = SimpleNamespace(tiles={}, near_visual="off", anchors={1: None}, hm={}, base_stale=set())
        for name, square in boxes.items():
            srv.tiles[1, name] = t = SimpleNamespace(material="m", texture="t", stale=False, tile=object())
            where[id(t.tile)] = square
        srv.tile_where = lambda anchor, tile: where[id(tile)]
        srv.retex_request = lambda ck, pump=True: None
        srv._retex_pump = lambda: None
        srv.snow_changed = lambda **k: earthd.Server.snow_changed(srv, **k)
        return srv

    @staticmethod
    def ground_of(sf, k, z):
        """A cell's map pixels (SnowField.provider's ground), all at z m."""
        s, w, n, e = sf.cell_box(*k)
        la, lo = np.meshgrid(np.linspace(s + 0.01, n - 0.01, 6), np.linspace(w + 0.01, e - 0.01, 6))
        return (np.full(la.size, z, np.int32),
                *(np.ascontiguousarray(np.round(a.ravel() * 1e5), np.int32) for a in (la, lo)))

    def placed(self, sf, f0, keys):
        """A field of the cells at these keys, none of them loaded."""
        f = sf.SnowField(None, None, None, f0.dir, clock=lambda: 1e9)
        for k in keys:
            s, w, n, e = sf.cell_box(*k)
            f.cells[k] = sf._Cell(k, ((s + n) / 2, (w + e) / 2))
        return f

    @staticmethod
    def within(sf, cells, box, large=False):
        """Is a texture's box within Server.snow_changed's reach of one of the cells? large False: a cell's pad alone."""
        import snowcover
        s, w, n, e = box
        e += 360.0 * (e < w)
        pad = (snowcover.FIELD_PAD_CELLS + 1) * sf.CELL_DEG
        if large:
            pad = max(pad, snowcover.RENDER_REACH * max(n - s, e - w))
        return any(s <= b[2] + pad and n >= b[0] - pad and w <= b[3] + pad + t and e >= b[1] - pad + t
                   for b in (sf.cell_box(*k) for k in cells) for t in (-360.0, 0.0, 360.0))

    def drawn_again(self, boxes, old, new, named):
        """The numbers of the boxes whose far tile, and those whose block photo, Server.snow_changed has drawn again for the
        cells publish() named (the real pre-filter and comparison; only the squares' boxes are given), and how many it
        compared."""
        import earthd
        import snowcover
        srv = self.far_tiles(dict(enumerate(boxes)))
        srv.near_visual, srv.photo_shown = "detail", {(1, i, 0): None for i in range(len(boxes))}
        listed, seen = set(), []
        real = snowcover.look_changes
        with mock.patch.object(earthd.Server, "_snow_tile_box", lambda _s, ck, tile: boxes[ck[1]]), \
                mock.patch.object(earthd.Server, "_snow_block_box", lambda _s, k: boxes[k[1]]), \
                mock.patch.object(earthd.Server, "_snow_roads_of", lambda *a: False), \
                mock.patch.object(earthd.Server, "_base_rec", lambda _s, k: SimpleNamespace(owed=False, drawn=None)), \
                mock.patch.object(earthd.Server, "_base_snow_list", lambda _s, k, rec: listed.add(k[1])), \
                mock.patch.object(snowcover, "look_changes", lambda *a: seen.append(1) or real(*a)):
            if named:       # (snow.Service._publish: nothing named, no call)
                srv.snow_changed(fields=(old, new), cells=named)
        return {i for (_, i), t in srv.tiles.items() if t.stale}, listed, len(seen)

    def test_a_late_bare_cell_moves_the_heights_of_the_lakes(self):
        """The review's witness (icemerge1.txt, P2-2): a cell with small lakes open at 900 m and half frozen at 1,200 m,
        none wide; the cell beside it comes in bare. Its ground tells how high the lakes of a texture over both can lie."""
        import snowcover
        need()
        sf, f0 = self.field(0.0, 0.0, 0)
        a = sf.cell_of(46.375, -87.375)
        b = (a[0] + 1, a[1])
        rows = ((900, 8, 4, 8, 4, 0, 0, 0), (1200, 8, 4, 8, 4, 0, 4, 0))
        s, w, n, e = sf.cell_box(*b)
        box = (s + 0.1, w - 0.01, s + 0.12, w + 0.01)
        for ice in (True, False):
            f = self.placed(sf, f0, (a, b))
            t = snowcover.Table(rows if ice else tuple(r[:6] + (0, 0) for r in rows), snowcover.NO_ROAD, 0)
            f.publish({"tables": {a: (t, [], 1500, None, 1e9, None, ([], None, self.ground_of(sf, a, 1500)))}})
            old = f.provider(0, 0, 0, 0)
            self.assertIsNone(old.lake_heights(*box))
            named = f.publish({"tables": {b: (None, [], 1500, None, 1e9, None, ([], None, self.ground_of(sf, b, 1500)))}})
            new = f.provider(0, 0, 0, 0)
            self.assertEqual(new.lake_heights(*box), (1200, 1800))
            self.assertEqual(snowcover.look_changes(old, new, box, False), ice)
            self.assertEqual(named, [b] if ice else [], "without ice nothing is named, as before")
            self.assertEqual(self.drawn_again([box], old, new, named)[:2], ({0}, {0}) if ice else (set(), set()))

    def test_every_texture_whose_ground_moved_is_drawn_again(self):
        """Random ground, ice by height and cells that come (with a table or bare), go or get another ground under an equal
        table: publish() and the real Server.snow_changed draw exactly the far tiles and block photos again whose look
        changed, up to ones many cells wide (they ask for ground farther off than a cell's pad), over the date line too."""
        import random
        import snowcover
        need()
        rnd = random.Random(11)
        sf, f0 = self.field(0.0, 0.0, 0)
        wrap = int(360 / sf.CELL_DEG)
        height, heights = lambda: rnd.choice((300, 900, 1500, 2100)), (0, 600, 1200, 1800)

        def table(ice):
            if rnd.random() < 0.3:
                return None
            pick = lambda: tuple(rnd.choice((0, 4, 8)) for _ in heights) if ice else (0,) * 4
            return snowcover.Table(tuple((z, 8, 4, 8, 4, 0, a, b) for z, a, b in zip(heights, pick(), pick())),
                                   snowcover.NO_ROAD, 0)
        moved, large, across = 0, 0, 0
        for turn in range(60):
            ice, lon = turn % 6 > 0, (-87.375, 179.875)[turn % 2]
            at = sf.cell_of(46.375, lon)
            keys = [((at[0] + i) % wrap, at[1] + j) for i in range(-15, 16) for j in range(-10, 11)]
            west, north = lon - 0.125 - 15 * 0.25, sf.cell_box(at[0], at[1] - 10)[2]
            f = self.placed(sf, f0, keys)
            # (one height everywhere but for the cells that move: else what one of them says is hidden by the others)
            base, kind = height(), {k: table(ice) for k in keys}
            staged = lambda k, z: (kind[k], [], 183, None, 1e9, None, ([], None, self.ground_of(sf, k, z)))
            some = rnd.sample(keys, rnd.choice((1, 1, 2, 5)))
            how = rnd.choice(("late", "gone", "ground"))
            f.publish({"tables": {k: staged(k, base) for k in keys if how != "late" or k not in some}})
            old = f.provider(0, 0, 0, 0)
            named = f.publish({"gone": some} if how == "gone" else {"tables": {k: staged(k, height()) for k in some}})
            new = f.provider(0, 0, 0, 0)
            self.assertLessEqual(set(named), set(some))
            if not ice and how == "ground":
                self.assertEqual(named, [], "no ice: nothing moved")
            boxes = []
            for _ in range(12):
                dx, dy = rnd.choice(((0.02, 0.02), (0.3, 0.2), (5.6, 1.5), (6.2, 3.0)))
                w, n = west + rnd.uniform(0, 7.75 - dx), north - rnd.uniform(0, 5.25 - dy)
                boxes.append((n - dy, (w + 180) % 360 - 180, n, (w + dx + 180) % 360 - 180))
            want = {i for i, b in enumerate(boxes) if snowcover.look_changes(old, new, b, False)}
            tiles, photos, compared = self.drawn_again(boxes, old, new, named)
            self.assertEqual((tiles, photos), (want, want), (turn, how, some))
            # (each compared once where the filter lets it through, and no other)
            self.assertEqual(compared, 2 * sum(self.within(sf, named, b, True) for b in boxes))
            moved += len(want)
            large += sum(not self.within(sf, some, boxes[i]) for i in want)
            across += sum(boxes[i][3] < boxes[i][1] for i in want)
        self.assertGreater(moved, 40)
        self.assertGreater(large, 0, "a texture no cell of the change is within a cell's pad of")
        self.assertGreater(across, 0, "a texture over the date line")

    def test_a_large_texture_asks_for_ground_past_a_cells_pad(self):
        """A cell gets another ground under an equal table, 0.55 deg off a texture 5.6 deg wide, which asks for the ground
        0.67 deg round it: drawn again, on each side of it and over the date line; 0.7 deg off it is not even compared."""
        import snowcover
        need()
        sf, f0 = self.field(0.0, 0.0, 0)
        wrap = int(360 / sf.CELL_DEG)
        table = snowcover.Table(tuple((z, 8, 4, 8, 4, 0, a, 0) for z, a in ((300, 0), (1200, 4), (2100, 8))),
                                snowcover.NO_ROAD, 0)
        for lon in (-87.375, 179.875):
            at = sf.cell_of(46.375, lon)
            keys = [((at[0] + i) % wrap, at[1] + j) for i in range(-16, 17) for j in range(-8, 9)]
            for side, off in ((side, off) for side in ("west", "east", "south", "north") for off in (0.55, 0.7)):
                f = self.placed(sf, f0, keys)
                staged = lambda k, z: (table, [], 183, None, 1e9, None, ([], None, self.ground_of(sf, k, z)))
                f.publish({"tables": {k: staged(k, 300) for k in keys}})
                old = f.provider(0, 0, 0, 0)
                step = {"west": (-13, 0), "east": (13, 0), "south": (0, 5), "north": (0, -5)}[side]
                k = ((at[0] + step[0]) % wrap, at[1] + step[1])
                w, n = lon - 2.8, 46.375 + 0.75
                south, north = sf.cell_box(*k)[::2]
                if side == "west":
                    w = lon - 13 * 0.25 + 0.125 + off
                elif side == "east":
                    w = lon + 13 * 0.25 - 0.125 - off - 5.6
                else:
                    n = north + off + 1.5 if side == "south" else south - off
                box = (n - 1.5, (w + 180) % 360 - 180, n, (w + 5.6 + 180) % 360 - 180)
                named = f.publish({"tables": {k: staged(k, 2100)}})
                new = f.provider(0, 0, 0, 0)
                self.assertEqual(named, [k])
                self.assertIsNotNone(old.lake_heights(*box))
                got = self.drawn_again([box], old, new, named)
                self.assertEqual(snowcover.look_changes(old, new, box, False), off < 0.6, (lon, side, off))
                self.assertEqual(got, ({0}, {0}, 2) if off < 0.6 else (set(), set(), 0), (lon, side, off))

    def test_a_late_bare_cell_beside_a_lake_seen_frozen(self):
        """Mild weather, no model ice anywhere: the near ring has a lake the maps saw frozen, the far ring brings in the
        cells round it, bare and without a lake. Until then nothing is known of a lake there and the ice keeps out
        (snowlook.rs wide_ice): publish() must name those cells, or the renders stay as dark as they were. Through
        Service._publish and Server.snow_changed: every texture whose key moved is made again."""
        import geodesy
        import snow
        import snowcover
        sf, f = self.field(0.4, 0.0, 0, near_km=22.0, far_km=60.0)
        f.dem = SimpleNamespace(sample=lambda la, lo, zoom: np.full(np.broadcast(la, lo).shape, 183.0, np.float32))
        near, far = sf.rings(46.375, -87.375, 22.0, 60.0)
        near, lake = set(near), sf.cell_of(46.375, -87.375)
        south = (lake[0], lake[1] + 1)
        self.assertTrue(lake in near and south not in near and any(south in v for v in far.values()))
        om = f.fetch_json

        def by_place(url, kind="background"):       # (snow in the near ring's cells alone)
            import urllib.parse
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            at = zip(*([float(v) for v in q[k][0].split(",")] for k in ("latitude", "longitude")))
            out = om(url, kind)
            for (la, lo), o in zip(at, out):
                if sf.cell_of(la, lo) in near:
                    o["hourly"]["snow_depth"] = [0.4] + o["hourly"]["snow_depth"][1:]
            return out
        f.fetch_json = by_place

        def pixels(k, m):
            s, w, n, e = sf.cell_box(*k)
            r, c = fast._ef.snowobs_ims_pixels(*(a.ravel() for a in np.meshgrid(
                np.arange(s + m, n - m, 0.004), np.arange(w + m, e - m, 0.004), indexing="ij")))
            return set(zip(np.asarray(r).tolist(), np.asarray(c).tolist()))
        white, ice = set().union(*(pixels(k, 0.004) for k in near)), pixels(lake, 0.05)

        def maps(r, c):
            return np.reshape([3 if q in ice and sum(q) % 3 else 4 if q in white else 2
                               for q in zip(r.ravel().tolist(), c.ravel().tolist())], r.shape)
        self.maps_of(f, {18: maps, 19: maps})
        from tests.test_snowcover import LookTest
        for p in (mock.patch.multiple(snowcover, ON=True, MODE="real"),
                  mock.patch.object(snowcover, "_provider", f.provider),
                  mock.patch.object(snowcover, "_packs", LookTest.water_packs(
                      lambda la, lo: np.full(np.broadcast(la, lo).shape, 240)))):
            p.start()
            self.addCleanup(p.stop)
        s, w, n, e = sf.cell_box(*south)
        squares = {(i, j): (geodesy.EnuFrame(n - 0.05 * j, w + 0.05 * i), -750.0, -750.0, 1500.0)
                   for i in range(-3, 9) for j in range(-2, 6)}
        srv = self.far_tiles(squares)
        look = lambda: {k: snowcover.key_parts(snowcover.spec_for_square(*q, roads=False, water=False))
                        for k, q in squares.items()}

        def pic(q):
            photo = np.full((32, 32, 3), (30, 40, 60), np.uint8)
            lk = snowcover.look(snowcover.spec_for_square(*q, roads=False, water=False), *q, np.full((33, 33), 183.0),
                                -750.0, -750.0, 1500.0 / 32)
            out = None if lk is None else lk.apply(photo)
            return float((photo if out is None else out).mean())
        snow.Service._publish(srv, f, f.update(46.375, -87.375, "near"))
        t = f.cells[lake].table
        self.assertEqual((t.ice, {r[7] for r in t.rows}), (1, {8}), "seen frozen")
        self.assertFalse(f.cells[south].made)
        self.assertTrue(all(r[7] == 0 for c in f.cells.values() if c.table is not None and not c.table.ice
                            for r in c.table.rows), "no model ice on wide lakes")
        before, edges = look(), [squares[-2, -1], squares[-1, 1]]
        was = [pic(q) for q in edges]
        for tile in srv.tiles.values():
            tile.stale = False
        changed = snow.Service._publish(srv, f, f.update(46.375, -87.375, "far"))
        self.assertTrue(f.cells[south].made and f.cells[south].table is None, "bare, no lake")
        now = look()
        moved = {k for k in squares if before[k] != now[k]}
        self.assertTrue(all(abs(pic(q) - v) > 10 for q, v in zip(edges, was)), "the lake's bays past its cell's edges")
        self.assertLessEqual({(-2, -1), (-1, 1)}, moved)
        self.assertIn(south, changed)
        self.assertEqual(moved - {k for (_, k), tile in srv.tiles.items() if tile.stale}, set())

    def test_publish_names_every_cell_that_shows(self):
        """Random tables, loads and drops: where a texture's look changes, a cell publish() names lies within
        snow_changed's reach of it (its pre-filter: another cell is never compared)."""
        import random
        import geodesy
        import snowcover
        from tests.test_snowcover import LookTest
        need()
        rnd = random.Random(7)
        sf, f0 = self.field(0.0, 0.0, 0)
        at = sf.cell_of(46.375, -87.375)
        keys = [(at[0] + i, at[1] + j) for i in range(-3, 4) for j in range(-3, 4)]
        pad = (snowcover.FIELD_PAD_CELLS + 1) * sf.CELL_DEG

        def table():
            if rnd.random() < 0.4:
                return None
            known, wide = rnd.randrange(2), rnd.choice((0, 0, 2, 6, 8))
            rows = tuple((z, 8, 4, 8, 4, 1, 8, wide) for z in (0, 150, 300))
            return snowcover.lake_table(rows) if known and rnd.random() < 0.25 else snowcover.Table(rows, snowcover.NO_ROAD, known)
        staged = lambda t: (t, [], 183, None, 1e9, None, ([], None, ()))
        moved = 0
        with mock.patch.multiple(snowcover, ON=True, MODE="real"), mock.patch.object(
                snowcover, "_packs", LookTest.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, 240))):
            for _ in range(80):
                f = sf.SnowField(None, None, None, f0.dir, clock=lambda: 1e9)
                kind = {k: table() for k in keys}
                for k in keys:
                    s, w, n, e = sf.cell_box(*k)
                    f.cells[k] = sf._Cell(k, ((s + n) / 2, (w + e) / 2))
                first = [k for k in keys if rnd.random() < rnd.choice((0.3, 0.6, 0.9))]
                f.publish({"ring": "near", "tables": {k: staged(kind[k]) for k in first}})
                old = f.provider(0, 0, 0, 0)
                late = [k for k in keys if k not in first]
                late = rnd.sample(late, min(len(late), rnd.choice((1, 2, 40))))
                gone = [k for k in first if rnd.random() < 0.05] if rnd.random() < 0.3 else []
                named = [sf.cell_box(*k) for k in f.publish(
                    {"ring": "far", "tables": {k: staged(kind[k]) for k in late}, "gone": gone})]
                new = f.provider(0, 0, 0, 0)
                for _ in range(8):
                    frame = geodesy.EnuFrame(46.375 + rnd.uniform(-0.3, 0.3), -87.375 + rnd.uniform(-0.3, 0.3))
                    s, w, n, e = box = snowcover.box_of(frame, -750.0, -750.0, 1500.0)
                    if snowcover.look_changes(old, new, box, False):
                        moved += 1
                        self.assertTrue(any(s <= b[2] + pad and n >= b[0] - pad and w <= b[3] + pad and e >= b[1] - pad
                                            for b in named), (box, late, gone))
        self.assertGreater(moved, 100)

    def test_the_maps_beat_the_model_on_wide_lakes(self):
        # (0: no map there; 1 open water, 3 ice: the lakes' pixels only)
        ice = {}
        for name, cls in (("none", 0), ("open", 1), ("ice", 3)):
            sf, f = self.field(-6.0, 0.0, cls, depth_m=0.5)
            ice[name] = [r[6:] for r in self.cell_rows(sf, f)]
        self.assertTrue(all(w > 0 for _s, w in ice["none"]), ice)
        self.assertTrue(all(w == 0 for _s, w in ice["open"]), ice)
        self.assertTrue(all(w >= 6 for _s, w in ice["ice"]), ice)
        self.assertEqual([s for s, _w in ice["open"]], [s for s, _w in ice["none"]], "the small ones: the model's")
        # one day open, the other frozen: the model
        sf, f = self.field(-6.0, 0.0, 0, depth_m=0.5)
        days = []

        def reader(_body, boxes):
            days.append(1)
            return [np.full((b[1] - b[0] + 1, b[3] - b[2] + 1), 1 if len(days) == 1 else 3, np.uint8) for b in boxes]
        f.ims_reader = reader
        self.assertEqual([r[6:] for r in self.cell_rows(sf, f)], ice["none"])
        self.assertEqual(len(days), 2)

    def dry_frost(self, frost, minute=0):
        """ice(now, lost, null, late): the lakes' ice of the anchor's cell in a field that starts at now, nothing known
        before. A dry, bare land at -0.05 degC (at 1,500 m) but for one hour of -40 degC, frost (its time). lost: hours that
        are in no answer; null: hours answered without values; late: the weather comes that many seconds later. minute: the
        records stand that many seconds past the hour (the one that holds now is among them)."""
        import urllib.parse
        sf, f = self.field(0.0, 0.0, 2, cap=1e9, near_km=10.0, far_km=11.0)

        def ice(now, lost=(), null=(), late=0):
            def fetch_json(url, kind="background"):
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                h0 = int(now // 3600) * 3600
                h0 += minute - 3600 * (minute > now - h0)
                times = [h0 + 3600 * k for k in range(-int(q["past_hours"][0]), int(q["forecast_hours"][0]))]
                times = [t for t in times if t not in lost]
                of = lambda v: [None if t in null else v(t - late) for t in times]
                t2m = of(lambda t: -40.0 if t == frost else -0.05)
                h = {"time": times, "temperature_2m": t2m, "dew_point_2m": t2m, "soil_temperature_0cm": t2m,
                     **{k: of(lambda t: 0.0) for k in ("precipitation", "snowfall_water_equivalent", "snow_depth",
                                                       "shortwave_radiation", "wind_speed_10m", "cloud_cover")}}
                return [{"hourly": h, "elevation": 1500.0, "utc_offset_seconds": 0}
                        for _ in q["latitude"][0].split(",")]
            self.now, f.fetch_json = now, fetch_json
            f.cells, f.refreshed, f.fcache = {}, {}, {}
            self.run_ring(f, 39.9, -105.1)
            return f.cells[sf.cell_of(39.9, -105.1)].ice
        return ice

    def test_a_missing_hour_moves_no_lake_during_the_day(self):
        """tq728: the ice's 216 hours end at the last midnight whatever hour of the day is missing in the answer, and
        begin 215 before it whatever is missing earlier: an hour that is not there is an hour without values. Counted in
        records the window lay an hour early: one of -40 degC came in at its start, or dropped out at its end."""
        day, hour = self.T0 - 12 * 3600, 3600
        for frost in (-216, -23):
            ice = self.dry_frost(day + frost * hour)
            want = ice(day)
            self.assertNotEqual(ice(day, late=hour), want, "(an hour's shift shows)")
            for h in range(24):
                with self.subTest(frost=frost, missing="none", hour=h):
                    self.assertEqual(ice(day + h * hour), want)
            for h in (15, 23):
                for k in range(1, h + 1):
                    with self.subTest(frost=frost, missing=k, hour=h):
                        self.assertEqual(ice(day + h * hour, lost=[day + k * hour]), want)
            # midnight's own, one before it, and four: the same all day long
            for lost in ((0,), (-1,), (-100,), (-215,), (-9, -50, -51, -120)):
                lost = [day + k * hour for k in lost]
                null = ice(day, null=lost)
                for h in (0, 1, 2, 12, 23):
                    with self.subTest(frost=frost, missing=[(t - day) // hour for t in lost], hour=h):
                        self.assertEqual(ice(day + h * hour, lost=lost), null)

    def test_whole_answers_give_the_ice_of_the_day_by_the_clock(self):
        """every_hour changes nothing where no hour is missing and the records stand on the hour, in an answer that begins
        late too. Where they stand at half past (India) or at a quarter to (Nepal) the day is still the clock's: the ice is
        that of the records up to the last one at or before the last midnight UTC, cut here by their times alone and
        handed to the kernel as a day that has just begun."""
        import snow
        import snowfield as sf
        ef, r = need(), np.random.default_rng(728)
        k, rows, _st, _runs = ef.snowfield_table(window([(246, 200, 0, 0)]), 239, 1500, 3987, 1500, 3500, [(1500, 0)])
        seen = set()
        for minute in (0, 1800, 2700):
            for h in range(24):
                for past in (240, 200, 60, 20):
                    now = self.T0 + 3600 * h + 60 * int(r.integers(60))
                    hour = now // 3600 * 3600
                    times = [hour + minute + 3600 * i for i in range(-past, 7)]
                    recs = np.full((len(times), NF), MISSING, np.int32)
                    recs[:, F["t"]] = r.integers(-900, 500) + r.integers(-800, 800, len(times))
                    recs, times, upto = sf.window(recs, times, now)
                    self.assertEqual(upto, snow.hour_index(times, now))
                    full, row, at = sf.every_hour(recs, times, now)
                    self.assertEqual((at, full.shape), (hour, (sf.PAST_H + 1, NF)))
                    new = ef.snowice_rows(full, row, at // 3600 % 24, 1500, 3987, k, rows)
                    n = sum(t <= now // 86400 * 86400 for t in times)       # (the records of the days before, midnight's too)
                    want = ef.snowice_rows(np.ascontiguousarray(recs[:n]), max(n - 1, 0), 0, 1500, 3987, k, rows)
                    self.assertEqual(new, want, (minute, h, past))
                    if minute == 0:     # (as before every_hour: counted in records from the current one)
                        self.assertEqual(new, ef.snowice_rows(recs, upto, times[upto] // 3600 % 24, 1500, 3987, k, rows))
                    seen.add(tuple(new[0]))
        self.assertGreater(len(seen), 50)

    def test_the_day_turns_at_midnight_where_the_records_stand_at_half_past(self):
        """The review of a404723ac: with records at :30 the ice's hours ended at the last 00:30, so the lakes moved at 01:00
        UTC. They end with the last record at or before midnight, all day long: an hour of -40 degC as many records before
        that one as before midnight's own where the records stand on the hour gives the same ice, at every hour of the day
        (one record before the first of the 216, the first, 23 before the last, the last, and the one after it, which
        is not the day's)."""
        day, hour = self.T0 - 12 * 3600, 3600
        wants = {}
        for back in (-216, -215, -23, 0, 1):
            want = wants[back] = self.dry_frost(day + back * hour)(day)
            for minute in (1800, 2700):
                ice = self.dry_frost(day + (back - 1) * hour + minute, minute)
                for h in (0, 1, 2, 13, 23):
                    with self.subTest(back=back, minute=minute, hour=h):
                        self.assertEqual(ice(day + h * hour + 600), want)
        self.assertEqual(wants[-216], wants[1], "(no frost in the day's hours)")
        for back in (-215, -23):
            self.assertNotEqual(wants[back], wants[1], "(the frost of the first and of the 23rd hour before the last shows)")

    def test_one_update_has_one_day(self):
        """The review of a404723ac: an update that began before midnight read the clock again for each cell's lakes, so the
        maps' last word (kept five days) was still good for the first cells and too old for the rest, in one field. The day
        is the update's own, for all of them."""
        import datetime
        sf, f = self.field(2.0, 0.0, 2, cap=1e9, near_km=30.0, far_km=31.0)
        self.run_ring(f, 39.9, -105.1)
        cells = [c for c in f.cells.values() if c.table is not None or c.lakes]
        self.assertGreater(len(cells), 3)
        self.now = self.T0 + 12 * 3600 - 30         # (half a minute before midnight)
        day = datetime.datetime.fromtimestamp(self.now, datetime.timezone.utc).date().toordinal()
        for c in f.cells.values():
            c.lakes, c.ice = (True, 1, day - 5), []
        real, calls = f._lake_ice, []

        def lake_ice(cell, _maps, *a):
            calls.append(cell.key)
            got = real(cell, [], *a)                # (no map had: the last word counts, while it is not too old)
            self.now = self.T0 + 12 * 3600 + 30     # (midnight passes while the first cell is made)
            return got
        f._lake_ice = lake_ice
        self.run_ring(f, 39.9, -105.1)
        self.assertGreater(len(calls), 3)
        self.assertEqual({f.cells[k].lakes for k in calls}, {(True, 1, day - 5)})

    def test_a_failed_ring_keeps_the_lakes_ice(self):
        sf, f = self.field(2.0, 0.0, 4)
        rows = self.cell_rows(sf, f)
        c = f.cells[sf.cell_of(39.9, -105.1)]
        ice = list(c.ice)

        def down(url, kind="background"):
            raise OSError("down")
        f.fetch_json = down
        self.now += 3600.0
        self.assertEqual(self.run_ring(f, 39.9, -105.1), [])
        self.assertEqual((c.table.rows, c.ice), (rows, ice))

    def test_a_clear_satellite_day_overrules_ims(self):
        """IMS white everywhere, the clear VIIRS day before (GIBS) bare: no snow (the clear-satellite rule)."""
        sf, f = self.field(2.0, 0.0, 4)
        self.gibs(f)
        self.run_ring(f, 39.9, -105.1, "near")
        self.assertIsNone(f.provider(39.0, -106.0, 41.0, -104.0))
        # the far ring reads IMS alone: white there
        self.run_ring(f, 39.9, -105.1, "far")
        fld = f.provider(39.0, -106.0, 41.0, -104.0)
        self.assertIsNotNone(fld)
        self.assertTrue(all(f.cells[k].far for k in fld.cells))

    def test_far_to_near_takes_the_clear_day(self):
        """Codex on 70e2880b: a far cell that comes into the near ring takes the near tier both ways (its ground
        again from the near zoom, the clear day read): white by IMS while far, bare by the clear VIIRS day once near."""
        sf, f = self.field(2.0, 0.0, 4)
        self.gibs(f)
        self.run_ring(f, 39.9, -105.1, "near")
        self.run_ring(f, 39.9, -105.1, "far")
        x = next(k for k, c in f.cells.items() if c.far and c.table is not None)
        far_ground = f.cells[x].ground
        s_, w_, n_, e_ = sf.cell_box(*x)
        lat, lon = 0.5 * (s_ + n_), 0.5 * (w_ + e_)
        self.now += 3600.0          # (the next hour: the near ring due round the new anchor)
        self.run_ring(f, lat, lon, "near")
        self.assertFalse(f.cells[x].far)
        self.assertIsNot(f.cells[x].ground, far_ground)
        self.assertIsNone(f.cells[x].table, "the clear day moved the snowline: bare")
        # and back out to the far ring: far again, IMS's white
        self.now += 7 * 3600.0
        self.run_ring(f, 39.9, -105.1, "near")
        self.run_ring(f, 39.9, -105.1, "far")
        self.assertTrue(f.cells[x].far)
        self.assertIsNotNone(f.cells[x].table)

    def test_bare_two_days_vetoes_model_snow(self):
        sf, f = self.field(-3.0, 0.0, 2, depth_m=0.3)
        self.run_ring(f, 39.9, -105.1, "near")
        self.run_ring(f, 39.9, -105.1, "far")
        self.assertIsNone(f.provider(39.0, -106.0, 41.0, -104.0))

    def test_weight_cap_defers_until_the_day_refills(self):
        sf, f = self.field(2.0, 0.0, 4, cap=1.0)
        self.assertIsNone(f.update(39.9, -105.1, "near"))
        self.assertIsNone(f.update(39.9, -105.1, "far"))
        self.assertEqual(self.calls, [])
        # both held back until the next UTC midnight: not due on every pose meanwhile
        self.assertFalse(f.due(39.9, -105.1))
        self.now = (self.now // 86400 + 1) * 86400 + 60
        self.assertTrue(f.due(39.9, -105.1))

    def test_the_clock_set_back_asks_once(self):
        """Over the start of an hour and on again: each ring once a step, none again at the next pose; the hour come
        back to needs no request."""
        sf, f = self.field(2.0, 0.0, 4)
        rounds = []
        for step in (0, -2, 1, -3 * 3600, 5, -3 * 86400, 9):
            self.now = self.T0 + step
            n = len(self.calls)
            for ring in ("near", "far"):
                self.run_ring(f, 39.9, -105.1, ring)
            self.assertFalse(f.due(39.9, -105.1), step)
            self.assertEqual({k[1] for k in f.refreshed.values()} - {f._slot("near"), f._slot("far")}, set())
            rounds.append(len(self.calls) - n)
        self.assertEqual(rounds[2], 0)
        self.assertLessEqual(max(rounds), 3, "core, rest and far")

    def test_the_clock_set_back_ends_a_wait(self):
        """A ring held back until a time of the clock that was wrong (by days: requests fail then) is due at once."""
        for cap in (None, 1.0):                     # (the request failed; the day's weight is used up)
            sf, f = self.field(2.0, 0.0, 4, cap=cap)
            fetch, f.fetch_json = f.fetch_json, unittest.mock.Mock(side_effect=OSError("certificate not yet valid"))
            for ring in ("near", "far"):
                self.assertIsNone(f.update(39.9, -105.1, ring))
            self.assertFalse(f.due(39.9, -105.1))
            self.now += 5
            self.assertFalse(f.due(39.9, -105.1))
            sf.WEIGHT_CAP, f.fetch_json = 9500.0, fetch
            self.now -= 3 * 86400
            self.assertTrue(f.due(39.9, -105.1), cap)
            for ring in ("near", "far"):
                self.run_ring(f, 39.9, -105.1, ring)
            self.assertIsNotNone(f.provider(39.0, -106.0, 41.0, -104.0))
            self.assertFalse(f.due(39.9, -105.1))

    def test_the_clock_set_back_drops_its_tables(self):
        """Tables of days ahead go like those of days ago, whether or not their request succeeds."""
        sf, f = self.field(2.0, 0.0, 4)
        for ring in ("near", "far"):
            self.run_ring(f, 39.9, -105.1, ring)
        self.assertIsNotNone(f.provider(39.0, -106.0, 41.0, -104.0))
        f.fetch_json = unittest.mock.Mock(side_effect=OSError("offline"))
        self.now -= 3600
        self.run_ring(f, 39.9, -105.1)
        self.assertIsNotNone(f.provider(39.0, -106.0, 41.0, -104.0))
        self.now -= 3 * 86400
        self.run_ring(f, 39.9, -105.1)
        self.assertIsNone(f.provider(39.0, -106.0, 41.0, -104.0))

    def stationary_day(self, lat, lon):
        """A day of poses every 10 min at (lat, lon) with the production rings and cap: (the field, requests by group
        (core, rest, far) as location counts, the anchor cell's table times)."""
        import snowfield
        sf, f = self.field(2.0, 0.0, 2, near_km=snowfield.NEAR_KM, far_km=snowfield.FAR_KM)
        near, far = sf.rings(lat, lon, sf.NEAR_KM, sf.FAR_KM)
        n_core, n_rest, n_far = min(sf.CORE_CELLS, len(near)), max(0, len(near) - sf.CORE_CELLS), len(far)
        self.assertEqual(len({n_core, n_rest, n_far}), 3, "the groups' sizes tell their requests apart")
        day0 = (self.T0 // 86400) * 86400
        anchor = sf.cell_of(lat, lon)
        made = []
        for step in range(144):
            self.now = day0 + 30 + step * 600
            for ring in ("near", "far"):
                if f.due(lat, lon):
                    self.run_ring(f, lat, lon, ring)
            c = f.cells.get(anchor)
            if c is not None and (not made or made[-1] != c.made):
                made.append(c.made)
        groups = {"core": [x for x in self.calls if x == n_core], "rest": [x for x in self.calls if x == n_rest],
                  "far": [x for x in self.calls if x == n_far]}
        return sf, f, groups, made, (n_core, n_rest, n_far), day0

    def test_a_stationary_alpine_day_stays_under_the_cap(self):
        """Codex on 70e2880b: at 46.5 N 10.5 E the real rings (48 near cells, ~90 far points) every 10 min for a day:
        under the day's weight cap; the anchor's nearest cells hourly, the rest of the near ring every 3 h, the far ring
        every 6 h; forcing reused within its slot (a move inside the hour asks only for the new points)."""
        sf, f, groups, made, (n_core, n_rest, n_far), day0 = self.stationary_day(46.5, 10.5)
        self.assertLessEqual(f.weight_day[1], sf.WEIGHT_CAP)
        self.assertEqual(len(groups["core"]), 24)
        self.assertEqual(len(groups["rest"]), 8)
        self.assertEqual(len(groups["far"]), 4)
        self.assertEqual(len(made), 24, "the anchor's table made every hour")
        # a move within the hour into the next cell asks only for the new points
        n0 = len(self.calls)
        self.run_ring(f, 46.5, 10.75, "near")
        self.assertLess(sum(self.calls[n0:]), n_core + n_rest, self.calls[n0:])

    def test_a_stationary_day_at_tromso_keeps_the_anchor_hourly(self):
        """Codex on a656188c: at Tromso (69.65 N, 18.96 E) the near ring has 96 cells (2,765 a day hourly): with the
        production cap the anchor and its nearest cells are refreshed every hour all day, the rest of the near ring and
        the far ring as the reserve allows, the day under the cap."""
        sf, f, groups, made, (n_core, n_rest, n_far), day0 = self.stationary_day(69.65, 18.96)
        self.assertGreaterEqual(n_core + n_rest, 90)
        used = f.weight_day[1]
        self.assertLessEqual(used, sf.WEIGHT_CAP, f"{used}")
        self.assertEqual(len(groups["core"]), 24, "the core's request every hour")
        self.assertEqual(len(made), 24, "the anchor's table made every hour")
        self.assertTrue(all(m - day0 < (i + 1) * 3600 for i, m in enumerate(made)), "each in its own hour")
        self.assertGreaterEqual(len(groups["rest"]), 1)
        print(f"  (Tromso: {used:.1f} weighted calls; core {len(groups['core'])} x {n_core}, rest "
              f"{len(groups['rest'])} x {n_rest}, far {len(groups['far'])} x {n_far})")

    def test_a_refresh_replaces_an_expired_snowy_table(self):
        """Codex on a656188c: a kept cell whose table is past TABLE_TTL_S, refreshed in the same update: the fresh
        table is published (it was dropped as expired, then its replacement skipped: snow vanished as it came in)."""
        sf, f = self.field(2.0, 0.0, 4)
        self.run_ring(f, 39.9, -105.1, "near")
        k = sf.cell_of(39.9, -105.1)
        fresh = f.cells[k].table
        self.assertIsNotNone(fresh)
        import snowcover
        old = snowcover.Table(((1500, 8, 6, 8, 6, 3),), snowcover.NO_ROAD, 0)
        f.cells[k].table, f.cells[k].made = old, self.now - sf.TABLE_TTL_S - 60
        self.now += 3600.0
        st = f.update(39.9, -105.1, "near")
        self.assertIn(k, st["gone"])
        self.assertIn(k, st["tables"])
        changed = f.publish(st)
        self.assertIn(k, changed)
        self.assertIn(k, f.cells)
        self.assertEqual(f.cells[k].table, fresh)
        self.assertIn(k, f.provider(39.0, -106.0, 41.0, -104.0).cells)
        # an expired cell that is not refreshed (its forcing failed) goes
        f.cells[k].made = self.now - sf.TABLE_TTL_S - 60
        st = {"ring": "near", "key": None, "tables": {}, "gone": [k]}
        self.assertIn(k, f.publish(st))
        self.assertNotIn(k, f.cells)


class RoadShareTest(FieldFakes, unittest.TestCase):
    """The near cells' road shares (snowfield.SnowField._road_shares, settle_roads): a plowed main road is not drawn as
    white as the fields. The anchor's own cell has the fake DEM's peak: its roads are at its white land's median."""

    AT = (39.9, -105.1)

    def setUp(self):
        need()
        import snow
        import snowroad
        from unittest import mock
        self.regimes = []
        for p in (mock.patch.object(snowroad, "ON", True),
                  mock.patch.object(snow, "regime_lookup", lambda la, lo: self.regimes.append((la, lo)) or (2, True))):
            p.start()
            self.addCleanup(p.stop)

    def om(self, n, t, p, depth_m=0.0):
        """Dry at t but for about 15 cm of snow (16 mm of water in 8 h) that ended a day before T0, in the 240 + 6 h
        round the present clock (and past them, for a request that asks for more)."""
        h0, n_h = int(self.now // 3600) * 3600, 260
        times = [h0 - 3600 * (240 - i) for i in range(n_h)]
        fell = [2.0 if self.T0 - 32 * 3600 <= x < self.T0 - 24 * 3600 else 0.0 for x in times]
        h = {"time": times, "temperature_2m": [t] * n_h, "dew_point_2m": [t - 3] * n_h, "precipitation": fell,
             "snowfall_water_equivalent": fell, "wind_speed_10m": [2.0] * n_h, "shortwave_radiation": [50.0] * n_h,
             "soil_temperature_0cm": [t] * n_h, "snow_depth": [0.0] * n_h, "relative_humidity_2m": [70.0] * n_h,
             "cloud_cover": [90.0] * n_h}
        return [{"hourly": h, "elevation": 1500.0, "utc_offset_seconds": 0} for _ in range(n)]

    def white(self, **kw):
        return self.field(-3.0, 0.0, 4, **kw)

    def fixed(self, f, **slots):
        """The field's raw shares from here on: every class' lanes 0 0 5 6 8 but for the slots given (s0=.. s14=..);
        returns what a table takes of them."""
        import snowfield
        v = [0, 0, 5, 6, 8] + [0, 0, 2, 2, 6] + [5, 5, 8, 8, 8]
        for k, x in slots.items():
            v[int(k[1:])] = x
        f._road_shares = lambda *a: tuple(v)
        return tuple(snowfield.ROAD_SNAP[x] for x in v)

    def hour(self, f, at=None, dt=3600.0):
        self.now += dt
        return self.run_ring(f, *(at or self.AT), "near")

    def test_plowed_main_roads_are_not_as_white_as_the_fields(self):
        sf, f = self.white()
        self.run_ring(f, *self.AT)
        k = sf.cell_of(*self.AT)
        t = f.cells[k].table
        self.assertTrue(all(r[1] == 8 and r[3] == 8 for r in t.rows if r[0] >= 1500), t.rows)
        import snowcover
        road = snowcover.road_slots(t.road)
        self.assertLessEqual(road[0], 1, road)
        self.assertGreater(road[4], road[0], road)
        self.assertEqual(len(t.road), 15)
        s, w, n, e = sf.cell_box(*k)
        self.assertIn((0.5 * (s + n), 0.5 * (w + e)), self.regimes, "the regime at the cell's centre")

    def test_the_shares_are_the_single_tables(self):
        """The one-table path's shares (snow.message, w2_table) at the cell's median ground (all of it white here), each
        at its coarse level."""
        import snow
        import snowcover
        import snowroad
        from unittest import mock
        for on in (True, False):        # (BNE_WINTER_ROADS=off: the lanes' share for every zone)
            with mock.patch.object(snowroad, "ON", on):
                sf, f = self.white()
                self.run_ring(f, *self.AT)
                c = f.cells[sf.cell_of(*self.AT)]
                z = np.sort(c.ground[0][c.ground[0] > 0])
                recs, times, z_cell, _ = snow.records(self.om(1, -3.0, 0.0)[0])
                raw = {}
                snow.message(recs, 240, times[240], *c.point, int(z[z.size // 2]), z_cell, 2, raw=raw)
                want = snow.w2_table(raw, [-1] * 8)[1]
                self.assertEqual(len(want), 15 if on else 5)
                self.assertEqual(list(c.table.road), [sf.ROAD_SNAP[v] for v in snowcover.road_slots(want)])

    def test_the_roads_see_the_sixth_hour(self):
        """The road crews' look-ahead (snow.rs SNOW_LOOKAHEAD) has all its hours in the field's own forcing."""
        import weather
        sf, f = self.white()
        seen, real = set(), f._road_shares
        f._road_shares = lambda c, rows, recs, times, upto, z: \
            seen.add((len(recs) - 1 - upto, (times[-1] - times[upto]) // 3600)) or real(c, rows, recs, times, upto, z)
        self.run_ring(f, *self.AT)
        self.assertEqual(seen, {(weather.SNOW_AHEAD_H,) * 2})

    def test_the_rest_cells_see_the_sixth_hour_to_their_slots_end(self):
        """The near ring's outer cells reuse a forcing for REFRESH_REST_S: in its last hour the look-ahead still has its
        hours, and the longer request weighs the same."""
        import weather
        sf, f = self.white(near_km=70.0, far_km=80.0)
        ahead, real = [], f._road_shares
        f._road_shares = lambda c, rows, recs, times, upto, z: \
            ahead.append((times[-1] - times[upto]) // 3600) or real(c, rows, recs, times, upto, z)
        self.assertEqual(self.now % sf.REFRESH_REST_S, 0, "a slot's first hour")
        self.run_ring(f, *self.AT)
        for _ in range(2):
            self.hour(f)
        self.assertEqual(self.calls[1:], [self.calls[1]] + [sf.CORE_CELLS] * 2, "the rest asked once a slot")
        self.assertEqual(len(ahead), 3 * sum(not c.far for c in f.cells.values()))
        self.assertGreaterEqual(min(ahead), weather.SNOW_AHEAD_H)
        self.assertEqual(sf.om_weight(1, hours=240 + max(ahead) + 1), sf.om_weight(1))

    def test_a_reused_forcing_replays_the_hours_a_fresh_one_does(self):
        """A rest cell's forcing asked at 12:00 and used again at 13:00 and 14:00: every evaluation, the ground's and the
        roads', starts PAST_H hours before its own, as the core's fresh ones (from the older record a road took the seed
        of another hour: Codex, tq712). The model's depth differs in each of the first hours, so each seed tells its own."""
        import snow
        from unittest import mock
        sf, f = self.white(near_km=70.0, far_km=80.0)
        depth = {self.T0 - 3600 * h: d for h, d in ((240, None), (239, 0.1), (238, 0.4))}
        base = self.om

        def om(n, *a):
            got = base(n, *a)
            for one in got:
                h = one["hourly"]
                h["snow_depth"] = [depth.get(t, 0.0) for t in h["time"]]
            return got
        self.om = om
        roads, grounds, seeds = [], [], []
        real, table = f._road_shares, sf.fast._ef.snowfield_table
        f._road_shares = lambda c, rows, recs, times, upto, z: \
            roads.append((upto, times[0], int(recs[0, F["depth"]]))) or real(c, rows, recs, times, upto, z)

        def ground(recs, upto, z_cell, lat_e2, zmin, zmax, seed, *a, **kw):
            grounds.append((upto, int(recs[0, F["depth"]])))
            seeds.append({d for _z, d in seed})
            return table(recs, upto, z_cell, lat_e2, zmin, zmax, seed, *a, **kw)
        self.run_ring(f, *self.AT)
        for want in (100, 400):
            self.now += 3600.0
            del roads[:], grounds[:], seeds[:]
            with mock.patch.object(sf.fast._ef, "snowfield_table", ground):
                self.run_ring(f, *self.AT)
            near = sum(not c.far for c in f.cells.values())
            self.assertGreater(near, sf.CORE_CELLS)
            self.assertEqual((len(roads), len(grounds)), (near, near))
            self.assertEqual(set(roads), {(sf.PAST_H, int(self.now) - 3600 * sf.PAST_H, want)})
            self.assertEqual(set(grounds), {(sf.PAST_H, want)})
            self.assertEqual(seeds[0], {want}, "one hour's depths in the region's seed")
        self.assertEqual(self.calls[1:], [self.calls[1]] + [sf.CORE_CELLS] * 2, "the rest asked once a slot")
        # the shares of a cell with a reused forcing are those a fresh request gives
        c = next(c for c in f.cells.values() if not c.far and (f._pkey(c.point), "rest", f._slot("rest")) in f.fcache)
        recs, times, z_cell, _ = snow.records(self.om(1, -3.0, 0.0)[0])
        self.assertEqual(times[0], int(self.now) - 3600 * sf.PAST_H)
        f._road_shares = real
        old = sf.window(*f.fcache[(f._pkey(c.point), "rest", f._slot("rest"))][:2], self.now)
        self.assertEqual(f._road_shares(c, c.table.rows, *old, z_cell),
                         f._road_shares(c, c.table.rows, recs, times, sf.PAST_H, z_cell))

    def test_a_missing_hour_does_not_move_a_reused_forcings_start(self):
        """Codex, tq719: an hour missing four days back in every answer. The rest cells' forcing of 12:00 used at 14:00
        starts PAST_H hours before 14:00 all the same (counted in records it started an hour earlier, under no snow
        where that hour has 40 cm), and gives the shares a fresh answer gives."""
        import snow
        sf, f = self.white(near_km=70.0, far_km=80.0)
        first = self.T0 - 3600 * 238
        base = self.om

        def om(*a):
            got = base(*a)
            for one in got:
                h = one["hourly"]
                h["snow_depth"] = [0.4 if t == first else 0.0 for t in h["time"]]
            return got
        self.om = om
        # (past_hours counts hours: the fakes' cut is by rows, so the hour is lost after it)
        fetch, lost = f.fetch_json, self.T0 - 3600 * 100

        def fetch_json(*a, **kw):
            got = fetch(*a, **kw)
            for one in got:
                i = one["hourly"]["time"].index(lost)
                one["hourly"] = {k: v[:i] + v[i + 1:] for k, v in one["hourly"].items()}
            return got
        f.fetch_json = fetch_json
        starts, real = [], f._road_shares
        f._road_shares = lambda c, rows, recs, times, upto, z: \
            starts.append((times[0], int(recs[0, F["depth"]]), times[upto])) or real(c, rows, recs, times, upto, z)
        self.run_ring(f, *self.AT)
        self.hour(f)
        del starts[:]
        self.hour(f)
        self.assertEqual(len(starts), sum(not c.far for c in f.cells.values()))
        self.assertEqual(set(starts), {(first, 400, int(self.now))})
        c = next(c for c in f.cells.values() if not c.far and (f._pkey(c.point), "rest", f._slot("rest")) in f.fcache)
        old = sf.window(*f.fcache[(f._pkey(c.point), "rest", f._slot("rest"))][:2], self.now)
        recs, times, z_cell, _ = snow.records(fetch_json(sf.hourly_url_many([c.point]))[0])
        new = sf.window(recs, times, self.now)
        self.assertEqual(len(new[1]), len(times), "a fresh answer is used whole")
        self.assertEqual(real(c, c.table.rows, *old, z_cell), real(c, c.table.rows, *new, z_cell))

    def test_an_answer_that_starts_later_is_not_the_present(self):
        """Codex, tq719: at 12:00 a short answer that begins at 13:00, 40 cm deep and cold: no snow is drawn from an hour
        that has not come, nor does its depth seed the cells round it."""
        sf, f = self.white()
        fetch = f.fetch_json

        def fetch_json(*a, **kw):
            got = fetch(*a, **kw)
            for one in got[1:]:
                h = one["hourly"]
                h["snow_depth"] = [0.4] * len(h["time"])
                one["hourly"] = {k: v[241:] for k, v in h.items()}
            return got
        f.fetch_json = fetch_json
        seeds, table = [], sf.fast._ef.snowfield_table

        def ground(recs, upto, z_cell, lat_e2, zmin, zmax, seed, *a, **kw):
            seeds.append([d for _z, d in seed])
            return table(recs, upto, z_cell, lat_e2, zmin, zmax, seed, *a, **kw)
        from unittest import mock
        with mock.patch.object(sf.fast._ef, "snowfield_table", ground):
            self.run_ring(f, *self.AT)
        self.assertEqual(seeds, [[0]], "the anchor's cell alone, seeded by itself")
        own = sf.cell_of(*self.AT)
        self.assertEqual([k for k, c in f.cells.items() if c.table is not None], [own])
        self.assertEqual(sf.window(np.zeros((3, NF), np.int32), [self.T0 + 3600 * k for k in (1, 2, 3)], self.T0 + 60)[1], [])

    def test_only_the_next_hours_evaluation_settles(self):
        import snowfield as sf
        road, h = (8, 5), 3600
        self.assertEqual(sf.settle_roads(road, None, (5, 5), h), (road, ((5, None), h)))
        for raw in ((8, 5), (0, 5), (8, 2), (5, 5)):
            self.assertEqual(sf.settle_roads(road, ((5, None), h), raw, h), (road, ((5, None), h)), raw)
        self.assertEqual(sf.settle_roads(road, ((5, None), h), (4, 5), 2 * h), ((5, 5), None), "the next hour's settles")
        self.assertEqual(sf.settle_roads(road, ((5, None), h), (8, 5), 2 * h), (road, None))
        # hours missed between the two (the field held back, the game paused): the wait starts again
        for later in (3 * h, 7 * h, 0):
            self.assertEqual(sf.settle_roads(road, ((5, None), h), (5, 5), later), (road, ((5, None), later)), later)

    def test_a_gap_starts_the_wait_again(self):
        sf, f = self.white()
        self.fixed(f)
        self.assertTrue(self.run_ring(f, *self.AT))
        k = sf.cell_of(*self.AT)
        lasting = self.fixed(f, s4=3)
        self.assertEqual(self.hour(f), [])
        self.assertEqual(self.hour(f, dt=6 * 3600.0), [], "five refreshes missed")
        self.assertIn(k, self.hour(f))
        self.assertEqual(f.cells[k].table.road, lasting)

    def test_the_shares_do_not_follow_the_player(self):
        sf, f = self.white(near_km=45.0, far_km=70.0)
        self.run_ring(f, *self.AT)
        sf, g = self.white(near_km=45.0, far_km=70.0)
        self.run_ring(g, 39.7, -105.3)
        both = [k for k in f.cells if k in g.cells and f.cells[k].table and g.cells[k].table
                and not f.cells[k].far and not g.cells[k].far]
        self.assertGreater(len(both), 3)
        for k in both:
            self.assertEqual(f.cells[k].table.road, g.cells[k].table.road)

    def test_no_ims_grid_there(self):
        """South of the IMS grid a cell has no IMS pixels: its road height from the clear satellites' pixels."""
        sf, f = self.white()
        k = sf.cell_of(*self.AT)
        self.run_ring(f, *self.AT)
        c = f.cells[k]
        z = f._road_height(c, c.table.rows)
        c.ground = tuple(np.zeros(0, a.dtype) for a in c.ground[:7]) + c.ground[7:]
        self.assertLess(abs(f._road_height(c, c.table.rows) - z), 60)

    def mountain(self, ims):
        """A 700 m plain with a 2,700 m peak in the anchor's cell, +1 C at 1,000 m: the kernel's snow lies from about
        1,000 m, its small roads keep some from 1,400 m. ims: the satellites' map, 2 bare, 4 white everywhere."""
        sf, f = self.field(-3.0, 0.0, ims)
        base = self.om

        def om(n, *_):
            one = base(1, 1.0, 0.0)[0]
            one["elevation"] = 1000.0
            return [one] * n
        self.om = om

        class Dem:
            def sample(_s, la, lo, zoom):
                la, lo = np.broadcast_arrays(np.asarray(la, float), np.asarray(lo, float))
                d2 = ((la - 39.875) / 0.06) ** 2 + ((lo + 105.125) / 0.06) ** 2
                return (700.0 + 2000.0 * np.exp(-d2)).astype(np.float32)
        f.dem = Dem()
        self.run_ring(f, *self.AT)
        return sf, f, f.cells[sf.cell_of(*self.AT)]

    def test_roads_above_the_snow_line_are_the_white_lands(self):
        """The cell's median ground is below the snow line: its roads were bare at every height, an unplowed pass road
        black through full snow. The shares are those of the land its rows call white."""
        for ims, plain_cover in ((2, 0), (4, 7)):
            sf, f, c = self.mountain(ims)
            rows = {r[0]: r for r in c.table.rows}
            z = np.sort(c.ground[0][c.ground[0] > 0])
            plain = int(z[z.size // 2])
            self.assertLess(plain, 900)
            self.assertEqual((rows[750][1], rows[1950][1], rows[1950][3]), (plain_cover, 8, 8), c.table.rows)
            road = c.table.road
            self.assertGreaterEqual(road[4], 5, f"an unplowed road keeps its snow: {road}")
            self.assertEqual((road[0], road[5]), (0, 0), f"a main road is plowed: {road}")
            self.assertGreater(f._road_height(c, c.table.rows), 1200)
            # a pure function of the place and its rows: the same round another anchor
            sf, g = self.field(-3.0, 0.0, ims)
            g.dem = f.dem
            self.run_ring(g, 39.9, -105.3)
            self.assertEqual(g.cells[c.key].table, c.table)
        # without land white on both sides, the land with any cover; with none, all of it
        thin = tuple((r[0], 7 if r[0] >= 1500 else 0, 2, 0, 0, 0) for r in c.table.rows)
        self.assertGreater(f._road_height(c, thin), 1350)
        self.assertEqual(f._road_height(c, tuple((r[0], 0, 0, 0, 0, 0) for r in c.table.rows)), plain)

    def test_unchanged_weather_publishes_nothing(self):
        sf, f = self.white()
        self.assertTrue(self.run_ring(f, *self.AT))
        self.assertTrue(any(r[6] for r in f.cells[sf.cell_of(*self.AT)].table.rows), "(with its lakes' ice)")
        seen = []
        real = f._road_shares
        f._road_shares = lambda *a: seen.append(1) or real(*a)
        for _ in range(12):
            self.assertEqual(self.hour(f), [])
        self.assertGreater(len(seen), 12, "the shares were made every hour")

    def test_a_flicker_does_not_republish_a_lasting_change_does(self):
        sf, f = self.white()
        base = self.fixed(f)
        self.assertTrue(self.run_ring(f, *self.AT))
        k = sf.cell_of(*self.AT)
        self.assertEqual(f.cells[k].table.road, base, "a first table takes its shares at once")
        self.fixed(f, s4=3)
        self.assertEqual(self.hour(f), [])
        self.fixed(f)
        self.assertEqual(self.hour(f), [])
        self.fixed(f, s4=3)
        self.assertEqual(self.hour(f), [], "the flicker before does not count")
        # (the ring again in the same hour, round the next cell: not another evaluation in time)
        self.assertNotIn(k, self.hour(f, (39.9, -105.3), 60.0))
        lasting = self.fixed(f, s4=2)
        self.assertIn(k, self.hour(f), "3 the hour before, 2 now: one level")
        self.assertEqual(f.cells[k].table.road, lasting)
        self.assertEqual(self.hour(f), [])

    def test_one_hour_each_of_two_slots_does_not_republish(self):
        """A slot settles by its own two hours: 8, 5 drawn, then 5, 3 (the first off) and 8, 2 (the second)."""
        sf, f = self.white()
        self.fixed(f, s4=8, s9=5)
        self.assertTrue(self.run_ring(f, *self.AT))
        k = sf.cell_of(*self.AT)
        for s4, s9 in ((5, 3), (8, 2), (5, 3), (8, 2)):
            self.fixed(f, s4=s4, s9=s9)
            self.assertEqual(self.hour(f), [], (s4, s9))
        both = self.fixed(f, s4=7, s9=2)
        self.assertIn(k, self.hour(f), "the second slot's second hour")
        self.assertEqual(f.cells[k].table.road, both)

    def test_coarse_levels(self):
        import snowfield as sf
        self.assertEqual([sf.ROAD_SNAP[v] for v in sf.ROAD_LEVELS], list(sf.ROAD_LEVELS))
        self.assertEqual((sf.ROAD_SNAP[0], sf.ROAD_SNAP[8]), (0, 8), "bare is bare, unplowed is unplowed")
        self.assertLessEqual(max(abs(v - s) for v, s in enumerate(sf.ROAD_SNAP)), 1)
        # (a share off by the step is another level: what settles is never what was drawn)
        self.assertTrue(all(sf.ROAD_SNAP[v] != lv for lv in sf.ROAD_LEVELS for v in range(9)
                            if abs(v - lv) >= sf.ROAD_STEP))

    def test_light_showers_do_not_republish(self):
        """An edge that a little snow fills and the traffic clears again, two hours each, 6 and 8 eighths, 5 and 6 (the
        kernel's shares in twelve days of light showers): the table stays; what is drawn is always a coarse level."""
        sf, f = self.white()
        self.fixed(f, s12=6, s13=8)
        self.assertTrue(self.run_ring(f, *self.AT))
        t = f.cells[sf.cell_of(*self.AT)].table
        self.assertLessEqual(set(t.road), set(sf.ROAD_LEVELS))
        for s12, s13 in ((5, 6), (6, 8), (6, 6)) * 2:
            self.fixed(f, s12=s12, s13=s13)
            for _ in range(2):
                self.assertEqual(self.hour(f), [], (s12, s13))

    def test_small_steps_never_republish(self):
        """A share a little off its drawn level (a wheel track wearing in) comes with the next real change."""
        sf, f = self.white()
        self.fixed(f, s9=5)
        self.run_ring(f, *self.AT)
        self.fixed(f, s9=3)
        for _ in range(4):
            self.assertEqual(self.hour(f), [])
        both = self.fixed(f, s9=3, s12=5)
        self.assertEqual(self.hour(f), [])
        self.assertTrue(self.hour(f))
        self.assertEqual(f.cells[sf.cell_of(*self.AT)].table.road, both)

    def test_the_lakes_ice_brings_no_road_shares(self):
        """Ice alone changes the table; the roads' shares settle as if it had not (few photos follow the ice)."""
        sf, f = self.white()
        base = self.fixed(f)
        self.run_ring(f, *self.AT)
        c = f.cells[sf.cell_of(*self.AT)]
        real, n = f._lake_ice, [0]

        def other(*a):
            ice, lakes = real(*a)
            n[0] += 1
            return [(k, 2 * (n[0] % 4), w) for k, _s, w in ice], lakes
        f._lake_ice = other
        self.fixed(f, s4=3)
        self.assertIn(c.key, self.hour(f))
        self.assertEqual(c.table.road, base)
        new = self.fixed(f, s4=3)
        self.assertIn(c.key, self.hour(f))
        self.assertEqual(c.table.road, new, "the second hour")

    def test_changed_rows_take_the_newest_shares(self):
        """The photos are made again for the rows anyway: the shares come with them, nothing left to settle."""
        sf, f = self.white()
        self.fixed(f)
        self.run_ring(f, *self.AT)
        k = sf.cell_of(*self.AT)
        c = f.cells[k]
        c.table = c.table._replace(rows=c.table.rows[:-1] + ((c.table.rows[-1][0], 8, 6, 8, 6, 3, 8, 8),))
        new = self.fixed(f, s4=3)
        self.assertIn(k, self.hour(f))
        self.assertEqual((c.table.road, c.road_next), (new, None))

    def test_nothing_settles_before_it_is_published(self):
        sf, f = self.white()
        self.fixed(f)
        self.run_ring(f, *self.AT)
        c = f.cells[sf.cell_of(*self.AT)]
        self.fixed(f, s4=3)
        self.now += 3600.0
        st = f.update(*self.AT, "near")         # (never published)
        self.assertIsNone(c.road_next)
        self.assertEqual(self.hour(f), [])
        self.assertIsNotNone(c.road_next)
        self.assertTrue(st["tables"])

    def test_an_expired_table_does_not_hold_the_shares(self):
        """One of a day ago, or of more than a day ahead (the clock was set back since)."""
        import snowfield
        for made in (-snowfield.TABLE_TTL_S, snowfield.TABLE_TTL_S + 7200):
            sf, f = self.white()
            self.fixed(f)
            self.run_ring(f, *self.AT)
            k = sf.cell_of(*self.AT)
            f.cells[k].made += made
            new = self.fixed(f, s4=3)
            self.assertEqual(self.hour(f), [k])
            self.assertEqual(f.cells[k].table.road, new, made)

    def test_far_cells_keep_no_road(self):
        """Far cells have no road shares; one that comes near takes its own at once, one that goes far drops them."""
        import snowcover
        sf, f = self.white()
        self.run_ring(f, *self.AT, "near")
        self.run_ring(f, *self.AT, "far")
        far = [c for c in f.cells.values() if c.far and c.table is not None]
        self.assertTrue(far)
        self.assertTrue(all(c.table.road == snowcover.NO_ROAD for c in far))
        c = far[0]
        self.assertIn(c.key, self.hour(f, c.point))
        self.assertEqual((c.far, len(c.table.road)), (False, 15))
        self.now += 6 * 3600.0
        self.run_ring(f, *self.AT, "near")
        self.run_ring(f, *self.AT, "far")
        self.assertEqual((c.far, c.table.road, c.road_next), (True, snowcover.NO_ROAD, None))

    def test_near_and_far_tables_in_one_window(self):
        """A 15-share and a 5-share table side by side: each its own 15 slots in the spec, and the shares in its key;
        with texels too coarse for the roads the shares are no change (snowcover.look_changes)."""
        import snowcover as sc
        rows = ((1500, 8, 3, 8, 3, 0),)
        box = (39.8, -105.2, 39.95, -105.05)
        k = (int((box[1] + 180) / 0.25), int((90 - box[2]) / 0.25))
        road = (0, 0, 5, 6, 8) + (0, 0, 2, 2, 6) + (5, 5, 8, 8, 8)
        mixed = sc.Field(0.25, cells={k: sc.Table(rows, road, 0), (k[0] + 1, k[1]): sc.Table(rows, sc.NO_ROAD, 0)})
        plain = sc.Field(0.25, cells={c: sc.Table(rows, sc.NO_ROAD, 0) for c in mixed.cells})
        counts = sc._window(mixed, *box)[5]
        self.assertEqual(sorted(tuple(c[1:16]) for c in counts.tolist()), sorted([road, (8,) * 15]))
        self.assertTrue(sc.look_changes(plain, mixed, box, True))
        self.assertFalse(sc.look_changes(plain, mixed, box, False))

    def test_a_texture_without_roads_is_not_keyed_by_them(self):
        """The spec of a texture that draws no roads holds none: the same key whatever the near cells' shares, the key
        of a field without any (NO_ROAD: the far cells', the textures kept before), the same picture as with them."""
        import geodesy
        import snowcover as sc
        from unittest import mock
        rows = ((0, 4, 2, 6, 3, 0), (1500, 8, 3, 8, 3, 0))
        box = (39.8, -105.2, 39.95, -105.05)
        k = (int((box[1] + 180) / 0.25), int((90 - box[2]) / 0.25))
        cells = [(k[0] + i, k[1] + j) for i in (0, 1) for j in (0, 1)]
        a, b = (0, 0, 5, 5, 8) + (0, 0, 2, 2, 5) + (5, 5, 8, 8, 8), (0, 0, 2, 5, 8) + (0, 0, 2, 2, 5) + (5, 5, 8, 8, 8)
        frame = geodesy.EnuFrame(39.875, -105.0)
        rgb = np.full((64, 64, 3), (110, 120, 80), np.uint8)
        yy, xx = np.mgrid[0:17, 0:17]
        u = 900.0 + 60.0 * xx + 20.0 * yy
        sigs, pics = {True: [], False: []}, []
        with mock.patch.multiple(sc, ON=True, MODE="real"):
            self.addCleanup(sc.set_provider, None)
            for shares in ((sc.NO_ROAD,) * 4, (a, a, b, sc.NO_ROAD), (b, a, a, a)):
                fld = sc.Field(0.25, cells={c: sc.Table(rows, r, 0) for c, r in zip(cells, shares)})
                sc.set_provider(lambda *_: fld)
                for roads in (True, False):
                    sp = sc.spec_for_square(frame, -8000.0, -8000.0, 16000.0, roads=roads)
                    sigs[roads].append(sp.sig)
                    pics.append(sc.apply(sp, rgb, frame, -8000.0, -8000.0, 16000.0, u, -8000.0, -8000.0, 1000.0))
        self.assertEqual(len(set(sigs[True])), 3)
        self.assertEqual(set(sigs[False]), {sigs[True][0]}, "NO_ROAD's own key")
        self.assertTrue((pics[0] != rgb).any())
        for p in pics[1:]:
            self.assertTrue((p == pics[0]).all())


class WiringTest(unittest.TestCase):
    """The server side (S-6 / S-7): snow.Service draws the field's tables and runs its rings; Server.snow_changed(cells)
    re-renders only the tiles and photos over the changed cells."""

    def test_snow_changed_by_cells(self):
        need()
        from types import SimpleNamespace
        import earthd
        import farfield
        import geodesy
        import snowfield
        frame = geodesy.EnuFrame(39.875, -105.125)
        here = SimpleNamespace(material="m", texture="t", stale=False, tile=object())
        far_ = SimpleNamespace(material="m", texture="t", stale=False, tile=object())
        where = {id(here.tile): (frame, -1000.0, -1000.0, 2000.0), id(far_.tile): (frame, 200000.0, 0.0, 2000.0)}
        queued = []
        srv = SimpleNamespace(tiles={(1, "a"): here, (1, "b"): far_}, near_visual="detail", anchors={1: SimpleNamespace(
            frame=frame)}, base_stale=set(),
            photo_shown={k: earthd.Shown("a.jpg", None) for k in ((1, 0.0, 0.0), (1, 300000.0, 0.0))},
            layout=SimpleNamespace(block=256))
        srv.tile_where = lambda anchor, tile: where[id(tile)]
        srv.retex_request = lambda ck, pump=True: queued.append(ck)
        srv._retex_pump = lambda: None
        self.assertTrue(hasattr(farfield, "GTile"))
        import snowcover
        cell = snowfield.cell_of(39.875, -105.125)
        rows = ((0, 0, 0, 0, 0, 0), (1500, 8, 3, 8, 3, 0))
        new = snowcover.Field(0.25, cells={cell: snowcover.Table(rows, snowcover.NO_ROAD, 0)})
        # the field's change (none before, a table at the cell after) with the changed cells: the tile and the
        # block over it, not the ones 200-300 km away (the cells' pre-filter, then the look's comparison)
        self.assertEqual(earthd.Server.snow_changed(srv, fields=(None, new), cells=[cell]), 1)
        self.assertEqual((queued, here.stale, far_.stale), ([(1, "a")], True, False))
        self.assertEqual(srv.base_stale, {(1, 0.0, 0.0)})
        # the same fields: no look changed, nothing; no fields (a mode set live): everything
        srv.base_stale.clear()
        self.assertEqual(earthd.Server.snow_changed(srv, fields=(new, new), cells=[cell]), 0)
        self.assertEqual(earthd.Server.snow_changed(srv), 2)

    class FakeField:
        """update stages {"ring": ...}; publish says which cells changed; a ring may raise or wait on an event."""

        def __init__(self, fail=(), gate=None):
            self.calls, self.published, self.fail, self.gate = [], [], set(fail), gate

        def provider(self, s, w, n, e):
            return ("field", len(self.published))

        def due(self, lat, lon):
            return True

        def update(self, lat, lon, ring="near"):
            self.calls.append(ring)
            if self.gate is not None:
                self.gate.wait(5)
            if ring in self.fail:
                raise IOError("a ring failed")
            return {"ring": ring}

        def publish(self, staged):
            self.published.append(staged["ring"])
            return [(1, 2)] if staged["ring"] == "near" else []

    def service(self, field):
        import snow

        class Cover:
            def set_provider(self, fn, climate=False):
                self.provider = fn

        cover = Cover()
        return snow.Service(fetch=lambda *a: {}, mode="real", cover=cover, winter=True, field=field), cover

    def loop_conn(self, snow_changed):
        import asyncio
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        server = SimpleNamespace(snow_changed=snow_changed)
        return loop, SimpleNamespace(loop=loop, s=server)

    def test_service_draws_the_field(self):
        need()
        import snow
        field = self.FakeField()
        svc, cover = self.service(field)
        self.assertEqual(cover.provider(1, 2, 3, 4), ("field", 0))
        # a preset's snow stays the preset's
        self.assertIsNone(snow.Service(fetch=lambda *a: {}, mode="light", cover=type(cover)(), field=field).field)
        changed = []
        loop, conn = self.loop_conn(lambda fields=None, cells=None: changed.append((fields, cells)))
        svc.field_tick(conn, 39.9, -105.1, arrived=True)
        loop.run_until_complete(svc.field_task)
        self.assertEqual(field.calls, ["near", "far"])
        self.assertEqual(field.published, ["near", "far"])
        # the near ring's change: the field before and after its publish, with its cells, in one step
        self.assertEqual(changed, [((("field", 0), ("field", 1)), [(1, 2)])])
        self.assertFalse(svc.field_busy)

    def test_a_disconnect_during_a_ring_loses_no_invalidation(self):
        """Codex on 70e2880b: the ring job is the server's: the player's connection going away while a ring runs
        (earthd cancels its tasks) neither stops the publish nor its renders' invalidation."""
        need()
        import threading
        gate = threading.Event()
        field = self.FakeField(gate=gate)
        svc, _cover = self.service(field)
        changed = []
        loop, conn = self.loop_conn(lambda fields=None, cells=None: changed.append(cells))
        conn_tasks = []
        conn.spawn = lambda coro: conn_tasks.append(loop.create_task(coro))
        svc.field_tick(conn, 39.9, -105.1, arrived=True)
        self.assertEqual(conn_tasks, [], "not the connection's task")
        del conn                    # (the connection gone mid-ring)
        loop.call_later(0.05, gate.set)
        loop.run_until_complete(svc.field_task)
        self.assertEqual(field.published, ["near", "far"])
        self.assertEqual(changed, [[(1, 2)]])

    def test_a_failure_during_a_ring_publishes_nothing_half(self):
        """A ring that fails in the executor publishes nothing (no table changes without its invalidation); the next
        ring still runs; an invalidation that fails falls back to every texture."""
        need()
        field = self.FakeField(fail={"near"})
        svc, _cover = self.service(field)
        changed = []
        loop, conn = self.loop_conn(lambda fields=None, cells=None: changed.append(cells))
        svc.field_tick(conn, 39.9, -105.1, arrived=True)
        loop.run_until_complete(svc.field_task)
        self.assertEqual(field.published, ["far"])
        self.assertEqual(changed, [])

        calls = []

        def flaky(fields=None, cells=None):
            calls.append(cells)
            if cells is not None:
                raise RuntimeError("compare failed")

        field2 = self.FakeField()
        svc2, _ = self.service(field2)
        loop2, conn2 = self.loop_conn(flaky)
        svc2.field_tick(conn2, 39.9, -105.1, arrived=True)
        loop2.run_until_complete(svc2.field_task)
        self.assertEqual(calls, [[(1, 2)], None], "the cells' invalidation failed: every texture")

from types import SimpleNamespace  # noqa: E402


if __name__ == "__main__":
    unittest.main()
