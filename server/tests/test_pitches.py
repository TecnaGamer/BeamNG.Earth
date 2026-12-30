"""pitches: the smallest rectangle round a mapped pitch, the sport's lines laid in it, nothing where unsure (after the
tests of Robitnik's PR #1156), and the same lines whatever road tile or map cell asks."""
import json
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast  # noqa: E402
import geodesy  # noqa: E402
import mapcells  # noqa: E402
import mapgeom  # noqa: E402
import pitches  # noqa: E402

_ON = mock.patch.object(pitches, "ON", True)       # (off by default: BNE_PITCHES)


def setUpModule():
    _ON.start()


def tearDownModule():
    _ON.stop()


LAT, LON = 49.29, -122.78
SPORT = {"soccer": 1, "tennis": 2, "basketball": 3, "volleyball": 4, "beachvolleyball": 5}
ef = fast._ef


def rect(L, W, deg=0.0, cx=0.0, cy=0.0):
    a = math.radians(deg)
    u, v = np.array([math.cos(a), math.sin(a)]), np.array([-math.sin(a), math.cos(a)])
    return np.array([[cx, cy] + u * s * L / 2 + v * t * W / 2 for s, t in ((-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1))])


def lonlat(xy, lat=LAT, lon=LON):
    la, lo, _ = geodesy.EnuFrame(lat, lon, 0.0).enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
    return np.column_stack([lo, la])


def lay(sport, xy, turn=0.0):
    """The lines as (n, 2, 2) metres along and across the pitch, or None."""
    got = ef.pitch_lines(SPORT[sport], [lonlat(xy)])
    if got is None:
        return None
    e, n, _ = geodesy.EnuFrame(LAT, LON, 0.0).geodetic_to_enu(got[0][:, 1], got[0][:, 0], 0.0)
    a = math.radians(turn)
    return np.column_stack([e * math.cos(a) + n * math.sin(a), n * math.cos(a) - e * math.sin(a)]).reshape(-1, 2, 2)


def layer(items, clipped=None):
    """land_use Features of [(id, [rings lon / lat], tags, surface)]."""
    items = sorted(items, key=lambda it: it[0])
    rings = [np.asarray(r, np.float64) for it in items for r in it[1]]
    n = len(items)
    return mapgeom.Features(
        "land_use", np.array([it[0] for it in items]), np.full(n, mapgeom.POLYGON, np.uint8),
        np.r_[0, np.cumsum([len(it[1]) for it in items])].astype(np.int64), np.arange(len(rings) + 1, dtype=np.int64),
        np.r_[0, np.cumsum([len(r) for r in rings])].astype(np.int64), np.concatenate(rings),
        clipped=np.full(n, bool(clipped)),
        attrs={"class": np.array(["pitch"] * n, object), "tags": np.array([json.dumps(it[2]) for it in items], object),
               "surface": np.array([it[3] for it in items], object)})


class Cells:
    """A MapData of land_use layers by cell; asked: the cells it was asked for."""

    def __init__(self, cells):
        self.cells, self.asked = cells, []

    def cell(self, key, layers=(), kind="demand"):
        self.asked.append((key.x, key.y))
        return mock.Mock(layers={"land_use": self.cells.get((key.x, key.y))})


class LayoutTest(unittest.TestCase):
    def test_a_football_pitch_turned(self):
        s = lay("soccer", rect(100, 64, 33), 33)
        self.assertAlmostEqual(np.ptp(s[..., 0]), 100, delta=0.02)     # the lines inside the pitch they bound
        self.assertAlmostEqual(np.ptp(s[..., 1]), 64, delta=0.02)
        # a pitch of full size has the laws' penalty areas, not ones scaled with it
        depth = [abs(a[0]) for a, b in s if abs(a[0] - b[0]) < 0.01 and abs(np.ptp([a[1], b[1]]) - 40.44) < 0.02]
        np.testing.assert_allclose(depth, 33.5, atol=0.02)
        self.assertEqual(len(depth), 2)

    def test_a_small_pitch_gets_no_penalty_areas(self):
        s = lay("soccer", rect(30, 20))
        self.assertEqual(len(s), 4 + 1 + 24)                           # outline, halfway line, circle

    def test_tennis_courts_keep_their_real_size(self):
        s = lay("tennis", rect(36, 18))
        self.assertAlmostEqual(np.ptp(s[..., 0]), 23.77, delta=0.01)
        self.assertAlmostEqual(np.ptp(s[..., 1]), 10.97, delta=0.01)
        self.assertEqual(len(lay("tennis", rect(36.6, 33))), 2 * len(s))     # two side by side
        self.assertIsNone(lay("tennis", rect(36.6, 36)))               # which way do they lie?

    def test_the_small_circles_are_there(self):
        # (PR #1156's 0.38 m pieces fell under the stall lines' 0.4 m floor)
        s = lay("basketball", rect(28, 15))
        r = np.hypot(s[..., 0], s[..., 1])
        self.assertEqual(int((np.abs(r - 1.8) < 0.01).all(1).sum()), 24)
        self.assertLessEqual(np.abs(s[..., 0]).max(), 14.001)
        self.assertLessEqual(np.abs(s[..., 1]).max(), 7.501)

    def test_volleyball(self):
        self.assertEqual(len(lay("volleyball", rect(18, 9))), 7)
        self.assertEqual(len(lay("beachvolleyball", rect(16, 8))), 4)
        for sport, L, W in (("volleyball", 18, 9), ("beachvolleyball", 16, 8)):      # with its run-off: the real size
            s = lay(sport, rect(22.5, 17))
            self.assertAlmostEqual(np.ptp(s[..., 0]), L, delta=0.01)
            self.assertAlmostEqual(np.ptp(s[..., 1]), W, delta=0.01)

    def test_wrong_sizes_and_shapes_get_nothing(self):
        for sport, L, W in (("soccer", 300, 200), ("basketball", 60, 15), ("tennis", 10, 5), ("soccer", 60, 58)):
            self.assertIsNone(lay(sport, rect(L, W)), (sport, L, W))
        t = np.linspace(0, 2 * math.pi, 40)
        self.assertIsNone(lay("soccer", np.c_[50 * np.cos(t), 30 * np.sin(t)]))
        self.assertIsNone(ef.pitch_lines(1, [np.zeros((4, 2))]))
        self.assertIsNone(ef.pitch_lines(1, [np.full((4, 2), np.nan)]))
        self.assertIsNone(ef.pitch_lines(1, []))


class TagsTest(unittest.TestCase):
    def test_the_sport(self):
        for tags, want in (({"sport": "soccer"}, 1), ({"sport": "soccer;football"}, 1), ({"sport": "Tennis "}, 2),
                           ({"sport": "soccer;basketball"}, 0), ({"sport": "soccer;boules"}, 0), ({}, 0),
                           ({"sport": "tennis", "indoor": "yes"}, 0), ({"sport": "tennis", "covered": "no"}, 2),
                           ({"sport": "soccer", "location": "roof"}, 0), ({"sport": "volleyball"}, 4),
                           ({"sport": "volleyball", "surface": "sand"}, 5)):
            self.assertEqual(ef.pitch_tags(json.dumps(tags), "")[0], want, tags)
        self.assertEqual(ef.pitch_tags("not json", ""), (0, 0))

    def test_the_ground(self):
        rows = [("recreation_grass", {"sport": "soccer", "surface": "grass"}, 1), ("", {"sport": "soccer"}, 1),
                ("recreation_paved", {"sport": "basketball"}, 2), ("recreation_sand", {"sport": "soccer", "surface": "gravel"}, 0),
                ("", {"sport": "tennis"}, 2), ("", {"sport": "tennis", "surface": "clay"}, 0),
                ("", {"sport": "soccer", "surface": "tartan"}, 2), ("recreation_grass", {"surface": "artificial_turf"}, 1),
                ("", {"sport": "beachvolleyball"}, 0)]
        for surface, tags, want in rows:
            self.assertEqual(ef.pitch_tags(json.dumps(tags), surface)[1], want, tags)

    def test_the_terrain_layers(self):
        import surface
        lat, lon = np.meshgrid(np.linspace(LAT + 0.0002, LAT - 0.0002, 9), np.linspace(LON - 0.0003, LON + 0.0003, 9),
                               indexing="ij")
        idx = np.full(lat.shape, surface.LAWN, np.uint8)
        for tags, want in (({"sport": "soccer"}, surface.GOLF_FAIRWAY), ({"sport": "tennis"}, surface.ASPHALT),
                           ({"sport": "boules", "surface": "concrete"}, surface.LAWN)):
            f = layer([("a", [lonlat(rect(30, 15))], tags, "")])
            self.assertEqual(surface.paint_golf(idx, lat, lon, [f])[4, 4], want, tags)
            with mock.patch.object(pitches, "ON", False):
                self.assertEqual(surface.paint_golf(idx, lat, lon, [f])[4, 4], surface.LAWN, tags)


class TileTest(unittest.TestCase):
    """pitches.chunks: a pitch over a road tile's border, over a map cell's, under a roof."""

    def chunks(self, frame, md, tiles, halls=()):
        import buildings
        with mock.patch.object(buildings, "near_rings", return_value=list(halls)):
            return [pitches.chunks(frame, tx, ty, md) for tx, ty in tiles]

    def length(self, chunks):
        return sum(math.dist(*c["n"]) for c in chunks)

    def test_two_tiles_share_a_pitch_without_a_gap_or_overlap(self):
        import roads
        frame = geodesy.EnuFrame(LAT, LON, 0.0)
        k = mapcells.cells_for_bbox(LAT, LON, LAT, LON)[0]
        # (centred on the corner of four tiles)
        ring = lonlat(rect(100, 64, 20, roads.TILE, roads.TILE))
        md = Cells({(k.x + dx, k.y + dy): layer([("a", [ring], {"sport": "soccer"}, "")])
                    for dx in (-1, 0, 1) for dy in (-1, 0, 1)})
        got = self.chunks(frame, md, [(0, 0), (1, 0), (0, 1), (1, 1)])
        self.assertTrue(all(got))
        whole = lay("soccer", rect(100, 64, 20))
        self.assertAlmostEqual(sum(map(self.length, got)), np.linalg.norm(whole[:, 0] - whole[:, 1], axis=1).sum(), delta=0.1)
        for (tx, ty), cs in zip([(0, 0), (1, 0), (0, 1), (1, 1)], got):
            p = np.array([c["n"] for c in cs])[..., :2]
            x0, y0, x1, y1 = roads.tile_bbox(tx, ty)
            self.assertTrue((p >= [x0, y0]).all() and (p < [x1, y1]).all())
        self.assertEqual(self.chunks(frame, md, [(0, 0)], [rect(20, 20, 0, roads.TILE, roads.TILE)]), [[]])      # a hall

    def test_the_same_lines_in_another_frame(self):
        f = layer([("a", [lonlat(rect(100, 64, 20))], {"sport": "soccer"}, "")])
        a = pitches.lines_of(f, 0)
        b = pitches.lines_of(layer([("a", [lonlat(rect(100, 64, 20))], {"sport": "soccer"}, "")]), 0)
        self.assertEqual(a[0].tobytes(), b[0].tobytes())               # (lon / lat: no tile's frame goes in)

    def test_a_pitch_the_map_cells_cut(self):
        k = mapcells.cells_for_bbox(LAT, LON, LAT, LON)[0]
        west, _south, _east, _north = k.bounds()
        ring = lonlat(rect(104, 68), LAT, west)                        # half in the cell to the west
        whole = pitches.lines_of(layer([("a", [ring], {"sport": "soccer"}, "")]), 0)

        def piece(side):
            r = ring.copy()
            r[:, 0] = np.minimum(r[:, 0], west) if side < 0 else np.maximum(r[:, 0], west)
            return layer([("a", [r], {"sport": "soccer"}, "")], clipped=True)
        cells = {(k.x, k.y): piece(1), (k.x - 1, k.y): piece(-1)}
        asked = []

        def more(c):
            asked.append((c.x, c.y))
            return cells.get((c.x, c.y))
        k2 = mapcells.CellKey(k.z, k.x - 1, k.y)
        a = pitches.lines_of(cells[(k.x, k.y)], 0, k, more)
        b = pitches.lines_of(cells[(k2.x, k2.y)], 0, k2, more)
        self.assertEqual(a[0].tobytes(), b[0].tobytes())
        np.testing.assert_allclose(a[0], whole[0], atol=1e-8)
        self.assertEqual(asked, [(k2.x, k2.y), (k.x, k.y)])            # (only the cell across the border it touches)
        # half of it looks like a small pitch: nothing until the other cell is there
        self.assertIsNotNone(ef.pitch_lines(1, [np.ascontiguousarray(cells[(k.x, k.y)].lonlat)]))
        self.assertIsNone(pitches.lines_of(cells[(k.x, k.y)], 0, k, lambda c: None))

    def test_off(self):
        md = Cells({})
        with mock.patch.object(pitches, "ON", False):
            self.assertEqual(pitches.chunks(geodesy.EnuFrame(LAT, LON, 0.0), 0, 0, md), [])
        self.assertEqual(md.asked, [])


class GroundTest(unittest.TestCase):
    """The generated ground's painted outline gives way to the real lines, and only to them."""

    def test_the_flag(self):
        import genground
        frame = geodesy.EnuFrame(LAT, LON, 0.0)
        f = layer([("a", [lonlat(rect(100, 64))], {"sport": "soccer"}, ""),
                   ("b", [lonlat(rect(60, 50, 0, 0, 90))], {"sport": "baseball"}, ""),
                   ("c", [lonlat(rect(91, 55, 0, 1, 2))], {"sport": "field_hockey"}, "")])      # on a's turf
        k = mapcells.cells_for_bbox(LAT, LON, LAT, LON)[0]
        _p, kinds, dirs, _ph = genground.polygons(frame, -128.0, -128.0, 256.0, 256, [("land_use", f, k)])
        self.assertEqual(kinds.tolist(), [genground.TURF] * 3)
        self.assertEqual(sorted(dirs[:, 2].tolist()), [0.0, 1.0, 1.0])
        with mock.patch.object(pitches, "ON", False):
            off = genground.polygons(frame, -128.0, -128.0, 256.0, 256, [("land_use", f, k)])[2]
        np.testing.assert_array_equal(off, dirs[:, :2])         # (off: the ground's inputs are the ones from before)

    def test_the_outline(self):
        import genground
        n = 64
        poly = np.zeros((n, n), np.uint32)
        poly[8:56, 8:56] = 1
        kind = np.where(poly, genground.TURF, genground.GRASS).astype(np.uint8)
        args = (np.full((n, n, 3), 90, np.uint8), kind, poly, np.full((n, n), 255, np.uint8), poly)

        def ground(dirs):
            return ef.gen_ground(*args, np.array([dirs]), np.zeros(1), 0.5, 0.5, 1.0, 0, 0, None, 0)
        old, own, without = ground([1.0, 0.0]), ground([1.0, 0.0, 1.0]), ground([1.0, 0.0, 0.0])
        self.assertEqual(old.tobytes(), without.tobytes())
        self.assertGreater(int(old[8:56, 8:56].max()), 180)
        self.assertLess(int(own[8:56, 8:56].max()), 140)


if __name__ == "__main__":
    unittest.main()
