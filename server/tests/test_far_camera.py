"""Pinned far visibility decisions at the camera thresholds."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import earthd  # noqa: E402
import farpvs as pv  # noqa: E402
import fast  # noqa: E402


class CameraTest(unittest.TestCase):
    def test_square(self):
        self.assertEqual(pv.region(-250., 750., 0., 0.), (0., 1000., 1500.))
        self.assertEqual(pv.region(249., 0., 0.5, 0.), (0., 0., 1500.))
        self.assertEqual(pv.region(249., 0., 0.501, 0.), (500., 0., 1500.))
        self.assertEqual(pv.region(0., 0., 120., -160.), (1000., -1500., 4000.))
        with self.assertRaises(ValueError):
            pv.region(float("nan"), 0., 1., 0.)

    def test_class_kept_only_for_the_same_anchor(self):
        field = SimpleNamespace(rings=SimpleNamespace(ground_hi=lambda x, y: 100.))
        s = SimpleNamespace(anchors={"a": SimpleNamespace(id="a")}, pvs_on=True, imagery=object(), horizon=False,
                            pvs_fields={}, pvs_field=lambda a, r: field, radius=1.)
        for aid, previous in (("a", 2), ("b", None)):
            held = SimpleNamespace(aid=aid, eye_class=2, valid_at=lambda *a: True)
            c = SimpleNamespace(s=s, active="a", map_view=False, map_open=False, eye_now=105., first_ramp=None,
                                radius=1., view_focus=(0., 0.), pvs=held, vel=(0., 0.), pvs_key=None,
                                pvs_job=object(), pvs_ppr=lambda: 1024.)
            with patch.object(pv, "eye_class_for", wraps=pv.eye_class_for) as f:
                earthd.Connection.pvs_tick(c)
            f.assert_called_once_with(5., previous)

    def test_camera_class(self):
        self.assertEqual(pv.eye_class_for(4., 2), 0)
        self.assertEqual(pv.eye_class_for(4.001, 2), 2)
        self.assertEqual(pv.eye_class_for(6.), 0)
        self.assertEqual(pv.eye_class_for(6.001), 1)
        self.assertIsNone(pv.eye_class_for(278.001, 3))
        with patch.object(pv, "EYE_CLASSES", (50.,)):
            self.assertEqual(pv.eye_class_for(48.), 0)
            self.assertIsNone(pv.eye_class_for(48.001))

    def test_resolution(self):
        for cam, expected in [(None, 1024.), ({"h": "x"}, 1024.), ({"h": 2160, "fovDeg": 1}, 1024.),
                              ({"h": 2160, "fovDeg": 170}, 1024.), ({"h": "2160"}, 2048.),
                              ({"h": 1440, "fovDeg": 60}, 1448.1546878700494)]:
            self.assertEqual(earthd.Connection.pvs_ppr(SimpleNamespace(cam=cam)), expected)

    def test_stale_module(self):
        for name, value in [("FAR_CAMERA_ABI", 2), ("far_pvs_ppr", None),
                            ("far_pvs_class", None), ("far_pvs_region", None)]:
            with patch.object(fast._ef, name, value):
                with self.assertRaisesRegex(fast.NativeMissing, name):
                    pv.require_camera()
