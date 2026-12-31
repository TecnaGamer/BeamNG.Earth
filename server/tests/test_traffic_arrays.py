"""COLLADA numeric tables at the standalone launcher boundary."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import ambientstock as stock


class TrafficArrays(unittest.TestCase):
    def test_storage_and_precision(self):
        ef = stock._traffic_fast()._ef
        # (the numbers of 2**31 and more have fixed values: numpy's own reader goes through the platform's C long, 32 bits
        # on Windows, and gives other ones there)
        for read, dtype, text, wide, values in (
                (ef.traffic_floats, np.float64, "\n-0 .5\t1.e+3 5e-324 1.7976931348623157e308", "", []),
                (ef.traffic_indices, np.int32, "-1 0 +2 2147483647 -2147483648", "2147483648 4294967296", [-2147483648, 0]),
                (ef.traffic_sizes, np.int64, "3 4\n 64", "4294967296 9223372036854775808",
                 [4294967296, 9223372036854775807])):
            actual = read(text)
            self.assertEqual(actual.dtype, dtype)
            self.assertEqual(actual.tobytes(), np.fromstring(text, sep=" ", dtype=dtype).tobytes())
            self.assertEqual(read(wide).dtype, dtype)
            self.assertEqual(read(wide).tolist(), values)
            self.assertEqual(read("").shape, (0,))
            with self.assertRaisesRegex(ValueError, "unmatched data"):
                read("1 2 3x")

    def test_matrix_rejected_before_mesh_lookup(self):
        lib = stock.Library.__new__(stock.Library)
        lib.saved = {}
        lib.nodes = {"car": ET.fromstring("<node><matrix>1.0 2e</matrix></node>")}
        fast = stock._traffic_fast()
        with patch.object(fast._ef, "traffic_floats", wraps=fast._ef.traffic_floats) as parse:
            with self.assertRaisesRegex(ValueError, "unmatched data"):
                lib.mesh("car")
            parse.assert_called_once_with("1.0 2e")
        self.assertFalse(lib.saved)
        with patch.object(fast._ef, "TRAFFIC_ARRAY_ABI", 0):
            with self.assertRaises(fast.NativeMissing):
                lib.mesh("car")
