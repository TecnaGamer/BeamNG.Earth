"""tq481 (tq456 slice C, C2a: the rules kernel's inputs): failing-first tests. Each FAILS on the C1+ base 005ce0726 and
passes with C2a: the kernel's inputs made short are never kept shared (_structure_w, _level_layer, _near_bridge_ends);
a short call never runs rules on the shared LevelLayer; a transient short lidar fit sets no _lidar_rule (gap_answers
says which keys were short); the _level_layer tuple carries _raw_flat's own triple (no window between two keys)."""
import copy
import json
import os
import sys
import tempfile
import threading
from types import SimpleNamespace
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import fast  # noqa: E402
import mapcells  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import roadz  # noqa: E402
import test_gradesep_kept as gk  # noqa: E402
from test_admit import Base  # noqa: E402

fast.require(185, "LevelLayer")


def norm(rows):
    return [[(float(a), float(b), str(k)) for a, b, k in row] for row in rows]


def clean_east():
    return gk.east_layer(["nb_other", "ca1"], {1: [(0.6, 0.62, "bridge")]})


def layer():
    """A one-feature far layer whose raw row 0 has a bridge (bridges [0])."""
    return gk.far_layer(gk.FarMd(clean_east()))


def faulting(real):
    """real, with a fault in the calling thread first (a short input read inside a making)."""
    def fn(*a, **k):
        revisit.fault(here=True)
        return real(*a, **k)
    return fn


def counting(real, calls):
    def fn(*a, **k):
        calls.append(1)
        return real(*a, **k)
    return fn


def in_thread(fn):
    """fn() in another thread with its own scope: (value, scope) or the error raised."""
    out = {}

    def run():
        try:
            with revisit.scope() as b:
                out["v"] = fn()
            out["b"] = b
        except BaseException as e:      # (reported by the caller)
            out["err"] = e
    t = threading.Thread(target=run, name="tq481-reader")
    t.start()
    t.join(30)
    if "err" in out:
        raise out["err"]
    return out["v"], out["b"]


class KernelInputs(Base):
    def test_structure_widths_short_not_shared(self):
        """_structure_widths made on a short _spec_inputs: the caller gets them filled, the shared arrays stay unmade,
        the next reader gets the short pair with its fault (not made again)."""
        lay = layer()
        st = lay.__dict__
        with mock.patch.object(roads, "_spec_inputs", faulting(roads._spec_inputs)):
            with revisit.scope() as b1:
                sk, sw = roads._structure_widths(lay, [0])
        self.assertGreater(b1.n, 0, "the fixture: the making faulted")
        self.assertNotEqual(int(sk[0]), 0, "the caller's widths are filled")
        self.assertEqual(int(st["_structure_w"][0][0]), 0, "a short width written into the shared arrays")
        calls = []
        with mock.patch.object(roads, "_spec_inputs", counting(roads._spec_inputs, calls)):
            (sk2, sw2), b2 = in_thread(lambda: roads._structure_widths(lay, [0]))
        self.assertEqual(calls, [], "the second reader made them again")
        self.assertFalse(revisit.saveable(b2), "the second reader of a short pair read it complete")
        self.assertEqual(int(sk2[0]), int(sk[0]))
        self.assertTrue(np.array_equal(sw2[:1], sw[:1], equal_nan=True))

    def test_structure_widths_clean_shared(self):
        """The clean path as dev: the shared arrays filled in place, no fault."""
        lay = layer()
        with revisit.scope() as b:
            sk, sw = roads._structure_widths(lay, [0])
        self.assertTrue(revisit.saveable(b))
        self.assertIs(sk, lay.__dict__["_structure_w"][0])
        self.assertNotEqual(int(sk[0]), 0)

    def test_level_layer_short_not_shared(self):
        """_level_layer made on short raw ranges is not kept shared; _near_bridge_ends read after it replays the fault
        and is not kept shared either."""
        lay = layer()
        st = lay.__dict__
        with mock.patch.object(roads, "_ranges_flat", faulting(roads._ranges_flat)):
            with revisit.scope() as b1:
                roads._level_layer(lay)
        self.assertGreater(b1.n, 0, "the fixture: the making faulted")
        self.assertNotIn("_level_layer", st, "a LevelLayer made on short ranges kept shared")
        calls, built = [], []
        with mock.patch.object(roads, "_ranges_flat", counting(roads._ranges_flat, calls)), \
                mock.patch.object(fast._ef, "LevelLayer", counting(fast._ef.LevelLayer, built)):
            _tup, b3 = in_thread(lambda: roads._level_layer(lay))
            _near, b2 = in_thread(lambda: roads._near_bridge_ends(lay))
        self.assertFalse(revisit.saveable(b3), "the short LevelLayer's second reader read it complete")
        self.assertFalse(revisit.saveable(b2), "near read off a short LevelLayer as complete")
        self.assertNotIn("_near_bridge_ends", st, "near made on a short LevelLayer kept shared")
        self.assertEqual(calls, [], "the short LevelLayer made again")
        self.assertEqual(built, [], "the short LevelLayer built again (native)")

    def test_level_layer_rule_replayed(self):
        """A LevelLayer made on the layer's own lidar rule (no mark, D1): its readers replay the rule (the near making
        after it ends "lidar-rule" only through that replay) and nothing on it is kept shared."""
        lay = layer()
        st = lay.__dict__
        st["_lidar_rule"] = True
        real = roads._ranges_flat

        def on_rule(*a, **k):
            revisit.fault(lidar=True)
            return real(*a, **k)
        with mock.patch.object(roads, "_ranges_flat", on_rule):
            with revisit.scope() as b1:
                roads._level_layer(lay)
        self.assertGreater(b1.lidar, 0, "the fixture: made on the rule")
        self.assertFalse(roads._marked(st), "the fixture: the rule does not mark (D1)")
        self.assertNotIn("_level_layer", st, "a LevelLayer made on the rule kept shared")
        built = []
        with mock.patch.object(fast._ef, "LevelLayer", counting(fast._ef.LevelLayer, built)):
            _near, b2 = in_thread(lambda: roads._near_bridge_ends(lay))
        self.assertGreater(b2.lidar, 0, "the LevelLayer read off the short side did not replay its rule")
        self.assertNotIn("_near_bridge_ends", st, "near made on a rule LevelLayer kept shared")
        self.assertEqual(built, [], "the rule LevelLayer built again (native)")
        self.assertFalse(roads._marked(st))

    def test_bridges_from_the_triple(self):
        """The bridges come from the very ranges the LevelLayer is built of: one snapshot, even when the rows read
        separately say otherwise (rows replaced between two reads)."""
        lay = layer()
        real = roads._raw_flat

        def newer(f):                       # (a newer snapshot: no bridge range left)
            off, rng, kinds = real(f)
            return off, rng, np.where(kinds == 1, 3, kinds).astype(np.int8)
        with mock.patch.object(roads, "_raw_flat", newer):
            tup = roads._level_layer(lay)
        self.assertEqual([i for i, rr in enumerate(roads._raw_all(lay)) if any(r[2] == "bridge" for r in rr)], [0],
                         "the fixture: the rows have a bridge")
        self.assertEqual(list(tup[1]), [], "bridges taken from another snapshot than the LevelLayer's ranges")

    def test_level_layer_tuple_and_window(self):
        """The tuple carries _raw_flat's own triple (one snapshot), its bridges from the same; a reader of _raw_flat
        and _near_bridge_ends in another thread inside the _level_layer making raises nothing."""
        lay = layer()
        real = roads._raw_flat
        seen = {}

        def raw_flat(f):
            got = real(f)
            if "busy" not in seen:          # (once: the reader's own making reads it too)
                seen["busy"] = True
                seen["near"] = in_thread(lambda: (roads._raw_flat(f), roads._near_bridge_ends(f)))[0]
            return got
        with mock.patch.object(roads, "_raw_flat", raw_flat):
            tup = roads._level_layer(lay)
        self.assertIn("near", seen)
        flat = roads._raw_flat(lay)
        self.assertEqual(len(tup), 5, "(layer, bridges, off, rng, kinds)")
        for k in range(3):
            self.assertIs(tup[2 + k], flat[k], "the tuple's triple is _raw_flat's own")
        self.assertEqual(tup[1], [0])
        raw = roads._raw_all(lay)
        self.assertEqual(tup[1], [i for i, rr in enumerate(raw) if any(r[2] == "bridge" for r in rr)])


class Spy:
    """A LevelLayer whose rules calls are counted (near and lidar_lines forwarded)."""

    def __init__(self, real):
        self.real, self.rules_calls = real, 0

    def rules(self, *a):
        self.rules_calls += 1
        return self.real.rules(*a)

    def near(self):
        return self.real.near()

    def lidar_lines(self, *a):
        return self.real.lidar_lines(*a)


class SharedLayerRules(Base):
    """A _level_steps call whose inputs were read short runs rules on a twin, never on the shared LevelLayer (its
    state is every later reader's)."""

    def setup_spy(self):
        lay = layer()
        st = lay.__dict__
        tup = roads._level_layer(lay)
        self.assertIs(st.get("_level_layer"), tup, "the fixture: the clean layer kept")
        spy = Spy(tup[0])
        st["_level_layer"] = (spy,) + tuple(tup[1:])
        raw0 = list(roads._raw_all(lay)[0])
        return lay, spy, raw0

    def short_then_clean(self, patch, steps=roads._STEP_SKEW):
        lay, spy, raw0 = self.setup_spy()
        with mock.patch.object(roads, patch, faulting(getattr(roads, patch))):
            with revisit.scope() as b1:
                short = roads._level_steps(lay, [0], [raw0], steps)
        self.assertGreater(b1.n, 0, "the fixture: the call's inputs were short")
        self.assertEqual(spy.rules_calls, 0, "a short call ran rules on the shared LevelLayer")
        return lay, spy, raw0, short

    def test_short_specs(self):
        lay, spy, raw0, short = self.short_then_clean("_road_specs_kept")
        with revisit.scope() as b:
            clean = roads._level_steps(lay, [0], [raw0], roads._STEP_SKEW)
        self.assertEqual(spy.rules_calls, 1, "a clean call runs rules on the shared LevelLayer")
        self.assertTrue(revisit.saveable(b))
        self.assertEqual(norm(short), norm(clean))

    def test_short_widths(self):
        lay, spy, raw0, short = self.short_then_clean("_spec_inputs")
        self.assertFalse(lay.__dict__.get("_structure_w_bridges"), "bridges' widths said made from a short making")
        self.assertEqual(int(lay.__dict__["_structure_w"][0][0]), 0, "a short width in the shared arrays")
        lay2, spy2, _raw = self.setup_spy()
        clean = roads._level_steps(lay2, [0], [raw0], roads._STEP_SKEW)
        self.assertEqual(norm(short), norm(clean))

    def test_marked_layer(self):
        lay, spy, raw0 = self.setup_spy()
        roads._mark(lay.__dict__)
        with revisit.scope() as b:
            roads._level_steps(lay, [0], [raw0], roads._STEP_SKEW | roads._STEP_GAPS)
        self.assertEqual(spy.rules_calls, 0, "a marked layer's call ran rules on the shared LevelLayer")
        self.assertGreater(b.n, 0, "a marked layer's call read complete")


class CleanBytes(Base):
    def test_clean_rules_bytes(self):
        """A clean layer's rules output, byte for byte, as dev's _level_steps made it (its LevelLayer built from
        _raw_all, the bridges enumerated from the rows, rules on that layer)."""
        steps = roads._STEP_SKEW | roads._STEP_GAPS | roads._STEP_PORTAL
        lay = layer()
        raw = [list(r) for r in roads._raw_all(lay)]
        idx = list(range(len(lay)))
        with revisit.scope() as b:
            new = roads._level_steps(lay, idx, raw, steps)
        self.assertTrue(revisit.saveable(b))
        dev = layer()
        draw = [list(r) for r in roads._raw_all(dev)]
        self.assertEqual(norm(draw), norm(raw), "the fixture: the same rows")
        ll = np.ascontiguousarray(dev.lonlat, np.float64)
        dlay = fast._ef.LevelLayer(ll if ll.ndim == 2 else ll.reshape(-1, 2),
                                   np.ascontiguousarray(dev.coord_off, np.int64),
                                   np.ascontiguousarray(dev.ring_off, np.int64),
                                   np.ascontiguousarray(dev.part_off, np.int64), *roads._ranges_flat(draw))
        bridges = [i for i, rr in enumerate(draw) if any(r[2] == "bridge" for r in rr)]
        specs = roads._road_specs_kept(dev)
        roads._structure_widths(dev, bridges)
        sk, sw = roads._structure_widths(dev, idx)
        old = roads._ranges_lists(*dlay.rules(roads._spec_mask(dev, specs), roads._spec_widths(dev, specs), sk, sw,
                                              np.asarray(idx, np.int64), *roads._ranges_flat(draw),
                                              np.zeros(0, np.int64), np.zeros((0, 4)), steps,
                                              roads._level_prm()))
        flat = lambda rows: np.asarray([(a, b) for row in rows for a, b, _k in row], np.float64).tobytes()
        self.assertEqual([[k for _a, _b, k in row] for row in new], [[k for _a, _b, k in row] for row in old])
        self.assertEqual(flat(new), flat(old))


class Answers(dict):
    """gap_answers' answer with its short keys (roadz.GapAnswers' shape)."""
    short = frozenset()


class Prov:
    """A roadz.PROVIDER whose gap_answers answers every key with gaps (None: the rule; short: a short fit's)."""
    enabled = lidar = True

    def __init__(self, gaps=None, short=False, raises=False):
        self.gaps, self.short, self.raises, self.calls = gaps, short, raises, 0

    def gap_answers(self, keys):
        self.calls += 1
        if self.raises:
            raise RuntimeError("tq481 fixture")
        out = Answers({k: self.gaps for k in keys})
        if self.gaps is None:
            revisit.fault(lidar=True)       # (gap_answers: the rule, a lidar fault)
        if self.short:
            out.short = frozenset(keys)
        return out


class LidarAnswers(Base):
    def answers(self, prov):
        lay = layer()
        lon, lat = (float(v) for v in np.asarray(lay.lonlat, np.float64).reshape(-1, 2)[0])
        line = np.array([[lon, lat], [lon + 1e-4, lat]])
        cands = [(str(lay.ids[0]), line, 3.0)]
        roads.LIDAR_GAPS_ON = True              # (Base puts it back)
        self.patches = [mock.patch.object(roadz, "PROVIDER", prov),
                        mock.patch.object(roads, "lidar_gap_candidates", lambda f: cands),
                        mock.patch.object(roads, "_lidar_cell", lambda cid: ["lidar"])]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.assertIsNotNone(lay.__dict__.get("_bnge_cell"), "the fixture: a cell")
        with revisit.scope() as b:
            got = roads._lidar_answers(lay)
        return lay, got, b

    def test_transient_short_fit(self):
        """A short fit (gap_answers' .short) is not the session's rule: no _lidar_rule, an ordinary fault, the answer
        not kept shared (the next reader replays it)."""
        prov = Prov(gaps=None, short=True)
        lay, got, b = self.answers(prov)
        st = lay.__dict__
        self.assertEqual(got, {})
        self.assertNotIn("_lidar_rule", st, "a transient short fit set the layer's lidar rule")
        self.assertGreater(b.n, 0, "a short fit's answer read complete")
        self.assertNotIn("_lidar_answers", st, "a short fit's answer kept shared")
        self.assertTrue(roads._marked(st))
        _v, b2 = in_thread(lambda: roads._lidar_answers(lay))
        self.assertFalse(revisit.saveable(b2), "the next reader read the short answer complete")
        self.assertEqual(prov.calls, 1, "the short answer replayed, not asked again")

    def test_session_rule(self):
        """The session's rule (None, not short): _lidar_rule set and the answer kept, as dev."""
        lay, got, b = self.answers(Prov(gaps=None))
        st = lay.__dict__
        self.assertTrue(st.get("_lidar_rule"))
        self.assertIs(st.get("_lidar_answers"), got)
        self.assertGreater(b.lidar, 0)
        self.assertFalse(roads._marked(st), "D1: the layer's own lidar rule does not mark it")

    def test_answer_kept(self):
        lay, got, b = self.answers(Prov(gaps=[]))
        self.assertTrue(revisit.saveable(b))
        self.assertIs(lay.__dict__.get("_lidar_answers"), got)

    def test_error_not_kept(self):
        """gap_answers raising: {} (the rule's ranges) for this reader, faulted, not kept shared."""
        lay, got, b = self.answers(Prov(raises=True))
        self.assertEqual(got, {})
        self.assertGreater(b.n, 0, "an error's {} read complete")
        self.assertNotIn("_lidar_answers", lay.__dict__, "an error's {} kept shared")
        self.assertNotIn("_lidar_rule", lay.__dict__)


def _session(on):
    """revisit's frozen endpoint session set to on (test_endpoint_session's)."""
    return mock.patch.multiple(revisit, _endpoint=[(on, None)], _switches=[], _code=[])


class GapAnswersShort(Base):
    def rz(self, d):
        from collections import OrderedDict
        rz = roadz.RoadZ.__new__(roadz.RoadZ)
        rz._lock, rz._mem, rz._cell_locks = threading.Lock(), OrderedDict(), {}
        rz.stats = {"cells": 0, "seconds": 0.0}
        rz._enu, rz._off, rz._dropped, rz.dir = OrderedDict(), {}, set(), d
        return rz

    def ask(self, d, dec, during=None, holder=None):
        """gap_answers([key]) of a short fit (its _lidar faults in the build thread; during() run inside it)."""
        key = mapcells.CellKey(14, 1, 2)
        rz = self.rz(d)
        if holder is not None:
            holder["rz"] = rz
        lines = roadz.Lines.build([], corrected=True)
        lines.gaps = [("w1", (0.0, 0.0), (0.001, 0.001))]

        def lidar(k):
            revisit.fault(here=True)
            if during is not None:
                during()
            return lines
        with _session(True), mock.patch.object(rz, "_path", return_value=None), \
                mock.patch.object(rz, "lidar_sources", return_value=["lidar"], create=True), \
                mock.patch.object(rz, "_decision", return_value=dec, create=True), \
                mock.patch.object(roadz, "prefetched", return_value=False), \
                mock.patch.object(rz, "_lidar", side_effect=lidar):
            with revisit.scope() as b:
                got = rz.gap_answers([key])
        return key, got, b

    def test_short_keys_said(self):
        """roadz.gap_answers says which keys a short fit answered (.short); the answer itself stays None."""
        with tempfile.TemporaryDirectory() as d:
            key, got, b = self.ask(d, None)
        self.assertIsNone(got[key])
        self.assertIn(key, getattr(got, "short", ()), "a short fit's key not said short")
        self.assertEqual(set(getattr(got, "short", ())), {key})
        self.assertGreater(b.lidar, 0)

    def test_decision_evicted_after_check(self):
        """The decision file seen, then gone (evicted / unreadable) before it is read: no committed decision, so the
        None is this short fit's own (.short), and no new decision is written for it."""
        with tempfile.TemporaryDirectory() as d:
            dec = os.path.join(d, "lidar_14_1_2.json")
            real, fit = os.path.exists, []         # (seen there once the fit has run)
            with mock.patch.object(os.path, "exists", lambda q: True if q == dec and fit else real(q)):
                key, got, b = self.ask(d, dec, during=lambda: fit.append(1))
            self.assertFalse(real(dec), "a decision written for a short fit")
        self.assertIsNone(got[key])
        self.assertIn(key, getattr(got, "short", ()), "a failed decision read taken for the session's rule")

    def test_decision_evicted_before_decide(self):
        """The decision seen at the check, evicted before xproc.decide looks: no new null written, the short fit's."""
        with tempfile.TemporaryDirectory() as d:
            dec = os.path.join(d, "lidar_14_1_2.json")
            real, seen, fit = os.path.exists, [], []

            def exists(q):
                if q == dec and fit and not seen:   # (the first look once the fit has run: there; then gone)
                    seen.append(1)
                    return True
                return real(q)
            with mock.patch.object(os.path, "exists", exists):
                key, got, b = self.ask(d, dec, during=lambda: fit.append(1))
            self.assertFalse(real(dec), "a short fit wrote the session's rule")
        self.assertIn(key, getattr(got, "short", ()))

    def test_same_process_decision_not_short(self):
        """This process's own decision for the cell (another call's, in _off) made while the fit ran: the session's."""
        with tempfile.TemporaryDirectory() as d:
            holder = {}

            def decided():
                holder["rz"]._off[("gapans", "lidar", "14/1/2")] = None
            key, got, b = self.ask(d, None, during=decided, holder=holder)
        self.assertIsNone(got[key])
        self.assertNotIn(key, getattr(got, "short", ()), "this process's committed rule said short")

    def test_committed_rule_not_short(self):
        """Another process commits the session's rule (gaps null) while this short fit runs: gap_answers takes that
        decision (None), and it is the session's rule, not a short fit's (not in .short: no ordinary fault, no mark)."""
        with tempfile.TemporaryDirectory() as d:
            dec = os.path.join(d, "lidar_14_1_2.json")

            def commit():
                with open(dec, "w", encoding="utf-8") as fh:
                    json.dump({"gaps": None}, fh)
            key, got, b = self.ask(d, dec, during=commit)
            self.assertTrue(os.path.exists(dec), "the fixture: the decision committed")
        self.assertIsNone(got[key])
        self.assertNotIn(key, getattr(got, "short", ()), "a committed rule said short")
        self.assertGreater(b.lidar, 0, "the session's rule faults lidar")
        self.assertEqual(b.n, 0, "an ordinary fault for the session's rule")


class CopyProv(Prov):
    """Prov whose first gap_answers takes a join copy of the layer first (before the rule's flag is set) and runs
    on_ask() (another reader started inside the lidar wait)."""

    def __init__(self, lay, box, on_ask=None, **k):
        super().__init__(**k)
        self.lay, self.box, self.on_ask = lay, box, on_ask

    def gap_answers(self, keys):
        if "c" not in self.box:
            self.lay.__dict__.setdefault("_bnge_short", [None])     # (mapdata._joined: the mark's holder)
            self.box["c"] = copy.copy(self.lay)
            if self.on_ask is not None:
                self.on_ask()
        return super().gap_answers(keys)


class SpyLock:
    """The layer's answers lock, saying whether the reader thread (tq481-t2) went in (past the first cache check)."""

    def __init__(self, box):
        self.lock, self.box = threading.Lock(), box

    def __enter__(self):
        if threading.current_thread().name == "tq481-t2":
            self.box["t2_locked"] = True
            self.box["at_lock"].set()
        self.lock.acquire()
        return self

    def __exit__(self, *a):
        self.lock.release()
        return False


class CachedRuleAnswer(Base):
    """A reader that hits the layer's cached lidar answer made on the session's rule builds on the rule: it replays
    the rule's lidar fault, so its rows are not shared clean (a join copy taken before the flag would read them as
    clean and key bridge_specs through its cell) (adjudication2 sec. 5; FAILS on 005ce0726 and 12eaf2214)."""

    def run_owner(self, start_reader_in_ask):
        lay = layer()
        st = lay.__dict__
        box = {"at_lock": threading.Event()}
        st["_lidar_answers_lock"] = SpyLock(box)    # (which cache-hit branch the reader takes)
        lon, lat = (float(v) for v in np.asarray(lay.lonlat, np.float64).reshape(-1, 2)[0])
        cands = [(str(lay.ids[0]), np.array([[lon, lat], [lon + 1e-4, lat]]), 3.0)]
        roads.LIDAR_GAPS_ON = True              # (Base puts it back)

        def t2():
            with revisit.scope() as bt:
                roads.level_ranges(lay, 0, _home=False)
            box["bt"] = bt

        def start_t2():
            t = threading.Thread(target=t2, name="tq481-t2")
            t.start()
            box["t2"] = t
            if start_reader_in_ask:
                self.assertTrue(box["at_lock"].wait(10), "the fixture: the reader at the answers' lock")
        prov = CopyProv(lay, box, on_ask=start_t2 if start_reader_in_ask else None, gaps=None)
        real = roads._level_many

        def many(f, idx, memo=None):
            if not start_reader_in_ask and memo is not None and f is lay and "t2" not in box:
                start_t2()
                box["t2"].join(30)              # (the source reader, after the answers, while busy)
            return real(f, idx, memo=memo)
        with mock.patch.object(roadz, "PROVIDER", prov), \
                mock.patch.object(roads, "lidar_gap_candidates", lambda f: cands), \
                mock.patch.object(roads, "_lidar_cell", lambda c: ["lidar"]), \
                mock.patch.object(roads, "_level_many", many), \
                mock.patch.object(roads, "RANGE_OWNERS", False):
            roads._cell_ranges(lay)
            box["t2"].join(30)
            c = box["c"]
            self.assertIs(c.__dict__["_rows"], st["_rows"], "the fixture: the copy shares the snapshot")
            self.assertNotIn("_lidar_rule", c.__dict__, "the fixture: the copy was made before the flag")
            self.assertTrue(st["_lidar_rule"])
            self.assertIn("bt", box, "the fixture: the reader ran")
            self.assertGreater(box["bt"].lidar, 0, "the reader of the cached rule answer did not replay the rule")
            self.assertNotIn(0, st["_rows"].lvl, "a row made on the cached rule answer was shared")
            self.assertFalse(roads._marked(st), "D1: the layer's own lidar rule does not mark it")
            mk = roads._ranges_mem_key(c.__dict__, "_bridge_specs")
            self.assertIsNotNone(mk, "the fixture: the copy has a facts key")
            with revisit.scope() as b:
                roads.bridge_specs(c)
            self.assertFalse(revisit.saveable(b), "the copy's bridge_specs read rows built on the rule as clean")
            self.assertNotIn(mk, roads._FACTS_MEM, "bridge_specs built on the rule kept under the copy's cell key")
        self.box_locked = bool(box.get("t2_locked"))
        return prov

    def test_source_reader_in_owner_window(self):
        prov = self.run_owner(False)
        self.assertFalse(self.box_locked, "the fixture: the reader took the hit before the lock")
        self.assertEqual(prov.calls, 2, "the fixture: the reader hit the cached answer, the copy made its own")

    def test_reader_waits_on_answers_lock(self):
        self.run_owner(True)
        self.assertTrue(self.box_locked, "the fixture: the reader took the hit inside the lock")


class PortalMoved(Base):
    """Codex P3 (C1+): a portal index made on the rule (short: no crossing road) is the one tunnel_parts uses after it,
    with the rule's fault, and its tunnel+ is not published (the portal differs from the clean one's)."""

    def test_short_index_changes_portal(self):
        e = gk.east_edge()
        t = [(e - 600, 400), (e - 560, 400)]
        x = [(e - 596, 370), (e - 596, 430)]

        def mk_lay():
            return gk.far_layer(gk.FarMd(clean_east()), lines=[t, x])
        real_pbl = roads._parts_by_level
        holder = {}

        def pbl(f, j, want, *a, **k):
            return [holder["ring"]] if (j, want) == (0, "tunnel") else real_pbl(f, j, want, *a, **k)
        spec = SimpleNamespace(width=7.0)
        with mock.patch.object(roads, "_parts_by_level", pbl), \
                mock.patch.object(roads, "tunnel_specs", lambda f: [spec] * len(f)):
            lay0 = mk_lay()
            holder["ring"] = ring = np.asarray(lay0.lonlat, np.float64).reshape(-1, 2)[:2]
            with revisit.scope() as b0:
                clean = roads.tunnel_parts(lay0, 0)
            self.assertTrue(revisit.saveable(b0), "the fixture: the clean control")
            self.assertIn(1, roads._portal_roads(lay0)["j"].tolist(), "the fixture: the crossing in the index")
            self.assertFalse(np.array_equal(np.asarray(clean[0]), ring), "the fixture: the clean portal moved")
            lay = mk_lay()
            st = lay.__dict__
            st["_lidar_rule"] = True

            def gp(f, j, want, *a, **k):        # (the index reads the roads as mapped)
                if (j, want) == (1, "ground"):
                    revisit.fault(lidar=True)
                    return []
                return pbl(f, j, want, *a, **k)
            with mock.patch.object(roads, "_parts_by_level", gp):
                with revisit.scope() as b1:
                    idx = roads._portal_roads(lay)
            self.assertGreater(b1.lidar, 0)
            self.assertNotIn(1, np.asarray(idx["j"]).tolist(), "the fixture: the short index has no crossing")
            with revisit.scope() as b2:
                got = roads.tunnel_parts(lay, 0)
            self.assertTrue(np.array_equal(np.asarray(got[0]), ring), "the short index not the one used")
            self.assertGreater(b2.lidar, 0, "tunnel_parts on the short index did not replay its rule")
            self.assertNotIn((0, "tunnel+"), st.get("_parts_by_level", {}), "a tunnel+ on the short index published")
            self.assertFalse(roads._marked(st))


class BridgeReadiness(Base):
    def test_short_snapshot_flag_does_not_cover_clean_bridges(self):
        """A reader on a short LevelLayer with no bridges says its (no) bridges' widths made; a reader on the clean
        snapshot whose bridges include an inferred one still makes that bridge's width (the kernel needs it)."""
        e = gk.east_edge()
        lay = gk.far_layer(gk.FarMd(clean_east()), lines=[[(e - 600, 400), (e - 560, 400)],
                                                         [(e - 596, 370), (e - 596, 430)]])
        st = lay.__dict__
        tup = roads._level_layer(lay)
        raw0 = list(roads._raw_all(lay)[0])
        clean = st["_level_layer"] = (tup[0], [1]) + tuple(tup[2:])       # (the clean snapshot: 1 a bridge)
        short = (tup[0], []) + tuple(tup[2:])                              # (a short snapshot: none)
        with mock.patch.object(roads, "_level_layer", faulting(lambda f: short)):
            with revisit.scope():
                roads._level_steps(lay, [0], [raw0], roads._STEP_SKEW)
        self.assertIs(st["_level_layer"], clean)
        roads._level_steps(lay, [0], [raw0], roads._STEP_SKEW)
        self.assertNotEqual(int(st["_structure_w"][0][1]), 0, "the clean snapshot's bridge width skipped")


class HookDict(dict):
    """A layer's __dict__ whose first reads of "_structure_w" (None) run hook() (an interleaving of two readers)."""
    hook = None

    def get(self, k, d=None):
        v = dict.get(self, k, d)
        if k == "_structure_w" and v is None and self.hook is not None:
            self.hook()
        return v


class StructureRace(Base):
    def test_first_fills_one_pair(self):
        """Two first readers of the widths: one canonical pair. _structure_w_bridges is said only of the pair the
        bridges' widths went into (a reader replacing the shared pair left it without them: the kernel's missing
        width)."""
        lay = gk.far_layer(gk.FarMd(clean_east()), lines=[[(gk.east_edge() - 600, 400), (gk.east_edge() - 560, 400)],
                                                         [(gk.east_edge() - 596, 370), (gk.east_edge() - 596, 430)]])
        tup = roads._level_layer(lay)
        raw0 = list(roads._raw_all(lay)[0])
        self.assertNotIn("_structure_w", lay.__dict__, "the fixture: no widths yet")
        lay.__dict__ = HookDict(lay.__dict__)
        st = lay.__dict__
        st["_level_layer"] = (tup[0], [1]) + tuple(tup[2:])        # (feature 1 the bridge whose widths are made first)
        main = threading.get_ident()
        reached, release, state = threading.Event(), threading.Event(), {}

        def b_run():
            try:
                with revisit.scope():
                    roads._structure_widths(lay, [0])
            except BaseException as e:      # (reported below)
                state["err"] = e

        def hook():
            if threading.get_ident() == main:
                if "t" not in state:
                    state["t"] = threading.Thread(target=b_run, name="tq481-b")
                    state["t"].start()
                    reached.wait(10)
            elif "paused" not in state:
                state["paused"] = True
                reached.set()
                release.wait(10)
        st.hook = hook
        try:
            roads._level_steps(lay, [0], [raw0], roads._STEP_SKEW)
        finally:
            release.set()
            if "t" in state:
                state["t"].join(30)
            st.hook = None
        self.assertNotIn("err", state, state.get("err"))
        self.assertIn("paused", state, "the fixture: the second reader read no widths first")
        sk = st["_structure_w"][0]
        if st.get("_structure_w_bridges"):
            self.assertNotEqual(int(sk[1]), 0, "bridges' widths said made, but not in the installed pair")
        self.assertNotEqual(int(sk[0]), 0, "the second reader's width lost")
