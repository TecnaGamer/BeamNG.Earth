"""Map and high flight texture decisions recorded before the native projection."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import earthd  # noqa: E402
import fast  # noqa: E402


def tile(x):
    return SimpleNamespace(level=4, bbox=(x - 0.5, -0.5, x + 0.5, 0.5))


class MapScreenTest(unittest.TestCase):
    def setUp(self):
        self.camera = dict(x=0, y=0, z=0, fx=5, fy=0, fz=0, tx=1, tz=0, fovDeg=60)
        self.conn = SimpleNamespace(active=1, cam=self.camera, map_view=True, eye_clearance=Mock())
        self.server = SimpleNamespace(tex_size=lambda level: 2048, connections=[self.conn],
                                      pvs_px_many=lambda anchor, tiles, sizes: sizes)

    def widths(self, *tiles):
        return earthd.Server.tile_tex_px_many(self.server, SimpleNamespace(id=1), tiles)

    def test_original_camera_batch(self):
        tiles = [tile(x) for x in (0, -4, 4, 12, 100, 4, -1, -0.999, -1.001)]
        with patch.object(fast._ef, "map_screen_widths", wraps=fast._ef.map_screen_widths) as project:
            self.assertEqual(self.widths(*tiles), [2048, 128, 512, 256, 128, 512, 128, 2048, 128])
            project.assert_called_once()
        self.conn.eye_clearance.assert_not_called()

    def test_votes_before_floor(self):
        self.server.pvs_px_many = lambda *args: [64, 64, 64]
        self.assertEqual(self.widths(tile(0), tile(-5), tile(5), tile(9)), [64, 64, 128])

    def test_flight_and_missing_terrain(self):
        self.conn.map_view = False
        del self.camera["tz"]
        self.conn.eye_clearance.side_effect = [300, 301, 302]
        self.assertEqual(self.widths(tile(-4)), [2048])
        self.assertEqual(self.widths(tile(-4)), [128])
        self.assertEqual(self.conn.eye_clearance.call_count, 3)

    def test_invalid_and_degenerate(self):
        self.camera["fx"] = "bad"
        self.assertEqual(self.widths(tile(-4)), [2048])
        self.camera["fx"] = 0
        self.assertEqual(self.widths(tile(5)), [128])
        with self.assertRaisesRegex(ZeroDivisionError, "float division by zero"):
            self.widths(SimpleNamespace(level=4, bbox=(0, 0, 0, 0)))
        self.camera.update(fx=1, fovDeg=1e-310)
        with self.assertRaisesRegex(OverflowError, "cannot convert float infinity to integer"):
            self.widths(tile(5))

    def test_mixed_install(self):
        earthd.require_map_screen()
        for key, value in (("MAP_SCREEN_ABI", 2), ("map_screen_widths", None)):
            with patch.object(fast._ef, key, value), self.assertRaises(fast.NativeMissing):
                earthd.require_map_screen()
