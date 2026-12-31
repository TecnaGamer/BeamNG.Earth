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
import fast  # noqa: E402
import mapcells  # noqa: E402
import netfetch  # noqa: E402
import norway_sr16 as sr16  # noqa: E402
import vegetation as veg  # noqa: E402


class Sr16Test(unittest.TestCase):
    def tearDown(self):
        sr16._in_area.cache_clear()

    def test_the_trees_key_has_the_map_only_while_on(self):
        """The cells' folder (Vegetation._ident): off, the one of before; on, another, and another again with new border
        data or in a new half-year: trees made with and without the map never mix."""
        def folder(**on):
            with patch.multiple(sr16, **on), patch.object(sr16.countrybounds, "signature", return_value=borders):
                md = Mock(release="test", versions=lambda: {"v": 1})
                return veg.Vegetation(md, "cache").cell_ident()
        borders = "a"
        off = folder(ON=False)
        self.assertIsNotNone(off)
        with patch.object(sr16, "ident", side_effect=AssertionError("asked while off")):
            self.assertEqual(folder(ON=False), off)
        got = [off, folder(ON=True), folder(ON=True, HALF_YEAR=sr16.HALF_YEAR + 1)]
        borders = "b"
        got.append(folder(ON=True))
        self.assertEqual(len(set(got)), 4)

    def test_a_cell_is_asked_again_once_the_borders_are_there(self):
        norway, sweden = mapcells.cell_of(60.4, 5.3), mapcells.cell_of(59.33, 18.07)
        index = Mock(**{"at.side_effect": lambda lat, lon: None})
        with patch.object(sr16, "ON", True), patch.object(sr16.countrybounds, "bundled", return_value=index), \
                patch.object(sr16.countrybounds, "signature", return_value="none") as signature:
            self.assertFalse(sr16.wanted(norway.x, norway.y))
            index.at.side_effect = lambda lat, lon: "NO" if lon < 10 else "SE"
            signature.return_value = "here"
            self.assertTrue(sr16.wanted(norway.x, norway.y))
            self.assertFalse(sr16.wanted(sweden.x, sweden.y))
        with patch.object(sr16, "ON", False), patch.object(sr16.countrybounds, "bundled") as lookup:
            self.assertFalse(sr16.wanted(norway.x, norway.y))
            lookup.assert_not_called()

    def test_todays_species_groups_follow_the_stand(self):
        """The conifers and broadleaves the species rules made of the generic groups (species.rs), the open and the
        clump ones: each to the stand's kind, staying open or a clump; the others untouched."""
        t = veg.SR16_GROUP_TABLE
        for g in (veg.G_CONIFER, veg.G_SPRUCE, veg.G_PINE_EU, veg.G_PINE_WEST):
            self.assertEqual(t[g], (veg.G_SPRUCE, veg.G_PINE_EU, veg.G_BIRCH))
        for g in (veg.G_CONIFER_OPEN, veg.G_SPRUCE_OPEN, veg.G_PINE_EU_OPEN):
            self.assertEqual(t[g], (veg.G_SPRUCE_OPEN, veg.G_PINE_EU_OPEN, veg.G_BIRCH_OPEN))
        for g in (veg.G_BIRCH, veg.G_OAK, veg.G_BEECH, veg.G_DECIDUOUS):
            self.assertEqual(t[g], (veg.G_SPRUCE, veg.G_PINE_EU, g))
        for g in (veg.G_BIRCH_OPEN, veg.G_OAK_OPEN, veg.G_BEECH_OPEN):
            self.assertEqual(t[g], (veg.G_SPRUCE_OPEN, veg.G_PINE_EU_OPEN, g))
        self.assertEqual(t[veg.G_CONIFER_CLUMP], (veg.G_CONIFER_CLUMP, veg.G_CONIFER_CLUMP, veg.G_BIRCH_CLUMP))
        self.assertEqual(t[veg.G_BIRCH_CLUMP], (veg.G_CONIFER_CLUMP, veg.G_CONIFER_CLUMP, veg.G_BIRCH_CLUMP))
        for g in (veg.G_ROCK, veg.G_SHRUB, veg.G_PALM, veg.G_REDWOOD):
            self.assertEqual(t[g], (g, g, g))
        for g, stand in veg.SR16_GROUPS.items():        # (single trees and their clump: the same kind far and near)
            if g in veg.CLUMP_OF:
                self.assertEqual([veg.CLUMP_OF[s] for s in stand], list(t[veg.CLUMP_OF[g]]))

    @unittest.skipUnless(hasattr(fast._ef, "sr16_groups"), "build earthfast with the SR16 kernel")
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
        np.testing.assert_array_equal(result, [veg.G_SPRUCE, veg.G_PINE_EU, veg.G_BIRCH]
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

    def test_a_missing_tile_leaves_the_cell_short(self):
        """A failed read: the trees as they are, the cell not kept and asked for again later, not each minute; a module
        without the kernel is refused by name."""
        source = sr16.Source(Mock(**{"get.side_effect": netfetch.FetchError("down")}), None)
        key, one = mapcells.cell_of(60.4, 5.3), np.ones(1)
        index = Mock(**{"codes_at.return_value": ["NO"]})
        args = (key, (0, 0, 1, 1), one, one, one, one, np.zeros(1, np.uint8), veg.SR16_GROUP_TABLE)
        with patch.object(sr16.countrybounds, "bundled", return_value=index):
            with patch.object(fast, "_ef", Mock(SR16_ABI=sr16.ABI)):
                self.assertIsNone(source.groups(*args))
            with patch.object(fast, "_ef", Mock(SR16_ABI=None)), self.assertRaisesRegex(fast.NativeMissing, "SR16_ABI"):
                source.groups(*args)
        src = Path(veg.__file__).read_text(encoding="utf-8")
        self.assertIn("            self._measured_late(norway_sr16.RETRY_S)\n", src)


if __name__ == "__main__":
    unittest.main()
