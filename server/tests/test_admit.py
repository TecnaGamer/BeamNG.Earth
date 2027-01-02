"""tq411 narrow M (~/bnge-aiops/handoffs/tq411/narrow-m.md): a trace-only POSITIVE FINDER for one chain. A cell's
gradesep spans made with a stand-in neighbour (MapData's parquet stand-in, its fault in the pool thread that took it,
mapdata.py's `revisit.fault(here=True)`) are kept in the shared memo (roads._FACTS_MEM), taken silently by a second
closure of the same cell, go through one full raw fill (roads._raw_memo) and are published as the cell's facts
(roads._cell_ranges -> revisit.store "cellfacts"). admit.py notes that chain, only with the job trace on.

The first fixture's part 1 passes on dev with product facts alone (no admit.py): the chain happens and the persisted
`raw` rows are the stand-in's, unlike a whole neighbour's and unlike a closure that bypassed the hook. Part 2 asks for
the trace's events (kept_spans, reused_spans, stored_short): it fails on dev. The report never prints a zero: a run
with no positive says "no positive seen; coverage not established"."""
import collections
import gc
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import weakref
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..")
sys.path.insert(0, SERVER)
sys.path.insert(0, HERE)
import gradesep  # noqa: E402
import jobtrace  # noqa: E402
import mapcells  # noqa: E402
import racedig  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
from test_roads import LAT, LON, features  # noqa: E402

KEY = mapcells.cell_of(LAT, LON)
EAST = mapcells.CellKey(KEY.z, KEY.x + 1, KEY.y)
CID = (str(KEY), "roads", "{}")
SENTENCE = "no positive seen; coverage not established"

# The healthy chain's (a whole neighbour) persisted facts.json and the hook-bypassed one's, sha256, as dev 46ab4862d
# writes them (this file's test_golden_* run on dev before any admit.py change): the hooks change no payload.
GOLDEN_WHOLE = "5ed120dc34166c3301ebc2698f47d0f03b0cad14caa049768b5bddf845c3cc6a"
GOLDEN_BYPASS = "01dd9e01c2243dd79a83c2159906811234de625e3f3a35b33e2d735cdce2c16e"
GOLDEN_STANDIN = "9ecc3310c85609b4ee666ff2b33e30d3496ad566943d0c0222c44b93eab733c4"
# The cellfacts key of CID (switches pinned to "s"): the code_key move does not reach it. tq557 iso-F's isolation salt
# (revisit.ISO_TAG in format_marker) moved it from dev's 85905a4e8275de15507278fb127b108542c9736d (e65e78b81, the tree
# before the salt, computes that; this tree with format_marker's ":iso1" left out computes it too) to
# 5efb419d7ffc9ffc0f005d6f1d0023a7580ca322; FACTS_FORMAT 36 (GitHub #1321, 2026-12-22) to
# 955e380968983052de75525d2c823ed0fd724377; FACTS_FORMAT 46 (the road train, 2026-12-26) to
# 4458d6ea08e52de78bd078b53ec78b8b27b96937; FACTS_FORMAT 47 (one-way street bridges' least width, 2026-12-27) to
# daa8b1d219a4d002c5001d023c911f84466fdbe6; FACTS_FORMAT 60 (a merged road's own lanes, GitHub #1768) to
# ea209e9c08b5d026ff843e07df502889829e101b; FACTS_FORMAT 62 (motorway lanes 3.7 m wide, GitHub #1785) to
# e535bb3a02f8a2441de011ccc3e14b0f9badca73; FACTS_FORMAT 64 (a ramp's mapped width far over its lanes not taken) to
# 1409fd46c3d15506ebccdcc1018748a1892822c7; FACTS_FORMAT 67 (PRs #1799 and #1595 with it) to
# 2022cd1d42b3a2d732b6ecded08383300d70de88; FACTS_FORMAT 68 (a tunnel's end where another goes on is no portal) to
# 305c46198f5a719f6f800d95494e79de824bb693; FACTS_FORMAT 69 (a tunnel going on in another, asked from every cell's copy) to
# 2719285fbac6d36184280ba8571950915b3d1e64; FACTS_FORMAT 70 (a bridge that ends over an underpass goes on past it) to:
GOLDEN_FACTS_KEY = "e5ae581798492ec161169355fd25d02e4f78680c"


def own_layer():
    """Cell KEY's roads: a0 a motorway east-west over a1's 40 m tunnel (OSM's underpass: a1 is a secondary, its
    tunnel short); a2 another secondary with a 20 m tunnel that only the neighbour's road crosses."""
    f = features([[(-250.0, 0.0), (250.0, 0.0)], [(-100.0, -200.0), (-100.0, 200.0)], [(150.0, 50.0), (150.0, 250.0)]],
                 ["motorway", "secondary", "secondary"],
                 flags=[(1, "is_tunnel", 0.45, 0.55), (2, "is_tunnel", 0.45, 0.55)])
    f.__dict__["_bnge_cell"] = CID
    return f


def neighbour_layer(whole, far=False):
    """The east neighbour's roads: whole, a motorway crossing a2's tunnel (its underpass) and a side street; the stand-in
    (the parquet cell) has only the side street, inside the own layer's reach (a row the selection keeps) or far."""
    side = [(230.0, -150.0), (230.0, -100.0)] if not far else [(5000.0, 5000.0), (5100.0, 5000.0)]
    if whole:
        return features([[(50.0, 150.0), (250.0, 150.0)], side], ["motorway", "residential"], ids=["nb_cross", "nb_side"])
    f = features([side], ["residential"], ids=["nb_side"])
    f.__dict__["_bnge_fallback"] = 1.0
    return f


class Md:
    """MapData's cell() as gradesep's pool asks it: the east neighbour whole or its stand-in (faulting in the taking
    thread, mapdata.py's revisit.fault(here=True)), every other neighbour none; a flat DEM. Layers kept alive (the
    map data's memory cache) so weak references hold."""

    def __init__(self, standin=True, far=False, lidar_rule=False):
        self.standin, self.lidar_rule = standin, lidar_rule
        self.asked = []
        self.mem = {"standin": neighbour_layer(False, far), "whole": neighbour_layer(True)}
        if lidar_rule:
            self.mem["whole"].__dict__["_lidar_rule"] = True
        self.dem = SimpleNamespace(sample=lambda la, lo, z: np.zeros(np.shape(la)))

    def cell(self, key, layers=(), kind="demand"):
        self.asked.append(key)
        if key != EAST:
            return SimpleNamespace(layers={"roads": None})
        f = self.mem["standin" if self.standin else "whole"]
        if self.standin:
            revisit.fault(here=True)
        elif self.lidar_rule:
            revisit.fault(lidar=True)       # (mapdata.py: a neighbour on the lidar rule, in the taker's thread)
        return SimpleNamespace(layers={"roads": f})


def hooked(md):
    f = own_layer()
    f.__dict__["_bnge_gradesep"] = gradesep.hook(md, KEY)
    return f


def mem_key():
    return (CID, "gradesep", gradesep.MODE, gradesep.VERSION, gradesep.ON, gradesep.TUNNELS, racedig.ON)


class FakeEf:
    """earthfast's job trace calls as jobtrace uses them: the records kept in a list."""

    def __init__(self):
        self.recs = []

    def jobtrace_emit(self, ev, fields):
        self.recs.append(dict(fields, ev=ev))

    def jobtrace_frame_begin(self):
        return 1

    def jobtrace_frame_end(self, tok, ev, fields):
        self.recs.append(dict(fields, ev=ev))


class Base(unittest.TestCase):
    def setUp(self):
        self.old = (revisit.CACHE_DIR, roads.LIDAR_GAPS_ON, os.environ.pop("BNGE_PLAN_RUN", None), gradesep.ON,
                    gradesep.TUNNELS, gradesep.MODE, jobtrace.ON, jobtrace._ef, racedig.ON)
        self.tmps = []
        roads.LIDAR_GAPS_ON = False
        gradesep.ON, gradesep.TUNNELS, gradesep.MODE = False, True, "tunnels"
        jobtrace.ON = False
        self.fresh_cache()
        adm = sys.modules.get("admit")
        if adm is not None:
            adm.QUEUE.clear()
            adm.SIDE.clear()

    def tearDown(self):
        (revisit.CACHE_DIR, roads.LIDAR_GAPS_ON, run, gradesep.ON, gradesep.TUNNELS, gradesep.MODE, jobtrace.ON,
         jobtrace._ef, racedig.ON) = self.old
        if run is not None:
            os.environ["BNGE_PLAN_RUN"] = run
        roads._FACTS_MEM.clear()
        adm = sys.modules.get("admit")
        if adm is not None:
            adm.QUEUE.clear()
            adm.SIDE.clear()

    def fresh_cache(self):
        """An empty scratch cache and an empty process memo (another process, as far as the facts go)."""
        t = tempfile.mkdtemp(dir=os.environ.get("BNGE_TEST_TMP"))
        self.tmps.append(t)
        revisit.CACHE_DIR = t
        roads._FACTS_MEM.clear()
        return t

    def stored(self, f):
        """(key, facts.json bytes) of f's persisted ranges facts, or (key, None)."""
        k = roads._facts_key(f, "ranges", None)
        got = revisit.load(revisit.CACHE_DIR, "cellfacts", k) if k is not None else None
        return k, (got[0].get("facts.json") if got is not None else None)

    def publish(self, f):
        """The publishing call (level_ranges -> _cell_ranges), every feature asked."""
        return [roads.level_ranges(f, i) for i in range(len(f))]

    def trace_on(self):
        ef = FakeEf()
        jobtrace._ef, jobtrace.ON = ef, True
        return ef

    def in_job(self, fn, *a):
        """fn(*a) as a pool worker's job with the trace on (pools._call -> jobtrace.job; the drain after the job lock
        is released). The memory shed between jobs left out (it may drop the process caches the chain reads)."""
        import budget
        import pools
        with mock.patch.object(budget, "maybe_shed", lambda *x, **k: False):
            return pools._call(fn, a, {})

    def admit_events(self, ef):
        return [r for r in ef.recs if r.get("ev") in ("kept_spans", "reused_spans", "stored_short", "stored_other")]

    def silent_chain(self, standin=True, md=None):
        """A makes its spans with the stand-in (raw_level_ranges: no publication), the neighbour recovers, a fresh A'
        of the same cell publishes its facts: (A', md, facts bytes, facts key)."""
        md = md or Md(standin=standin)
        a = hooked(md)
        roads.raw_level_ranges(a, 0)
        md.standin = False
        a2 = hooked(md)
        self.publish(a2)
        k, data = self.stored(a2)
        return a2, md, data, k


def raw_rows(data):
    return json.loads(data)["raw"]


class FailSilentReuseThenCellfactsWrite(Base):
    """fail_silent_reuse_then_cellfacts_write."""

    def controls(self):
        """(whole neighbour, hook bypassed) persisted facts, each in a cache and process memo of its own."""
        self.fresh_cache()
        w = hooked(Md(standin=False))
        self.publish(w)
        whole = self.stored(w)[1]
        self.fresh_cache()
        b = own_layer()                  # (no _bnge_gradesep: the hook bypassed)
        self.publish(b)
        bypass = self.stored(b)[1]
        self.fresh_cache()
        return whole, bypass

    def test_part1_the_chain_is_closed(self):
        """tq440 A re-base (dev's test_part1_the_chain_happens_on_dev asserted the chain): the making with the stand-in
        is short in its caller's thread too (the pool's faults carried) and is not kept in the shared memo; A' after
        the recovery reads the neighbour again and persists the whole neighbour's facts, not the stand-in's."""
        whole, bypass = self.controls()
        self.assertIsNotNone(whole)
        self.assertIsNotNone(bypass)
        md = Md(standin=True)
        a = hooked(md)
        f0, t0 = revisit.faults(), revisit.thread_faults()
        roads.raw_level_ranges(a, 0)
        self.assertGreater(revisit.faults(), f0, "the stand-in faulted (in the pool thread that took it)")
        self.assertGreater(revisit.thread_faults(), t0, "the caller's thread count moved (carried)")
        self.assertIsNone(roads._FACTS_MEM.get(mem_key()), "the spans made with the stand-in are not in the shared memo")
        md.standin = False                  # (the neighbour recovers)
        asked = len(md.asked)
        a2 = hooked(md)
        self.publish(a2)
        self.assertGreater(len(md.asked), asked, "A' read its neighbour again")
        k, data = self.stored(a2)
        self.assertIsNotNone(data, "the cellfacts write succeeded")
        raw, rw, rb = raw_rows(data), raw_rows(whole), raw_rows(bypass)
        self.assertEqual(raw, rw, "the whole neighbour's")
        self.assertNotEqual(raw, rb, "differs from the hook-bypassed one's")

    def test_part2_the_trace_sees_it(self):
        """tq440 A re-base (dev: one kept_spans, reused_spans, stored_short): the chain no longer happens, so the trace
        sees one whole store and nothing short; the same bytes with the trace off."""
        ef = self.trace_on()
        a2, md, data, _k = self.in_job(self.silent_chain)
        self.assertIsNotNone(data)
        ev = self.admit_events(ef)
        names = collections.Counter(r["ev"] for r in ev)
        self.assertEqual(names["kept_spans"], 0, ev)
        self.assertEqual(names["reused_spans"], 0, ev)
        self.assertEqual(names["stored_short"], 0, ev)
        self.assertEqual(names["stored_other"], 1, ev)
        self.assertTrue(all("admit_seq" in r and "seq" not in r for r in ev), "admit_seq, not the native seq")
        on_bytes = data
        jobtrace.ON = False
        self.fresh_cache()
        _a2, _md, off_bytes, _k2 = self.silent_chain()
        self.assertEqual(off_bytes, on_bytes, "the same file bytes with the trace off")


class Fixtures(Base):
    def events(self, fn, *a):
        ef = self.trace_on()
        out = self.in_job(fn, *a)
        return out, collections.Counter(r["ev"] for r in self.admit_events(ef)), self.admit_events(ef)

    def test_direct_short_making_not_stored(self):
        """tq440 A re-base (dev's test_direct_short_making_stored: (1, 1, 0) and the facts stored)."""
        def run():
            a = hooked(Md(standin=True))
            self.publish(a)
            return self.stored(a)[1]
        data, n, ev = self.events(run)
        self.assertIsNone(data)
        self.assertEqual((n["kept_spans"], n["stored_short"], n["reused_spans"]), (0, 0, 0), ev)

    def test_row_overwritten_between_fill_and_snapshot(self):
        import admit
        real = admit.offered

        def late_writer(feats, rows, full):
            real(feats, rows, full)
            memo = feats.__dict__["_rows"].raw
            memo[0] = list(memo[0])         # (a paused raw_level_ranges writer lands now: another object)
        with mock.patch.object(admit, "offered", late_writer):
            _, n, ev = self.events(self.silent_chain)
        self.assertEqual((n["stored_short"], n["stored_other"]), (0, 1), ev)
        self.assertEqual([r.get("reason") for r in ev if r["ev"] == "stored_other"], ["rows"])

    def test_mixed_fill_not_short(self):
        def run():
            md = Md(standin=True)
            a = hooked(md)
            roads.raw_level_ranges(a, 0)
            md.standin = False
            a2 = hooked(md)
            roads.raw_level_ranges(a2, 1)       # (one row made alone first, then the rest by the fill)
            self.publish(a2)
            return self.stored(a2)[1]
        data, n, ev = self.events(run)
        self.assertIsNotNone(data)
        self.assertEqual(n["stored_short"], 0, ev)
        self.assertEqual([r.get("reason") for r in ev if r["ev"] == "stored_other"], ["fill"])

    def test_row_lost_setdefault_not_short(self):
        real = roads._level_ranges_many

        def racing(feats, idx):
            out = real(feats, idx)
            memo = roads._rows_snap(feats.__dict__).raw    # (tq456 C1: the rows snapshot)
            if len(idx) == len(feats):
                memo[0] = list(out[0])          # (another writer's row lands first: the fill's setdefault loses)
            return out
        with mock.patch.object(roads, "_level_ranges_many", racing):
            _, n, ev = self.events(self.silent_chain)
        self.assertEqual(n["stored_short"], 0, ev)
        self.assertEqual([r.get("reason") for r in ev if r["ev"] == "stored_other"], ["rows"])

    def test_fill_before_the_call_not_short(self):
        def run():
            md = Md(standin=True)
            a = hooked(md)
            roads.raw_level_ranges(a, 0)
            md.standin = False
            a2 = hooked(md)
            roads._raw_all(a2)                  # (rule_level_ranges_near's way: the fill outside any publication)
            self.publish(a2)
            return self.stored(a2)[1]
        data, n, ev = self.events(run)
        self.assertIsNotNone(data)
        self.assertEqual(n["stored_short"], 0, ev)
        self.assertEqual([r.get("reason") for r in ev if r["ev"] == "stored_other"], ["fill"])

    def test_store_false_no_event(self):
        with mock.patch.object(revisit, "store", lambda *a, **k: False):
            data, n, ev = self.events(self.silent_chain)
        self.assertIsNone(data[2])
        self.assertEqual(n["stored_short"] + n["stored_other"], 0, ev)
        self.assertEqual(n["reused_spans"], 0, ev)    # (tq440 A re-base: dev reused the short entry, 1)

    def test_standin_present_no_row_selected(self):
        """tq440 A re-base (dev: the making that saw the stand-in was kept and A' stored with its record,
        STANDIN_NO_ROW): a making that read a stand-in is short, never kept; A' makes and stores its own (NONE)."""
        _, n, ev = self.events(self.silent_chain, True, Md(standin=True, far=True))
        self.assertEqual((n["kept_spans"], n["reused_spans"], n["stored_short"]), (0, 0, 0), ev)
        import admit
        self.assertEqual([r.get("reason") for r in ev if r["ev"] == "stored_other"], [admit.NONE])

    def test_lidar_rule_neighbour_not_short(self):
        def run():
            md = Md(standin=False, lidar_rule=True)
            a = hooked(md)
            self.publish(a)
            return self.stored(a)[1]
        data, n, ev = self.events(run)
        self.assertIsNotNone(data)
        self.assertEqual((n["kept_spans"], n["stored_short"]), (0, 0), ev)
        self.assertEqual(n["stored_other"], 1, ev)

    def test_racedig_on_unattributed(self):
        racedig.ON = True

        def run():
            a = hooked(Md(standin=False))
            self.publish(a)
            return self.stored(a)[1]
        data, n, ev = self.events(run)
        self.assertIsNotNone(data)
        self.assertEqual(n["stored_short"], 0, ev)
        import admit
        self.assertEqual([r.get("reason") for r in ev if r["ev"] == "stored_other"], [admit.UNATTRIBUTED])

    def test_hit_without_side_entry_not_short(self):
        md = Md(standin=True)
        a = hooked(md)
        roads.raw_level_ranges(a, 0)            # (made with the trace off: no side entry)
        md.standin = False

        def run():
            a2 = hooked(md)
            self.publish(a2)
            return self.stored(a2)[1]
        data, n, ev = self.events(run)
        self.assertIsNotNone(data)
        self.assertEqual((n["reused_spans"], n["stored_short"], n["stored_other"]), (0, 0, 1), ev)

    def test_soft_cap_put_removes_its_key(self):
        # (tq440 A re-base: a short making is never put now; a clean one with a record, raceway digging on's
        # UNATTRIBUTED, is the put that would set SIDE below the cap)
        import admit
        racedig.ON = True
        mk = mem_key()
        admit.SIDE[mk] = admit.SHORT            # (a stale record: must not pair with the new value)
        for i in range(admit.SIDE_CAP):
            admit.SIDE[("filler", i)] = admit.SHORT
        ef = self.trace_on()
        a = hooked(Md(standin=False))
        roads.raw_level_ranges(a, 0)
        self.assertIn(mk, roads._FACTS_MEM)
        self.assertNotIn(mk, admit.SIDE, "past the soft cap the put removes its own key")
        jobtrace.ON = False
        del ef

    def test_queue_overflow_shows_a_gap(self):
        import admit
        ef = self.trace_on()
        for _ in range(10):
            admit._event("kept_spans", cell="c")
        admit.drain()
        for _ in range(admit.QUEUE.maxlen + 44):
            admit._event("kept_spans", cell="c")
        while admit.QUEUE:
            admit.drain()
        seqs = [r["admit_seq"] for r in ef.recs]
        self.assertEqual(len(seqs), 10 + admit.QUEUE.maxlen)
        gaps = [b - a for a, b in zip(seqs, seqs[1:]) if b - a != 1]
        self.assertEqual(gaps, [45], "44 lost: the gap shows it")
        tool = load_tool()
        recs = [dict(r, t=i, pid=7, run="r", seq=i) for i, r in enumerate(ef.recs)]
        text = report_text(tool, recs)
        self.assertIn("events lost", text)

    def test_drain_bounded_under_concurrent_refill(self):
        import admit
        ef = self.trace_on()
        calls = []
        real = jobtrace.emit

        def refilling(ev, **f):
            calls.append(ev)
            admit._event("kept_spans", cell="again")   # (another producer appends meanwhile)
            real(ev, **f)
        for _ in range(5):
            admit._event("kept_spans", cell="c")
        with mock.patch.object(jobtrace, "emit", refilling):
            admit.drain()
        self.assertEqual(len(calls), admit.DRAIN_MAX)
        self.assertTrue(admit.QUEUE, "the rest waits for the next drain")
        del ef

    def test_drain_failure_keeps_job_result_and_exception(self):
        import admit
        self.trace_on()
        admit._event("kept_spans", cell="c")
        with mock.patch.object(admit, "drain", side_effect=RuntimeError("drain")):
            self.assertEqual(self.in_job(lambda: 42), 42)

            def boom():
                raise KeyError("job's own")
            with self.assertRaises(KeyError):
                self.in_job(boom)

    def test_drain_runs_outside_the_job_lock(self):
        """Codex impl-r1 P2a: the native enqueue takes a blocking mutex; the drain runs after budget.job_lock() is
        released (pools._call), never under it, on success and on failure."""
        import admit
        import budget
        self.trace_on()
        seen = []
        real = admit.drain

        def spy():
            seen.append(budget.job_lock().locked())
            real()

        def boom():
            raise KeyError("job's own")
        with mock.patch.object(admit, "drain", spy):
            self.assertEqual(self.in_job(lambda: 42), 42)
            with self.assertRaises(KeyError):
                self.in_job(boom)
        self.assertEqual(seen, [False, False])

    def test_no_kept_event_when_the_put_does_not_happen(self):
        """Codex impl-r1 P2b: kept_spans is queued only after the shared memo's put, outside its lock."""
        import admit

        class Refusing(collections.OrderedDict):
            def __setitem__(self, k, v):
                if isinstance(k, tuple) and len(k) > 1 and k[1] == "gradesep":
                    raise RuntimeError("put refused")
                super().__setitem__(k, v)
        self.trace_on()
        racedig.ON = True                       # (tq440 A re-base: a short making is never put; a clean one is,
        a = hooked(Md(standin=False))           # with a record: UNATTRIBUTED)
        with mock.patch.object(roads, "_FACTS_MEM", Refusing()):
            with self.assertRaises(RuntimeError):
                roads.raw_level_ranges(a, 0)
        self.assertNotIn("kept_spans", [e[1] for e in admit.QUEUE])
        self.assertNotIn(mem_key(), admit.SIDE)

    def test_fill_outside_capture_retains_nothing(self):
        import admit
        self.trace_on()
        md = Md(standin=False)
        a = hooked(md)
        roads._raw_all(a)                       # (rule_level_ranges_near: no publishing call)
        self.assertEqual(admit._held(), [], "no row list kept on this thread")

    def test_snapshot_failure_clears_the_list(self):
        import admit
        self.trace_on()
        real = roads._raw_memo

        def failing(feats):
            real(feats)
            raise RuntimeError("after the fill")
        a = hooked(Md(standin=True))
        with mock.patch.object(roads, "_raw_memo", failing):
            with self.assertRaises(RuntimeError):
                self.publish(a)
        self.assertEqual(admit._held(), [], "the capture's list cleared on failure")


def load_tool():
    spec = importlib.util.spec_from_file_location(
        "jobtrace_tool_admit", str(Path(HERE).resolve().parents[1] / "tools" / "jobtrace_report.py"))
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


def report_text(tool, recs):
    import io
    out = io.StringIO()
    tool._print("r", tool.analyse(recs), out)
    return out.getvalue()


class Report(unittest.TestCase):
    def test_report_never_prints_zero(self):
        tool = load_tool()
        recs = [{"t": 1, "pid": 7, "run": "r", "seq": 0, "ev": "open"},
                {"t": 2, "pid": 7, "run": "r", "seq": 1, "ev": "stored_other", "admit_seq": 0, "cell": "c",
                 "reason": "fill"}]
        text = report_text(tool, recs)
        self.assertIn(SENTENCE, text)
        low = text.lower()
        for bad in ("stored_short 0", "stored_short: 0", "clean", "closed"):
            self.assertNotIn(bad, low)
        recs.append({"t": 3, "pid": 7, "run": "r", "seq": 2, "ev": "stored_short", "admit_seq": 1, "cell": "c"})
        text = report_text(tool, recs)
        self.assertIn("stored_short 1", text)
        self.assertNotIn(SENTENCE, text)


class Guards(Base):
    def test_golden_healthy_and_bypass_payloads_equal_dev(self):
        """healthy_payload_digests_equal_dev (with the trace off and on)."""
        for on in (False, True):
            with self.subTest(trace=on):
                if on:
                    self.trace_on()
                self.fresh_cache()
                w = hooked(Md(standin=False))
                self.publish(w)
                self.assertEqual(hashlib.sha256(self.stored(w)[1]).hexdigest(), GOLDEN_WHOLE)
                self.fresh_cache()
                b = own_layer()
                self.publish(b)
                self.assertEqual(hashlib.sha256(self.stored(b)[1]).hexdigest(), GOLDEN_BYPASS)
                self.fresh_cache()
                _a2, _md, data, _k = self.silent_chain()
                # (tq440 A re-base: dev's chain persisted the stand-in's facts, GOLDEN_STANDIN; closed, A' after
                # the recovery persists the whole neighbour's, byte for byte)
                self.assertEqual(hashlib.sha256(data).hexdigest(), GOLDEN_WHOLE)
                self.assertNotEqual(hashlib.sha256(data).hexdigest(), GOLDEN_STANDIN)

    def test_golden_facts_key(self):
        """code_key_change_is_the_expected_one: the cellfacts key is the format key (FACTS_FORMAT 70, the switches), the
        same as dev's whatever the code key; the code key's closure holds admit.py."""
        self.assertEqual(roads.FACTS_FORMAT, 70)
        old_sw, old_code = list(revisit._switches), list(revisit._code)
        try:
            revisit._switches[:] = ["s", "s"]
            k1 = roads._facts_key(own_layer(), "ranges", None)
            revisit._code[:] = ["another-code"]
            k2 = roads._facts_key(own_layer(), "ranges", None)
        finally:
            revisit._switches[:], revisit._code[:] = old_sw, old_code
        self.assertEqual(k1, k2, "the code key does not reach the cellfacts key")
        self.assertEqual(k1, GOLDEN_FACTS_KEY)
        closure = revisit.source_closure(SERVER)
        self.assertIn("admit.py", closure)
        for m in ("gradesep.py", "roads.py", "jobtrace.py"):
            self.assertIn(m, closure)

    def test_off_no_import_no_file(self):
        code = ("import sys, os; sys.path.insert(0, %r); sys.path.insert(0, %r)\n"
                "import test_admit as t, roads, jobtrace\n"
                "import unittest\n"
                "r = unittest.TextTestRunner(stream=open(os.devnull, 'w')).run(unittest.defaultTestLoader"
                ".loadTestsFromName('test_admit.FailSilentReuseThenCellfactsWrite.test_part1_the_chain_is_closed'))\n"
                "print(r.wasSuccessful(), jobtrace.ON, 'admit' in sys.modules)\n") % (SERVER, HERE)
        env = {k: v for k, v in os.environ.items() if k not in jobtrace.NAMES}
        with tempfile.TemporaryDirectory() as d:
            got = subprocess.run([sys.executable, "-c", code], env=env, cwd=d, capture_output=True, text=True,
                                 timeout=300)
            self.assertEqual(got.stdout.split()[-3:], ["True", "False", "False"], got.stderr[-2000:])
            self.assertEqual(os.listdir(d), [], "no trace file")

    def test_off_on_same_build_keys_bytes_admission_retries_equal(self):
        def one(on):
            if on:
                self.trace_on()
            else:
                jobtrace.ON = False
            self.fresh_cache()
            f0 = revisit.faults()
            a2, md, data, k = self.silent_chain()
            mem = sorted(repr(x) for x in roads._FACTS_MEM)
            files = sorted(os.path.relpath(os.path.join(dp, n), revisit.CACHE_DIR)
                           for dp, _, ns in os.walk(revisit.CACHE_DIR) for n in ns)
            return k, data, mem, revisit.faults() - f0, len(md.asked), a2.__dict__.get("_ranges_state"), files
        self.assertEqual(one(False), one(True))

    def test_healthy_cold_no_short_event(self):
        ef = self.trace_on()

        def run():
            a = hooked(Md(standin=False))
            self.publish(a)
            b = hooked(Md(standin=False))
            self.fresh_cache()
            self.publish(b)
        self.in_job(run)
        names = [r["ev"] for r in self.admit_events(ef)]
        self.assertNotIn("kept_spans", names)
        self.assertNotIn("reused_spans", names)
        self.assertNotIn("stored_short", names)

    def test_no_emit_and_no_flush_in_hooks_or_drain(self):
        src = open(os.path.join(SERVER, "admit.py"), encoding="utf-8").read()
        self.assertNotIn("flush", src.replace("no flush", ""))
        import ast
        tree = ast.parse(src)
        for fn in [n for n in tree.body if isinstance(n, ast.FunctionDef)]:
            calls = {getattr(c.func, "attr", getattr(c.func, "id", None)) for c in ast.walk(fn) if isinstance(c, ast.Call)}
            if fn.name == "drain":
                self.assertIn("emit", calls)
            else:
                self.assertNotIn("emit", calls, fn.name)
                self.assertNotIn("flush", calls, fn.name)

    def test_writers_are_the_hooked_ones(self):
        """The gradesep keys of _FACTS_MEM: one writer (gradesep._spans_kept), the side table set beside it."""
        writes = []
        for name in sorted(os.listdir(SERVER)):
            if name.endswith(".py"):
                for ln, line in enumerate(open(os.path.join(SERVER, name), encoding="utf-8"), 1):
                    if "_FACTS_MEM[" in line and "=" in line.split("_FACTS_MEM[", 1)[1].split("]", 1)[-1][:3]:
                        writes.append((name, line.strip()))
        gs = [w for w in writes if w[0] == "gradesep.py"]
        self.assertEqual(len(gs), 1, writes)
        src = open(os.path.join(SERVER, "gradesep.py"), encoding="utf-8").read()
        body = src[src.index("def _spans_kept"):src.index("_POOL = None")]
        self.assertIn("SIDE[mk] = rec", body)
        self.assertIn("SIDE.get(mk)", body)
        others = [w for w in writes if w[0] != "gradesep.py"]
        self.assertTrue(all('"gradesep"' not in w[1] for w in others), others)


if __name__ == "__main__":
    unittest.main()
