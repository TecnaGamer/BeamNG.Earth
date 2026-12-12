"""tq518 S5-c (~/bnge-aiops/handoffs/tq510/s5c-design.md): a layer's ranges claim (_cell_ranges) is settled whatever
its making does.

r1 (Failed): an exception between the claim and a state write left the layer "busy" for its life on dev (owned by
nobody: no later reader could tell it from a making in progress). Now the claim's record goes and the state is
"failed": every reader still returns and makes its own rows, as on dev's stuck "busy".

r2 (Wait, BNE_RANGES_WAIT; default off, set on here): a full reader of another thread's "busy" waits for its making
and reads what the serial order reads. Orders are forced with Events (test_tq514_specs_race's), no sleeps; "B is
waiting" is seen through roads._ranges_wait_on. Off: dev's path (Off). Pools: a maker's pool held by its waiters is a
bounded stall, never a hang (Pools)."""
import json
import os
import sys
import threading
import time
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import revisit  # noqa: E402
import roads  # noqa: E402
import roadz  # noqa: E402
from concurrent.futures import ThreadPoolExecutor  # noqa: E402
from test_admit import CID, EAST, Base  # noqa: E402
from test_roads import features  # noqa: E402
from test_tq514_specs_race import home_layer  # noqa: E402

WAIT_S = 30.0       # (a safety bound on the Events only: the order is forced, never timed)


class Boom(Exception):
    pass


def bridge_layer():
    """The adjudication probe's layer: five roads, two bridges (one at a free end: a near row), non-trivial rows."""
    f = features([[(-250.0, 0.0), (250.0, 0.0)], [(-100.0, -200.0), (-100.0, 200.0)],
                  [(150.0, 50.0), (150.0, 250.0)], [(250.0, 0.0), (400.0, 0.0)], [(400.0, 0.0), (460.0, 0.0)]],
                 ["primary", "residential", "residential", "primary", "primary"],
                 flags=[(0, "is_bridge", 0.27, 0.33), (4, "is_bridge")])
    f.__dict__["_bnge_cell"] = CID
    return f


def east_layer():
    """home_layer keyed as the next cell's (a second layer with facts of its own)."""
    f = home_layer()
    f.__dict__["_bnge_cell"] = (str(EAST), "roads", "{}")
    return f


class Facts(Base):
    """test_tq514_specs_race.SpecsRace's fixture: every facts store recorded as (kind, extra, data, thread name)."""
    def setUp(self):
        super().setUp()
        self.stores = []
        real = roads._facts_store

        def rec(feats, kind, extra, data):
            self.stores.append((kind, repr(extra), json.dumps(data, sort_keys=True), threading.current_thread().name))
            return real(feats, kind, extra, data)
        p = mock.patch.object(roads, "_facts_store", rec)
        p.start()
        self.addCleanup(p.stop)
        self.assertIsNotNone(roads._facts_key(home_layer(), "specs", (False, False)),
                             "the fixture: the layer's facts are keyed (revisit on, a cache dir)")

    def kinds(self):
        return sorted({(s[0], s[1]) for s in self.stores})


class Failed(Facts):
    def make_raise(self, lay):
        """level_ranges(lay, 0) with its making raising (in _near_bridge_ends, after _raw_all) -> the exception."""
        def near(feats):
            raise Boom("the making failed")
        with mock.patch.object(roads, "_near_bridge_ends", near):
            with self.assertRaises(Boom):
                roads.level_ranges(lay, 0, _home=False)

    def test_exception_leaves_failed(self):
        """A making that raises leaves the layer "failed" with no claim record (dev: "busy" for ever); a later reader
        returns at once and makes its own row (the serial order's value), the state staying "failed"."""
        lay = home_layer()
        self.make_raise(lay)
        st = lay.__dict__
        self.assertEqual(st.get("_ranges_state"), "failed", "the claim settled: not left busy")
        self.assertNotIn("_ranges_claim", st)
        got = roads.level_ranges(lay, 1, _home=False)
        self.assertEqual(st.get("_ranges_state"), "failed", "terminal for the layer object")
        self.assertNotIn("_ranges_claim", st, "a reader of a failed layer claims nothing")
        self.stores.clear()
        self.fresh_cache()
        ref = home_layer()
        self.assertEqual(got, roads.level_ranges(ref, 1, _home=False), "the reader's own row: the clean value")
        self.assertEqual(ref.__dict__.get("_ranges_state"), "done")

    def test_base_exception_settles(self):
        """KeyboardInterrupt / SystemExit (BaseException) settle it too."""
        lay = home_layer()

        def near(feats):
            raise KeyboardInterrupt
        with mock.patch.object(roads, "_near_bridge_ends", near):
            with self.assertRaises(KeyboardInterrupt):
                roads.level_ranges(lay, 0, _home=False)
        self.assertEqual(lay.__dict__.get("_ranges_state"), "failed")
        self.assertNotIn("_ranges_claim", lay.__dict__)

    def test_clean_making_leaves_no_record(self):
        """A clean making: "done", no claim record, the ranges stored (dev's)."""
        lay = home_layer()
        roads.level_ranges(lay, 0, _home=False)
        self.assertEqual(lay.__dict__.get("_ranges_state"), "done")
        self.assertNotIn("_ranges_claim", lay.__dict__)
        self.assertEqual(self.kinds(), [("ranges", "None")])

    def test_load_only_miss_leaves_loadable(self):
        """A load_only claim that misses: "loadable", no record; the next full reader claims and makes."""
        lay = home_layer()
        roads.raw_level_ranges(lay, 0)
        self.assertEqual(lay.__dict__.get("_ranges_state"), "loadable")
        self.assertNotIn("_ranges_claim", lay.__dict__)
        roads.level_ranges(lay, 0, _home=False)
        self.assertEqual(lay.__dict__.get("_ranges_state"), "done")

    def test_reclaimed_layer_not_settled_by_old_claim(self):
        """invalidate (roadlanes) pops the state and the record while a making runs, and another claim follows: the old
        claimant's settle leaves the new claim's record and state alone."""
        lay = home_layer()
        st = lay.__dict__
        other = [-1, None]

        def near(feats):
            if threading.current_thread().name == "old":
                st.pop("_ranges_state", None)
                st.pop("_ranges_claim", None)
                st["_ranges_state"] = "busy"            # (the new claimant's, held by it)
                st["_ranges_claim"] = other
                raise Boom("the old making failed")
            return real(feats)
        real = roads._near_bridge_ends
        err = []

        def old():
            try:
                roads.level_ranges(lay, 0, _home=False)
            except Boom as e:
                err.append(e)
        with mock.patch.object(roads, "_near_bridge_ends", near):
            t = threading.Thread(target=old, name="old")
            t.start()
            t.join(WAIT_S)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(err), 1)
        self.assertIs(st.get("_ranges_claim"), other)
        self.assertEqual(st.get("_ranges_state"), "busy")


ZERO = {"waits": 0, "wait_s": 0.0, "timeouts": 0, "maker_reads": 0}


class Wait(Facts):
    """The wait on (RANGES_WAIT_S 10 s + the lidar's wait): A (plans_0) makes the layer's ranges, B (plans_1) asks for
    one row. overlap: A held inside its making (at _near_bridge_ends, after _raw_all) until B waits (or, on dev,
    returns); serial: A ends first."""
    WAIT = 10.0

    def setUp(self):
        super().setUp()
        self.stats = dict(ZERO)
        self.progress = threading.Event()
        self.waiting = threading.Event()
        self.waits_seen = []
        real = getattr(roads, "_ranges_wait_on", None)

        def hook(ev, timeout):
            self.waits_seen.append(threading.current_thread().name)
            self.waiting.set()
            self.progress.set()
            return real(ev, timeout)
        for name, v in (("RANGES_WAIT_S", self.WAIT), ("RANGES_STATS", self.stats), ("_ranges_wait_on", hook)):
            p = mock.patch.object(roads, name, v, create=True)
            p.start()
            self.addCleanup(p.stop)

    def reset(self):
        self.stores.clear()
        self.fresh_cache()
        self.stats.update(ZERO)
        self.waiting.clear()
        self.waits_seen.clear()

    def run_orders(self, lay_fn, overlap, ask, b_fn=None, a_fault=False, b_fault=False, a_raise=False,
                   release="progress"):
        """-> dict(seen, a, b, fa, fb, marked, kinds, ranges, specs_by, waited, stats, lay). b_fn(lay, ask): B's read
        (level_ranges by default). a_fault / a_raise: A's making faults / raises (at the hook); b_fault: road specs
        fault in B's thread only (the adjudicator's probe). release: "progress" (A let go once B waits or ends) or
        "b_done" (once B ends)."""
        lay = lay_fn()
        inside, go = threading.Event(), threading.Event()
        self.progress = threading.Event()
        b_done = threading.Event()
        real_near, real_rs = roads._near_bridge_ends, roads._road_specs
        out, err, fa, fb = {}, [], {}, {}
        held = set()

        def near(feats):
            me = threading.current_thread().name
            if me == "plans_0" and me not in held:
                held.add(me)
                if a_fault:
                    revisit.fault(here=True)
                if overlap:
                    inside.set()
                    self.assertTrue(go.wait(WAIT_S), "B never let A go on")
                if a_raise:
                    raise Boom("the making failed")
            return real_near(feats)

        def rs(*a, **k):
            got = real_rs(*a, **k)
            if b_fault and threading.current_thread().name == "plans_1":
                revisit.fault(here=True)
            return got

        def first():
            f0 = revisit.thread_faults()
            try:
                out["a"] = [roads.level_ranges(lay, i, _home=False) for i in range(len(lay))]
            except Boom:
                out["a"] = None
            except BaseException as e:      # (reported by the main thread)
                err.append(e)
            finally:
                fa["n"] = revisit.thread_faults() - f0
                inside.set()

        def second():
            f0 = revisit.thread_faults()
            try:
                out["b"] = (b_fn or (lambda f, i: roads.level_ranges(f, i, _home=False)))(lay, ask)
            except BaseException as e:
                err.append(e)
            finally:
                fb["n"] = revisit.thread_faults() - f0
                b_done.set()
                self.progress.set()
        with mock.patch.object(roads, "_near_bridge_ends", near), mock.patch.object(roads, "_road_specs", rs):
            ta = threading.Thread(target=first, name="plans_0")
            tb = threading.Thread(target=second, name="plans_1")
            ta.start()
            if overlap:
                self.assertTrue(inside.wait(WAIT_S), "A never reached its making")
            else:
                ta.join(WAIT_S)
            seen = lay.__dict__.get("_ranges_state")
            tb.start()
            self.assertTrue((b_done if release == "b_done" else self.progress).wait(WAIT_S))
            go.set()
            ta.join(WAIT_S)
            tb.join(WAIT_S)
        self.assertFalse(ta.is_alive() or tb.is_alive(), "a thread hung")
        self.assertEqual(err, [])
        return dict(seen=seen, a=out["a"], b=out["b"], fa=fa["n"], fb=fb["n"], marked=roads._marked(lay.__dict__),
                    kinds=self.kinds(), ranges=[x[2] for x in self.stores if x[0] == "ranges"],
                    specs_by=sorted({x[3] for x in self.stores if x[0] == "specs"}),
                    nspecs=len([x for x in self.stores if x[0] == "specs"]),
                    waited=list(self.waits_seen), stats=dict(self.stats), lay=lay)

    def both(self, lay_fn, ask, **kw):
        o = self.run_orders(lay_fn, True, ask, **kw)
        self.reset()
        s = self.run_orders(lay_fn, False, ask, **kw)
        self.reset()
        self.assertEqual(o["seen"], "busy", "the fixture: B came while A was making the ranges")
        self.assertEqual(s["seen"], "done")
        return o, s

    def test_overlap_no_specs(self):
        """(flips test_tq514_specs_race.test_busy_reader_stores_specs with the wait on) Both orders store the ranges
        only; in the overlap B waited once, timed out never, and its row is A's (the published list itself)."""
        o, s = self.both(home_layer, 1)
        for name, r in (("overlap", o), ("serial", s)):
            self.assertEqual(r["kinds"], [("ranges", "None")], f"{name}: no specs made")
            self.assertEqual(r["b"], r["a"][1], name)
        self.assertEqual(o["waited"], ["plans_1"])
        self.assertEqual((o["stats"]["waits"], o["stats"]["timeouts"], o["stats"]["maker_reads"]), (1, 0, 0))
        self.assertEqual(s["waited"], [])
        self.assertEqual(o["ranges"], s["ranges"])
        r = self.run_orders(home_layer, True, 1,
                            b_fn=lambda f, i: roads._level_memo(f, [i])[i] is f.__dict__["_rows"].lvl[i])
        self.assertIs(r["b"], True, "B's row is the maker's published list (no row of its own)")

    def test_reader_fault_only(self):
        """The adjudicator's probe: road specs fault in B's thread only. Both orders: A 0 faults, the layer not
        marked, the ranges stored, B 0 faults (dev's overlap: A 4 faults, marked, nothing stored)."""
        o, s = self.both(home_layer, 1, b_fault=True)
        for name, r in (("overlap", o), ("serial", s)):
            self.assertEqual((r["fa"], r["fb"], r["marked"]), (0, 0, False), name)
            self.assertEqual(len(r["ranges"]), 1, name)
        self.assertEqual(o["ranges"], s["ranges"])

    def test_maker_short(self):
        """A's making faults: in both orders B's read replays the fault and B's row is the short side's."""
        o, s = self.both(home_layer, 1, a_fault=True)
        for name, r in (("overlap", o), ("serial", s)):
            short = r["lay"].__dict__["_faulty"]["rows"][0].lvl
            self.assertGreater(r["fb"], 0, f"{name}: the maker's fault replayed in B")
            self.assertEqual(r["b"], short[1], name)
            self.assertEqual(r["ranges"], [], f"{name}: nothing stored")
        self.assertEqual(o["waited"], ["plans_1"])

    def test_nontrivial(self):
        """The probe's bridge layer, every row asked: specs stored by A alone and the same number of times in both
        orders; rows and stored ranges equal."""
        for ask in range(5):
            with self.subTest(ask=ask):
                o, s = self.both(bridge_layer, ask)
                self.assertEqual(o["specs_by"], ["plans_0"])
                self.assertEqual(s["specs_by"], ["plans_0"])
                self.assertEqual(o["nspecs"], s["nspecs"])
                self.assertEqual(o["a"], s["a"])
                self.assertEqual(o["b"], s["b"])
                self.assertEqual(o["b"], s["a"][ask])
                self.assertEqual(o["ranges"], s["ranges"])
                self.assertEqual(len(o["ranges"]), 1)

    def test_exception_wakes_waiter(self):
        """A raises in its making while B waits: B wakes at once (no timeout), the layer "failed" with no record, and
        B makes its own row (the clean value)."""
        roads.RANGES_WAIT_S = 600.0         # (a timeout would hang the test, not pass it)
        r = self.run_orders(home_layer, True, 1, a_raise=True)
        self.assertIsNone(r["a"])
        self.assertEqual(r["waited"], ["plans_1"])
        self.assertEqual((r["stats"]["waits"], r["stats"]["timeouts"]), (1, 0))
        st = r["lay"].__dict__
        self.assertEqual(st.get("_ranges_state"), "failed")
        self.assertNotIn("_ranges_claim", st)
        self.reset()
        ref = home_layer()
        self.assertEqual(r["b"], roads.level_ranges(ref, 1, _home=False))
        self.assertEqual(roads.level_ranges(r["lay"], 0, _home=False), roads.level_ranges(ref, 0, _home=False))
        self.assertEqual(self.waits_seen, [], "a later reader of the failed layer returns at once")

    def test_timeout_fallback(self):
        """The cap patched tiny, A held until B returns: B times out once, makes dev's row, no fault."""
        s = self.run_orders(home_layer, False, 1)
        self.reset()
        with mock.patch.object(roads, "RANGES_WAIT_S", 0.05), mock.patch.object(roadz, "LIDAR_GAPS_WAIT_S", 0.0):
            o = self.run_orders(home_layer, True, 1, release="b_done")
        self.assertEqual(o["waited"], ["plans_1"])
        self.assertEqual((o["stats"]["waits"], o["stats"]["timeouts"]), (1, 1))
        self.assertEqual(o["fb"], 0)
        self.assertEqual(o["b"], s["b"])

    def test_loader_then_waiter(self):
        """A claims load_only (raw_level_ranges) and misses; B waits for it, then claims and makes the ranges."""
        lay = home_layer()
        inside, go = threading.Event(), threading.Event()
        self.progress = threading.Event()
        real = roads._facts_load
        out, err = {}, []

        def load(feats, kind, extra):
            if threading.current_thread().name == "loader" and kind == "ranges":
                inside.set()
                self.assertTrue(go.wait(WAIT_S))
            return real(feats, kind, extra)

        def run(name, fn):
            def body():
                try:
                    out[name] = fn()
                except BaseException as e:
                    err.append(e)
                finally:
                    self.progress.set()
            t = threading.Thread(target=body, name=name)
            t.start()
            return t
        with mock.patch.object(roads, "_facts_load", load):
            ta = run("loader", lambda: roads.raw_level_ranges(lay, 0))
            self.assertTrue(inside.wait(WAIT_S))
            self.assertEqual(lay.__dict__.get("_ranges_state"), "busy")
            tb = run("plans_1", lambda: roads.level_ranges(lay, 1, _home=False))
            self.assertTrue(self.progress.wait(WAIT_S))
            go.set()
            ta.join(WAIT_S)
            tb.join(WAIT_S)
        self.assertFalse(ta.is_alive() or tb.is_alive())
        self.assertEqual(err, [])
        self.assertEqual(self.waits_seen, ["plans_1"])
        self.assertEqual((self.stats["waits"], self.stats["timeouts"]), (1, 0))
        self.assertEqual(lay.__dict__.get("_ranges_state"), "done")
        self.assertEqual([x[3] for x in self.stores if x[0] == "ranges"], ["plans_1"], "B became the maker")

    def test_reentrancy(self):
        """Inside its making the maker asks for a row of its own layer and of another layer another thread is making:
        it waits for neither (two maker reads), and every thread ends."""
        lay, other = home_layer(), east_layer()
        c_in, a_done = threading.Event(), threading.Event()
        real_near = roads._near_bridge_ends
        held, err = set(), []

        def near(feats):
            me = threading.current_thread().name
            if me not in held:
                held.add(me)
                if me == "C":
                    c_in.set()
                    self.assertTrue(a_done.wait(WAIT_S))
                elif me == "A":
                    self.assertTrue(c_in.wait(WAIT_S))
                    try:
                        roads.level_ranges(lay, 0, _home=False)
                        roads.level_ranges(other, 0, _home=False)
                    finally:
                        a_done.set()
            return real_near(feats)

        def body(f):
            try:
                roads.level_ranges(f, 1, _home=False)
            except BaseException as e:
                err.append(e)
        with mock.patch.object(roads, "_near_bridge_ends", near):
            tc = threading.Thread(target=body, args=(other,), name="C")
            tc.start()
            self.assertTrue(c_in.wait(WAIT_S))
            ta = threading.Thread(target=body, args=(lay,), name="A")
            ta.start()
            ta.join(WAIT_S)
            a_done.set()
            tc.join(WAIT_S)
        self.assertFalse(ta.is_alive() or tc.is_alive())
        self.assertEqual(err, [])
        self.assertEqual(self.waits_seen, [])
        self.assertEqual((self.stats["maker_reads"], self.stats["waits"], self.stats["timeouts"]), (2, 0, 0))
        self.assertEqual((lay.__dict__.get("_ranges_state"), other.__dict__.get("_ranges_state")), ("done", "done"))

    def test_two_layer_cross(self):
        """A makes X and reads Y's raw rows inside its making, B makes Y and reads X's: load_only reads never wait,
        both end."""
        x, y = home_layer(), east_layer()
        ins = {"A": threading.Event(), "B": threading.Event()}
        real_near = roads._near_bridge_ends
        held, err = set(), []

        def near(feats):
            me = threading.current_thread().name
            if me in ins and me not in held:
                held.add(me)
                ins[me].set()
                self.assertTrue(ins["B" if me == "A" else "A"].wait(WAIT_S))
                roads.raw_level_ranges(y if me == "A" else x, 0)
                roads._raw_memo(y if me == "A" else x)
            return real_near(feats)

        def body(f):
            try:
                [roads.level_ranges(f, i, _home=False) for i in range(len(f))]
            except BaseException as e:
                err.append(e)
        with mock.patch.object(roads, "_near_bridge_ends", near):
            ta = threading.Thread(target=body, args=(x,), name="A")
            tb = threading.Thread(target=body, args=(y,), name="B")
            ta.start()
            tb.start()
            ta.join(WAIT_S)
            tb.join(WAIT_S)
        self.assertFalse(ta.is_alive() or tb.is_alive())
        self.assertEqual(err, [])
        self.assertEqual(self.waits_seen, [])
        self.assertEqual(self.stats, ZERO)

    def test_settled_record_never_waited(self):
        """A copy of the layer's dict taken mid-making ("busy" and the shared record): once the maker settles, a
        reader of the copy returns at once (the record says settled), no timeout."""
        roads.RANGES_WAIT_S = 600.0
        lay = home_layer()
        copy = {}
        real_near = roads._near_bridge_ends

        def near(feats):
            copy.update(feats.__dict__)
            return real_near(feats)
        with mock.patch.object(roads, "_near_bridge_ends", near):
            roads.level_ranges(lay, 0, _home=False)
        self.assertEqual(copy.get("_ranges_state"), "busy")
        twin = home_layer()
        twin.__dict__.update(copy)
        roads.level_ranges(twin, 1, _home=False)
        self.assertEqual(self.waits_seen, [])

    def test_wait_values(self):
        """Codex r1 P2-2: BNE_RANGES_WAIT=10000000000 parsed, then Event.wait raised OverflowError before B had a row.
        A number past an hour is an hour; a non-finite, negative or unreadable one is off (as garbage was); the
        effective cap (the lidar's wait added, itself huge, infinite or NaN) is an hour at most. B, waiting with each
        while A is held, gets A's row with no error and no timeout."""
        env = roads._ranges_wait_env
        self.assertEqual(env("10000000000"), 3600.0)
        self.assertEqual(env("3600.5"), 3600.0)
        self.assertEqual((env("on"), env("1"), env("2.5"), env(" 7 ")), (10.0, 10.0, 2.5, 7.0))
        for v in (None, "", "off", "0", "-5", "-inf", "nan", "NaN", "inf", "1e400", "garbage", "10s"):
            self.assertEqual(env(v), 0.0, v)
        for wait, lid in ((env("10000000000"), 8.0), (1e10, 0.0), (10.0, 1e10), (10.0, float("inf")),
                          (10.0, float("nan")), (10.0, -5.0)):
            with self.subTest(wait=wait, lid=lid):
                self.reset()
                with mock.patch.object(roads, "RANGES_WAIT_S", wait), mock.patch.object(roadz, "LIDAR_GAPS_WAIT_S", lid):
                    o = self.run_orders(home_layer, True, 1)
                self.assertEqual(o["waited"], ["plans_1"])
                self.assertEqual((o["stats"]["waits"], o["stats"]["timeouts"]), (1, 0))
                self.assertEqual(o["b"], o["a"][1])

    def test_cancel_ends_wait(self):
        """Codex r1 P3: a waiter whose job is cancelled (a teleport left its place: xproc's cancel check, which asks
        v2host's job flag too) stops waiting within a slice (RANGES_WAIT_SLICE_S) and raises pools.Abandoned, as
        xproc.once does; A held meanwhile (dev's code: it waited its whole cap, then made its own row)."""
        import pools
        import xproc

        def b(f, i):
            xproc.set_thread_cancel(lambda: True)
            try:
                roads.level_ranges(f, i, _home=False)
                return "row"
            except pools.Abandoned:
                return "abandoned"
            finally:
                xproc.set_thread_cancel(None)
        with mock.patch.object(roads, "RANGES_WAIT_S", 3.0), mock.patch.object(roadz, "LIDAR_GAPS_WAIT_S", 0.0), \
                mock.patch.object(roads, "RANGES_WAIT_SLICE_S", 0.05, create=True):
            t0 = time.monotonic()
            o = self.run_orders(home_layer, True, 1, b_fn=b, release="b_done")
            took = time.monotonic() - t0
        self.assertEqual(o["b"], "abandoned")
        self.assertEqual(o["waited"], ["plans_1"])
        self.assertEqual((o["stats"]["waits"], o["stats"]["timeouts"]), (1, 0))
        self.assertLess(took, 2.5, "the cancel seen within a slice, not at the cap")


class Off(Wait):
    """BNE_RANGES_WAIT off (the default): dev's path. No record or Event, a busy reader makes its own row (and the
    specs: test_tq514_specs_race pins that), nothing counted."""
    WAIT = 0.0

    def test_off_no_record(self):
        seen = []
        real_near = roads._near_bridge_ends

        def near(feats):
            seen.append("_ranges_claim" in feats.__dict__)
            return real_near(feats)
        lay = home_layer()
        with mock.patch.object(roads, "_near_bridge_ends", near):
            roads.level_ranges(lay, 0, _home=False)
        self.assertEqual(seen, [False], "no claim record with the wait off")
        self.reset()
        o = self.run_orders(home_layer, True, 1)
        self.assertEqual(o["waited"], [])
        self.assertEqual(o["stats"], ZERO)
        self.assertIn("specs", [k for k, _e in o["kinds"]], "dev's busy reader: its specs")

    def test_off_exception_failed(self):
        lay = home_layer()

        def near(feats):
            raise Boom("x")
        with mock.patch.object(roads, "_near_bridge_ends", near):
            with self.assertRaises(Boom):
                roads.level_ranges(lay, 0, _home=False)
        self.assertEqual(lay.__dict__.get("_ranges_state"), "failed")
        self.assertNotIn("_ranges_claim", lay.__dict__)

    def test_off_fast_gap_owner_keeps_its_row(self):
        """Codex r1 P2-1: BNE_FAST_GAP on (RANGE_OWNERS), the wait off, the making raises once (in _near_bridge_ends);
        the same thread then reads the bridge row twice. dev (the layer stuck "busy", this thread its owner): the first
        read makes the row and keeps it in the memo, the second reads it there. "failed" keeps the owner's right to
        keep it: the same builds and facts-lock holds as dev's (r1: built twice, 9 holds against dev's 6)."""
        lay = bridge_layer()
        n = {"near": 0, "locks": 0}
        built = []
        real_near, real_made, real_lock = roads._near_bridge_ends, roads._level_rows_made, roads._FACTS_LOCK

        def near(feats):
            n["near"] += 1
            if n["near"] == 1:
                raise Boom("the making failed once")
            return real_near(feats)

        def made(feats, idx):
            built.append(list(idx))
            return real_made(feats, idx)

        class Counting:
            def __enter__(self):
                n["locks"] += 1
                return real_lock.__enter__()

            def __exit__(self, *a):
                return real_lock.__exit__(*a)

        with mock.patch.object(roads, "RANGE_OWNERS", True), mock.patch.object(roads, "_near_bridge_ends", near), \
                mock.patch.object(roads, "_level_rows_made", made), mock.patch.object(roads, "_FACTS_LOCK", Counting()):
            with self.assertRaises(Boom):
                roads.level_ranges(lay, 0, _home=False)
            locks_fail = n["locks"]
            a = roads.level_ranges(lay, 0, _home=False)
            b = roads.level_ranges(lay, 0, _home=False)
        locks_reads = n["locks"] - locks_fail
        print("tq518 P2-1 witness: builds %r, facts-lock holds %d in the failed making, %d in the two reads"
              % (built, locks_fail, locks_reads))
        self.assertIn(lay.__dict__.get("_ranges_state"), ("busy", "failed"))     # (dev's, this tree's)
        self.assertEqual(a, b)
        self.assertTrue(any(k == "bridge" for _s, _e, k in a), a)
        self.assertEqual((built, locks_fail, locks_reads), ([[0]], 6, 6), "dev's: one build, its facts-lock holds")

    # (the Wait tests that need the wait on are not Off's)
    test_overlap_no_specs = test_reader_fault_only = test_maker_short = test_nontrivial = None
    test_exception_wakes_waiter = test_timeout_fallback = test_loader_then_waiter = test_reentrancy = None
    test_two_layer_cross = test_settled_record_never_waited = test_wait_values = test_cancel_ends_wait = None


class Pools(Wait):
    """Coordinator's starvation witness: every slot of a pool is held by readers waiting for a maker whose making needs
    a task of that same pool (queued behind them). No deadlock: the waiters time out (the cap patched short), make
    their own rows (dev's), the slots free, the maker's task runs and the making ends."""
    WAIT = 1.0

    def test_pool_held_by_waiters(self):
        lay = home_layer()
        k = 3
        pool = ThreadPoolExecutor(k, thread_name_prefix="tq518-pool")
        self.addCleanup(pool.shutdown, wait=False)
        self.progress = threading.Event()
        real_near = roads._near_bridge_ends
        inside, sub_ran = threading.Event(), threading.Event()
        held, err, futs = set(), [], []

        def near(feats):
            me = threading.current_thread().name
            if me == "maker" and me not in held:
                held.add(me)
                inside.set()
                end = time.monotonic() + WAIT_S     # (every slot's reader waiting: seen through the hook)
                while len(set(self.waits_seen)) < k and time.monotonic() < end and not (futs and all(f.done() for f in futs)):
                    self.progress.wait(0.5)
                    self.progress.clear()
                self.assertEqual(len(set(self.waits_seen)), k, "every pool slot holds a waiting reader")
                fut = pool.submit(sub_ran.set)  # (the maker's own task, queued behind the waiters)
                fut.result(WAIT_S)
            return real_near(feats)

        def maker():
            try:
                roads.level_ranges(lay, 0, _home=False)
            except BaseException as e:
                err.append(e)
        with mock.patch.object(roads, "_near_bridge_ends", near), mock.patch.object(roadz, "LIDAR_GAPS_WAIT_S", 0.0):
            tm = threading.Thread(target=maker, name="maker")
            tm.start()
            self.assertTrue(inside.wait(WAIT_S))
            futs.extend(pool.submit(roads.level_ranges, lay, i % len(lay), _home=False) for i in range(k))
            rows = [f.result(WAIT_S) for f in futs]
            tm.join(WAIT_S)
        self.assertFalse(tm.is_alive(), "the maker hung")
        self.assertEqual(err, [])
        self.assertTrue(sub_ran.is_set())
        # (under load the first waiters may time out and free their slots before the last one is still parked: the
        # maker's task then runs and the making ends, and that waiter is released by "done", not by its cap: so at
        # least one waiter timed out (the stall is bounded by the cap), and not every one has to)
        self.assertEqual(self.stats["waits"], k)
        self.assertTrue(1 <= self.stats["timeouts"] <= k, "a bounded stall: the waiters timed out, not hung")
        self.reset()
        ref = home_layer()
        self.assertEqual(rows, [roads.level_ranges(ref, i % len(ref), _home=False) for i in range(k)])
        self.assertEqual(lay.__dict__.get("_ranges_state"), "done")

    test_overlap_no_specs = test_reader_fault_only = test_maker_short = test_nontrivial = None
    test_exception_wakes_waiter = test_timeout_fallback = test_loader_then_waiter = test_reentrancy = None
    test_two_layer_cross = test_settled_record_never_waited = test_wait_values = test_cancel_ends_wait = None


if __name__ == "__main__":
    import unittest
    unittest.main()
