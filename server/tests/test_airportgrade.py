"""airportgrade: runways graded into a DEM sampler. Away from airports the DEM bit for bit; on a runway the
graded field (runwaygeom), the same whichever box asks first (plans per group, cached); the wrapped DEM
(far tiles) gives the same heights as apply."""
import ast
import os
import sys
import time
import unittest
from pathlib import Path

import numpy as np
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import airportfixtures as fx  # noqa: E402
import airportgrade  # noqa: E402
import airports  # noqa: E402
import revisit  # noqa: E402
import runwaygeom  # noqa: E402


class PlaneDem:
    """dem.Dem-like: a bumpy plane (zoom ignored); counts calls."""

    def __init__(self):
        self.fn = fx.plane(100.0, 0.01, -0.005, bumps=3.0)
        self.calls = 0

    def sample(self, lat, lon, zoom, progress=None):
        self.calls += 1
        return self.fn(lat, lon)


class AirportGradeTest(unittest.TestCase):
    def setUp(self):
        self.db = fx.db()
        self.dem = PlaneDem()
        self.ag = airportgrade.AirportGrader(self.db, self.dem)

    def grid(self, lat0, lon0, half=0.01, n=81):
        la, lo = np.meshgrid(np.linspace(lat0 - half, lat0 + half, n), np.linspace(lon0 - half, lon0 + half, n), indexing="ij")
        return la, lo

    def test_runway_pads_cover_the_paved_runways_end_to_end(self):
        # (GitHub #337: only the markings were drawn; the runway's own surface came from the photo alone)
        import geodesy
        la, lo = self.grid(45.0, 7.0)
        pads = self.ag.runway_pads(la, lo)
        rws = [r for g in self.ag._groups(la, lo) for r in g if r.paved and not r.closed and r.surface != "water"]
        self.assertEqual(len(pads), len(rws))
        self.assertTrue(rws)
        for (pla, plo), rw in zip(pads, rws):
            f = geodesy.EnuFrame(float(np.mean(pla)), float(np.mean(plo)), 0.0)
            e, n, _ = f.geodetic_to_enu(pla, plo, np.zeros(4))
            sides = np.hypot(np.diff(np.r_[e, e[:1]]), np.diff(np.r_[n, n[:1]]))
            self.assertAlmostEqual(float(max(sides)), rw.length_m, delta=1.0)
            self.assertAlmostEqual(float(min(sides)), rw.width_m + 2 * airportgrade.RUNWAY_PAD_SHOULDER_M, delta=0.5)
        self.assertEqual(self.ag.runway_pads(*self.grid(46.0, 8.0)), [], "no runway: no pads")

    def test_which_runway_rows_are_painted(self):
        """What the filters do with one 3 km runway's row: painted and marked, or left to the ground's picture."""
        def painted(aptype="medium_airport", second=False, **row):
            lat, lon = 45.0, 7.0
            le = airports._offset(lat, lon, 270.0, 1500.0)
            ap = fx.airport(1, "TEST", lat, lon, type=aptype, name="Test Air Force Base")
            rows = [fx.runway(10, ap, *le, 90.0, 3000.0, **row)]
            if second:
                rows.append(fx.runway(11, ap, *le, 90.0, 3000.0, le="01", he="19", ends=()))
            db = airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))
            ag = airportgrade.AirportGrader(db, self.dem)
            la, lo = np.array([lat - 0.001, lat + 0.001]), np.array([lon - 0.001, lon + 0.001])
            pads = ag.runway_pads(la, lo)
            marks = sum(len(ag._marks(r)) for g in ag._groups(la, lo) for r in g)
            self.assertEqual(bool(pads), bool(marks), "the surface and its markings together")
            return bool(pads)
        for row in ({}, {"surface": "CON"}, {"surface": "", "lighted": 1}, {"width_ft": ""}, {"length_ft": ""},
                    {"ends": ("le",)}, {"lighted": 0}):
            self.assertTrue(painted(**row), row)
        for row in ({"surface": "TURF"}, {"surface": "GVL"}, {"surface": "", "lighted": 0}, {"closed": 1},
                    {"aptype": "closed"}, {"ends": ()}, {"ends": (), "second": True},
                    {"ends": ("le",), "headings": False}):
            self.assertFalse(painted(**row), row)

    def test_far_from_airports_untouched(self):
        la, lo = self.grid(46.0, 8.0)
        z = self.dem.fn(la, lo)
        out = self.ag.apply(la, lo, z)
        self.assertIs(out, z)
        self.assertEqual(self.ag.stats["plans"], 0)

    def test_runway_graded_and_cached(self):
        la, lo = self.grid(45.0, 7.0)
        z = self.dem.fn(la, lo)
        out = self.ag.apply(la, lo, z)
        self.assertGreater(np.abs(out - z).max(), 0.1, "the bumps are graded away on the runways")
        plans = self.ag.stats["plans"]
        self.assertGreater(plans, 0)
        # the same as runwaygeom with the group's plans, on the ground smoothed round the airport (airportsmooth)
        groups = self.ag._groups(la, lo)
        zs = z
        for g in groups:
            zs = self.ag._entry(g)[1].apply(la, lo, zs)
        want = runwaygeom.apply([p for g in groups for p in self.ag.plans_for(g)], la, lo, zs)[0]
        np.testing.assert_array_equal(out, want)
        # a smaller box over the same runway: same heights there, no new plans
        sub = self.ag.apply(la[30:50, 30:50], lo[30:50, 30:50], z[30:50, 30:50])
        np.testing.assert_array_equal(sub, out[30:50, 30:50])
        self.assertEqual(self.ag.stats["plans"], plans)

    def test_marking_chunks(self):
        """A runway's markings as road chunks: white / yellow line materials, pieces of at most
        MARK_PIECE_M, each in exactly one road tile (its midpoint's), z from the elevation function."""
        import geodesy
        import roads
        frame = geodesy.EnuFrame(45.0, 7.0)
        elev = lambda la, lo: self.ag.apply(la, lo, self.dem.fn(la, lo))     # noqa: E731
        tiles = [(tx, ty) for tx in range(-8, 8) for ty in range(-8, 8)]
        per = {t: self.ag.tile_chunks(frame, *t, elev, roads.tile_bbox) for t in tiles}
        allc = [c for cs in per.values() for c in cs]
        self.assertGreater(len(allc), 50)
        self.assertLessEqual({c["m"] for c in allc}, {"line_runway_white", "line_runway_yellow"})
        for (tx, ty), cs in per.items():
            x0, y0, x1, y1 = roads.tile_bbox(tx, ty)
            for c in cs:
                n = np.array(c["n"])
                L = float(np.hypot(*(n[-1, :2] - n[0, :2])))
                self.assertLessEqual(L, airportgrade.MARK_PIECE_M + 1e-6)
                mx, my = (n[0, :2] + n[-1, :2]) / 2
                self.assertTrue(x0 - 0.01 <= mx < x1 + 0.01 and y0 - 0.01 <= my < y1 + 0.01)
        c = allc[0]
        la, lo, _ = frame.enu_to_geodetic(np.array([c["n"][0][0]]), np.array([c["n"][0][1]]), np.zeros(1))
        _, _, z = frame.geodetic_to_enu(la, lo, elev(la, lo))
        self.assertAlmostEqual(c["n"][0][2], float(z[0]), places=2)
        far = self.ag.tile_chunks(frame, 400, 400, elev, roads.tile_bbox)
        self.assertEqual(far, [], "no runway, no markings")

    def test_wrapped_dem(self):
        la, lo = self.grid(45.0, 7.0, half=0.004, n=41)
        src = self.ag.wrap(self.dem)
        np.testing.assert_array_equal(src.sample(la, lo, 15), self.ag.apply(la, lo, self.dem.fn(la, lo)))


_K = 111320.0


def one_runway(lat, lon, rid=101, more=()):
    """An AirportDB of a 3 km runway heading 090 with its le end at (lat, lon); more: further (id, lat, lon) rows."""
    import airports
    ap = fx.airport(1, "KBOX", lat, lon, 100)
    rows = [fx.runway(rid, ap, lat, lon, 90.0, 3000.0)] + [fx.runway(i, ap, a, o, 90.0, 3000.0) for i, a, o in more]
    return airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))


class LargeBoxTest(unittest.TestCase):
    """Codex r1 #3 / review F3 on #1588 unit G: a batch over MAX_CELLS map cells (a far tile) asks the file for every
    group whose ground can reach its box (AirportDB.groups_in_box), not its corners' and centre's cells; a batch
    straddling the antimeridian takes its short longitude arc; past MAX_BOX_GROUPS no airport ground (logged)."""

    def test_z10_grid_vertex_as_alone(self):
        import mapcells
        c14 = mapcells.cell_of(45.0, 7.0)
        w, s, e, n = mapcells.CellKey(10, c14.x >> 4, c14.y >> 4).bounds()
        la, lo = np.meshgrid(np.linspace(n, s, 65), np.linspace(w, e, 65), indexing="ij")
        vla, vlo = float(la[16, 16]), float(lo[16, 16])           # a quarter point of the tile
        db = one_runway(vla - 520.0 / _K, vlo - 1500.0 / (_K * np.cos(np.radians(vla))))
        dem = PlaneDem()
        grid = airportgrade.AirportGrader(db, dem).apply(la, lo, dem.fn(la, lo))
        pla, plo = np.array([vla]), np.array([vlo])
        alone = airportgrade.AirportGrader(db, dem).apply(pla, plo, dem.fn(pla, plo))
        self.assertNotEqual(float(alone[0]), float(dem.fn(vla, vlo)), "(500 m beside the pavement: smoothed)")
        self.assertEqual(float(grid[16, 16]), float(alone[0]), "the vertex in the tile's grid as alone")

    def test_antimeridian_short_arc(self):
        """Points either side of 180 deg (Taveuni): the runway 600 m away is found; one in the same latitude band
        at lon 0 is not planned (the box from -179.99 to 179.99 went round the world)."""
        lat = -16.8
        db = one_runway(lat - 600.0 / _K, 179.97, more=[(201, lat, 0.0)])
        dem = PlaneDem()
        ag = airportgrade.AirportGrader(db, dem)
        la = np.array([lat, lat, lat + 0.3])
        lo = np.array([179.99, -179.99, 179.99])
        self.assertEqual([[r.id for r in g] for g in ag._groups(la, lo)], [[101]])
        ag.apply(la, lo, dem.fn(la, lo))
        self.assertEqual(ag.stats["plans"], 1, "only the runway near the points planned")
        ids = [[r.id for r in g] for g in db.groups_in_box(lat - 0.1, 179.9, lat + 0.1, -179.9)]
        self.assertEqual(ids, [[101]], "a box given wrapped (west 179.9 to east -179.9)")

    def test_past_the_mercator_limit_as_alone(self):
        """Codex r2 #2: a 3 km runway (heading 090) 300 m equatorward of the southern Mercator limit; a point 200 m
        past the limit (no map cell) is smoothed alone as in a batch with a point 50 m inside the limit (its last map
        row found the runway; alone, cells_for_bbox gave no cell and so no group)."""
        import mapcells
        lim = -mapcells.MAX_LAT
        rla = lim + 300.0 / _K
        lon = 7.0
        db = one_runway(rla, lon - 1500.0 / (_K * np.cos(np.radians(rla))))
        dem = PlaneDem()
        pla, plo = np.array([lim - 200.0 / _K]), np.array([lon])
        alone = airportgrade.AirportGrader(db, dem).apply(pla, plo, dem.fn(pla, plo))
        bla, blo = np.array([pla[0], lim + 50.0 / _K]), np.array([lon, lon])
        both = airportgrade.AirportGrader(db, dem).apply(bla, blo, dem.fn(bla, blo))
        self.assertNotEqual(float(both[0]), float(dem.fn(pla, plo)[0]), "(500 m beside the pavement: smoothed)")
        self.assertEqual(float(alone[0]), float(both[0]), "past the limit: alone as in the batch")
        north = np.array([-lim + 200.0 / _K])           # (the northern side too: no runway there, untouched)
        self.assertEqual(airportgrade.AirportGrader(db, dem)._groups(north, plo), [])

    def test_box_keeps_the_groups_a_point_meets(self):
        """A box batch keeps a group only when one of its points lies in the group's influence box (no cap)."""
        import mapcells
        db = one_runway(45.0, 7.0, more=[(201, 45.2, 7.2)])
        ag = airportgrade.AirportGrader(db, PlaneDem())
        la, lo = np.meshgrid(np.linspace(44.8, 45.4, 9), np.linspace(6.8, 7.4, 9), indexing="ij")
        self.assertRaises(ValueError, mapcells.cells_for_bbox, 44.8, 6.8, 45.4, 7.4, max_cells=airportgrade.MAX_CELLS)
        self.assertEqual([[r.id for r in g] for g in ag._groups(la, lo)], [], "no point in either group's box")
        pla = np.array([44.8, 45.0 + 300.0 / _K])
        plo = np.array([6.8, 7.0 + 1500.0 / (_K * np.cos(np.radians(45.0)))])
        self.assertEqual([[r.id for r in g] for g in ag._groups(pla, plo)], [[101]])
        self.assertFalse(hasattr(airportgrade, "MAX_BOX_GROUPS"), "the cap is gone")


class BatchIndependenceTest(unittest.TestCase):
    """Codex r2 #1 on #1588 unit G (the third option, review F5): a point's height never depends on its batch. No group
    cap: a box batch keeps a group only when one of its points lies in the group's influence box (AirportDB.
    influence_box: a superset of every point its smoothing or strips change); a far sampler coarser than anchor L4 /
    global z13 reads the bare DEM and keeps the airports-off key (an integer rule: no platform cos); a group crowded by
    over CROWD_MAX selected runways within CROWD_M (a hostile file) gets no ground anywhere."""

    LAT, LON = 45.0, 7.0

    def test_many_strips_elsewhere_in_the_batch(self):
        """Codex's witness: a runway 520 m south of a vertex; 64 strips 10 km apart further west in the same batch."""
        lat, lon = self.LAT, self.LON
        k = _K * np.cos(np.radians(lat))
        more = [(200 + 8 * i + j, lat + (i - 3.5) * 10000.0 / _K, lon - (2 + j) * 10000.0 / k)
                for i in range(8) for j in range(8)]
        db = one_runway(lat - 520.0 / _K, lon - 1500.0 / k, more=more)
        dem = PlaneDem()
        v = (np.array([lat]), np.array([lon]))
        alone = airportgrade.AirportGrader(db, dem).apply(*v, dem.fn(*v))
        self.assertNotEqual(float(alone[0]), float(dem.fn(*v)[0]), "(500 m beside the pavement: smoothed)")
        bla = np.array([lat, lat - 40000.0 / _K, lat + 40000.0 / _K])
        blo = np.array([lon, lon - 100000.0 / k, lon - 100000.0 / k])
        ag = airportgrade.AirportGrader(db, dem)
        both = ag.apply(bla, blo, dem.fn(bla, blo))
        self.assertEqual(float(both[0]), float(alone[0]), "the vertex in a batch with 65 groups as alone")
        self.assertEqual(ag.stats["plans"], 1, "only the group whose influence box holds a point is planned")

    def _group_db(self, lat, lon, hdg):
        import airports
        ap = fx.airport(1, "KBOX", lat, lon, 100)
        rows = [fx.runway(101, ap, lat, lon, hdg, 3000.0), fx.runway(102, ap, lat, lon, (hdg + 60.0) % 360.0, 2000.0)]
        return airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))

    def test_influence_box_holds_every_changed_point(self):
        """Rotated runways (their rectangles' corners), past 80 degrees, past POLAR_LAT and either side of 180: every
        point the smoothing weighs or the grader changes lies in the group's influence box."""
        import airports
        import airportsmooth
        rng = np.random.default_rng(7)
        for lat, lon, hdg in ((45.0, 7.0, 37.0), (81.5, 20.0, 123.0), (84.6, -60.0, 63.0), (-16.8, 179.99, 90.0),
                              (-16.8, -179.97, 300.0), (60.0, 179.5, 45.0)):
            db = self._group_db(lat, lon, hdg)
            g = db.group(db.runways[0])
            self.assertEqual(sorted(r.id for r in g), [101, 102])
            box = db.influence_box(g)
            geo = runwaygeom.geometry(db.runways[0])
            s = rng.uniform(-2500.0, geo.length + 2500.0, 6000)
            t = rng.uniform(-2500.0, 2500.0, 6000)
            la, lo = geo.latlon(s, t)
            lo = (lo + 180.0) % 360.0 - 180.0
            surf = airportsmooth.Surface(g, lambda a, o: np.full(np.shape(a), 100.0))
            w = surf.weight(la, lo) > 0.0
            dem = PlaneDem()
            z = dem.fn(la, lo)
            changed = airportgrade.AirportGrader(db, dem).apply(la, lo, z) != z
            inside = airports.in_box(box, la, lo)
            self.assertTrue(w.any() and changed.any(), (lat, lon))
            self.assertFalse((w & ~inside).any(), ("weighed outside the box", lat, lon, hdg))
            self.assertFalse((changed & ~inside).any(), ("changed outside the box", lat, lon, hdg))
            self.assertFalse(inside.all(), ("the box is not the world", lat, lon))

    def test_level_rule(self):
        self.assertTrue(airportgrade.graded_level(4))
        self.assertTrue(airportgrade.graded_level(-2))
        self.assertFalse(airportgrade.graded_level(5))
        self.assertTrue(airportgrade.graded_zoom(airportgrade.MIN_GRADED_ZOOM))
        self.assertFalse(airportgrade.graded_zoom(airportgrade.MIN_GRADED_ZOOM - 1))
        self.assertIsInstance(airportgrade.MAX_GRADED_LEVEL, int)
        self.assertIsInstance(airportgrade.MIN_GRADED_ZOOM, int)

    def _crowd(self, n):
        """101 and n of three runways 8-10 km off (each its own group), within CROWD_M of 101's middle."""
        k = _K * np.cos(np.radians(self.LAT))
        spots = [(301, self.LAT + 8000.0 / _K, self.LON), (302, self.LAT - 8000.0 / _K, self.LON),
                 (303, self.LAT, self.LON + 10000.0 / k)]
        return one_runway(self.LAT, self.LON, more=spots[:n])

    def test_crowded_group_gets_no_ground(self):
        v = (np.array([self.LAT - 400.0 / _K]), np.array([self.LON + 1500.0 / (_K * np.cos(np.radians(self.LAT)))]))
        dem = PlaneDem()
        z = dem.fn(*v)
        self.assertEqual(airportgrade.CROWD_MAX, 64)
        self.assertEqual(airportgrade.CROWD_M, 20000.0)
        self.assertEqual(len(self._crowd(3).group(self._crowd(3).runways[0])), 1, "(101 alone in its group)")
        with mock.patch.object(airportgrade, "CROWD_MAX", 3):
            ok = airportgrade.AirportGrader(self._crowd(2), dem).apply(*v, z)
            self.assertNotEqual(float(ok[0]), float(z[0]), "CROWD_MAX runways within CROWD_M: graded")
            ag = airportgrade.AirportGrader(self._crowd(3), dem)
            with self.assertLogs("earthd.airportgrade", "WARNING") as cm:
                self.assertEqual(float(ag.apply(*v, z)[0]), float(z[0]), "one more: no airport ground")
                ag.apply(*v, z)
        self.assertEqual(len([m for m in cm.output if "crowded" in m]), 1, "logged once a group")
        self.assertEqual(ag.stats["plans"], 0)


class FaultyDem(PlaneDem):
    """PlaneDem whose samples are stand-ins (revisit.fault(), as dem.Dem when a tile download fails) while bad."""

    def __init__(self):
        super().__init__()
        self.bad = True

    def sample(self, lat, lon, zoom, progress=None):
        if self.bad:
            revisit.fault()
        return super().sample(lat, lon, zoom, progress)


class NoMemoFailureTest(unittest.TestCase):
    """Codex r1 #8 / review F4 on #1588 unit G: a group planned on a DEM read that failed is never kept as if whole.
    Its (plans, surface) pair stays short: every reader's build is short too (revisit.fault(here=True)) and after
    dem.SHORT_RETRY_S the next reader plans again. In a caller's scope and in a thread no build scope covers."""

    def setUp(self):
        self.db = fx.db()
        self.la, self.lo = AirportGradeTest.grid(None, 45.0, 7.0)
        self.now = [1000.0]
        p = mock.patch.object(airportgrade, "_clock", lambda: self.now[0])
        p.start()
        self.addCleanup(p.stop)

    def _apply(self, ag, dem):
        return ag.apply(self.la, self.lo, dem.fn(self.la, self.lo))

    def _check(self, run):
        dem = FaultyDem()
        ag = airportgrade.AirportGrader(self.db, dem)
        self.assertFalse(run(lambda: self._apply(ag, dem)), "planned on a stand-in: short")
        plans = ag.stats["plans"]
        self.assertGreater(plans, 0)
        dem.bad = False
        self.now[0] += 1.0
        self.assertFalse(run(lambda: self._apply(ag, dem)), "a reader of the short pair is short too")
        self.assertEqual(ag.stats["plans"], plans, "within SHORT_RETRY_S: not planned again")
        self.now[0] += airportgrade.demmod.SHORT_RETRY_S + 1.0
        good = run(lambda: self._apply(ag, dem))
        self.assertTrue(good, "planned again on the whole DEM: complete")
        self.assertEqual(ag.stats["plans"], 2 * plans)
        self.assertTrue(run(lambda: self._apply(ag, dem)), "the whole pair kept")
        self.assertEqual(ag.stats["plans"], 2 * plans)
        fresh = FaultyDem()
        fresh.bad = False
        np.testing.assert_array_equal(self._apply(ag, dem),
                                      self._apply(airportgrade.AirportGrader(self.db, fresh), fresh),
                                      "the same bits as a grader that never saw the failure")

    def test_in_a_caller_scope(self):
        def run(fn):
            with revisit.scope() as b:
                fn()
            return b.inputs_complete
        self._check(run)

    def test_in_a_bare_thread(self):
        import threading

        def run(fn):
            out = []

            def go():
                self.assertFalse(getattr(revisit._tl, "stack", None), "(no build scope covers the thread)")
                n0 = revisit.thread_faults()
                fn()
                out.append(revisit.thread_faults() == n0)
            t = threading.Thread(target=go)
            t.start()
            t.join()
            return out[0]
        self._check(run)

    def test_an_uncovered_reader_faults_the_process(self):
        """(design3 B, the rootcause check's P3) A reader of a short pair in a thread no build scope covers: its short
        read is the process's (as a DEM read's is), not its thread's alone: fault(here=True) reached no build."""
        import threading
        dem = FaultyDem()
        ag = airportgrade.AirportGrader(self.db, dem)
        with revisit.scope():
            self._apply(ag, dem)                # (planned short)
        dem.bad = False
        self.now[0] += 1.0
        got = []

        def go():
            n0 = revisit._orphans[0]
            self._apply(ag, dem)
            got.append(revisit._orphans[0] - n0)
        t = threading.Thread(target=go)
        t.start()
        t.join()
        self.assertGreater(got[0], 0)


class AreaTagTest(unittest.TestCase):
    """Review F5 on #1588 unit G: the items built on ground() but kept apart from the blocks (blockworker: anchor road
    tiles, far buildings, bridges, far geometry) carry ONE area tag in their keys: the digest of the runway groups
    whose ground can reach their box (airportgrade.area_tags), () with airports off and where none reaches, so those
    keys stay as they were; a snapshot that changes only other airports keeps them."""

    LAT, LON = 45.0, 7.0

    def db(self, length=3000.0, other=3000.0):
        import airports
        ap = fx.airport(1, "KBOX", self.LAT, self.LON, 100)
        far = fx.airport(2, "KFAR", self.LAT + 1.0, self.LON, 100)
        rows = [fx.runway(101, ap, self.LAT, self.LON, 90.0, length),
                fx.runway(201, far, self.LAT + 1.0, self.LON, 90.0, other)]
        return airports.AirportDB.from_csv(fx.to_csv([ap, far], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))

    def tag(self, db, la, lo):
        ag = None if db is None else airportgrade.AirportGrader(db, PlaneDem())
        return airportgrade.area_tags(ag, np.asarray(la, np.float64), np.asarray(lo, np.float64))

    def box(self, north_m, half_m=200.0):
        """A box half_m round the point north_m north of the runway's middle."""
        c = self.LAT + north_m / _K
        dlo = half_m / (_K * np.cos(np.radians(self.LAT)))
        mid = self.LON + 1500.0 / (_K * np.cos(np.radians(self.LAT)))
        return [c - half_m / _K, c + half_m / _K], [mid - dlo, mid + dlo]

    def test_off_and_far_keep_no_tag(self):
        self.assertEqual(self.tag(None, *self.box(0.0)), ())
        self.assertEqual(self.tag(self.db(), *self.box(20000.0)), (), "20 km off: no group reaches")
        self.assertEqual(self.tag(self.db(), [], []), ())

    def test_near_tagged_by_its_groups_alone(self):
        near = self.tag(self.db(), *self.box(900.0))
        self.assertEqual(near[:2], ("apa", airportgrade.GROUND_V))
        self.assertEqual(self.tag(self.db(other=2500.0), *self.box(900.0)), near, "another airport changed: kept")
        self.assertNotEqual(self.tag(self.db(length=2500.0), *self.box(900.0)), near, "its runway changed: moved")

    def test_superset_of_any_batch_inside(self):
        """Every group a batch inside the box grades by (its cells' or the box query's) is in the tag."""
        import airports
        db = self.db()
        la, lo = self.box(700.0, half_m=3000.0)
        tagged = {frozenset(r.id for r in g) for g in db.groups_in_box(la[0], lo[0], la[1], lo[1])}
        ag = airportgrade.AirportGrader(db, PlaneDem())
        for f in (0.1, 0.5, 0.9):
            pla = np.array([la[0] + f * (la[1] - la[0])])
            plo = np.array([lo[0] + f * (lo[1] - lo[0])])
            for g in ag._groups(pla, plo):
                self.assertIn(frozenset(r.id for r in g), tagged)
        self.assertIsInstance(airports.BOX_GROW_M, float)


class BlockworkerAreaKeyTest(unittest.TestCase):
    """Review F5: blockworker's far keys take the area tag in place of the airports-on bit where airport ground
    reaches (dev's bit elsewhere: those keys unchanged); every revisit key of an item built on ground() kept apart from
    the blocks names the area (a static check of the key sites)."""

    def setUp(self):
        import types
        import blockworker
        self.bw = blockworker
        saved = blockworker._s
        self.addCleanup(setattr, blockworker, "_s", saved)
        self.db = AreaTagTest.db(AreaTagTest())
        self.ns = types.SimpleNamespace(md=None, sea=None, airports=None)
        blockworker._s = self.ns

    def far_key(self, lat, lon):
        import farfield as ff
        lay = ff.Layout(64, 1024, mesh=True)
        return self.bw._far_key(lat, lon, ff.Tile(lay.exact_level, 0, 0), 17, 1 / 64, None, True, lay)

    def test_far_key(self):
        off = self.far_key(46.5, 7.0)
        self.assertIs(off[-1], False, "airports off: dev's bit")
        self.ns.airports = airportgrade.AirportGrader(self.db, PlaneDem())
        beyond = self.far_key(46.5, 7.0)
        self.assertEqual(beyond[:-1], off[:-1])
        self.assertIs(beyond[-1], True, "airports on, none near: dev's bit")
        near = self.far_key(45.0, 7.02)
        self.assertEqual(near[-1][:2], ("apa", airportgrade.GROUND_V), "near a runway: the area tag")

    def test_far_global_key(self):
        import mapcells
        self.ns.airports = airportgrade.AirportGrader(self.db, PlaneDem())
        c = mapcells.cell_of(45.0, 7.02)
        far = mapcells.cell_of(46.5, 7.0)
        self.assertEqual(self.bw._far_global_key(14, far.x, far.y, 15, 16, "lay")[-1], True)
        self.assertEqual(self.bw._far_global_key(14, c.x, c.y, 15, 16, "lay")[-1][:1], ("apa",))

    def test_coarse_levels_take_the_airports_off_key_and_the_bare_dem(self):
        """Codex r2 #1 / review F5: past anchor L4 and coarser than global z13 the far terrain reads the bare DEM, so
        its key is the airports-off key (dev's False), beside a runway too; the finer ones keep the area tag."""
        import farfield as ff
        import mapcells
        lay = ff.Layout(64, 1024, mesh=True)
        key = lambda level: self.bw._far_key(45.0, 7.02, ff.Tile(level, 0, 0), 17, 1 / 64, None, True, lay)  # noqa
        off5 = key(5)
        self.ns.airports = airportgrade.AirportGrader(self.db, PlaneDem())
        self.assertEqual(key(airportgrade.MAX_GRADED_LEVEL)[-1][:1], ("apa",))
        self.assertEqual(key(5), off5, "L5 beside a runway: the airports-off key")
        self.assertIs(key(5)[-1], False)
        c = mapcells.cell_of(45.0, 7.02)
        zf = airportgrade.MIN_GRADED_ZOOM
        self.assertEqual(self.bw._far_global_key(zf, c.x >> (14 - zf), c.y >> (14 - zf), 15, 16, "lay")[-1][:1],
                         ("apa",))
        self.assertIs(self.bw._far_global_key(zf - 1, c.x >> (15 - zf), c.y >> (15 - zf), 15, 16, "lay")[-1], False)
        self.ns.dem = object()
        self.assertIs(self.bw._far_dem(False), self.ns.dem, "a coarse sampler: the bare DEM")
        self.assertIsInstance(self.bw._far_dem(True), airportgrade.GradedRunwayDem)
        self.ns.airports = None
        self.assertIs(self.bw._far_dem(True), self.ns.dem)
        here = Path(__file__).resolve().parents[1]
        for name in ("blockworker.py", "earthd.py"):          # (static: every far sampler goes through the rule)
            for line in (here / name).read_text().splitlines():
                if ".wrap(" in line:
                    self.assertTrue("graded_zoom" in line or "def _far_dem" in line or "graded" in line, (name, line))

    def test_area_box(self):
        self.assertEqual(self.bw._airport_area(45.0, 7.02, -100.0, -100.0, 100.0, 100.0), ())
        self.ns.airports = airportgrade.AirportGrader(self.db, PlaneDem())
        self.assertEqual(self.bw._airport_area(45.0, 7.02, -100.0, -100.0, 100.0, 100.0)[:1], ("apa",))
        self.assertEqual(self.bw._airport_area(46.5, 7.0, -100.0, -100.0, 100.0, 100.0), ())

    @staticmethod
    def _key_src(fn):
        import inspect
        src = inspect.getsource(fn)
        k = src[src.index("revisit.key("):]
        k = k[:k.index("\n    return") if "\n    return" in k else len(k)]
        return k[:k.index("revisit.load") if "revisit.load" in k else len(k)]

    def test_key_sites_name_the_area(self):
        """Static (the SPLIT, design2 review): the far buildings, the skyline and the far geotile kinds hold an
        _airport_area part (policy tag); the anchor road tiles and the far bridges hold the ground rules instead
        (policy R: chain-holding kinds, whose chains read airport ground outside any box)."""
        for fn in (self.bw.far_buildings_tile, self.bw.skyline_tile, self.bw.far_geo):
            self.assertIn("_airport_area", self._key_src(fn), fn.__name__)
        for fn in (self.bw._roads_tile_cached, self.bw.far_bridge_tile):
            k = self._key_src(fn)
            self.assertNotIn("_airport_area", k, fn.__name__)
            self.assertIn('("rules", _ground_rules())', k, fn.__name__)


class RunFileTest(unittest.TestCase):
    """#1588 unit G design3 (A): airport availability is a per-RUN constant. earthd's main process loads the snapshot
    before any worker pool (a deadline, airports.RUN_LOAD_S: past it, or on any failure, no airports for the run: dev's
    airports-off keys), writes the runways it loaded ONCE to a run-private file (airports.write_run) and passes its
    path and sha256 in every pool's init args; a worker grades on exactly those rows, or does not start (a loud error,
    never bare ground beside graded siblings, never an automatic 'off')."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dem = PlaneDem()

    def test_a_worker_grades_on_mains_rows(self):
        import airports
        import blockworker
        db = one_runway(45.0, 7.0, more=((102, 45.004, 7.0),))
        path, sha = airports.write_run(self.tmp.name, db.lean())
        self.assertEqual(os.path.dirname(path), airports.run_dir(self.tmp.name))
        self.assertRegex(os.path.basename(path), rf"^{os.getpid()}-\d+-[0-9a-f]{{16}}\.pickle$")
        with mock.patch.object(airports.Store, "load", side_effect=AssertionError("a run worker reads no pointer")):
            g = blockworker.load_airports(self.tmp.name, self.dem, (path, sha))
        self.assertIsInstance(g, airportgrade.AirportGrader)
        want = airportgrade.AirportGrader(db.lean(), PlaneDem())
        self.assertEqual([r.id for r in g.db.runways], [r.id for r in db.runways])
        la = np.array([45.0, 45.0005, 45.002, 45.03])
        lo = np.array([7.0, 7.0005, 7.01, 7.03])
        z = self.dem.sample(la, lo, 15)
        np.testing.assert_array_equal(g.apply(la, lo, z), want.apply(la, lo, z))
        self.assertEqual(airportgrade.area_tags(g, la, lo), airportgrade.area_tags(want, la, lo))

    def test_compact_run_file_roundtrip(self):
        import airports
        db = one_runway(45.0, 7.0).lean()
        db.snapshot = "x" * 100000
        with mock.patch.dict(os.environ, BNGE_CIP_OUTPUT="1"):
            path, sha = airports.write_run(self.tmp.name, db)
        self.assertLess(os.path.getsize(path), 65536)
        restored = airports.read_run(path, sha)
        self.assertEqual(restored.snapshot, db.snapshot)
        self.assertEqual(list(restored.runways), list(db.runways))

    def test_the_run_files_rows_are_the_table(self):
        """The run file's runways are made when asked for (airports.RunwayRows): each the table's own, value and type,
        the same object every time, and none made by reading the file."""
        import airports
        db = one_runway(45.0, 7.0, more=((102, 45.004, 7.0), (103, 46.0, 8.0)))
        rows = airports.read_run(*airports.write_run(self.tmp.name, db.lean())).runways
        self.assertIsInstance(rows, airports.RunwayRows)
        self.assertEqual(rows._made, {})
        self.assertTrue(rows)
        self.assertEqual(len(rows), 3)
        self.assertIs(rows[np.int64(1)], rows[1])
        self.assertIs(rows[-1], rows[2])
        self.assertEqual(sorted(rows._made), [1, 2])
        self.assertEqual(repr(list(rows)), repr(list(db.runways)))
        self.assertEqual(list(rows), list(db.runways))
        with self.assertRaises(IndexError):
            rows[3]
        self.assertIsInstance(db.runways, list, "the server's own table as it was")
        import pickle
        bad = db.lean()
        bad.runways = airports.RunwayRows(db.runways[::-1])
        body = pickle.dumps(bad)
        with self.assertRaisesRegex(ValueError, "not unique and ascending"):
            pickle.loads(body)      # (as read_run does: ids not ascending are refused by the reader)

    def test_a_bad_hash_raises_loudly(self):
        import airports
        import blockworker
        path, sha = airports.write_run(self.tmp.name, one_runway(45.0, 7.0).lean())
        with self.assertLogs("earthd.blockworker", "ERROR"), self.assertRaises(ValueError):
            blockworker.load_airports(self.tmp.name, self.dem, (path, "0" * 64))
        with open(path, "ab") as f:
            f.write(b"x")
        with self.assertLogs("earthd.blockworker", "ERROR"), self.assertRaises(ValueError):
            blockworker.load_airports(self.tmp.name, self.dem, (path, sha))

    def test_a_missing_file_raises_loudly(self):
        import airports
        import blockworker
        gone = os.path.join(airports.run_dir(self.tmp.name), "1-1.pickle")
        with mock.patch.object(airports, "RUN_READ_WAIT_S", 0.0), \
                self.assertLogs("earthd.blockworker", "ERROR"), self.assertRaises(OSError):
            blockworker.load_airports(self.tmp.name, self.dem, (gone, "0" * 64))

    def test_not_an_airport_table_raises(self):
        import hashlib
        import pickle
        import airports
        import blockworker
        os.makedirs(airports.run_dir(self.tmp.name))
        path = os.path.join(airports.run_dir(self.tmp.name), f"{os.getpid()}-1.pickle")
        body = pickle.dumps({"not": "a db"})
        with open(path, "wb") as f:
            f.write(body)
        with self.assertLogs("earthd.blockworker", "ERROR"), self.assertRaises(TypeError):
            blockworker.load_airports(self.tmp.name, self.dem, (path, hashlib.sha256(body).hexdigest()))

    def test_every_mode_is_explicit(self):
        """True (dev's 'the pointer's copy') is no mode: a caller states POINTER (tools: the pointer's copy, None
        with a warning when there is none) or passes the run file. Anything else raises."""
        import airports
        import blockworker
        for bad in (True, 1, "20261206T000000Z-abc", ("a",), None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                blockworker.load_airports(self.tmp.name, self.dem, bad)
        db = one_runway(45.0, 7.0)
        with mock.patch.object(airports.Store, "load", lambda s, **kw: db):
            g = blockworker.load_airports(self.tmp.name, self.dem, blockworker.AIRPORTS_POINTER)
        self.assertIsInstance(g, airportgrade.AirportGrader)
        with self.assertLogs("earthd.blockworker", "WARNING"):
            self.assertIsNone(blockworker.load_airports(self.tmp.name, self.dem, blockworker.AIRPORTS_POINTER))

    def _aged(self, name, age_s=3600.0):
        import airports
        d = airports.run_dir(self.tmp.name)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, name)
        with open(path, "wb") as f:
            f.write(b"x")
        t = time.time() - age_s
        os.utime(path, (t, t))
        return path

    def test_sweep_removes_unlocked_old_runs_only(self):
        """Codex r4 #5: a run file is its server's while that server holds its OS lock (write_run: flock / msvcrt, on
        the file itself, for the run's life), whatever the PID: the sweep removes a run file only when it can take that
        lock and the file is RUN_SWEEP_AGE_S old; no PID test (another PID namespace on a shared cache saw a live
        server's PID as dead). A name past any PID (999999999999-1.pickle, P3: OverflowError) is a name, no error."""
        import subprocess
        import airports
        self.assertGreaterEqual(airports.RUN_SWEEP_AGE_S, 600.0)
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        dead = self._aged(f"{p.pid}-100.pickle")
        tmp = self._aged(f"{p.pid}-100.pickle.tmp")
        huge = self._aged("999999999999-1.pickle")
        huger = self._aged("9" * 40 + "-1.pickle")
        young = self._aged(f"{p.pid}-101.pickle", age_s=60.0)
        dead_new = self._aged(f"{p.pid}-102-{'5' * 16}.pickle")
        young_new = self._aged(f"{p.pid}-103-{'6' * 16}.pickle", age_s=60.0)
        notes = self._aged("notes.txt")
        mine, _ = airports.write_run(self.tmp.name, one_runway(45.0, 7.0).lean())
        t = time.time() - 3600.0
        os.utime(mine, (t, t))
        airports.sweep_runs(self.tmp.name)
        self.assertEqual(sorted(os.listdir(airports.run_dir(self.tmp.name))),
                         sorted(os.path.basename(x) for x in (young, young_new, notes, mine)))
        self.assertFalse(any(os.path.exists(x) for x in (dead, dead_new, tmp, huge, huger)))

    def test_a_live_run_in_another_pid_namespace_is_kept(self):
        """The witness: server A (another PID namespace: its PID is dead or another process here) holds its run file's
        lock; B's sweep keeps it, however old. Once A ends (its lock gone), B's next sweep removes it."""
        import subprocess
        import airports
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        path = self._aged(f"{p.pid}-147.pickle")
        holder = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[2]); import airports, os; "
             "fd = os.open(sys.argv[1], os.O_RDONLY | getattr(os, 'O_BINARY', 0)); "
             "assert airports._lock_run(fd); print('held', flush=True); sys.stdin.read()",
             path, str(Path(__file__).resolve().parents[1])],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        airports.sweep_runs(self.tmp.name)
        self.assertTrue(os.path.exists(path), "A's live file kept")
        holder.stdin.close()
        holder.wait(10)
        airports.sweep_runs(self.tmp.name)
        self.assertFalse(os.path.exists(path), "A ended: swept")

    def test_load_for_run(self):
        import hashlib
        import airports
        db = one_runway(45.0, 7.0)
        with mock.patch.object(airports.Store, "load", lambda s, **kw: db):
            got, run = airports.load_for_run(self.tmp.name, None)
        self.assertIs(got, db)
        path, sha = run
        with open(path, "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), sha)
        self.assertEqual([r.id for r in airports.read_run(path, sha).runways], [r.id for r in db.runways])
        self.assertEqual(airports.read_run(path, sha).airports, {}, "the lean copy: runways only")

    def test_past_the_deadline_the_run_has_no_airports(self):
        """The user (2026-12-14): a cold start waits at most RUN_LOAD_S for the snapshot; past it airports are off
        for the run (the download finishes in its thread, for the next run)."""
        import threading
        import airports
        self.assertEqual(airports.RUN_LOAD_S, 20.0)
        go = threading.Event()

        def slow(s, **kw):
            go.wait(10)
            return one_runway(45.0, 7.0)
        self.addCleanup(self._join_load)        # (runs after go.set, before the tempdir's cleanup)
        self.addCleanup(go.set)
        with mock.patch.object(airports.Store, "load", slow), self.assertLogs("earthd.airports", "WARNING"):
            self.assertEqual(airports.load_for_run(self.tmp.name, None, deadline_s=0.1), (None, False))
        d = airports.run_dir(self.tmp.name)
        self.assertEqual([n for n in (os.listdir(d) if os.path.isdir(d) else []) if n.endswith(".pickle")], [])

    @staticmethod
    def _join_load():
        import threading
        for t in threading.enumerate():
            if t.name == "airports-load":
                t.join(10)

    def test_two_writers_in_one_second_own_their_files(self):
        """Codex r5 #1: two servers in separate PID namespaces, both PID 1, write their run files in the same second:
        each gets a file of its own (a random token in the name, O_EXCL), and one's release (at its exit) never removes
        the other's file."""
        import airports
        a_db, b_db = one_runway(45.0, 7.0), one_runway(46.0, 8.0)
        with mock.patch.object(airports.os, "getpid", lambda: 1), mock.patch.object(airports.time, "time",
                                                                                    lambda: 1765700000.25):
            a, a_sha = airports.write_run(self.tmp.name, a_db.lean())
            b, b_sha = airports.write_run(self.tmp.name, b_db.lean())
        self.addCleanup(airports.release_run, b)
        self.assertNotEqual(a, b)
        self.assertRegex(os.path.basename(a), r"^1-1765700000-[0-9a-f]{16}\.pickle$")
        self.assertEqual(sorted(os.listdir(airports.run_dir(self.tmp.name))),
                         sorted(os.path.basename(x) for x in (a, b)), "no temp file, nothing else")
        airports.release_run(a)
        self.assertFalse(os.path.exists(a))
        self.assertEqual([r.id for r in airports.read_run(b, b_sha).runways], [r.id for r in b_db.runways])

    def test_the_same_name_is_never_replaced(self):
        """O_EXCL: a name that exists (the same token, pid and second) fails the write (no airports for that run); the
        file there is kept as it was."""
        import airports
        with mock.patch.object(airports.os, "getpid", lambda: 1), \
                mock.patch.object(airports.time, "time", lambda: 1765700000.0), \
                mock.patch.object(airports.secrets, "token_hex", lambda n: "ab" * n):
            a, a_sha = airports.write_run(self.tmp.name, one_runway(45.0, 7.0).lean())
            self.addCleanup(airports.release_run, a)
            with self.assertRaises(OSError):
                airports.write_run(self.tmp.name, one_runway(46.0, 8.0).lean())
        self.assertEqual([r.id for r in airports.read_run(a, a_sha).runways], [101])
        self.assertEqual(os.listdir(airports.run_dir(self.tmp.name)), [os.path.basename(a)])

    def test_release_removes_only_its_own_file(self):
        """release_run removes the file this process created only while the path still names it (the same inode);
        a path this process never wrote, or one replaced since, is left alone."""
        import airports
        a, _ = airports.write_run(self.tmp.name, one_runway(45.0, 7.0).lean())
        other = os.path.join(airports.run_dir(self.tmp.name), "7-7-" + "0" * 16 + ".pickle")
        with open(other, "wb") as f:
            f.write(b"theirs")
        airports.release_run(other)
        self.assertTrue(os.path.exists(other), "not this process's file")
        if sys.platform != "win32":     # (Windows: an open file cannot be replaced)
            with open(a + ".new", "wb") as f:
                f.write(b"theirs too")
            os.replace(a + ".new", a)
            airports.release_run(a)
            self.assertTrue(os.path.exists(a), "the path names another inode now")
            with open(a, "rb") as f:
                self.assertEqual(f.read(), b"theirs too")
        else:
            airports.release_run(a)

    def test_a_late_load_writes_nothing(self):
        """A load that finishes past the deadline writes no run file at all (not one written and removed again): the
        thread is late from the deadline on, so it never writes after the deadline, at shutdown or after its test."""
        import threading
        import airports
        go = threading.Event()
        writes = []
        real = airports.write_run

        def counted(*a, **kw):
            writes.append(a)
            return real(*a, **kw)

        def slow(s, **kw):
            go.wait(10)
            return one_runway(45.0, 7.0)
        self.addCleanup(self._join_load)
        self.addCleanup(go.set)
        with mock.patch.object(airports.Store, "load", slow), mock.patch.object(airports, "write_run", counted), \
                self.assertLogs("earthd.airports", "WARNING"):
            self.assertEqual(airports.load_for_run(self.tmp.name, None, deadline_s=0.1), (None, False))
            go.set()
            self._join_load()
        self.assertEqual(writes, [])
        d = airports.run_dir(self.tmp.name)
        self.assertEqual(os.listdir(d) if os.path.isdir(d) else [], [])

    def test_no_publication_past_the_deadline(self):
        """Codex r5 P3: main descheduled between join's expiry and its lock: a worker done past the deadline must not
        publish. The monotonic deadline is checked again at publication, under the lock (here the clock reads past
        it only at that check): no airports, its run file released."""
        import itertools
        import airports
        clock = itertools.chain([0.0, 0.0], itertools.repeat(1e9))
        db = one_runway(45.0, 7.0)
        self.addCleanup(self._join_load)
        with mock.patch.object(airports.Store, "load", lambda s, **kw: db), \
                mock.patch.object(airports, "_now", lambda: next(clock)), \
                self.assertLogs("earthd.airports", "WARNING"):
            self.assertEqual(airports.load_for_run(self.tmp.name, None, deadline_s=5.0), (None, False))
            self._join_load()
        d = airports.run_dir(self.tmp.name)
        self.assertEqual([n for n in (os.listdir(d) if os.path.isdir(d) else []) if ".pickle" in n], [])

    def _late(self, step):
        """load_for_run with `step` (a name in airports) held past the deadline, then let go: (its result, the files
        left in the run dir once the late thread is done)."""
        import threading
        import airports
        go = threading.Event()
        self.addCleanup(go.set)
        real = getattr(airports, step)

        def slow(*a, **kw):
            go.wait(10)
            return real(*a, **kw)
        db = one_runway(45.0, 7.0)
        with mock.patch.object(airports.Store, "load", lambda s, **kw: db), mock.patch.object(airports, step, slow), \
                self.assertLogs("earthd.airports", "WARNING"):
            got = airports.load_for_run(self.tmp.name, None, deadline_s=0.2)
            go.set()
            for t in threading.enumerate():
                if t.name == "airports-load":
                    t.join(10)
        d = airports.run_dir(self.tmp.name)
        return got, sorted(os.listdir(d)) if os.path.isdir(d) else []

    def test_the_deadline_covers_the_run_files_preparation(self):
        """Codex r4 #4: the snapshot loaded in 19 s, then 5 s to pickle, write and rename the run file: the start waited
        24 s and turned airports on. One deadline covers the whole preparation of the workers' snapshot (sweep, load,
        lean copy, pickle, write, rename, sha256, the refresh check); a late completion never changes the run's mode
        and leaves no run file (nobody's: the run has no airports)."""
        for step in ("write_run", "sweep_runs", "start_refresh"):
            got, left = self._late(step)
            self.assertEqual(got, (None, False), step)
            self.assertEqual([n for n in left if ".pickle" in n], [], step)

    def test_a_failure_means_no_airports(self):
        import airports

        def fail(s, **kw):
            raise airports.AirportsUnavailable("offline")
        with mock.patch.object(airports.Store, "load", fail), self.assertLogs("earthd.airports", "WARNING"):
            self.assertEqual(airports.load_for_run(self.tmp.name, None), (None, False))
        db = one_runway(45.0, 7.0)
        with mock.patch.object(airports.Store, "load", lambda s, **kw: db), \
                mock.patch.object(airports, "write_run", side_effect=OSError("disk full")), \
                self.assertLogs("earthd.airports", "WARNING"):
            self.assertEqual(airports.load_for_run(self.tmp.name, None), (None, False))

    def test_earthd_passes_the_run_file(self):
        """Static: earthd's main_async loads the airports (load_for_run) before any worker pool is made and passes the
        run file in every pool's init args (7 initargs, 8 pools: the block lanes share one call site); no pool reads
        the bare --airports switch or a generation."""
        import inspect
        import earthd
        src = inspect.getsource(earthd.main_async)
        self.assertNotIn('args.airports == "on", args.sea', src)
        self.assertNotIn("airports_gen", src)
        self.assertNotIn("loaded_gen", src)
        first_pool = min(i for i in (src.find("initializer=blockworker.init"), src.find("initializer=blockworker.init_late"))
                         if i >= 0)
        self.assertLess(src.index("airportsmod.load_for_run("), first_pool, "the run file exists before the first pool")
        self.assertEqual(src.count("airports_run, args.sea"), 7)

    def test_every_caller_states_its_mode(self):
        """Static: no call of blockworker.init / init_late / _State / load_airports in server/ or tools/ passes a
        literal True (or nothing, for _State and load_airports: Codex r5 P3, _State's default False taken silently)
        as its airports mode. A call spreading *args / **kwargs is taken as stating it."""
        root = Path(__file__).resolve().parents[2]
        pos = {"init": 8, "init_late": 8, "_State": 6, "load_airports": 2}
        bad = []
        for f in list((root / "server").rglob("*.py")) + list((root / "tools").rglob("*.py")):
            try:
                tree = ast.parse(f.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError):
                continue
            for n in ast.walk(tree):
                if not isinstance(n, ast.Call):
                    continue
                name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", None)
                if name not in pos:
                    continue
                if name in ("init", "init_late") and not (isinstance(n.func, ast.Attribute) and getattr(
                        n.func.value, "id", "") in ("bw", "blockworker")):
                    continue
                arg = next((k.value for k in n.keywords if k.arg == "airports"), None)
                if arg is None and len(n.args) > pos[name]:
                    arg = n.args[pos[name]]
                spread = any(isinstance(a, ast.Starred) for a in n.args) or any(k.arg is None for k in n.keywords)
                if (arg is None and name in ("load_airports", "_State") and not spread) or (
                        isinstance(arg, ast.Constant) and arg.value is True):
                    bad.append(f"{f.relative_to(root)}:{n.lineno}")
        self.assertEqual(bad, [])


class TunnelCoverClampTest(unittest.TestCase):
    """#1588 unit G, the drop (the user, 2026-12-14): the tunnel solve reads no airport ground, so a covered section
    under a runway or apron is solved on the DEM; where the airport ground (graded strip, smoothing) comes down below
    that section's roof, the roof would show. ground() should clamp the airport ground to the roof plus a margin over
    the covered sections only (never where no tunnel is covered, never above the DEM's own ground there).

    NOT BUILT: it needs a design call (written down in ~/bnge-aiops/handoffs/tq1588-g-impl.md, "clamp"): ground() has
    no covered-section roof today. The covered sections are the tunnel chain store's solve (blockworker.tunnel_profiles
    / earthd tunnels_of: per process, on demand, cells round the query), so a clamp read from them makes the terrain
    depend on which chains a process happened to solve first unless every ground() batch solves the chains reaching it
    (cost on every block near an airport); the alternative (the mapped tunnel ways' footprint: the airport ground never
    below the pre-airport ground over a tunnel) leaves a hump in a runway over Sepulveda-like tunnels. The stand-in seam
    below (st.tunnel_cover: the lowest ground the covered sections allow, -inf elsewhere) is the contract a build of
    either option must meet."""

    @unittest.expectedFailure
    def test_airport_ground_kept_over_a_covered_section(self):
        import types
        import blockworker
        saved = blockworker._s
        self.addCleanup(setattr, blockworker, "_s", saved)

        class Lower:
            def apply(self, la, lo, z):
                return np.asarray(z, np.float64) - 6.0       # an apron cut 6 m into a hill
        la = np.array([45.0, 45.0005, 45.001])
        lo = np.array([7.0, 7.0, 7.0])
        z = np.array([110.0, 110.0, 110.0])
        floor = np.array([-np.inf, 107.0, -np.inf])         # a covered section under the middle point: roof + margin
        blockworker._s = types.SimpleNamespace(airports=Lower(), lids=None, sea=None,
                                               tunnel_cover=lambda la, lo: floor)
        got = blockworker.ground(None, la, lo, z, yards=False)
        base = blockworker.ground(None, la, lo, z, yards=False, airports=False)
        np.testing.assert_array_equal(got[[0, 2]], base[[0, 2]] - 6.0, "no tunnel: the airport ground")
        self.assertEqual(got[1], max(base[1] - 6.0, 107.0), "over the covered section: not below its cover")


class LongBuildingAxisTest(unittest.TestCase):
    """Codex r4 #1: buildings.ground_pieces samples a long building's whole axis (every 5 m, km past the tile: the
    3 km SLAC gallery) and takes that ground's range from the mapped height of every piece; the far building kinds'
    keys tag the airport ground over their box + AIRPORT_AREA_PAD_M only. A runway beside the far end moved one tile's
    pieces and not its neighbour's (a roof step at their edge). The axis is read without the airports (as the tunnels'
    ground): its range and cuts are the same in every tile and no key needs the far end; each piece still stands on
    its own ground, inside its tile + 20 m (the tag's box)."""

    def test_the_axis_reads_no_airport_ground(self):
        import types
        import blockworker
        import buildings
        import geodesy
        saved = blockworker._s
        self.addCleanup(setattr, blockworker, "_s", saved)

        class EastApron:                        # an apron's smoothing over the building's eastern end: 8 m down
            def apply(self, la, lo, z):
                return np.asarray(z, np.float64) - np.where(np.asarray(lo) > 0.02, 8.0, 0.0)
        blockworker._s = types.SimpleNamespace(airports=EastApron(), lids=None, sea=None)
        frame = geodesy.EnuFrame(0.0, 0.0, 0.0)

        def elev(la, lo):                       # level ground with a 1 m hump: the DEM alone splits nothing past 256 m
            dem = 100.0 + np.where(np.abs(np.asarray(lo) - 0.01) < 0.0002, 1.0, 0.0)
            return blockworker.ground(None, la, lo, dem, yards=False)
        ring = np.array([[-400.0, -7.5], [2600.0, -7.5], [2600.0, 7.5], [-400.0, 7.5]])
        la, lo, _ = frame.enu_to_geodetic(np.array([0.0, 2590.0]), np.array([0.0, 0.0]), 0.0)
        z = elev(np.asarray(la), np.asarray(lo))
        self.assertEqual(float(z[0] - z[1]), 8.0, "(the apron reaches the eastern end)")
        pieces, drop = buildings.ground_pieces(frame, ring, 0.0, 0.0, elev)
        free_pieces, free_drop = buildings.ground_pieces(frame, ring, 0.0, 0.0, blockworker.airport_free(elev))
        self.assertEqual(drop, free_drop)
        self.assertEqual(drop, 1.0, "the DEM's own range along it")
        self.assertEqual(len(pieces), len(free_pieces))
        for a, b in zip(pieces, free_pieces):
            np.testing.assert_array_equal(a, b)


class ChainStoreGroundTest(unittest.TestCase):
    """Codex r3 #4 (design3 change C): the thread-wide airport_free flag of a tunnel's bore fit reached a bridge
    chain store solved inside it (a profile pin's nested solve): its first solve read airport-free ground and the
    shared store kept those heights; bridge-first gave airport-aware ones. Each chain store's elev now sets the mode at
    its own boundary (_chain_store, the create and the late got.elev path): bridges airport-aware, tunnels airport-
    free, whoever asks first; _elev_stage1 (also handed straight to roadsys.pins_near) is airport-aware itself."""

    def setUp(self):
        import threading
        import types
        import blockworker
        self.bw = blockworker
        st = types.SimpleNamespace(lock=threading.Lock(), md=None, airports="AIR", grading=False)
        p = mock.patch.object(blockworker, "_s", st)
        p.start()
        self.addCleanup(p.stop)
        j = mock.patch.object(blockworker, "_joint_built", lambda: False)
        j.start()
        self.addCleanup(j.stop)

    def _seen(self):
        seen = []

        def elev(la, lo):
            seen.append(self.bw.airports_of(self.bw._st()))
            return la
        elev.tag = "elev-x"
        return seen, elev

    def test_a_bridge_store_reads_airports_inside_a_tunnel_fit(self):
        import roads as roadsmod
        for name, late in (("bridges", False), ("nav_bridges", True), ("far_bridges_15", False)):
            seen, elev = self._seen()
            if late:        # (made reading only, by another's prefer; its elev given later)
                self.bw._chain_store(name, roadsmod.BridgeProfiles, None)
            cs = self.bw._chain_store(name, roadsmod.BridgeProfiles, elev)
            self.bw.airport_free(lambda la, lo: cs.elev(la, lo))(1.0, 2.0)
            cs.elev(1.0, 2.0)
            self.assertEqual(seen, ["AIR", "AIR"], name)
            self.assertEqual(getattr(cs.elev, "tag", None), "elev-x", "the same tag: dev's memo keys")

    def test_a_tunnel_store_reads_no_airports(self):
        """A tunnel region store's own ground (the bore fit's, an end with no grading) reads no airports though called
        outside any airport_free; the ChainStore's elev, its views' read side (portal walls on the terrain:
        test_plancache AirportPlanGuardTest's r2 #5 witness), keeps them. Also on the late path (a region store made
        before the chain store had its elev)."""
        import geodesy
        import roads as roadsmod
        seen, elev = self._seen()
        view = self.bw.tunnel_profiles(None, geodesy.EnuFrame(45.0, 7.0), elev)
        view.cs.store_at(45.0, 7.0).elev(1.0, 2.0)
        view.elev(1.0, 2.0)
        self.assertEqual(seen, [None, "AIR"])
        seen, elev = self._seen()
        late = self.bw._chain_store("tunnels_late", roadsmod.TunnelProfiles, None)
        st = late.store_at(45.0, 7.0)
        self.assertIs(self.bw._chain_store("tunnels_late", roadsmod.TunnelProfiles, elev), late)
        st.elev(1.0, 2.0)
        late.elev(1.0, 2.0)
        self.assertEqual(seen, [None, "AIR"])

    def test_stage1_is_airport_aware(self):
        seen = []

        def ground(frame, la, lo, z, g=None, **kw):
            seen.append(self.bw.airports_of(self.bw._st()))
            return z
        with mock.patch.object(self.bw, "ground", ground), \
                mock.patch.object(self.bw, "sample_at_zoom", lambda la, lo: np.zeros(np.shape(la))):
            self.bw.airport_free(self.bw._elev_stage1)(np.array([1.0]), np.array([2.0]))
            self.assertFalse(getattr(self.bw._no_airports, "on", False), "the flag restored")
        self.assertEqual(seen, ["AIR"])


def _kept_solve(self, todo, *a, **kw):
    """BridgeProfiles.parts_todo stand-in: the chain's approach pin from its deck knots' ground (self.elev at the knots:
    100 m of DEM, +2 m where an apron hump lies under them), dz -0.4 m per m over 100; the first solve kept, as the
    store keeps it for every later reader."""
    z = float(np.asarray(self.elev(np.array([45.0]), np.array([7.0])), np.float64).reshape(-1)[0])
    with self.lock:
        for k, _f, _i in todo:
            self.__dict__.setdefault("profile_of", {})[k] = k
            self.__dict__.setdefault("profiles", {}).setdefault(k, {"dz": round(-0.4 * (z - 100.0), 6)})
    return []


class TunnelPinGroundTest(unittest.TestCase):
    """Codex r4 #2 (P2-2), BNE_ROADSHAPE=profile: a short covered road under a bridge approach whose deck knots sit on
    an apron hump beside a runway. The tunnel region store's own ground (airport_free: the bore fit's) graded its points
    through the plans' second stage: g.apply(pinned) -> _pin_field -> PROFILE_PINS (_profile_pins) -> the "bridges"
    store, whose ground (_elev_stage1) turns the airports back on: a -0.8 m pin lowered the vault 5.3 -> 4.5 m with
    airports on, not off. The tunnel's ground must be the same whatever the airports, its pins too; the bridges stay
    airport-aware (r3 #4, change C: a tunnel-first read never changes their heights) and the view's read side
    (ChainView.elev, the portal walls) stays as given (Builder 14)."""

    def setUp(self):
        import blockworker
        import roads as roadsmod
        import roadshape
        import roadsys
        self.bw = blockworker
        for target, attr, val in ((blockworker, "_joint_built", lambda: True), (roadshape, "PROFILE_BUILT", True),
                                  (roadsys, "HEIGHTS", False),
                                  (blockworker, "sample_at_zoom", lambda la, lo: np.full(np.shape(la), 100.0)),
                                  (blockworker, "_cell_bridge_parts",
                                   lambda key: [(("w1", 0), None, 0, (45.0, 7.0), (45.0, 7.0, 45.0, 7.0))]),
                                  (roadsmod.BridgeProfiles, "parts_todo", _kept_solve),
                                  (roadshape, "pins_near", lambda recs, *a: [r["dz"] for r in recs])):
            p = mock.patch.object(target, attr, val)
            p.start()
            self.addCleanup(p.stop)
        saved = blockworker._s
        self.addCleanup(setattr, blockworker, "_s", saved)

    def _state(self, airports):
        import threading
        import types

        class Hump:                 # the apron hump beside the runway: +2 m
            def apply(self, la, lo, z):
                return np.asarray(z, np.float64) + 2.0
        self.bw._s = types.SimpleNamespace(lock=threading.Lock(), md=None, grading=False, lids=None, sea=None,
                                           airports=Hump() if airports else None)
        return self.bw._s

    def _tile_elev(self, la, lo):
        """A road tile's ground: graded (here: the DEM and the airports), then the second stage's pins."""
        z = self.bw.ground(None, la, lo, np.full(np.shape(la), 100.0), yards=False)
        return z + sum(self.bw._profile_pins(None, 45.0, 7.0, 45.0, 7.0, 10.0))

    def _tunnel_ground(self, bridge_first=False):
        import geodesy
        la, lo = np.array([45.0]), np.array([7.0])
        pins = self.bw._profile_pins(None, 45.0, 7.0, 45.0, 7.0, 10.0) if bridge_first else None
        view = self.bw.tunnel_profiles(None, geodesy.EnuFrame(45.0, 7.0), self._tile_elev)
        fit = float(view.cs.store_at(45.0, 7.0).elev(la, lo)[0])
        return fit, float(view.elev(la, lo)[0]), pins, self.bw._profile_pins(None, 45.0, 7.0, 45.0, 7.0, 10.0)

    def test_the_bore_fit_ground_is_the_same_with_airports_on_and_off(self):
        self._state(False)
        off, off_view, _p, off_pins = self._tunnel_ground()
        self.assertEqual((off, off_view, off_pins), (100.0, 100.0, [0.0]))
        for bridge_first in (False, True):
            st = self._state(True)
            fit, view, before, after = self._tunnel_ground(bridge_first)
            self.assertEqual(fit, off, f"the bore fit's ground, airports on (bridge first: {bridge_first})")
            self.assertEqual(after, [-0.8], "the bridges stay airport-aware, whoever asked first")
            if bridge_first:
                self.assertEqual(before, [-0.8])
            self.assertEqual(view, 102.0 - 0.8, "the view's read side (portal walls) as given: airport-aware")
            self.assertIn("bridges", st.chain_stores)

    def test_airports_off_use_the_one_bridge_store(self):
        """Airports off: the tunnel's pins come from the same "bridges" store as dev's (no second store, no solve)."""
        st = self._state(False)
        self._tunnel_ground()
        self.assertEqual(sorted(st.chain_stores), ["bridges", "tunnels"])


class GroupBoundsTest(unittest.TestCase):
    """design3 change D and Codex r3 #10-#13."""

    def setUp(self):
        self.dem = PlaneDem()

    def test_the_crowd_bit_is_in_the_area_tag(self):
        """#10: a remote strip, outside the item's box but inside CROWD_M of the local runway, crowds the local group
        out of all airport ground; the area tag of a box on the local runway changes with it (the same local rows)."""
        la, lo = np.array([45.0, 45.001]), np.array([7.0, 7.001])
        with mock.patch.object(airportgrade, "CROWD_MAX", 2):
            calm = airportgrade.AirportGrader(one_runway(45.0, 7.0, more=((102, 45.0, 7.15),)), self.dem)
            crowd = airportgrade.AirportGrader(one_runway(45.0, 7.0, more=((102, 45.0, 7.15), (103, 45.02, 7.15))),
                                               self.dem)
            z = self.dem.sample(la, lo, 15)
            self.assertFalse(np.array_equal(calm.apply(la, lo, z), z), "graded")
            np.testing.assert_array_equal(crowd.apply(la, lo, z), z, "crowded: no airport ground")
            self.assertEqual([[r.id for r in g] for g in calm.db.groups_in_box(45.0, 7.0, 45.001, 7.001)],
                             [[r.id for r in g] for g in crowd.db.groups_in_box(45.0, 7.0, 45.001, 7.001)],
                             "(the same local rows: the remote strips are outside the box)")
            self.assertNotEqual(airportgrade.area_tags(calm, la, lo), airportgrade.area_tags(crowd, la, lo))

    def test_a_group_over_the_size_bound_gets_no_ground(self):
        """#13: a connected group of more than MAX_GROUP_RUNWAYS runways is not planned (the hostile-input bound on
        plan_group's pairwise fitting; the real file's largest group has 8)."""
        import airports
        self.assertEqual(airportgrade.MAX_GROUP_RUNWAYS, 32)
        ap = fx.airport(1, "KBIG", 45.0, 7.0, 100)
        rows = [fx.runway(200 + i, ap, 45.0 + 0.0009 * i, 7.0, 90.0, 3000.0) for i in range(33)]
        db = airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))
        g = airportgrade.AirportGrader(db, self.dem)
        la, lo = np.array([45.0, 45.01]), np.array([7.01, 7.01])
        self.assertEqual(len(db.group(db.runways[0])), 33, "(one connected group)")
        z = self.dem.sample(la, lo, 15)
        with self.assertLogs("earthd.airportgrade", "WARNING"):
            np.testing.assert_array_equal(g.apply(la, lo, z), z)
        self.assertEqual(g.stats["plans"], 0, "never planned")

    def test_a_pole_inside_the_reach(self):
        """#11: a 3 km east-west runway centred 500 m from the South Pole: a point 50 m from the pole toward its centre
        (450 m off its centreline, inside the smoothing) finds the group alone as beside the centre."""
        import airports
        c_la = -90.0 + 500.0 / 111195.0
        le = airports._offset(c_la, 0.0, 270.0, 1500.0)
        he = airports._offset(c_la, 0.0, 90.0, 1500.0)
        ap = fx.airport(1, "NZSP", c_la, 0.0, 9000)
        row = fx.runway(101, ap, le[0], le[1], airports._bearing(le[0], le[1], he[0], he[1])[0], 3000.0)
        row["he_latitude_deg"], row["he_longitude_deg"] = f"{he[0]:.8f}", f"{he[1]:.8f}"
        db = airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv([row], fx.RUNWAY_COLS))
        self.assertEqual(len(db.runways), 1)
        group = db.group(db.runways[0])
        p_la = -90.0 + 50.0 / 111195.0
        box = db.influence_box(group)
        self.assertTrue(airports.in_box(box, np.array([p_la]), np.array([0.0])).all(), box)
        self.assertEqual(box[0], -90.0)
        self.assertEqual(box[3], 360.0)
        g = airportgrade.AirportGrader(db, self.dem)
        alone = g._groups(np.array([p_la]), np.array([0.0]))
        both = g._groups(np.array([p_la, c_la]), np.array([0.0, 0.0]))
        self.assertEqual([[r.id for r in x] for x in alone], [[101]])
        self.assertEqual([[r.id for r in x] for x in alone], [[r.id for r in x] for x in both])

    def test_an_older_parsed_copy_is_not_read(self):
        """#12: dev's parser (v4) kept rows G's parser drops (an id past MAX_ROW_ID; a missing id as 0): a v4 copy of a
        snapshot holds other runways than its CSV. The parsed format is 5: the CSV is parsed again."""
        import json
        import pickle
        import tempfile
        import airports
        self.assertEqual(airports.Store.PARSED_V, 5)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        csv_db = one_runway(45.0, 7.0)
        ap = fx.airport(1, "KBOX", 45.0, 7.0, 100)
        a_csv = fx.to_csv([ap], fx.AIRPORT_COLS)
        r_csv = fx.to_csv([fx.runway(101, ap, 45.0, 7.0, 90.0, 3000.0)], fx.RUNWAY_COLS)
        store = airports.Store(tmp.name, None)
        d = os.path.join(store.root, "g1")
        os.makedirs(d)
        for n, b in (("airports.csv", a_csv), ("runways.csv", r_csv)):
            with open(os.path.join(d, n), "wb") as f:
                f.write(b)
        with open(os.path.join(d, "parsed.v4.pickle"), "wb") as f:
            pickle.dump(one_runway(45.0, 7.0, rid=2 ** 54 // 2 ** 20, more=((102, 45.01, 7.0),)), f)
        with open(store.pointer_path, "w") as f:
            json.dump({"gen": "g1", "checked": store.wall(), "downloaded": store.wall()}, f)
        got = store.load(max_age=float("inf"))
        self.assertEqual([r.id for r in got.runways], [r.id for r in csv_db.runways])


def _brute_components(boxes):
    """runwaygeom.groups' pair loop before the grid (Codex r4 #3): every pair, closed lat/lon box overlap, union to the
    smaller root. The component of each index, as its smallest member."""
    parent = list(range(len(boxes)))

    def find(i):
        while parent[i] != i:
            i = parent[i]
        return i
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            if not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1]):
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)
    return [find(i) for i in range(len(boxes))]


class GroupDiscoveryCostTest(unittest.TestCase):
    """Codex r4 #3: runwaygeom.groups tested every pair of the candidates AirportDB.group found (10,000 strips on a
    1,800 m grid: 49,995,000 box tests) before any crowd bound. A grid of the boxes tests only pairs sharing a cell:
    the same overlapping pairs, so the same components (fuzz against the pair loop)."""

    def _fuzz_boxes(self, rng, n):
        c = runwaygeom.GROUP_CELL_DEG
        out = []
        for _ in range(n):
            kind = rng.integers(0, 10)
            la, lo = rng.uniform(-1.0, 1.0), rng.uniform(-1.0, 1.0)
            if kind == 0:                       # on the cell lines exactly (closed edges touching there)
                la, lo = c * rng.integers(-20, 20), c * rng.integers(-20, 20)
                w, h = c * rng.integers(0, 3), c * rng.integers(0, 3)
            elif kind == 1:                     # wide (polar / antimeridian-like spans)
                la = rng.uniform(80.0, 89.9)
                w, h = rng.uniform(0.0, 2.0), rng.uniform(10.0, 360.0)
            elif kind == 2:                     # a point
                w = h = 0.0
            else:
                w, h = rng.uniform(0.0, 0.2) ** 2, rng.uniform(0.0, 0.2) ** 2
            b = [la, lo, la + w, lo + h]
            if kind == 3 and rng.integers(0, 4) == 0:
                b[rng.integers(0, 4)] = [float("nan"), float("inf"), -float("inf")][rng.integers(0, 3)]
            out.append(tuple(float(v) for v in b))
        return out

    def test_the_grid_finds_the_pair_loops_components(self):
        rng = np.random.default_rng(1588)
        for n in (0, 1, 2, 7, 60, 400):
            for _ in range(6):
                boxes = self._fuzz_boxes(rng, n)
                self.assertEqual(runwaygeom._components(boxes), _brute_components(boxes), n)
        boxes = [(0.0, 0.0, runwaygeom.GROUP_CELL_DEG, 0.01), (runwaygeom.GROUP_CELL_DEG, 0.0, 0.2, 0.01),
                 (0.2, 0.01, 0.3, 0.02)]
        self.assertEqual(runwaygeom._components(boxes), [0, 0, 0], "(closed edges on a cell line meet)")

    def test_groups_are_the_pair_loops_on_real_runways(self):
        import airports
        rng = np.random.default_rng(7)
        ap = fx.airport(1, "KFZZ", 45.0, 7.0, 100)
        rows = [fx.runway(300 + i, ap, 45.0 + rng.uniform(0, 0.15), 7.0 + rng.uniform(0, 0.15),
                          float(rng.uniform(0, 180)), float(rng.uniform(300, 4000))) for i in range(80)]
        db = airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))
        got = runwaygeom.groups(db.runways)
        with mock.patch.object(runwaygeom, "_components", lambda boxes, stats=None: _brute_components(boxes)):
            want = runwaygeom.groups(db.runways)
        self.assertEqual([[r.id for r in g] for g in got], [[r.id for r in g] for g in want])
        self.assertGreater(len(got), 1)
        self.assertLess(len(got), 80)

    def test_ten_thousand_strips_cost_a_bounded_number_of_box_tests(self):
        """The witness: 100 x 100 surveyed 150 m strips 1,800 m apart near the equator (each its own group); the
        query beside one strip reaches them all through the pair test, then tests ~ a few dozen boxes each. Since the
        candidate cap (Codex r6 P2) the query stops at airports.GROUP_CAP of them (capped: graded by nothing), so
        runwaygeom.groups of the whole grid is measured directly."""
        import airports
        ap = fx.airport(1, "KGRD", 0.0, 0.0, 100)
        step = 1800.0 / 111195.0
        rows = [fx.runway(1000 + 100 * a + b, ap, a * step, b * step, 90.0, 150.0, width_m=18.0)
                for a in range(100) for b in range(100)]
        db = airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))
        self.assertEqual(len(db.runways), 10000)
        stats = {}
        real = runwaygeom._components
        with mock.patch.object(runwaygeom, "_components", lambda boxes, s=None: real(boxes, stats)):
            g = db.group(db.runways[0])
            self.assertEqual(stats, {}, "(capped before any box test)")
            got = runwaygeom.groups(db.runways)
        self.assertEqual([r.id for r in g], [1000])
        self.assertTrue(db.capped(db.runways[0]) and db.capped(db.runways[-1]))
        self.assertEqual(len(got), 10000)
        self.assertEqual(stats.get("boxes"), 10000)
        self.assertLess(stats["tests"], 20 * 10000, stats)


class AntimeridianDiscoveryTest(unittest.TestCase):
    """Codex r5 #2: across 180 degrees group discovery was quadratic twice: airports._band gave up (None: every runway
    a candidate) when its longitude interval reached the antimeridian, and runwaygeom._components sent every box whose
    raw longitude span crosses it (-180 .. 180) to the all-pairs list. The latitude prefilter survives a wrap (modular
    longitudes) and wide boxes are indexed by their latitude rows; the results are the brute force's bit for bit (the
    same closed raw-longitude overlap: a box across 180 still meets everything in its latitudes)."""

    @staticmethod
    def _wrap_boxes(rng, n):
        out = []
        for _ in range(n):
            kind = rng.integers(0, 6)
            la = rng.uniform(-2.0, 2.0)
            h = rng.uniform(0.0, 0.08)
            if kind == 0:                       # a strip across 180: raw span ~ -180 .. 180
                lo0, lo1 = -180.0 + rng.uniform(0, 0.01), 180.0 - rng.uniform(0, 0.01)
            elif kind == 1:                     # beside 180, east or west
                lo0 = rng.choice([-180.0, 179.9]) + rng.uniform(0, 0.09)
                lo1 = lo0 + rng.uniform(0, 0.05)
            elif kind == 2:                     # polar-like: every longitude, a band of latitudes
                la, h = rng.uniform(84.0, 89.0), rng.uniform(0.0, 1.0)
                lo0, lo1 = -180.0, 180.0
            elif kind == 3:                     # tall: many latitude rows
                h = rng.uniform(0.5, 6.0)
                lo0, lo1 = -180.0, 180.0
            elif kind == 4 and rng.integers(0, 3) == 0:     # broken
                b = [la, -180.0, la + h, 180.0]
                b[rng.integers(0, 4)] = [float("nan"), float("inf"), -float("inf")][rng.integers(0, 3)]
                out.append(tuple(float(v) for v in b))
                continue
            else:                               # ordinary
                lo0 = rng.uniform(-1.0, 1.0)
                lo1 = lo0 + rng.uniform(0, 0.05)
            out.append((float(la), float(lo0), float(la + h), float(lo1)))
        return out

    def test_components_across_180_are_the_pair_loops(self):
        rng = np.random.default_rng(15885)
        for n in (1, 2, 9, 70, 300):
            for _ in range(8):
                boxes = self._wrap_boxes(rng, n)
                self.assertEqual(runwaygeom._components(boxes), _brute_components(boxes), n)
        c = runwaygeom.GROUP_CELL_DEG
        boxes = [(0.0, -180.0, c, 180.0), (c, 0.0, 2 * c, 0.001), (2 * c, -179.99, 3 * c, 179.99)]
        self.assertEqual(runwaygeom._components(boxes), [0, 0, 0], "(closed latitude edges on a row line meet)")

    @staticmethod
    def _db(rows):
        import airports
        ap = fx.airport(1, "KAMX", 0.0, 179.9, 100)
        return airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))

    def test_discovery_across_180_is_the_brute_forces(self):
        """Random strips either side of and across 180 degrees (and near a pole): every runway's group, near(),
        count_near and groups_in_box are those of the brute force (no prefilter, the pair loop)."""
        import airports
        rng = np.random.default_rng(1801)
        ap = fx.airport(1, "KAMX", 0.0, 179.9, 100)
        for trial in range(6):
            rows = []
            base = [(-40.0, 0.0), (0.0, 0.0), (60.0, 0.0), (86.5, 0.0)][trial % 4]
            for i in range(70):
                la = base[0] + rng.uniform(-0.12, 0.12)
                lo = (180.0 + rng.uniform(-0.12, 0.12) + 180.0) % 360.0 - 180.0
                rows.append(fx.runway(500 + i, ap, la, lo, float(rng.uniform(0, 180)), float(rng.uniform(150, 3500)),
                                      width_m=float(rng.uniform(18, 60))))
            db = self._db(rows)
            ref = self._db(rows)
            with mock.patch.object(airports, "_band", lambda *a, **kw: None), \
                    mock.patch.object(runwaygeom, "_components", lambda boxes, stats=None: _brute_components(boxes)):
                want_g = [[r.id for r in ref.group(rw)] for rw in ref.runways]
                want_n = [[(round(d, 6), r.id) for d, r in ref.near(base[0], 179.99, 9000.0)],
                          [(round(d, 6), r.id) for d, r in ref.near(base[0], -179.99, 9000.0)]]
                want_c = [ref.count_near(rw, 6000.0) for rw in ref.runways]
                want_b = [[r.id for r in g] for g in ref.groups_in_box(base[0] - 0.1, 179.9, base[0] + 0.1, -179.9)]
            self.assertEqual([[r.id for r in db.group(rw)] for rw in db.runways], want_g, trial)
            self.assertEqual([[(round(d, 6), r.id) for d, r in db.near(base[0], 179.99, 9000.0)],
                              [(round(d, 6), r.id) for d, r in db.near(base[0], -179.99, 9000.0)]], want_n, trial)
            self.assertEqual([db.count_near(rw, 6000.0) for rw in db.runways], want_c, trial)
            self.assertEqual([[r.id for r in g] for g in db.groups_in_box(base[0] - 0.1, 179.9, base[0] + 0.1,
                                                                              -179.9)], want_b, trial)
            self.assertGreater(sum(len(g) > 1 for g in want_g), 0, "(some groups join)")

    def test_ten_thousand_strips_on_180_cost_a_bounded_number_of_tests(self):
        """Codex's witness: 10,000 surveyed east-west strips of 150 m centred on 180 degrees (ends either side),
        ascending ids, latitudes from -81 spaced 0.0162 degrees north. The pair test chains them all (midpoints ~1,801 m
        apart, its radius ~2,326 m); each is its own grading group. Was 49,995,000 pair tests (_related) and as many
        box tests; now a few per strip each."""
        import math
        import airports
        ap = fx.airport(1, "KAMX", -81.0, 180.0, 100)
        rows = []
        for k in range(10000):
            la = -81.0 + 0.0162 * k
            dlo = math.degrees(75.0 / (airports.EARTH_R * math.cos(math.radians(la))))
            rows.append(fx.runway(1000 + k, ap, la, 180.0 - dlo, 90.0, 150.0, width_m=18.0))
        db = airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))
        self.assertEqual(len(db.runways), 10000)
        self.assertLess(db._le[0, 1] * db._he[0, 1], 0.0, "(ends either side of 180)")
        stats, pairs = {}, [0]
        real_c, real_r = runwaygeom._components, airports.AirportDB._related

        def related(s, i, j):
            pairs[0] += 1
            if pairs[0] > 20 * 10000:
                raise AssertionError("over 200,000 pair tests (quadratic)")
            return real_r(s, i, j)
        with mock.patch.object(runwaygeom, "_components", lambda boxes, s=None: real_c(boxes, stats)), \
                mock.patch.object(airports.AirportDB, "_related", related):
            g = db.group(db.runways[0])
            self.assertEqual(stats, {}, "(capped at airports.GROUP_CAP strips, Codex r6 P2: before any box test)")
            last = db.group(db.runways[9999])
            got = runwaygeom.groups(db.runways)          # (the grid across 180 on the whole chain, measured directly)
        self.assertEqual([r.id for r in g], [1000])
        self.assertTrue(db.capped(db.runways[0]) and db.capped(db.runways[9999]))
        self.assertEqual(len(got), 10000)
        self.assertEqual(stats.get("boxes"), 10000)
        self.assertLess(pairs[0], 20 * 10000)
        self.assertLess(stats["tests"], 20 * 10000, stats)
        self.assertEqual([r.id for r in last], [10999])


def _dense_witness_rows(shuffle=None):
    """Codex r6's witness: 12 surveyed east-west 150 m strips 1,800 m apart on the equator (midpoints x = -21,600 ..
    -1,800 m), cluster A of 5,000 strips within 10 m of (0, 0) and cluster B of 5,000 within 10 m of (1,800, 1,800)
    (2,546 m from A: past the pair test's ~2,326 m, inside its band). Ids ascending west to east, then A, then B."""
    ap = fx.airport(1, "KDNS", 0.0, 0.0, 100)
    m = 1.0 / 111195.0                              # degrees per metre (at the equator)
    rng = np.random.default_rng(15886)
    pts = [(0.0, float(x)) for x in range(-21600, 0, 1800)]
    pts += [tuple(rng.uniform(-7.0, 7.0, 2)) for _ in range(5000)]
    pts += [tuple(1800.0 + rng.uniform(-7.0, 7.0, 2)) for _ in range(5000)]
    rows = [fx.runway(1000 + k, ap, y * m, (x - 75.0) * m, 90.0, 150.0, width_m=18.0) for k, (y, x) in enumerate(pts)]
    if shuffle is not None:
        shuffle.shuffle(rows)
    return ap, rows


class CandidateCapTest(unittest.TestCase):
    """Codex r6 P2: a chain of strips led a query into dense clusters, and every A member's band held all of B (pair
    tests A x B: 25,000,000 _related, 12,497,500 box tests) before the crowd and group limits. A query's candidate
    set is capped (airports.GROUP_CAP): a P-component of more runways, or a member whose band holds more, is capped,
    graded by nothing (airportgrade's crowded path), whichever member asks first."""

    LIMIT = 200000

    def _db(self, shuffle=None):
        import airports
        ap, rows = _dense_witness_rows(shuffle)
        return airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))

    def _counted(self):
        """A context counting _related calls and _components box tests; over LIMIT in all raises (quadratic)."""
        import contextlib
        import airports
        n = {"pairs": 0, "boxes": 0}
        real_c, real_r = runwaygeom._components, airports.AirportDB._related
        limit = self.LIMIT

        def related(s, i, j):
            n["pairs"] += 1
            if n["pairs"] + n["boxes"] > limit:
                raise AssertionError(f"over {limit} pair and box tests (quadratic): {n}")
            return real_r(s, i, j)

        def components(boxes, stats=None):
            st = {}
            out = real_c(boxes, st)
            n["boxes"] += st.get("tests", 0)
            if stats is not None:
                stats.update(st)
            if n["pairs"] + n["boxes"] > limit:
                raise AssertionError(f"over {limit} pair and box tests (quadratic): {n}")
            return out

        @contextlib.contextmanager
        def ctx():
            with mock.patch.object(runwaygeom, "_components", components), \
                    mock.patch.object(airports.AirportDB, "_related", related):
                yield n
        return ctx()

    def test_r6_witness_is_bounded_and_off(self):
        db = self._db()
        self.assertEqual(len(db.runways), 10012)
        west = db.runways[0]
        with self._counted() as n:
            g = db.group(west)
            a, b = db.group(db.runways[12]), db.group(db.runways[-1])
        self.assertEqual([r.id for r in g], [west.id])
        self.assertEqual(([r.id for r in a], [r.id for r in b]), ([db.runways[12].id], [db.runways[-1].id]))
        self.assertLess(n["pairs"] + n["boxes"], self.LIMIT, n)
        ag = airportgrade.AirportGrader(db, PlaneDem())
        self.assertTrue(ag._crowded(g), "(capped: no airport ground)")
        la, lo = np.meshgrid(np.linspace(-0.001, 0.001, 9), west.center[1] + np.linspace(-0.001, 0.001, 9))
        with self._counted() as n:
            self.assertEqual(ag._groups(la.ravel(), lo.ravel()), [])
        self.assertLess(n["pairs"] + n["boxes"], self.LIMIT, n)

    def test_far_path_skips_influence_box_of_crowded_groups(self):
        """The far path (a box over MAX_CELLS cells) drops crowded / capped groups before their influence_box (tq1588-g
        fix read 3: ~1.8 s of the r6 witness's 3.4 s cold far tile was influence_box on 10,012 capped singletons). Both
        are pure filters: the groups kept are the same; a kept group's box is still computed."""
        import airports
        import mapcells
        db = self._db()
        ag = airportgrade.AirportGrader(db, PlaneDem())
        la, lo = np.array([-0.25, 0.25]), np.array([-0.25, 0.25])
        with self.assertRaises(ValueError):
            mapcells.cells_for_bbox(-0.25, -0.25, 0.25, 0.25, max_cells=airportgrade.MAX_CELLS)
        calls = []
        real = airports.AirportDB.influence_box
        with mock.patch.object(airports.AirportDB, "influence_box", lambda s, g: calls.append(g) or real(s, g)):
            self.assertEqual(ag._groups(la, lo), [])
        self.assertEqual(len(calls), 0, "(every group crowded: no influence box)")
        db2, _, kept = self._mixed_db()
        ag2 = airportgrade.AirportGrader(db2, PlaneDem())
        la, lo = np.meshgrid(40.0 + np.linspace(-0.25, 0.25, 21), np.linspace(-0.25, 0.25, 21))
        la, lo = la.ravel(), lo.ravel()                 # (a point at the airport, (40, 0))
        calls.clear()
        with mock.patch.object(airports.AirportDB, "influence_box", lambda s, g: calls.append(g) or real(s, g)):
            got = ag2._groups(la, lo)
        self.assertEqual([sorted(r.id for r in g) for g in got], [list(range(5000, 5006))])
        self.assertEqual(len(calls), 1, "(the kept group's box)")

    @staticmethod
    def _mixed_rows():
        """-> (airports, rows, capped ids, kept ids). A chain of 400 strips 1,800 m apart (over GROUP_CAP connected:
        capped), clusters C of 300 strips within 10 m and D of 100 at (1,800, 1,800) m from it (neither component over
        the cap, but their bands hold 400: capped), a chain of 300 (under the cap: kept), and a 6-runway airport."""
        m = 1.0 / 111195.0
        rng = np.random.default_rng(1589)
        ap, big = fx.airport(1, "KMIX", 0.0, 0.0, 100), fx.airport(2, "KBIG", 40.0, 0.0, 100)
        rows, capped, kept = [], [], []

        def strip(rid, la, x, y, out):
            rows.append(fx.runway(rid, ap, la + y * m, (x - 75.0) * m, 90.0, 150.0, width_m=18.0))
            out.append(rid)
        for k in range(400):
            strip(2000 + k, 10.0, 1800.0 * k, 0.0, capped)
        for k in range(300):
            strip(3000 + k, 20.0, *rng.uniform(-7.0, 7.0, 2), capped)
        for k in range(100):
            strip(3500 + k, 20.0, *(1800.0 + rng.uniform(-7.0, 7.0, 2)), capped)
        for k in range(300):
            strip(4000 + k, 30.0, 1800.0 * k, 0.0, kept)
        for k, (dy, dx, hd, ln) in enumerate([(0, 0, 40, 3000), (300, 200, 40, 2800), (-900, 400, 130, 2200),
                                              (1500, -800, 90, 1800), (200, 1500, 175, 1200), (-400, -600, 10, 900)]):
            rows.append(fx.runway(5000 + k, big, 40.0 + dy * m, dx * m, float(hd), float(ln)))
            kept.append(5000 + k)
        return [ap, big], rows, capped, kept

    def _mixed_db(self, seed=None):
        import airports
        aps, rows, capped, kept = self._mixed_rows()
        if seed is not None:
            np.random.default_rng(seed).shuffle(rows)
        db = airports.AirportDB.from_csv(fx.to_csv(aps, fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))
        return db, capped, kept

    def test_the_cap_is_the_same_from_any_member_in_any_order(self):
        import threading
        _, _, capped, kept = self._mixed_rows()
        want = {rid: True for rid in capped} | {rid: False for rid in kept}
        for trial in range(3):
            db, _, _ = self._mixed_db(seed=trial)
            order = np.random.default_rng(100 + trial).permutation(len(db.runways)).tolist()
            got = {db.runways[i].id: db.capped(db.runways[i]) for i in order}
            self.assertEqual(got, want, trial)
            self.assertEqual([r.id for r in db.group(next(r for r in db.runways if r.id == 4150))], [4150])
        db, _, _ = self._mixed_db(seed=9)
        res = [None] * 4

        def run(t):
            order = np.random.default_rng(200 + t).permutation(len(db.runways)).tolist()
            res[t] = {db.runways[i].id: db.capped(db.runways[i]) for i in order}
        ts = [threading.Thread(target=run, args=(t,)) for t in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(res, [want] * 4)
        big = [r for r in db.runways if r.id >= 5000]
        self.assertGreater(len(db.group(big[0])), 1, "(the airport's runways grade together)")

    def test_a_change_of_the_cap_changes_the_area_tag(self):
        import airports
        m = 1.0 / 111195.0
        spots = {"chain300": (30.0, 1800.0 * 150 * m), "chain400": (10.0, 1800.0 * 200 * m)}

        def state(cap):
            with mock.patch.object(airports, "GROUP_CAP", cap):
                db, _, _ = self._mixed_db()
                ag = airportgrade.AirportGrader(db, PlaneDem())
                out = {}
                for name, (la, lo) in spots.items():
                    pla, plo = la + np.array([-0.001, 0.001]), lo + np.array([-0.001, 0.001])
                    out[name] = (airportgrade.area_tags(ag, pla, plo), len(ag._groups(pla, plo)))
                return out
        at, below, above = state(airports.GROUP_CAP), state(250), state(500)
        self.assertEqual(airports.GROUP_CAP, 320)
        self.assertGreater(at["chain300"][1], 0, "(under the cap: graded)")
        self.assertEqual(at["chain400"][1], 0, "(capped: graded by nothing)")
        self.assertEqual(below["chain300"][1], 0)
        self.assertGreater(above["chain400"][1], 0)
        for name in spots:
            self.assertTrue(at[name][0], name)
        self.assertNotEqual(at["chain300"][0], below["chain300"][0])
        self.assertNotEqual(at["chain400"][0], above["chain400"][0])
        self.assertEqual(at["chain300"][0], above["chain300"][0], "(no change of answer: the same key)")
        self.assertEqual(at["chain400"][0], below["chain400"][0], "(no change of answer: the same key)")

    def test_density_under_the_cap_is_untouched(self):
        """Groups, crowded bits and area tags under the cap are what an uncapped search gives (922327aca's)."""
        import airports
        rng = np.random.default_rng(7)
        ap = fx.airport(1, "KFZZ", 45.0, 7.0, 100)
        rows = [fx.runway(300 + i, ap, 45.0 + rng.uniform(0, 0.15), 7.0 + rng.uniform(0, 0.15),
                          float(rng.uniform(0, 180)), float(rng.uniform(300, 4000))) for i in range(80)]
        rows += [fx.runway(400 + i, ap, 45.3 + 0.0162 * (i // 10), 7.0 + 0.02 * (i % 10), 90.0, 150.0, width_m=18.0)
                 for i in range(60)]

        def state(cap):
            with mock.patch.object(airports, "GROUP_CAP", cap):
                db = airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))
                ag = airportgrade.AirportGrader(db, PlaneDem())
                groups = [[r.id for r in db.group(rw)] for rw in db.runways]
                crowd = [ag._crowded(db.group(rw)) for rw in db.runways]
                tags = [airportgrade.area_tags(ag, np.array([la, la + 0.05]), np.array([7.0, 7.2]))
                        for la in np.arange(44.95, 45.45, 0.05)]
                return groups, crowd, tags, any(db.capped(rw) for rw in db.runways)
        got, want = state(airports.GROUP_CAP), state(10 ** 9)
        self.assertFalse(got[3])
        self.assertEqual(got, want)
        self.assertGreater(sum(len(g) > 1 for g in got[0]), 0, "(some groups join)")


class FartexWholeTest(unittest.TestCase):
    """Codex r2 #6e (design2 table, test only): a far tile's geometry built on short airport ground carries the fault
    in its record (far_geometry stamps its scope's), and the server's texture render takes it (received(built)) into
    the scope whose saveable() is tex_whole: the texture is not kept as fartex, not handed to a sibling piece whole."""

    def test_short_airport_geometry_is_not_whole(self):
        import inspect
        from types import SimpleNamespace
        import blockworker
        import earthd

        def geometry(*a):
            revisit.fault(here=True)      # (a short airport pair's read: AirportGrader._entry)
            return SimpleNamespace()
        with mock.patch.object(blockworker, "_s", SimpleNamespace(cache_dir="unused")), \
                mock.patch.object(blockworker, "_far_key", lambda *a: ("k",)), \
                mock.patch.object(blockworker, "_far_geometry", geometry), \
                mock.patch.object(revisit, "key", lambda *a: "k"), \
                mock.patch.object(revisit, "load", lambda *a: None), \
                mock.patch.object(revisit, "ON", False):
            built = blockworker.far_geometry(1, 45.0, 7.0, None, 14, 1 / 256, 15, False, None)
        self.assertGreaterEqual(built.revisit_faults[0], 1)
        f0 = revisit.begin()
        try:
            revisit.received(built)
        finally:
            revisit.end(f0)
        self.assertFalse(revisit.saveable(f0))
        src = inspect.getsource(earthd.Server)
        self.assertLess(src.index("revisitmod.received(built)"), src.index("tex_whole = revisitmod.saveable(f0)"))


class PolicySplitTest(unittest.TestCase):
    """THE SPLIT (design2 review, coordinator's ruling): the anchor road tiles and the far bridges (brfar: both its
    anchor key and its geotile key) take POLICY R, the whole snapshot's ground rules (blockworker._ground_rules, as
    signs / roadsg / rskin / vegg): their bridge chains read airport ground anywhere along a bridge, which no box's
    tag covers. The far geometry and the far building kinds keep the per-group area tag (250 m pad); a far texture
    (fartex) takes its geometry's tag (Codex r2 #4) and farfin inherits it through its base key. Off, beyond reach and
    at a coarse level the far keys are dev's (BlockworkerAreaKeyTest pins them)."""

    def setUp(self):
        import types
        import blockworker
        self.bw = blockworker
        saved = blockworker._s
        self.addCleanup(setattr, blockworker, "_s", saved)
        self.db = AreaTagTest.db(AreaTagTest())
        self.ag = airportgrade.AirportGrader(self.db, PlaneDem())
        self.ns = types.SimpleNamespace(md=None, sea=None, airports=self.ag, cache_dir="unused")
        blockworker._s = self.ns

    def _far_geo_key(self, kind, lat, lon):
        import geotiles
        z = self.bw.far_geo_zoom(kind)
        gx, gy = geotiles.tile_of(lat, lon, z)
        keys = []
        with mock.patch.object(self.bw, "_far_geo_build", lambda *a: ({"pivot": 0.0}, {}, 0)), \
                mock.patch.object(self.bw, "_md_versions", lambda *a: ()), \
                mock.patch.object(self.bw, "_content_hash", lambda *a: "h"), \
                mock.patch.object(self.bw, "_write_bytes", lambda *a: None), \
                mock.patch.object(revisit, "key", lambda *a: keys.append(a) or "k"), \
                mock.patch.object(revisit, "load", lambda *a: None), \
                mock.patch.object(revisit, "ON", False):
            self.bw.far_geo(kind, gx, gy, 12, "out", "v")
        return keys[0]

    def test_far_geo_brfar_takes_the_ground_rules_and_the_others_the_tag(self):
        rules = ("rules", self.bw._ground_rules())
        br = self._far_geo_key("brfar", 45.0, 7.02)
        self.assertIn(rules, br)
        # (far_geo spreads the area tag into its key, *_airport_area(...): its () leaves dev's key as it was)
        self.assertNotIn("apa", br, "brfar: no area tag")
        sky = self._far_geo_key("bldsky", 45.0, 7.02)
        self.assertNotIn(rules, sky)
        self.assertNotIn("rules", sky)
        import geotiles
        z = self.bw.far_geo_zoom("bldsky")
        tile = geotiles.geobox(*geotiles.tile_of(45.0, 7.02, z), z)
        tag = self.bw._airport_area(float(tile.frame.lat0), float(tile.frame.lon0), *tile.box)
        self.assertEqual(tag[:2], ("apa", airportgrade.GROUND_V), "the skyline square meets the runway's ground")
        self.assertEqual(tuple(sky[-len(tag):]), tag, "bldsky: the area tag")

    def test_the_far_tags_are_the_keys_last_parts(self):
        import farfield as ff
        import mapcells
        lay = ff.Layout(64, 1024, mesh=True)
        for lat, lon in ((45.0, 7.02), (46.5, 7.0)):
            for level in (airportgrade.MAX_GRADED_LEVEL, 5):
                t = ff.Tile(level, 0, 0)
                self.assertEqual(self.bw.far_tag(self.ag, lat, lon, t, grading=False, rules=None),
                                 self.bw._far_key(lat, lon, t, 17, 1 / 64, None, True, lay)[-1])
            c = mapcells.cell_of(lat, lon)
            for z in (14, airportgrade.MIN_GRADED_ZOOM - 1):
                x, y = c.x >> (14 - z), c.y >> (14 - z)
                self.assertEqual(self.bw.far_global_tag(self.ag, z, x, y),
                                 self.bw._far_global_key(z, x, y, 15, 16, "lay")[-1])
        self.assertIs(self.bw.far_tag(None, 45.0, 7.02, ff.Tile(1, 0, 0), grading=True, rules=None), False)

    def test_fartex_takes_its_geometry_tag(self):
        import inspect
        from types import SimpleNamespace
        import earthd
        import farfield as ff
        import mapcells
        s = earthd.Server.__new__(earthd.Server)
        c = mapcells.cell_of(45.0, 7.02)
        near = ff.GTile(14, c.x, c.y, 0, (), 1000.0)
        f = mapcells.cell_of(46.5, 7.0)
        far = ff.GTile(14, f.x, f.y, 0, (), 1000.0)
        anchor = SimpleNamespace(lat=45.0, lon=7.02)
        s.airports = None
        self.assertEqual(earthd.Server._far_tex_tag(s, anchor, near), (), "airports off: dev's key")
        s.airports = self.ag
        self.assertEqual(earthd.Server._far_tex_tag(s, anchor, far), (), "beyond reach: dev's key")
        self.assertEqual(earthd.Server._far_tex_tag(s, anchor, near),
                         (self.bw._far_global_key(14, c.x, c.y, 15, 16, "lay")[-1],))
        t = ff.Tile(airportgrade.MAX_GRADED_LEVEL, 0, 0)
        self.assertEqual(earthd.Server._far_tex_tag(s, anchor, t), (self.bw.far_tag(self.ag, 45.0, 7.02, t, grading=False, rules=None),))
        self.assertEqual(earthd.Server._far_tex_tag(s, anchor, ff.Tile(5, 0, 0)), (), "a coarse level: dev's key")
        src = inspect.getsource(earthd.Server.tex_key)
        self.assertEqual(src.count("*self._far_tex_tag(anchor, tile)"), 2, "both the global and the anchor key")

    def test_farfin_inherits_the_geometry_tag(self):
        import farrestore
        import mapcells
        c = mapcells.cell_of(45.0, 7.02)
        k1 = revisit.key("fargeo", *self.bw._far_global_key(14, c.x, c.y, 15, 16, "lay"))
        self.ns.airports = airportgrade.AirportGrader(one_runway(45.0, 7.02), PlaneDem())     # another group there
        k2 = revisit.key("fargeo", *self.bw._far_global_key(14, c.x, c.y, 15, 16, "lay"))
        self.assertNotEqual(k1, k2)
        self.assertNotEqual(farrestore.key(k1, 256, 20), farrestore.key(k2, 256, 20))


class FineFarPolicyRTest(unittest.TestCase):
    """Codex r5 #3 (P2): an anchor far tile at a level <= 0 is built on GradedDem, whose grading takes the bridge
    approach pins of airport-aware joint profiles (BNE_ROADSHAPE=profile / BNE_ROADSYS=heights): a runway out of one
    tile's area reach can change a bridge whose approach crosses that tile. There (airports, grading and a joint profile
    on) its geometry and texture keys take policy R, ("rules", the ground rules: the whole snapshot); everywhere else
    the key is df4a0ee43's (the area tag, True or False)."""

    LAT, LON = 0.0, 10.0

    def setUp(self):
        import types
        import blockworker
        self.bw = blockworker
        saved = blockworker._s
        self.addCleanup(setattr, blockworker, "_s", saved)
        self.ns = types.SimpleNamespace(md=None, sea=None, airports=None, grading=False)
        blockworker._s = self.ns
        # A: a runway 50 km east (reaches neither tile); B: a 3 km runway from 3,250 m east of the anchor, inside the
        # area reach of L0 tile (0, 1, 0) (256..512 m) and out of tile (0, 0, 0)'s (0..256 m)
        self.A = airportgrade.AirportGrader(one_runway(self.LAT, self.LON + 50000.0 / _K), PlaneDem())
        self.B = airportgrade.AirportGrader(one_runway(self.LAT, self.LON + 3250.0 / _K), PlaneDem())

    def joint(self, on):
        p = mock.patch.object(self.bw, "_joint_built", lambda: on)
        p.start()
        self.addCleanup(p.stop)

    def far_key(self, tile):
        import farfield as ff
        lay = ff.Layout(64, 1024, mesh=True)
        return self.bw._far_key(self.LAT, self.LON, tile, 17, 1 / 64, None, True, lay)

    def server(self, ag, grading):
        import earthd
        s = earthd.Server.__new__(earthd.Server)
        s.airports, s.grading = ag, grading
        return s

    def tex_tag(self, ag, grading, tile):
        import earthd
        from types import SimpleNamespace
        return earthd.Server._far_tex_tag(self.server(ag, grading), SimpleNamespace(lat=self.LAT, lon=self.LON), tile)

    def dev_tag(self, ag, tile):
        """df4a0ee43's far_tag."""
        on = ag is not None and airportgrade.graded_level(tile.level)
        return (self.bw._airport_area_of(ag, self.LAT, self.LON, *tile.bbox) or True) if on else False

    def test_witness_both_tiles_change(self):
        import farfield as ff
        self.joint(True)
        self.ns.grading = True
        t1, t2 = ff.Tile(0, 0, 0), ff.Tile(0, 1, 0)
        self.assertEqual(self.bw._airport_area_of(self.B, self.LAT, self.LON, *t1.bbox), (), "B: out of tile 1's reach")
        self.assertNotEqual(self.bw._airport_area_of(self.B, self.LAT, self.LON, *t2.bbox), (), "B: in tile 2's")
        for t in (t1, t2):
            self.ns.airports = self.A
            ka = self.far_key(t)
            self.ns.airports = self.B
            kb = self.far_key(t)
            self.assertNotEqual(ka, kb, f"_far_key of {t}: the bridge profile it stands on changed")
            self.assertNotEqual(revisit.key("fargeo", *ka), revisit.key("fargeo", *kb))
            self.assertNotEqual(self.tex_tag(self.A, True, t), self.tex_tag(self.B, True, t), f"_far_tex_tag of {t}")
            self.assertEqual(kb[-1][0], "rules")
            self.assertEqual(self.tex_tag(self.B, True, t), (kb[-1],), "the texture takes the geometry's tag")
        self.ns.airports = None
        self.assertIs(self.far_key(t1)[-1], False, "airports off: dev's bit, policy R or not")

    def test_policy_r_levels(self):
        """Only levels <= 0 (GradedDem); levels 1.. (DeckGroundDem) and the global tiles keep the area tag."""
        import farfield as ff
        self.joint(True)
        self.ns.grading, self.ns.airports = True, self.B
        for level in (-2, -1, 0):
            self.assertEqual(self.far_key(ff.Tile(level, 1, 0))[-1][0], "rules", level)
        for level in (1, airportgrade.MAX_GRADED_LEVEL, airportgrade.MAX_GRADED_LEVEL + 1):
            t = ff.Tile(level, 0, 0)
            self.assertEqual(self.far_key(t)[-1], self.dev_tag(self.B, t), level)

    def test_keys_unchanged_without_policy_r(self):
        """Airports off, grading off or no joint profile: far_tag, _far_key and _far_tex_tag exactly df4a0ee43's."""
        import farfield as ff
        tiles = [ff.Tile(lv, i, 0) for lv in (-2, -1, 0, 1, airportgrade.MAX_GRADED_LEVEL, 5) for i in (0, 1, 40)]
        rules = lambda: self.fail("rules asked without policy R")       # noqa: E731
        for joint in (False, True):
            with mock.patch.object(self.bw, "_joint_built", lambda: joint):
                for grading in (False, True):
                    for ag in (None, self.A, self.B):
                        if joint and grading and ag is not None:
                            continue                # (policy R at levels <= 0: test_policy_r_levels)
                        self.ns.grading, self.ns.airports = grading, ag
                        for t in tiles:
                            dev = self.dev_tag(ag, t)
                            case = (joint, grading, ag is not None, t)
                            self.assertEqual(self.bw.far_tag(ag, self.LAT, self.LON, t, grading=grading, rules=rules),
                                             dev, case)
                            self.assertEqual(self.far_key(t)[-1], dev, case)
                            self.assertEqual(self.tex_tag(ag, grading, t), (dev,) if isinstance(dev, tuple) else (),
                                             case)
        # with policy R on, the coarse levels too (> 0)
        with mock.patch.object(self.bw, "_joint_built", lambda: True):
            for t in tiles:
                if t.level > 0:
                    self.assertEqual(self.bw.far_tag(self.B, self.LAT, self.LON, t, grading=True, rules=rules),
                                     self.dev_tag(self.B, t), t)

    def test_callers_pass_grading_and_rules(self):
        import inspect
        import earthd
        src = inspect.getsource(self.bw._far_key)
        self.assertIn('grading=bool(getattr(_s, "grading", False)), rules=_ground_rules)', src)
        src = inspect.getsource(earthd.Server._far_tex_tag)
        self.assertIn('grading=bool(getattr(self, "grading", False))', src)
        self.assertIn("rules=lambda: Server.ground_rules(self)", src)



# ---- THE REGISTRY (design2 review finding 3; third option, step 7) -------------------------------------------------
# Every kept item of the revisit cache, found by its call sites (ast, not a grep of literals), and its airport policy.
# Policies: "R"    its key holds the whole snapshot's ground rules (blockworker._ground_rules / Server.ground_rules:
#                  the airport snapshot is in them), so it is built again when the weekly OurAirports snapshot changes;
#           "tag"  its key holds the exact per-group airport tag of the box it really reads (blockworker._airport_area,
#                  _far_key / _far_global_key's last part, Server._far_tex_tag), or inherits one through its base key;
#           "none" it reads no airport ground (the reason says why).
# CHAIN-HOLDING KINDS ARE R: a kind that keeps anything a bridge chain solved (the chains read airport ground anywhere
# along a bridge, outside every box) may never be "tag": no box's tag covers what a chain read.
# The far terrain kinds are "tag" but take R where they read such chains (Codex r5 #3): an anchor level <= 0 is graded
# with the airport-aware joint profiles' approach pins (blockworker.far_policy_r; FineFarPolicyRTest).
AIRPORT_POLICY = {
    # R: the key holds ("rules", ...) of the whole snapshot (blockcache.ground_rules takes the airports)
    "roads": ("R", "anchor road tile: its bridge chains read airport ground anywhere along a bridge (the split)"),
    "brfar": ("R", "far bridge decks, anchor and geotile keys: whole chains on airport ground (the split)"),
    "roadsg": ("R", "road geotile: roads and their chains on the ground; key holds the server's or _ground_rules()"),
    "rskin": ("R", "road skin on the block ground; key holds ('rules', _ground_rules())"),
    "signs": ("R", "sign posts stood on the ground; key holds ('rules', _ground_rules())"),
    "vegg": ("R", "vegetation geotile on the ground; key holds ('rules', _ground_rules())"),
    "basephoto": ("R", "block base photo (shade, pads); key holds ('rules', Server.ground_rules) since dev"),
    # tag: the exact per-group airport tag of the box it reads
    "fargeo": ("tag", "far terrain on its tile's lattice: _far_key / _far_global_key's area tag; R: far_policy_r"),
    "far": ("tag", "anchor far tile (geometry + texture): _far_tile_key holds _far_key's area tag; R: far_policy_r"),
    "fartex": ("tag", "far texture's rock and snow come from its geometry's grid: Server._far_tex_tag (Codex r2 #4); R: far_policy_r"),
    "farfin": ("tag", "finished far tile: inherits the tag through its base key (fargeo / far key; PolicySplitTest); R: far_policy_r"),
    "bldfar": ("tag", "far buildings' feet in the tile box: _airport_area over the box (+ 250 m pad); a long one's axis airport-free (ground_pieces)"),
    "bldsky": ("tag", "skyline buildings' feet in the square: _airport_area over the box (+ 250 m pad); a long one's axis airport-free"),
    "bldpack": ("tag", "far geotile building pack's feet in tile.box: _airport_area (far_geo); a long one's axis airport-free"),
    "bldhz": ("tag", "far geotile horizon buildings' feet in tile.box: _airport_area (far_geo); a long one's axis airport-free"),
    # none: reads no airport ground
    "portaldecks": ("none", "a cell's corrected decks for tunnel portals on plan_elev (DEM + lids); no airport ground"),
    "plans": ("none", "road plans on plan_elev (DEM + lids); tunnel grounds airports=False (AirportPlanGuardTest)"),
    "rssq": ("none", "roadsys profile squares on roadsys.GROUND = plan_elev (DEM + lids, _ground_state in the key)"),
    "cellfacts": ("none", "per-cell road specs and level ranges from map data + lidar answers; no heights"),
    "shields": ("none", "route candidates use road topology and route membership only, before post heights are assigned"),
    "paint": ("none", "2D photo paint parts from the cells' map data (roads, lots, urban, widths); no heights"),
    "sunfit": ("none", "shade fit: its key digests the raw DEM nodes it reads (dem.sample), not the airport ground"),
}

# The call sites, (file, the function they stand in (dotted, "<module>" at the top), op, kind): a new site of a known
# kind must be listed here too, so a new store or key is looked at once. revisit.store / .key / .format_key and
# farrestore.keep / .key (farfin: farrestore.KIND). Python only: the plans another player sends are kept from Rust
# (mpshare/receive.rs mp_keep, kind 'plans').
STORE_SITES = {
    ('blockworker.py', '_far_tile_key', 'revisit.key', 'far'),
    ('blockworker.py', '_geo_content', 'revisit.store', 'roadsg'),
    ('blockworker.py', '_geo_content_key', 'revisit.key', 'roadsg'),
    ('blockworker.py', '_geo_skin', 'revisit.store', 'rskin'),
    ('blockworker.py', '_keep_fin', 'farrestore.keep', 'farfin'),
    ('blockworker.py', '_keep_fin', 'farrestore.key', 'farfin'),
    ('blockworker.py', '_keep_fin_global', 'farrestore.keep', 'farfin'),
    ('blockworker.py', '_keep_fin_global', 'farrestore.key', 'farfin'),
    ('blockworker.py', '_keep_fin_global', 'revisit.key', 'fargeo'),
    ('blockworker.py', '_revisit_tile', 'revisit.store', 'bldfar'),
    ('blockworker.py', '_revisit_tile', 'revisit.store', 'bldsky'),
    ('blockworker.py', '_revisit_tile', 'revisit.store', 'brfar'),
    ('blockworker.py', '_revisit_tile', 'revisit.store', 'roads'),
    ('blockworker.py', '_revisit_tile', 'revisit.store', 'signs'),
    ('blockworker.py', '_roads_tile_cached', 'revisit.key', 'roads'),
    ('blockworker.py', '_skin_key', 'revisit.key', 'rskin'),
    ('blockworker.py', '_square_disk.load', 'revisit.key', 'rssq'),
    ('blockworker.py', '_square_disk.save', 'revisit.key', 'rssq'),
    ('blockworker.py', '_square_disk.save', 'revisit.store', 'rssq'),
    ('blockworker.py', 'far_bridge_tile', 'revisit.key', 'brfar'),
    ('blockworker.py', 'far_buildings_tile', 'revisit.key', 'bldfar'),
    ('blockworker.py', 'far_geo', 'revisit.key', 'bldfar'),
    ('blockworker.py', 'far_geo', 'revisit.key', 'bldhz'),
    ('blockworker.py', 'far_geo', 'revisit.key', 'bldpack'),
    ('blockworker.py', 'far_geo', 'revisit.key', 'bldsky'),
    ('blockworker.py', 'far_geo', 'revisit.key', 'brfar'),
    ('blockworker.py', 'far_geo', 'revisit.store', 'bldfar'),
    ('blockworker.py', 'far_geo', 'revisit.store', 'bldhz'),
    ('blockworker.py', 'far_geo', 'revisit.store', 'bldpack'),
    ('blockworker.py', 'far_geo', 'revisit.store', 'bldsky'),
    ('blockworker.py', 'far_geo', 'revisit.store', 'brfar'),
    ('blockworker.py', 'far_geometry', 'revisit.key', 'fargeo'),
    ('blockworker.py', 'far_geometry', 'revisit.store', 'fargeo'),
    ('blockworker.py', 'far_global_geometry', 'revisit.key', 'fargeo'),
    ('blockworker.py', 'far_global_geometry', 'revisit.store', 'fargeo'),
    ('blockworker.py', 'far_restore_find', 'farrestore.key', 'farfin'),
    ('blockworker.py', 'far_restore_find', 'revisit.key', 'fargeo'),
    ('blockworker.py', 'far_tile', 'revisit.store', 'far'),
    ('blockworker.py', 'signs_tile', 'revisit.key', 'signs'),
    ('blockworker.py', 'skyline_tile', 'revisit.key', 'bldsky'),
    ('blockworker.py', 'veg_geo', 'revisit.key', 'vegg'),
    ('blockworker.py', 'veg_geo', 'revisit.store', 'vegg'),
    ('earthd.py', 'Server._base_keep', 'revisit.store', 'basephoto'),
    ('earthd.py', 'Server._make_tile', 'farrestore.keep', 'farfin'),
    ('earthd.py', 'Server._make_tile', 'farrestore.key', 'farfin'),
    ('earthd.py', 'Server.base_revisit_key', 'revisit.key', 'basephoto'),
    ('earthd.py', 'Server.keep_texture', 'revisit.store', 'fartex'),
    ('earthd.py', 'Server.retexture', 'farrestore.keep', 'farfin'),
    ('earthd.py', 'Server.retexture', 'farrestore.key', 'farfin'),
    ('earthd.py', 'Server.tex_key', 'revisit.key', 'fartex'),
    ('farrestore.py', 'keep', 'revisit.store', 'farfin'),
    ('farrestore.py', 'key', 'revisit.key', 'farfin'),
    ('genground.py', '_fit_store', 'revisit.store', 'sunfit'),
    ('genground.py', 'fit_disk_key', 'revisit.key', 'sunfit'),
    ('paintlist.py', '_Set._shared', 'revisit.key', 'paint'),
    ('paintlist.py', '_Set._shared', 'revisit.store', 'paint'),
    ('plancache.py', 'PlanCache._portal_key', 'revisit.key', 'portaldecks'),
    ('plancache.py', 'PlanCache._revisit_key', 'revisit.format_key', 'plans'),
    ('plancache.py', 'PlanCache.portal_store', 'revisit.store', 'portaldecks'),
    ('plancache.py', 'PlanCache.store', 'revisit.store', 'plans'),
    ('roads.py', '_facts_key', 'revisit.format_key', 'cellfacts'),
    ('roads.py', '_facts_store', 'revisit.store', 'cellfacts'),
    ('streamedroutes.py', 'Source._prepared', 'revisit.store', 'shields'),
    ('roadz.py', 'RoadZ._hk_kept_ok', 'revisit.format_key', 'cellfacts'),
    ('roadz.py', 'RoadZ._hk_kept_ok', 'revisit.store', 'cellfacts'),
    ('roadz.py', 'RoadZ._measured', 'revisit.store', 'cellfacts'),
    ('roadz.py', 'RoadZ._measured_key', 'revisit.format_key', 'cellfacts'),
}


def _server_dir():
    return Path(__file__).resolve().parents[1]


_REGISTRY_OPS = {"revisit": ("store", "key", "format_key"), "farrestore": ("keep", "key")}


def _module_consts(tree):
    """{NAME: "text"} of a module's top-level string constants (KIND = "paint")."""
    out = {}
    for n in tree.body:
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    out[t.id] = n.value.value
    return out


def _calls_named(tree, name):
    """Every call of the plain function name in tree."""
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name]


def _function(tree, name):
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name:
            return n
    return None


def _revisit_tile_kinds(trees):
    """blockworker._revisit_tile's kind is its callers' first argument: each a literal, or "<non-literal>"."""
    out = set()
    for c in _calls_named(trees["blockworker.py"], "_revisit_tile"):
        a = c.args[0] if c.args else None
        out.add(a.value if isinstance(a, ast.Constant) and isinstance(a.value, str) else "<non-literal>")
    return out


def _far_geo_kinds(trees):
    """blockworker.far_geo's kind: those far_geo_zoom knows (any other raises KeyError there) and FAR_GEO's."""
    out = set()
    fn = _function(trees["blockworker.py"], "far_geo_zoom")
    for n in ast.walk(fn) if fn is not None else ():
        if isinstance(n, ast.Dict):
            out |= {k.value if isinstance(k, ast.Constant) else "<non-literal>" for k in n.keys}
    for n in trees["blockworker.py"].body:
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "FAR_GEO" for t in n.targets):
            out |= {k.value if isinstance(k, ast.Constant) else "<non-literal>" for k in n.value.keys}
    return out or {"<unresolved>"}


# A site whose kind is a variable, (file, function): how its kinds are found (from the code, not written down here).
_VARIABLE_KIND_SITES = {("blockworker.py", "_revisit_tile"): _revisit_tile_kinds,
                        ("blockworker.py", "far_geo"): _far_geo_kinds}


class _SiteFinder(ast.NodeVisitor):
    def __init__(self, aliases):
        self.aliases, self.stack, self.out = aliases, [], []

    def _scoped(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scoped

    def visit_Call(self, node):
        f = node.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in self.aliases:
            mod = self.aliases[f.value.id]
            if f.attr in _REGISTRY_OPS[mod]:
                self.out.append((".".join(self.stack) or "<module>", mod, f.attr, node))
        self.generic_visit(node)


def _parsed_server():
    trees = {}
    for p in sorted(_server_dir().glob("*.py")):
        trees[p.name] = ast.parse(p.read_text(encoding="utf-8"), str(p))
    return trees


def _registry_scan():
    """(sites, problems): sites [(file, function, op, kind, call node)] of every revisit store/key/format_key and
    farrestore keep/key call in server/*.py; problems: what the scan cannot follow (a from-import of those names, a
    variable kind no resolver knows)."""
    trees = _parsed_server()
    consts = {f: _module_consts(t) for f, t in trees.items()}
    fin_kind = consts.get("farrestore.py", {}).get("KIND", "<unresolved farrestore.KIND>")
    sites, problems = [], []
    for fname, tree in trees.items():
        aliases = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    if a.name in _REGISTRY_OPS:
                        aliases[a.asname or a.name] = a.name
            elif isinstance(n, ast.ImportFrom) and n.module in _REGISTRY_OPS:
                for a in n.names:
                    if a.name in _REGISTRY_OPS[n.module] or a.name == "*":
                        problems.append(f"{fname}:{n.lineno}: from {n.module} import {a.name} (call it as "
                                        f"{n.module}.{a.name}, so the registry test sees it)")
        if fname in _REGISTRY_OPS:
            aliases.setdefault(fname[:-3], fname[:-3])     # (its own module name is not imported in itself)
        finder = _SiteFinder(aliases)
        finder.visit(tree)
        for qual, mod, op, call in finder.out:
            if mod == "farrestore":
                kinds = {fin_kind}
            else:
                i = 1 if op == "store" else 0
                e = next((kw.value for kw in call.keywords if kw.arg == "kind"),
                         call.args[i] if len(call.args) > i else None)
                if isinstance(e, ast.Constant) and isinstance(e.value, str):
                    kinds = {e.value}
                elif isinstance(e, ast.Name) and e.id in consts[fname]:
                    kinds = {consts[fname][e.id]}
                elif (fname, qual) in _VARIABLE_KIND_SITES:
                    kinds = _VARIABLE_KIND_SITES[(fname, qual)](trees)
                else:
                    problems.append(f"{fname}:{call.lineno} {qual}: {mod}.{op} with a kind the test cannot follow "
                                    f"({ast.unparse(e) if e is not None else None}): add a resolver to "
                                    f"_VARIABLE_KIND_SITES")
                    continue
            for kind in sorted(kinds):
                sites.append((fname, qual, f"{mod}.{op}", kind, call))
    return sites, problems


class StoreRegistryTest(unittest.TestCase):
    """The registry (design2 review finding 3, the third option's step 7): EVERY revisit kind kept in server/*.py,
    found by its call sites (revisit.store / key / format_key, farrestore.keep / key; ast, variable kinds followed
    to their callers), is listed in AIRPORT_POLICY with a policy ("R", "tag", "none") and a one-line reason, and every
    call site in STORE_SITES. A new store or key, or a new kind, fails here until someone writes down whether it reads
    airport ground and how its key moves with it. Chain-holding kinds are R."""

    @classmethod
    def setUpClass(cls):
        cls.sites, cls.problems = _registry_scan()

    def test_the_scan_follows_every_site(self):
        self.assertEqual(self.problems, [])
        self.assertGreater(len(self.sites), 30)        # (the scan found the sites at all: about 50 at this writing)
        for kinds in (_revisit_tile_kinds(_parsed_server()), _far_geo_kinds(_parsed_server())):
            self.assertFalse({k for k in kinds if k.startswith("<")}, kinds)

    def test_every_site_is_listed(self):
        found = {s[:4] for s in self.sites}
        missing = sorted(found - STORE_SITES)
        self.assertEqual(missing, [], "call sites not in STORE_SITES (list them, and their kind in AIRPORT_POLICY)")
        stale = sorted(STORE_SITES - found)
        self.assertEqual(stale, [], "STORE_SITES entries no call site matches any more (take them out)")

    def test_every_kind_has_a_policy(self):
        kinds = {s[3] for s in self.sites}
        self.assertEqual(sorted(kinds - set(AIRPORT_POLICY)), [], "kinds with no airport policy")
        self.assertEqual(sorted(set(AIRPORT_POLICY) - kinds), [], "policies for kinds nothing keeps any more")
        for kind, (policy, reason) in AIRPORT_POLICY.items():
            self.assertIn(policy, ("R", "tag", "none"), kind)
            self.assertTrue(isinstance(reason, str) and reason.strip() and "\n" not in reason, kind)

    def test_policies_show_in_the_keys(self):
        """Each key site of an R kind names the ground rules; of a tag kind, a tag function (farfin: its base key's,
        PolicySplitTest checks it moves with the tag)."""
        tagfns = ("_airport_area", "_far_key", "_far_global_key", "_far_tex_tag")
        bad = []
        for fname, qual, op, kind, call in self.sites:
            if op.endswith(".store") or op.startswith("farrestore.") or kind not in AIRPORT_POLICY:
                continue
            text = ast.unparse(call)
            policy = AIRPORT_POLICY[kind][0]
            if policy == "R" and "ground_rules" not in text:
                bad.append((fname, call.lineno, kind, "R without ground_rules"))
            if policy == "tag" and kind != "farfin" and not any(t in text for t in tagfns):
                bad.append((fname, call.lineno, kind, "tag without a tag function"))
        self.assertEqual(bad, [])

if __name__ == "__main__":
    unittest.main()
