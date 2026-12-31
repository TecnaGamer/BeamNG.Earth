"""Frozen pose contract from dev 01cac2f45. Exercise the real host as well as the value ABI."""
import itertools
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import earthd  # noqa: E402
import fast  # noqa: E402
import posehost  # noqa: E402


class PoseFlowTest(unittest.TestCase):
    def test_priority_against_old_catch_up(self):
        posehost.require()
        ef = fast._ef
        flags = (False, True)
        for active, behind, more, since, calm in itertools.product(
                flags, flags, flags, (89., 90., 91.), (None, 96., 97., 98.)):
            expected = "stay"
            if behind:
                if not active:
                    expected = "start"
                elif not more and 100. - since > 10.:
                    expected = "extend"
            elif active:
                if calm is None:
                    expected = "mark"
                elif 100. - calm > 3.:
                    expected = "stop"
            state = active, since, more, calm
            self.assertEqual(ef.pose_priority(state, behind, 100., 10., 3.), expected, (state, behind))

    def test_loading_against_old_motion(self):
        for flags in itertools.product((False, True), repeat=4):
            full, moving, done, loaded = flags
            for age in (0., 120., 121., 300., 301.):
                reason = None
                if full:
                    if (loaded and done) or age > 300.:
                        reason = "timeout" if age > 300. else "loaded"
                elif moving or age > 120.:
                    reason = "moving" if moving else "timeout"
                self.assertEqual(fast._ef.pose_release(*flags, age, (120., 300.)), reason, (flags, age))

    def test_teleport_cutoff_and_effect_order(self):
        events = []

        def step(name):
            def run(*args):
                events.append(name)
            return run

        s = SimpleNamespace(anchors={2: object()}, surface=SimpleNamespace(prefetch=step("surface")),
                            claim_sessions=step("claim"), boost_on=False, horizon=False)
        c = SimpleNamespace(s=s, active=1, slots_gone=step("slots"), weather=SimpleNamespace(on_pose=step("weather")),
                            intent=SimpleNamespace(feed=step("intent")), intent_aid=2, hold_boost=step("hold"),
                            catch_up=step("catch"), _pose_ground=step("ground"), _pose_blocks=step("blocks"),
                            _far=lambda: SimpleNamespace(pose=step("far")), refresh_status=step("status"),
                            teleport_pending=True, teleport_t0=0., unabandon_old=step("resume"),
                            wake=SimpleNamespace(set=step("wake")))

        def commit(aid):
            events.append("commit")
            c.active = aid

        def interrupt(*args):
            events.append("refresh")
            raise OSError("refresh failed")

        c.commit_anchor = commit
        c._pose_refresh = interrupt
        msg = dict(anchorId=2, lat=5., lon=7., vx=3., vy=4., held=[True, 4., 8])
        expected = ["slots", "claim", "weather", "surface", "commit", "intent", "hold", "catch",
                    "ground", "blocks", "far"]
        limit = earthd.TELEPORT_PAUSE_MAX_S
        with patch.object(earthd, "time", SimpleNamespace(monotonic=lambda: limit)):
            earthd.Connection.on_pose(c, msg)
        self.assertEqual(events, expected + ["status"])
        self.assertEqual(c.held, {4, 8})
        self.assertEqual(s.speed, 5.)
        self.assertTrue(c.teleport_pending)
        c.active = 1
        events.clear()
        with patch.object(earthd, "time", SimpleNamespace(monotonic=lambda: limit + 1)):
            with self.assertRaisesRegex(OSError, "refresh failed"):
                earthd.Connection.on_pose(c, msg)
        self.assertEqual(events, expected + ["resume", "wake", "refresh"])
        self.assertFalse(c.teleport_pending)
