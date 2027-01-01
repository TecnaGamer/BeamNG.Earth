"""tq375: a road geotile built short is built again after short_retry_s (intended: tq204/tq206), but its skin, the same
bytes each time, went to the mod again at every retry (GeoTracker._built's "the mod has this skin" check needed the key
in skins, which a short skin leaves): a full skin swap in the mod every 2 min for good. GeoTracker.skin_kept: the skin
the mod holds for this anchor; an identical one is not sent again, a changed one is, and wherever the mod can have lost
it (a new anchor, a drop, again(), reskin, a swap given up, content sent again, a new tracker) it is sent again.
Round 2 (Codex P2): the mod tells no failure to apply a skin (roads.lua onSkin), so an identical short skin still goes
SKIN_SAME_RESENDS times at its retries, and once when the tile builds whole: bounded, the endless loop still ends.

Synthetic worker results straight into GeoTracker._built (no build), as test_deckseat's tracker tests do."""
import concurrent.futures
import os
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import geodesy  # noqa: E402
import geotiles  # noqa: E402
import roads  # noqa: E402

LAT, LON = 39.2834, -76.5934
R = getattr(roads, "SKIN_SAME_RESENDS", 2)     # (2 if missing: the tests run, and fail, on the code before it)


class Conn:
    def __init__(self):
        self.msgs = []

    def send(self, m):
        self.msgs.append(m)

    def types(self):
        return [m["type"] for m in self.msgs]

    def skins(self):
        return [m for m in self.msgs if m["type"] == "roads_skin"]


def result(content_h=None, content_short=False, skin_h="s1", skin_short=False):
    """A worker result: content (path, n, info) when content_h, its skin with digest skin_h."""
    content = None
    if content_h is not None:
        info = {"h": content_h, "parts": {}}
        if content_short:
            info["complete"] = False
        content = ("/x/rg.json", 1, info, [])
    meta = {"h": skin_h}
    if skin_short:
        meta["complete"] = False
    return {"content": content, "skin": ("/x/rs.json", meta), "exact": {}, "time": {}}


class SkinResendTest(unittest.TestCase):
    def setUp(self):
        self.key = geotiles.tile_of(LAT, LON)
        self.tr = roads.GeoTracker()
        self.tr.aid, self.tr.frame = 1, geodesy.EnuFrame(LAT, LON)
        self.conn = Conn()

    def deliver(self, res, content, aid=1, tr=None):
        tr = tr or self.tr
        fut = concurrent.futures.Future()
        fut.set_result(res)
        tr._built(self.conn, aid, self.key, fut, content, True, None)

    def first_short(self, exhaust=True):
        """The tile's first build: content whole, skin short (digest s1); exhaust: then its SKIN_SAME_RESENDS identical
        short retries (sent)."""
        self.deliver(result(content_h="c1", skin_short=True), True)
        self.assertEqual(self.conn.types(), ["roads_tile", "roads_skin"])
        self.assertNotIn(self.key, self.tr.skins)
        self.assertIn(self.key, self.tr.retry)
        if exhaust:
            for _ in range(R):
                self.deliver(result(skin_short=True), False)
            self.assertEqual(len(self.conn.skins()), 1 + R)

    @patch.object(roads.staging, "REUSE", True)
    def test_only_a_confirmed_current_skin_skips_recovery(self):
        self.first_short(exhaust=False)
        token = self.conn.skins()[-1]["skinReceipt"]
        self.tr.confirm_skins(2, [token])
        self.tr.confirm_skins(1, [None, {}, True, "x" * 16])
        self.deliver(result(skin_short=True), False)
        self.assertEqual(len(self.conn.skins()), 2)
        pending = self.conn.skins()[-1]["skinReceipt"]
        self.assertNotEqual(token, pending)
        self.tr.confirm_skins(1, [token])
        self.assertEqual(self.tr.skin_receipts[self.key], pending)
        self.tr.confirm_skins(1, [pending])
        self.deliver(result(skin_short=True), False)
        self.assertIn(self.key, self.tr.retry)
        self.assertNotIn(self.key, self.tr.skins)
        self.deliver(result(), False)
        self.assertEqual(len(self.conn.skins()), 2)
        self.assertIn(self.key, self.tr.skins)
        self.deliver(result(skin_h="s2", skin_short=True), False)
        self.assertEqual(len(self.conn.skins()), 3)

    @patch.object(roads.staging, "REUSE", True)
    def test_receipt_does_not_outlive_ownership(self):
        for reset in ("again", "reskin", "drop", "content", "swap"):
            with self.subTest(reset=reset):
                self.setUp()
                self.first_short(exhaust=False)
                token = self.conn.skins()[-1]["skinReceipt"]
                self.tr.confirm_skins(1, [token])
                if reset == "drop":
                    self.tr._drop_tile(self.conn, 1, self.key)
                elif reset == "swap":
                    self.tr.swap_begin(42)
                elif reset != "content":
                    getattr(self.tr, reset)({self.key})
                content = reset in ("content", "again", "drop")
                self.deliver(result(content_h="c2" if content else None, skin_short=True), content)
                self.assertEqual(len(self.conn.skins()), 2)
                self.assertNotEqual(token, self.conn.skins()[-1].get("skinReceipt"))

    def test_identical_short_retry_not_resent(self):
        """The bug: the short skin's retries (skin only, the same digest) are built and kept due; past its
        SKIN_SAME_RESENDS identical re-sends never sent again."""
        self.first_short()
        for n in range(2 + R, 8):
            self.deliver(result(skin_short=True), False)
            self.assertEqual(len(self.conn.skins()), 1 + R,
                             f"retry {n}: the same short skin sent again")
            self.assertEqual(self.tr.shorts[self.key], n)       # (the retry itself unchanged: still due, still backing off)
            self.assertIn(self.key, self.tr.retry)
            self.assertNotIn(self.key, self.tr.skins)
            self.assertIn(self.key, self.tr.reskinning)

    def test_identical_short_retry_with_short_content_not_resent(self):
        """The midtown case: content and skin both short; each retry rebuilds both (redo), the same bytes: nothing sent."""
        self.deliver(result(content_h="c1", content_short=True, skin_short=True), True)
        self.assertEqual(self.conn.types(), ["roads_tile", "roads_skin"])
        for _ in range(6):
            self.assertIn(self.key, self.tr.redo)
            self.deliver(result(content_h="c1", content_short=True, skin_short=True), True)
        self.assertEqual(self.conn.types(), ["roads_tile"] + ["roads_skin"] * (1 + R))
        self.assertEqual(self.tr.shorts[self.key], 7)

    def test_a_skin_the_mod_failed_to_apply_comes_again(self):
        """Codex r375 P2: the mod tells no failure to apply a skin (roads.lua onSkin: an unreadable file, no tile yet),
        and before the fix the identical short retries were what brought it back. They still do, SKIN_SAME_RESENDS
        times, each at its retry (the backoff's growing waits), with the same path; then no more."""
        self.first_short(exhaust=False)
        sent = []
        for _ in range(R + 3):
            self.deliver(result(skin_short=True), False)
            sent.append(len(self.conn.skins()))
        r = R
        self.assertGreaterEqual(r, 1)
        self.assertEqual(sent, list(range(2, 2 + r)) + [1 + r] * 3)
        self.assertTrue(all(m["path"] == "/x/rs.json" for m in self.conn.skins()))

    def test_a_changed_skin_starts_its_resends_again(self):
        self.first_short()
        self.deliver(result(skin_h="s2", skin_short=True), False)
        n = len(self.conn.skins())
        self.assertEqual(n, 2 + R)
        for _ in range(R + 2):
            self.deliver(result(skin_h="s2", skin_short=True), False)
        self.assertEqual(len(self.conn.skins()), n + R)

    def test_changed_skin_sent(self):
        self.first_short()
        n = len(self.conn.skins())
        self.deliver(result(skin_h="s2", skin_short=True), False)
        self.assertEqual(len(self.conn.skins()), n + 1)
        self.assertEqual(self.conn.skins()[-1]["key"], geotiles.key(*self.key))
        self.deliver(result(skin_h="s3"), False)                # (whole now, and changed: sent, counted whole)
        self.assertEqual(len(self.conn.skins()), n + 2)
        self.assertIn(self.key, self.tr.skins)
        self.assertNotIn(self.key, self.tr.shorts)

    def test_whole_skin_with_the_short_ones_bytes_sent_once(self):
        """A whole build of the very bytes the mod has: sent once more (the tile's last chance: no retry follows), and
        the tile is done (in skins, no short count), else the scheduler would build its skin again at every pose; a
        redo of it after (again, in skins) is not sent."""
        self.first_short()
        n = len(self.conn.skins())
        self.deliver(result(skin_h="s1"), False)
        self.assertEqual(len(self.conn.skins()), n + 1)
        self.assertIn(self.key, self.tr.skins)
        self.assertNotIn(self.key, self.tr.reskinning)
        self.assertNotIn(self.key, self.tr.shorts)

    def test_skin_follows_a_content_resend(self):
        """The mod makes a tile anew for new content (roads.lua onGeoTile: dropTile), its skin gone: a content retry
        whose hash changed carries the skin again even when the skin's bytes did not change (before, a whole skin was
        skipped here: again and in skins)."""
        self.deliver(result(content_h="c1", content_short=True, skin_h="s1"), True)
        self.assertIn(self.key, self.tr.skins)
        self.deliver(result(content_h="c2", content_short=True, skin_h="s1"), True)
        self.assertEqual(self.conn.types(), ["roads_tile", "roads_skin", "roads_tile", "roads_skin"])
        # (and a short skin likewise)
        self.deliver(result(content_h="c3", content_short=True, skin_h="s1", skin_short=True), True)
        self.assertEqual(self.conn.types()[4:], ["roads_tile", "roads_skin"])

    def assert_sent_again(self, reset, content):
        """After reset the tile's next build (content and skin, or its skin only: as the native scheduler starts it)
        sends the same short skin again; the reset itself forgot it (not only the content sent with it)."""
        self.first_short()
        self.assertIn(self.key, self.tr.skin_kept)
        reset()
        self.assertNotIn(self.key, self.tr.skin_kept)
        n = len(self.conn.skins())
        self.deliver(result(content_h="c1" if content else None, skin_short=True), content)
        self.assertEqual(len(self.conn.skins()), n + 1, "the same short skin after a reset: sent again")

    def test_resent_after_drop(self):
        """roads_drop (the native scheduler's drop of a tile left behind: _drop_tile): the mod deletes the tile."""
        self.assert_sent_again(lambda: self.tr._drop_tile(self.conn, 1, self.key), True)

    def test_resent_after_again(self):
        """again() (Server.osm_fuel_want: inputs changed): content and skin asked for again."""
        self.assert_sent_again(lambda: self.tr.again({self.key}), True)

    def test_resent_after_reskin(self):
        self.assert_sent_again(lambda: self.tr.reskin(), False)

    def test_resent_after_reskin_of_the_key(self):
        self.assert_sent_again(lambda: self.tr.reskin({self.key}), False)

    def test_resent_after_anchor_change(self):
        """A teleport or rebase (a new anchor id at the next pose: on_pose): the mod's skins are the old anchor's."""
        class Loop:
            def run_in_executor(self, pool, fn, *args):
                return concurrent.futures.Future()     # (never runs: only the anchor switch is under test)

        def build(*a, **kw):
            raise AssertionError("not built")
        self.first_short()
        f2 = geodesy.EnuFrame(LAT + 0.01, LON)
        x, y, _ = f2.geodetic_to_enu(LAT, LON, 0.0)
        self.tr.on_pose(self.conn, 2, float(x), float(y), Loop(), build, frame=f2)
        self.assertEqual(self.tr.aid, 2)
        self.assertNotIn(self.key, self.tr.skin_kept)
        n = len(self.conn.skins())
        self.deliver(result(skin_short=True), False, aid=2)
        self.tr.close()
        self.assertEqual(len(self.conn.skins()), n + 1)
        self.assertEqual(self.conn.skins()[-1]["anchorId"], 2)

    def test_resent_by_a_new_tracker(self):
        """A reconnect (GE Lua reload, server restart), world_reset (a level started again) and roads_reset or a road
        setting: a new GeoTracker (earthd road_tracker), which holds no skin."""
        self.first_short()
        fresh = roads.GeoTracker()
        fresh.aid, fresh.frame = 1, self.tr.frame
        self.deliver(result(content_h="c1", skin_short=True), True, tr=fresh)
        self.assertEqual(self.conn.types()[-2:], ["roads_tile", "roads_skin"])
        self.assertEqual(self.conn.msgs[-1]["key"], geotiles.key(*self.key))

    def test_resent_after_a_swap_given_up(self):
        """A generation swap given up (swap_end(False)): the mod drops its staged skins (swapAbort); every tile the swap
        touched has its skin sent again."""
        self.first_short()
        n = len(self.conn.skins())
        self.tr.swap_begin("g1")
        self.deliver(result(skin_short=True), False)            # (the same bytes, during the swap: not sent)
        self.assertEqual(len(self.conn.skins()), n)
        self.tr.swap_end(False)
        self.deliver(result(skin_short=True), False)
        self.assertEqual(len(self.conn.skins()), n + 1)

    def test_swap_commit_carries_the_skin_after_held_content(self):
        """Changed content during a swap is held and sent at the commit; the skin follows it then (swap_versions' replay)
        even when its bytes are the same: the tile is made anew."""
        self.deliver(result(content_h="c1", skin_h="s1"), True)
        self.tr.swap_begin("g1")
        self.tr.redo_all()
        self.deliver(result(content_h="c2", skin_h="s1"), True)
        self.assertEqual(self.conn.types(), ["roads_tile", "roads_skin"])     # (held, nothing yet)
        self.tr.swap_end(True)
        self.assertEqual(self.conn.types()[2:], ["roads_tile", "roads_skin"])
        self.assertIn(self.key, self.tr.skin_kept)


if __name__ == "__main__":
    unittest.main()
