"""Far texture refresh order and service boundaries."""
import os
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import earthd  # noqa: E402
import farfield  # noqa: E402
import fast  # noqa: E402


class RevealTest(unittest.TestCase):
    def setUp(self):
        self.far = earthd.msgs.FarState(earthd._far_cfg())
        self.tiles = [farfield.Tile(4, i, 0) for i in range(5)]
        self.keys = [(1, t.key) for t in self.tiles]
        self.far.set_desired({t.key: t for t in self.tiles})
        self.far.set_shown({(1, t.key): t.bbox for t in self.tiles[1:]})
        self.far.set_sent({t.key: t for t in self.tiles[:2]})
        self.records = [NS(material="m", stale=i >= 3, tex_px=128, coarse=False) for i in range(5)]
        self.records[2].material = None
        self.s = NS(FAR_LEASE_ABI=1, anchors={1: NS(id=1)}, pvs_on=True, tiles=dict(zip(self.keys, self.records)),
                    far_owner={self.keys[4]}, pvs_stats={"revealed": 7}, _retex_pump=Mock(), far_stale=Mock())
        self.c = NS(s=self.s, _far=lambda: self.far, active=1, first_ramp=None, tex_short_many=Mock())

    def test_writer_and_publication_order(self):
        def query(pairs):
            self.assertEqual([t for _, t in pairs], [self.tiles[i] for i in (0, 1, 4)])
            self.far.set_desired({})
            self.s.tiles.clear()
            return [True, False, True]
        self.c.tex_short_many = query
        earthd.Connection.pvs_reveal(self.c)
        self.assertEqual(self.s.pvs_stats["revealed"], 9)
        self.assertEqual([args[0] for args, kw in self.s.far_stale.call_args_list], self.keys[:1] + self.keys[4:])
        for i, (args, kw) in zip((0, 4), self.s.far_stale.call_args_list):
            self.assertIs(args[1], self.records[i])
            self.assertEqual(kw, {"pump": False})
        self.s._retex_pump.assert_called_once_with()

    def test_partial_failure_does_not_pump(self):
        self.c.tex_short_many.return_value = [True, True, True]
        self.s.far_stale.side_effect = [None, LookupError("writer")]
        with self.assertRaisesRegex(LookupError, "writer"):
            earthd.Connection.pvs_reveal(self.c)
        self.assertEqual(self.s.far_stale.call_count, 2)
        self.assertEqual(self.s.pvs_stats["revealed"], 7)
        self.s._retex_pump.assert_not_called()

    def test_hidden_probe_only_when_needed(self):
        self.s.tile_tex_px_many = Mock(return_value=[256, 128, 128])
        self.s.pvs_hidden = Mock(return_value=True)
        for r in self.records[:2]:
            r.coarse = True
        self.records[3].tex_px = 0
        self.records[3].coarse = True
        pairs = list(zip(self.records, self.tiles))[:4]
        self.assertEqual(earthd.Connection.tex_short_many(self.c, pairs), [True, False, False, True])
        self.s.pvs_hidden.assert_called_once_with(self.s.anchors[1], self.tiles[1])

    def test_retry_and_empty_snapshot(self):
        self.c._far = lambda: NS(reveal_snapshot=Mock(side_effect=[None, []]))
        self.c.tex_short_many.return_value = []
        with patch.object(earthd.time, "sleep") as retry:
            earthd.Connection.pvs_reveal(self.c)
            retry.assert_called_once_with(0)
        self.c.tex_short_many.assert_called_once_with([])
        self.s._retex_pump.assert_not_called()

    def test_old_call_shape_and_mixed_install(self):
        earthd.require_far_reveal()
        with self.assertRaisesRegex(RuntimeError, "FAR_REVEAL_ABI"):
            self.far.pvs_reveal(self.c, self.s)
        self.c.tex_short_many.assert_not_called()
        with patch.object(fast._ef, "FAR_REVEAL_ABI", 0), self.assertRaises(fast.NativeMissing):
            earthd.require_far_reveal()
