"""Road selection precedes junction clearance, even across an equal-distance tie."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import randomplace


class RoadStartTest(unittest.TestCase):
    def test_first_tie_and_move_past_first_segment(self):
        # Both roads touch the origin. The first turns after 10 m, so the
        # 25 m clearance moves the car 15 m along the second segment.
        rings = [np.array([[0., 0.], [10., 0.], [10., 90.]]) / 111320.,
                 np.array([[0., 0.], [-100., 0.]]) / 111320.]

        class Roads:
            attrs = {"class": ["primary", "secondary"]}

            def __len__(self):
                return len(rings)

        md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"roads": Roads()}))
        with mock.patch.object(randomplace.mapcells, "cells_for_bbox", return_value=[1]), \
                mock.patch.object(randomplace.roadsmod, "ground_parts", side_effect=lambda f, i: [rings[i]]):
            lat, lon, kind = randomplace.road_spot(md, 0., 0., 1.)
        self.assertEqual(kind, "primary")
        self.assertAlmostEqual(lat * 111320., 15.)
        self.assertAlmostEqual(lon * 111320., 10.)

    def test_empty_and_short_rings_are_skipped(self):
        # As before the port: fewer than two points is no road, and the roads after it still count.
        rings = [[], np.empty((0, 2)), np.empty((0, 0)), [5.], [[0., 0.]], np.array([[0., 0.], [100., 0.]]) / 111320.]

        class Roads:
            attrs = {"class": ["primary"]}

            def __len__(self):
                return 1

        md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"roads": Roads()}))
        with mock.patch.object(randomplace.mapcells, "cells_for_bbox", return_value=[1]), \
                mock.patch.object(randomplace.roadsmod, "ground_parts", return_value=rings):
            lat, lon, kind = randomplace.road_spot(md, 0., 0., 1.)
        self.assertEqual((lat, kind), (0., "primary"))
        self.assertAlmostEqual(lon * 111320., 25.)
        with mock.patch.object(randomplace.mapcells, "cells_for_bbox", return_value=[1]), \
                mock.patch.object(randomplace.roadsmod, "ground_parts", return_value=rings[:-1]):
            self.assertIsNone(randomplace.road_spot(md, 0., 0., 1.))

    def test_retry_draw_order(self):
        rng = mock.Mock()
        rng.integers.return_value = 0
        rng.random.side_effect = [0., .5, .25, 0.]
        with mock.patch.object(randomplace, "_towns", [(0., 0., "München")]), \
                mock.patch.object(randomplace, "road_spot", side_effect=[OSError(), (2., 3., "primary")]) as search:
            self.assertEqual(randomplace.pick(None, rng), (2., 3., "Near München"))
        self.assertEqual(search.call_args_list, [mock.call(None, 0., 0.), mock.call(None, 0., 2000. / 111320.)])
        self.assertEqual(rng.mock_calls, [mock.call.integers(1), mock.call.random(), mock.call.random()] * 2)
