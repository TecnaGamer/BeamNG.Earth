"""Opt-in, country boundary and WMS portrayal regressions for SR16."""
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mapcells  # noqa: E402
import netfetch  # noqa: E402
import norway_sr16 as sr16  # noqa: E402
import vegetation as veg  # noqa: E402


class Sr16Test(unittest.TestCase):
    def tearDown(self):
        sr16.cell_tag.cache_clear()

    def test_opt_in_requires_country_index_and_leaves_other_cache_paths_identical(self):
        norway = mapcells.cell_of(60.4, 5.3)
        sweden = mapcells.cell_of(59.33, 18.07)
        elsewhere = mapcells.cell_of(47.4, 8.55)
        index = Mock(**{"at.side_effect": lambda lat, lon: "NO" if lon < 10 else "SE"})
        with patch.object(sr16, "ON", False), patch.object(sr16.countrybounds, "bundled") as lookup:
            stock = veg.Vegetation(Mock(release="test"), "cache")
            stock_paths = [stock._path(k.x, k.y) for k in (norway, sweden, elsewhere)]
            lookup.assert_not_called()
        with patch.object(sr16, "ON", True), patch.object(sr16.countrybounds, "bundled", return_value=index), \
                patch.object(sr16.countrybounds, "signature", return_value="test:country-data"):
            enabled = veg.Vegetation(Mock(release="test"), "cache")
            paths = [enabled._path(k.x, k.y) for k in (norway, sweden, elsewhere)]
            self.assertIn(sr16.VARIANT, paths[0])
            self.assertEqual(paths[1:], stock_paths[1:])
            self.assertEqual(index.at.call_count, 2)

    def test_native_portrayal_and_per_item_country_gate(self):
        colors = [(82, 176, 56, 255), (205, 170, 101, 255), (255, 220, 130, 255), (255, 183, 38, 255),
                  (82, 176, 56, 0), (205, 170, 101, 255), (255, 220, 130, 255), (81, 176, 56, 255)]
        image = Image.new("RGBA", (256, 256))
        for i, pixel in enumerate(colors):
            image.putpixel((i % 4, i // 4), pixel)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        fetcher = Mock()
        fetcher.get.return_value = netfetch.Response(200, buffer.getvalue())
        index = Mock(**{"codes_at.return_value": ["NO"] * 5 + ["SE", None, "NO"]})
        source = sr16.Source(fetcher, None)
        key = mapcells.cell_of(60.4, 5.3)
        bounds = (0, 0, 256, 256)
        original = np.full(8, veg.G_CONIFER, np.uint8)
        xs = np.tile(np.arange(4) + 0.5, 2)
        ys = np.repeat([255.5, 254.5], 4)
        with patch.object(sr16.countrybounds, "bundled", return_value=index):
            result = source.groups(key, bounds, xs, ys, xs, ys, original, veg.SR16_GROUP_TABLE)
        np.testing.assert_array_equal(result, [veg.G_CONIFER, veg.G_PINE_WEST, veg.G_DECIDUOUS]
                                      + [veg.G_CONIFER] * 5)
        np.testing.assert_array_equal(original, np.full(8, veg.G_CONIFER))
        self.assertEqual(fetcher.get.call_args.kwargs, {"max_bytes": sr16.MAX_BYTES})
        query = parse_qs(urlsplit(fetcher.get.call_args.args[0]).query)
        self.assertEqual(query["LAYERS"], ["SRVTRESLAG"])
        self.assertEqual(query["CRS"], ["EPSG:3857"])

    def test_mapped_types_are_preserved_and_failed_source_keeps_groups(self):
        points = np.array([5.2, 5.3, 5.4], np.float64)
        kind = np.array([veg.KIND_TREE, veg.KIND_TREE, veg.KIND_BUSH], np.uint8)
        original = np.array([veg.G_CONIFER, veg.G_CONIFER, veg.G_SHRUB], np.uint8)
        trees = veg.Items(points, np.full(3, 60.4), np.ones(3), np.ones(3), kind, original.copy(),
                          np.ones(3), np.ones(3), np.ones(3),
                          gsource=np.array([veg.natural.S_PRIOR, veg.natural.S_MAPPED, veg.natural.S_PRIOR]))
        fixture = Mock()
        fixture.groups.side_effect = [None, np.array([veg.G_DECIDUOUS], np.uint8)]
        vegetation = veg.Vegetation(Mock())
        vegetation._sr16 = fixture
        key = mapcells.cell_of(60.4, 5.3)
        bbox = (0, 0, 1, 1)
        self.assertFalse(vegetation._classify_sr16(key, bbox, trees))
        np.testing.assert_array_equal(trees.group, original)
        self.assertTrue(vegetation._classify_sr16(key, bbox, trees))
        np.testing.assert_array_equal(trees.group, [veg.G_DECIDUOUS, veg.G_CONIFER, veg.G_SHRUB])
        np.testing.assert_array_equal(trees.lon, points)
        np.testing.assert_array_equal(trees.gsource, [veg.natural.S_MEASURED, veg.natural.S_MAPPED,
                                                      veg.natural.S_PRIOR])


if __name__ == "__main__":
    unittest.main()
