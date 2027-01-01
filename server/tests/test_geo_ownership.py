"""Tile edges in local coordinates, scalar, packed and broadcast queries."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import npyguard  # noqa: E402,F401
import numpy as np  # noqa: E402

import fast  # noqa: E402
import geotiles as gt  # noqa: E402


class GeoOwnershipTest(unittest.TestCase):
    def test_geo_edges_in_both_hemispheres(self):
        for lat, lon in [(39.2834, -76.5934), (-33.45, -70.67), (79.4, 179.99)]:
            tile = gt.geobox(*gt.tile_of(lat, lon))
            self.assertIs(tile.box.owner, tile)
            self.assertIs(tile.box.quad, tile.quad)
            self.assertEqual(tile.quad.shape, (4, 2))
            self.assertIs(type(tile.inner[0]), np.float64)
            self.assertIs(type(tile.box[0]), float)
            # Include exact corners and a millimetre to either side.
            xs, ys = tile.quad.T
            x = xs[:, None] + np.array([-.001, 0., .001])
            y = ys[:, None]
            la, lo, _ = tile.frame.enu_to_geodetic(x, y, 0.)
            gx, gy = gt.tile_of(la, lo, tile.z)
            expected = (gx == tile.gx) & (gy == tile.gy)
            np.testing.assert_array_equal(gt.box_owns(tile.box, x, y), expected)
            for i, j in np.ndindex(x.shape):
                self.assertIs(tile.owns(float(x[i, j]), float(y[i, 0])), bool(expected[i, j]))

    def test_strides_empty_and_scalar(self):
        t = gt.geobox(*gt.tile_of(39., 15.))
        x = np.array([[0., -1e6], [1e6, 1.]])
        x.flags.writeable = False
        np.testing.assert_array_equal(t.owns(x[::-1], 0), [[False, True], [True, False]])
        self.assertIs(t.owns(np.array(0.), 0), True)
        self.assertIs(t.owns(0., float("inf")), False)
        mask = t.owns(np.empty((0, 1)), np.arange(3))
        self.assertEqual(mask.shape, (0, 3))
        self.assertEqual(mask.dtype, np.bool_)
        with self.assertRaises(ValueError):
            t.owns(np.zeros(4), np.zeros(2))

    def test_neighbouring_boxes_partition_a_seam(self):
        gx, gy = gt.tile_of(39., -76.)
        t, u = gt.geobox(gx, gy), gt.geobox(gx + 1, gy)
        lat, _, _, _, _, east = gt.info(gx, gy)
        for delta in (-1e-8, 1e-8):
            owners = []
            for tile in (t, u):
                x, y, _ = tile.frame.geodetic_to_enu(lat, east + delta)
                owners.append(tile.box.owns(float(x), float(y)))
            self.assertEqual(owners, [delta < 0., delta > 0.])

    def test_module_must_support_geo_ownership(self):
        with patch.object(fast._ef, "GEO_OWNERSHIP_ABI", 0):
            with self.assertRaises(fast.NativeMissing):
                gt.GeoBox(10, 10)
