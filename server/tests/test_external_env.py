"""Real launch boundaries for desktop and audio programs. No program is started."""
import os
import sys
import unittest
from unittest.mock import patch

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "server")]

import apppaths  # noqa: E402
import bmplaunch  # noqa: E402
import childenv  # noqa: E402
import fast  # noqa: E402
import launcher  # noqa: E402
import liveaudio  # noqa: E402
import updates  # noqa: E402


class ExternalEnvTest(unittest.TestCase):
    def test_desktop_callers_preserve_an_empty_original_and_value_order(self):
        env = {"APPDIR": "/bundle", "LD_LIBRARY_PATH": "/app/lib", "HOME": "/home/雪",
               "LD_LIBRARY_PATH_ORIG": "", "OWD": "/old", "AppDir": "keep"}
        expected = [("LD_LIBRARY_PATH", ""), ("HOME", "/home/雪"), ("AppDir", "keep")]
        with patch.object(os, "environ", env), patch.object(launcher, "FROZEN", True), \
                patch.object(sys, "frozen", True, create=True):
            for call in (bmplaunch.child_env, apppaths._env, launcher.clean_env):
                self.assertEqual(list(call().items()), expected)
        self.assertEqual(env["LD_LIBRARY_PATH"], "/app/lib")
        self.assertEqual(bmplaunch.child_env(env, False)["LD_LIBRARY_PATH"], "/app/lib")

    def test_the_plain_copy_has_the_same_rules(self):
        """launcher.plain_clean_env (used where the native module may be missing) against the native clean_env."""
        base = {"APPDIR": "/b", "APPIMAGE": "/b.AppImage", "ARGV0": "x", "OWD": "/old", "HOME": "/home/雪", "AppDir": "keep"}
        for extra in ({}, {"LD_LIBRARY_PATH": "/app/lib"}, {"LD_LIBRARY_PATH_ORIG": "/saved"},
                      {"LD_LIBRARY_PATH": "/app/lib", "LD_LIBRARY_PATH_ORIG": ""},
                      {"LD_LIBRARY_PATH": "/app/lib", "LD_LIBRARY_PATH_ORIG": "/saved"}):
            for frozen in (True, False):
                with self.subTest(extra=extra, frozen=frozen), patch.object(os, "environ", dict(base, **extra)), \
                        patch.object(launcher, "FROZEN", frozen):
                    self.assertEqual(launcher.plain_clean_env(), launcher.clean_env())

    def test_audio_consumes_saved_path_only_on_packaged_unix(self):
        env = {"LD_LIBRARY_PATH_ORIG": "", "LD_LIBRARY_PATH": "/app/lib",
               "bnge_dem_ledger_key": "dummy", "Ö": "\udc80"}
        with patch.object(os, "name", "posix"):
            self.assertEqual(liveaudio.child_env(env, True), {"Ö": "\udc80"})
        with patch.object(os, "name", "nt"):
            got = liveaudio.child_env(env, True)
        self.assertNotIn("bnge_dem_ledger_key", got)
        self.assertEqual(got["LD_LIBRARY_PATH"], "/app/lib")
        self.assertEqual(got["LD_LIBRARY_PATH_ORIG"], "")

    def test_browser_removes_loader_and_worker_names(self):
        env = dict.fromkeys(("APPIMAGE", "APPDIR", "ARGV0", "LD_LIBRARY_PATH", "PYTHONPATH",
                             "PYTHONHOME", "LD_PRELOAD", "BnGe_DeM_LeDgEr_KeY"), "remove")
        env.update(OWD="/home", LD_LIBRARY_PATH_ORIG="/saved")
        seen = []
        with patch.object(os, "environ", env), patch.object(sys, "platform", "linux"):
            self.assertTrue(updates.open_page(updates.PAGE_URL, lambda cmd, **kw: seen.append(kw["env"])))
        self.assertEqual(seen, [{"OWD": "/home", "LD_LIBRARY_PATH_ORIG": "/saved"}])

    def test_missing_interface_cannot_pass_raw_environment_to_dialog(self):
        apppaths.launcher_kernel.cache_clear()
        self.addCleanup(apppaths.launcher_kernel.cache_clear)
        with patch.object(fast._ef, "EXTERNAL_ENV_ABI", 0):
            for call in (apppaths._env, lambda: childenv.external({}, "audio")):
                with self.assertRaises(fast.NativeMissing):
                    call()
