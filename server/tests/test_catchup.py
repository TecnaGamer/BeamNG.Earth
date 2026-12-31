"""earthd.Connection.catch_up: the loading boost while the world is behind a driving player (2026-11-02: another
part of the server ended it and it never came back for the rest of a 150 mph drive)."""
import os
import sys
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import earthd  # noqa: E402


def conn(behind=True):
    s = types.SimpleNamespace(boost_on=False, calls=[], below_game=True)

    def load_boost(on, why, half_only=False):
        s.calls.append((on, why))
        s.boost_on = on
    s.load_boost = load_boost
    c = types.SimpleNamespace(s=s, catchup=False, caught_up_at=None, pending_at=time.monotonic() - 5)
    c.behind = lambda: behind
    return c


class CatchUpTest(unittest.TestCase):
    def test_on_while_behind_and_again_after_another_ended_it(self):
        c = conn()
        earthd.Connection.catch_up(c, 40.0)
        self.assertTrue(c.catchup and c.s.boost_on)
        c.s.boost_on = False                # (ended elsewhere: a far field done, a teleport's own rule)
        earthd.Connection.catch_up(c, 40.0)
        self.assertTrue(c.catchup and c.s.boost_on, "on again while still behind")
        self.assertEqual([on for on, _ in c.s.calls], [True, True])

    def test_no_game_cores_lent_at_the_games_priority(self):
        # ("World server priority: normal": its workers would take the game's own time on the lent cores)
        c = conn()
        c.s.below_game = False
        earthd.Connection.catch_up(c, 40.0)
        self.assertFalse(c.catchup or c.s.boost_on)
        self.assertEqual(c.s.calls, [])
        with mock.patch.object(earthd, "CATCHUP_LEND_AT_NORMAL", True):
            earthd.Connection.catch_up(c, 40.0)
        self.assertTrue(c.catchup and c.s.boost_on, "BNGE_CATCHUP_LEND_NORMAL=1: as before")

    def test_more_cores_when_behind_all_along(self):
        from unittest import mock
        c = conn()
        c.s.boost_cpus = {3, 4, 5, 6, 7}
        pins = []
        with mock.patch.object(earthd.cpupin, "pin_tree", lambda cpus: pins.append(set(cpus)) or 1):
            earthd.Connection.catch_up(c, 40.0)
            earthd.Connection.catch_up(c, 40.0)
            self.assertEqual(pins, [], "not yet")
            c.catchup_since -= earthd.CATCHUP_MORE_S + 0.1
            earthd.Connection.catch_up(c, 40.0)
            self.assertEqual(pins, [c.s.boost_cpus])
            earthd.Connection.catch_up(c, 40.0)
            self.assertEqual(len(pins), 1, "once")

    def test_not_over_a_teleports_boost(self):
        c = conn()
        c.s.boost_on = True                 # (a teleport's own)
        earthd.Connection.catch_up(c, 40.0)
        self.assertFalse(c.catchup)
        self.assertEqual(c.s.calls, [])

    def test_off_once_caught_up(self):
        c = conn()
        earthd.Connection.catch_up(c, 40.0)
        c.behind = lambda: False
        earthd.Connection.catch_up(c, 40.0)
        c.caught_up_at -= earthd.CATCHUP_CALM_S + 0.1
        earthd.Connection.catch_up(c, 40.0)
        self.assertFalse(c.catchup or c.s.boost_on)

    def test_parked_never(self):
        c = conn()
        earthd.Connection.catch_up(c, 1.0)
        self.assertFalse(c.catchup)


class BehindTest(unittest.TestCase):
    """Connection.behind: a pending block counts while it is not answered yet; answered, the commit is the mod's
    (Fells Point 2026-11-07: answered in 0-4 s, the boost on 13-22 s after the request, at 20-60 mph)."""

    def make(self, answered, roads=(5, 5)):
        c = types.SimpleNamespace(pending_block="B", block="A", pending_at=time.monotonic() - 10,
                                  pending_answered=answered, s=types.SimpleNamespace(mapdata=object()),
                                  roads=types.SimpleNamespace(progress=lambda near_m=None: roads if near_m else (0, 9)))
        return earthd.Connection.behind(c)

    def test_unanswered_block_is_behind(self):
        self.assertTrue(self.make(False))

    def test_answered_block_is_not(self):
        self.assertFalse(self.make(True))

    def test_roads_still_count(self):
        self.assertTrue(self.make(True, roads=(3, 5)))

    def test_only_the_road_tiles_near_the_car(self):
        self.assertFalse(self.make(True, roads=(5, 5)), "the radius asked: SEND_M's far edge (0 of 9) not counted")

    def test_geotracker_progress_by_distance(self):
        import roads
        t = roads.GeoTracker()
        t.car, t.car_m = {(1, 1), (2, 2), (3, 3)}, {(1, 1): 50.0, (2, 2): 250.0, (3, 3): 600.0}
        t.sent, t.skins, t.retry = {(1, 1), (2, 2)}, {(1, 1), (2, 2)}, {}
        self.assertEqual(t.progress(), (2, 3))
        self.assertEqual(t.progress(near_m=300.0), (2, 2), "within 300 m: all done")


if __name__ == "__main__":
    unittest.main()


class HoldBoostTest(unittest.TestCase):
    """Connection.hold_boost / Server.split_boost: every core while the edge guard holds the car, the cores as before
    after (2026-11-02)."""

    def setUp(self):
        # (the core layout server() stands for, 8 cores with two threads each: on the test machine's own, one of two
        # physical cores has none to spare for the server and full_split rightly gives None)
        from unittest import mock
        layout = [((0, k), [k, k + 8]) for k in range(8)]
        patch = mock.patch.object(earthd.cpupin, "_siblings", lambda usable=None: layout)
        patch.start()
        self.addCleanup(patch.stop)

    def server(self):
        s = types.SimpleNamespace(boost_full=False, boost_on=False, server_cpus={6, 7, 14, 15},
                                  game_cpus={0, 1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 13}, boost_cpus={3, 4, 5, 6, 7, 11, 12, 13, 14, 15})
        s.split_boost = lambda on, why: earthd.Server.split_boost(s, on, why)
        return s

    def test_split_while_held_then_back(self):
        from unittest import mock
        s = self.server()
        c = types.SimpleNamespace(s=s)
        pins = []
        with mock.patch.object(earthd.cpupin, "pin_tree", lambda cpus: pins.append(("server", set(cpus))) or 1), \
                mock.patch.object(earthd.cpupin, "pin_game", lambda cpus: pins.append(("game", set(cpus) if cpus else None)) or 1), \
                mock.patch.object(earthd, "FULL_PIN_GAME", True):
            earthd.Connection.hold_boost(c, True)
            self.assertTrue(c.hold_split and s.split_on)
            self.assertEqual(pins[0], ("server", s.server_cpus | s.game_cpus))
            self.assertEqual(pins[1][0], "game")
            self.assertLess(len(pins[1][1]), len(s.game_cpus))
            earthd.Connection.hold_boost(c, True)       # (still held: nothing more)
            self.assertEqual(len(pins), 2)
            earthd.Connection.hold_boost(c, False)      # (just ended: kept HOLD_BOOST_CALM_S)
            self.assertTrue(c.hold_split)
            c.hold_seen -= earthd.HOLD_BOOST_CALM_S + 0.1
            earthd.Connection.hold_boost(c, False)
            self.assertFalse(c.hold_split or s.split_on)
            self.assertEqual(pins[2:], [("server", s.server_cpus), ("game", s.game_cpus)])

    def test_the_game_left_on_its_cores_by_default(self):
        # (BNGE_FULL_PIN_GAME off: the game's threads squeezed onto two cores and spread back froze it in its
        # TextureCooker, 2026-11-11; the server still gets every core)
        from unittest import mock
        s = self.server()
        c = types.SimpleNamespace(s=s)
        pins = []
        with mock.patch.object(earthd.cpupin, "pin_tree", lambda cpus: pins.append(("server", set(cpus))) or 1), \
                mock.patch.object(earthd.cpupin, "pin_game", lambda cpus: pins.append(("game", cpus)) or 1):
            earthd.Connection.hold_boost(c, True)
            c.hold_seen -= earthd.HOLD_BOOST_CALM_S + 0.1
            earthd.Connection.hold_boost(c, False)
        self.assertEqual(pins, [("server", s.server_cpus | s.game_cpus), ("server", s.server_cpus)])

    def test_not_over_full_priority(self):
        s = self.server()
        s.boost_full = True
        self.assertFalse(earthd.Server.split_boost(s, True, "edge hold"))


class BorrowSettingTest(unittest.TestCase):
    """GitHub #1643 (tq498): the settings page's "Borrow game cores when behind" off = no game core lent at all: the
    teleport's half boost (--load-boost off) and the catch-up lend (BNGE_CATCHUP_LEND=0), applied in start_cores as
    the page's other server choices; on or absent (an old file) = as before."""
    KEY = "serverBorrowCores"

    def start(self, settings, env=None, load_boost=None):   # (None: --load-boost not given, the parser's default)
        args = types.SimpleNamespace(max_ram_gb=None, telemetry=None, offline=True, user_dir=None, nice=earthd.NICE,
                                     pin="off", load_boost=load_boost)
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(earthd.cpupin, "start_snapshot", return_value=dict(settings)), \
                mock.patch.object(earthd, "CATCHUP_LEND_SHARE", earthd.CATCHUP_LEND_SHARE):
            os.environ.pop("BNGE_CATCHUP_LEND", None)
            os.environ.update(env or {})
            earthd.start_cores(args)
            self.assertIsNone(args.settings_error)
            return args, os.environ.get("BNGE_CATCHUP_LEND"), earthd.CATCHUP_LEND_SHARE

    def test_off_lends_nothing(self):
        args, env, share = self.start({self.KEY: False})
        self.assertEqual((args.load_boost, env, share), ("off", "0", 0.0))
        self.assertNotIn(self.KEY, args.hand)
        self.assertIn("no game cores borrowed", args.chosen)
        with mock.patch.object(earthd.cpupin, "boosted", lambda *a, **k: {0, 1, 2, 3, 4, 5, 6, 7}):
            self.assertEqual(earthd.lend_sets(args.load_boost, {6, 7}, {0, 1, 2, 3, 4, 5}), (None, None),
                             "no cores to lend: the teleport's boost and the catch-up's")
        c = conn()
        c.s.boost_cpus = None
        with mock.patch.object(earthd, "CATCHUP_LEND_SHARE", share):
            earthd.Connection.catch_up(c, 40.0)
        self.assertEqual(c.s.calls, [], "catch_up returns at once: no per-tick work")

    def test_on_or_absent_as_before(self):
        for d in ({}, {self.KEY: True}, {self.KEY: "no"}, {self.KEY: 2}, {"version": 1}):
            with self.subTest(d=d):
                args, env, share = self.start(d)
                self.assertEqual((args.load_boost, env, share), ("on", None, earthd._catchup_lend_share({})))
                self.assertNotIn(self.KEY, args.hand)
        fake = lambda s, g, share=0.5: set(s) | ({3, 4, 5} if share >= 0.5 else {5})    # noqa: E731
        with mock.patch.object(earthd.cpupin, "boosted", fake), \
                mock.patch.object(earthd, "CATCHUP_LEND_SHARE", 0.25):
            self.assertEqual(earthd.lend_sets("on", {6, 7}, {0, 1, 2, 3, 4, 5}), ({3, 4, 5, 6, 7}, {5, 6, 7}),
                             "both lends as before")
            self.assertEqual(earthd.lend_sets("off", {6, 7}, {0, 1, 2, 3, 4, 5}), (None, None))

    def test_set_by_hand_wins(self):
        # (Codex r1 P2-1 / P2-2: any lend set by hand, --load-boost on or off or BNGE_CATCHUP_LEND of any value, beats
        # the page, which then changes nothing, and is fixed on the restart page: the effect and the page agree)
        cases = (({self.KEY: False}, {}, "on", ("on", None, 0.25)),            # flag on + setting off
                 ({self.KEY: True}, {}, "off", ("off", None, 0.25)),           # flag off + setting on
                 ({}, {}, "off", ("off", None, 0.25)),
                 ({self.KEY: False}, {"BNGE_CATCHUP_LEND": "0.5"}, None, ("on", "0.5", 0.5)),   # env 0.5 + off
                 ({self.KEY: True}, {"BNGE_CATCHUP_LEND": "0.5"}, None, ("on", "0.5", 0.5)),
                 ({self.KEY: True}, {"BNGE_CATCHUP_LEND": "0"}, None, ("on", "0", 0.0)),       # env 0 + setting on
                 ({self.KEY: False}, {"BNGE_CATCHUP_LEND": "0"}, "on", ("on", "0", 0.0)))
        for d, env, flag, want in cases:
            with self.subTest(d=d, env=env, flag=flag), \
                    mock.patch.object(earthd, "_catchup_lend_share",
                                      lambda e: float(e.get("BNGE_CATCHUP_LEND", "0.25"))):
                args, got_env, share = self.start(d, env=env, load_boost=flag)
                self.assertEqual((args.load_boost, got_env, share), want)
                self.assertIn(self.KEY, args.hand, "fixed on the restart page")
                self.assertNotIn("no game cores borrowed", args.chosen, "the page changed nothing")

    def test_parser_default_is_not_given(self):
        # (the sentinel: an explicit --load-boost on is told from the default, the help's default on unchanged)
        ap = earthd.earthargs.build_parser(earthd.parser_spec(), "/nonexistent-home")
        self.assertIsNone(ap.parse_args([]).load_boost)
        self.assertEqual(ap.parse_args(["--load-boost", "on"]).load_boost, "on")
        self.assertEqual(ap.parse_args(["--load-boost", "off"]).load_boost, "off")

    def test_failed_read_keeps_the_default_on(self):
        args = types.SimpleNamespace(max_ram_gb=None, telemetry=None, offline=True, user_dir=None, nice=earthd.NICE,
                                     pin="off", load_boost=None)
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(earthd.cpupin, "start_snapshot", side_effect=RuntimeError("x")), \
                mock.patch.object(earthd, "CATCHUP_LEND_SHARE", earthd.CATCHUP_LEND_SHARE):
            earthd.start_cores(args)
        self.assertIsNotNone(args.settings_error)
        self.assertEqual(args.load_boost, "on")
