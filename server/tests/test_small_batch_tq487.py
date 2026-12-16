"""tq487 small batch: failing-first tests. Each FAILS on cef540ea3 and passes with the fix.

(a) roadz.gap_answers: a cell skipped because its decision file was there (another process decided) whose file is gone
    when it is read is not decided again here: no null committed over the other process's decision, the rule for this
    call alone (faulted, said short), nothing kept in _off.
(b) speedsigns._cell_rows: rows made short (a level_ranges fault: a stand-in home copy, or the lidar rule) are not kept
    clean in _speed_rows: every later reader gets the fault replayed in its own thread (roads' short side), and the
    short side of the rows is capped like the clean memo (CELL_FRAMES)."""
import json
import os
import sys
import tempfile
import threading
import unittest
from collections import OrderedDict
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import geodesy  # noqa: E402
import mapcells  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import roadz  # noqa: E402
import speedsigns  # noqa: E402
from test_roads import features, FRAME, LAT, LON  # noqa: E402


def _session(on):
    """revisit's frozen endpoint session set to on (test_endpoint_session's)."""
    return mock.patch.multiple(revisit, _endpoint=[(on, None)], _switches=[], _code=[])


def in_thread(fn):
    """fn() in another thread with its own scope: (value, scope)."""
    out = {}

    def run():
        try:
            with revisit.scope() as b:
                out["v"] = fn()
            out["b"] = b
        except BaseException as e:      # (reported by the caller)
            out["err"] = e
    t = threading.Thread(target=run, name="tq487-reader")
    t.start()
    t.join(30)
    if "err" in out:
        raise out["err"]
    return out["v"], out["b"]


class DecidedFileGone(unittest.TestCase):
    """roadz.gap_answers' non-short path: a key skipped as decided (its file seen) is read, not decided again."""

    def rz(self, d):
        rz = roadz.RoadZ.__new__(roadz.RoadZ)
        rz._lock, rz._mem, rz._cell_locks = threading.Lock(), OrderedDict(), {}
        rz.stats = {"cells": 0, "seconds": 0.0}
        rz._enu, rz._off, rz._dropped, rz.dir = OrderedDict(), {}, set(), d
        return rz

    def ask(self, rz, dec, exists):
        key = mapcells.CellKey(14, 1, 2)
        built = []
        with _session(True), mock.patch.object(rz, "_path", return_value=None), \
                mock.patch.object(rz, "lidar_sources", return_value=["lidar"], create=True), \
                mock.patch.object(rz, "_decision", return_value=dec, create=True), \
                mock.patch.object(roadz, "prefetched", return_value=False), \
                mock.patch.object(rz, "_lidar", side_effect=lambda k: built.append(k)), \
                mock.patch.object(os.path, "exists", exists):
            with revisit.scope() as b:
                got = rz.gap_answers([key])
        return key, got, b, built

    def test_vanished_decision_not_recommitted(self):
        """The decision file seen at the skip, gone (its run folder pruned, the folder itself still there) when it is
        read: no null written as the session's decision, nothing kept in _off, the rule for this call alone (a lidar
        fault, said short) so a later call measures or reads it again."""
        with tempfile.TemporaryDirectory() as d:
            dec = os.path.join(d, "lidar_14_1_2.json")
            real, seen = os.path.exists, []

            def exists(q):
                if q == dec and not seen:       # (the skip's look: there; every later look: gone)
                    seen.append(1)
                    return True
                return real(q)
            rz = self.rz(d)
            key, got, b, built = self.ask(rz, dec, exists)
            self.assertEqual(built, [], "the fixture: the key skipped as decided, nothing built")
            self.assertFalse(real(dec), "a null decision committed over another process's (vanished) one")
        self.assertIsNone(got[key])
        self.assertIn(key, getattr(got, "short", ()), "a vanished decision taken for the session's rule")
        self.assertNotIn(("gapans", "lidar", str(key)), rz._off, "a vanished decision's None kept for the session")
        self.assertNotIn(str(key), rz._dropped)
        self.assertGreater(b.lidar, 0, "the rule for this call not faulted")

    def test_present_decision_taken(self):
        """The other process's decision there when read: taken as the session's (gaps), kept, not short, no fault."""
        with tempfile.TemporaryDirectory() as d:
            dec = os.path.join(d, "lidar_14_1_2.json")
            with open(dec, "w", encoding="utf-8") as fh:
                json.dump({"gaps": [["w1", [0.0, 0.0], [0.001, 0.001]]]}, fh)
            rz = self.rz(d)
            key, got, b, built = self.ask(rz, dec, os.path.exists)
        self.assertEqual(built, [])
        self.assertEqual(got[key], [("w1", (0.0, 0.0), (0.001, 0.001))])
        self.assertNotIn(key, getattr(got, "short", ()))
        self.assertEqual(rz._off[("gapans", "lidar", str(key))], got[key])
        self.assertEqual((b.n, b.lidar), (0, 0))

    def test_present_rule_decision_taken(self):
        """The other process's decision is the rule (null): taken as the session's (kept, lidar fault, not short)."""
        with tempfile.TemporaryDirectory() as d:
            dec = os.path.join(d, "lidar_14_1_2.json")
            with open(dec, "w", encoding="utf-8") as fh:
                json.dump({"gaps": None}, fh)
            rz = self.rz(d)
            key, got, b, built = self.ask(rz, dec, os.path.exists)
        self.assertIsNone(got[key])
        self.assertNotIn(key, getattr(got, "short", ()))
        self.assertIn(("gapans", "lidar", str(key)), rz._off)
        self.assertGreater(b.lidar, 0)
        self.assertEqual(b.n, 0)


def _layer():
    return features([[(0, 0), (400, 0)], [(0, 50), (400, 50)]], ["primary", "secondary"])


def _faulting_level(lidar):
    real = roads.level_ranges

    def fn(*a, **k):
        revisit.fault(lidar=True) if lidar else revisit.fault(here=True)
        return real(*a, **k)
    return fn


class SpeedRowsShort(unittest.TestCase):
    """speedsigns._cell_rows made short of something: the fault reaches every reader, never a clean hit."""

    def rows(self, f, frame=FRAME):
        return speedsigns._cell_rows(f, frame, None, None, False, True)

    def test_clean_rows_kept(self):
        """Rows made clean: kept (the same object to the next reader), no fault anywhere."""
        f = _layer()
        a, b1 = in_thread(lambda: self.rows(f))
        b, b2 = in_thread(lambda: self.rows(f))
        self.assertIs(a, b)
        self.assertEqual((b1.n, b1.lidar, b2.n, b2.lidar), (0, 0, 0, 0))

    def test_stand_in_skips_not_kept_clean(self):
        """level_ranges faulted (a stand-in or stale home copy: fault(here=True)) while the rows were made: the first
        reader's scope faulted, and the next reader's too (replayed), not a clean hit."""
        f = _layer()
        with mock.patch.object(roads, "level_ranges", _faulting_level(False)):
            _, b1 = in_thread(lambda: self.rows(f))
        self.assertGreater(b1.n, 0, "the fixture: the first reader faulted")
        got, b2 = in_thread(lambda: self.rows(f))
        self.assertGreater(b2.n, 0, "rows made on a stand-in's skips handed to a later reader clean")
        self.assertFalse(any(len(v) for v in f.__dict__.get("_speed_rows", {}).values()),
                         "short rows kept in the clean memo")
        self.assertEqual(sorted(got), [str(i) for i in f.ids])

    def test_lidar_rule_replayed(self):
        """Rows made on the lidar rule (level_ranges' lidar fault): every later reader gets the lidar fault."""
        f = _layer()
        f.__dict__["_lidar_rule"] = True
        with mock.patch.object(roads, "level_ranges", _faulting_level(True)):
            _, b1 = in_thread(lambda: self.rows(f))
        self.assertGreater(b1.lidar, 0)
        _, b2 = in_thread(lambda: self.rows(f))
        self.assertGreater(b2.lidar, 0, "rows made on the lidar rule handed to a later reader without its fault")

    def test_stand_in_layer_not_kept_clean(self):
        """A fresh stand-in layer (_bnge_fallback, the parquet cell standing in for the tiles': mapdata faulted its
        taker before any making began) whose rows read nothing else short (the map's tags alone, MAPPED_RANGES): not
        kept in the clean memo, and a later reader gets the fault replayed (Codex r2 P2)."""
        import time
        f = _layer()
        f.__dict__["_bnge_fallback"] = time.monotonic()
        with mock.patch.object(roads, "MAPPED_RANGES", return_value=True):
            _, b1 = in_thread(lambda: self.rows(f))
            self.assertFalse(any(len(v) for v in f.__dict__.get("_speed_rows", {}).values()),
                             "a stand-in layer's rows kept in the clean memo")
            got, b2 = in_thread(lambda: self.rows(f))
        self.assertGreater(b2.n, 0, "a stand-in layer's rows handed to a later reader clean")
        self.assertEqual(sorted(got), [str(i) for i in f.ids])

    def test_short_side_capped(self):
        """Short rows of many frames on a lidar-rule layer (never marked, never aged out): at most CELL_FRAMES kept."""
        f = _layer()
        f.__dict__["_lidar_rule"] = True
        frames = [geodesy.EnuFrame(LAT + k * 0.01, LON, 0.0) for k in range(12)]
        with mock.patch.object(roads, "level_ranges", _faulting_level(True)):
            with revisit.scope():
                for fr in frames:
                    self.rows(f, fr)
        fa = f.__dict__.get("_faulty") or {}
        kept = [k for k in fa if type(k) is tuple and k[0] == "_speed_rows"]
        self.assertGreater(len(kept), 0, "the fixture: short rows kept on the short side")
        self.assertLessEqual(len(kept), speedsigns.CELL_FRAMES)
        last = frames[-1]
        self.assertTrue(any(k[1][:2] == (last.lat0, last.lon0) for k in kept), "the frame just made dropped")


if __name__ == "__main__":
    unittest.main()
