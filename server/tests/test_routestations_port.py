"""The route shields' stations (routestations.rs, PR #2411) against the Python they replaced: chains of ways between
junctions for the downloaded index, and streamed lines; the same signs, ids and coordinates to the last bit."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import routeindex  # noqa: E402
import streamedroutes  # noqa: E402
import test_merge_signs  # noqa: E402
from highwaysigns_reference import old  # noqa: E402
from portcompare import answer, bits  # noqa: E402

LAT, LON = 38.5, -98.5          # Kansas


def network(rng):
    """Streets on a grid that share nodes: chains over several ways, loops, divergences, repeated nodes, one-way roads."""
    n = int(rng.integers(3, 7))
    coords = {1 + i * n + j: (LON + i * float(rng.choice((.0016, .003, .02))) + rng.uniform(0., 1e-4), LAT + j * .004 + rng.uniform(0., 1e-4))
              for i in range(n) for j in range(n)}
    ways, wid = [], 10
    for k in range(n):
        for refs in ([1 + i * n + k for i in range(n)], [1 + k * n + j for j in range(n)]):
            cut = int(rng.integers(1, n))
            for part in (refs[:cut + 1], refs[cut:]):
                wid += 1
                if len(part) < 2 or rng.random() < .25:
                    continue
                if rng.random() < .1:
                    part = part + part[:1]
                tags = dict(highway=str(rng.choice(('primary', 'motorway', 'secondary'))), ref=str(rng.choice(('US 56', 'US 56', 'I 70;US 40', 'K 4', ''))))
                tags.update([(), (('oneway', 'yes'),), (('oneway', '-1'),), (('bridge', 'yes'),), (('junction', 'roundabout'),)][int(rng.choice((0, 0, 0, 1, 2, 3, 4)))])
                ways.append((wid, part, tags))
    rng.shuffle(ways)
    relations = {w[0]: [dict(type='route', route='road', network='US:US', ref='56', role=str(rng.choice(('', 'forward', 'backward'))))]
                 for w in ways if rng.random() < .3}
    return ways, coords, relations


def long_way(n):
    """One way of n nodes a few metres apart, whose mean latitude shows how the sum was split."""
    coords = {i: (LON + i * 4e-5, LAT + ((i * 7919 + 19) % 10007) * 1e-7) for i in range(n)}
    ways = [(7, list(range(n)), dict(highway='primary', ref='US 56'))]
    for k in range(900, n, 900):            # streets across it: more stations
        coords[n + k] = (coords[k][0], LAT + .01)
        ways.append((n + k, [k, n + k], dict(highway='residential')))
    return ways, coords, {}


class Members:
    ready = True

    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def query(self, ids):
        self.asked.append(list(ids))
        return {i: self.rows[i] for i in self.asked[-1] if i in self.rows}


class RouteStationsPortTest(unittest.TestCase):
    def same(self, ways, coords, relations, case):
        want = answer(old('routeindex').index_records, ways, coords, relations)
        self.assertEqual(answer(routeindex.index_records, ways, coords, relations), want, case)
        self.assertEqual(want[0], 'list', case)
        return len(want[1])

    def test_networks(self):
        rng, stations = np.random.default_rng(2411), 0
        for case in range(300):
            stations += self.same(*network(rng), case)
        self.assertGreater(stations, 300)

    def test_paths_longer_than_8192_points(self):
        for n in (8192, 8193, 9000, 20000):
            self.assertGreater(self.same(*long_way(n), n), 2)

    def test_lengths_at_the_limits(self):
        for metres in (4., 5., 144.99, 145., 145.01, 190., 2544., 2545., 2546.):
            coords = {1: (LON, LAT), 2: (LON, LAT + metres / 111320.)}
            self.same([(1, [1, 2], dict(highway='primary', ref='US 56'))], coords, {}, metres)

    def test_streamed_lines(self):
        rng, stations = np.random.default_rng(24111), 0
        for case in range(300):
            n = int(rng.integers(3, 8))
            hub = [(float(x), float(y)) for x, y in rng.integers(-2, 3, (3, 2)) * 200.]
            lines = [[hub[int(rng.integers(0, 3))], *map(tuple, rng.uniform(-400., 400., (int(rng.integers(0, 4)), 2)).tolist()),
                      hub[int(rng.integers(0, 3))]] for _ in range(n)]
            feats = test_merge_signs.features(lines, ['primary'] * n, ids=[f'f{i}' for i in range(n)])
            feats.attrs['src_record'] = np.array([f'w{100 + i % 5}@1' for i in range(n)])
            test_merge_signs.relocate(feats, LAT, LON)
            rows = [(feats, int(i)) for i in rng.permutation(n)] + [(feats, 0)]
            table = {k: [dict(type='route', route='road', network='US:US', ref=str(50 + int(k) % 5))] for k in (100, 101, 102, 103)}
            table.update({str(k): v for k, v in table.items()})
            was, now = Members(table), Members(table)
            want = answer(old('streamedroutes').stations, rows, was)
            self.assertEqual(answer(streamedroutes.stations, rows, now), want, case)
            self.assertEqual(want[0], 'list', case)
            self.assertEqual(now.asked, was.asked, case)
            stations += len(want[1])
        self.assertGreater(stations, 100)

    def test_empty(self):
        self.assertEqual(self.same([], {}, {}, 'nothing'), 0)
        self.assertEqual(answer(streamedroutes.stations, [], Members({})), bits([]))

    def test_a_changed_value_is_noticed(self):
        ways, coords, relations = long_way(200)
        want = bits(old('routeindex').index_records(ways, coords, relations))
        self.assertEqual(bits(routeindex.index_records(ways, coords, relations)), want)
        coords[3] = (coords[3][0], coords[3][1] + 1e-9)
        self.assertNotEqual(bits(routeindex.index_records(ways, coords, relations)), want)


if __name__ == '__main__':
    unittest.main()
