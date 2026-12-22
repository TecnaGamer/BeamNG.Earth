"""mpshare.py (BeamMP shared world generation v2, a player's app's side): hello, the uploads of what the road processes
kept, the prefetch of what is not here, and what comes in kept where the road processes read it, the checks an
untrusted server or player cannot pass. The plugin is a fake here (its own tests: mod/tests/test_beammp_share.lua)."""
import io
import json
import os
import pickle
import shutil
import sys
import tempfile
import time
import unittest
from collections import Counter
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import mpshare  # noqa: E402
import plancache  # noqa: E402
import revisit  # noqa: E402

VERSIONS = {"overture": "2026-09-23.1", "lanes": "l1"}


def plan_store(cache, run="r1", versions=VERSIONS):
    pc = plancache.PlanCache(os.path.join(cache, "plans", run), "w1s1")
    pc.persist = (cache, (plancache.FRAMES, "w1s1", versions))
    return pc


class _VirtualClock:
    """plancache's time module in a test (mock.patch.object(plancache, "time", ...)): monotonic() moves only by
    sleep(), which counts itself and then runs what at (virtual time -> fn) holds for the time reached (each once,
    in this thread: the server's answer landing during that poll's sleep); the rest of the module is the real one."""

    def __init__(self, at):
        self.t = 0.0
        self.sleeps = 0
        self.at = dict(at)

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.sleeps += 1
        self.t += s
        for when in sorted(w for w in self.at if w <= self.t + 1e-9):
            self.at.pop(when)()

    def __getattr__(self, name):
        return getattr(time, name)


class FakePlugin:
    """The plugin's store and serving in Python: uploads kept by id, wants answered or missed."""

    def __init__(self):
        self.store, self.ups, self.hellos = {}, {}, []

    def take(self, hub, msgs):
        """The hub's share_out messages: what the plugin does with each; its answers back into hub."""
        for m in msgs:
            assert m["type"] == "share_out" and m["to"] == "S"
            d = json.loads(m["d"])
            if d["t"] == "hello":
                self.hellos.append(d)
            elif d["t"] == "c":
                u = self.ups.setdefault(d["id"], {})
                u[d["i"]] = d
                if len(u) == d["n"]:
                    self.store[d["iid"]] = ([u[i]["d"] for i in range(d["n"])], d.get("z"))
            elif d["t"] == "w":
                missed = []
                for it in d["items"]:
                    got = self.store.get(it["iid"])
                    if got is None:
                        missed.append(it["iid"])
                        continue
                    chunks, z = got
                    for i, c in enumerate(chunks):
                        hub.on_data("S|" + json.dumps({"t": "c", "id": "s" + it["iid"][:6], "i": i, "n": len(chunks),
                                                       "iid": it["iid"], "key": it["key"], "c": it["c"], "z": z,
                                                       "d": c}))
                if missed:
                    hub.on_data("S|" + json.dumps({"t": "m", "items": missed}))


class HubTest(unittest.TestCase):
    def setUp(self):
        self.dirs = [tempfile.mkdtemp(), tempfile.mkdtemp()]
        for d in self.dirs:
            self.addCleanup(shutil.rmtree, d, True)
        self.wire = [[], []]
        self.hubs = [mpshare.Hub(self.wire[n].append, self.dirs[n], lambda n=n: plan_store(self.dirs[n]))
                     for n in range(2)]
        self.plugin = FakePlugin()
        old = revisit.ON
        self.addCleanup(setattr, revisit, "ON", old)
        revisit.ON = True

    def flush(self, n):
        h = self.hubs[n]
        while h.out:
            h.tokens = mpshare.BURST
            h.pump()
        msgs, self.wire[n][:] = list(self.wire[n]), []
        for m in msgs:          # (BeamMP's launcher aborts on "Zp" in a message over 500 bytes)
            self.assertNotIn("Zp", m["to"] + "|" + m["d"])
        self.plugin.take(h, msgs)

    def build(self, n, cell):
        """Cell's plans planned and kept by player n's road processes (PlanCache.store persist)."""
        pc = plan_store(self.dirs[n])
        self.assertTrue(pc.store(cell, [], [], [], [], persist=True))
        return pc._kept(cell).read()

    def test_hello_once_the_versions_are_known(self):
        late = mpshare.Hub(lambda m: None, self.dirs[0], lambda: plan_store(self.dirs[0], versions={"lanes": None}))
        self.assertFalse(late.hello(), "the weekly tags' versions not known yet: no hello")
        h = self.hubs[0]
        self.assertTrue(h.hello())
        self.flush(0)
        (hello,) = self.plugin.hellos
        expect = plan_store(self.dirs[0])._bake_expect()
        self.assertEqual(hello["codes"]["plans"], mpshare.plans_code(expect))
        self.assertNotEqual(hello["codes"]["plans"], mpshare.expect_code(expect),
                            "tq557 iso-D: the sharing code is not the previous releases' (the expect's alone)")
        self.assertEqual(hello["expects"][hello["codes"]["plans"]], json.loads(json.dumps(expect)),
                         "the expect itself unchanged (the plugin matches its packs' meta by it)")
        self.assertTrue(h.hello())
        self.flush(0)
        self.assertEqual(len(self.plugin.hellos), 1, "the same expect: not again")

    def test_a_cell_built_by_one_player_reaches_the_other(self):
        a, b = self.hubs
        for h in (a, b):
            h.hello()
        cell = (14, 4824, 6159)
        data = self.build(0, cell)
        self.assertEqual(os.listdir(os.path.join(self.dirs[0], "share", "out")), ["plans_w1s1_14_4824_6159"],
                         "noted while the session shares")
        self.assertEqual(a.upload_built(), 1)
        self.flush(0)
        self.assertEqual(os.listdir(os.path.join(self.dirs[0], "share", "out")), [])
        iid = mpshare.item_id(a.code, "plans/w1s1/14_4824_6159")
        self.assertIn(iid, self.plugin.store, "uploaded to the server")
        la, lo = __import__("mapcells").CellKey(*cell).center()
        b.prefetch(la, lo)
        self.flush(1)
        got = plan_store(self.dirs[1], run="other")._kept(cell)
        self.assertIsNotNone(got, "kept where the other's road processes read it")
        self.assertEqual(got.read(), data)
        self.assertEqual(b.stats["kept"], 1)
        self.assertTrue(plan_store(self.dirs[1], run="other").has(cell))

    def test_archive_on_session_never_uploads_and_keeps_markers(self):
        """tq557 iso-A (c, Codex r4 P1-3): a marker an archive-off session left (exited before its hub sent it); an
        archive-on session plans that cell (its own namespace): its hub uploads nothing and leaves the marker as it
        is; the next archive-off session sends the archive-off plans."""
        import decisions
        env = {k: v for k, v in os.environ.items() if k not in (decisions.ENV, revisit.NS_ENV)}
        with mock.patch.dict(os.environ, env, clear=True):
            self.addCleanup(revisit._NS_MEMO.clear)
            revisit._NS_MEMO.clear()
            cell = (14, 4824, 6159)
            off = self.build(0, cell)
            out = os.path.join(self.dirs[0], "share", "out")
            self.assertEqual(os.listdir(out), ["plans_w1s1_14_4824_6159"])
            os.environ[decisions.ENV] = "on"
            revisit._NS_MEMO.clear()
            self.assertEqual(revisit.namespace(self.dirs[0])[:1], ("dec",))
            on = self.hubs[0] = mpshare.Hub(self.wire[0].append, self.dirs[0], lambda: plan_store(self.dirs[0]))
            self.assertTrue(on.hello())
            pc = plan_store(self.dirs[0], run="on")
            self.assertTrue(pc.store(cell, [], [], [], [], persist=True))
            self.assertIsNotNone(pc._kept(cell), "the archive-on session's own plans")
            self.assertEqual(on.upload_built(), 0, "an archive-on session uploads nothing")
            self.flush(0)
            self.assertEqual(os.listdir(out), ["plans_w1s1_14_4824_6159"], "the marker left as it was")
            self.assertEqual(self.plugin.store, {}, "nothing sent")
            on.close()
            os.environ[decisions.ENV] = "off"
            revisit._NS_MEMO.clear()
            a = self.hubs[0] = mpshare.Hub(self.wire[0].append, self.dirs[0], lambda: plan_store(self.dirs[0]))
            a.hello()
            self.assertEqual(a.upload_built(), 1, "the archive-off session sends the plans")
            self.flush(0)
            self.assertEqual(os.listdir(out), [])
            iid = mpshare.item_id(a.code, "plans/w1s1/14_4824_6159")
            self.assertIn(iid, self.plugin.store)
            b = self.hubs[1]
            b.hello()
            b.prefetch(*__import__("mapcells").CellKey(*cell).center())
            self.flush(1)
            self.assertEqual(plan_store(self.dirs[1], run="other")._kept(cell).read(), off, "the archive-off plans")

    def _decseen(self, n):
        """Player n's cache as one the archive was on for once (decisions/ made), now off: a decseen session, as
        earthd exports it to its road processes. -> the namespace."""
        import decisions
        os.makedirs(os.path.join(self.dirs[n], decisions.SUBDIR), exist_ok=True)
        os.environ[decisions.ENV] = "off"
        os.environ.pop(revisit.NS_ENV, None)
        revisit._NS_MEMO.clear()
        seen = revisit.namespace(self.dirs[n])
        self.assertEqual(seen, ("decseen", revisit.DEC_EPOCH))
        os.environ[revisit.NS_ENV] = revisit.namespace_value(seen)
        revisit._NS_MEMO.clear()
        return seen

    def test_decseen_session_uploads_its_own_plans_and_leaves_plain_markers(self):
        """tq557 iso-D (Codex r6 P2-2; was iso-C's "notes none", Codex r5 P3): a marker a () session left (a cache
        without decisions/, exited before its hub sent it); the archive then on once (decisions/ made); the next
        archive-off session is a decseen one. It cannot find the () plans (its own namespace): the () marker is neither
        sent nor removed. Its OWN plans (planned here, archive off) are noted in its own queue and sent: they reach a
        peer. Its queue is not the () one: a () marker never meets a decseen plan key."""
        import decisions
        env = {k: v for k, v in os.environ.items() if k not in (decisions.ENV, revisit.NS_ENV)}
        with mock.patch.dict(os.environ, env, clear=True):
            self.addCleanup(revisit._NS_MEMO.clear)
            revisit._NS_MEMO.clear()
            cell, mine = (14, 4824, 6159), (14, 4824, 6160)
            self.assertEqual(revisit.namespace(self.dirs[0]), ())
            self.build(0, cell)
            out = os.path.join(self.dirs[0], "share", "out")
            self.assertEqual(os.listdir(out), ["plans_w1s1_14_4824_6159"])
            seen = self._decseen(0)
            self.assertIsNone(plan_store(self.dirs[0])._kept(cell), "the () plans not read in a decseen session")
            h = self.hubs[0] = mpshare.Hub(self.wire[0].append, self.dirs[0], lambda: plan_store(self.dirs[0]))
            self.assertTrue(h.hello())
            data = self.build(0, mine)
            own = mpshare.out_dir(self.dirs[0], seen)
            self.assertNotEqual(own, out)
            self.assertEqual(os.listdir(own), ["plans_w1s1_14_4824_6160"], "its own plans noted in its own queue")
            self.assertEqual(h.upload_built(), 1, "a decseen session sends its own plans")
            self.flush(0)
            self.assertEqual(os.listdir(out), ["plans_w1s1_14_4824_6159"], "the () marker left as it was")
            self.assertEqual(os.listdir(own), [])
            self.assertEqual(list(self.plugin.store), [mpshare.item_id(h.code, "plans/w1s1/14_4824_6160")],
                             "only its own plans sent")
            del os.environ[revisit.NS_ENV]          # (the peer: an archive-off player on a cache without decisions/)
            revisit._NS_MEMO.clear()
            self.assertEqual(revisit.namespace(self.dirs[1]), ())
            b = self.hubs[1]
            b.hello()
            self.assertEqual(b.code, h.code, "a decseen session shares with () sessions (both archive off)")
            b.prefetch(*__import__("mapcells").CellKey(*mine).center())
            self.flush(1)
            got = plan_store(self.dirs[1], run="other")._kept(mine)
            self.assertIsNotNone(got, "the decseen session's plans reached the peer")
            self.assertEqual(got.read(), data)
            self.assertIsNone(plan_store(self.dirs[1], run="other")._kept(cell), "not the () marker's plans")

    def test_archive_on_session_leaves_both_queues_and_notes_none(self):
        """tq557 iso-D (Codex r6 P2-2): an archive-on session neither notes its plans nor touches a () or a decseen
        marker; the decseen queue is sent by the next decseen session after it."""
        import decisions
        env = {k: v for k, v in os.environ.items() if k not in (decisions.ENV, revisit.NS_ENV)}
        with mock.patch.dict(os.environ, env, clear=True):
            self.addCleanup(revisit._NS_MEMO.clear)
            revisit._NS_MEMO.clear()
            plain, seen_cell, on_cell = (14, 4824, 6159), (14, 4824, 6160), (14, 4824, 6161)
            self.build(0, plain)
            seen = self._decseen(0)
            self.build(0, seen_cell)
            out, own = os.path.join(self.dirs[0], "share", "out"), mpshare.out_dir(self.dirs[0], seen)
            before = (sorted(os.listdir(out)), sorted(os.listdir(own)))
            self.assertEqual(before, (["plans_w1s1_14_4824_6159"], ["plans_w1s1_14_4824_6160"]))
            os.environ[decisions.ENV] = "on"
            del os.environ[revisit.NS_ENV]
            revisit._NS_MEMO.clear()
            ns = revisit.namespace(self.dirs[0])
            self.assertEqual(ns[:1], ("dec",))
            self.assertIsNone(mpshare.out_dir(self.dirs[0], ns), "an archive-on session has no queue")
            os.environ[revisit.NS_ENV] = revisit.namespace_value(ns)
            revisit._NS_MEMO.clear()
            on = self.hubs[0] = mpshare.Hub(self.wire[0].append, self.dirs[0], lambda: plan_store(self.dirs[0]))
            self.assertTrue(on.hello())
            pc = plan_store(self.dirs[0], run="on")
            self.assertTrue(pc.store(on_cell, [], [], [], [], persist=True))
            self.assertIsNotNone(pc._kept(on_cell))
            self.assertEqual(on.upload_built(), 0, "an archive-on session uploads nothing")
            self.flush(0)
            self.assertEqual((sorted(os.listdir(out)), sorted(os.listdir(own))), before, "both queues as they were")
            self.assertEqual(sorted(os.listdir(os.path.join(self.dirs[0], "share"))),
                             sorted(["active", "out", os.path.basename(own)]), "no other queue made")
            self.assertEqual(self.plugin.store, {}, "nothing sent")
            on.close()
            self._decseen(0)
            again = self.hubs[0] = mpshare.Hub(self.wire[0].append, self.dirs[0], lambda: plan_store(self.dirs[0]))
            again.hello()
            self.assertEqual(again.upload_built(), 1, "the next decseen session sends its queue's plans")
            self.assertEqual(os.listdir(out), ["plans_w1s1_14_4824_6159"])

    def _old_store(self, cell, data, code):
        """The plugin's store as a previous release left it: cell's plans uploaded under code (zlib, one chunk)."""
        import zlib
        key = f"plans/w1s1/{cell[0]}_{cell[1]}_{cell[2]}"
        self.plugin.store[mpshare.item_id(code, key)] = ([mpshare.b64e(zlib.compress(data, 6))], 1)

    def test_previous_sharing_code_entries_not_imported(self):
        """tq557 iso-D (Codex r6 P1-1): the plugin keeps uploads across sessions. Plans a previous release uploaded
        (under the sharing code db446ba51 / fc0e80793 gave: mpshare.expect_code of the unchanged expect; possibly
        made from the decision archive's facts) are never asked for nor kept by this release's peer, archive off or
        on; plans uploaded under the new code are."""
        import decisions
        cell = (14, 4824, 6159)
        scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, scratch, True)
        pc = plan_store(scratch)
        self.assertTrue(pc.store(cell, [], [], [], [], persist=True))
        stale = pc._kept(cell).read()
        self.assertTrue(mpshare.valid_plans(stale))
        for mode in ("off", "on"):
            with self.subTest(archive=mode):
                env = {k: v for k, v in os.environ.items() if k not in (decisions.ENV, revisit.NS_ENV)}
                env[decisions.ENV] = mode
                d = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, d, True)
                with mock.patch.dict(os.environ, env, clear=True):
                    self.addCleanup(revisit._NS_MEMO.clear)
                    revisit._NS_MEMO.clear()
                    self.plugin = FakePlugin()
                    old_code = mpshare.expect_code(plan_store(d)._bake_expect())
                    self._old_store(cell, stale, old_code)
                    b = self.hubs[1] = mpshare.Hub(self.wire[1].append, d, lambda d=d: plan_store(d, run="other"))
                    self.assertTrue(b.hello())
                    self.assertNotEqual(b.code, old_code, "not the previous releases' sharing code")
                    b.prefetch(*__import__("mapcells").CellKey(*cell).center())
                    self.flush(1)
                    self.assertIsNone(plan_store(d, run="other")._kept(cell), "the previous entry not imported")
                    self.assertEqual(b.stats["kept"], 0)
                    self.assertGreater(b.stats["missed"], 0, "asked under the new code: the plugin has none")
                    self._old_store(cell, stale, b.code)    # (the same plans uploaded under the new code: they arrive)
                    b.missed.clear()
                    b.prefetch(*__import__("mapcells").CellKey(*cell).center())
                    self.flush(1)
                    self.assertEqual(plan_store(d, run="other")._kept(cell).read(), stale)
                    self.assertEqual(b.stats["kept"], 1)

    def test_restart_after_the_epoch_moved(self):
        """tq557 Codex r8 P3: a receiver that imported a plan in a release before (the epoch before: ISO_EPOCH 0 here,
        every key and the sharing code read it at call time) and kept an upload marker for it restarts on this release:
        the plan it imported is neither read locally nor sent from the surviving marker; nothing is deleted."""
        import decisions
        cell = (14, 4824, 6159)
        d = self.dirs[1]
        env = {k: v for k, v in os.environ.items() if k not in (decisions.ENV, revisit.NS_ENV)}
        with mock.patch.dict(os.environ, env, clear=True):
            self.addCleanup(revisit._NS_MEMO.clear)
            revisit._NS_MEMO.clear()
            stale = self.build(0, cell)
            with mock.patch.object(revisit, "ISO_EPOCH", 0), mock.patch.object(revisit, "ISO_TAG", "iso0"):
                b = self.hubs[1] = mpshare.Hub(self.wire[1].append, d, lambda: plan_store(d))
                self.assertTrue(b.hello())
                old_code = b.code
                self._old_store(cell, stale, old_code)
                b.prefetch(*__import__("mapcells").CellKey(*cell).center())
                self.flush(1)
                self.assertEqual(plan_store(d)._kept(cell).read(), stale, "(imported in the release before)")
                files = {os.path.join(r, f) for r, _, fs in os.walk(d) for f in fs}
                out = mpshare.out_dir(d, revisit.namespace(d))
                os.makedirs(out, exist_ok=True)
                marker = os.path.join(out, "plans_w1s1_%d_%d_%d" % cell)
                with open(marker, "w"):
                    pass                    # (its upload marker, left by that session's end)
                b.close()
            revisit._NS_MEMO.clear()
            self.plugin = FakePlugin()
            again = self.hubs[1] = mpshare.Hub(self.wire[1].append, d, lambda: plan_store(d))
            self.assertTrue(again.hello())
            self.assertNotEqual(again.code, old_code, "a new sharing code")
            self.assertIsNone(plan_store(d)._kept(cell), "the plan imported before: not read")
            self.assertEqual(again.upload_built(), 0, "the surviving marker sends nothing")
            self.flush(1)
            self.assertEqual(self.plugin.store, {}, "nothing uploaded under the new code")
            self.assertEqual(sorted(f for f in files if not os.path.exists(f) and f != marker), [],
                             "the plan imported before: not deleted")

    def test_prefetch_asks_only_for_what_is_missing_and_not_again_soon(self):
        b = self.hubs[1]
        b.hello()
        self.flush(1)
        here = (14, 4824, 6159)
        self.build(1, here)
        la, lo = __import__("mapcells").CellKey(*here).center()
        t0 = time.monotonic()
        n = b.prefetch(la, lo, now=t0)
        self.assertGreater(n, 4)
        asked = {v[1] for v in b.wanted.values()}
        self.assertNotIn(here, asked, "had: not asked")
        self.flush(1)
        self.assertEqual(b.stats["missed"], n, "the server had none")
        self.assertEqual(b.prefetch(la, lo, now=t0 + 5.0), 0, "missed just now: not asked again")
        self.assertEqual(b.prefetch(la, lo, now=time.monotonic() + mpshare.ASK_AGAIN_S + 1), n, "later: again")

    def test_ahead_of_the_car(self):
        b = self.hubs[1]
        b.hello()
        la, lo = 40.75, -73.98
        n0 = b.prefetch(la, lo, 0.0, 0.0, now=0.0)
        b.wanted.clear()
        n1 = b.prefetch(la, lo, 0.0, 60.0, now=0.0)       # (60 m/s north: 1.2 km ahead in AHEAD_S)
        self.assertGreater(n1, n0, "the cells ahead too")

    def test_what_is_refused(self):
        b = self.hubs[1]
        b.hello()
        cell = (14, 4824, 6159)
        key = "plans/w1s1/14_4824_6159"
        iid = mpshare.item_id(b.code, key)

        def offer(data, wanted=True, key_=key, z=None):
            if wanted:
                b.wanted[iid] = (key_, cell, time.monotonic())
            b.on_data("S|" + json.dumps({"t": "c", "id": "x" + str(len(data)), "i": 0, "n": 1, "iid": iid, "key": key,
                                         "c": b.code, "z": z, "d": mpshare.b64e(data)}))
        good = self.build(0, cell)
        offer(good, wanted=False)
        self.assertEqual(b.stats["unasked"], 1, "not asked for: not taken")
        offer(b"not an npz")
        bad = io.BytesIO()
        np.savez(bad, meta=np.frombuffer(json.dumps({"plans": []}).encode(), np.uint8),
                 evil=np.array([object()], dtype=object))
        offer(bad.getvalue())
        offer(pickle.dumps({"plans": []}))
        offer(good, key_="plans/w0s1/14_4824_6159")      # (another signature than ours)
        import zlib
        offer(zlib.compress(b"\0" * (mpshare.ITEM_MAX + 10)), z=1)     # (a bomb: a little that inflates past the cap)
        self.assertEqual(b.stats["refused"], 5)
        self.assertIsNone(plan_store(self.dirs[1])._kept(cell))
        offer(good)
        self.assertIsNotNone(plan_store(self.dirs[1])._kept(cell), "and the real one is")

    def test_local_only_cells_neither_asked_nor_taken(self):
        import roadz
        b = self.hubs[1]
        b.hello()
        zurich = (14, 8580, 5737)
        saved = roadz.TLM_URL, roadz.TLM_DIR
        try:
            roadz.TLM_URL, roadz.TLM_DIR = "https://cells.example/tlm", ""
            self.assertTrue(mpshare.local_only(zurich))
            la, lo = __import__("mapcells").CellKey(*zurich).center()
            b.prefetch(la, lo, now=time.monotonic())
            self.assertNotIn(zurich, {v[1] for v in b.wanted.values()}, "Swiss heights here: not asked")
            key = "plans/w1s1/14_8580_5737"
            iid = mpshare.item_id(b.code, key)
            b.wanted.clear()
            b.wanted[iid] = (key, zurich, time.monotonic())
            good = self.build(0, (14, 4824, 6159))
            refused = b.stats["refused"]
            b.on_data("S|" + json.dumps({"t": "c", "id": "xz", "i": 0, "n": 1, "iid": iid, "key": key, "c": b.code,
                                         "z": None, "d": mpshare.b64e(good)}))
            self.assertEqual(b.stats["refused"], refused + 1, "another player's plans: not kept under our tagged key")
            self.assertIsNone(plan_store(self.dirs[1])._kept(zurich))
            roadz.TLM_URL = ""
            self.assertFalse(mpshare.local_only(zurich))
        finally:
            roadz.TLM_URL, roadz.TLM_DIR = saved

    def test_a_road_process_waits_a_little_for_a_cell_coming(self):
        b = self.hubs[1]
        b.hello()
        cell = (14, 4824, 6159)
        data = self.build(0, cell)
        la, lo = __import__("mapcells").CellKey(*cell).center()
        b.prefetch(la, lo)
        self.assertTrue(mpshare.coming(self.dirs[1], "w1s1", cell), "asked: coming")
        iid = mpshare.item_id(b.code, "plans/w1s1/14_4824_6159")
        msg = "S|" + json.dumps({"t": "c", "id": "late", "i": 0, "n": 1, "iid": iid, "key": "plans/w1s1/14_4824_6159",
                                 "c": b.code, "d": mpshare.b64e(data)})
        # (the road process's wait on plancache's clock, made virtual: the server's answer half a second in; the
        # wait's length is its sleeps counted, not wall time, which a loaded gate stretched past COMING_WAIT_S)
        clock = _VirtualClock({0.5: lambda: b.on_data(msg)})
        pc = plan_store(self.dirs[1], run="worker")
        with mock.patch.object(plancache, "time", clock):
            got, mine = pc.claim(cell)
        self.assertIsNotNone(got, "the road process took the server's plans")
        self.assertFalse(mine)
        self.assertEqual(pc.stats.get("shared"), 1, "taken in the wait, not planned or read after it")
        self.assertFalse(clock.at, "the answer came in the wait")
        self.assertLess(clock.t, mpshare.COMING_WAIT_S, "waited a little: until the plans came, not the whole wait")
        self.assertEqual(clock.sleeps, 5, "0.1 s polls until the answer at 0.5 s")
        self.assertFalse(mpshare.coming(self.dirs[1], "w1s1", cell), "arrived: no longer coming")
        other = (14, 4824, 6160)                                  # (missed: planned here at once)
        b.on_data("S|" + json.dumps({"t": "m", "items": [mpshare.item_id(b.code, "plans/w1s1/14_4824_6160")]}))
        self.assertFalse(mpshare.coming(self.dirs[1], "w1s1", other))
        clock = _VirtualClock({})
        with mock.patch.object(plancache, "time", clock):
            got, mine = plan_store(self.dirs[1], run="worker").claim(other)
        self.assertTrue(mine and got is None)
        self.assertEqual(clock.sleeps, 0, "missed: planned here at once, no wait")

    def test_not_noted_outside_a_session(self):
        self.hubs[0].close()
        self.build(0, (14, 1, 2))
        self.assertEqual(os.listdir(os.path.join(self.dirs[0], "share", "out")), [])

    def test_paced(self):
        a = self.hubs[0]
        a.hello()
        a.send_item("plans/w1s1/14_1_2", os.urandom(10 * mpshare.CHUNK))
        a.tokens, a.t_tokens = 0.0, time.monotonic()
        a.out.popleft()                                     # (the hello)
        wait = a.pump()
        self.assertEqual(self.wire[0], [], "an empty bucket: nothing yet")
        self.assertGreater(wait, 0.0)

    def test_no_plan_sharing_in_an_endpoint_session(self):
        """Round 2 #16: an endpoint session (per-start keys, no verified heights release) shares no plans: no hello,
        nothing marked for upload, no pack fetched or read."""
        from unittest import mock
        import bakepack
        os.makedirs(os.path.join(self.dirs[0], mpshare.SUBDIR), exist_ok=True)
        open(os.path.join(self.dirs[0], mpshare.SUBDIR, "active"), "w").close()
        self.assertTrue(mpshare.active(self.dirs[0]))
        with mock.patch.multiple(revisit, _endpoint=[(True, "s" + "0" * 24)], _switches=[], _code=[]):
            self.assertFalse(self.hubs[0].hello())
            self.assertFalse(mpshare.active(self.dirs[0]))
            self.assertIsNone(bakepack.find(self.dirs[0], "k", {}))
            with mock.patch.dict(bakepack._sync, {"busy": False, "at": float("-inf")}):
                self.assertEqual(bakepack.sync(self.dirs[0], object(), object(), 0.0, 0.0, "w1s1", now=1e9), [])

    def test_plugin_relays_only_between_plans_codes(self):
        """Round 2 #16: the plugin relays between two players only when both said a plans code (none said: none)."""
        import shutil as _sh
        import subprocess
        lj = _sh.which("luajit")
        if lj is None:
            self.skipTest("no luajit")
        main = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                            "beammp", "Server", "BeamNGEarth", "main.lua")
        lua = (f"local G = dofile({json.dumps(main)})\n"
               "G.players[1] = {lat = 0, lon = 0}; G.players[2] = {lat = 0, lon = 0}\n"
               "G.sh.seen[1] = {codes = {}}; G.sh.seen[2] = {codes = {}}\n"
               "local none = G.nearShare(1, 2)\n"
               "G.sh.seen[1].codes.plans = 'aaaaaaaaaaaaaaaa'; G.sh.seen[2].codes.plans = 'aaaaaaaaaaaaaaaa'\n"
               "io.write(tostring(none), ' ', tostring(G.nearShare(1, 2)))\n")
        out = subprocess.run([lj, "-e", lua], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stdout.strip(), "false true", out.stderr)



class OwnerTest(unittest.TestCase):
    def test_stable_and_weighted(self):
        two = [{"id": "1", "w": 1.0}, {"id": "2", "w": 1.0}]
        keys = [f"k{i}" for i in range(4000)]
        got = Counter(mpshare.owner(two, k) for k in keys)
        self.assertLess(abs(got["1"] - got["2"]), 300, "about half each")
        three = two + [{"id": "3", "w": 2.0}]
        moved = [k for k in keys if mpshare.owner(three, k) not in (mpshare.owner(two, k), "3")]
        self.assertEqual(moved, [], "a joiner takes items only for itself")
        self.assertIsNone(mpshare.owner([], "k"))


if __name__ == "__main__":
    unittest.main()
