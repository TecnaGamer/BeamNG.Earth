"""tq481 (tq456 slice C, C2a: the rules kernel's inputs): failing-first tests. Each FAILS on the C1+ base 005ce0726 and
passes with C2a: the kernel's inputs made short are never kept shared (_structure_w, _level_layer, _near_bridge_ends);
a short call never runs rules on the shared LevelLayer; a transient short lidar fit sets no _lidar_rule (gap_answers
says which keys were short); the _level_layer tuple carries _raw_flat's own triple (no window between two keys)."""
import os
import sys
import tempfile
import threading
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import mapcells  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import roadz  # noqa: E402
import test_gradesep_kept as gk  # noqa: E402
from test_admit import Base  # noqa: E402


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
        calls = []
        with mock.patch.object(roads, "_ranges_flat", counting(roads._ranges_flat, calls)):
            _near, b2 = in_thread(lambda: roads._near_bridge_ends(lay))
        self.assertFalse(revisit.saveable(b2), "near read off a short LevelLayer as complete")
        self.assertNotIn("_near_bridge_ends", st, "near made on a short LevelLayer kept shared")
        self.assertEqual(calls, [], "the short LevelLayer made again")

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
                        mock.patch.object(roads, "_lidar_cell", lambda cid: True)]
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
    def test_short_keys_said(self):
        """roadz.gap_answers says which keys a short fit answered (.short); the answer itself stays None."""
        from collections import OrderedDict
        key = mapcells.CellKey(14, 1, 2)
        with tempfile.TemporaryDirectory() as d:
            rz = roadz.RoadZ.__new__(roadz.RoadZ)
            rz._lock, rz._mem, rz._cell_locks = threading.Lock(), OrderedDict(), {}
            rz.stats = {"cells": 0, "seconds": 0.0}
            rz._enu, rz._off, rz._dropped, rz.dir = OrderedDict(), {}, set(), d
            lines = roadz.Lines.build([], corrected=True)
            lines.gaps = [("w1", (0.0, 0.0), (0.001, 0.001))]
            with _session(True), mock.patch.object(rz, "_path", return_value=None), \
                    mock.patch.object(rz, "lidar_sources", return_value=["lidar"], create=True), \
                    mock.patch.object(rz, "_decision", return_value=None, create=True), \
                    mock.patch.object(roadz, "prefetched", return_value=False), \
                    mock.patch.object(rz, "_lidar", side_effect=lambda k: (revisit.fault(here=True), lines)[1]):
                with revisit.scope():
                    got = rz.gap_answers([key])
            self.assertIsNone(got[key])
            self.assertIn(key, getattr(got, "short", ()), "a short fit's key not said short")
            self.assertEqual(set(getattr(got, "short", ())), {key})
