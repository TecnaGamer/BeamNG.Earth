"""The roofs' and squares' photo (the user's report 14 at Fells Point, 2026-11-12: Broadway Square drawn grey)."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import buildings  # noqa: E402
import geodesy  # noqa: E402
import imagery  # noqa: E402


import genground  # noqa: E402


@mock.patch.object(genground, "ON", False)      # (the 1 m photos' path, BNE_GEN_GROUND=off)
class PhotoSourcesTest(unittest.TestCase):
    def test_maryland_reads_its_own_photo_first(self):
        got = buildings._photo_sources(geodesy.EnuFrame(39.2822, -76.5931), -50, -50, 50, 50)
        self.assertEqual(got[0], "md6in")
        self.assertIn("virginia", got)          # (its box reaches Baltimore: the next in the chain)
        self.assertNotIn("md6in", buildings._photo_sources(geodesy.EnuFrame(40.7, -74.0), -50, -50, 50, 50))

    def test_new_zealands_roofs_never_wait_for_linz(self):
        """LINZ's photos are the ground's only: a road tile there asks for no roof photo, waits for none and is not
        built again for want of one (its picture takes many reads: 8 s a tile while the bucket did not answer)."""
        import revisit
        wellington, box = geodesy.EnuFrame(-41.2865, 174.7762), (-128, -128, 128, 128)
        with mock.patch.object(imagery, "DEFAULT_CHAIN", ("md6in", "nzortho", "eox2016")), \
                mock.patch.object(buildings, "_photo_reader_live", side_effect=AssertionError("a photo was asked for")):
            self.assertEqual(buildings._photo_sources(wellington, *box), ())
            with revisit.scope() as build:
                fut = buildings.RoofPhotoFuture(wellington, *box, "/nowhere")
                self.assertIsNone(fut.fut)
                self.assertIsNone(fut.colours([np.zeros((4, 2))]))
            self.assertTrue(build.complete)

    def test_any_size_asked_is_rendered_in_whole_cells(self):
        asked = []

        class Reader:
            def render(self, frame, x0, y0, size, px):
                asked.append(px)
                if px % imagery.MESH_CELLS:
                    raise ValueError("tile_warp: cells * cw == px")
                return np.zeros((px, px, 3), np.uint8), {"md6in": px * px}
        with mock.patch("streetfront._photo_reader", lambda *_a: Reader()):
            ph = buildings.roof_photo(geodesy.EnuFrame(39.2822, -76.5931), -40, -40, 40, 40, "/nowhere", px=174)
        self.assertIsNotNone(ph)
        self.assertEqual(asked, [176])


if __name__ == "__main__":
    unittest.main()
