"""Connection order, tile scope and per-position photo limits."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import earthd  # noqa: E402
import farfield  # noqa: E402
import fast  # noqa: E402


class TileVotesTest(unittest.TestCase):
    def setUp(self):
        self.tile = farfield.Tile(4, 1, 2)
        self.anchor = SimpleNamespace(id=1)
        self.calls = []
        self.s = SimpleNamespace(pvs_on=True, pvs_fields={1: True}, up_px_many=lambda *args: [1024, 512])

    def observer(self, aid, desired, reply):
        def sizes(rows):
            self.calls.append(rows)
            return reply

        return SimpleNamespace(active=aid, desired={t.key: t for t in desired},
                               pvs=SimpleNamespace(aid=aid, tex_px_many=sizes))

    def widths(self, tiles):
        return earthd.Server.pvs_px_many(self.s, self.anchor, tiles, [512, 256])

    def test_same_key_different_limits(self):
        tiles = [self.tile] * 2
        a = self.observer(1, tiles, [600, 600])
        b = self.observer(1, tiles, [800])
        self.s.connections = [a, b]
        self.assertEqual(self.widths(tiles), [800, 512])
        self.assertEqual([len(rows) for rows in self.calls], [2, 1])
        self.assertEqual(self.calls[1][0][-2:], (512, 1024))

    def test_stale_set_after_partial_and_final_votes(self):
        tiles = [self.tile] * 2
        a = self.observer(1, tiles, [128, 512])
        b = self.observer(1, tiles, [])
        b.pvs.aid = 2
        self.s.connections = [a, b, a]
        self.assertEqual(self.widths(tiles), [512, 512])
        self.assertEqual(len(self.calls), 1)
        self.s.connections = [b, a]
        self.assertEqual(self.widths(tiles), [512, 256])
        self.assertEqual(len(self.calls), 1)

    def test_other_anchor_uses_its_own_global_geometry(self):
        tile = farfield.GTile(13, 4, 3, 4, (0., 0., 4., 0., 4., 4., 0., 4.), 4.)
        other = farfield.GTile(13, 4, 3, 4, (1., 1., 5., 1., 5., 5., 1., 5.), 4.)
        self.s.connections = [self.observer(2, [self.tile, other], [128])]
        self.assertEqual(self.widths([self.tile, tile]), [512, 128])
        self.assertEqual(self.calls, [[(tile.key, other.bbox, 4, 4., 256, 512)]])

    def test_missing_interface(self):
        earthd.require_tile_votes()
        for name in ("TILE_VOTES_ABI", "TileVotes"):
            with self.subTest(name=name), patch.object(fast._ef, name, 0), self.assertRaises(fast.NativeMissing):
                earthd.require_tile_votes()
