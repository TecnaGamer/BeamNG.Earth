"""What the road worker keeps in memory: dropped, shared or found again, and the same bits either way."""
import gc
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import geodesy  # noqa: E402
import mapgeom  # noqa: E402


def layer(rng, n=300):
    ll = np.c_[139.63 + rng.uniform(-0.02, 0.02, 4 * n), 35.44 + rng.uniform(-0.02, 0.02, 4 * n)]
    one = np.arange(n + 1)
    return mapgeom.Features("roads", np.arange(n).astype(str), np.full(n, mapgeom.LINE), one, one, 4 * one, ll)


FRAMES = [geodesy.EnuFrame(35.44, 139.63, 0.0), geodesy.EnuFrame(35.46, 139.66, 0.0), geodesy.EnuFrame(35.40, 139.60, 0.0)]


class ConvertedCoordinates(unittest.TestCase):
    def setUp(self):
        mapgeom._xy_kept.clear()
        mapgeom._xy_bytes[0], mapgeom._xy_last[0] = 0, None
        idle = mock.patch.object(mapgeom, "XY_IDLE_S", 0.0)     # (the limit alone; what was just asked for: below)
        idle.start()
        self.addCleanup(idle.stop)

    def test_the_same_bits_whatever_was_dropped(self):
        rng = np.random.default_rng(1)
        layers = [layer(rng) for _ in range(6)]
        want = {}
        for i, f in enumerate(layers):
            for j, fr in enumerate(FRAMES):
                e, n, _ = fr.geodetic_to_enu(f.lonlat[:, 1], f.lonlat[:, 0], 0.0)
                want[i, j] = np.stack([e, n], axis=1).tobytes()
        one = layers[0].lonlat.nbytes
        for limit in (0.5, 2.5, 7.5, 1000):         # (in arrays of one layer)
            with mock.patch.object(mapgeom, "XY_MEMO_MB", limit * one / 1e6):
                for i, j in zip(rng.integers(0, 6, 300).tolist(), rng.integers(0, 3, 300).tolist()):
                    self.assertEqual(layers[i].xy_in(FRAMES[j]).tobytes(), want[i, j])
                    held = sum(a.nbytes for f in layers for a in f.__dict__["_xy_in"].values()) if all(
                        "_xy_in" in f.__dict__ for f in layers) else 0
                    held += sum(f.__dict__["_ecef"].nbytes for f in layers if "_ecef" in f.__dict__)
                    self.assertLessEqual(held, max(limit, 2) * 1.5 * one)

    def test_layers_read_in_turn_are_not_converted_at_every_ring(self):
        """enu_xy asks per ring: two layers over the limit read in turn dropped each other's array each time."""
        made = []

        class Counted(geodesy.EnuFrame):
            def geodetic_to_enu(self, *a):
                made.append(1)
                return super().geodetic_to_enu(*a)
        rng, fr = np.random.default_rng(3), Counted(35.44, 139.63, 0.0)
        pair = layer(rng), layer(rng)
        with mock.patch.object(mapgeom, "XY_MEMO_MB", 0.5 * pair[0].lonlat.nbytes / 1e6), \
                mock.patch.object(mapgeom, "XY_IDLE_S", 60.0):
            for _ in range(20):
                for f in pair:
                    mapgeom.enu_xy(f, fr, f.parts(7)[0][0])
        self.assertEqual(len(made), 2)
        self.assertEqual(mapgeom._xy_bytes[0], sum(n for _r, n, _t in mapgeom._xy_kept.values()))

    def test_a_frame_the_layer_drops_itself_is_not_counted_on(self):
        f = layer(np.random.default_rng(4))
        with mock.patch.object(mapgeom, "XY_IDLE_S", 60.0):
            for fr in FRAMES:           # (a layer keeps its last two frames)
                f.xy_in(fr)
        self.assertEqual(mapgeom._xy_bytes[0], sum(a.nbytes for a in f.__dict__["_xy_in"].values()) + f.__dict__["_ecef"].nbytes)

    def test_a_layer_gone_is_no_layer_to_drop_from(self):
        rng = np.random.default_rng(2)
        with mock.patch.object(mapgeom, "XY_MEMO_MB", 0.03):
            for _ in range(50):
                layer(rng).xy_in(FRAMES[0])
            gc.collect()
            f = layer(rng)
            f.xy_in(FRAMES[1])
            self.assertLessEqual(len(mapgeom._xy_kept), 3)
            self.assertIn((FRAMES[1].lat0, FRAMES[1].lon0, FRAMES[1].h0), f.__dict__["_xy_in"])


class ColumnsOfNone(unittest.TestCase):
    def test_only_columns_of_none_alone_are_shared(self):
        some = np.full(50, None, object)
        some[20] = np.array([1, 2, 3])
        attrs = {"none": np.full(50, None, object), "long": np.full(9000, None, object), "mixed": some,
                 "text": np.array(["a", None, None], object), "number": np.zeros(50), "empty": np.zeros(0, object)}
        before = dict(attrs)
        mapgeom.share_nones(attrs)
        for k in ("mixed", "text", "number", "empty"):
            self.assertIs(attrs[k], before[k])
        for k in ("none", "long"):
            self.assertEqual((attrs[k].dtype, attrs[k].shape), (before[k].dtype, before[k].shape))
            self.assertTrue(all(v is None for v in attrs[k]))
            self.assertIsNotNone(attrs[k].base)
            self.assertFalse(attrs[k].flags.writeable)
        with self.assertRaises(ValueError):
            attrs["none"][0] = 1
        self.assertIs(mapgeom.none_column(10).base, mapgeom.none_column(20).base)


class PlanStoreLetGo(unittest.TestCase):
    def test_a_late_reset_leaves_no_store_behind(self):
        import blockworker
        import grading
        import threading
        import types
        st = blockworker._State.__new__(blockworker._State)
        store = types.SimpleNamespace()
        st.__dict__.update(lock=threading.RLock(), plan_store=store, graders={}, chunks={}, chain_stores={},
                           md=types.SimpleNamespace())      # (late_reset lets go of the map layers' memory too)
        with mock.patch.object(grading, "_ACTIVE_STORE", store):
            st.late_reset()
            self.assertIsNone(grading._ACTIVE_STORE)
        newer = types.SimpleNamespace()
        st.plan_store = store
        with mock.patch.object(grading, "_ACTIVE_STORE", newer):
            st.late_reset()
            self.assertIs(grading._ACTIVE_STORE, newer, "another store is not its own to drop")


if __name__ == "__main__":
    unittest.main()
