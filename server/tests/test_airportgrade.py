"""airportgrade: runways graded into a DEM sampler. Away from airports the DEM bit for bit; on a runway the
graded field (runwaygeom), the same whichever box asks first (plans per group, cached); the wrapped DEM
(far tiles) gives the same heights as apply."""
import ast
import sys
import unittest
from pathlib import Path

import numpy as np
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import airportfixtures as fx  # noqa: E402
import airportgrade  # noqa: E402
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


class PinnedSnapshotTest(unittest.TestCase):
    """Review F6 on #1588 unit G: one airport snapshot per run. earthd's main process passes the generation it loaded
    in every worker pool's init args; blockworker.load_airports loads exactly that generation (Store.load_gen); a
    worker that cannot gets a grader that faults every read (its builds short: not kept, built again), never one that
    grades on the bare DEM beside siblings graded on the snapshot."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_the_run_generation_is_loaded(self):
        import airports
        import blockworker
        db = one_runway(45.0, 7.0)
        asked = []

        def load_gen(s, gen):
            asked.append(gen)
            return db

        def load(s, **kw):
            raise AssertionError("a pinned worker reads no pointer")
        with mock.patch.object(airports.Store, "load_gen", load_gen, create=True), \
                mock.patch.object(airports.Store, "load", load):
            g = blockworker.load_airports(self.tmp.name, PlaneDem(), "20261206T000000Z-abc")
        self.assertEqual(asked, ["20261206T000000Z-abc"])
        self.assertIsInstance(g, airportgrade.AirportGrader)
        self.assertEqual([r.id for r in g.db.runways], [r.id for r in db.runways])

    def test_true_still_reads_the_pointer(self):
        """airports=True (a caller with no run generation: tools, tests): the copy the pointer names, as before."""
        import airports
        import blockworker
        db = one_runway(45.0, 7.0)
        with mock.patch.object(airports.Store, "load", lambda s, **kw: db):
            g = blockworker.load_airports(self.tmp.name, PlaneDem(), True)
        self.assertIsInstance(g, airportgrade.AirportGrader)

    def test_a_generation_not_loadable_faults(self):
        import blockworker
        dem = PlaneDem()
        with self.assertLogs("earthd.blockworker", "WARNING"):
            g = blockworker.load_airports(self.tmp.name, dem, "20261206T000000Z-gone")
        self.assertIsNotNone(g, "not None: None grades on the bare DEM")
        self.assertIsInstance(g, airportgrade.AirportGrader)
        self.assertTrue(g.unloaded)
        la = np.array([45.0, 45.001])
        lo = np.array([7.0, 7.001])
        z = dem.sample(la, lo, 15)
        with revisit.scope() as b:
            out = g.apply(la, lo, z)
        self.assertFalse(b.inputs_complete, "the build that read it is short")
        np.testing.assert_array_equal(out, z)
        with revisit.scope() as b:
            self.assertEqual(g.runway_pads(la, lo), [])
            self.assertEqual(g.tile_chunks(None, 0, 0, None, None), [])
        self.assertFalse(b.inputs_complete)
        with revisit.scope() as b:
            np.testing.assert_array_equal(g.wrap(dem).sample(la, lo, 15), z)
        self.assertFalse(b.inputs_complete)
        self.assertIsNone(g.db)
        tag = airportgrade.area_tags(g, la, lo)
        self.assertEqual(tag[:2], ("apa", airportgrade.GROUND_V), "a key no loaded worker's item has")
        self.assertNotEqual(tag, airportgrade.area_tags(airportgrade.AirportGrader(one_runway(45.0, 7.0), dem), la, lo))

    def test_unloaded_is_a_mode_that_loads_later(self):
        """Codex r2 #6: a worker whose snapshot read failed is not left bare for good. Its grader is ONE object in an
        unloaded mode: every read faults and counts a short read (short_reads), and a read SHORT_RETRY_S after the
        last try loads the generation again; once it does, the same object grades (whole) and runs its on_replan
        hooks once."""
        import airports
        import blockworker
        db = one_runway(45.0, 7.0)
        dem = PlaneDem()
        fails = [True]
        t = [1000.0]

        def load_gen(s, gen):
            if fails[0]:
                raise airports.AirportsUnavailable("not yet")
            return db
        la = np.array([45.0, 45.0005, 45.02])
        lo = np.array([7.0, 7.0005, 7.02])
        z = dem.sample(la, lo, 15)
        want = airportgrade.AirportGrader(db.lean(), dem).apply(la, lo, z)
        with mock.patch.object(airports.Store, "load_gen", load_gen), \
                mock.patch.object(airportgrade, "_clock", lambda: t[0]):
            with self.assertLogs("earthd.blockworker", "WARNING"):
                g = blockworker.load_airports(self.tmp.name, dem, "20261206T000000Z-abc")
            hooks = []
            g.on_replan.append(lambda: hooks.append(1))
            n0 = airportgrade.short_reads()
            with revisit.scope() as b:
                np.testing.assert_array_equal(g.apply(la, lo, z), z)
            self.assertFalse(b.inputs_complete)
            self.assertEqual(airportgrade.short_reads(), n0 + 1)
            fails[0] = False
            t[0] += 10.0                                # too soon: no try
            with revisit.scope() as b:
                np.testing.assert_array_equal(g.apply(la, lo, z), z)
            self.assertFalse(b.inputs_complete)
            self.assertTrue(g.unloaded)
            t[0] += airportgrade.demmod.SHORT_RETRY_S + 1
            n1 = airportgrade.short_reads()
            with revisit.scope() as b:
                got = g.apply(la, lo, z)
            self.assertTrue(b.inputs_complete, "loaded: whole")
            self.assertFalse(g.unloaded)
            self.assertEqual(airportgrade.short_reads(), n1)
            np.testing.assert_array_equal(got, want)
            self.assertEqual(hooks, [1])
            self.assertEqual(airportgrade.area_tags(g, la, lo),
                             airportgrade.area_tags(airportgrade.AirportGrader(db.lean(), dem), la, lo))

    def test_a_short_entry_counts_a_short_read(self):
        """A group planned on a short DEM read counts a short read for each later read (blockworker._build's flag)."""
        db = one_runway(45.0, 7.0)
        dem = PlaneDem()
        g = airportgrade.AirportGrader(db, dem)
        la, lo = np.array([45.0]), np.array([7.0])
        g.apply(la, lo, dem.sample(la, lo, 15))
        key = next(iter(g._plans))
        p, s, _ = g._plans[key]
        g._plans[key] = (p, s, airportgrade._clock())     # (as _plan keeps a pair read short)
        n0 = airportgrade.short_reads()
        with revisit.scope() as b:
            g.apply(la, lo, dem.sample(la, lo, 15))
        self.assertFalse(b.inputs_complete)
        self.assertEqual(airportgrade.short_reads(), n0 + 1)

    def test_earthd_passes_the_generation(self):
        """Static: earthd's main_async loads the airports before any worker pool is made and passes its generation in
        their init args (no pool's initargs read the bare --airports switch)."""
        import inspect
        import earthd
        src = inspect.getsource(earthd.main_async)
        self.assertNotIn('args.airports == "on", args.sea', src)
        self.assertIn("airports_gen", src)
        first_pool = min(i for i in (src.find("initializer=blockworker.init"), src.find("initializer=blockworker.init_late"))
                         if i >= 0)
        self.assertLess(src.index(".loaded_gen"), first_pool, "the generation is known before the first pool")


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



class NonAuthoritativeBlockTest(unittest.TestCase):
    """Codex r2 #6: a terrain block built on short airport ground (an unloaded grader, a group planned on a short DEM
    read) is installed but not final: _build flags it (info["airportsComplete"] False, NOT finish's boolean, which is
    False for plans short on every first visit too), _hm_done marks it for a rebuild on the seat backoff (never sooner
    than the grader's own retry), at most AIR_RETRY_MAX times, and the repaint of the block in use waits until the car
    is (almost) stopped: the smoothing can move the ground by metres."""

    def _state(self, grader, tmp):
        from types import SimpleNamespace
        import heightmap
        return SimpleNamespace(md=None, surface=None, sea=None, widths=None, airports=grader, cache_dir=tmp,
                               dem=SimpleNamespace(sample=lambda la, lo, zoom: np.full(np.shape(la), 10.0)),
                               regional_poles="europe", anchor=lambda *a: (None, heightmap.ChunkCache()))

    def test_build_flags_a_short_airport_read(self):
        import tempfile
        import blockworker
        import heightmap

        def fail():
            raise OSError("not on disk")
        for grader, short in ((airportgrade.AirportGrader(None, PlaneDem(), loader=fail), True),
                              (airportgrade.AirportGrader(one_runway(45.0, 7.0), PlaneDem()), False)):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(blockworker, "_s", self._state(grader, tmp)):
                with revisit.scope():
                    info = blockworker._build(1, 7.0, 7.0, 14, 1 / 256, 0.0, 0.0, heightmap.CHUNK * 2, tmp, "b.png")
            if short:
                self.assertIs(info.get("airportsComplete"), False)
            else:
                self.assertNotIn("airportsComplete", info)

    def _server(self):
        from collections import OrderedDict
        import earthd
        s = earthd.Server.__new__(earthd.Server)
        s.hm, s.hm_inflight, s.hm_removing = OrderedDict(), {}, {}
        s.roads_rebuild, s.roads_need = set(), {}
        s.evict_heightmaps = lambda **kw: None
        s.retire_terrain = lambda *a: None
        return s

    @staticmethod
    def _done(s, key, **kw):
        import concurrent.futures
        import earthd
        f = concurrent.futures.Future()
        f.set_result(dict({"zoom": 15, "seconds": 0.0, "zBase": 0.0, "maxHeight": 1.0, "q": 1 / 256}, **kw))
        with mock.patch.object(earthd.Server, "_base_snow_recheck", lambda *a: None):
            earthd.Server._hm_done(s, key, f)
        return s.hm[key]

    def test_hm_done_marks_an_airport_retry(self):
        import time
        import earthd
        s = self._server()
        key = (1, 0, 0)
        t0 = time.monotonic()
        info = self._done(s, key, airportsComplete=False)
        self.assertIn(key, s.roads_rebuild)
        self.assertEqual(s.roads_need[key], "airports")
        self.assertGreaterEqual(info["airRetryAt"], t0 + airportgrade.demmod.SHORT_RETRY_S)
        self.assertFalse(earthd.Server.air_retry_due(s, key, info, now=t0))
        self.assertTrue(earthd.Server.air_retry_due(s, key, info, now=info["airRetryAt"]))
        later = earthd.Server.air_retry_due(s, key, info, now=info["airRetryAt"])
        self.assertTrue(later)
        for _ in range(earthd.AIR_RETRY_MAX - 1):
            info = self._done(s, key, airportsComplete=False)
        self.assertIn(key, s.roads_rebuild, "AIR_RETRY_MAX builds: still asked again")
        with self.assertLogs("earthd", "ERROR"):
            info = self._done(s, key, airportsComplete=False)
        self.assertNotIn(key, s.roads_rebuild, "given up: the live block stays")
        self.assertFalse(earthd.Server.air_retry_due(s, key, info, now=t0 + 1e9))
        info = self._done(s, key)          # a whole build: the count is over
        self.assertNotIn(key, getattr(s, "air_tries", {}))
        self.assertNotIn(key, s.roads_rebuild)
        # a short seat AND short airports: the seat's need (its retry builds everything again)
        self._done(s, key, airportsComplete=False, seatComplete=False)
        self.assertEqual(s.roads_need[key], "seat")

    def test_a_short_block_is_built_again_off_the_request_lane(self):
        """terrain(): the cached short block serves the mod's request; a prefetch builds it again once due."""
        import asyncio
        from types import SimpleNamespace
        import earthd
        s = self._server()
        s.hm_pool, s.block_pools = None, None
        builds = []

        def make(*a):
            builds.append(1)
            return {"zoom": 15, "seconds": 0.0, "zBase": 0.0, "maxHeight": 1.0, "q": 1 / 256,
                    **({"airportsComplete": False} if len(builds) == 1 else {})}
        s.make_heightmap = make
        anchor = SimpleNamespace(id=1)

        async def run():
            first = await s.terrain(anchor, 0, 0)
            await asyncio.sleep(0)                  # (its _hm_done: a done callback)
            self.assertIs(await s.terrain(anchor, 0, 0), first)
            self.assertIs(await s.terrain(anchor, 0, 0, lane=earthd.LANE_PREFETCH), first, "not due yet")
            s.hm[(1, 0, 0)]["airRetryAt"] = 0.0
            second = await s.terrain(anchor, 0, 0, lane=earthd.LANE_PREFETCH)
            await asyncio.sleep(0)
            self.assertNotIn("airportsComplete", second)
            self.assertIs(s.hm[(1, 0, 0)], second)
        with mock.patch.object(earthd.Server, "_base_snow_recheck", lambda *a: None):
            asyncio.run(run())
        self.assertEqual(len(builds), 2)

    def test_the_block_in_use_is_repainted_only_with_the_car_stopped(self):
        from types import SimpleNamespace
        import geodesy
        import earthd
        key = (1, 0, 0)
        s = SimpleNamespace(roads_rebuild={key}, roads_need={key: "airports"}, mapdata=SimpleNamespace(),
                            hm_committed=[key], hm={key: {"airportsComplete": False, "airRetryAt": 0.0}},
                            anchors={1: SimpleNamespace(frame=geodesy.EnuFrame(45.0, 7.0), stale=(), swap_gate=None)},
                            layout=SimpleNamespace(block=1024))
        c = earthd.Connection.__new__(earthd.Connection)
        c.s, c.roads_busy = s, False
        spawned = []

        def spawn(coro):
            spawned.append(1)
            coro.close()
        c.spawn = spawn
        c.vel = (25.0, 0.0)                  # 56 mph: the ground must not move under it
        earthd.Connection.roads_refresh(c, 1)
        self.assertEqual(spawned, [])
        self.assertIn(key, s.roads_rebuild)
        c.vel = (0.2, 0.1)
        s.hm[key]["airRetryAt"] = 1e18       # stopped but not due
        earthd.Connection.roads_refresh(c, 1)
        self.assertEqual(spawned, [])
        s.hm[key]["airRetryAt"] = 0.0
        earthd.Connection.roads_refresh(c, 1)
        self.assertEqual(spawned, [1])
        self.assertNotIn(key, s.roads_rebuild)


class SessionMemoWithholdTest(unittest.TestCase):
    """Codex r2 #6d (review finding 4; coordinator's call): a geotile result built on SHORT AIRPORT ground (the
    thread's airportgrade.short_reads() moved) is withheld: the server returns None ("not at hand yet", the trackers
    ask again) and keeps no memo; it is built again only once SHORT_RETRY_S passed or the server's grader planned
    again (on_replan). A result short for any other reason (a DEM tile missing) is served and memoised as on dev, so a
    place whose DEM stays short does not lose its turbines, plants, traffic and far buildings for good."""

    @staticmethod
    def _short():
        airportgrade._short_read()

    def test_far_geo_marks_a_short_airport_build(self):
        import tempfile
        from types import SimpleNamespace
        import blockworker
        for read, marked in ((self._short, True), (lambda: revisit.fault(here=True), False), (lambda: None, False)):
            def build(*a, read=read):
                read()
                return {"pivot": 0.0}, {}, 0
            with tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(blockworker, "_s", SimpleNamespace(cache_dir=tmp, airports=None)), \
                    mock.patch.object(blockworker, "_far_geo_build", build), \
                    mock.patch.object(blockworker, "_md_versions", lambda *a: ()), \
                    mock.patch.object(blockworker, "_airport_area", lambda *a: ()), \
                    mock.patch.object(blockworker, "_content_hash", lambda *a: "h"), \
                    mock.patch.object(revisit, "key", lambda *a: "k"), \
                    mock.patch.object(revisit, "load", lambda *a: None), \
                    mock.patch.object(revisit, "ON", False):
                got = blockworker.far_geo("bldsky", 100, 200, 12, tmp, "v")
            self.assertIsNotNone(got)
            self.assertIs(isinstance(got, blockworker.AirShort), marked)
            self.assertEqual(tuple(got)[1], 0)

    def test_traffic_geo_marks_a_short_airport_build(self):
        from types import SimpleNamespace
        import blockworker
        import distanttraffic
        for read, marked in ((self._short, True), (lambda: revisit.fault(here=True), False)):
            def tile(md, gx, gy, elev, *a, **k):
                elev(45.0, 7.0)
                return {"paths": []}
            with mock.patch.object(blockworker, "_s", SimpleNamespace(md=object(), surface=None, widths=None,
                                                                      dem=SimpleNamespace(sample=lambda *a: 0.0))), \
                    mock.patch.object(blockworker, "ground", lambda f, la, lo, z, read=read: (read(), z)[1]), \
                    mock.patch.object(distanttraffic, "tile", tile), \
                    mock.patch.object(distanttraffic, "write", lambda *a: ("v/t.json", 0, (45.0, 7.0), 0.0)):
                got = blockworker.traffic_geo(1, 2, 12, "out", "v")
            self.assertIs(isinstance(got, blockworker.AirShort), marked)

    def _server(self, results):
        import concurrent.futures
        import shutil
        import tempfile
        from types import SimpleNamespace
        import earthd
        s = earthd.Server.__new__(earthd.Server)
        s.out_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, s.out_dir, True)
        s.vfs_dir, s.mapdata, s.sid = "v", object(), 1
        s.geo_rules = lambda *a: (False, True, False, None, None, 12)
        calls = []

        def submit(fn, *a):
            calls.append(fn.__name__)
            f = concurrent.futures.Future()
            f.set_result(results.pop(0))
            return f
        s.far_bld_pool = SimpleNamespace(submit=submit)
        return s, calls

    def test_far_geo_withheld_then_built_again(self):
        import blockworker
        import earthd
        whole = ("v/far.json", 3, (45.0, 7.0), 0.0, {})
        s, calls = self._server([blockworker.AirShort(whole), whole])
        open(f"{s.out_dir}/far.json", "w").close()
        self.assertIsNone(earthd.Server.build_far_geo(s, "bldsky", 1, 2))
        self.assertEqual(s.__dict__.get("_far_geo_done", {}), {}, "a short airport result is not memoised")
        self.assertIsNone(earthd.Server.build_far_geo(s, "bldsky", 1, 2))
        self.assertEqual(len(calls), 1, "withheld: not built again before SHORT_RETRY_S")
        earthd.Server._air_replanned(s)            # the grader planned again (on_replan): due at once
        self.assertEqual(earthd.Server.build_far_geo(s, "bldsky", 1, 2), whole)
        self.assertEqual(len(calls), 2)
        self.assertEqual(earthd.Server.build_far_geo(s, "bldsky", 1, 2), whole, "whole: memoised")
        self.assertEqual(len(calls), 2)

    def test_traffic_geo_withheld_until_due(self):
        import blockworker
        import earthd
        whole = ("v/t.json", 0, (45.0, 7.0), 0.0)
        s, calls = self._server([blockworker.AirShort(whole), whole])
        open(f"{s.out_dir}/t.json", "w").close()
        self.assertIsNone(earthd.Server.build_traffic_geo(s, 1, 2))
        self.assertIsNone(earthd.Server.build_traffic_geo(s, 1, 2))
        self.assertEqual(len(calls), 1)
        for k in s._air_held:                       # SHORT_RETRY_S passed
            s._air_held[k] = 0.0
        self.assertEqual(earthd.Server.build_traffic_geo(s, 1, 2), whole)
        self.assertEqual(s._traffic_geo_done, {(1, 2, False): whole})

    def _local(self, read):
        from types import SimpleNamespace
        import earthd
        s, _calls = self._server([])
        s.mapdata = None
        s.dem = SimpleNamespace(sample=lambda la, lo, zoom: 0.0)
        s.ground = lambda frame, la, lo, z: (read(), z)[1]
        return s, earthd

    def test_turbines_withheld_only_when_short_of_airports(self):
        from types import SimpleNamespace
        import earthd
        import geotiles
        import windturbines
        gx, gy = geotiles.tile_of(45.0, 7.0, earthd.TURBINE_Z)
        clat, clon = geotiles.info(gx, gy, earthd.TURBINE_Z)[:2]
        feats = [SimpleNamespace(lat=clat, lon=clon)]
        for read, held in ((self._short, True), (lambda: revisit.fault(here=True), False)):
            s, _ = self._local(read)
            with mock.patch.object(windturbines, "near", lambda *a: feats), \
                    mock.patch.object(windturbines, "keep", lambda fs, built: fs), \
                    mock.patch.object(windturbines, "rows_for_features",
                                      lambda frame, fs, elev, collide: [{"z": elev(f.lat, f.lon)} for f in fs]):
                got = earthd.Server.build_turbines_geo(s, gx, gy)
                if held:
                    self.assertIsNone(got)
                    self.assertEqual(s.__dict__.get("_turbines_geo_done", {}), {})
                    s.ground = lambda frame, la, lo, z: z         # loaded now, but not due yet
                    self.assertIsNone(earthd.Server.build_turbines_geo(s, gx, gy))
                    earthd.Server._air_replanned(s)
                    got = earthd.Server.build_turbines_geo(s, gx, gy)
                self.assertIsNotNone(got)
                self.assertEqual(len(s._turbines_geo_done), 1)

    def test_plants_withheld_only_when_short_of_airports(self):
        from types import SimpleNamespace
        import earthd
        import geotiles
        import powerplants
        gx, gy = geotiles.tile_of(45.0, 7.0, earthd.PLANT_Z)
        clat, clon = geotiles.info(gx, gy, earthd.PLANT_Z)[:2]
        for read, held in ((self._short, True), (lambda: revisit.fault(here=True), False)):
            s, _ = self._local(read)
            with mock.patch.object(powerplants, "stream_plants", lambda *a, **k: [SimpleNamespace(lat=clat, lon=clon)]), \
                    mock.patch.object(powerplants, "geotile_rows",
                                      lambda frame, ps, elev: [{"z": elev(p.lat, p.lon)} for p in ps]):
                got = earthd.Server.build_plants_geo(s, gx, gy)
            self.assertIs(got is None, held)
            self.assertEqual(len(s.__dict__.get("_plants_geo_done", {})), 0 if held else 1)

    def test_the_server_grader_clears_the_held_results(self):
        import inspect
        import earthd
        self.assertIn("on_replan.append(self._air_replanned)", inspect.getsource(earthd.Server.__init__))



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
            airportgrade._short_read()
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



class ReplanChunksTest(unittest.TestCase):
    """Codex r2 #7 (design2 3.2): a short build's chunks stay in the anchor's ChunkCache (dirty) and the next build
    pasted them beside the recovered airport ground. Now: when a group is planned again whole or an unloaded grader
    loads (on_replan) every dirty chunk is dropped (ChunkCache.drop_dirty, the worker's caches and the server's
    anchors'); a block first plans again the due short groups that reach it (AirportGrader.refresh_short) BEFORE its
    grid is assembled; a drop during a build (it may have pasted a chunk dropped since) flags the block
    airportsComplete False (#6c: built again) and the disk does not keep it."""

    def setUp(self):
        self.now = [1000.0]
        p = mock.patch.object(airportgrade, "_clock", lambda: self.now[0])
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def _cache():
        import heightmap
        cc = heightmap.ChunkCache()
        z = np.zeros((heightmap.CHUNK, heightmap.CHUNK))
        cc.put((0, 0), z)
        cc.put((1, 0), z)
        cc.mark_dirty([(1, 0)])
        return cc

    def test_drop_dirty_leaves_clean_chunks(self):
        cc = self._cache()
        self.assertEqual(cc.drops, 0)
        self.assertEqual(cc.drop_dirty(), 1)
        self.assertIsNone(cc.get((1, 0)))
        self.assertIsNotNone(cc.get((0, 0)))
        self.assertFalse(cc.any_dirty([(0, 0), (1, 0)]))
        self.assertEqual(cc.drops, 1)
        self.assertEqual(cc.drop_dirty(), 0, "nothing dirty: nothing dropped")
        self.assertEqual(cc.drops, 1, "(a drop that dropped nothing mixes nothing)")

    def test_refresh_short_plans_a_due_group_again(self):
        la, lo = AirportGradeTest.grid(None, 45.0, 7.0)
        dem = FaultyDem()
        ag = airportgrade.AirportGrader(fx.db(), dem)
        hooks = []
        ag.on_replan.append(lambda: hooks.append(1))
        with revisit.scope():
            ag.apply(la, lo, dem.fn(la, lo))           # planned short
        plans = ag.stats["plans"]
        dem.bad = False
        n0 = airportgrade.short_reads()
        with revisit.scope() as b:
            ag.refresh_short(la, lo)                  # not due yet: nothing planned, nothing read short
        self.assertTrue(b.inputs_complete)
        self.assertEqual((ag.stats["plans"], hooks, airportgrade.short_reads()), (plans, [], n0))
        self.now[0] += airportgrade.demmod.SHORT_RETRY_S + 1.0
        with revisit.scope() as b:
            ag.refresh_short(la, lo)
        self.assertTrue(b.inputs_complete)
        self.assertEqual(ag.stats["plans"], 2 * plans, "due: planned again before the block's grid")
        self.assertEqual(len(hooks), 1, "on_replan once")
        self.assertEqual(airportgrade.short_reads(), n0)
        with revisit.scope() as b:
            ag.apply(la, lo, dem.fn(la, lo))
        self.assertTrue(b.inputs_complete, "the block's reads are whole now")

    def test_refresh_short_loads_an_unloaded_grader(self):
        db = one_runway(45.0, 7.0)
        ag = airportgrade.AirportGrader(None, PlaneDem(), loader=lambda: db)
        hooks = []
        ag.on_replan.append(lambda: hooks.append(1))
        self.now[0] += airportgrade.demmod.SHORT_RETRY_S + 1.0
        ag.refresh_short(np.array([45.0]), np.array([7.0]))
        self.assertIs(ag.db, db)
        self.assertEqual(hooks, [1])

    def test_the_worker_drops_its_dirty_chunks_on_replan(self):
        import inspect
        import threading
        from types import SimpleNamespace
        import blockworker
        cc = self._cache()
        blockworker._drop_dirty_chunks(SimpleNamespace(chunks={7: cc}, lock=threading.Lock()))
        self.assertIsNone(cc.get((1, 0)))
        self.assertIn("on_replan.append", inspect.getsource(blockworker._State.__init__))

    def test_the_server_drops_its_anchors_dirty_chunks_on_replan(self):
        from types import SimpleNamespace
        import earthd
        s = earthd.Server.__new__(earthd.Server)
        cc = self._cache()
        s.anchors = {1: SimpleNamespace(chunks=cc)}
        earthd.Server._air_replanned(s)
        self.assertIsNone(cc.get((1, 0)))
        self.assertIsNotNone(cc.get((0, 0)))

    def test_the_disk_refuses_a_block_whose_chunks_were_dropped_meanwhile(self):
        import blockcache
        cc = self._cache()
        bc = blockcache.Build.__new__(blockcache.Build)
        bc.seat, bc.chunks, bc.drops0 = None, cc, cc.drops
        bc.base, bc.pads = "base", "pads"
        bc._keys = lambda: ("base", "pads")       # (a stand-in Build: its inputs did not change during the build)
        with revisit.scope() as bc.scope:
            pass
        self.assertIsNone(bc._short({}, {}, None, [(0, 0)]))
        cc.drop_dirty()
        self.assertIn("dropped", bc._short({}, {}, None, [(0, 0)]) or "")

    def _state(self, grader, cc, tmp, order):
        from types import SimpleNamespace

        def sample(la, lo, zoom):
            order.append("dem")
            return np.full(np.shape(la), 10.0)
        return SimpleNamespace(md=None, surface=None, sea=None, widths=None, airports=grader, cache_dir=tmp,
                               dem=SimpleNamespace(sample=sample), regional_poles="europe",
                               anchor=lambda *a: (None, cc))

    def test_build_refreshes_first_and_flags_a_drop_during_it(self):
        import tempfile
        import blockworker
        import heightmap
        for drop_mid, flagged in ((False, False), (True, True)):
            order = []
            cc = self._cache()
            grader = airportgrade.AirportGrader(one_runway(45.0, 7.0), PlaneDem())
            grader.refresh_short = lambda la, lo: order.append("refresh")
            apply0 = grader.apply

            def apply(la, lo, z, cc=cc, drop_mid=drop_mid):
                if drop_mid:
                    cc.mark_dirty([(0, 0)])
                    cc.drop_dirty()                     # another thread's replan, mid-build
                return apply0(la, lo, z)
            grader.apply = apply
            with tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(blockworker, "_s", self._state(grader, cc, tmp, order)):
                with revisit.scope():
                    info = blockworker._build(1, 7.0, 7.0, 14, 1 / 256, 0.0, 0.0, heightmap.CHUNK * 2, tmp, "b.png")
            self.assertEqual(order[0], "refresh", "the due groups planned again before the grid")
            if flagged:
                self.assertIs(info.get("airportsComplete"), False)
            else:
                self.assertNotIn("airportsComplete", info)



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
                self.assertEqual(self.bw.far_tag(self.ag, lat, lon, t),
                                 self.bw._far_key(lat, lon, t, 17, 1 / 64, None, True, lay)[-1])
            c = mapcells.cell_of(lat, lon)
            for z in (14, airportgrade.MIN_GRADED_ZOOM - 1):
                x, y = c.x >> (14 - z), c.y >> (14 - z)
                self.assertEqual(self.bw.far_global_tag(self.ag, z, x, y),
                                 self.bw._far_global_key(z, x, y, 15, 16, "lay")[-1])
        self.assertIs(self.bw.far_tag(None, 45.0, 7.02, ff.Tile(1, 0, 0)), False)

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
        self.assertEqual(earthd.Server._far_tex_tag(s, anchor, t), (self.bw.far_tag(self.ag, 45.0, 7.02, t),))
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



# ---- THE REGISTRY (design2 review finding 3; third option, step 7) -------------------------------------------------
# Every kept item of the revisit cache, found by its call sites (ast, not a grep of literals), and its airport policy.
# Policies: "R"    its key holds the whole snapshot's ground rules (blockworker._ground_rules / Server.ground_rules:
#                  the airport snapshot is in them), so it is built again when the weekly OurAirports snapshot changes;
#           "tag"  its key holds the exact per-group airport tag of the box it really reads (blockworker._airport_area,
#                  _far_key / _far_global_key's last part, Server._far_tex_tag), or inherits one through its base key;
#           "none" it reads no airport ground (the reason says why).
# CHAIN-HOLDING KINDS ARE R: a kind that keeps anything a bridge chain solved (the chains read airport ground anywhere
# along a bridge, outside every box) may never be "tag": no box's tag covers what a chain read.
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
    "fargeo": ("tag", "far terrain on its tile's lattice: _far_key / _far_global_key's area tag"),
    "far": ("tag", "anchor far tile (geometry + texture): _far_tile_key holds _far_key's area tag"),
    "fartex": ("tag", "far texture's rock and snow come from its geometry's grid: Server._far_tex_tag (Codex r2 #4)"),
    "farfin": ("tag", "finished far tile: inherits the tag through its base key (fargeo / far key; PolicySplitTest)"),
    "bldfar": ("tag", "far buildings' feet in the tile box: _airport_area over the box (+ 250 m pad)"),
    "bldsky": ("tag", "skyline buildings' feet in the square: _airport_area over the box (+ 250 m pad)"),
    "bldpack": ("tag", "far geotile building pack's feet in tile.box: _airport_area (far_geo)"),
    "bldhz": ("tag", "far geotile horizon buildings' feet in tile.box: _airport_area (far_geo)"),
    # none: reads no airport ground
    "plans": ("none", "road plans on plan_elev (DEM + lids); tunnel grounds airports=False (AirportPlanGuardTest)"),
    "rssq": ("none", "roadsys profile squares on roadsys.GROUND = plan_elev (DEM + lids, _ground_state in the key)"),
    "cellfacts": ("none", "per-cell road specs and level ranges from map data + lidar answers; no heights"),
    "paint": ("none", "2D photo paint parts from the cells' map data (roads, lots, urban, widths); no heights"),
    "sunfit": ("none", "shade fit: its key digests the raw DEM nodes it reads (dem.sample), not the airport ground"),
}

# The call sites, (file, the function they stand in (dotted, "<module>" at the top), op, kind): a new site of a known
# kind must be listed here too, so a new store or key is looked at once. revisit.store / .key / .format_key and
# farrestore.keep / .key (farfin: farrestore.KIND).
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
    ('mpshare.py', 'Hub._keep', 'revisit.store', 'plans'),
    ('paintlist.py', '_Set._shared', 'revisit.key', 'paint'),
    ('paintlist.py', '_Set._shared', 'revisit.store', 'paint'),
    ('plancache.py', 'PlanCache._decided', 'revisit.store', 'plans'),
    ('plancache.py', 'PlanCache._revisit_key', 'revisit.format_key', 'plans'),
    ('plancache.py', 'PlanCache.store', 'revisit.store', 'plans'),
    ('roads.py', '_facts_baked', 'revisit.store', 'cellfacts'),
    ('roads.py', '_facts_key', 'revisit.format_key', 'cellfacts'),
    ('roads.py', '_facts_store', 'revisit.store', 'cellfacts'),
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
