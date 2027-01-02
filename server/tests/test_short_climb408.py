"""tq408 slice A: BNGE_SHORT_CLIMB (off by default). A road geotile whose short result is the 3rd or later in a row
with the very same identity waits SHORT_RETRY_MAX_S (120 s) from that result, not the stock short_retry_s(n) (12, 24,
48, 96 s): GeoTracker._built's last block, its deck guard's restore (on_pose) and its state (GeoTracker.ident).
Envelope: stock deadline <= climbed deadline <= result time + 120 s; what is built and sent never changes, only when a
short tile is built again. Off: no ident, every deadline and message base's.

Synthetic worker results straight into GeoTracker._built (as test_skin_resend375), on a controlled clock. Run from
server/tests (imports test_roads' FRAME for the on_pose cases)."""
import concurrent.futures
import os
import random
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import geodesy  # noqa: E402
import geotiles  # noqa: E402
import roads  # noqa: E402

LAT, LON = 39.2834, -76.5934
MAX = roads.SHORT_RETRY_MAX_S


class Clock:
    """roads.time with monotonic() under the test's control."""

    def __init__(self, t=1000.0):
        self.t = float(t)

    def monotonic(self):
        return self.t

    def __getattr__(self, name):
        return getattr(time, name)


class Conn:
    def __init__(self):
        self.msgs = []
        self.s = None

    def send(self, m):
        self.msgs.append(m)


def result(content_h="c1", content_short=False, skin_h="s1", skin_short=False, cached_skin=False, exact=None,
           exact_short=False, deck_hash=None, follow=None, content=True, skin=True):
    """A worker result. cached_skin: as blockworker._geo_skin's cache hit returns it ({"lift", "h"}: no "complete")."""
    res = {"exact": dict(exact or {}), "time": {}}
    if content:
        info = {"h": content_h, "parts": {}}
        if content_short:
            info["complete"] = False
        res["content"] = ("/x/rg.json", 1, info, [])
    else:
        res["content"] = None
    if skin:
        meta = {"lift": 0.0, "h": skin_h} if cached_skin else {"h": skin_h, "names": {"road": "r"}}
        if skin_short:
            meta["complete"] = False
        res["skin"] = ("/x/rs.json", meta)
    if exact_short:
        res["exact_short"] = True
    if deck_hash is not None:
        res["exact_deck_hash"] = deck_hash
    if follow is not None:
        res["deck_follow"] = follow
    return res


def tracker():
    t = roads.GeoTracker()
    t.aid, t.frame = 1, geodesy.EnuFrame(LAT, LON)
    return t


class Base(unittest.TestCase):
    def setUp(self):
        self.key = geotiles.tile_of(LAT, LON)
        self.clock = Clock()
        p = mock.patch.object(roads, "time", self.clock)
        p.start()
        self.addCleanup(p.stop)

    def deliver(self, tr, res, content=True, skin=True, make=None, aid=1, on=True, conn=None, gen=None, key=None,
                exc=None):
        fut = concurrent.futures.Future()
        if exc is not None:
            fut.set_exception(exc)
        else:
            fut.set_result(res)
        with mock.patch.object(roads, "SHORT_CLIMB", on):
            tr._built(conn or Conn(), aid, key or self.key, fut, content, skin, make, gen)

    def climbed(self, tr, t0):
        """Whether the tile's deadline is the climbed one (result time t0 + 120 s)."""
        return tr.retry.get(self.key) == t0 + MAX

    def stock_after(self, tr, t0):
        return t0 + roads.short_retry_s(tr.shorts[self.key])

    def three(self, tr, res_fn=None, content=True, skin=True, make=None, step=200.0, n=3, **kw):
        """n identical results, step s apart (past any wait). Returns the last result's time."""
        res_fn = res_fn or (lambda: result(content_short=True, skin_short=True))
        for _ in range(n):
            self.clock.t += step
            self.deliver(tr, res_fn(), content=content, skin=skin, make=make, **kw)
        return self.clock.t


class RuleTest(Base):
    """T2: the base case climbs at the 3rd identical short result; each rule of A1 alone keeps the stock deadline."""

    def test_adaptive_wait_needs_matching_installed_skin_and_two_identical_results(self):
        with mock.patch.object(roads.staging, "ADAPTIVE", True), mock.patch.object(roads.staging, "REUSE", True):
            for ack, same in ((True, True), (False, True), (True, False)):
                tr = tracker()
                self.deliver(tr, result(content_short=True, skin_short=True), on=False)
                if ack:
                    tr.confirm_skins(1, [tr.skin_receipts[self.key]])
                self.clock.t += 5
                self.deliver(tr, result(content_short=True, skin_short=True, skin_h="s1" if same else "s2"), on=False)
                self.assertEqual(self.climbed(tr, self.clock.t), ack and same)
                if ack and same:
                    tr.reskin([self.key])
                    self.assertEqual(tr.retry[self.key], self.stock_after(tr, self.clock.t))

    @mock.patch.object(roads.staging, "ADAPTIVE", True)
    @mock.patch.object(roads.staging, "REUSE", True)
    def test_only_confirmed_costly_first_retry_yields_to_unsent_roads(self):
        k = self.key
        for case in ("ready", "cheap", "unconfirmed", "deck", "exact", "late", "swap", "changed", "busy"):
            with self.subTest(case=case):
                tr = tracker()
                tr.car = {k} if case == "ready" else {k, (1, 2)}
                res = result(content_short=True, skin_short=True, exact_short=case == "exact")
                res["time"]["content_cpu"] = 0.1 if case == "cheap" else 5.
                self.deliver(tr, res, on=False)
                token = tr.skin_receipts[k]
                t = self.clock.t
                stock = t + roads.short_retry_s(1)
                self.assertEqual(tr.retry[k], stock)
                if case == "deck":
                    tr.deck_first = [k]
                if case == "late":
                    self.clock.t += 4
                if case == "swap":
                    tr.swap_begin(1)
                if case == "changed":
                    tr.reskin([k])
                tr.confirm_skins(1, [token if case != "unconfirmed" else "bad"])
                due = t + roads.short_retry_s(4) if case == "busy" else stock
                self.assertEqual((tr.retry[k], tr.short_due[k]), (due, due))
                if case == "busy":
                    tr.reskin([k])
                    self.assertEqual((tr.retry[k], tr.short_due[k]), (stock, stock))

    def test_third_identical_short_result_climbs(self):
        tr = tracker()
        t = self.three(tr, n=2)
        self.assertEqual(tr.retry[self.key], self.stock_after(tr, t), "2nd: stock")
        t = self.three(tr, n=1)
        self.assertEqual(tr.shorts[self.key], 3, "n is stock's")
        self.assertTrue(self.climbed(tr, t), "3rd identical: result time + 120 s")
        self.assertEqual(tr.short_due[self.key], tr.retry[self.key])
        t = self.three(tr, n=1)
        self.assertTrue(self.climbed(tr, t), "4th: still 120 s from its own result, never more")

    @mock.patch.object(roads.staging, "ADAPTIVE", False)
    def test_off_never_climbs_and_keeps_no_state(self):
        """T6: off is base: every deadline short_retry_s(n) from its result, no ident."""
        tr = tracker()
        for n in range(1, 9):
            self.clock.t += 500.0
            self.deliver(tr, result(content_short=True, skin_short=True), on=False)
            self.assertEqual(tr.retry[self.key], self.clock.t + roads.short_retry_s(n))
            self.assertEqual(tr.short_due[self.key], tr.retry[self.key])
        self.assertNotIn("ident", tr.__dict__)
        self.assertFalse(roads.SHORT_CLIMB, "default off (BNGE_SHORT_CLIMB unset in tests)")

    def assert_stock(self, tr, t, why):
        self.assertEqual(tr.retry.get(self.key), self.stock_after(tr, t), why)

    def test_old_anchor(self):
        tr = tracker()
        self.three(tr, n=2)
        tr.aid = 2
        self.clock.t += 200.0
        self.deliver(tr, result(content_short=True, skin_short=True), aid=1)
        self.assertNotEqual(tr.retry.get(self.key), self.clock.t + MAX, "rule 1: aid != self.aid")

    def test_stale(self):
        tr = tracker()
        t = self.three(tr, res_fn=lambda: dict(result(content_short=True, skin_short=True), stale=True))
        self.assert_stock(tr, t, "rule 2: stale")

    def test_swap_open(self):
        tr = tracker()
        self.three(tr, n=2)
        tr.swap = "tok"
        t = self.three(tr, n=1)
        self.assert_stock(tr, t, "rule 2: a swap open")

    def test_obsolete_skin(self):
        tr = tracker()
        self.three(tr, n=2)
        t = self.three(tr, n=1, gen=(tr.skin_gen, 7))
        self.assert_stock(tr, t, "rule 2: an obsolete skin")

    def test_make_not_auto(self):
        tr = tracker()
        t = self.three(tr, make={"deck": {"pivot": 0.0}})
        self.assert_stock(tr, t, "rule 2: make other than None / auto")

    def test_make_auto_climbs(self):
        tr = tracker()
        t = self.three(tr, make="auto")
        self.assertTrue(self.climbed(tr, t))

    def test_exact_only_job(self):
        tr = tracker()
        t = self.three(tr, res_fn=lambda: result(content=False, skin=False, exact_short=True), content=False,
                       skin=False, make="auto")
        self.assert_stock(tr, t, "rule 2: neither content nor skin asked")

    def test_deck_first(self):
        tr = tracker()
        tr.deck_first = {self.key}
        t = self.three(tr)
        self.assert_stock(tr, t, "rule 2: a tile the deck guard waits on")

    def test_differing_result_counts_one(self):
        tr = tracker()
        self.three(tr, n=2)
        t = self.three(tr, n=1, res_fn=lambda: result(content_h="c2", content_short=True, skin_short=True))
        self.assert_stock(tr, t, "rule 3: a differing 3rd result")
        t = self.three(tr, n=1, res_fn=lambda: result(content_h="c2", content_short=True, skin_short=True))
        self.assert_stock(tr, t, "its 2nd")
        t = self.three(tr, n=1, res_fn=lambda: result(content_h="c2", content_short=True, skin_short=True))
        self.assertTrue(self.climbed(tr, t), "its 3rd")

    def test_each_identity_slot_differs(self):
        tr = tracker()
        variants = [dict(skin_h="s2"), dict(exact={"deck": "/x/d"}), dict(exact_short=True), dict(deck_hash="d1"),
                    dict(follow={"a": 1})]
        for v in variants:
            with self.subTest(v=v):
                tr = tracker()
                self.three(tr, n=2, make="auto")
                t = self.three(tr, n=1, make="auto", res_fn=lambda: result(content_short=True, skin_short=True, **v))
                self.assert_stock(tr, t, f"rule 3: {v}")

    def test_skin_without_h(self):
        tr = tracker()
        t = self.three(tr, res_fn=lambda: result(content_short=True, skin_short=True, skin_h=None))
        self.assert_stock(tr, t, "no identity: an asked skin without h")
        self.assertNotIn(self.key, tr.__dict__.get("ident", {}))

    def test_content_without_h(self):
        tr = tracker()
        t = self.three(tr, res_fn=lambda: result(content_h=None, content_short=True, skin_short=True))
        self.assert_stock(tr, t, "no identity: an asked content without h")

    def test_asked_part_missing(self):
        tr = tracker()
        t = self.three(tr, res_fn=lambda: result(content_short=True, skin=False))
        self.assert_stock(tr, t, "no identity: an asked skin that did not come back")

    def test_skin_resends_owed(self):
        """Rule 4: a short skin climbs only once both identical re-sends went (skin_same read after _built's update)."""
        tr = tracker()
        self.three(tr, n=2)
        tr.skin_same[self.key] = 0          # (as if only one identical re-send so far)
        t = self.three(tr, n=1)
        self.assertEqual(tr.skin_same[self.key], 1)
        self.assert_stock(tr, t, "rule 4: a re-send still owed")
        t = self.three(tr, n=1)
        self.assertTrue(self.climbed(tr, t), "both sent: climbs")

    def test_short_content_whole_skin_climbs(self):
        """Rule 4 as changed in r3: a whole skin owes nothing (it is deduplicated, skin_same never written)."""
        tr = tracker()
        t = self.three(tr, res_fn=lambda: result(content_short=True))
        self.assertTrue(self.climbed(tr, t))

    def test_short_content_cached_whole_skin_climbs(self):
        """Codex r3 amendment (A1): a cached whole skin comes back with h and no "complete" (blockworker._geo_skin's
        cache hit); it is whole, as _built reads it, and short content with it climbs."""
        tr = tracker()
        t = self.three(tr, res_fn=lambda: result(content_short=True, cached_skin=True))
        self.assertTrue(self.climbed(tr, t))

    def test_short_skin_only_retries_climb(self):
        """Whole content then a short skin: its retries ask the skin alone; the 3rd identical one climbs."""
        tr = tracker()
        self.clock.t += 200.0
        self.deliver(tr, result(skin_short=True))
        t = self.three(tr, n=2, content=False, res_fn=lambda: result(content=False, skin_short=True))
        self.assert_stock(tr, t, "content asked differs from the first: the 2nd identical")
        t = self.three(tr, n=1, content=False, res_fn=lambda: result(content=False, skin_short=True))
        self.assertTrue(self.climbed(tr, t))


class EnvelopeTest(Base):
    """T1: random result sequences fed to a stock tracker and a climbing one at the same times: every short result's
    deadline in the envelope, everything else (messages, sets, counts) equal."""

    VOLATILE = ("retry", "short_due", "ident", "frame")

    # Compare the scheduling policies with the same delivery token, as well as the same clock.
    @mock.patch("secrets.token_hex", lambda n: "ab" * n)
    @mock.patch.object(roads.staging, "ADAPTIVE", False)  # compare stock with SHORT_CLIMB alone
    def test_envelope(self):
        climbs = 0
        for seed in range(40):
            rng = random.Random(seed)
            a, b = tracker(), tracker()
            ca, cb = Conn(), Conn()
            steady = rng.random() < 0.5         # (mostly the same short result: the case the rule is for)
            for _ in range(30):
                # (as the scheduler: a tile is built again once its wait is over, the later one's here, roads.rs
                # expire dropping passed deadlines)
                self.clock.t = max(self.clock.t + rng.choice((1.0, 5.0, 30.0)), b.retry.get(self.key, 0.0))
                for tr in (a, b):
                    if tr.retry.get(self.key, 0.0) <= self.clock.t:
                        tr.retry.pop(self.key, None)
                content = self.key in a.redo or self.key not in a.sent or rng.random() < 0.1
                same = steady and rng.random() < 0.9
                res = result(content_h="c1" if same else rng.choice(("c1", "c1", "c2")),
                             content_short=same or rng.random() < 0.7,
                             skin_h="s1" if same else rng.choice(("s1", "s1", "s1", "s2")),
                             skin_short=same or rng.random() < 0.6,
                             cached_skin=not same and rng.random() < 0.3, content=content)
                make = None if same else rng.choice((None, None, "auto"))
                self.deliver(a, res, content=content, make=make, on=False, conn=ca)
                self.deliver(b, res, content=content, make=make, on=True, conn=cb)
                self.assertEqual(ca.msgs, cb.msgs, seed)
                da = {k: v for k, v in a.__dict__.items() if k not in self.VOLATILE}
                db = {k: v for k, v in b.__dict__.items() if k not in self.VOLATILE}
                self.assertEqual(da, db, seed)
                sa, sb = a.retry.get(self.key), b.retry.get(self.key)
                if self.key in a.shorts:
                    self.assertLessEqual(sa, sb, seed)
                    self.assertLessEqual(sb, self.clock.t + MAX, seed)
                    self.assertEqual(b.short_due[self.key], sb)
                    climbs += sb > sa
                else:
                    self.assertEqual(sa, sb, seed)
                self.assertNotIn("ident", a.__dict__)
        self.assertGreater(climbs, 20, "the sequences climb")

    def test_failed_build_after_a_climb(self):
        """T4: a failed build keeps fail_retry_s; the count is dropped."""
        tr = tracker()
        t = self.three(tr)
        self.assertTrue(self.climbed(tr, t))
        self.clock.t += 200.0
        e = OSError("net")
        self.deliver(tr, None, exc=e)
        self.assertEqual(tr.retry[self.key], self.clock.t + roads.fail_retry_s(1, e))
        self.assertNotIn(self.key, tr.ident)
        t = self.three(tr, n=1)
        self.assertNotEqual(tr.retry[self.key], t + MAX, "counted from 1 again")


class ResetTest(Base):
    """T5: a climbed tile's state goes wherever stock's short state goes."""

    def climbed_tracker(self):
        tr = tracker()
        t = self.three(tr)
        self.assertTrue(self.climbed(tr, t))
        return tr

    def test_drop(self):
        tr = self.climbed_tracker()
        tr._drop_tile(Conn(), 1, self.key)
        self.assertNotIn(self.key, tr.retry, "the climbed wait cleared as stock's")
        self.assertNotIn(self.key, tr.ident)

    def test_forget_left(self):
        """Codex tq408a r1 P2: a tile out of sent (again()) and left in its climbed wait is forgotten when stock's
        would be (its stock deadline expired by the scheduler), not held to the climbed one: a return builds it at
        once. Before its stock deadline both keep it."""
        for dt, gone in ((5.0, False), (50.0, True)):
            with self.subTest(dt=dt):
                out = []
                for on in (False, True):
                    tr = tracker()
                    self.clock.t = 5000.0
                    t = self.three(tr, on=on)
                    tr.sent.discard(self.key)
                    tr.redo.discard(self.key)
                    self.clock.t = t + dt
                    if tr.retry.get(self.key, 0.0) <= self.clock.t:
                        tr.retry.pop(self.key)          # (roads.rs expire, the pose's scheduler)
                    tr.wanted_at = {}
                    tr._forget_left_shorts(self.clock.t)
                    out.append(tr)
                a, b = out
                self.assertEqual(self.key in b.shorts, not gone)
                self.assertEqual(self.key in b.retry, not gone)
                self.assertEqual(self.key in b.ident, not gone)
                self.assertEqual(a.shorts, b.shorts)
                self.assertEqual(self.key in a.retry, self.key in b.retry)

    def test_forget_keeps_a_wanted_climbed_tile(self):
        tr = self.climbed_tracker()
        tr.sent.discard(self.key)
        tr.redo.discard(self.key)
        now = self.clock.t + 50.0
        tr.wanted_at = {self.key: now}
        tr._forget_left_shorts(now)
        self.assertIn(self.key, tr.retry, "a wanted tile keeps its climbed wait")

    def test_a_whole_result(self):
        tr = self.climbed_tracker()
        self.clock.t += 200.0
        self.deliver(tr, result())
        self.assertNotIn(self.key, tr.shorts)
        self.assertNotIn(self.key, tr.ident)

    def test_redo_all(self):
        tr = self.climbed_tracker()
        tr.redo_all()
        self.assertNotIn(self.key, tr.retry, "redo_all empties retry as stock")


class DeckGuardTest(Base):
    """T3 (A2): the deck guard on a climbed tile against a stock tracker fed the same results; the bypass is spent only
    when stock's own deadline is still ahead. And the Codex r3 amendment: redo_all during a climbed wait, then the
    guard with its bypass spent: nothing restored."""

    class Loop:
        def __init__(self, clock):
            self.clock = clock
            self.jobs = []

        def now(self):
            return self.clock.t

        def run_in_executor(self, _pool, _build, aid, gx, gy, content, skin, make):
            self.jobs.append((gx, gy))
            return concurrent.futures.Future()

    def setUp(self):
        super().setUp()
        from test_roads import FRAME
        self.frame = FRAME
        self.key = geotiles.tiles_near(FRAME, 0.0, 550.0, 1.0, exact=True)[0][:2]

    def pose(self, tr, on):
        loop = self.Loop(self.clock)
        with mock.patch.object(roads, "SHORT_CLIMB", on):
            tr.on_pose(SimpleNamespace(s=None, send=lambda m: None), 1, 0.0, 0.0, loop, None, vel=(0.0, 0.0),
                       frame=self.frame)
        tr.building.clear()
        tr.futs.clear()
        return loop.jobs

    def pair(self):
        out = []
        for on in (False, True):
            tr = roads.GeoTracker()
            tr.pool = object()
            self.pose(tr, on)
            out.append(tr)
        t0 = self.clock.t
        for _ in range(3):
            self.clock.t += 200.0
            for tr, on in zip(out, (False, True)):
                self.deliver(tr, result(content_short=True, skin_short=True), on=on)
        t = self.clock.t
        self.assertEqual(out[0].retry[self.key], t + 12)
        self.assertEqual(out[1].retry[self.key], t + MAX)
        self.assertGreater(t, t0)
        return out, t

    def test_guard_three_orders(self):
        for dt, spent in ((5.0, True), (50.0, False), (130.0, False)):
            with self.subTest(dt=dt):
                (a, b), t = self.pair()
                self.clock.t = t + dt
                a.deck_first = b.deck_first = {self.key}
                ja, jb = self.pose(a, False), self.pose(b, True)
                self.assertEqual(ja, jb, "the same tiles started")
                self.assertIn(self.key, jb, "built now, as stock")
                self.assertEqual(a.deck_retried, b.deck_retried)
                self.assertEqual(self.key in b.deck_retried, spent)
                self.assertIsNone(b.ident[self.key][2], "the saved stock deadline used once")

    def test_redo_all_during_a_climbed_wait_then_guard_with_bypass_spent(self):
        (a, b), t = self.pair()
        self.clock.t = t + 5.0
        for tr in (a, b):
            tr.redo_all()
            tr.deck_retried = {self.key}            # (its bypass spent earlier)
            tr.deck_first = {self.key}
        ja, jb = self.pose(a, False), self.pose(b, True)
        self.assertNotIn(self.key, b.retry, "redo_all's empty retry kept: no cooldown restored")
        self.assertEqual(ja, jb)
        self.assertIn(self.key, jb, "rebuilt at once, as stock")


class ShortClimbKeyTest(unittest.TestCase):
    """T7: BNGE_SHORT_CLIMB keys as unset, set directly and through the launcher's BNGE_SERVER_ENV."""

    def test_switch_keys_as_unset(self):
        import blockcache
        base = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_")}
        with mock.patch.dict(os.environ, base, clear=True):
            unset = blockcache.env_key()
            for env in ({"BNGE_SHORT_CLIMB": "1"}, {"BNGE_SHORT_CLIMB": "0"},
                        {"BNGE_SERVER_ENV": "BNGE_SHORT_CLIMB=1"},
                        {"BNGE_SERVER_ENV": "BNGE_SHORT_CLIMB=1 BNGE_JOBTRACE=/x/trace"}):
                with self.subTest(env=env), mock.patch.dict(os.environ, env):
                    self.assertEqual(blockcache.env_key(), unset)
            with mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": "A=1 B=2"}):
                plain = blockcache.env_key()
            self.assertNotEqual(plain, unset)
            for text in ("A=1 BNGE_SHORT_CLIMB=1 B=2", "BNGE_SHORT_CLIMB=1  A=1 B=2", "A=1 B=2 bnge_short_climb=1"):
                with self.subTest(text=text), mock.patch.dict(os.environ, {"BNGE_SERVER_ENV": text}):
                    self.assertEqual(blockcache.env_key(), plain)


if __name__ == "__main__":
    unittest.main()
