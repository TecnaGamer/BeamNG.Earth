"""tq503 (handoffs/tq503/plan-r1.md, "Rule G"): the stand-in / re-decode seam of the roads layer.
HeldStandIn (R1): a neighbours hook faults its reader whenever a cell it was asked for is a stand-in, fresh or held by
weak reference; a neighbour read that raised faults the making that went on without it."""
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gradesep
import mapcells
import revisit
import roads
from test_roads import LAT, LON, M_LON, features, rules

KEY = mapcells.cell_of(LAT, LON)
EAST = mapcells.CellKey(KEY.z, KEY.x + 1, KEY.y)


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
        return gradesep.neighbours_hook(md, KEY), mem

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
        boom.names = [str(k) for k in gradesep._neighbour_keys(KEY)]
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


if __name__ == "__main__":
    unittest.main()
