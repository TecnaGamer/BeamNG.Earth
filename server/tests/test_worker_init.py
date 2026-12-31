"""Startup policy for the native host's offline job worker."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast  # noqa: E402
import jobworker  # noqa: E402


class WorkerInitTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        out = root / "temp" / "beamngEarth" / "Session_1"
        out.mkdir(parents=True)
        self.a = dict(v=1, app="test", host_pid=42, user_dir=str(root), cache_dir=str(root / "cache"),
                      out_dir=str(out), offline=True, roads=True, grading=False, road_widths=False,
                      surface=True, sea=False, gas_stations=False, regional_poles="off", bridge_profile="legacy",
                      log_level=0, blockcache_mb=0, run=None)

    def test_field_order_and_exact_types(self):
        with mock.patch("os.path.islink") as link:
            with self.assertRaisesRegex(jobworker.Refused, "^host_pid: True"):
                jobworker.check_init(dict(self.a, host_pid=True, log_level=51, run=[]))
            with self.assertRaisesRegex(jobworker.Refused, "^BNGE_PLAN_RUN: "):
                jobworker.check_init(dict(self.a, run={**dict.fromkeys(jobworker.RUN), "BNGE_PLAN_RUN": ".."}))
            link.assert_not_called()

    def test_output_link_short_circuits_directory_lookup(self):
        with mock.patch("os.path.islink", return_value=True), mock.patch("os.path.isdir") as directory:
            with self.assertRaisesRegex(jobworker.Refused, "^out_dir"):
                jobworker.check_init(dict(self.a, offline=False))
            directory.assert_not_called()

    def test_pages_use_cache_and_decimal_names(self):
        run = dict.fromkeys(reversed(jobworker.RUN))
        pages = Path(self.a["cache_dir"]) / "pagesdata" / "session"
        run["BNGE_PAGES_SESSION"] = str(pages / "١_２")
        a = jobworker.check_init(dict(self.a, run=run))
        self.assertEqual(tuple(a["run"]), tuple(jobworker.RUN))
        for name in ("1_2_3", "1²_3", "1_", "_1"):
            run["BNGE_PAGES_SESSION"] = str(pages / name)
            with self.assertRaisesRegex(jobworker.Refused, "^run: BNGE_PAGES_SESSION"):
                jobworker.check_init(dict(self.a, run=run))

    def test_inherited_environment_and_unsets(self):
        run = {**dict.fromkeys(jobworker.RUN), "BNGE_DEC_NS": "new"}
        a = jobworker.check_init(dict(self.a, run=run))
        env = dict(OMP_NUM_THREADS="7", BNGE_DEC_NS="old", BNGE_NET_SHARED="shared", BNGE_PLAN_RUN="old",
                   BNE_FIRST_FANOUT="on", BNGE_MT_START_LIST="stale")
        with mock.patch.object(os, "environ", env):
            jobworker._early_environment(a)
        self.assertEqual(env["OMP_NUM_THREADS"], "7")
        self.assertEqual(env["BNGE_NET_SHARED"], "shared")
        self.assertEqual(env["BNGE_DEC_NS"], "new")
        self.assertEqual(env["BNGE_GPU_OWNER"], "42")
        for key in ("BNGE_PLAN_RUN", "BNGE_MT_START_LIST", "BNE_STAGE_SHARE"):
            self.assertNotIn(key, env)

    def test_unexpected_setting_fails_before_any_write(self):
        edits = [("set", "OMP_NUM_THREADS", "1"), ("set", "UNRELATED", "unexpected")]
        env = {}
        with mock.patch.object(fast._ef, "worker_environment", return_value=edits), mock.patch.object(os, "environ", env):
            with self.assertRaisesRegex(RuntimeError, "unexpected environment setting"):
                jobworker._early_environment(self.a)
        self.assertEqual(env, {})

    def test_old_module_fails_before_filesystem_checks(self):
        with mock.patch.object(fast._ef, "WORKER_INIT_ABI", 0), self.assertRaises(fast.NativeMissing):
            jobworker.check_init(self.a)
