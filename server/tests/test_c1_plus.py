"""tq480 (tq456 slice C, C1+): failing-first tests. Each FAILS on dev 26c737a2c and passes with C1+ (not run when
written: py_compile only). SameLayerRace is tq456's repro (~/bnge-tests/tq456wt/server/tests/test_ranges_race.py)
copied as it is; the rest: a loader's payload over a short lazy row (memory, cellfacts, run file), a rule file over
answer rows, the four memos' second reader after a faulted making, no cascade from a marked layer's clean rows, the
mark's age-out, and the mark shared by a join copy."""
import copy
import json
import math
import os
import sys
import threading
import time
from types import SimpleNamespace
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import mapcells  # noqa: E402
import mapdata  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import test_gradesep_kept as gk  # noqa: E402
import xproc  # noqa: E402
from test_admit import Base  # noqa: E402

RUN = "tq456-race"


def norm(row):
    return [(float(a), float(b), str(k)) for a, b, k in row]


def clean_east():
    return gk.east_layer(["nb_other", "ca1"], {1: [(0.6, 0.62, "bridge")]})


def standin_east():
    """EAST's parquet stand-in: no ca1 in it (its far span missing), _bnge_fallback fresh."""
    return gk.east_layer(["nb_other"], standin=time.monotonic())


class SameLayerRace(Base):
    def tearDown(self):
        os.environ.pop("BNGE_PLAN_RUN", None)      # (before Base puts the caller's back)
        super().tearDown()

    def clean_rows(self):
        """(raw row 0, level row 0) of a fresh process with a whole EAST, as its cellfacts store them."""
        os.environ.pop("BNGE_PLAN_RUN", None)
        self.fresh_cache()
        lc = gk.far_layer(gk.FarMd(clean_east()))
        with revisit.scope() as b:
            self.publish(lc)
        self.assertTrue(revisit.saveable(b), "the fixture: the clean making is complete")
        data = json.loads(self.stored(lc)[1])
        self.fresh_cache()
        return data, norm(data["raw"][0]), norm(data["lvl"][0])

    def race(self, came):
        data, raw0, lvl0 = self.clean_rows()
        os.environ["BNGE_PLAN_RUN"] = RUN
        lay = gk.far_layer(gk.FarMd(standin_east()))
        run_path = roads._run_facts_path(lay.__dict__)
        self.assertIsNotNone(run_path, "the fixture: this run's facts file")
        # (the keys taken BEFORE the race: once the layer is marked they are None, and a probe through them proves nothing)
        mem_key = roads._ranges_mem_key(lay.__dict__)
        disk_key = roads._facts_key(lay, "ranges", None)
        self.assertIsNotNone(mem_key, "the fixture: the layer's memory key")
        self.assertIsNotNone(disk_key, "the fixture: the layer's cellfacts key")
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        real_once = xproc.once

        def fake_once(lock, ready, wait_s, *a, **k):
            if lock != run_path + ".lock":
                return real_once(lock, ready, wait_s, *a, **k)
            entered.set()
            if not release.wait(30):
                raise RuntimeError("never released")
            if came:                        # (the holder's clean file appears; once reads it: the 'came' path)
                roads._run_facts_store(run_path, dict(data, rule=False))
                return ready(), False
            return None, False              # (FACTS_WAIT_S past: build it here, the 'local' path)

        out = {}

        def waiter():
            try:
                with revisit.scope() as b:
                    out["lvl"] = roads.level_ranges(lay, 0)
                    out["raw"] = roads.raw_level_ranges(lay, 0)
                out["b"] = b
            except BaseException as e:      # (reported below)
                out["err"] = e

        problems = []
        with mock.patch.object(xproc, "once", fake_once):
            w = threading.Thread(target=waiter, name="tq456-waiter")
            w.start()
            self.assertTrue(entered.wait(30), "W reached xproc.once")
            self.assertEqual(lay.__dict__.get("_ranges_state"), "busy", "W holds L busy while it waits")
            with revisit.scope() as br:     # R: the same decoded layer, read meanwhile
                r_lvl = roads.level_ranges(lay, 0)
                r_raw = roads.raw_level_ranges(lay, 0)
            self.assertGreater(br.n, 0, "the fixture: R read the stand-in (its fault, its scope)")
            self.assertNotEqual(norm(r_raw), raw0, "the fixture: R's raw row is short (no far span)")
            self.assertNotEqual(norm(r_lvl), lvl0, "the fixture: R's level row is short")
            release.set()
            w.join(30)
            self.assertFalse(w.is_alive())
            self.assertNotIn("err", out, out.get("err"))
            self.assertEqual(lay.__dict__.get("_ranges_state"), "done")

            def check(name, b, lvl, raw):
                bad = [n for n, got, want in (("level", lvl, lvl0), ("raw", raw, raw0))
                       if got is not None and norm(got) != want]
                if revisit.saveable(b) and bad:
                    problems.append(f"{name}: short {'+'.join(bad)} row read as complete")

            # (a) W's own read: its scope saw no fault
            check("W's read", out["b"], out["lvl"], out["raw"])
            # (b) a later read of the same layer, a fresh scope
            with revisit.scope() as b2:
                l2, r2 = roads.level_ranges(lay, 0), roads.raw_level_ranges(lay, 0)
            check("later read of L", b2, l2, r2)
            # (c) the process memo: a clean-marked entry (until None) must hold the clean rows (the key taken before)
            ent = roads._FACTS_MEM.get(mem_key)
            if ent is not None and ent.get("until") is None:
                if norm(ent["raw"][0]) != raw0 or norm(ent["lvl"][0]) != lvl0:
                    problems.append("_FACTS_MEM: short rows kept with until=None")
            if not came:
                # (e) what W kept itself: this run's file and the cellfacts on disk (read by every later process),
                # inspected BEFORE the fresh decode below (which may build and write the same run file)
                got = roads._run_facts_load(run_path, len(lay))
                if got is not None and (norm(got["raw"][0]) != raw0 or norm(got["lvl"][0]) != lvl0):
                    problems.append("run file: short rows published")
                stored = revisit.load(revisit.CACHE_DIR, "cellfacts", disk_key)
                disk = stored[0].get("facts.json") if stored is not None else None
                if disk is not None:
                    d = json.loads(disk)
                    if norm(d["raw"][0]) != raw0 or norm(d["lvl"][0]) != lvl0:
                        problems.append("cellfacts on disk: short rows persisted")
            # (d) a fresh decode of the same cell (the map data dropped and reloaded L), EAST whole again: what a later
            # plan reads; complete there means grading._plan_cell persists it (persist=whole)
            fresh = gk.far_layer(gk.FarMd(clean_east()))
            with revisit.scope() as b3:
                l3, r3 = roads.level_ranges(fresh, 0), roads.raw_level_ranges(fresh, 0)
            check("fresh decode L2", b3, l3, r3)
        return problems

    def test_came_fast_gap_off(self):
        """Today's default (BNE_FAST_GAP off): R's raw and level rows survive W's setdefault merge."""
        with mock.patch.object(roads, "RANGE_OWNERS", False):
            self.assertEqual(self.race(came=True), [])

    def test_came_fast_gap_on(self):
        """BNE_FAST_GAP on: R's level row stays R's own, but _raw_memo still keeps R's raw rows in L's memo."""
        with mock.patch.object(roads, "RANGE_OWNERS", True):
            self.assertEqual(self.race(came=True), [])

    def test_local_fast_gap_off(self):
        """W's wait ends (FACTS_WAIT_S) and W builds: R's rows are already there and W's thread is clean."""
        with mock.patch.object(roads, "RANGE_OWNERS", False):
            self.assertEqual(self.race(came=False), [])

    def test_local_fast_gap_on(self):
        with mock.patch.object(roads, "RANGE_OWNERS", True):
            self.assertEqual(self.race(came=False), [])



def faulting(real):
    """real, with a fault in the calling thread first (a short input read inside a making)."""
    def fn(*a, **k):
        revisit.fault(here=True)
        return real(*a, **k)
    return fn


class LoaderOverShortRow(Base):
    """R's lazy row made short while another thread holds the layer; then the layer's loader runs: its payload wins,
    and the row read after is the clean one, read clean (never R's short row without a fault)."""

    def short_first(self):
        data, raw0, lvl0 = SameLayerRace.clean_rows(self)
        lay = gk.far_layer(gk.FarMd(standin_east()))
        mk = roads._ranges_mem_key(lay.__dict__)
        lay.__dict__["_ranges_state"] = "busy"          # (another thread's claim: R makes its own row)
        with revisit.scope() as b:
            r = roads.level_ranges(lay, 0)
        self.assertGreater(b.n, 0, "the fixture: R's row read the stand-in")
        self.assertNotEqual(norm(r), lvl0, "the fixture: R's row is short")
        # (R's short row marks the layer: the real admission keys nothing through it. The tests below force the
        # loaders' branches with mocks (a loader that ran anyway, e.g. its claim taken before the mark) to check
        # what they publish; the admission itself is asserted here.)
        self.assertTrue(roads._marked(lay.__dict__), "the fixture: R's short row marked the layer")
        self.assertIsNone(roads._ranges_mem_key(lay.__dict__), "a marked layer has no memory key")
        self.assertIsNone(roads._facts_key(lay, "ranges", None), "a marked layer has no cellfacts key")
        lay.__dict__.pop("_ranges_state")                # (the claim was the loader's: it runs now)
        return data, raw0, lvl0, lay, mk

    def read_after(self, lay, raw0, lvl0):
        with revisit.scope() as b:
            lvl, raw = roads.level_ranges(lay, 0), roads.raw_level_ranges(lay, 0)
        self.assertEqual((norm(lvl), norm(raw)), (lvl0, raw0), "the loader's payload wins (both rows)")
        self.assertTrue(revisit.saveable(b), "the payload's shared rows read fault-free (not R's short row)")

    def test_memory(self):
        data, raw0, lvl0, lay, mk = self.short_first()
        self.assertIsNotNone(mk)
        roads._FACTS_MEM[mk] = {"raw": [[tuple(r) for r in row] for row in data["raw"]],
                                "lvl": [[tuple(r) for r in row] for row in data["lvl"]], "rule": False, "until": None}
        with mock.patch.object(roads, "_ranges_mem_key", lambda st, kind="ranges": mk):
            roads._cell_ranges(lay)
        self.read_after(lay, raw0, lvl0)

    def test_cellfacts(self):
        data, raw0, lvl0, lay, _ = self.short_first()
        with mock.patch.object(roads, "_facts_load", lambda f, kind, extra: data):
            roads._cell_ranges(lay)
        self.read_after(lay, raw0, lvl0)

    def test_run_file(self):
        data, raw0, lvl0, lay, _ = self.short_first()  # (clean_rows drops BNGE_PLAN_RUN: set after it)
        os.environ["BNGE_PLAN_RUN"] = RUN
        self.addCleanup(os.environ.pop, "BNGE_PLAN_RUN", None)
        run_path = roads._run_facts_path(gk.far_layer(gk.FarMd(clean_east())).__dict__)   # (an unmarked twin's)
        self.assertIsNotNone(run_path)
        roads._run_facts_store(run_path, dict(data, rule=False))
        with mock.patch.object(roads, "_run_facts_path", lambda st: run_path), \
                mock.patch.object(roads, "_ranges_mem_key", lambda st, kind="ranges": None), \
                mock.patch.object(roads, "_facts_load", lambda f, kind, extra: None), \
                mock.patch.object(xproc, "once", lambda lock, ready, wait_s, *a, **k: (ready(), False)):
            roads._cell_ranges(lay)
        self.read_after(lay, raw0, lvl0)


class RuleFileOverAnswerRows(Base):
    def test_rule_file(self):
        """A run file made on the lidar rule over rows this process made itself: the snapshot says rule, the layer's
        flag is set, and level_ranges faults lidar."""
        os.environ["BNGE_PLAN_RUN"] = RUN
        self.addCleanup(os.environ.pop, "BNGE_PLAN_RUN", None)
        lay = gk.far_layer(gk.FarMd(clean_east()))
        run_path = roads._run_facts_path(lay.__dict__)
        self.assertIsNotNone(run_path)
        lay.__dict__["_ranges_state"] = "busy"
        roads.level_ranges(lay, 0)                      # (a local row, clean)
        lay.__dict__.pop("_ranges_state")
        n = len(lay)
        roads._run_facts_store(run_path, {"raw": [[] for _ in range(n)], "lvl": [[] for _ in range(n)], "rule": True})
        with mock.patch.object(xproc, "once", lambda lock, ready, wait_s, *a, **k: (ready(), False)):
            roads._cell_ranges(lay)
        snap = lay.__dict__.get("_rows")
        self.assertIsNotNone(snap)
        self.assertTrue(snap.rule)
        self.assertTrue(lay.__dict__.get("_lidar_rule"))
        self.assertEqual(snap.lvl[0], [], "the file's row, not the local one")
        with revisit.scope() as b:
            roads.level_ranges(lay, 0)
        self.assertGreater(b.lidar, 0)


class MemoReplay(Base):
    """Each of the four memos made short: the second reader, a fresh scope, gets the value with the fault."""

    def check(self, lay, read, patch):
        with mock.patch.object(roads, patch, faulting(getattr(roads, patch))):
            with revisit.scope() as b1:
                first = read(lay)
        self.assertGreater(b1.n, 0, "the fixture: the making faulted")
        calls = []
        real = getattr(roads, patch)

        def counted(*a, **k):
            calls.append(1)
            return real(*a, **k)

        out = {}

        def other():                                    # (the second reader: another thread, its own scope)
            try:
                with revisit.scope() as b2:
                    out["second"] = read(lay)
                out["b2"] = b2
            except BaseException as e:      # (reported below)
                out["err"] = e

        with mock.patch.object(roads, patch, counted):
            t = threading.Thread(target=other, name="tq480-reader")
            t.start()
            t.join(30)
        self.assertNotIn("err", out, out.get("err"))
        self.assertEqual(calls, [], "the second reader made it again (not the kept short value replayed)")
        self.assertFalse(revisit.saveable(out["b2"]), "the second reader of a short memo read it complete")
        return first, out["second"]

    def layer(self):
        return gk.far_layer(gk.FarMd(clean_east()))

    def test_raw_flat(self):
        self.check(self.layer(), roads._raw_flat, "_ranges_flat")

    def test_rule_near(self):
        self.check(self.layer(), roads.rule_level_ranges_near, "_near_bridge_ends")

    def test_lidar_gap_candidates(self):
        self.check(self.layer(), roads.lidar_gap_candidates, "_level_rows")

    def test_parts_by_level(self):
        self.check(self.layer(), lambda f: roads.ground_parts(f, 0), "_parts_by_level_new")

    def test_tunnel_parts(self):
        self.check(self.layer(), lambda f: roads.tunnel_parts(f, 0), "_parts_by_level_new")


class MarkedLayer(Base):
    def test_no_cascade(self):
        """A marked layer's shared clean rows read by another: no fault (only its short VALUES replay)."""
        lay = gk.far_layer(gk.FarMd(clean_east()))
        self.publish(lay)
        roads._mark(lay.__dict__)
        with revisit.scope() as b:
            roads.level_ranges(lay, 0)
            roads.raw_level_ranges(lay, 0)
        self.assertTrue(revisit.saveable(b))
        self.assertIsNone(roads._fact_cell(lay.__dict__), "nothing keyed through a marked layer")

    def test_marked_layer_ages_out(self):
        f = gk.east_layer(["x"])
        self.assertFalse(mapdata._layer_stale(f))
        roads._mark(f.__dict__)
        self.assertFalse(mapdata._layer_stale(f), "marked just now: kept")
        f.__dict__["_bnge_short"][0] = time.monotonic() - mapdata.STAND_IN_S - 1.0
        self.assertTrue(mapdata._layer_stale(f), "marked STAND_IN_S ago: decoded again")

    def test_marked_layer_dropped_from_memory(self):
        f = gk.east_layer(["x"])
        roads._mark(f.__dict__)
        f.__dict__["_bnge_short"][0] = time.monotonic() - mapdata.STAND_IN_S - 1.0
        md = mapdata.MapData.__new__(mapdata.MapData)
        md._mem_lock, md._mem, md._mem_bytes = threading.Lock(), {}, 10
        md._cell_stats = dict(memory_hits=0, loads=0, coalesced=0, wait_s=0.0, load_s=0.0, decode_s=0.0)
        key = mapcells.CellKey(14, 100, 100)
        from collections import OrderedDict
        md._mem = OrderedDict({(str(key), "roads"): (f, None, 10)})
        md.versions = lambda: {}
        md._loading = {}
        try:
            md._cell_submit(key, ("roads",), "demand")
        except Exception:
            pass                                        # (the decode after the drop: not this test's)
        self.assertNotIn((str(key), "roads"), md._mem)
        self.assertEqual(md._cell_stats.get("short_drops"), 1)

    def test_join_copy_shares_the_mark(self):
        f = gk.east_layer(["x"])
        md = mapdata.MapData.__new__(mapdata.MapData)
        md._mem_lock, md._mem = threading.Lock(), {}
        md._joins_due = lambda feats: True
        md._rails = lambda key, layer, c: c.__dict__.__setitem__("_rails_built", 1)
        md._lanes = md._drive = lambda key, layer, c: None
        c = md._joined(mapcells.CellKey(14, 100, 100), "roads", f)
        self.assertIsNot(c, f)
        roads._mark(f.__dict__)                         # (marked after the copy)
        self.assertTrue(roads._marked(c.__dict__), "the copy shares the source's mark")
        with revisit.scope() as b:                      # (a making on the copy: ends "layer", faulted here)
            with roads._making(c.__dict__) as mk:
                pass
        self.assertEqual(mk.reason, "layer")
        self.assertGreater(b.n, 0)


class RuleRowsJoinCopy(Base):
    """tq480 P1 a (Codex C1+ review): a join copy made while the owner waits for the lidar shares the Rows snapshot
    but not the _lidar_rule flag; rows the owner builds on the rule must not go into that snapshot (FAILS on
    77d8d3b03: _ROWS_OK shared them, the copy read them clean and kept bridge_specs under its cell's key)."""

    def test_copy_in_the_lidar_wait(self):
        lay = gk.far_layer(gk.FarMd(clean_east()))
        st = lay.__dict__
        box = {}

        def rule(f):
            if "c" not in box:
                st.setdefault("_bnge_short", [None])    # (mapdata._joined: the mark's holder before the copy)
                box["c"] = copy.copy(f)                 # (a rails-only join's copy, made inside the lidar wait)
            f.__dict__["_lidar_rule"] = True            # (gap_answers: None for the cell, the rule)
            revisit.fault(lidar=True)
            return {}

        with mock.patch.object(roads, "LIDAR_GAPS_ON", True), mock.patch.object(roads, "_lidar_answers", rule):
            roads._cell_ranges(lay)
            c = box["c"]
            self.assertIs(c.__dict__.get("_rows"), st["_rows"], "the fixture: the copy shares the snapshot")
            self.assertNotIn("_lidar_rule", c.__dict__, "the fixture: the copy was made before the flag")
            self.assertEqual(dict(st["_rows"].lvl), {}, "rows built on the rule are not in the shared snapshot")
            self.assertFalse(roads._marked(st), "D1: the layer's own lidar rule does not mark it")
            with revisit.scope() as b:
                roads.level_ranges(lay, 0, _home=False)
            self.assertGreater(b.lidar, 0, "the layer's own reader replays the rule")
            self.assertEqual(b.n, 0, "as a lidar fault only (D1)")
            mk = roads._ranges_mem_key(c.__dict__, "_bridge_specs")
            self.assertIsNotNone(mk, "the fixture: the copy has a facts key (unmarked, unflagged)")
            with revisit.scope() as b2:
                roads.bridge_specs(c)
            self.assertFalse(revisit.saveable(b2), "the copy's bridge_specs read rows built on the rule as clean")
            self.assertNotIn(mk, roads._FACTS_MEM, "bridge_specs built on the rule kept under the copy's cell key")
            with revisit.scope() as b3:
                roads._level_memo(c, [0])
            self.assertGreater(b3.lidar, 0, "the copy's level rows read with the rule's fault")


class PortalIndexReplay(Base):
    """tq480 P1 b (Codex C1+ review): _portal_roads made on the layer's lidar rule (no mark: deviation 1) must replay
    its fault, so a second tunnel's tunnel+ (its ranges clean from a home copy) is not published clean (FAILS on
    77d8d3b03: the index was stored on the layer with no gate)."""

    def short_index(self):
        lay = gk.far_layer(gk.FarMd(clean_east()))
        st = lay.__dict__
        st["_lidar_rule"] = True
        real = roads.road_specs

        def specs(*a, **k):
            revisit.fault(lidar=True)               # (a crossing road's ground parts built on the rule)
            return real(*a, **k)

        with mock.patch.object(roads, "road_specs", specs):
            with revisit.scope() as b1:
                roads._portal_roads(lay)
        self.assertGreater(b1.lidar, 0, "the fixture: the index was made on the rule")
        return lay, st

    def test_replay(self):
        lay, st = self.short_index()
        with revisit.scope() as b2:
            roads._portal_roads(lay)
        self.assertGreater(b2.lidar, 0, "the second reader of the index replays the rule")
        self.assertNotIn("_portal_roads", st, "an index made on the rule is not kept as clean")
        self.assertFalse(roads._marked(st), "D1: the layer's own lidar rule does not mark it")

    def test_second_tunnel(self):
        lay, st = self.short_index()
        i = 0
        lon, lat = (float(v) for v in lay.lonlat[0])
        ring = np.array([(lon, lat), (lon + 40.0 / (111320.0 * math.cos(math.radians(lat))), lat)])   # (an underpass)
        real_pbl = roads._parts_by_level

        def pbl(f, j, want, *a, **k):               # (its tunnel range clean: a home copy's)
            return [ring] if (j, want) == (i, "tunnel") else real_pbl(f, j, want, *a, **k)

        spec = SimpleNamespace(width=7.0)
        with mock.patch.object(roads, "_parts_by_level", pbl), \
                mock.patch.object(roads, "tunnel_specs", lambda f: [spec] * len(f)):
            with revisit.scope() as b:
                roads.tunnel_parts(lay, i)
        self.assertFalse(revisit.saveable(b), "a tunnel+ made on the short portal index read as clean")
        self.assertNotIn((i, "tunnel+"), st.get("_parts_by_level", {}), "a tunnel+ made on it published clean")


if __name__ == "__main__":
    import unittest
    unittest.main()
