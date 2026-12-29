"""Connection.late_refresh: a block built before its cells' lidar came, replaced once with its road geotiles, never near
the car, and not at all when its ground is the same (lateground.py)."""
import asyncio
import sys
import time
import types
import unittest
from collections import OrderedDict, deque
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import earthd  # noqa: E402
import geotiles  # noqa: E402
import lateground  # noqa: E402
import mapcells  # noqa: E402
from test_roads import FRAME  # noqa: E402

KEY = (1, 0.0, 0.0)


def tile_at(x, y):
    la, lo, _ = FRAME.enu_to_geodetic(x, y, 0.0)
    return tuple(int(v) for v in geotiles.tile_of(float(la), float(lo)))


class LateRefreshTest(unittest.TestCase):
    def run_case(self, moved, poses):
        """[(message types sent, tiles asked again)] after each car position of poses, and the block's rebuilds."""
        half = lateground.block_box(KEY, 1024)[2]
        at = (100.5 * earthd.heightmap.SQUARE - half,) * 2      # (the changed sample, near the south-west corner)
        old, new = np.zeros((1024, 1024)), np.zeros((1024, 1024))
        new[100, 100] = moved
        la, lo, _ = FRAME.enu_to_geodetic(*at, 0.0)
        cell = tuple(mapcells.cell_of(float(la), float(lo)))
        out, builds, published = [], [], []

        async def go():
            s = earthd.Server.__new__(earthd.Server)
            s.hm, s.hm_inflight = OrderedDict({KEY: {"ter": "old"}}), {}
            s.hm_committed, s.hm_sent = deque([KEY]), deque([KEY])
            s.late_log, s.late_published, s.late_rebuild = [(time.monotonic() - 10, cell)], 0, set()
            s.late, s.out_dir, s.layout = None, "", types.SimpleNamespace(block=1024)
            s.anchors = {1: types.SimpleNamespace(id=1, frame=FRAME)}
            s.late_publish = published.append

            async def repaint(anchor, key, marks=None, why=None):
                builds.append(key)
                s.hm[key] = {"ter": "new"}
                return s.hm[key]
            s.repaint_terrain = repaint
            c = earthd.Connection.__new__(earthd.Connection)
            sent, again = [], []
            c.s, c.loop = s, asyncio.get_running_loop()
            c.late_seen, c.late_busy, c.late_held, c.late_tiles, c.late_at = None, False, None, set(), float("-inf")
            c.roads_busy = c.pads_busy = False
            c.roads = earthd.roadsmod.GeoTracker()
            c.roads.sent = {tile_at(*at), tile_at(0.0, 0.0)}
            c.roads.again = lambda ks: again.extend(ks)
            c.send = lambda m: sent.append(m["type"])
            c.terrain_msg = lambda key, info: {}
            c.spawn = lambda co: asyncio.ensure_future(co)
            for x, y in poses:
                for _ in range(8):
                    c.late_refresh(1, x, y)
                    for _ in range(100):
                        await asyncio.sleep(0.002)
                        if not c.late_busy:
                            break
                if poses:
                    self.assertIs(earthd.Connection.late_holds(c, KEY), c.late_held is not None)
                out.append((list(sent), list(again)))
        reads = lambda path, info: old if info["ter"] == "old" else new     # noqa: E731
        with mock.patch.object(lateground, "read_heights", reads), mock.patch.object(lateground, "NEAR_S", 0.0):
            asyncio.run(go())
        self.assertEqual(published, [{cell}], "the processes told once")
        self.assertEqual(builds, [KEY], "built again once")
        return out, tile_at(*at), at

    def test_held_near_then_sent_once_with_its_tiles(self):
        half = lateground.block_box(KEY, 1024)[2]
        near = (150.0 - half, 150.0 - half)
        out, tile, _at = self.run_case(4.0, [near, near, (half - 100, half - 100), (half - 100, half - 100)])
        self.assertEqual(out[1], ([], []), "sent under the car")
        self.assertEqual(out[2][0], ["terrain_refresh"])
        self.assertIn(tile, out[2][1], "the road tile with its ground")
        self.assertEqual(out[3], out[2], "sent twice")

    def test_same_ground_sends_nothing(self):
        out, _tile, _at = self.run_case(0.05, [(900.0, 900.0), (900.0, 900.0)])
        self.assertEqual(out[-1], ([], []))


if __name__ == "__main__":
    unittest.main()
