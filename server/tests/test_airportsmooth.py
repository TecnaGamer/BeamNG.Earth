"""airportsmooth: the ground round an airport smoothed, the DEM kept bit for bit past the zone. BoundaryTest: the
smoothing's reach (up to FLAT_MAX_M + RAMP_M past the pavement) is what finds a map cell's runway groups, so the ground
is one surface across a z14 cell boundary, whatever the batch (Codex r1 F1 on #1588)."""
import math
import os
import sys
import unittest
import unittest.mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import airportfixtures as fx        # noqa: E402
import airportgrade                 # noqa: E402
import airports                     # noqa: E402
import airportsmooth as asm          # noqa: E402
import mapcells                     # noqa: E402
import runwaygeom                   # noqa: E402

_K = 111320.0                       # m a degree of latitude (the fixtures' plane)
_CELL = mapcells.cell_of(45.0, 7.0)
_W, _S, _E, BOUNDARY = _CELL.bounds()       # BOUNDARY: the latitude of the cell's north edge (a z14 row boundary)
RW_LON = _W + 0.003                 # the runways' west ends (heading 090, 3 km: they cross into the next cells east)
MID_LON = RW_LON + 1500.0 / (_K * math.cos(math.radians(45.0)))    # the first runway's middle
SOUTH_M = 454.0                     # Codex's witness: the runway's centreline this far south of the boundary


def boundary_world(north_m=None, length_m=3000.0):
    """An AirportDB of one 3 km runway (id 101) SOUTH_M south of BOUNDARY, and with north_m a second one (id 102) that
    far north of it (its own grading group); length_m the first runway's length (a moved end)."""
    ap = fx.airport(1, "KBND", BOUNDARY - 0.01, RW_LON, 100)
    rows = [fx.runway(101, ap, BOUNDARY - SOUTH_M / _K, RW_LON, 90.0, length_m)]
    if north_m is not None:
        rows.append(fx.runway(102, ap, BOUNDARY + north_m / _K, RW_LON, 90.0, 3000.0))
    return airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))


class RollingDem:
    """dem.Dem-like (zoom ignored): 8 m rolls over a 30 m base, the ground the smoothing flattens."""

    @staticmethod
    def fn(lat, lon):
        y = (np.asarray(lat, np.float64) - BOUNDARY) * _K
        x = (np.asarray(lon, np.float64) - _W) * _K * math.cos(math.radians(45.0))
        return 30.0 + 8.0 * np.sin(x / 210.0) * np.cos(y / 170.0)

    def sample(self, lat, lon, zoom, progress=None):
        return self.fn(lat, lon)


class _Rw:
    def __init__(self):
        self.id = 1


class SmoothTest(unittest.TestCase):
    def setUp(self):
        g = runwaygeom.Geometry("x", -27.0, 153.0, 1.0, 0.0, 2000.0, 45.0, 7.5, 140.0, 60.0, 0.0, None, True)
        self.g = g
        self._geometry = runwaygeom.geometry
        runwaygeom.geometry = lambda rw: g
        self.addCleanup(lambda: setattr(runwaygeom, "geometry", self._geometry))
        # rolling ground: 3 m humps every 80 m on a gentle 0.5 % slope
        self.dem = lambda la, lo: (np.asarray(la) + 27.0) * 111000.0 * 0.005 + 3.0 * np.sin(np.asarray(lo) * 111000.0 / 80.0)
        self.s = asm.Surface([_Rw()], self.dem)

    def test_humps_smoothed_on_the_apron_side(self):
        s = np.linspace(200.0, 1800.0, 200)
        la, lo = self.g.latlon(s, np.full_like(s, 300.0))       # 300 m off the centreline: the aprons
        z = self.dem(la, lo)
        out = self.s.apply(la, lo, z)
        left = np.ptp(out - np.polyval(np.polyfit(s, out, 1), s))
        was = np.ptp(z - np.polyval(np.polyfit(s, z, 1), s))
        self.assertGreater(was, 5.0)
        self.assertLess(left, 0.15 * was, "the humps cut to under 15 %")

    def test_far_ground_bit_for_bit(self):
        la, lo = self.g.latlon(np.array([1000.0]), np.array([3000.0]))
        z = self.dem(la, lo)
        self.assertTrue(np.array_equal(self.s.apply(la, lo, z), z))

    def test_deterministic(self):
        s2 = asm.Surface([_Rw()], self.dem)
        self.assertTrue(np.array_equal(self.s.z, s2.z))


class GridBoundTest(unittest.TestCase):
    """Codex r1 #10 / review F8 on #1588 unit G: the smoothing grid is bounded before anything is allocated (a group
    over MAX_GRID_CELLS gets no surface, its strips only); a non-finite DEM sample takes the finite median."""

    def surface(self, length, heading_deg=45.0, sample=None):
        h = math.radians(heading_deg)
        g = runwaygeom.Geometry("x", 45.0, 7.0, math.sin(h), math.cos(h), length, 45.0, 7.5, 140.0, 60.0, 0.0, None,
                                True)
        with unittest.mock.patch.object(runwaygeom, "geometry", lambda rw: g):
            return asm.Surface([_Rw()], sample or RollingDem.fn)

    def test_bound(self):
        self.assertEqual(asm.MAX_GRID_CELLS, 400_000)

    def test_hostile_group_allocates_nothing(self):
        with unittest.mock.patch.object(asm.np, "meshgrid", side_effect=AssertionError("allocated")):
            with self.assertRaises(asm.GridTooLarge):
                self.surface(940e3)
            with self.assertRaises(asm.GridTooLarge):
                self.surface(float("nan"))

    def test_edwards_sized_runway_gets_its_surface(self):
        s = self.surface(11900.0)
        self.assertLessEqual(s.z.size, asm.MAX_GRID_CELLS)
        self.assertTrue(np.isfinite(s.z).all())

    def test_infinite_samples_take_the_finite_median(self):
        def sample(la, lo):
            z = RollingDem.fn(la, lo)
            z[::2] = np.inf                 # (more than half of the finite-or-inf samples: nanmedian gave inf)
            z[1::5] = np.nan
            return z
        s = self.surface(1000.0, sample=sample)
        self.assertTrue(np.isfinite(s.z).all(), "no inf in the median nor in the blurred grid")

    def test_grader_without_a_surface_grades_the_strips(self):
        """A group over the budget: its plans fitted on the DEM, no smoothing; the same heights in any order."""
        db = boundary_world()
        dem = RollingDem()
        with unittest.mock.patch.object(asm, "MAX_GRID_CELLS", 100):
            ag = airportgrade.AirportGrader(db, dem)
            la = np.array([BOUNDARY - SOUTH_M / _K, BOUNDARY - (SOUTH_M + 700.0) / _K])
            lo = np.array([MID_LON, MID_LON])
            z = ag.apply(la, lo, dem.fn(la, lo))
            plans = ag.plans_for(db.groups_in_cell(mapcells.cell_of(float(la[0]), MID_LON))[0])
        want = runwaygeom.apply(plans, la, lo, dem.fn(la, lo))[0]
        np.testing.assert_array_equal(z, want, "the strips graded on the DEM, no smoothing")
        np.testing.assert_array_equal(z[1:], dem.fn(la, lo)[1:], "700 m off the pavement: the DEM")


_PCELL = mapcells.cell_of(0.5, 10.0)
_PW, _PS = _PCELL.bounds()[0], _PCELL.bounds()[1]   # the probe's z14 corner (its cell's south-west one) at lat ~0.5


def _at(e, n):
    """lat, lon e m east and n m north of the probe's corner (a local plane: fine over a few km)."""
    return _PS + n / _K, _PW + e / (_K * math.cos(math.radians(_PS)))


def symmetry_world(third=False, more=()):
    """Codex r1 #1 on #1588 unit G (the design's probe): runway 101, 3 km heading 135, centred 1131 m west and south of
    a z14 corner; runway 102, 400 m heading 090, centred on the corner. Their strips' boxes overlap (one group), but
    102's search (its length / 2 + 2 x (MAX_REACH + PROTECT_M)) did not reach 101's centreline 1600 m away. third:
    runway 103, 400 m heading 090, 1 km east of the corner: related to 102 only. more: further (id, e, n, heading,
    length) rows."""
    ap = fx.airport(1, "KSYM", _PS, _PW, 100)
    d = 1500.0 / math.sqrt(2.0)
    rows = [fx.runway(101, ap, *_at(-1131.0 - d, -1131.0 + d), 135.0, 3000.0),
            fx.runway(102, ap, *_at(-200.0, 0.0), 90.0, 400.0)]
    if third:
        rows.append(fx.runway(103, ap, *_at(800.0, 0.0), 90.0, 400.0))
    for rid, e, n, h, length in more:
        rows.append(fx.runway(rid, ap, *_at(e, n), h, length))
    return airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))


def _ids(groups):
    return [[r.id for r in g] for g in groups]


class GroupSymmetryTest(unittest.TestCase):
    """Codex r1 #1 (P1) on #1588 unit G: a runway's grading group is the connected component of runwaygeom.groups' box
    overlap, found from any of its runways alike (a search radius that reaches every related runway from either side,
    and a pair test evaluated in id order: review F2), so the cells round a corner and a point's batch-mates never
    change a height."""

    def rw(self, db, rid):
        return next(r for r in db.runways if r.id == rid)

    def test_group_is_the_same_from_either_runway(self):
        db = symmetry_world()
        self.assertEqual(_ids(runwaygeom.groups(db.runways)), [[101, 102]], "(one group: their boxes overlap)")
        self.assertEqual(sorted(r.id for r in db.group(self.rw(db, 101))), [101, 102])
        self.assertEqual(sorted(r.id for r in db.group(self.rw(db, 102))), [101, 102])
        fresh = symmetry_world()
        self.assertEqual(sorted(r.id for r in fresh.group(self.rw(fresh, 102))), [101, 102], "(asked first from 102)")

    def test_chain_of_three(self):
        db = symmetry_world(third=True)
        self.assertEqual(_ids(runwaygeom.groups(db.runways)), [[101, 102, 103]])
        for rid in (103, 102, 101):
            fresh = symmetry_world(third=True)
            self.assertEqual(sorted(r.id for r in fresh.group(self.rw(fresh, rid))), [101, 102, 103], rid)

    def test_corner_cells_agree(self):
        db = symmetry_world()
        z, x, y = _PCELL
        cells = [mapcells.CellKey(z, x + dx, y + dy) for dx in (-1, 0) for dy in (0, 1)]
        got = {tuple(k): _ids(db.groups_in_cell(k)) for k in cells}
        self.assertIn([[101, 102]], got.values())
        for k, g in got.items():
            self.assertIn(g, ([], [[101, 102]]), f"cell {k}: the whole group or none")

    def z(self, ag, pts):
        la = np.array([_at(e, n)[0] for e, n in pts])
        lo = np.array([_at(e, n)[1] for e, n in pts])
        return ag.apply(la, lo, RollingDem.fn(la, lo))

    def test_point_bits(self):
        """(-+1.1 cm, 550 m) from the corner: two cells; alone, as a pair and with a point 3 km away: the same bits."""
        ag = airportgrade.AirportGrader(symmetry_world(), RollingDem())
        w, e, far = (-0.011, 550.0), (0.011, 550.0), (3000.0, 2500.0)
        self.assertNotEqual(mapcells.cell_of(*_at(*w)), mapcells.cell_of(*_at(*e)))
        alone = np.r_[self.z(ag, [w]), self.z(ag, [e])]
        np.testing.assert_array_equal(self.z(ag, [w, e]), alone, "alone or as a pair")
        np.testing.assert_array_equal(self.z(ag, [w, e, far])[:2], alone, "with a point 3 km away")
        self.assertLess(abs(float(alone[0] - alone[1])), 0.01, "one surface across the corner's meridian")

    def test_order_of_asking(self):
        pts = [(-0.011, 550.0), (0.011, 550.0), (-300.0, -0.011), (-300.0, 0.011), (400.0, 300.0)]
        a = airportgrade.AirportGrader(symmetry_world(), RollingDem())
        b = airportgrade.AirportGrader(symmetry_world(), RollingDem())
        za = np.concatenate([self.z(a, [p]) for p in pts])
        zb = np.concatenate([self.z(b, [p]) for p in reversed(pts)])[::-1]
        np.testing.assert_array_equal(za, zb, "two graders, the cells asked in opposite orders")

    def test_pair_test_in_id_order(self):
        """Review F2: a distance that differed by its arguments' order (another libm, another CPU) gives one answer
        from either start: the pair is measured from its smaller id."""
        real = airports._hav

        def lopsided(lat0, lon0, lat, lon):         # "far apart" seen from the more northern runway only
            d = real(lat0, lon0, lat, lon)
            return np.where(np.asarray(lat) < lat0, np.inf, d)
        for start in (101, 102):
            db = symmetry_world()
            with unittest.mock.patch.object(airports, "_hav", lopsided):
                a = sorted(r.id for r in db.group(self.rw(db, start)))
                db2 = symmetry_world()
                b = sorted(r.id for r in db2.group(self.rw(db2, 203 - start)))
            self.assertEqual(start in b, (203 - start) in a, f"membership symmetric ({a} / {b})")

    def test_polar_rule_in_the_pair_test(self):
        """Poleward of POLAR_LAT the lon boxes degenerate: two runways both past it are related whatever their
        distance (review F2: written into the pair test, so either side gives it)."""
        ap = fx.airport(1, "POLE", 85.5, 0.0, 100)
        rows = [fx.runway(1, ap, 85.5, 0.0, 90.0, 1000.0), fx.runway(2, ap, -85.5, 90.0, 90.0, 1000.0),
                fx.runway(3, ap, 80.0, 0.0, 90.0, 1000.0)]
        db = airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(rows, fx.RUNWAY_COLS))
        self.assertTrue(db._related(0, 1) and db._related(1, 0))
        self.assertFalse(db._related(0, 2) or db._related(2, 0))
        self.assertEqual([r.id for r in db.group(db.runways[0])], [1], "(related, not one group: their boxes apart)")

    def test_fidelity_against_every_pair(self):
        """30 runways scattered over 24 km (random lengths and headings): each one's group is its component of
        runwaygeom.groups over all of them, from every start."""
        rng = np.random.default_rng(1588)
        more = [(300 + i, float(rng.uniform(-12000, 12000)), float(rng.uniform(-12000, 12000)),
                 float(rng.uniform(0, 180)), float(rng.choice([300.0, 800.0, 1500.0, 3000.0]))) for i in range(30)]
        db = symmetry_world(third=True, more=more)
        want = {r.id: sorted(o.id for o in g) for g in runwaygeom.groups(db.runways) for r in g}
        self.assertGreater(max(len(v) for v in want.values()), 3, "(some groups chain several runways)")
        for r in db.runways:
            fresh = symmetry_world(third=True, more=more)
            self.assertEqual(sorted(o.id for o in fresh.group(self.rw(fresh, r.id))), want[r.id], r.id)


class BoundaryTest(unittest.TestCase):
    """Codex r1 F1 on #1588: a 3 km runway SOUTH_M south of a z14 boundary. Its smoothing reaches FLAT_MAX_M + RAMP_M
    (950 m) past the pavement, but the cell north of the boundary found its runway groups by the strip's footprint
    (B_MAX 250 m) and kept the raw DEM: a step of metres across 2.2 cm, and a point's height depended on the other
    points of its batch. Every point here goes through AirportGrader.apply, the one reader of airport ground."""

    PS = BOUNDARY - 0.011 / _K      # 1.1 cm south of the boundary ...
    PN = BOUNDARY + 0.011 / _K      # ... and 1.1 cm north: 2.2 cm apart, in two cells

    def setUp(self):
        self.dem = RollingDem()
        self.assertNotEqual(mapcells.cell_of(self.PS, MID_LON), mapcells.cell_of(self.PN, MID_LON))

    def grader(self, north_m=None):
        return airportgrade.AirportGrader(boundary_world(north_m), self.dem)

    def z(self, ag, la, lo):
        la, lo = np.atleast_1d(np.asarray(la, np.float64)), np.atleast_1d(np.asarray(lo, np.float64))
        return ag.apply(la, lo, self.dem.fn(la, lo))

    def test_no_step_across_the_boundary(self):
        ag = self.grader()
        s, n = float(self.z(ag, self.PS, MID_LON)[0]), float(self.z(ag, self.PN, MID_LON)[0])
        self.assertLess(abs(s - n), 0.01, f"one surface across the cell boundary: {s:.3f} m south, {n:.3f} m north, "
                                          f"2.2 cm apart")

    def test_alone_or_as_a_pair_the_same_bits(self):
        ag = self.grader()
        s, n = self.z(ag, self.PS, MID_LON), self.z(ag, self.PN, MID_LON)
        pair = self.z(ag, [self.PS, self.PN], [MID_LON, MID_LON])
        np.testing.assert_array_equal(pair, np.r_[s, n], "a point's height does not depend on its batch")

    def test_row_along_the_boundary_batch_or_one_by_one(self):
        # 50 pairs, each 2.2 cm apart across the boundary at one longitude, past both runway ends (three cells east-west)
        lo = np.repeat(np.linspace(RW_LON - 0.005, RW_LON + 0.045, 50), 2)
        la = np.where(np.arange(100) % 2 == 0, self.PS, self.PN)
        row = self.z(self.grader(), la, lo)                         # (its own grader: nothing planned before)
        ag = self.grader()
        one = np.array([self.z(ag, a, o)[0] for a, o in zip(la, lo)])
        np.testing.assert_array_equal(row, one, "100 points along the boundary: one batch = one by one")
        self.assertLess(float(np.max(np.abs(row[0::2] - row[1::2]))), 0.01, "no step across the boundary along the row")

    def test_reach_edge(self):
        """Inside the smoothing's reach the ground is smoothed (in the north cell too); 1 m past it the DEM, bit for
        bit; a cell wholly past it finds no group."""
        db = boundary_world()
        ag = airportgrade.AirportGrader(db, self.dem)
        g = runwaygeom.geometry(next(r for r in db.runways if r.id == 101))
        full = min(max(asm.FLAT_K * g.length, asm.FLAT_MIN_M), asm.FLAT_MAX_M)
        t_sign = 1.0 if float(g.latlon(np.array([g.length / 2]), np.array([100.0]))[0][0]) > BOUNDARY - SOUTH_M / _K \
            else -1.0

        def north_of_pavement(d):
            la, lo = g.latlon(np.array([g.length / 2]), np.array([t_sign * (g.paved_half + d)]))
            return np.asarray(la, np.float64), np.asarray(lo, np.float64)
        la_in, lo_in = north_of_pavement(full + asm.RAMP_M - 10.0)
        la_out, lo_out = north_of_pavement(full + asm.RAMP_M + 1.0)
        self.assertEqual(mapcells.cell_of(float(la_in[0]), float(lo_in[0])), mapcells.cell_of(self.PN, MID_LON),
                         "(both test points in the cell north of the boundary)")
        np.testing.assert_array_equal(ag.apply(la_out, lo_out, self.dem.fn(la_out, lo_out)), self.dem.fn(la_out, lo_out),
                                      "1 m past the reach: the DEM bit for bit")
        self.assertFalse(np.array_equal(ag.apply(la_in, lo_in, self.dem.fn(la_in, lo_in)), self.dem.fn(la_in, lo_in)),
                         "10 m inside the reach, north of the boundary: smoothed")
        self.assertEqual([[r.id for r in grp] for grp in ag._groups(np.array([self.PN]), np.array([MID_LON]))], [[101]],
                         "the cell north of the boundary (inside the reach) finds the runway's group")
        far = mapcells.cell_of(self.PN, MID_LON)
        far = mapcells.CellKey(far.z, far.x, far.y - 1)             # the next row north: wholly past the reach
        self.assertGreater(far.bounds()[1] - BOUNDARY, (full + asm.RAMP_M + g.paved_half - SOUTH_M) / _K)
        la, lo = far.center()
        self.assertEqual(ag._groups(np.array([la]), np.array([lo])), [], "a cell past the reach: no group")

    def test_overlapping_zones_same_bits_from_either_cell(self):
        """A second runway 600 m north of the boundary (its own grading group): both zones cover the boundary; either
        cell applies both, in the same order."""
        db = boundary_world(north_m=600.0)
        groups = {frozenset(o.id for o in db.group(rw)) for _d, rw in db.near(BOUNDARY, MID_LON, 3000.0)}
        self.assertEqual(groups, {frozenset({101}), frozenset({102})}, "(two grading groups)")
        ag = airportgrade.AirportGrader(db, self.dem)
        s, n = self.z(ag, self.PS, MID_LON), self.z(ag, self.PN, MID_LON)
        pair = self.z(ag, [self.PS, self.PN], [MID_LON, MID_LON])
        np.testing.assert_array_equal(pair, np.r_[s, n], "either cell, alone or together: the same bits")
        self.assertLess(abs(float(s[0]) - float(n[0])), 0.01, "one surface across the boundary")

    def test_overlapping_zones_fold_in_id_order(self):
        """Review F8 (P3) on #1588 unit G: two groups' smoothing zones overlap (groups only PROTECT_M apart can be 1.9 km
        within each other's reach), so the second surface weighs on ground the first one changed. Deterministic as a
        fixed fold in the groups' id order of per-group pure functions (each Surface from the raw DEM), whichever cell
        or point a grader is asked first."""
        both = boundary_world(north_m=600.0)
        ap = fx.airport(1, "KBND", BOUNDARY - 0.01, RW_LON, 100)
        north = airports.AirportDB.from_csv(fx.to_csv([ap], fx.AIRPORT_COLS), fx.to_csv(
            [fx.runway(102, ap, BOUNDARY + 600.0 / _K, RW_LON, 90.0, 3000.0)], fx.RUNWAY_COLS))
        la, lo = np.array([self.PS, self.PN]), np.array([MID_LON, MID_LON])
        z = {k: self.z(airportgrade.AirportGrader(db, self.dem), la, lo)
             for k, db in (("both", both), ("south", boundary_world()), ("north", north))}
        # (at the boundary 102's weight is 1, the flat of its zone: its fold replaces what 101 made, so "both" is
        # "north" there by design; both zones weigh, the later partly, on its ramp: a line south of the boundary)
        line_la = BOUNDARY - np.arange(0.0, 900.0, 10.0) / _K
        line_lo = np.full(line_la.shape, MID_LON)
        sa = airportgrade.AirportGrader(both, self.dem)
        ws = {g[0].id: sa._entry(g)[1].weight(line_la, line_lo) for g in sa._groups(line_la, line_lo)}
        # (a weight under float resolution, 1e-5 at the ramp's foot, changes no bit: such points left out)
        part = (ws[101] > 0.0) & (ws[102] > 0.01) & (ws[102] < 0.99)
        self.assertTrue(part.any(), "(the zones overlap with 102 on its ramp)")
        zl = {k: self.z(airportgrade.AirportGrader(db, self.dem), line_la[part], line_lo[part])
              for k, db in (("both", both), ("south", boundary_world()), ("north", north))}
        self.assertTrue(np.all(zl["both"] != zl["south"]) and np.all(zl["both"] != zl["north"]),
                        "(both zones weigh where 102 is on its ramp)")
        firsts = ([(self.PN, MID_LON)], [(self.PS, MID_LON)], [(BOUNDARY + 600.0 / _K, RW_LON + 0.01)],
                  [(BOUNDARY - SOUTH_M / _K, RW_LON + 0.01), (self.PN, MID_LON)])
        for first in firsts:
            ag = airportgrade.AirportGrader(both, self.dem)
            for a, o in first:
                self.z(ag, a, o)
            np.testing.assert_array_equal(self.z(ag, la, lo), z["both"], f"asked {first} first")
        ag = airportgrade.AirportGrader(both, self.dem)
        groups = ag._groups(la, lo)
        self.assertEqual([[r.id for r in g] for g in groups], [[101], [102]], "(id order)")
        zs = self.dem.fn(la, lo)
        for g in groups:
            zs = ag._entry(g)[1].apply(la, lo, zs)
        want = runwaygeom.apply([p for g in groups for p in ag._entry(g)[0]], la, lo, zs)[0]
        np.testing.assert_array_equal(z["both"], want, "surface 101, then 102, then the plans")


if __name__ == "__main__":
    unittest.main()
