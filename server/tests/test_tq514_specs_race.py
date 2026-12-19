"""tq514 witness (~/bnge-aiops/handoffs/tq510/specs-hypothesis.md): why a corpus2 one-process portcheck build
SOMETIMES writes facts/tromso/specs_14_9058_3711_1d8bc953c0.json (the cell's road specs, road_specs(feats): urban_fn,
widths None, right-hand; extra (False, False, 'de-roads-v4')).

The cell's layer is only ever read as the HOME copy of a long road (level_ranges(home, j, _home=False) from another
cell's planner thread). Its own ranges need no rules (range_todo: every row trivial), so the thread that builds them
(_cell_ranges, state "busy") never asks for the layer's specs, and nothing stores them. A second planner thread that
asks for one of its rows while the first is still inside that making finds the state "busy": _cell_ranges returns at
once, the row is missing, and level_ranges makes it itself (_level_many -> _level_rows_made -> _rule_many ->
_level_steps -> _road_specs_kept), which makes the layer's specs clean and stores them (roads._facts_store, the file
portcheck's facts() writes). Traced on the Mini PC (tq514ev/i1.jsonl: plans_1 entered while plans_0 was busy, 28 ms
into its 50 ms making; i2: no second reader, no file).

The stand-in hook below holds the first thread inside its making (an Event, no sleep): test_busy_reader_stores_specs
forces the overlap (the extra fact appears), test_serial_reader_no_specs the other order (it does not). Both pass on
df7950ce3: they pin today's behaviour. test_rows_same_either_order: the level rows and the stored ranges are the same
in both orders (only the optional specs item depends on the schedule)."""
import json
import os
import sys
import threading
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import revisit  # noqa: E402
import roads  # noqa: E402
from test_admit import Base, CID  # noqa: E402
from test_roads import features  # noqa: E402

WAIT_S = 30.0       # (a safety bound on the Events only: the order is forced, never timed)


def home_layer():
    """A cell's roads with no bridge or tunnel anywhere (every level row trivial: _cell_ranges' range_todo leaves no
    feature to the rules, so its making never asks for road_specs), keyed as a decoded layer (_bnge_cell)."""
    f = features([[(-250.0, 0.0), (250.0, 0.0)], [(-100.0, -200.0), (-100.0, 200.0)],
                  [(150.0, 50.0), (150.0, 250.0)]], ["primary", "residential", "residential"])
    f.__dict__["_bnge_cell"] = CID
    return f


class SpecsRace(Base):
    def setUp(self):
        super().setUp()
        self.stores = []
        real = roads._facts_store

        def rec(feats, kind, extra, data):
            self.stores.append((kind, repr(extra), json.dumps(data, sort_keys=True)))
            return real(feats, kind, extra, data)
        p = mock.patch.object(roads, "_facts_store", rec)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(roads, "RANGES_WAIT_S", 0.0)     # (dev's busy reader: BNE_RANGES_WAIT off, tq518)
        p.start()
        self.addCleanup(p.stop)
        self.assertIsNotNone(roads._facts_key(home_layer(), "specs", (False, False)),
                             "the fixture: the layer's facts are keyed (revisit on, a cache dir)")

    def run_orders(self, overlap):
        """Thread A (the first planner) builds the layer's ranges (level_ranges(f, 0, _home=False) -> _cell_ranges);
        the main thread (the second planner) asks for row 1. overlap: A is held inside its making (after _raw_all,
        at _near_bridge_ends) until the second read has returned; else A ends first. -> (layer, state the second
        reader saw, A's rows, B's row)."""
        lay = home_layer()
        inside, go = threading.Event(), threading.Event()
        real_near = roads._near_bridge_ends
        out, err = {}, []
        a_ident = []

        def near(feats):
            if overlap and a_ident and threading.get_ident() == a_ident[0] and not go.is_set():
                inside.set()
                self.assertTrue(go.wait(WAIT_S), "the second reader never let A go on")
            return real_near(feats)

        def first():
            a_ident.append(threading.get_ident())
            try:
                out["a"] = [roads.level_ranges(lay, i, _home=False) for i in range(len(lay))]
            except BaseException as e:      # (reported by the main thread)
                err.append(e)
                inside.set()
        with mock.patch.object(roads, "_near_bridge_ends", near):
            t = threading.Thread(target=first, name="plans_0")
            t.start()
            if overlap:
                self.assertTrue(inside.wait(WAIT_S), "A never reached its making")
            else:
                t.join(WAIT_S)
            seen = lay.__dict__.get("_ranges_state")
            b = roads.level_ranges(lay, 1, _home=False)
            go.set()
            t.join(WAIT_S)
        self.assertFalse(t.is_alive())
        self.assertEqual(err, [])
        return lay, seen, out["a"], b

    def kinds(self):
        return sorted({(k, e) for k, e, _ in self.stores})

    def test_busy_reader_stores_specs(self):
        """The forced overlap: the second reader sees "busy", makes its row itself and, on the way, the layer's specs,
        stored clean (the sometimes-written side file)."""
        lay, seen, _a, _b = self.run_orders(overlap=True)
        self.assertEqual(seen, "busy", "the fixture: the second read came while A was making the ranges")
        specs = [s for s in self.stores if s[0] == "specs"]
        self.assertEqual(len(specs), 1, f"the busy reader stores the layer's specs once (stores: {self.kinds()})")
        self.assertTrue(specs[0][1].startswith("(False, False"),
                        f"road_specs(feats)'s item (no widths, right-hand: corpus2's 1d8bc953c0), not {specs[0][1]}")
        self.assertEqual(json.loads(specs[0][2]), roads._specs_json(roads.road_specs(lay)),
                         "the stored specs are the clean road_specs of the layer")
        self.assertIn(("ranges", "None"), self.kinds())

    def test_serial_reader_no_specs(self):
        """The usual order: A's making ends before the second reader asks; its row is in the memo, nothing makes the
        specs, only the ranges are stored."""
        lay, seen, _a, _b = self.run_orders(overlap=False)
        self.assertEqual(seen, "done")
        self.assertEqual(self.kinds(), [("ranges", "None")], "no specs stored when the reads do not overlap")

    def test_rows_same_either_order(self):
        """Everything else is the same in both orders: every level row, the second reader's row and the stored
        ranges facts (the specs item is the only schedule-dependent output here)."""
        _l1, _s1, a1, b1 = self.run_orders(overlap=True)
        r1 = [d for k, _e, d in self.stores if k == "ranges"]
        self.stores.clear()
        self.fresh_cache()
        _l2, _s2, a2, b2 = self.run_orders(overlap=False)
        r2 = [d for k, _e, d in self.stores if k == "ranges"]
        self.assertEqual(a1, a2)
        self.assertEqual(b1, b2)
        self.assertEqual(len(r1), 1)
        self.assertEqual(r1, r2, "the stored ranges facts are the same bytes in both orders")


if __name__ == "__main__":
    import unittest
    unittest.main()
