"""sharehelper.py (the BeamMP server's helper): which cells it plans for the players (theirs of its own code, nearest
first, ahead of their headings, the missed ones sooner), and its store files read back as the plugin serves them."""
import json
import os
import shutil
import sys
import tempfile
import unittest
import zlib
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import mapcells  # noqa: E402
import mpshare  # noqa: E402
import sharehelper  # noqa: E402

CODE = "a" * 16


def player(lat, lon, h=None, code=CODE):
    return {"pid": 1, "lat": lat, "lon": lon, "h": h, "codes": {"plans": code}}


class WantedTest(unittest.TestCase):
    def test_nearest_first_and_only_our_code(self):
        got = sharehelper.wanted_cells([player(40.75, -73.98), player(45.4, 11.9, code="b" * 16)], [], CODE,
                                       lambda c: False)
        self.assertTrue(got)
        self.assertEqual([d for d, _c in got], sorted(d for d, _c in got), "nearest first")
        here = mapcells.cell_of(40.75, -73.98)
        self.assertEqual(got[0][1], (here.z, here.x, here.y), "the player's own cell first")
        for _d, c in got:
            la, lo = mapcells.CellKey(*c).center()
            self.assertLess(abs(la - 40.75), 0.1, "not the other code's player (Italy)")

    def test_ahead_and_had(self):
        from unittest import mock
        self.enterContext(mock.patch.object(sharehelper, "RADIUS_M", 700.0))      # (ahead: past the circle,
        self.enterContext(mock.patch.object(sharehelper, "AHEAD_V", 100.0))       # 3 km ahead: other cells)
        still = sharehelper.wanted_cells([player(40.75, -73.98)], [], CODE, lambda c: False)
        north = sharehelper.wanted_cells([player(40.75, -73.98, h=0.0)], [], CODE, lambda c: False)
        self.assertGreater(len(north), len(still), "ahead of its heading too")
        self.assertGreater(max(mapcells.CellKey(*c).center()[0] for _d, c in north),
                           max(mapcells.CellKey(*c).center()[0] for _d, c in still), "north of it")
        none = sharehelper.wanted_cells([player(40.75, -73.98)], [], CODE, lambda c: True)
        self.assertEqual(none, [], "all had: nothing")

    def test_misses_sooner(self):
        far = mapcells.cell_of(40.75 + 0.02, -73.98)
        key = f"plans/w1s1/{far.z}_{far.x}_{far.y}"
        base = {c: dist for dist, c in sharehelper.wanted_cells([player(40.75, -73.98)], [], CODE, lambda c: False)}
        got = sharehelper.wanted_cells([player(40.75, -73.98)], [{"key": key, "c": CODE}], CODE, lambda c: False)
        d = {c: dist for dist, c in got}
        self.assertIn((far.z, far.x, far.y), d)
        self.assertEqual(sharehelper.wanted_cells([player(40.75, -73.98)], [{"key": key, "c": "x" * 16}], CODE,
                                                  lambda c: False), sorted((v, c) for c, v in base.items()),
                         "another code's miss: not ours")


class CodeTest(unittest.TestCase):
    def test_helper_stores_under_the_players_sharing_code(self):
        """tq557 iso-D (Codex r6 P1-1): the helper's items are keyed by the code a hub says (mpshare.plans_code, the
        sharing epoch's), never the bare expect code of the releases before the isolation boundary."""
        import inspect
        src = inspect.getsource(sharehelper.run)
        self.assertIn("mpshare.plans_code(pc._bake_expect())", src)
        self.assertNotIn("expect_code", src)
        expect = {"plans_format": 1, "versions": {"lanes": "l1"}}
        self.assertNotEqual(mpshare.plans_code(expect), mpshare.expect_code(expect))
        self.assertRegex(mpshare.plans_code(expect), r"^[0-9a-f]{16}$", "16 hex: the plugin's hex(c, 16) check")


VERSIONS = {"lanes": "l1", "rails": "r1"}
CELL_W, CELL_P = (14, 4824, 6159), (14, 4824, 6160)     # (New York: no Hong Kong / Swiss / photo-surface tags)


def _plans(cache, run):
    import plancache
    pc = plancache.PlanCache(os.path.join(cache, "plans", run), "w1s1", versions=VERSIONS)
    pc.persist = (cache, (plancache.FRAMES, "w1s1", VERSIONS))
    return pc


def _worker(cache, store_cell, load_cell):
    """A spawned planning process as the helper's pool starts it (the environment of the moment it is spawned;
    revisit.CACHE_DIR = the cache, as blockworker._State sets it): store_cell planned and kept, load_cell read.
    -> (its namespace, the kept bytes, load_cell's bytes or None)."""
    import revisit
    import revisitpack
    revisit.CACHE_DIR = cache
    revisitpack.REFRESH_S = 0.0     # (another process's entries looked for at once: not the 20 ms throttle's test)
    pc = _plans(cache, "worker")
    assert pc.store(store_cell, [], [], [], [], persist=True)
    got = pc._kept(load_cell)
    return revisit.namespace(), pc._kept(store_cell).read(), None if got is None else got.read()


class _Stop(Exception):
    pass


class NamespaceTest(unittest.TestCase):
    """tq557 iso-E (Codex r7 P1-1): the helper's process and its spawned workers key their plans in ONE revisit
    namespace, decided for its cache before the pool starts (as earthd does), whatever BNGE_DEC_NS it inherited: else
    the workers (CACHE_DIR set: decseen on a cache with decisions/) plan under one key and the helper reads another
    (()), publishing a plan kept there before (possibly an archive answer's) under the new sharing code. Driven through
    run() up to its pool: a fake Pool spawns a real worker with the environment of that moment."""

    def setUp(self):
        import decisions
        import revisit
        self.cache = tempfile.mkdtemp()
        self.share = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.cache, True)
        self.addCleanup(shutil.rmtree, self.share, True)
        env = {k: v for k, v in os.environ.items() if k not in (decisions.ENV, revisit.NS_ENV)}
        self.enterContext(mock.patch.dict(os.environ, env, clear=True))
        self.enterContext(mock.patch.object(revisit, "CACHE_DIR", None))
        import revisitpack
        self.enterContext(mock.patch.object(revisitpack, "REFRESH_S", 0.0))
        import roadsurf     # (its photo verdicts read once a process from revisit.CACHE_DIR's cache: this test's only)
        self.enterContext(mock.patch.dict(roadsurf._entries, clear=True))
        self.enterContext(mock.patch.dict(roadsurf._digests, clear=True))
        revisit._NS_MEMO.clear()
        self.addCleanup(revisit._NS_MEMO.clear)

    def run_helper(self, before_pool=None):
        """sharehelper.run up to its pool (its slow start mocked): at the pool, before_pool(), then a real spawned
        worker plans CELL_W and reads CELL_P. -> (the helper's namespace there, the worker's result) or None: no pool."""
        import argparse
        import multiprocessing
        import revisit
        seen = {}
        real = multiprocessing.get_context("spawn")
        cache = self.cache

        class FakeCtx:
            def Pool(self, procs, initializer=None, initargs=()):
                seen["parent"] = revisit.namespace()
                seen["cache_dir"] = revisit.CACHE_DIR
                if before_pool:
                    before_pool()
                with real.Pool(1) as p:
                    seen["worker"] = p.apply(_worker, (cache, CELL_W, CELL_P))
                raise _Stop

        import contextlib
        import earthd
        import mapdata
        import overturepick
        import pagesdata
        import plancache
        with contextlib.ExitStack() as stack:
            for target, name in ((overturepick, "choose_for_process"), (plancache, "start_run"),
                                 (pagesdata, "ensure_session"), (earthd, "raise_open_files"),
                                 (mapdata, "start_pruner")):
                stack.enter_context(mock.patch.object(target, name, lambda *a, **k: None))
            stack.enter_context(mock.patch.object(multiprocessing, "get_context", lambda *a: FakeCtx()))
            # (its switches not set: this process imported the planning modules before them, the worker would key
            # its plans by switches this process's modules never read; the helper sets them before its imports)
            stack.enter_context(mock.patch.object(sharehelper, "prepare_env", lambda *a: None))
            try:
                sharehelper.run(argparse.Namespace(share_dir=self.share, cache=self.cache, procs=1))
            except _Stop:
                self.assertEqual(seen["cache_dir"], cache, "revisit.CACHE_DIR the helper's cache, as in its workers "
                                 "(roadsurf's verdicts, a plan key's part, read from it: not the default cache's)")
                return seen["parent"], seen["worker"]
        return None

    def check_agree(self, want):
        import revisit
        mine = []
        got = self.run_helper(lambda: mine.append(_plans(self.cache, "helper").store(
            CELL_P, [], [((1.0, 1.0), 3.0)], [], [], persist=True)))
        self.assertIsNotNone(got, "the helper started its pool")
        parent, (worker, w_bytes, p_bytes) = got
        self.assertEqual(mine, [True])
        self.assertEqual(parent, want, "the helper's own namespace")
        self.assertEqual(worker, want, "its worker's: the same")
        self.assertEqual(os.environ[revisit.NS_ENV], revisit.namespace_value(want), "exported for the workers")
        self.assertIsNotNone(p_bytes, "a plan the helper kept is found by its worker")
        self.assertEqual(p_bytes, _plans(self.cache, "helper")._kept(CELL_P).read())
        kept = _plans(self.cache, "helper")._kept(CELL_W)
        self.assertIsNotNone(kept, "the worker's plan found by the helper (what it publishes)")
        self.assertEqual(kept.read(), w_bytes)

    def test_archive_off_no_decisions_folder(self):
        self.check_agree(())

    def test_archive_off_decisions_folder_decseen(self):
        """Codex r7's scenario: a reused cache with an ordinary (()) plan of the cell from before; the workers plan
        it decseen: the helper reads theirs, never the ordinary one."""
        import decisions
        import revisit
        os.environ[revisit.NS_ENV] = "off"          # (the ordinary plan, kept as an archive-off cache kept it)
        revisit._NS_MEMO.clear()
        revisit.CACHE_DIR = self.cache
        old = _plans(self.cache, "old")
        self.assertTrue(old.store(CELL_W, [], [((0.0, 0.0), 9.0)], [], [], persist=True))
        old_bytes = old._kept(CELL_W).read()
        revisit.CACHE_DIR = None                    # (the helper's process as it starts)
        del os.environ[revisit.NS_ENV]
        revisit._NS_MEMO.clear()
        os.makedirs(os.path.join(self.cache, decisions.SUBDIR))
        self.check_agree(("decseen", revisit.DEC_EPOCH))
        self.assertNotEqual(_plans(self.cache, "helper")._kept(CELL_W).read(), old_bytes, "not the ordinary plan")

    def test_inherited_namespace_overridden(self):
        """A BNGE_DEC_NS inherited from elsewhere (stale: "dec" with the archive off, "off" on a cache with
        decisions/) is not taken: the helper's own decision is exported."""
        import decisions
        import revisit
        os.environ[revisit.NS_ENV] = f"dec:{revisit.DEC_EPOCH}"
        self.check_agree(())
        os.makedirs(os.path.join(self.cache, decisions.SUBDIR))
        os.environ[revisit.NS_ENV] = "off"
        revisit._NS_MEMO.clear()
        self.check_agree(("decseen", revisit.DEC_EPOCH))

    def test_archive_on_agrees_and_publishes_nothing(self):
        """The archive on: one namespace ("dec") exported for everything, and the helper plans and publishes nothing
        (an archive-on session's plans are never shared, tq557 D3 S7; mpshare.out_dir: no queue)."""
        import decisions
        import revisit
        os.environ[decisions.ENV] = "on"
        os.environ[revisit.NS_ENV] = "off"          # (inherited: not taken)
        self.assertIsNone(self.run_helper(), "no pool: nothing planned")
        self.assertEqual(os.environ[revisit.NS_ENV], f"dec:{revisit.DEC_EPOCH}")
        self.assertEqual(revisit.namespace(), ("dec", revisit.DEC_EPOCH))
        self.assertFalse(os.path.exists(os.path.join(self.share, "store")), "nothing published")


class StoreTest(unittest.TestCase):
    def test_store_file_as_the_plugin_serves_it(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        data = os.urandom(70_000) + b"Zp" * 1000
        iid = mpshare.item_id(CODE, "plans/w1s1/14_1_2")
        sharehelper.store_put(d, iid, "plans/w1s1/14_1_2", CODE, data, mpshare.CHUNK)
        with open(os.path.join(d, "store", iid[:2], iid), encoding="ascii") as f:
            lines = f.read().split("\n")
        head = json.loads(lines[0])
        self.assertEqual((head["iid"], head["c"], head["z"], head["n"]), (iid, CODE, 1, len(lines) - 1))
        self.assertFalse(any("Zp" in ln for ln in lines[1:]), "never Zp (BeamMP's launcher)")
        back = zlib.decompress(b"".join(mpshare.b64d(ln) for ln in lines[1:]))
        self.assertEqual(back, data)


if __name__ == "__main__":
    unittest.main()
