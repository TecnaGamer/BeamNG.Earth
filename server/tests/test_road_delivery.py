"""Road update decisions and the v1 packet boundary."""
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast
import roadstate


class RoadDelivery(unittest.TestCase):
    def setUp(self):
        self.ef = roadstate._delivery()
        self.assertEqual(self.ef.ROAD_DELIVERY_ABI, 1)

    def test_new_cover_and_reloaded_level(self):
        pose = self.ef.road_pose
        self.assertEqual(pose(None, True, 0., 50.), (True, True, False))
        self.assertEqual(pose(False, False, 50., 50.), (False, False, True))
        self.assertEqual(pose(True, False, 51., 50.), (True, False, False))

    def test_empty_and_reordered_patches(self):
        build = self.ef.road_patch
        self.assertEqual(build([], [], 17, None), {})
        self.assertIsNone(build([], [], 17, {}))
        keys = [(10, 2), (2, 5), (10, 2)]
        packet = build(keys, [1, 4, 1], 17, None)
        self.assertEqual(list(packet.items()), [("g17_2_5", 4), ("g17_10_2", 1)])
        self.assertIsNone(build(keys, [1, 4, 1], 17, dict(reversed(list(packet.items())))))
        with self.assertRaises(ValueError):
            build(keys, [1], 17, None)

    def test_failed_send_can_retry_without_lock(self):
        state = roadstate.RoadState(SimpleNamespace(), None)
        state.tiles = {(10, 2): {"wet": 3}}
        client = Mock()
        def send(message):
            self.assertFalse(state.lock.locked())
            if client.send.call_count == 1:
                raise OSError("disconnected")
        client.send.side_effect = send
        with self.assertRaises(OSError):
            state._send(client, [(10, 2)])
        self.assertNotIn(client, state.sent)
        for _ in range(2):
            state._send(client, [(10, 2)])
        self.assertEqual(client.send.call_count, 2)
        self.assertEqual(state.stats["patches"], 1)

    def test_old_binding_before_cover_acknowledgement(self):
        state = roadstate.RoadState(SimpleNamespace(), None)
        client = Mock(road_cover_aid=4)
        frame = Mock()
        frame.enu_to_geodetic.return_value = (46., 10., 1.)
        with patch.object(self.ef, "ROAD_DELIVERY_ABI", 0):
            with self.assertRaises(fast.NativeMissing):
                state.on_pose(client, frame, 0, 0, 0, aid=4)
        self.assertEqual(client.road_cover_aid, 4)
        client.send.assert_not_called()
