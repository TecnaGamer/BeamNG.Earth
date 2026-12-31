"""Offline job validation through the worker's real survey and build entry points."""
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import npyguard  # noqa: E402,F401
import blockworker  # noqa: E402
import earthd  # noqa: E402
import fast  # noqa: E402
import jobworker  # noqa: E402


class JobRequestTest(unittest.TestCase):
    def setUp(self):
        self.session = {"places": {}, "out_dir": "out"}
        self.args = dict(lat=-0.0, lon=36.900000000000006, size=earthd.BLOCK_SIZES[0], aid=7,
                         hm_zoom=10, q=1 / 128, cx=-.75, cy=-9.5, provisional=False, ground_at=[2, -0.0],
                         name="hm_7_0_-9_009.png", ter_name="hm_7_0_-9_009.ter")

    def test_fields_before_grid_before_names_before_reservation(self):
        with mock.patch.object(blockworker, "build") as build:
            for changes, prefix in [
                    (dict(size=1, q=.1, name="x", ground_at=[True, 0]), "ground_at:"),
                    (dict(size=1, q=.1, name="x"), "size: 1 is not one of"),
                    (dict(q=.1, name="x"), "q: 0.1 is not a height step"),
                    (dict(name="hm_7_0_-9_0090.png"), "name, ter_name:"),
                    (dict(name="hm_7_0_-9_" + "1" * 20 + ".png"), "name, ter_name:"),
                    (dict(aid=2 ** 53), "aid:"), (dict(hm_zoom=10.0), "hm_zoom:"),
                    (dict(q=math.nan), "q:"), (dict(provisional=1), "provisional:"),
                    (dict(name="\ud800"), "name:"), (dict(ground_at=(0, 0)), "ground_at:")]:
                with self.subTest(changes=changes), self.assertRaises(jobworker.Refused) as err:
                    jobworker.build({**self.args, **changes}, self.session)
                self.assertTrue(str(err.exception).startswith(prefix), err.exception)
            build.assert_not_called()
        self.assertEqual(self.session["places"], {})

    def test_failed_build_keeps_the_exact_place(self):
        with mock.patch.object(blockworker, "build", side_effect=OSError("full")) as build:
            with self.assertRaises(OSError):
                jobworker.build(self.args, self.session)
            self.assertEqual(self.session["places"], {7: (-0., self.args["lon"])})
            self.assertEqual(math.copysign(1, build.call_args.args[1]), -1)
            point = build.call_args.kwargs["ground_at"]
            self.assertIsInstance(point, tuple)
            self.assertIs(type(point[0]), float)
            self.assertEqual(math.copysign(1, point[1]), -1)
            with self.assertRaisesRegex(jobworker.Refused, "aid: 7 is another place"):
                jobworker.build(dict(self.args, lon=36.9), self.session)
            build.assert_called_once()

    def test_bad_keys_and_stale_extension(self):
        with self.assertRaisesRegex(jobworker.Refused, "missing or unknown fields: lat, lon, x"):
            jobworker.survey(dict(x=1, size=1), self.session)
        with mock.patch.object(fast._ef, "JOB_REQUEST_ABI", 0):
            with self.assertRaisesRegex(fast.NativeMissing, "JOB_REQUEST_ABI"):
                jobworker.build(self.args, self.session)
        self.assertFalse(self.session["places"])
