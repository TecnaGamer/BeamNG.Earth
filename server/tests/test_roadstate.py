"""The local road state L1 (roadstate.py, earthfast roadstate.rs): the tiles' keys and levels, the skins' level
materials and keys, the easing (one step, two tiles a tick, nearest first, an hourly change rolling), the snowline
field, the per-tile reskin, the wear argument, and that nothing changes with the switch off."""
import os
import sys
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import fast  # noqa: E402
import roadstate  # noqa: E402
import snowroad  # noqa: E402


def native():
    try:
        fast.require(roadstate.NATIVE, "test")
        return True
    except Exception:
        return False


class Off(unittest.TestCase):
    def test_off_by_default(self):
        # (no switch in the test environment: off, and the server's wear argument has no tile part)
        self.assertFalse(roadstate.SWITCH and os.environ.get("BNE_ROAD_STATE") is None)
        import earthd
        s = types.SimpleNamespace(road_wear=None, imagery=None, snow=None, roadstate=None)
        self.assertEqual(earthd.Server.wear_arg(s, (1, 2)), earthd.Server.wear_arg(s))
        svc = types.SimpleNamespace(road_snow={"q": 1, "banks": [1, 0, 0, 0, 0]})
        s.snow = svc
        self.assertEqual(earthd.Server.wear_arg(s, (1, 2))["snow"], {"q": 1, "banks": [1, 0, 0, 0, 0]},
                         "off: the server's one winter part, as before")

    def test_not_a_key(self):
        import revisit
        self.assertIn("BNE_ROAD_STATE", revisit.NOT_SWITCHES)
        self.assertIn("BNE_RS_FIELD", revisit.NOT_SWITCHES)

    def test_reskin_all_unchanged(self):
        import roads
        g = roads.GeoTracker()
        g.skins = {(1, 1), (2, 2)}
        g.reskin()
        self.assertEqual(g.skins, set())
        self.assertEqual(g.reskinning, {(1, 1), (2, 2)})
        self.assertEqual(g.skin_gen, 1)
        self.assertFalse(getattr(g, "tile_gen", None))


class Reskin(unittest.TestCase):
    def test_keys(self):
        import roads
        g = roads.GeoTracker()
        g.skins = {(1, 1), (2, 2), (3, 3)}
        g.reskin({(2, 2), (9, 9)})
        self.assertEqual(g.skins, {(1, 1), (3, 3)})
        self.assertEqual(g.reskinning, {(2, 2)})
        self.assertEqual(g.skin_gen, 0, "the other tiles' skins building now still count")
        self.assertEqual(g.tile_gen, {(2, 2): 1})


@unittest.skipUnless(native(), "earthfast 672")
class SkinsRs(unittest.TestCase):
    def setUp(self):
        from test_snowroad import lines_of
        self.lines = lines_of((((-100, 0), (0, 0), (100, 0)), 6.0, 1, 2, False, "w/1"),
                              (((0, -100), (0, 0), (0, 100)), 4.0, 3, 2, False, "w/2"))
        self.lay = roadstate.layout()

    def levels(self, paint=(0,) * 5, deck=(0,) * 5, walk=(0,) * 4, bank=(0,) * 5, dirt=(0,) * 5):
        return list(paint) + list(deck) + list(walk) + list(bank) + list(dirt)

    def test_key(self):
        with mock.patch.object(snowroad, "ON", True):
            rs = self.levels(paint=(0, 0, 1, 3, 3))
            k = snowroad.skin_key({"snow": {"q": 2, "rs": rs, "banks": [0] * 5}})
            self.assertEqual(k, (("snowroad-rs", snowroad.RS_VERSION, tuple(rs)),))
            rs2 = list(rs)
            rs2[self.lay[3] + 1] = 1
            self.assertNotEqual(k, snowroad.skin_key({"snow": {"q": 2, "rs": rs2, "banks": [0] * 5}}),
                                "every level in the key")

    def test_chunks_by_level(self):
        rs = self.levels(paint=(0, 2, 0, 3, 0), deck=(0, 1, 0, 0, 0))
        chunks = [{"m": "line_white", "n": [[-50, 0, 0], [-40, 0, 0]]},          # P1: level 2
                  {"m": "line_yellow", "n": [[1, 50, 0], [1, 60, 0]]},           # P3: level 3
                  {"m": "road_asphalt_2lane", "deck": True, "n": [[30, 1, 5], [40, 1, 5]]},   # P1 deck: 1
                  {"m": "line_white", "n": [[500, 500, 0], [510, 500, 0]]},       # none found: P2, level 0
                  {"m": "gutter1", "n": [[-50, 5, 0], [-40, 5, 0]]}]
        out = snowroad.remap_chunks(chunks, self.lines, {"q": 2, "rs": rs})
        self.assertEqual([c["m"] for c in out], ["bne_rs_line_white_k2", "bne_rs_line_yellow_k3", "bne_rs_deck_k1",
                                                 "line_white", "gutter1"])

    def test_walks_and_banks(self):
        P = np.array([[-50, 8, 0], [-48, 8, 0], [-49, 9, 0], [8, 50, 0], [9, 50, 0], [8.5, 52, 0]], np.float64)
        T = np.array([[0, 1, 2], [3, 4, 5]])
        mesh = (P, T, np.zeros((6, 2)), ["curbs", "sidewalk1"], np.array([1, 1]))
        bare = snowroad.remap_walks(mesh, self.lines, (0.0, 0.0, 0.0), {"q": 2, "rs": self.levels()})
        self.assertIs(bare, mesh)
        rs = self.levels(walk=(2, 3, 3, 0))
        _P, _T, _UV, mats, M = snowroad.remap_walks(mesh, self.lines, (0.0, 0.0, 0.0), {"q": 2, "rs": rs})
        self.assertEqual(mats[M[0]], "bne_rs_walk_k2")          # (beside the P1: S0)
        self.assertEqual(mats[M[1]], "bne_rs_walk_k3")          # (the P3's: S1, level 3 either way)
        rs = self.levels(bank=(0, 2, 0, 1, 0), dirt=(0, 1, 0, 2, 0))
        cuts = np.zeros((0, 3))
        got = snowroad.bank_mesh({"q": 2, "rs": rs, "banks": rs[self.lay[3]:self.lay[3] + 5]}, self.lines, cuts,
                                 (-100, -100, 100, 100), lambda xy: np.zeros(len(xy)), (0.0, 0.0, 0.0))
        self.assertIsNotNone(got)
        self.assertEqual(got[3][1], "bne_rs_bank_d1")
        self.assertEqual(got[3][3], "bne_rs_bank_d2")


class FakeFrame:
    """An anchor frame at (lat0, lon0) for the tick (geotiles.tiles_near only reads lat0 / lon0)."""

    def __init__(self, lat0, lon0):
        import geodesy
        self.f = geodesy.EnuFrame(lat0, lon0)
        self.lat0, self.lon0 = lat0, lon0

    def enu_to_geodetic(self, x, y, z):
        return self.f.enu_to_geodetic(x, y, z)

    def geodetic_to_enu(self, la, lo, h):
        return self.f.geodetic_to_enu(la, lo, h)


@unittest.skipUnless(native(), "earthfast 672")
class Tick(unittest.TestCase):
    """The tick with the snowline field on a ramp: the ground rises 50 m every 100 m east (a steep pass)."""

    LAT, LON = 46.53, 10.45

    def make(self, z_ref=2000):
        import geodesy
        frame = FakeFrame(self.LAT, self.LON)
        origin = geodesy.EnuFrame(self.LAT, self.LON)

        def sample(la, lo):
            x, _y, _z = origin.geodetic_to_enu(np.asarray(la), np.asarray(lo), np.zeros(len(la)))
            return z_ref + 0.5 * np.asarray(x)
        svc = types.SimpleNamespace(synth_ref=z_ref, clock=lambda: 1.8e9)
        self.now = [0.0]
        rs = roadstate.RoadState(svc, None, field="snowline", clock=lambda: self.now[0], sample=sample)
        return rs, frame

    def test_snowline_across_the_patch(self):
        import geotiles
        rs, frame = self.make()
        lay = roadstate.layout()
        ch = rs.tick(frame, 0.0, 0.0, 2000.0, None)
        self.assertGreater(len(rs.tiles), 20)
        # (first known: every non-bare tile changes at once, none waits)
        self.assertEqual(len(ch), sum(1 for t in rs.tiles.values() if not all(v == 0 for v in t["shown"][:lay[4]])))
        # tiles 300 m and more above the anchor's ground white, those below it bare, in one patch
        hi, lo = [], []
        for (gx, gy), t in rs.tiles.items():
            la, lo_ = geotiles.centre(gx, gy)
            x = frame.geodetic_to_enu(la, lo_, 0.0)[0]
            if x > 400:
                hi.append(t)
            elif x < -500:
                lo.append(t)
        self.assertTrue(hi and lo)
        self.assertTrue(all(rs.wear_snow(*k) is None for k, t in rs.tiles.items() if t in lo), "bare below")
        self.assertTrue(any(not all(v == 0 for v in t["shown"][:lay[4]]) for t in hi), "white above")
        # the wear argument: the tile's own levels, a bare tile none
        k_hi = next(k for k, t in rs.tiles.items() if t in hi and not all(v == 0 for v in t["shown"][:lay[4]]))
        part = rs.wear_snow(*k_hi)
        self.assertEqual(part["q"], 2)
        self.assertEqual(part["rs"], rs.tiles[k_hi]["shown"])
        # neighbours one step apart at most (the smoothing)
        for (gx, gy), t in rs.tiles.items():
            for nb in ((gx + 1, gy), (gx, gy + 1)):
                if nb in rs.tiles:
                    self.assertLessEqual(max(abs(a - b) for a, b in zip(t["shown"], rs.tiles[nb]["shown"])), 1)
        # the same tick again: nothing changes (no flip, no reskin)
        self.now[0] += 1.0
        self.assertEqual(rs.tick(frame, 0.0, 0.0, 2000.0, None), [])

    def test_deterministic(self):
        a, fa = self.make()
        b, fb = self.make()
        a.tick(fa, 0.0, 0.0, 2000.0, None)
        b.tick(fb, 0.0, 0.0, 2000.0, None)
        self.assertEqual({k: t["shown"] for k, t in a.tiles.items()}, {k: t["shown"] for k, t in b.tiles.items()})
        self.assertEqual({k: t["wet"] for k, t in a.tiles.items()}, {k: t["wet"] for k, t in b.tiles.items()})

    def test_hourly_change_rolls(self):
        """A key's levels change for every tile at once (an hour): at most 2 tiles a tick, each after its own delay,
        spread over minutes, nearest first among those ready."""
        rs, frame = self.make()
        rs.tick(frame, 0.0, 0.0, 2000.0, None)
        lay = roadstate.layout()
        # every key's output moved one paint level up (as an hourly step would)
        for key, kept in rs.keys.items():
            out = list(kept["out"])
            out[lay[0] + 3] = min(3, out[lay[0] + 3] + 1)
            kept["out"] = out
        snap = {k: list(t["out"]) for k, t in rs.tiles.items()}
        for t in rs.tiles.values():
            t["out"] = list(t["out"])
            t["out"][lay[0] + 3] = max(0, t["out"][lay[0] + 3] - 1)     # (the last hour's, one lower)
        del snap
        times = []
        for s in range(0, 1300):
            self.now[0] = 1.0 + s
            ch = rs.tick(frame, 0.0, 0.0, 2000.0, None)
            self.assertLessEqual(len(ch), roadstate.SWAPS_PER_TICK)
            times += [s] * len(ch)
        self.assertTrue(times, "the change went through")
        self.assertGreaterEqual(max(times) - min(times), 300, "spread over at least 5 min")
        self.assertTrue(all(t["shown"] == t["target"] for t in rs.tiles.values()))


@unittest.skipUnless(native(), "earthfast 672")
class Kernel(unittest.TestCase):
    def test_synth(self):
        recs, regime, zc = roadstate.synth_records("snowline", 1234)
        self.assertEqual(zc, 1234)
        self.assertEqual(recs.shape[1], 14)
        with self.assertRaises(ValueError):
            roadstate.synth_records("nope", 0)

    def test_eval_hysteresis_input(self):
        ef = fast._ef
        recs, regime, zc = roadstate.synth_records("snowline", 2000)
        nl = int(ef.ROADSTATE_NL)
        out = ef.roadstate_eval(recs, recs.shape[0] - 1, zc, 4650, regime, [(92, 0, 0), (70, 0, 0)], [[], []])
        self.assertEqual(len(out), 2)
        self.assertEqual(len(out[0]), nl + 2)
        again = ef.roadstate_eval(recs, recs.shape[0] - 1, zc, 4650, regime, [(92, 0, 0)],
                                  [list(out[0][:nl]) + [out[0][-1]]])
        self.assertEqual(again[0], out[0])
        with self.assertRaises(ValueError):
            ef.roadstate_eval(recs, 0, zc, 4650, regime, [(1, 0, 0)], [])


if __name__ == "__main__":
    unittest.main()
