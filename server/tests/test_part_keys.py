"""roads.part_keys: a bridge / tunnel / ground piece's key is the same in every map cell's copy of a long road, whatever
other ranges a copy has (gradesep spans found by the cells around it: the A4 at Glaireuse, #1020) or how far it
lengthened a deck (_skew_decks over the roads its own cell has crossing under it: PR #1013's A11)."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roads  # noqa: E402
from test_roads import features  # noqa: E402


def keys(raw, final, want):
    f = features([[(0.0, 0.0), (5000.0, 0.0)]], ["motorway"])
    with mock.patch.object(roads, "raw_level_ranges", lambda feats, i: list(raw)), \
            mock.patch.object(roads, "level_ranges", lambda feats, i, _home=True: list(final)):
        return roads._part_keys_new(f, 0, want)


class PartKeysTest(unittest.TestCase):
    RAW = [(0.4, 0.5, "bridge"), (0.8, 0.9, "bridge")]

    def test_a_lengthened_deck_keeps_its_key(self):
        a = keys(self.RAW, [(0.38, 0.52, "bridge"), (0.8, 0.9, "bridge")], "bridge")
        b = keys(self.RAW, self.RAW, "bridge")
        self.assertEqual(a, b)
        self.assertEqual(len(set(a)), 2)

    def test_another_copy_s_extra_bridge_shifts_nothing(self):
        far = [(0.1, 0.12, "bridge")] + self.RAW
        a = keys(far, far, "bridge")
        b = keys(self.RAW, self.RAW, "bridge")
        self.assertEqual(a[1:], b)

    def test_ground_pieces_between_them_too(self):
        a = keys(self.RAW, [(0.38, 0.52, "bridge"), (0.8, 0.9, "bridge")], "ground")
        b = keys(self.RAW, self.RAW, "ground")
        self.assertEqual(a, b)
        self.assertEqual(len(a), 3)

    def test_a_piece_over_no_mapped_range_keys_by_its_own_start(self):
        a = keys(self.RAW, self.RAW + [(0.95, 0.97, "bridge")], "bridge")
        self.assertEqual(len(set(a)), 3)
        self.assertGreater(a[2], roads.PART_KEY_OWN * roads.PART_KEY_SUB)

    def test_first_overlap_wins_and_subindices_saturate(self):
        raw = [(0., .5, "tunnel"), (.5, 1., "tunnel")]
        final = [(.25, .75, "tunnel")] * (roads.PART_KEY_SUB + 2)
        self.assertEqual(keys(raw, final, "tunnel"),
                         list(range(roads.PART_KEY_SUB)) + [roads.PART_KEY_SUB - 1] * 2)

    def test_own_start_rounds_to_even(self):
        final = [(.0000005, .2, "tunnel"), (.0000015, .5, "tunnel")]
        self.assertEqual(keys([], final, "tunnel"),
                         [(roads.PART_KEY_OWN + i) * roads.PART_KEY_SUB for i in (0, 2)])

    def test_whole_identity_and_filtered_cuts_share_ring_numbers(self):
        f = features([[(0., 0.), (1., 0.)]], ["motorway"])
        flat = np.zeros((2, 2))
        line = np.array([[0., 0.], [1., 0.]], np.float32)[::-1]
        f.parts = lambda i: [[line[:1], flat], [line]]
        a, b = roads._parts_by_level_new(f, 0, "ground", [])
        self.assertIs(a, flat)
        self.assertIs(b, line)
        ranges = [(0., .5, "tunnel")]
        with mock.patch.object(roads, "raw_level_ranges", return_value=ranges):
            self.assertEqual(roads._part_keys_new(f, 0, "tunnel", ranges), [roads.PART_KEY_RING])
        cut, = roads._parts_by_level_new(f, 0, "tunnel", ranges)
        np.testing.assert_array_equal(cut, [[1., 0.], [.5, 0.]])
        self.assertEqual(cut.dtype, np.float64)
        self.assertEqual(roads._feature_length_new(f, 0), 111320.)

    def test_ground_ranges_coalesce_overlap_and_drop_short_gaps(self):
        ranges = [(roads.MIN_PART, .5, "bridge"), (.3, .75, "tunnel")]
        self.assertEqual(roads.ground_ranges(ranges), [(.75, 1.)])
        with self.assertRaisesRegex(ValueError, "not enough values"):
            roads.ground_ranges([(.1, .2)])

    def test_a_bridge_too_short_to_build_leaves_no_hole(self):
        """A bridge of up to MIN_PART of its segment (8 m of 10 km) is not built: the road goes on there on the ground."""
        short = (.5, .5008, "bridge")
        self.assertEqual(roads.ground_ranges([short]), [(0., 1.)])
        self.assertEqual(roads.ground_ranges([short, (.7, .8, "bridge")]), [(0., .7), (.8, 1.)])
        f = features([[(0., 0.), (10000., 0.)]], ["motorway"])
        with mock.patch.object(roads, "level_ranges", lambda feats, i, _home=True: [short]):
            self.assertEqual(roads._parts_by_level_new(f, 0, "bridge"), [])
            ground, = roads._parts_by_level_new(f, 0, "ground")
            self.assertEqual(len(roads._part_keys_new(f, 0, "ground")), 1)
        self.assertEqual((tuple(ground[0]), tuple(ground[-1])), (tuple(f.parts(0)[0][0][0]), tuple(f.parts(0)[0][0][-1])))

    def test_two_short_pieces_in_a_row_are_no_bridge_either(self):
        """Each is up to MIN_PART, both together longer: the kernel looks at each piece alone and builds none, so the road
        goes on over both. One of exactly MIN_PART is not built, one just longer is."""
        f = features([[(0., 0.), (10000., 0.)]], ["motorway"])
        for kind in ("bridge", "tunnel"):
            two = [(.5, .5008, kind), (.5008, .5016, kind)]
            self.assertEqual(roads._interval_kernel().road_level_parts(f, 0, kind, two, roads.MIN_PART), [])
            self.assertEqual(roads._parts_by_level_new(f, 0, kind, two), [])
            self.assertEqual(roads.ground_ranges(two), [(0., 1.)])
            just, longer = (0., roads.MIN_PART, kind), (0., np.nextafter(roads.MIN_PART, 1.), kind)
            for row, built in ((just, 0), (longer, 1)):
                self.assertEqual(len(roads._interval_kernel().road_level_parts(f, 0, kind, [row], roads.MIN_PART)), built)
                self.assertEqual(len(roads._parts_by_level_new(f, 0, kind, [row])), built)
                self.assertEqual(roads._built_ranges([row]), [row] * built)


if __name__ == "__main__":
    unittest.main()
