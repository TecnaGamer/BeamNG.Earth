"""The route shields' selection (shieldspacing.rs, #2410) against the Python it replaced: routeindex.unique,
routerepeaters.thin and the filters by the existing signs, on seeded stations. The same signs, panels and order, to
the last bit of a distance or of two axes' product at its limit."""
import copy
import math
import random
import sys
import unittest
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dmath  # noqa: E402
import dnp  # noqa: E402
import highwayroutes  # noqa: E402
import routeindex  # noqa: E402
import routerepeaters  # noqa: E402

SPACING = routeindex.SHIELD_SPACING
LIMIT = .8                  # two axes' product: below it another road or carriageway
AT_LIMIT = (math.nextafter(LIMIT, 0.), LIMIT, math.nextafter(LIMIT, 1.))


def old_unique(objects, separation=SPACING):
    """routeindex.unique before #2410, unchanged."""
    buckets=defaultdict(list)
    out=[]
    extra=lambda o:o.get('roadside') or o['ways'][0]
    order=lambda o:(not extra(o).get('mapped',False),o['id'])
    for obj in sorted({o['id']:o for o in objects}.values(),key=order):
        d=extra(obj)
        x,y=math.floor(obj['lon']/.02),math.floor(obj['lat']/.005)
        covered=set()
        dx = math.ceil(separation / (111320. * max(.2, dmath.cos(math.radians(obj['lat'])))) / .02)
        dy = math.ceil(separation / 111320. / .005)
        for bx in range(x-dx,x+dx+1):
            for by in range(y-dy,y+dy+1):
                for old in buckets[bx,by]:
                    od=extra(old)
                    if dnp.dot(d['axis'],od['axis'])<.8:
                        continue
                    scale=dmath.cos(math.radians((old['lat']+obj['lat'])/2))
                    distance=111320.*math.hypot((old['lon']-obj['lon'])*scale,old['lat']-obj['lat'])
                    if distance<separation:
                        covered.update(highwayroutes.identity(r)[:3] for r in od['routes'])
        routes=[r for r in d['routes'] if highwayroutes.identity(r)[:3] not in covered]
        if routes:
            obj=dict(obj)
            if 'roadside' in obj: obj['roadside']=dict(d,routes=routes)
            else: obj['ways']=[dict(d,routes=routes)]
            out.append(obj); buckets[x,y].append(obj)
    return sorted(out,key=lambda o:o['id'])


def old_keys(obj):
    return {highwayroutes.identity(r) for r in obj.get('roadside', {}).get('routes', ())}


def old_distance(a, b):
    scale = dmath.cos(math.radians((a['lat']+b['lat'])/2))
    return 111320.*math.hypot((a['lon']-b['lon'])*scale, a['lat']-b['lat'])


def old_thin(objects, bounds, separation):
    """routerepeaters.thin before #2410, but for the separation as an argument and the states, which stayed Python."""
    x0, y0, x1, y1 = bounds
    out = []
    keyed = [(o, old_keys(o)) for o in objects]
    for obj, routes in keyed:
        if not (x0 <= obj['lon'] < x1 and y0 <= obj['lat'] < y1):
            continue
        if any(other['id'] < obj['id'] and routes & other_routes and old_distance(obj, other) < separation
               for other, other_routes in keyed):
            continue
        out.append(obj)
    return out


def old_without_existing(result, existing, separation):
    """The end of routerepeaters.Source.query before #2410 (streamedroutes' was the same test, written out)."""
    shields = [(o, old_keys(o)) for o in existing if o.get('roadside', {}).get('type') == 'shield']
    return [o for o in result if not any(old_keys(o) & k and old_distance(o, old) < separation for old, k in shields)]


def new_thin(objects, bounds, separation):
    with mock.patch.object(routerepeaters, "SEPARATION_M", separation), \
            mock.patch.object(routerepeaters.signstates, "states", side_effect=lambda lat, lon: np.ones(len(lat), bool)):
        return routerepeaters.thin(objects, bounds)


def new_without_existing(result, existing, separation):
    with mock.patch.object(routerepeaters, "SEPARATION_M", separation):
        return routerepeaters.without_existing(result, existing)


def unit(angle):
    return [dmath.cos(angle), dmath.sin(angle)]


def limit_axes(rng):
    """Two axes whose product, each step rounded, is 0.8 or one of the floats beside it."""
    want = rng.choice(AT_LIMIT)
    while True:
        angle = rng.uniform(-math.pi, math.pi)
        a, b = unit(angle), unit(angle + rng.choice((-1, 1)) * dmath.acos(LIMIT))
        for _ in range(24):
            got = a[0] * b[0] + a[1] * b[1]
            if got == want:
                return a, b
            i = rng.randrange(2)
            b[i] = math.nextafter(b[i], math.copysign(math.inf, a[i] if got < want else -a[i]))


def fused(a, b):
    """The product as one fused multiply-add makes it (either term fused)."""
    x, y = Fraction(a[0]) * Fraction(b[0]), Fraction(a[1]) * Fraction(b[1])
    return float(x + Fraction(float(y))), float(Fraction(float(x)) + y)


def panel(rng):
    number = str(rng.choice((5, 10, 87, 95)))
    p = rng.choice((dict(network="US:I", number=number), dict(kind="interstate", number=number),
                    dict(kind="us", number=number), dict(kind="state", state="NY", number=number)))
    if rng.random() < .3:
        p["modifier"] = rng.choice(("", "Business", "Alternate"))
    if rng.random() < .6:
        p["direction"] = rng.choice(("", "north", "south"))
    return p


class Cases:
    """Seeded stations, a few kilometres of road at a time: many share an id, a place, a panel or an axis."""

    def __init__(self, seed):
        self.rng = random.Random(seed)

    def town(self):
        r = self.rng
        self.lat = r.choice((0., 40.7, r.uniform(18., 72.), r.uniform(-85., 85.)))
        self.lon = r.choice((-74., r.uniform(-180., 180.)))
        a, b = limit_axes(r)
        self.axes = [a, b, [-a[0], -a[1]], unit(r.uniform(-math.pi, math.pi)), [1, 0], [0., 0.]]
        self.places = [self.place() for _ in range(6)]

    def place(self):
        r = self.rng
        lat, lon = self.lat + r.uniform(-.04, .04), self.lon + r.uniform(-.05, .05)
        if r.random() < .2:         # (on an edge of the kernel's cells)
            lat, lon = round(lat / .005) * .005, round(lon / .02) * .02
        return lon, lat

    def station(self, ways=False):
        r = self.rng
        lon, lat = r.choice(self.places) if r.random() < .4 else self.place()
        routes = [panel(r) for _ in range(r.choice((0, 1, 1, 1, 2, 3)))]
        side = dict(type="shield", axis=list(r.choice(self.axes)), routes=routes, tag=r.random())
        if r.random() < .3:
            side["mapped"] = r.random() < .8
        o = dict(id=r.choice((r.randrange(12), r.getrandbits(63))), lon=lon, lat=lat)
        o.update(ways=[side]) if ways else o.update(roadside=side)
        return o

    def stations(self, most=12, ways=0.):
        return [self.station(self.rng.random() < ways) for _ in range(self.rng.randrange(most + 1))]

    def separation(self, objects):
        """The server's, others, and the exact distance of two stations: not under itself, but under the next float."""
        r = self.rng
        if len(objects) > 1 and r.random() < .5:
            d = old_distance(*r.sample(objects, 2))
            return r.choice((d, math.nextafter(d, math.inf)))
        return r.choice((SPACING, SPACING, 0., 500., 9000.))


class RouteShieldsPortTest(unittest.TestCase):
    def test_axes_product_is_two_rounded_products_and_a_sum(self):
        """What the kernel writes out (a.0 * b.0 + a.1 * b.1) is dnp.dot's result, and never a fused one."""
        rng = random.Random(1)
        sides, told = set(), 0
        for _ in range(4000):
            a, b = limit_axes(rng)
            plain = a[0] * b[0] + a[1] * b[1]
            self.assertEqual(float(dnp.dot(a, b)).hex(), plain.hex())
            sides.add(plain)
            told += any((f < LIMIT) != (plain < LIMIT) for f in fused(a, b))
        self.assertEqual(sides, set(AT_LIMIT))
        self.assertGreater(told, 100, "axes on which a fused product would choose the other side")

    def test_axes_at_the_limit(self):
        rng = random.Random(2)
        kept = set()
        for i in range(4000):
            axes = limit_axes(rng)
            rows = [dict(id=j, lon=-74., lat=40.7, roadside=dict(type="shield", axis=axis,
                                                                routes=[dict(network="US:I", number="95")]))
                    for j, axis in enumerate(axes)]
            old = old_unique(rows)
            self.assertEqual(routeindex.unique(rows), old, (i, axes))
            kept.add(len(old))
        self.assertEqual(kept, {1, 2})

    def test_unique(self):
        cases = Cases(3)
        dropped = parted = 0
        for i in range(3000):
            cases.town()
            rows = cases.stations(ways=.3)
            separation = cases.separation(rows)
            before = copy.deepcopy(rows)
            old = old_unique(rows, separation)
            got = routeindex.unique(iter(rows), separation)
            self.assertEqual(got, old, (i, separation))
            self.assertEqual(rows, before, i)
            dropped += len(old) < len({o["id"] for o in rows})
            count = {o["id"]: len((o.get("roadside") or o["ways"][0])["routes"]) for o in rows}
            parted += any(len((o.get("roadside") or o["ways"][0])["routes"]) < count[o["id"]] for o in old)
        self.assertGreater(dropped, 500)
        self.assertGreater(parted, 100)

    def test_unique_wide_separation(self):
        """More cells than the kernel looks up one by one."""
        cases = Cases(4)
        for i in range(12):
            cases.town()
            rows = cases.stations(8)
            for o in rows:
                o["lon"] += cases.rng.choice((-1., 0., 1.))
            self.assertEqual(routeindex.unique(rows, 150000.), old_unique(rows, 150000.), i)

    def test_thin(self):
        cases = Cases(5)
        dropped = 0
        for i in range(3000):
            cases.town()
            rows = cases.stations()
            for o in rows:
                self.strip(cases.rng, o)
            separation = cases.separation(rows)
            (x0, y0), (x1, y1) = cases.place(), cases.place()
            if rows and cases.rng.random() < .4:        # (a station on the box's edge)
                x0, y1 = rows[0]["lon"], rows[-1]["lat"]
            bounds = min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)
            if cases.rng.random() < .5:
                bounds = bounds[0] - .1, bounds[1] - .1, bounds[2] + .1, bounds[3] + .1
            old = old_thin(rows, bounds, separation)
            self.same(new_thin(rows, bounds, separation), old, i)
            dropped += 0 < len(old) < len(rows)
        self.assertGreater(dropped, 500)

    def test_without_existing(self):
        cases = Cases(6)
        dropped = 0
        for i in range(3000):
            cases.town()
            rows, existing = cases.stations(), cases.stations(6)
            for o in rows + existing:
                self.strip(cases.rng, o)
            for o in existing:
                if "roadside" in o and cases.rng.random() < .2:
                    o["roadside"]["type"] = "exit"
            separation = cases.separation(rows + existing)
            old = old_without_existing(rows, existing, separation)
            self.same(new_without_existing(rows, existing, separation), old, i)
            dropped += len(old) < len(rows)
        self.assertGreater(dropped, 200)

    def test_empty(self):
        self.assertEqual(routeindex.unique([]), [])
        self.assertEqual(new_thin([], (-75., 40., -74., 41.), SPACING), [])
        self.assertEqual(new_without_existing([], [], SPACING), [])

    def test_panel_without_a_number(self):
        rows = [dict(id=1, lon=-74., lat=40.7, roadside=dict(type="shield", axis=[1., 0.], routes=[dict(kind="us")]))]
        for unique in (old_unique, routeindex.unique):
            with self.assertRaises(KeyError):
                unique(rows)

    @staticmethod
    def strip(rng, o):
        """Now and then a sign without its routes, or no roadside sign at all."""
        if rng.random() < .1:
            del o["roadside"]["routes"]
        elif rng.random() < .05:
            del o["roadside"]

    def same(self, got, want, case):
        """The same objects themselves, in the same order."""
        self.assertEqual([id(o) for o in got], [id(o) for o in want], case)


if __name__ == "__main__":
    unittest.main()
