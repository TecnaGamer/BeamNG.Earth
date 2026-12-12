"""tq518 S5-c (~/bnge-aiops/handoffs/tq510/s5c-design.md): a layer's ranges claim (_cell_ranges) is settled whatever
its making does.

r1: an exception between the claim and a state write left the layer "busy" for its life on dev (owned by nobody: no
later reader could tell it from a making in progress). Now the claim's record goes and the state is "failed": every
reader still returns and makes its own rows, as on dev's stuck "busy"."""
import json
import os
import sys
import threading
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import roads  # noqa: E402
from test_admit import Base  # noqa: E402
from test_tq514_specs_race import home_layer  # noqa: E402

WAIT_S = 30.0       # (a safety bound on the Events only: the order is forced, never timed)


class Boom(Exception):
    pass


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


if __name__ == "__main__":
    import unittest
    unittest.main()
