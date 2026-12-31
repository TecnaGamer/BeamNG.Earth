"""Byte contract for the two traffic caches, independent of a game install."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import ambientstock as stock


class TrafficJson(unittest.TestCase):
    def test_directory_order_and_escapes(self):
        native = stock._traffic_json()
        keys = ("van", "car")
        groups = {"z": keys, "a": ()}
        rows = [('é\x00"\\\b\f\r\t\n\x1f\x7f🍔.pc', 0, 4294967295)] * 2
        self.assertEqual(native.traffic_stock_stamp(2, 743, 42, keys, rows),
                         json.dumps([2, 743, 42, keys, rows]).encode())
        self.assertEqual(native.traffic_agent_stamp(1, 2, 743, 42, list(groups.items()), rows),
                         json.dumps([1, 2, 743, 42, groups, rows]).encode())

    def test_manifest_layouts(self):
        native = stock._traffic_json()
        car = dict(width=1.7, length=4.0, F=[1e-5, -0.0], R=[1e16, 0.3],
                   triangles=[40, 20, 10], sourceTriangles=40)
        for is_stock in (True, False):
            if not is_stock:
                car["model"] = "agent_traffic_é"
            data = dict(stamp="abc", recipe=2, files={"z": "h1", "a": "h2"}, cars={"v": car, "a": car})
            expected = json.dumps(data, sort_keys=True, indent=2 if is_stock else None).encode()
            self.assertEqual(native.traffic_manifest(data, stock=is_stock), expected)

    def test_stale_native(self):
        fast = stock._traffic_fast()
        with patch.object(fast._ef, "TRAFFIC_JSON_ABI", 0):
            with self.assertRaises(RuntimeError):
                stock._traffic_json()
