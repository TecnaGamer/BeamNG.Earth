"""tq490 (tq456 slice C, C2b-1: the layer memos the rules / specs / lane flow read): failing-first tests. Each FAILS on
the C2a base 229428e69 and passes with C2b-1: a memo whose making read a short / stand-in / faulted input keeps no
shared entry (the next reader gets the short value with its fault, the input not read again; a clean reader of a fresh
layer makes and keeps it as dev did); home_copy faults where its neighbour read raised or handed it a stand-in / stale
copy."""
import os
import sys
from types import SimpleNamespace
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import fast  # noqa: E402
import mapdata  # noqa: E402
import revisit  # noqa: E402
import roadlanes  # noqa: E402
import railtags  # noqa: E402
import roads  # noqa: E402
from test_admit import Base  # noqa: E402
from test_c2a import counting, faulting, in_thread, layer  # noqa: E402
from test_roads import features  # noqa: E402


def wide_trunk():
    """One two-way trunk with a 30.5 m mapped width (a right-of-way: width_rejected takes it out, #901)."""
    return features([[(0.0, 0.0), (200.0, 0.0)]], ["trunk"], widths=[(0, 30.5)])


def ramp():
    """A one-way motorway link with four mapped lanes (lane_flow counts it; the ramp lane rule asks its widths)."""
    f = features([[(0.0, 0.0), (200.0, 0.0)], [(0.0, 50.0), (200.0, 50.0)]], ["motorway", "trunk"])
    f.attrs["osm_lanes"] = np.array(["4", "2"])
    return f


class Gate(Base):
    """read(fresh) made with patch (a roads attribute) faulting: no shared entry (shared(st) None); a second reader
    in another thread gets the short value with its fault, patch not called again; a fresh layer read clean keeps
    its shared entry (as dev) and is saveable."""

    def check(self, fresh, read, patch, shared, mod=roads):
        lay = fresh()
        st = lay.__dict__
        with mock.patch.object(mod, patch, faulting(getattr(mod, patch))):
            with revisit.scope() as b1:
                first = read(lay)
        self.assertGreater(b1.n, 0, "the fixture: the making faulted")
        self.assertIsNone(shared(st), "a memo made on a short input kept shared")
        calls = []
        with mock.patch.object(mod, patch, counting(getattr(mod, patch), calls)):
            second, b2 = in_thread(lambda: read(lay))
        self.assertEqual(calls, [], "the second reader made it again (not the kept short value replayed)")
        self.assertFalse(revisit.saveable(b2), "the second reader of a short memo read it complete")
        lay2 = fresh()
        with revisit.scope() as b3:
            clean = read(lay2)
        self.assertTrue(revisit.saveable(b3), "a clean reader faulted")
        self.assertIsNotNone(shared(lay2.__dict__), "a clean making kept no shared entry")
        return first, second, clean


class PartKeys(Gate):
    def test_part_keys(self):
        """S376/377 part_keys: _part_keys_new's raw ranges read short."""
        first, second, clean = self.check(layer, lambda f: roads.part_keys(f, 0, "bridge"), "raw_level_ranges",
                                          lambda st: (st.get("_part_keys") or {}).get((0, "bridge")))
        self.assertEqual(first, second)
        self.assertEqual(first, clean)


class Widths(Gate):
    def test_width_rejected(self):
        """S411/412 width_rejected: its lane evidence read short."""
        first, second, clean = self.check(wide_trunk, roads.width_rejected, "_lane_evidence",
                                          lambda st: st.get("_width_rejected"))
        self.assertTrue(bool(clean[0][0]), "the fixture: the 30.5 m right-of-way rejected")
        self.assertTrue(np.array_equal(first[0], clean[0]) and np.array_equal(second[0], clean[0]))

    def test_width_table(self):
        """S413 width_table: width_rejected read short (a short rejection never makes the shared table)."""
        self.check(wide_trunk, roads.width_table, "width_rejected", lambda st: st.get("_width_table"))

    def test_width_table_clean_bytes(self):
        """The clean table, byte for byte, as dev's width_table made it."""
        f, g = wide_trunk(), wide_trunk()
        got = roads.width_table(f)
        wt = g.rules.get("width")
        keep = ~roads.width_rejected(g)[0]
        for col in ("feature", "value", "start", "end"):
            self.assertEqual(np.asarray(getattr(got, col)).tobytes(), np.asarray(getattr(wt, col))[keep].tobytes())
        self.assertIs(f.__dict__["_width_table"], got)


class LaneFlow(Gate):
    def test_lane_flow_rows(self):
        """S399 _lane_flow_rows: a class default read short."""
        self.check(ramp, roads._lane_flow_rows, "_lane_flow_default", lambda st: st.get("_lane_flow_rows"))

    def test_lane_flow_rows_clean_bytes(self):
        """The clean rows, byte for byte, as dev's direct earthfast call made them."""
        f, g = ramp(), ramp()
        got = roads._lane_flow_rows(f)
        a = g.attrs
        old = fast._ef.lane_flow_rows(
            np.ascontiguousarray(g.part_off, np.int64), np.ascontiguousarray(g.ring_off, np.int64),
            np.ascontiguousarray(g.coord_off, np.int64), np.ascontiguousarray(g.lonlat, np.float64).reshape(-1, 2),
            a.get("class"), a.get("subtype"), list(roadlanes.generated_counts(g)), g.rules.get("oneway"),
            np.ascontiguousarray(roadlanes.links(g), bool),
            {c: roads._lane_flow_default(c) for c in roads.LANE_FLOW_CLASSES}, bool(roads.RAMP_LANE_RULE),
            lambda: (roads.width_table(g), roads._osm_widths(g, None, None)),
            [a.get("osm_" + k) for k in roads._TURN_LANES], a.get(railtags.LANE_PARTS))
        for x, y in zip(got, old):
            self.assertEqual(np.asarray(x).tobytes(), np.asarray(y).tobytes())
        self.assertIs(f.__dict__["_lane_flow_rows"], got)

    def test_lane_flow_local_none_counted(self):
        """S400 _lane_flow_local (no counted road): the counted test read short."""
        self.check(wide_trunk, roads._lane_flow_local, "_lane_flow_counted", lambda st: st.get("_lane_flow"))

    def test_lane_flow_local_solved(self):
        """S401 _lane_flow_local (the solve): a layer's rows read short (a later call never returns it clean into
        the facts memo)."""
        with mock.patch.object(roads, "_lane_flow_counted", lambda f: np.ones(len(f), bool)):
            first, second, clean = self.check(ramp, roads._lane_flow_local, "_lane_flow_rows",
                                              lambda st: st.get("_lane_flow"))
        self.assertEqual(first, clean)


class SpecInputs(Gate):
    def test_spec_inputs(self):
        """S418 _spec_inputs: the OSM widths read short."""
        self.check(wide_trunk, roads._spec_inputs, "_osm_widths", lambda st: st.get("_spec_inputs"))


class HomeCopy(Base):
    """S413 hole: home_copy's neighbour read raising, or handing it a stand-in / stale home copy, faults."""
    HOME = "home-cell"

    def far(self, hook):
        f = wide_trunk()
        f.__dict__.update(_bnge_cell=("own-cell", "roads", "{}"), _bnge_neighbours=hook)
        return f

    def other(self, f, **extra):
        o = wide_trunk()
        o.__dict__.update(_bnge_cell=(self.HOME, "roads", "{}"), **extra)
        return o

    def call(self, f):
        with mock.patch.object(roads, "_home_cells", lambda feats: [self.HOME] * len(feats)):
            with revisit.scope() as b:
                got = roads.home_copy(f, 0)
        return got, b

    def test_raises(self):
        def hook():
            raise OSError("neighbours not at hand")
        got, b = self.call(self.far(hook))
        self.assertIsNone(got)
        self.assertGreater(b.n, 0, "a neighbour read that raised gave no fault")

    def test_standin(self):
        box = {}
        f = self.far(lambda: [box["o"]])
        box["o"] = o = self.other(f, _bnge_fallback=0.0)
        got, b = self.call(f)
        self.assertEqual(got, (o, 0), "the copy handed back as dev")
        self.assertGreater(b.n, 0, "a stand-in home copy gave no fault")

    def test_stale(self):
        box = {}
        f = self.far(lambda: [box["o"]])
        box["o"] = o = self.other(f)
        with mock.patch.object(mapdata, "_layer_stale", lambda lay: lay is o):
            got, b = self.call(f)
        self.assertEqual(got, (o, 0))
        self.assertGreater(b.n, 0, "a stale home copy gave no fault")

    def test_clean(self):
        box = {}
        f = self.far(lambda: [box["o"]])
        box["o"] = o = self.other(f)
        got, b = self.call(f)
        self.assertEqual(got, (o, 0))
        self.assertTrue(revisit.saveable(b), "a clean home copy faulted")

    def test_width_rejected_standin_home(self):
        """width_rejected reading a stand-in home copy keeps no shared entry."""
        box = {}
        f = self.far(lambda: [box["o"]])
        box["o"] = self.other(f, _bnge_fallback=0.0)
        with mock.patch.object(roads, "_home_cells", lambda feats: [self.HOME] * len(feats)):
            with revisit.scope() as b:
                roads.width_rejected(f)
        self.assertGreater(b.n, 0)
        self.assertNotIn("_width_rejected", f.__dict__)


class GroupB(Gate):
    """The layer memos the road specs / tapers / shifts / ground read (r4 row 4a, group B)."""

    def test_lane_overrides(self):
        """S388 _lane_overrides: the layer's lane flow rows read short."""
        self.check(ramp, roads._lane_overrides, "_lane_flow_rows", lambda st: st.get("_lane_overrides"))

    def test_ramp_junction(self):
        """S387 _ramp_junction: the spec inputs read short."""
        self.check(ramp, roads._ramp_junction, "_spec_inputs", lambda st: st.get("_ramp_junction"))

    def test_ramp_junction_wrong_length(self):
        """S387: a kept value of another length (a layer grown in place) made again, as dev."""
        f = ramp()
        f.__dict__["_ramp_junction"] = np.zeros(5, bool)
        got = roads._ramp_junction(f)
        self.assertEqual(len(got), len(f))
        self.assertIs(f.__dict__["_ramp_junction"], got)

    def test_regional_unpaved(self):
        """S386 regional_unpaved: a layer's regional rows read short."""
        self.check(ramp, roads.regional_unpaved, "_regional_rows", lambda st: st.get("_regional_unpaved"))

    def test_road_tapers(self):
        """S393/394 road_tapers: the road specs read short."""
        k = roads._street_spec_key(None, None, False)
        self.check(ramp, roads.road_tapers, "road_specs", lambda st: (st.get("_road_tapers") or {}).get(k))

    def test_deck_tapers(self):
        """S396 deck_tapers: the road specs read short."""
        self.check(ramp, roads.deck_tapers, "road_specs", lambda st: st.get("_deck_tapers"))

    def test_lane_shifts(self):
        """S402/403 lane_shifts: the bridge specs read short."""
        k = roads._street_spec_key(None, None, False)
        self.check(ramp, roads.lane_shifts, "bridge_specs", lambda st: (st.get("_lane_shifts") or {}).get(k))

    def test_unplaced_ground(self):
        """S433/434 + S520/521 _unplaced_ground (BridgeProfiles._cell_entries and roadshape's one helper): the
        ground parts read inside the making, short."""
        self.check(layer, lambda f: roads.unplaced_ground(f, 0), "ground_parts",
                   lambda st: (st.get("_unplaced_ground") or {}).get(0))

    def test_roadsys_rails_xy(self):
        """S534/535 roadsys._rails_in: the ceiling rails read short."""
        import roadsys
        frame = SimpleNamespace(lat0=1.0, lon0=2.0, geodetic_to_enu=lambda lat, lon, h: (lon * 1e3, lat * 1e3, h))
        rail = [np.array([[2.0, 1.0], [2.001, 1.001]])]
        fk = roadsys._frame_key(frame)
        with mock.patch.object(roadsys, "_ceil_rails", lambda f: rail):
            first, second, clean = self.check(ramp, lambda f: roadsys._rails_in(f, frame), "_ceil_rails",
                                              lambda st: (st.get("_roadsys_rails_xy") or {}).get(fk), mod=roadsys)
        self.assertEqual(len(clean), 1)
        self.assertTrue(np.array_equal(first[0], clean[0]))


class LevelLists(Base):
    """P2 (Opus ruling): _level_lists, home_copy's batch twin, faults the same way."""
    HOME = HomeCopy.HOME
    far = HomeCopy.far
    other = HomeCopy.other

    def lists(self, f):
        with mock.patch.object(roads, "_home_cells", lambda feats: [self.HOME] * len(feats)), \
                mock.patch.object(roads, "MAPPED_RANGES", lambda: False), mock.patch.object(roads, "HOME_RANGES_ON", True):
            with revisit.scope() as b:
                got = roads._level_lists(f, [0])
        return got, b

    def test_ll_raises(self):
        def hook():
            raise OSError("neighbours not at hand")
        got, b = self.lists(self.far(hook))
        self.assertIn(0, got)
        self.assertGreater(b.n, 0, "a neighbour read that raised gave no fault")

    def test_ll_standin(self):
        box = {}
        f = self.far(lambda: [box["o"]])
        box["o"] = self.other(f, _bnge_fallback=0.0)
        got, b = self.lists(f)
        self.assertIn(0, got)
        self.assertGreater(b.n, 0, "a stand-in home copy gave no fault")

    def test_ll_stale(self):
        box = {}
        f = self.far(lambda: [box["o"]])
        box["o"] = o = self.other(f)
        with mock.patch.object(mapdata, "_layer_stale", lambda lay: lay is o):
            got, b = self.lists(f)
        self.assertGreater(b.n, 0, "a stale home copy gave no fault")

    def test_ll_clean(self):
        box = {}
        f = self.far(lambda: [box["o"]])
        box["o"] = self.other(f)
        got, b = self.lists(f)
        self.assertTrue(revisit.saveable(b), "a clean home copy faulted")

    def test_ll_bridge_specs_not_kept(self):
        """a bridge_specs-like cell memo made from a stand-in home copy is not kept clean."""
        box = {}
        f = self.far(lambda: [box["o"]])
        box["o"] = self.other(f, _bnge_fallback=0.0)
        with mock.patch.object(roads, "_home_cells", lambda feats: [self.HOME] * len(feats)), \
                mock.patch.object(roads, "MAPPED_RANGES", lambda: False), mock.patch.object(roads, "HOME_RANGES_ON", True):
            with revisit.scope() as b:
                roads._cell_memo(f, "_bridge_specs_t", lambda: list(roads._level_lists(f, [0])))
        self.assertGreater(b.n, 0)
        self.assertNotIn("_bridge_specs_t", f.__dict__, "made on a stand-in home copy, kept clean")


class RailsCap(Base):
    """D2 (Opus ruling): the short entries of _roadsys_rails_xy capped at 8 like the clean memo."""

    def test_short_entries_capped(self):
        import roadsys
        import geodesy
        f = ramp()
        f.__dict__["_lidar_rule"] = True
        rail = [np.array([[2.0, 1.0], [2.001, 1.001]])]

        def ceil(feats):
            revisit.fault(lidar=True)
            return rail
        frames = [geodesy.EnuFrame(1.0 + k * 0.01, 2.0) for k in range(20)]
        with mock.patch.object(roadsys, "_ceil_rails", ceil):
            for fr in frames:
                with revisit.scope():
                    roadsys._rails_in(f, fr)
            fa = f.__dict__.get("_faulty") or {}
            keys = [k for k in fa if type(k) is tuple and k[0] == "_roadsys_rails_xy"]
            self.assertLessEqual(len(keys), 9, "short rails entries unbounded: %d" % len(keys))
            self.assertIn(("_roadsys_rails_xy", roadsys._frame_key(frames[-1])), fa)
            with revisit.scope():
                a = roadsys._rails_in(f, frames[-1])
                b = roadsys._rails_in(f, frames[-1])
            self.assertIs(a, b)
        self.assertFalse(f.__dict__.get("_roadsys_rails_xy"))

    def _concurrent(self, lidar):
        import threading
        import roadsys
        import geodesy
        f = ramp()
        if lidar:
            f.__dict__["_lidar_rule"] = True
        rail = [np.array([[2.0, 1.0], [2.001, 1.001]])]
        bar = threading.Barrier(4, timeout=20)
        paused = threading.Event()

        def ceil(feats):
            if paused.is_set():
                bar.wait()
            if lidar:
                revisit.fault(lidar=True)
            return rail
        seed = [geodesy.EnuFrame(1.0 + k * 0.01, 2.0) for k in range(8)]
        new = [geodesy.EnuFrame(5.0 + k * 0.01, 2.0) for k in range(4)]
        with mock.patch.object(roadsys, "_ceil_rails", ceil):
            for fr in seed:
                with revisit.scope():
                    roadsys._rails_in(f, fr)
            paused.set()

            def run(fr):
                with revisit.scope():
                    roadsys._rails_in(f, fr)
            ts = [threading.Thread(target=run, args=(fr,)) for fr in new]
            for t in ts:
                t.start()
            for t in ts:
                t.join(30)
        fa = f.__dict__.get("_faulty") or {}
        short = [k for k in fa if type(k) is tuple and k[0] == "_roadsys_rails_xy"]
        return len(f.__dict__.get("_roadsys_rails_xy") or {}), len(short)

    def test_concurrent_misses_capped_clean(self):
        clean, short = self._concurrent(False)
        self.assertLessEqual(clean, 9, "clean rails entries after 4 concurrent misses: %d" % clean)
        self.assertEqual(short, 0)

    def test_concurrent_misses_capped_short(self):
        clean, short = self._concurrent(True)
        self.assertLessEqual(short, 9, "short rails entries after 4 concurrent misses: %d" % short)
        self.assertEqual(clean, 0)

    def test_sequential_cap_exact(self):
        """clean frames: 8 kept; the 9th (a true miss with 8 held) clears them first, so 1 then 2."""
        import roadsys
        import geodesy
        f = ramp()
        rail = [np.array([[2.0, 1.0], [2.001, 1.001]])]
        counts = []
        with mock.patch.object(roadsys, "_ceil_rails", lambda feats: rail):
            for k in range(10):
                with revisit.scope():
                    roadsys._rails_in(f, geodesy.EnuFrame(1.0 + k * 0.01, 2.0))
                counts.append(len(f.__dict__["_roadsys_rails_xy"]))
        self.assertEqual(counts, [1, 2, 3, 4, 5, 6, 7, 8, 1, 2])

    def test_hit_made_after_a_concurrent_trim_keeps_the_cap(self):
        """tq491: a call that saw a hit, its entry dropped by another thread's trim before the make, inserts it with
        the others (here 9 more arrived meanwhile): the post-insert trim runs for it too."""
        import roadsys
        import geodesy
        import roads
        f = ramp()
        rail = [np.array([[2.0, 1.0], [2.001, 1.001]])]
        frame = geodesy.EnuFrame(1.0, 2.0)
        fk = roadsys._frame_key(frame)
        f.__dict__["_roadsys_rails_xy"] = {fk: [], **{("o", i): [] for i in range(3)}}
        real = roads._layer_memo_keyed

        def racing(feats, name, key, make):
            memo = feats.__dict__["_roadsys_rails_xy"]
            memo.pop(fk, None)                       # (the other thread's trim)
            for i in range(10):
                memo[("n", i)] = []                  # (and its own inserts)
            return real(feats, name, key, make)
        with mock.patch.object(roadsys, "_ceil_rails", lambda feats: rail), \
                mock.patch.object(roads, "_layer_memo_keyed", racing):
            with revisit.scope():
                roadsys._rails_in(f, frame)
        self.assertLessEqual(len(f.__dict__["_roadsys_rails_xy"]), 9)
        self.assertIn(fk, f.__dict__["_roadsys_rails_xy"])

    def test_short_hit_keeps_clean_memo(self):
        import roadsys
        f = ramp()
        clean = {("x", 1): [1]}
        for i in range(9):
            clean[("c", i)] = []
        f.__dict__["_roadsys_rails_xy"] = clean
        frame = SimpleNamespace(lat0=1.0, lon0=2.0, geodetic_to_enu=lambda lat, lon, h: (lon, lat, h))
        fk = roadsys._frame_key(frame)
        f.__dict__["_faulty"] = {("_roadsys_rails_xy", fk): ([], "lidar-rule")}
        roadsys._rails_in(f, frame)
        self.assertEqual(len(f.__dict__["_roadsys_rails_xy"]), 10)


if __name__ == "__main__":
    import unittest
    unittest.main()
