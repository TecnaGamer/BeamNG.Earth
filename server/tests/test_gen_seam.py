"""tq503 (handoffs/tq503/plan-r1.md, "Rule G"): the stand-in / re-decode seam of the roads layer.
HeldStandIn (R1): a neighbours hook faults its reader whenever a cell it was asked for is a stand-in, fresh or held by
weak reference; a neighbour read that raised faults the making that went on without it.
Generation (R2, R3, D): a roads layer's join generation (rails, lanes, drive) is part of its identity in memory and in a
decode under way; a decode is made for its reader's generation, and one whose generation is not the live one when it
ends is a stand-in and is not kept. The assertions read behaviour (the lane data a reader gets, its cell id's
generation, its faults, the decodes), not the new attributes, so they fail on cef540ea3 for the behaviour."""
from concurrent.futures import wait
import json
from pathlib import Path
import random
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cip
import drivefeat
import drivetags
try:
    import gradesep
except ImportError:                 # (the fork's curve solve retired gradesep; its span tests skip below)
    gradesep = None
import neighbours  # noqa: E402      (the fork's neighbours_hook and keys, moved out of gradesep)
import lanesections
import mapcells
import mapdata
import mapgeom
import netfetch
import railtags
import revisit
import roadlayercache
import roads
from test_roads import LAT, LON, M_LON, features, rules

KEY = mapcells.cell_of(LAT, LON)
EAST = mapcells.CellKey(KEY.z, KEY.x + 1, KEY.y)
ROADS = ("roads",)


class Lay:
    """A neighbour's roads layer (the hook reads its __dict__ and holds it weakly)."""

    def __init__(self, **k):
        self.__dict__.update(k)


def faults(fn, *a):
    """(fn(*a), this thread's faults it added, its scope's)."""
    t0 = revisit.thread_faults()
    with revisit.scope() as b:
        got = fn(*a)
    return got, revisit.thread_faults() - t0, b.n


class HeldStandIn(unittest.TestCase):
    """T2, T3: a stand-in asked for through the hook faults the reader on every read, held or fresh; a raise does too."""

    def hook(self, east, others=None):
        mem = {}

        def cell(key, layers=(), kind="demand"):
            if key not in mem:
                mem[key] = east if key == EAST else (others() if others is not None else None)
            return SimpleNamespace(layers={"roads": mem[key]})
        md = SimpleNamespace(cell=cell)
        return neighbours.neighbours_hook(md, KEY), mem

    def test_parquet_stand_in_held(self):
        east = Lay(_bnge_fallback=1e18)     # (a stand-in that does not age out in the test: held, not read again)
        hook, mem = self.hook(east)
        i = hook.names.index(str(EAST))
        for n in range(3):
            got, here, scoped = faults(hook)
            self.assertIs(got[i], east, "the fixture: held by weak reference after the first read")
            self.assertEqual((here, scoped), (1, 1), f"read {n}: the reader of a stand-in is not kept")
        _got, here, scoped = faults(hook, {n for n in hook.names if n != str(EAST)})
        self.assertEqual((here, scoped), (0, 0), "a stand-in not asked for does not fault")
        _got, here, scoped = faults(hook, {str(EAST)})
        self.assertEqual((here, scoped), (1, 1))

    def test_clean_neighbours_no_fault(self):
        hook, _mem = self.hook(Lay(), others=Lay)
        for _ in range(2):
            self.assertEqual(faults(hook)[1:], (0, 0))

    @staticmethod
    def counted():
        """A layer with one counted road (a one-way motorway: lane_flow solves it) whose hook raises."""
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["motorway"], ids=["w1"])
        f.rules["oneway"] = rules([(0, 1)], "float")

        def boom(want=None):
            raise RuntimeError("neighbour read raised")
        boom.names = [str(k) for k in neighbours._neighbour_keys(KEY)]
        f.__dict__["_bnge_neighbours"] = boom
        f.__dict__["_bnge_cell"] = (str(KEY), "roads", "{}")
        return f

    def test_regional_and_local_flow_raise_fault(self):
        f = self.counted()
        self.assertTrue(roads._lane_flow_counted(f).any(), "the fixture: a counted road")
        for fn in (roads._regional_unpaved_made, roads._lane_flow_local_made):
            _got, here, scoped = faults(fn, f)
            self.assertEqual((here, scoped), (1, 1), f"{fn.__name__}: made without its neighbours is not kept")

    def test_home_flow_near_raise_faults(self):
        # (a road at home in the east cell: lane_flow_home asks the hook for that cell (near), which raises)
        edge = (KEY.bounds()[2] - LON) * M_LON
        f = features([[(edge + 60.0, 0.0), (edge - 200.0, 0.0)]], ["motorway"], ids=["w1"])
        f.rules["oneway"] = rules([(0, 1)], "float")
        g = self.counted()
        f.__dict__.update(_bnge_neighbours=g.__dict__["_bnge_neighbours"], _bnge_cell=g.__dict__["_bnge_cell"])
        self.assertEqual(roads._home_cells(f)[0], str(EAST), "the fixture: its home is the east cell")
        n = len(f)
        with mock.patch.object(roads, "_lane_flow_local", lambda feats: ([None] * n, [None] * n)):
            _got, here, scoped = faults(roads._lane_flow_home, f)
        self.assertEqual((here, scoped), (1, 1), "the home lookup made without the home cell is not kept")


class Tags:
    """A tag build the test flips (b): known() / version() name it; join() writes a column of the build it read first
    on the layer (gate: (entered, release) events it waits on once, inside the join), or fails as an unreachable shard
    (False, a fault) or raises (ret); flip: another build in use from just after this join."""

    def __init__(self, col, b, ret=None):
        self.col, self.b, self.ret, self.joins, self.asked, self.flip, self.gate = col, b, ret, 0, 0, None, None

    def known(self):
        return self.b

    def version(self):
        self.asked += 1
        return self.b

    def join(self, feats, key):
        self.joins += 1
        b = self.b
        if self.gate is not None:
            (entered, release), self.gate = self.gate, None
            entered.set()
            release.wait(5)
        if self.ret == "raise":
            raise RuntimeError("join raised")
        if self.ret is False:
            revisit.fault()
            return False
        feats.attrs[self.col] = np.full(len(feats), b, object)
        if self.flip is not None:
            self.b, self.flip = self.flip, None


def arrays(key, layer, kind):
    f = features([[(-300, 20), (300, 20)], [(-300, -40), (300, -40)]], ["residential", "standard_gauge"],
                 subtypes=["road", "rail"])
    a = f.to_arrays("")
    a["provenance"] = "{}"
    return a, True


def lanes(f):
    return list(f.attrs["l"])


def cidgen(f):
    """The lane build f's cell id names (its _bnge_cell's versions)."""
    return json.loads(f.__dict__["_bnge_cell"][2])["lanes"]


class Base(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(drivefeat, "identity", lambda md: ("dv", md.drive_tags.known())),
                  mock.patch.object(drivetags, "join", lambda t, feats, key: t.join(feats, key)),
                  mock.patch.object(roadlayercache, "ON", False)):
            p.start()
            self.addCleanup(p.stop)

    def md(self, rails="A", lanes="A", drive="A", ret=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        md = mapdata.MapData(tmp.name, fetcher=netfetch.Fetcher(offline=True))
        self.addCleanup(md.close)
        self.addCleanup(lambda: md.pool.shutdown(wait=True))
        md.rail_tags, md.lane_tags, md.drive_tags = Tags("r", rails), Tags("l", lanes, ret), Tags("d", drive)
        md._osm_join = lambda key, f, kind, osm: (f, True, False)
        md.layer_arrays = mock.Mock(side_effect=arrays)
        return md

    @staticmethod
    def roads(md):
        return md.cell(KEY, ROADS).layers["roads"]

    @staticmethod
    def stat(md, name):
        return md.cell_stats().get(name, 0)


class Redecode(Base):
    """tq493's: a roads layer in memory of other join builds than the run's is decoded again, never joined or copied."""

    def test_t12_flips_equal_a_fresh_decode(self):
        md = self.md(lanes=None, drive=None)
        old = self.roads(md)
        md.lane_tags.b = "B"
        mid = self.roads(md)
        md.drive_tags.b = "B"
        got_cd = md.cell(KEY, ROADS)
        got = got_cd.layers["roads"]
        fresh_cd = self.md(lanes="B", drive="B").cell(KEY, ROADS)
        fresh = fresh_cd.layers["roads"]
        self.assertIsNot(mid, old)
        self.assertIsNot(got, mid)
        self.assertEqual(got.__dict__["_bnge_cell"], fresh.__dict__["_bnge_cell"], "the cid of the builds now")
        self.assertEqual(set(got.__dict__), set(fresh.__dict__))
        self.assertEqual(got_cd.digest(), fresh_cd.digest())
        self.assertNotIn("l", old.attrs, "the published layer untouched")

    def test_no_stale_memo_and_joints_on_a_drive_flip(self):
        md = self.md()
        old = self.roads(md)
        plant = {k: object() for k in ("_road_specs", "_structure_w", "_faulty", "_parts_by_level",
                                       "_lane_section_joints")}
        plant["_bnge_short"] = [None]
        old.__dict__.update(plant)
        before, attrs = dict(old.__dict__), dict(old.attrs)
        md.drive_tags.b = "B"
        got = self.roads(md)
        self.assertIsNot(got, old)
        for k, v in plant.items():
            self.assertIsNot(got.__dict__.get(k), v, k)
        self.assertEqual({k: id(v) for k, v in old.__dict__.items()}, {k: id(v) for k, v in before.items()})
        self.assertEqual({k: id(v) for k, v in old.attrs.items()}, {k: id(v) for k, v in attrs.items()})
        self.assertNotEqual(got.__dict__["_bnge_cell"], old.__dict__["_bnge_cell"], "the cid covers drive")
        self.assertEqual(list(got.attrs["d"]), ["B", "B"])

    def test_join_failed_at_decode_not_joined_per_hit(self):
        md = self.md(ret=False)
        f = self.roads(md)
        self.assertIn("_bnge_fallback", f.__dict__, "the fixture: a stand-in")
        n = md.lane_tags.joins
        with revisit.scope() as b:
            for _ in range(3):
                self.assertIs(self.roads(md), f)
        self.assertEqual(md.lane_tags.joins, n, "no join on a memory hit")
        self.assertEqual(b.n, 3, "the stand-in taker's fault alone")

    def test_join_raised_not_retried_per_hit(self):
        # (tq503 r1 P1: a join that raised makes a stand-in, served faulted from memory until STAND_IN_S, not joined
        # per hit; JoinRaised: decoded again after it)
        md = self.md(ret="raise")
        f = self.roads(md)
        self.assertIn("_bnge_fallback", f.__dict__)
        n = md.lane_tags.joins
        with revisit.scope() as b:
            for _ in range(3):
                self.assertIs(self.roads(md), f)
        self.assertEqual(md.lane_tags.joins, n)
        self.assertEqual(b.n, 3)


class ShardOnce(Tags):
    """A lane build whose first join raises (an OSError writing its shard: railtags.py's open / os.replace) and whose
    next one tags the roads five lanes."""

    def join(self, feats, key):
        self.joins += 1
        if self.joins == 1:
            raise OSError(28, "No space left on device")
        feats.attrs[self.col] = np.full(len(feats), 5, object)


class JoinRaised(Base):
    """(tq503 r1 P1) A rail, lane or drive join that raised leaves no clean layer short of its tags in memory: the
    decode is its reader's stand-in (a fault where it is read, _bnge_fallback, not stored), so a later reader decodes
    again and gets the tags once the shard is there (dev's _joined retried it on the next memory hit)."""

    def first_then_recovered(self, md, tags, col, want):
        with revisit.scope() as b:
            f = self.roads(md)
        self.assertGreater(b.n, 0, "the read whose join raised is not kept")
        self.assertIn("_bnge_fallback", f.__dict__, "not kept clean in memory")
        self.assertNotIn(col, f.attrs)
        tags.ret = None             # (the shard is there again)
        with mock.patch.object(mapdata, "STAND_IN_S", 0.0):
            with revisit.scope() as b:
                g = self.roads(md)
            self.assertIsNot(g, f)
            self.assertEqual((b.n, "_bnge_fallback" in g.__dict__, list(g.attrs[col])), (0, False, want))
            with revisit.scope() as b:
                self.assertIs(self.roads(md), g, "then a clean memory hit")
            self.assertEqual(b.n, 0)

    def test_rails(self):
        md = self.md()
        md.rail_tags.ret = "raise"
        self.first_then_recovered(md, md.rail_tags, "r", ["A", "A"])

    def test_lanes(self):
        md = self.md(ret="raise")
        self.first_then_recovered(md, md.lane_tags, "l", ["A", "A"])

    def test_drive(self):
        md = self.md()
        md.drive_tags.ret = "raise"
        self.first_then_recovered(md, md.drive_tags, "d", ["A", "A"])

    def test_five_lanes_recovered_on_the_second_read(self):
        # (Codex's witness: the real MapData.cell() path; dev joined again on the memory hit and got the five lanes)
        md = self.md()
        md.lane_tags = ShardOnce("l", "A")
        self.first_then_recovered(md, md.lane_tags, "l", [5, 5])
        self.assertEqual(md.lane_tags.joins, 2)

    @unittest.skipIf(gradesep is None, "fork's curve solve retired gradesep")
    def test_spans_of_the_old_generation_missed(self):
        md = self.md()
        old = self.roads(md)
        mk = lambda f: (f.__dict__["_bnge_cell"], "gradesep", gradesep.MODE, gradesep.VERSION, gradesep.ON,
                        gradesep.TUNNELS, gradesep.racedig.ON)
        with roads._FACTS_LOCK:
            roads._FACTS_MEM[mk(old)] = ("A's spans", None)
        self.addCleanup(roads._FACTS_MEM.pop, mk(old), None)
        md.rail_tags.b = "B"
        got = self.roads(md)
        self.addCleanup(roads._FACTS_MEM.pop, mk(got), None)
        with mock.patch.object(gradesep, "_spans", lambda md_, key, f: "B's spans"):
            self.assertEqual(gradesep._spans_kept(md, KEY, got)[0], "B's spans")

    def test_stale_decoded_again_once(self):
        md = self.md()
        old = self.roads(md)
        md.lane_tags.b = "B"
        got = self.roads(md)
        self.assertIsNot(got, old)
        self.assertIs(self.roads(md), got, "decoded again once, not on every hit")
        self.assertEqual(md.layer_arrays.call_count, 2)
        self.assertIs(md._mem[(str(KEY), "roads")][0], got)

    def test_clean_path_unchanged(self):
        md = self.md()
        with mock.patch.object(neighbours, "neighbours_hook", wraps=neighbours.neighbours_hook) as nh:
            f = self.roads(md)
        jv = ("A", "A", ("dv", "A"))
        self.assertEqual(f.__dict__["_bnge_joins"], jv)
        nh.assert_called_once_with(md, KEY, jv)
        self.assertEqual(f.__dict__["_bnge_cell"], (str(KEY), "roads", json.dumps(md.versions(), sort_keys=True)))
        asked = [t.asked for t in (md.rail_tags, md.lane_tags, md.drive_tags)]
        for _ in range(3):
            self.assertIs(self.roads(md), f)
        self.assertEqual([t.asked for t in (md.rail_tags, md.lane_tags, md.drive_tags)], asked)
        self.assertEqual(md.layer_arrays.call_count, 1)


class LateRaise(Tags):
    """A lane build whose first join waits on its gate (entered, release) and then raises (an OSError writing its
    shard); every later one tags the roads five lanes."""

    def join(self, feats, key):
        self.joins += 1
        if self.joins == 1:
            entered, release = self.gate
            entered.set()
            release.wait(5)
            raise OSError(28, "No space left on device")
        feats.attrs[self.col] = np.full(len(feats), 5, object)


class LateStandIn(Base):
    """(tq503 verification r1 P2 B) A stand-in published late (a background decode whose lane join raised after a
    demand read published the clean layer) does not replace the clean layer of its generation in memory: its own
    reader gets it faulted, the next reader the clean one (dev returned five lanes)."""

    def test_late_background_stand_in_keeps_the_clean_layer(self):
        # (Codex's witness: background join paused, demand read publishes five lanes clean, background join raises)
        md = self.md()
        entered, release = threading.Event(), threading.Event()
        md.lane_tags = LateRaise("l", "A")
        md.lane_tags.gate = (entered, release)
        with revisit.scope() as bg:
            rbg = md._cell_submit(KEY, ROADS, "background")
        self.assertTrue(entered.wait(5))
        with revisit.scope() as b:
            clean = self.roads(md)
        self.assertEqual((lanes(clean), b.n, "_bnge_fallback" in clean.__dict__), ([5, 5], 0, False))
        release.set()
        with revisit.scope() as bg2:
            late = md._cell_collect(rbg).layers["roads"]
        self.assertIsNot(late, clean)
        self.assertEqual(("_bnge_fallback" in late.__dict__, "l" in late.attrs), (True, False), "the late stand-in")
        self.assertGreater(bg.n + bg2.n, 0, "its own reader is faulted")
        n = md.layer_arrays.call_count
        with revisit.scope() as b:
            got = self.roads(md)
        self.assertEqual((list(got.attrs.get("l", ())), b.n, "_bnge_fallback" in got.__dict__), ([5, 5], 0, False))
        self.assertIs(got, clean, "the clean layer kept in memory")
        self.assertEqual(md.layer_arrays.call_count, n, "a memory hit")

    def test_stand_in_of_another_generation_replaces(self):
        # (control: a clean layer of another join generation is replaced as before, rule G)
        md = self.md()
        k = (str(KEY), "roads")
        self.roads(md)
        a_entry = md._mem[k]
        md.lane_tags.b, md.lane_tags.ret = "B", "raise"
        with revisit.scope():
            fb = self.roads(md)
        b_entry = md._mem[k]
        self.assertTrue(b_entry[0] is fb and "_bnge_fallback" in fb.__dict__, "the fixture: B's stand-in kept")
        md._remember(k, a_entry)
        md._remember(k, b_entry)
        self.assertIs(md._mem[k][0], fb)


class HookGeneration(unittest.TestCase):
    """A neighbours hook that reads a neighbour of another join generation faults in the reader's thread."""
    A, B = ("A", "A", None), ("B", "A", None)

    def hook(self, east_joins, joins=None):
        md = SimpleNamespace(cell=lambda key, layers=(), kind="demand": SimpleNamespace(
            layers={"roads": Lay(_bnge_joins=east_joins if key == EAST else self.A)}))
        hook = neighbours.neighbours_hook(md, KEY, joins) if joins is not None else neighbours.neighbours_hook(md, KEY)
        return hook

    def test_mismatch_faults_on_each_call(self):
        hook = self.hook(self.B, self.A)
        self.assertEqual(faults(hook)[1:], (1, 1))
        self.assertEqual(faults(hook)[1:], (1, 1))

    def test_equal_unwanted_or_two_argument(self):
        self.assertEqual(faults(self.hook(self.A, self.A))[1:], (0, 0))
        hook = self.hook(self.B, self.A)
        self.assertEqual(faults(hook, {n for n in hook.names if n != str(EAST)})[1:], (0, 0))
        self.assertEqual(faults(self.hook(self.B))[1:], (0, 0))


class Generation(Base):
    """Rule G: a reader gets a roads layer only of its own join generation; a decode is made for its reader's."""

    def test_three_readers_one_decode(self):
        # T4
        md = self.md()
        old = self.roads(md)
        gate = threading.Event()

        def slow(key, layer, kind):
            gate.wait(5)
            return arrays(key, layer, kind)
        md.layer_arrays.side_effect = slow
        md.lane_tags.b = "B"
        l0, c0 = self.stat(md, "loads"), self.stat(md, "coalesced")
        with revisit.scope() as b:
            sts = [md._cell_submit(KEY, ROADS, "demand") for _ in range(3)]
            gate.set()
            got = [md._cell_collect(st).layers["roads"] for st in sts]
        self.assertEqual((self.stat(md, "loads") - l0, self.stat(md, "coalesced") - c0), (1, 2),
                         "three readers of one stale layer: one decode, two share it")
        self.assertIsNot(got[0], old)
        self.assertTrue(got[0] is got[1] is got[2], "the same object")
        self.assertEqual(lanes(got[0]), ["B", "B"])
        self.assertEqual(b.n, 0)

    def test_late_a_decode_never_publishes(self):
        # T5
        md = self.md()
        entered, release = threading.Event(), threading.Event()
        md.lane_tags.gate = (entered, release)      # (the first decode's lane join: A's, held open)
        with revisit.scope() as ba:
            ra = md._cell_submit(KEY, ROADS, "demand")
        self.assertTrue(entered.wait(5))
        md.lane_tags.b = "B"
        with revisit.scope() as bb:
            rb = md._cell_submit(KEY, ROADS, "demand")
            wait([rb[3][0][1]], timeout=2)      # (B's own decode ends while A's is held)
            release.set()
            fb = md._cell_collect(rb).layers["roads"]
        with revisit.scope() as ba2:
            fa = md._cell_collect(ra).layers["roads"]
        self.assertTrue(lanes(fb) == ["B", "B"] or bb.n > 0, "B's reader never served A's lanes clean")
        self.assertEqual((lanes(fb), bb.n), (["B", "B"], 0))
        self.assertEqual(lanes(fa), ["A", "A"])
        self.assertGreater(ba.n + ba2.n, 0, "the late A decode's reader is not kept")
        self.assertIs(md._mem[(str(KEY), "roads")][0], fb, "the late A decode is not in memory")
        n = md.layer_arrays.call_count
        with mock.patch.object(mapdata, "STAND_IN_S", 0.0), revisit.scope() as b:
            for _ in range(50):
                f = self.roads(md)
                self.assertEqual((lanes(f), cidgen(f)), (["B", "B"], "B"))
        self.assertEqual((b.n, md.layer_arrays.call_count), (0, n))

    def test_reinstalled_a_is_evicted(self):
        # T6: the late publication race (A's end-of-decode test passed, B published, then A's _remember)
        md = self.md()
        k = (str(KEY), "roads")
        self.roads(md)
        a_entry = md._mem[k]
        md.lane_tags.b = "B"
        self.roads(md)
        md._remember(k, a_entry)
        l0, d0 = self.stat(md, "loads"), self.stat(md, "gen_drops")
        with revisit.scope() as b:
            got = self.roads(md)
        self.assertEqual((lanes(got), cidgen(got), b.n), (["B", "B"], "B", 0))
        self.assertEqual((self.stat(md, "loads") - l0, self.stat(md, "gen_drops") - d0), (1, 1))
        self.assertIs(self.roads(md), got, "then a memory hit")
        self.assertEqual(self.stat(md, "loads") - l0, 1)

    def test_r4_sequence_one_instance(self):
        # (tq503 r1 P2) T4-T6 through one MapData's state: three B readers share one replacement decode, then A's late
        # publication lands over B, then B reads with the stand-in TTL 0 and no eviction: clean B, one decode again
        md = self.md()
        k = (str(KEY), "roads")
        old = self.roads(md)
        a_entry = md._mem[k]
        gate = threading.Event()

        def slow(key, layer, kind):
            gate.wait(5)
            return arrays(key, layer, kind)
        md.layer_arrays.side_effect = slow
        md.lane_tags.b = "B"
        l0, c0, d0 = self.stat(md, "loads"), self.stat(md, "coalesced"), self.stat(md, "gen_drops")
        with revisit.scope() as b:
            sts = [md._cell_submit(KEY, ROADS, "demand") for _ in range(3)]
            gate.set()
            got = [md._cell_collect(st).layers["roads"] for st in sts]
        self.assertEqual((self.stat(md, "loads") - l0, self.stat(md, "coalesced") - c0), (1, 2))
        self.assertTrue(got[0] is got[1] is got[2] and got[0] is not old)
        self.assertEqual((lanes(got[0]), cidgen(got[0]), b.n), (["B", "B"], "B", 0))
        self.assertIs(md._mem[k][0], got[0])
        md._remember(k, a_entry)        # (A's decode passed its end test before B published; its _remember now)
        self.assertIs(md._mem[k][0], old, "the fixture: A's layer over B's")
        n = md.layer_arrays.call_count
        with mock.patch.object(mapdata, "STAND_IN_S", 0.0), revisit.scope() as b:
            for _ in range(50):
                f = self.roads(md)
                self.assertEqual((lanes(f), cidgen(f), "_bnge_fallback" in f.__dict__), (["B", "B"], "B", False))
        self.assertEqual(b.n, 0, "no B read faulted")
        self.assertEqual((md.layer_arrays.call_count - n, self.stat(md, "loads") - l0,
                          self.stat(md, "gen_drops") - d0), (1, 2, 2), "A dropped at each flip back, B decoded once again")
        self.assertIsNot(md._mem[k][0], old)

    def test_reader_never_gets_another_generation_clean(self):
        # T7: a fixed-seed walk of flips, reads and late publications of the other generation's layer
        md = self.md()
        k = (str(KEY), "roads")
        rng = random.Random(503)
        kept = {"A": [], "B": []}
        reads = 0
        for step in range(200):
            r = rng.random()
            other = "B" if md.lane_tags.b == "A" else "A"
            if r < 0.25:
                md.lane_tags.b = other
            elif r < 0.4 and kept[other]:
                md._remember(k, kept[other][rng.randrange(len(kept[other]))])
            else:
                with revisit.scope() as b:
                    cd = md.cell(KEY, ROADS)
                f = cd.layers["roads"]
                want = cd.versions["lanes"]
                reads += 1
                self.assertTrue((lanes(f) == [want] * 2 and cidgen(f) == want) or b.n > 0,
                                f"step {step}: reader of {want} got lanes {lanes(f)} cid {cidgen(f)} clean")
                if b.n == 0:
                    kept[want].append(md._mem[k])
        self.assertGreater(reads, 100)
        self.assertTrue(kept["A"] and kept["B"], "the fixture: both generations read")

    def test_b_reader_does_not_coalesce_on_an_a_load(self):
        # T8
        md = self.md()
        started, gate = threading.Event(), threading.Event()

        def slow(key, layer, kind):
            started.set()
            gate.wait(5)
            return arrays(key, layer, kind)
        md.layer_arrays.side_effect = slow
        with revisit.scope() as ba:
            ra = md._cell_submit(KEY, ROADS, "demand")
        self.assertTrue(started.wait(5))
        md.lane_tags.b = "B"
        l0 = self.stat(md, "loads")
        with revisit.scope() as bb:
            rb = md._cell_submit(KEY, ROADS, "demand")
            loads = self.stat(md, "loads") - l0
            md.lane_tags.b = "A"        # (and A again before either decode reads a build)
            gate.set()
            fb = md._cell_collect(rb).layers["roads"]
        with revisit.scope() as ba2:
            fa = md._cell_collect(ra).layers["roads"]
        self.assertTrue(lanes(fb) == ["B", "B"] or bb.n > 0, "B's reader never served A clean")
        self.assertEqual(loads, 1, "B's reader decodes for B")
        self.assertEqual((lanes(fa), cidgen(fa), ba.n + ba2.n), (["A", "A"], "A", 0), "the A reader's A layer: clean")

    def test_pin_between_joins_and_stamp(self):
        # T9
        md = self.md()
        md.lane_tags.flip = "B"         # (A's lanes joined, then B in use before the stamps are taken)
        with revisit.scope() as b:
            first = self.roads(md)
        self.assertTrue(lanes(first) == [cidgen(first)] * 2 or b.n > 0, "A's lane data never under B's cid clean")
        self.assertGreater(b.n, 0, "the reader of the transition's layer is not kept")
        with revisit.scope() as b2:
            got = self.roads(md)
        fresh = self.md(lanes="B").cell(KEY, ROADS).layers["roads"]
        self.assertEqual(lanes(got), ["B", "B"], "B's lanes once B is in use")
        self.assertEqual(got.__dict__["_bnge_cell"], fresh.__dict__["_bnge_cell"])
        self.assertEqual(b2.n, 0)

    def test_layer_unkept_checks_generation(self):
        # T11
        md = self.md()
        old = self.roads(md)
        md.lane_tags.b = "B"
        with revisit.scope() as b:
            got = md.layer_unkept(KEY, "roads")
        self.assertEqual((lanes(got), cidgen(got), b.n), (["B", "B"], "B", 0))
        self.assertIs(md._mem[(str(KEY), "roads")][0], old, "unkept: memory as it was")

    def test_oscillation_cost_is_per_flip(self):
        # T12
        md = self.md()
        self.roads(md)
        for i in range(6):
            md.lane_tags.b = "BA"[i % 2]
            for _ in range(5):
                with revisit.scope() as b:
                    f = self.roads(md)
                self.assertEqual((lanes(f), cidgen(f), b.n), ([md.lane_tags.b] * 2, md.lane_tags.b, 0))
        self.assertEqual(md.layer_arrays.call_count, 1 + 6, "one decode a flip")


class HotPath(Base):
    def test_memory_hit_no_versions_call(self):
        # T13
        md = self.md()
        self.roads(md)
        asked = [t.asked for t in (md.rail_tags, md.lane_tags, md.drive_tags)]
        l0 = self.stat(md, "loads")
        with mock.patch.object(md, "versions", wraps=md.versions) as v:
            for _ in range(1000):
                self.roads(md)
        self.assertEqual(v.call_count, 1000, "versions() once a cell()")
        self.assertEqual([t.asked for t in (md.rail_tags, md.lane_tags, md.drive_tags)], asked, "no build asked")
        self.assertEqual(self.stat(md, "loads"), l0)


def _ar(f):
    a = f.to_arrays("")
    a["provenance"] = "{}"
    return a, True


class HeldTransition(Base):
    """T1 (Codex's F1 of tq493 r2): a neighbour decoded while a lane pin appears, held by the owner's hook, is never
    read clean into a lane flow kept under the owner's id."""

    def lane_flow_of(self, flip):
        edge = (KEY.bounds()[2] - LON) * M_LON

        def build(key):
            if key not in (KEY, EAST):
                return features([], [])
            ends = (edge - 160, edge) if key == KEY else (edge, edge + 160)
            f = features([[(ends[0], 0), (ends[1], 0)]], ["motorway"], ids=["owner" if key == KEY else "neighbour"])
            f.rules["oneway"] = rules([(0, 1)], "float")
            f.attrs["src_record"] = np.array(["w1" if key == KEY else "w2"])
            return f
        md = self.md()
        md.rail_tags = None
        lt = md.lane_tags = railtags.LaneTags(md.cache_dir, md.fetcher)
        lt.manifest.built, lt.manifest.decided = "A", True
        st = {"ready": False}
        # (a CIP reader's two questions, as cip.Reader answers them: tq557's joins ask loaded_data_builds (cip_on) and
        # read through of_cell_route when CIP is on; the controlled answer by either way, with its route)
        builds = lambda: {"lanes": "B"} if st["ready"] else {}      # noqa: E731
        reader = SimpleNamespace(data_builds=builds, loaded_data_builds=builds)
        lt.of_cell = lambda key: {"ways": {"2": {"lanes": "5" if lt.version() == "B" else "2"}}}
        lt.of_cell_route = lambda key, route=None: (lt.of_cell(key), "cip" if lt.cip_pin()[1] else "weekly")
        md.layer_arrays = lambda key, *a: _ar(build(key))

        def pin(key, f, kind, osm):
            if flip and key == EAST:
                st["ready"] = True          # (the pin appears inside the neighbour's decode, after its reader's snapshot)
            return f, True, False
        md._osm_join = pin
        with mock.patch.object(cip, "any_reader", return_value=reader), mock.patch.object(lanesections, "ON", False):
            with revisit.scope():
                f = md.cell(KEY, ROADS).layers["roads"]
                f._bnge_neighbours(set(f._bnge_neighbours.names) - {str(EAST)})
            mk = (roads._fact_cell(f.__dict__), "_lane_flow_home")
            roads._FACTS_MEM.pop(mk, None)
            self.addCleanup(roads._FACTS_MEM.pop, mk, None)
            with revisit.scope():
                held = f._bnge_neighbours({str(EAST)})      # (held: the hook keeps it by weak reference)
            with revisit.scope() as b:
                out = roads.lane_flow(f)
        self.assertIsNotNone(held)
        return f, out, b, mk

    def test_transition_lane_flow_not_kept(self):
        f, out, b, mk = self.lane_flow_of(True)
        self.assertGreater(b.n, 0, f"lane flow {out} made on a neighbour of another lane build is not kept")
        self.assertNotIn("_lane_flow", f.__dict__)
        self.assertNotIn(mk, roads._FACTS_MEM)

    def test_control_one_build_kept(self):
        f, out, b, mk = self.lane_flow_of(False)
        self.assertEqual((out, b.n), ([2], 0))
        self.assertIn(mk, roads._FACTS_MEM)


@unittest.skipIf(gradesep is None, "fork's curve solve retired gradesep")
class SpansGeneration(unittest.TestCase):
    """T10: _spans' own neighbours of another join generation: the spans are not kept under the owner's id."""

    def spans(self, nb_joins, name):
        own = features([[(-300, 20), (300, 20)]], ["residential"], subtypes=["road"])
        nb = features([[(-300, 20), (300, 20)]], ["residential"], subtypes=["road"])
        own.__dict__.update(_bnge_joins=("A", "A", None), _bnge_cell=(name, "roads", "A"))
        nb.__dict__["_bnge_joins"] = nb_joins
        with mock.patch.object(gradesep, "ON", True), mock.patch.object(gradesep, "_rows", lambda fr, lays: None), \
                mock.patch.object(gradesep, "_neighbours", lambda md, key: [nb]), revisit.scope() as b:
            mk = (own.__dict__["_bnge_cell"], "gradesep", gradesep.MODE, gradesep.VERSION, gradesep.ON,
                  gradesep.TUNNELS, gradesep.racedig.ON)
            self.addCleanup(roads._FACTS_MEM.pop, mk, None)
            _spans, n = gradesep._spans_kept(None, KEY, own)
        return n, b.n, mk in roads._FACTS_MEM

    def test_mixed_neighbour_not_kept(self):
        n, scoped, kept = self.spans(("B", "A", None), "tq503-k1")
        self.assertGreater(n, 0)
        self.assertGreater(scoped, 0)
        self.assertFalse(kept, "the mixed spans not kept under A's id")

    def test_same_generation_kept(self):
        self.assertEqual(self.spans(("A", "A", None), "tq503-k2"), (0, 0, True))


class Stub:
    """A neighbour's roads layer as Features.from_arrays gives it (len, __dict__ and its subtypes: all the lane
    context reads)."""

    def __init__(self, n):
        self.n, self.attrs = n, {"subtype": np.array(["road"] * n)}

    def __len__(self):
        return self.n


class StubLaneTags:
    def __init__(self, ok=True, versions=("lt1",)):
        self.ok, self.versions, self.asked = ok, list(versions), 0

    def version(self):
        v = self.versions[min(self.asked, len(self.versions) - 1)]
        self.asked += 1
        return v

    def join(self, feats, key):
        return None if self.ok else False


class LaneContext(unittest.TestCase):
    """Commit 3 (tq492 C3 2/3 + fix 3, mapdata part): mapdata._lane_sections' neighbour (the lane context) is kept,
    and said read (ctx: what roadlayercache's store judges), only when its arrays are not a StandIn and a nonempty
    one's lane join is made with the build the context is keyed by (read once); else, or when its read raised, the
    owner is a stand-in reason (the decode carries _bnge_fallback) and _dec_store writes nothing."""
    KEY = mapcells.CellKey(14, 100, 200)
    OWNER = mapcells.CellKey(14, 101, 200)

    def lanes(self, n=5, standin=False, lt=None, osm_ok=True, raises=False):
        md = mapdata.MapData.__new__(mapdata.MapData)
        md._lock = threading.Lock()
        md.lane_tags = lt or StubLaneTags()
        md.osm_tags_build = lambda: "osm1"
        md._osm_join = lambda owner, other, kind, osm: (other, osm_ok, False)
        made = []

        def arrays(owner, layer, kind):
            if raises:
                raise OSError("tiles and parquet both failed")
            return (mapdata.StandIn({"x": 1}) if standin else {"x": 1}), not standin

        def from_arrays(layer, ar, name):
            made.append(Stub(n))
            return made[-1]
        md.layer_arrays = arrays
        f = SimpleNamespace(attrs={railtags.LANE_PARTS: None})
        ctx, bad, stored = [], [], []
        with mock.patch.object(lanesections, "ON", True), \
                mock.patch.object(lanesections, "split", lambda f, frame, fn: (fn(0.0, 0.0), f)[1]), \
                mock.patch.object(mapcells, "cell_of", lambda lat, lon: self.OWNER), \
                mock.patch.object(mapgeom.Features, "from_arrays", staticmethod(from_arrays)):
            md._lane_sections(self.KEY, "roads", "demand", None, f, ctx, bad)
        kept = list(md.__dict__.get("_lane_context") or {})
        md._dec_stamp = lambda layer, cell: "stamp"
        md._dec_dir = lambda key, layer: "dir"
        with mock.patch.object(roadlayercache, "has", lambda d, dec: False), \
                mock.patch.object(roadlayercache, "pending", lambda d, dec: False), \
                mock.patch.object(roadlayercache, "store_later", lambda *a: stored.append(a)):
            md._dec_store(self.KEY, "roads", "dec", SimpleNamespace(_lanes_built="lt1", _osm_built="osm1"), ctx, {})
        return ctx, bad, kept, stored, (made[0] if made else None)

    def assert_standin(self, got):
        ctx, bad, kept, stored, _o = got
        own = str(self.OWNER)
        self.assertEqual([c[:2] for c in ctx], [(own, False)], "said read")
        self.assertEqual(bad, [own], "the owner not a stand-in reason (the decode would not carry _bnge_fallback)")
        self.assertEqual(kept, [], "kept for the next cells' decodes")
        self.assertEqual(stored, [], "the decode stored on it")

    def test_standin_arrays(self):
        self.assert_standin(self.lanes(standin=True))

    def test_failed_lane_join_nonempty(self):
        got = self.lanes(lt=StubLaneTags(ok=False))
        self.assertNotIn("_lanes_built", got[4].__dict__)
        self.assert_standin(got)

    def test_raise(self):
        self.assert_standin(self.lanes(raises=True))

    def test_raise_after_osm_join(self):
        def boom(*a, **k):
            raise RuntimeError("injected")
        with mock.patch.object(mapdata.MapData, "_lanes", boom):
            self.assert_standin(self.lanes())

    def test_osm_join_failed(self):
        self.assert_standin(self.lanes(osm_ok=False))

    def test_empty_neighbour_kept_and_stored(self):
        ctx, bad, kept, stored, o = self.lanes(n=0)
        self.assertNotIn("_lanes_built", o.__dict__, "the fixture: an empty layer is never stamped")
        self.assertEqual(([c[:2] for c in ctx], bad, len(kept), len(stored)), ([(str(self.OWNER), True)], [], 1, 1))

    def test_clean_kept_and_stored(self):
        ctx, bad, kept, stored, o = self.lanes()
        self.assertEqual(o.__dict__.get("_lanes_built"), "lt1")
        self.assertEqual(([c[:2] for c in ctx], bad, len(kept), len(stored)), ([(str(self.OWNER), True)], [], 1, 1))

    def test_built_read_once(self):
        # (a new lane-tags build between two reads: the join is stamped with, and judged against, the context's key's)
        lt = StubLaneTags(versions=("lt1", "lt2"))
        ctx, bad, kept, stored, o = self.lanes(lt=lt)
        self.assertEqual((lt.asked, o.__dict__.get("_lanes_built")), (1, "lt1"))
        self.assertEqual([c[:2] for c in ctx], [(str(self.OWNER), True)])


class RoadLay(Lay):
    def __len__(self):
        return 1


def gen_layer(name):
    """A clean decode of KEY's roads under join generation name: revision 1 (its lanes join bumped it once), its own
    identity (_bnge_cell: the data versions)."""
    return RoadLay(_road_revision=1, _bnge_cell=(str(KEY), "roads", json.dumps({"lanes": name})), name=name)


class RoadsysGen(unittest.TestCase):
    """(T14 and the square pair) roadsys's lane-row tables and squares per cell and generation: two clean decodes of one
    cell under two join generations have the same road revision; the table memo is keyed by the layer's identity too,
    and a square's key is the stamp of the very table it was solved from."""

    def setUp(self):
        import lanegraph
        import roadsys
        self.roadsys = roadsys
        self.made = []

        def table(cell, feats, rows):
            self.made.append(feats.name)
            return {"lanes": feats.name, "n": len(self.made)}
        for p in (mock.patch.object(lanegraph, "_cell_lane_segments", lambda key, fn, memo: ({}, None)),
                  mock.patch.object(roadsys, "_table", table)):
            p.start()
            self.addCleanup(p.stop)

    def test_t14_table_of_the_generation_read(self):
        cur = {"f": gen_layer("A")}
        cc = self.roadsys._Cells(cell_fn=lambda k: cur["f"])
        with revisit.scope() as b:
            ta = cc.table(KEY)
        self.assertTrue(b.complete)
        self.assertEqual(ta["lanes"], "A")
        cur["f"] = gen_layer("B")       # (a clean decode under another generation: same revision, B's lanes)
        with revisit.scope() as b:
            tb = cc.table(KEY)
        self.assertTrue(b.complete)
        self.assertEqual(tb["lanes"], "B")
        self.assertEqual(self.made, ["A", "B"])
        self.assertIs(cc.table(KEY), tb)    # (and B again: its own memo hit)
        self.assertEqual(self.made, ["A", "B"])

    def test_square_keyed_by_the_table_it_solved(self):
        import fast
        roadsys = self.roadsys
        cur = {"f": gen_layer("A")}
        cc = roadsys._Cells(cell_fn=lambda k: cur["f"])
        other = roadsys._Cells(cell_fn=lambda k: gen_layer("B"))
        other.table(KEY)
        entry_b = other.rows[str(KEY)]          # (what a clean B read puts in the shared memo)
        self.assertEqual(entry_b[1]["lanes"], "B")
        armed = [False]

        def swap():     # (once, after the square took A's table: another job's clean B read replaces the entry)
            if armed[0]:
                armed[0] = False
                cur["f"] = gen_layer("B")
                dict.__setitem__(cc.rows, str(KEY), entry_b)

        class Rows(dict):
            def __setitem__(self, k, v):
                dict.__setitem__(self, k, v)
                if v[1] is not None and v[1]["lanes"] == "A":
                    armed[0] = True

            def get(self, *a):
                swap()
                return dict.get(self, *a)
        cc.rows = Rows()

        class Sq:
            def __init__(self, segs):
                self.lanes = [t["lanes"] for t in segs if t is not None]

            def info(self):
                return ["{}"]

        def solve(segs, sq, g, cut, dump, obs):
            swap()
            return Sq(segs)
        ef = SimpleNamespace(roadsys_square_window=lambda sq: [0.0, 0.0, 1.0, 1.0], roadsys_square=solve, VERSION=0)

        def g(la, lo):
            return la
        g.tag = "t14"
        for p in (mock.patch.object(fast, "_ef", ef), mock.patch.object(fast, "require", lambda *a: None),
                  mock.patch.object(roadsys, "_cells_for", lambda fn: cc),
                  mock.patch.object(roadsys, "_cells_of_boxes", lambda frame, boxes: [KEY]),
                  mock.patch.object(roadsys, "_segments", lambda tables, frame, style: list(tables)),
                  mock.patch.object(roadsys, "_g", lambda gfn, frame: None),
                  mock.patch.object(roadsys, "_obs", lambda frame: None),
                  mock.patch.object(roadsys, "DISK", None), mock.patch.object(roadsys, "DISK_FN", None),
                  mock.patch.object(roadsys, "DUMP_DIR", None),
                  mock.patch.dict(roadsys._squares, clear=True), mock.patch.dict(roadsys._short_sq, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        with revisit.scope() as b:
            first = roadsys.square("fid-t14", None, (0, 0), None, g)
        self.assertTrue(b.complete)
        self.assertEqual(first.lanes, ["A"])
        self.assertEqual(cur["f"].name, "B", "the fixture: the shared entry was replaced during the first square")
        with revisit.scope() as b:      # (a clean B read: B's own square, never A's under B's key)
            second = roadsys.square("fid-t14", None, (0, 0), None, g)
        self.assertTrue(b.complete)
        self.assertEqual(second.lanes, ["B"])


if __name__ == "__main__":
    unittest.main()
