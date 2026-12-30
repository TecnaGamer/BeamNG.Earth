"""The places of the highway signs against the Python they replaced, bit for bit: the geometry below them (signgeometry.rs,
PR #2413), gantries (gantryplan.rs, #2414), panel layout (signlayout.rs, #2415), pavement outlines and neighbourhoods
(signpavement.rs, #2419)."""
import copy
import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import exitsigns  # noqa: E402
import fast  # noqa: E402
import highwaysigns  # noqa: E402
import mapcells  # noqa: E402
import signcontext  # noqa: E402
import signlayout  # noqa: E402
import signroads  # noqa: E402
import throughsigns  # noqa: E402
import test_merge_signs  # noqa: E402
import test_sign_layout  # noqa: E402
from highwaysigns_reference import old  # noqa: E402
from portcompare import answer, bits  # noqa: E402

FRAME = test_sign_layout.FRAME


def grid(rng, n, columns=2, step=5.):
    """Points on a coarse grid: equal distances, repeated points, edges through a query and right angles are common."""
    return rng.integers(-6, 7, (n, columns)) * step


def line(rng, columns=2, most=12):
    n = int(rng.integers(2, most))
    if rng.random() < .5:
        return grid(rng, n, columns)
    return np.cumsum(rng.uniform(-9., 12., (n, columns)), axis=0)


def closed(rng):
    p = grid(rng, int(rng.integers(3, 9))) if rng.random() < .5 else rng.uniform(-30., 30., (int(rng.integers(3, 9)), 2))
    return np.vstack([p, p[:1]])


def query(rng):
    return grid(rng, 1)[0] if rng.random() < .5 else rng.uniform(-35., 35., 2)


class Compare(unittest.TestCase):
    def same(self, module, name, *args, **kw):
        was, now = getattr(old(module.__name__), name), getattr(module, name)
        want, got = answer(was, *args, **kw), answer(now, *args, **kw)
        self.assertEqual(got, want, (name, args))
        return want


class SignGeometryPortTest(Compare):
    def test_station(self):
        rng, none = np.random.default_rng(2413), 0
        for _ in range(3000):
            path = line(rng, int(rng.choice((2, 3))))
            arc = np.r_[0., np.cumsum(np.sqrt((np.diff(path[:, :2], axis=0) ** 2).sum(1)))]
            for s in (-1., 0., 1e12, float(rng.choice(arc)), math.nextafter(float(rng.choice(arc)), 0.),
                      float(rng.uniform(0., arc[-1] + 1.))):
                none += self.same(exitsigns, '_station', path, s) == bits(None)
        for path in ([[0., 0.]], [[1., 1.], [1., 1.]], [[0., 0.], [1e-3, 0.]], [[0., 0.], [9.99e-4, 0.]]):
            none += self.same(exitsigns, '_station', np.array(path), 0.) == bits(None)
        self.assertGreater(none, 2)

    def test_nearest(self):
        rng = np.random.default_rng(24131)
        for _ in range(3000):
            rows = [(f'w{i}', i, line(rng, int(rng.choice((2, 3, 5)))), 7.) for i in range(int(rng.integers(0, 6)))]
            rows += [('again', -1, r[2].copy(), 7.) for r in rows[:1]]             # the first of two equal ones
            if rng.random() < .2:
                rows.insert(0, ('point', 0, np.zeros((1, 2)), 7.))
            if rng.random() < .3:
                rows = [(a, b, c.tolist(), d) for a, b, c, d in rows]
            self.same(exitsigns, '_nearest', query(rng), rows)
        self.assertEqual(self.same(exitsigns, '_nearest', np.zeros(2), []), bits(None))

    def test_on_deck(self):
        rng, seen = np.random.default_rng(24132), set()
        for _ in range(3000):
            chunks = [dict(n=line(rng, 3).tolist(), w=float(rng.integers(0, 9)), deck=bool(rng.random() < .7))
                      for _ in range(int(rng.integers(0, 4)))]
            chunks += [{}, dict(deck=True), dict(deck=True, n=[[0., 0., 0.]]), dict(deck=True, n=[[50., 0., 0.], [50., 9., 0.]])]
            seen.add(self.same(exitsigns, '_on_deck', query(rng), chunks, float(rng.choice((.5, 1., 2.5)))))
        self.assertEqual(seen, {bits(True), bits(False)})
        chunk = [dict(deck=True, n=[[0., 0., 0.], [10., 0., 0.]], w=4.)]
        for y in (math.nextafter(3., 0.), 3., math.nextafter(3., 4.)):
            self.same(exitsigns, '_on_deck', np.array([5., y]), chunk, 1.)

    def test_clear_and_near_rows(self):
        rng, seen = np.random.default_rng(24133), set()
        for _ in range(4000):
            polygons = [closed(rng) for _ in range(int(rng.integers(0, 5)))]
            q, radius = query(rng), float(rng.choice((.5, 2.5, 5., 7.3)))
            seen.add(self.same(exitsigns, '_clear', q, radius, polygons))
            self.same(exitsigns, '_clear', q, radius, signroads.Outlines(polygons))
            rows = signroads.Pavements([(str(i), None, p, 1.) for i, p in enumerate(polygons)], polygons)
            self.same(exitsigns, '_near_rows', rows, q, radius)
            self.same(exitsigns, '_near_rows', rows, np.r_[q, 7.], 30.)
        self.assertEqual(seen, {bits(True), bits(False)})

    def test_clear_at_a_tangent_and_with_outlines_that_are_none(self):
        square = np.array([[0., 0.], [10., 0.], [10., 10.], [0., 10.], [0., 0.]])
        for x in (12., math.nextafter(12., 0.), math.nextafter(12., 13.), 5., 0., 10.):
            for y in (5., 0., 10., -2.):
                self.same(exitsigns, '_clear', np.array([x, y]), 2., [square])
        self.assertEqual(self.same(exitsigns, '_clear', np.zeros(2), 1., []), bits(True))
        for outline in (np.zeros((1, 2)), np.zeros((0, 2))):       # an outline of a point or of nothing: an error, not clear
            self.assertEqual(self.same(exitsigns, '_clear', np.zeros(2), 1., [outline])[0], 'raised')

    def test_spans(self):
        rng, longest = np.random.default_rng(24134), 0
        for _ in range(3000):
            angle = rng.choice((0., math.pi / 2, rng.uniform(0., 7.)))
            travel = np.array([math.cos(angle), math.sin(angle)])
            spans = self.same(exitsigns, '_spans', closed(rng), query(rng), travel, np.array([travel[1], -travel[0]]))
            longest = max(longest, len(spans[1]))
        self.assertGreater(longest, 1)


class PavementPortTest(Compare):
    def test_polygon_and_bounds(self):
        rng = np.random.default_rng(2419)
        for _ in range(3000):
            points = line(rng, int(rng.choice((2, 3, 5)))).astype(rng.choice((np.float32, np.float64)))
            widths = float(rng.uniform(2., 30.)) if rng.random() < .5 else rng.uniform(
                2., 30., len(points)).astype(rng.choice((np.float32, np.float64)))
            self.same(signroads, 'polygon', points, widths)
        for points in ([[0., 0.], [0., 0.]], [[0., 0.], [5., 0.], [0., 0.]], [[0., 0.], [5., 0.], [5., 0.], [5., 5.]]):
            self.same(signroads, 'polygon', np.array(points), 7)

    def test_bounds(self):
        rng = np.random.default_rng(24191)
        for case in range(500):
            polygons = [closed(rng) for _ in range(case % 6)]
            if polygons and case % 7 == 0:
                polygons[0][1, 0] = np.nan
            if case % 5 == 0:
                polygons = [p.astype(np.float32) for p in polygons]
            was, now = old('signroads').Outlines(polygons), signroads.Outlines(polygons)
            self.assertEqual(bits([now.lo, now.hi, list(now)]), bits([was.lo, was.hi, list(was)]))

    def cells(self, rng, lat, lon):
        """Roads around a point in map cells; a road is in every cell it is asked for from, under one id."""
        table = {}

        def cell(key):
            if key not in table:
                feats = next(c for c in test_merge_signs._merge_corpus(9, abs(hash(tuple(key))) % 2 ** 32) if c and c[0])[0]
                test_merge_signs.relocate(feats, lat, lon)
                table[key] = None if len(table) % 7 == 6 else feats
            return table[key]
        return cell

    def test_neighbourhoods(self):
        rng, rows = np.random.default_rng(24192), 0
        for lat, lon in ((42.7, -84.6), (0., 0.), (-33.9, 151.2), (69.6, 18.9), (89.7, 10.), (40., 179.9999)):
            cell = self.cells(rng, lat, lon)
            contexts = [], []
            for calls, module in zip(contexts, (old('signroads'), signroads)):
                own = {}        # (each side its own cells: signroads keeps a cell's rows on its features)
                calls.append(module.Context(lambda key, calls=calls, own=own: calls.append(tuple(key)) or own.setdefault(
                    tuple(key), copy.deepcopy(cell(key)))))
            for n in (0, 1, 2, 30, 2):
                points = np.c_[lon + rng.uniform(-.02, .02, n), lat + rng.uniform(-.02, .02, n)]
                got = []
                for calls in contexts:
                    p = calls[0].pavements(FRAME, points, bool(n % 4), float(320. if n < 9 else 35.))
                    around = calls[0].around(points)
                    self.assertIs(calls[0].pavements(FRAME, points, bool(n % 4), float(320. if n < 9 else 35.)) is p, n > 0)
                    got.append(bits([[(r[0], tuple(r[1]), *r[2:]) for r in p], [np.asarray(o) for o in getattr(p, 'outlines', None) or ()],
                                     {k: v for k, v in sorted(around.to_arrays('').items())}, calls[1:]]))
                self.assertEqual(got[1], got[0], (lat, n))
                rows += len(p)
        self.assertGreater(rows, 20)

    def test_padding_near_a_pole(self):
        for lat in (0., 60., -60., 89., 89.5, 90., -90.):
            points = np.array([[10., lat], [10.001, lat * .999]])
            asked = []
            for module in (old('signcontext'), signcontext):
                with mock.patch.object(mapcells, 'cells_near_points', side_effect=lambda *a: asked.append(bits(a[2:])) or ()):
                    module.Context(lambda key: None).around(points)
            self.assertEqual(asked[0], asked[1], lat)


def scene(rng):
    """A motorway with exits that share stations, sides and labels by chance; the pavements, bridges and ground beside it."""
    objects, rows, _ = test_sign_layout.fixture()
    for k in range(int(rng.integers(0, 4))):
        obj = copy.deepcopy(objects[int(rng.integers(0, 2))])
        shift = float(rng.choice((0., 10., 24.9, 25., 60., 400., 805.)))
        extra = obj['exit']
        extra['approach'] = [test_sign_layout.ll(-1900., 0.), test_sign_layout.ll(-shift, float(rng.choice((0., 0., 2., 3.5))))]
        obj['id'] -= int(rng.integers(0, 3)) * 1000
        extra['label'] = dict(ref=str(rng.choice(('72', '73A', ''))), routes=['I 96 East'] * int(rng.integers(0, 3)),
                              names=[str(x) for x in rng.choice(('Detroit', ' detroit ', 'Grand Rapids', 'Ypsilanti'),
                                                                int(rng.integers(1, 4)))])
        extra['side'] = int(rng.choice((-1, 1)))
        objects.append(obj)
    for k in range(int(rng.integers(0, 3))):                    # other pavement where a pole or a panel would stand
        x, y = float(rng.uniform(-1700., 0.)), float(rng.choice((-14., 12., 20.)))
        rows.append((f'osm:w{900 + k}:0', signroads.Spec(8., 'service', False, 0, False),
                     np.array([[x - 40., y, 0.], [x + 40., y + float(rng.uniform(-9., 9.)), 0.]]), 8.))
    chunks = [dict(deck=True, w=14., n=[[x, -20., 0.], [x, 20., 0.]]) for x in rng.uniform(-1700., 0., int(rng.integers(0, 3)))]
    slope = float(rng.choice((0., 300., 4e4)))
    return objects, rows, chunks, lambda la, lo: (np.asarray(lo) + 84.6) * slope + (np.asarray(la) - 42.7) * 2e4


def lay_out(modules, objects, rows, chunks, elev, box):
    signs, pavement = modules('highwaysigns'), modules('signroads')
    kept = pavement.Pavements(rows, [np.asarray(exitsigns_outline(modules, r)) for r in rows])
    context = SimpleNamespace(pavements=lambda *a, **k: kept)
    return signs.guide_layout(FRAME, copy.deepcopy(objects), context, box, elev, chunks)


def exitsigns_outline(modules, row):
    return modules('exitsigns')._outline(row[2], row[3])


class LayoutPortTest(Compare):
    def current(self, name):
        return dict(highwaysigns=highwaysigns, signroads=signroads, exitsigns=exitsigns)[name]

    def test_guide_layout(self):
        """Groups, gantries, merged and shifted boards, roadside panels and the owner's box, as the server asks for them."""
        rng, gantries, roadside, boards = np.random.default_rng(2415), 0, 0, set()
        for case in range(120):
            objects, rows, chunks, elev = scene(rng)
            box = test_sign_layout.BOX if case % 3 else (-900., -300., float(rng.uniform(-500., 300.)), 5.)
            want = lay_out(old, objects, rows, chunks, elev, box)
            self.assertEqual(bits(lay_out(self.current, objects, rows, chunks, elev, box)), bits(want), case)
            roadside += len(want[0])
            gantries += len(want[1])
            boards |= {len(s['panels']) for s in want[1]}
        self.assertGreater(gantries, 100)
        self.assertGreater(roadside, 100)
        self.assertGreaterEqual(len(boards), 3)
        self.assertEqual(bits(lay_out(self.current, [], [], [], test_sign_layout.flat, test_sign_layout.BOX)), bits(([], [])))

    def test_a_changed_value_is_noticed(self):
        objects, rows, chunks, elev = scene(np.random.default_rng(1))
        want = lay_out(old, objects, rows, [], elev, test_sign_layout.BOX)
        moved = copy.deepcopy(rows)
        moved[0][2][:, 1] += 1e-9
        self.assertNotEqual(bits(lay_out(self.current, objects, moved, [], elev, test_sign_layout.BOX)), bits(want))

    def test_gantry_dimensions(self):
        for names in (['Detroit'], ['A', 'Grand Rapids'], ['W' * 40], ['\u00cele-Perrot', '\u6771\u4eac', 'Stra\u00dfe'], ['']):
            for routes in ([], ['I 96 East'], ['I 96 East', 'US 23 North', 'M 14']):
                for direction in (None, '', 'WEST', 'Nord \u2013 Est'):
                    content = dict(names=names, routes=routes)
                    if direction is not None:
                        content['direction'] = direction
                    self.same(throughsigns, 'dimensions', content)

    def sign(self, rng):
        angle = float(rng.choice((0., .1, math.pi / 2, rng.uniform(0., 7.))))
        out = dict(centre=[*grid(rng, 1)[0].tolist(), 0.], travel=[math.cos(angle), math.sin(angle)],
                   bottom=float(rng.choice((2., 6., 9.8))))
        if rng.random() < .5:
            return dict(out, width=float(rng.integers(2, 9)), height=float(rng.choice((3., 4.))))
        return dict(out, panels=[dict(offset=float(o), width=float(rng.integers(2, 9)), height=float(rng.choice((3., 4.2))))
                                 for o in rng.integers(-5, 6, int(rng.integers(1, 4)))])

    def test_overlap_and_owner(self):
        rng, seen = np.random.default_rng(24151), set()
        for _ in range(6000):
            a, b = self.sign(rng), self.sign(rng)
            seen.add(self.same(signlayout, 'overlap', a, b))
            self.same(signlayout, 'overlap', a, b, float(rng.choice((0., .5, 5.))))
            x0, y0 = grid(rng, 1)[0].tolist()
            self.same(signlayout, 'owns', (x0, y0, x0 + 10., y0 + 10.), a)     # a centre on an edge is common
        self.assertEqual(seen, {bits(True), bits(False)})
        # two panels abreast that touch at the clearance, and one ulp to either side
        a = dict(centre=[0., 0., 0.], travel=[0., 1.], bottom=6., width=4., height=3.)
        for x in (math.nextafter(4.5, 0.), 4.5, math.nextafter(4.5, 5.)):
            for bottom in (6., math.nextafter(9.8, 0.), 9.8, math.nextafter(9.8, 10.)):
                self.same(signlayout, 'overlap', a, dict(a, centre=[x, 0., 0.], bottom=bottom))


class OlderModuleTest(unittest.TestCase):
    def test_an_older_module_is_refused_by_name(self):
        class Older:
            VERSION, ROAD_SWAP_SNAPSHOT_VERSION = 10 ** 6, 2
            road_swap_snapshot = staticmethod(lambda: None)
        with mock.patch.object(fast, '_ef', Older):
            for ask, name in ((exitsigns._geometry, 'SIGN_GEOMETRY_ABI'), (throughsigns._gantry, 'GANTRY_ABI'),
                              (signlayout._native, 'SIGN_LAYOUT_ABI'), (signcontext.native, 'SIGN_PAVEMENT_ABI')):
                with self.assertRaises(fast.NativeMissing) as raised:
                    ask()
                self.assertIn(name, str(raised.exception))
                self.assertIn(fast.REBUILD, str(raised.exception))


if __name__ == '__main__':
    unittest.main()
