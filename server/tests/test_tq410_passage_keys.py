"""tq410: a bus station's drive lanes must not change the road facts. On dev, busstations.find fills a process-global
set (PASSAGE_IDS) that roads.road_specs reads to widen and pave service roads, so every product made from the specs and
kept (in memory, on disk) depends on whether this process had found the station before. These tests run the real
busstations.find on hubs probed to give the fixture's lane alone, and ask that each product is the lane-unknown one,
for a fresh making and a cache hit, in both orders (find then make, make then find). They fail on dev and pass once
the station widening leaves the road facts (slice A)."""
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import busstations  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import roadz  # noqa: E402
from test_roads import FRAME, features  # noqa: E402


def _forget():
    """A process that has found no station yet (dev keeps them in busstations.PASSAGE_IDS; slice A deletes it)."""
    found = getattr(busstations, "PASSAGE_IDS", None)
    if found is not None:
        found.clear()


def _find(hub, roads_):
    """The real busstations.find on a 30 m bus-station square round `hub` (ENU m) and the roads
    [(id, cls, [(e, n), ...]), ...]: the sorted ids of the roads it takes as the station's drive lanes."""
    hx, hy = hub
    ring = [(hx - 15.0, hy - 15.0), (hx + 15.0, hy - 15.0), (hx + 15.0, hy + 15.0), (hx - 15.0, hy + 15.0),
            (hx - 15.0, hy - 15.0)]
    items = [dict(id="seed", layer="infrastructure", cls="bus_station", sub="", kind="polygon", name="Bus Station",
                  tags={}, xy=np.asarray(ring, np.float64))]
    items += [dict(id=rid, layer="roads", cls=cls, sub="road", kind="line", tags={}, name="",
                   xy=np.asarray(pts, np.float64)) for rid, cls, pts in roads_]
    return sorted(r["id"] for st in busstations.find(items) for r in st.passages)


BRIDGE = [("p0", "secondary", [(0.0, -200.0), (0.0, 200.0)]), ("lane", "service", [(-90.0, -42.0), (90.0, 42.0)])]
CROSS = [("street", "residential", [(-300.0, 20.0), (300.0, 20.0)]), ("lane", "service", [(0.0, -300.0), (0.0, 300.0)])]
TAPER = [("yard", "service", [(-200.0, 0.0), (0.0, 0.0)]), ("lane", "service", [(0.0, 0.0), (200.0, 0.0)])]


def _layer(fixture, **kw):
    return features([pts for _, _, pts in fixture], [cls for _, cls, _ in fixture], ids=[i for i, _, _ in fixture], **kw)


class _Found(unittest.TestCase):
    def setUp(self):
        _forget()
        self.addCleanup(_forget)

    def find(self, hub, fixture):
        self.assertEqual(_find(hub, fixture), ["lane"], "the real find takes the fixture's lane alone (else no test)")


class BridgeRangesTest(_Found):
    def setUp(self):
        super().setUp()
        self.old = (roadz.PROVIDER, os.environ.pop("BNGE_PLAN_RUN", None), revisit.CACHE_DIR)
        revisit.CACHE_DIR = None        # (the fork reads the lidar gaps always: no LIDAR_GAPS_ON switch, #118)
        roads._FACTS_MEM.clear()

    def tearDown(self):
        roadz.PROVIDER, run, revisit.CACHE_DIR = self.old
        if run is not None:
            os.environ["BNGE_PLAN_RUN"] = run
        roads._FACTS_MEM.clear()

    @staticmethod
    def ranges():
        f = _layer(BRIDGE, flags=[(0, "is_bridge", 0.48, 0.52)])
        f.__dict__["_bnge_cell"] = ("tq410", "roads", "{}")
        return [(round(a, 4), round(b, 4), k) for a, b, k in roads.level_ranges(f, 0)]

    def test_a_bridge_over_a_station_lane_spans_the_same_fresh_or_kept_in_both_orders(self):
        self.find((90.0, 42.0), BRIDGE)                         # find, then make (fresh) and a _FACTS_MEM hit
        got = [self.ranges(), self.ranges()]
        roads._FACTS_MEM.clear()
        _forget()
        got += [self.ranges()]                                  # make (fresh), then find and a _FACTS_MEM hit
        self.find((90.0, 42.0), BRIDGE)
        got += [self.ranges()]
        self.assertEqual(got, [[(0.4691, 0.5309, "bridge")]] * 4,
                         "the deck spans the lane-unknown 0.4691-0.5309: fresh/hit after find, fresh/hit before find")


class GradingPlansTest(_Found):
    """grading plans the cell's roads on road_specs; plancache keeps them under plans_format and the cell."""

    def setUp(self):
        super().setUp()
        import plancache
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        os.environ[plancache.RUN_ENV] = "tq410"
        self.addCleanup(os.environ.pop, plancache.RUN_ENV, None)

    def grader(self, cache):
        import grading
        import plancache
        from test_grading import FakeMD
        g = grading.Grader(FRAME, FakeMD(_layer(CROSS)), lambda la, lo: 10.0 + 0.0 * np.asarray(la))
        g.shared = plancache.for_grader(cache, g, None, None)
        return g

    @staticmethod
    def lane_halves(g):
        la, lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)
        g.apply(la, lo, np.zeros(50))
        keys = sorted({k for pl, idx in g.store.planners_of(np.asarray(la), np.asarray(lo))
                       for k in pl._keys(np.asarray(la)[idx], np.asarray(lo)[idx])})
        return sorted(round(p.road_half, 3) for k in keys for fid, p in g.store.planner_of_cell(k)._cell_plans(k)
                      if fid.split("#")[0] == "lane")

    def test_a_station_lane_is_graded_the_same_fresh_or_from_plancache_in_both_orders(self):
        a, b = os.path.join(self.root, "a"), os.path.join(self.root, "b")
        self.find((0.0, 300.0), CROSS)                          # find, then plan (fresh) and read plancache
        got = [self.lane_halves(self.grader(a)), self.lane_halves(self.grader(a))]
        _forget()
        got += [self.lane_halves(self.grader(b))]               # plan (fresh), then find and read plancache
        self.find((0.0, 300.0), CROSS)
        got += [self.lane_halves(self.grader(b))]
        self.assertEqual(got, [[2.0, 2.0]] * 4,
                         "the lane's road_half is the lane-unknown 2.0: fresh/cached after find, fresh/cached before")


class PaintListTest(_Found):
    """paintlist.road_segments: the lane's half width, fresh and from the disk cache, in both orders."""

    def setUp(self):
        super().setUp()
        import paintlist
        self.saved = revisit.CACHE_DIR
        paintlist.clear()
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def tearDown(self):
        import paintlist
        revisit.CACHE_DIR = self.saved
        paintlist.clear()

    @staticmethod
    def halves():
        import paintlist
        f = _layer(CROSS)
        f.__dict__["_bnge_cell"] = ("14/0/0", "roads", "{}")
        got = paintlist.road_segments(FRAME, -128.0, -128.0, 256.0, 64, 64, [f])
        hws, road = np.asarray(got[1]).ravel(), np.asarray(got[3]).ravel()
        lane = sorted(set(round(float(v), 3) for v in hws[road == 1]))
        return sorted(set(round(float(v), 3) for v in hws)), lane

    def disk_hit(self):
        import paintlist
        paintlist.clear()                                       # (the memory gone: the part comes from the disk)
        return self.halves()

    def test_a_station_lane_is_painted_the_same_fresh_or_from_disk_in_both_orders(self):
        import paintlist
        revisit.CACHE_DIR = os.path.join(self.root, "a")
        os.makedirs(revisit.CACHE_DIR)
        self.find((0.0, 300.0), CROSS)                          # find, then build (fresh) and a disk hit
        got = [self.halves(), self.disk_hit()]
        _forget()
        paintlist.clear()
        revisit.CACHE_DIR = os.path.join(self.root, "b")
        os.makedirs(revisit.CACHE_DIR)
        got += [self.halves()]                                  # build (fresh), then find and a disk hit
        self.find((0.0, 300.0), CROSS)
        got += [self.disk_hit()]
        self.assertEqual(got, [([0.55, 0.95], [0.55])] * 4,
                         "the lane is painted at its lane-unknown 0.55: fresh/disk after find, fresh/disk before")


class TaperMemoTest(_Found):
    """roads.road_tapers: two service roads end to end, the lane found by a real station, no taper before or after."""

    def test_a_station_lane_gets_no_taper_whether_its_layer_was_decoded_before_or_after_the_find(self):
        before = _layer(TAPER)
        early = roads.road_tapers(before)                       # (a layer decoded and tapered before the find)
        self.find((200.0, 0.0), TAPER)
        late = roads.road_tapers(_layer(TAPER))                 # (a layer decoded after it)
        again = roads.road_tapers(before)                       # (the early layer's memo, read after it)
        self.assertEqual([early, late, again], [[(), ()]] * 3, "two equal 4 m service roads: no taper, ever")


class SurfaceTest(_Found):
    """The station leaves the road's surface and spec as the map has them."""

    @staticmethod
    def lane(cls):
        return features([[(-30.0, 0.0), (5.0, 0.0)]], [cls], surfaces=[(0, "paving_stones", 0, 1)], ids=["lane"])

    def found(self, cls):
        self.find((0.0, 0.0), [("lane", cls, [(-30.0, 0.0), (5.0, 0.0)])])

    @staticmethod
    def spec(f):
        s = roads.road_specs(f)[0]
        return (s.width, s.kind, s.surf)

    def test_a_found_lane_keeps_its_mapped_surface_scalar(self):
        f = self.lane("service")
        self.assertEqual(roads._map_surface_value(f, 0), "paving_stones")
        self.found("service")
        self.assertEqual(roads._map_surface_value(f, 0), "paving_stones", "the scalar surface after a real find")

    def test_a_found_service_lane_keeps_its_spec(self):
        before = self.spec(self.lane("service"))
        self.assertEqual(before, (4.0, "cobble", "paving_stones"))
        self.found("service")
        self.assertEqual(self.spec(self.lane("service")), before, "the service lane's spec after a real find")

    def test_pin_living_street_and_unclassified_specs_unchanged_by_a_find(self):
        # PIN, not proof: these classes already keep their cobble on dev; the test holds that they still do.
        for cls in ("living_street", "unclassified"):
            with self.subTest(cls=cls):
                _forget()
                before = self.spec(self.lane(cls))
                self.found(cls)
                self.assertEqual(self.spec(self.lane(cls)), before)


if __name__ == "__main__":
    unittest.main()
