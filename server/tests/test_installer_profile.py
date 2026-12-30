"""Installer profile changes must preserve unrelated values, bytes and write ordering."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "server"), str(ROOT / "tools" / "portcheck")]
import apppaths  # noqa: E402
import fast  # noqa: E402
import install  # noqa: E402
import pcommon  # noqa: E402


class InstallerProfileTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = self.home / "mods" / "db.json"
        self.settings = self.home / "settings" / "settings.json"
        self.db.parent.mkdir()
        self.settings.parent.mkdir()

    def test_exact_activation_bytes(self):
        entry = {"active": False, "label": "Süd 🌎"}
        data = {"mods": {install.MOD_NAME: entry, "other": {"active": False}}, "scale": 1e-7}
        self.db.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertTrue(install.ensure_mod_active(self.home))
        entry["active"] = True
        expected = json.dumps(data, indent=2).replace("\n", os.linesep).encode()
        self.assertEqual(self.db.read_bytes(), expected)
        self.assertFalse(install.ensure_mod_active(self.home))

    def test_numeric_flags_do_not_count_as_booleans(self):
        self.db.write_bytes(b'{"mods":{"beamng_earth":{"active":0}}}')
        self.settings.write_bytes(b'{"disableModsAfterUpdate":1}')
        with patch.object(os, "replace") as publish:
            self.assertFalse(install.ensure_mod_active(self.home))
            self.assertFalse(install.ensure_mods_not_disabled(self.home))
            publish.assert_not_called()

    def test_failed_publication(self):
        self.db.write_bytes(b'{"mods":{"beamng_earth":{"active":false}}}')
        self.settings.write_bytes(b'{"disableModsAfterUpdate":true}')
        with patch.object(os, "replace", side_effect=PermissionError):
            self.assertFalse(install.ensure_mods_not_disabled(self.home))
            self.assertFalse(Path(str(self.settings) + ".bnge-tmp").exists())
            with self.assertRaises(PermissionError):
                install.ensure_mod_active(self.home)
        self.assertEqual(self.settings.read_bytes(), b'{"disableModsAfterUpdate":true}')
        self.assertEqual(self.db.read_bytes(), b'{"mods":{"beamng_earth":{"active":false}}}')

    def test_cache_guard_refuses_unreadable_profile_abi(self):
        with patch.object(apppaths, "data_dir", return_value=str(self.home)):
            apppaths.save_app_settings(cacheDir=str(self.home / "custom"))
            with patch.object(fast._ef, "PROFILE_PREFS_ABI", 0):
                with self.assertRaisesRegex(SystemExit, "PROFILE_PREFS_ABI"):
                    pcommon.check_cache(str(self.home / "custom"))
