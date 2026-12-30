"""Exercise the native installation reads without changing game or Steam settings."""
import os
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import gameinstall
import launcher


class InstallationRegistryTest(unittest.TestCase):
    def test_missing_key(self):
        self.assertEqual(gameinstall.read_registry_values("Software\\" + uuid.uuid4().hex), [])

    @unittest.skipIf(os.name == "nt", "no Windows registry on this platform")
    def test_absent_registry(self):
        self.assertIsNone(gameinstall.read_steam_path())
        self.assertEqual(launcher.windows_steam(), (None, None))

    @unittest.skipUnless(os.name == "nt", "requires Windows")
    def test_enumerate_like_winreg(self):
        import winreg
        path = "Software\\BeamNG-Earth-Test-" + uuid.uuid4().hex
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
            self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, path)
            values = [
                ("rootpath", winreg.REG_SZ, r"D:\Games\雪 🎮"),
                ("", winreg.REG_SZ, ""),
                ("raw", winreg.REG_EXPAND_SZ, r"%USERPROFILE%\Game"),
                ("names", winreg.REG_MULTI_SZ, ["a", "b"]),
                ("empty", winreg.REG_MULTI_SZ, []),
                ("number", winreg.REG_DWORD, 2**32 - 1),
                ("large", winreg.REG_QWORD, 2**63 + 3),
                ("bytes", winreg.REG_BINARY, bytes(range(256)) * 5),
                ("n" * 340, winreg.REG_SZ, "🎮" * 800),
            ]
            for name, kind, value in values:
                winreg.SetValueEx(key, name, 0, kind, value)
            expected = [winreg.EnumValue(key, i)[:2] for i in range(len(values))]
        self.assertEqual(gameinstall.read_registry_values(path), expected)
