"""Source supervisor policy, with a synthetic child and no game or network."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "server")]

import cliffsettings  # noqa: E402
import cliffstock  # noqa: E402
import cpupin  # noqa: E402
import experimental  # noqa: E402
import launcher  # noqa: E402
import srvrestart  # noqa: E402
import start  # noqa: E402


class SourceSupervisor(unittest.TestCase):
    def test_supported_flags_and_forwarded_options(self):
        self.assertFalse(start.has_flag("--trees_1 --trees-2 --treesβ", "--trees"))
        self.assertTrue(start.has_flag("--trees-old --trees=on", "--trees"))
        forwarded = ["--", "--cache-dir=--offline", "--user-dir=other"]
        help_text = "--trees-old --sea --telemetry"
        with mock.patch.object(launcher, "server_profile", wraps=launcher.server_profile) as parse:
            cmd, profile, extra, skipped, refused = start.server_command("py", "base", forwarded, help_text, True)
        self.assertEqual(parse.call_count, 2)
        self.assertIsNone(refused)
        self.assertEqual(extra, forwarded[1:])
        self.assertEqual(cmd[4:], ["--sea", "on", *extra, "--telemetry", "on"])
        self.assertEqual(profile, str(ROOT / "other"))
        self.assertIn("--trees", skipped)
        self.assertNotIn("--sea", skipped)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertNotIn("BNGEARTH_PREP_OFFLINE", start.install_env({}, extra))

    def test_snapshot_and_publication_failures_clear_inherited_values(self):
        inherited = {name: "old" for name in (srvrestart.ENV, srvrestart.START_ENV, srvrestart.TIMES_ENV)}
        inherited[cliffsettings.CHOICES_ENV] = "old"
        with mock.patch.object(experimental, "read_settings", return_value={"groundGrid": "2"}) as read, \
                mock.patch.object(cpupin, "snapshot_text", side_effect=OSError), \
                mock.patch.object(srvrestart, "supervisor_env", side_effect=ValueError), \
                mock.patch.object(cliffsettings, "frozen_env", side_effect=ValueError):
            env, _ = start.server_env("user", inherited)
        read.assert_called_once_with("user")
        self.assertEqual(env[cpupin.SNAPSHOT_ENV], "{}")
        self.assertEqual(env[cliffsettings.CHOICES_ENV], "{}")
        self.assertNotIn(srvrestart.GROUND_ENV, env)
        for key in (srvrestart.ENV, srvrestart.START_ENV, srvrestart.TIMES_ENV):
            self.assertNotIn(key, env)
            self.assertEqual(inherited[key], "old")

    def test_hybrid_traffic_prepared_only_when_saved_on(self):
        """PR #2335: nothing imported while it is off; on, a Python without numpy leaves the earlier shapes alone."""
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder, "settings", "beamngEarth.json")
            saved.parent.mkdir()
            for text in (None, "{}", '{"ghostTraffic": false}', '{"ghostTraffic": tr'):
                if text is not None:
                    saved.write_text(text, encoding="utf-8")
                with self.subTest(text), mock.patch.dict(sys.modules, {"ambientstock": None, "cdae": None}), \
                        mock.patch.object(start.install, "say") as say:
                    start.prepare_traffic(folder, folder)
                    say.assert_not_called()
            saved.write_text('{"ghostTraffic": true}', encoding="utf-8")
            marker = Path(folder, "temp/beamngEarth/shapes/ambient_stock/fleet.json")
            marker.parent.mkdir(parents=True)
            marker.write_bytes(b"{}")
            loaded = {k: v for k, v in sys.modules.items() if k != "cdae" and k.split(".")[0] != "numpy"}
            with mock.patch.dict(sys.modules, {**loaded, "numpy": None}, clear=True), \
                    mock.patch.object(start.install, "say") as say:
                start.prepare_traffic(folder, folder)
            say.assert_called_once()
            self.assertEqual(marker.read_bytes(), b"{}")
            stock = mock.Mock()
            with mock.patch.dict(sys.modules, {"ambientstock": stock}):
                start.prepare_traffic(folder, folder)
            stock.prepare.assert_called_once_with(launcher.game_install_dir, folder, start.install.say)

    def test_interrupt_is_not_a_settings_error(self):
        with mock.patch.object(experimental, "read_settings", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                start.server_env("user", {})

    def test_preparation_failure_prevents_child_and_preserves_first_env(self):
        initial = {"BNE_CLIFFS": "True", "BNGEARTH_PREP_OFFLINE": "inherited"}
        run = mock.Mock()
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(launcher, "pick_cache_dir", return_value=folder), \
                mock.patch.object(cliffstock, "prepare_enabled", side_effect=ValueError("fixture")) as prep:
            with self.assertRaisesRegex(ValueError, "fixture"):
                start.run_restarting(["py", "server", "--user-dir", folder, "--offline"], folder, {},
                                     run=run, first_env=(initial, []))
            self.assertEqual(prep.call_args.kwargs["env"]["BNGEARTH_PREP_OFFLINE"], "1")
        run.assert_not_called()
        self.assertEqual(initial, {"BNE_CLIFFS": "True", "BNGEARTH_PREP_OFFLINE": "inherited"})
