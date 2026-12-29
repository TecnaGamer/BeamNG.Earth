"""install.py, modtextures.py and cliffstock.py on their kernels (PR #2122): the mod's hash, the user folders, a
destination the encoder cannot name, and a module without the stock interface."""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "server")]
import cliffstock  # noqa: E402
import fast  # noqa: E402
import install  # noqa: E402
import modtextures  # noqa: E402


class InstallerKernelsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def put(self, name, data=b""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_tree_hash(self):
        """A folder's files first, then its folders, both sorted by name: the hash earlier versions recorded."""
        files = ["B.lua", "a.lua", "z\u00e9.png", "a/x", "a/b/y", "a-b/w", "ab/v"]
        for name in files:
            self.put(name, name.encode() * 40000)       # (more than one read each)
        self.put(install.GENERATED[0], b"generated")
        self.put("made/one.dds", b"made")
        want = hashlib.sha256()
        for name in ["B.lua", "a.lua", "z\u00e9.png", "a/x", "a/b/y", "a-b/w", "ab/v"]:
            want.update(name.encode())
            want.update(hashlib.sha256(name.encode() * 40000).digest())
        for path in (str(self.root), self.root):
            for skip in ({"made/one.dds"}, ("made/one.dds",), {"made/one.dds": 1}.keys()):
                self.assertEqual(install.tree_hash(path, skip), want.hexdigest())
        self.assertNotEqual(install.tree_hash(str(self.root)), want.hexdigest())

    @unittest.skipIf(os.name == "nt", "Linux user folders")
    def test_folders_and_versions(self):
        home = str(self.root)
        lib = self.root / "library"
        local = lib / "steamapps/compatdata" / install.STEAM_APP_ID / "pfx/drive_c/users/steamuser/AppData/Local"
        for name in ("0.9", "0.31", "0.30", "old"):
            (local / "BeamNG.drive" / name).mkdir(parents=True)
        native = install.native_user_dirs
        with mock.patch.object(install, "homes", return_value=[home]), \
                mock.patch.object(install, "_steam_roots", return_value=[str(lib)]):
            want = [str(local / "BeamNG.drive" / v) for v in ("0.9", "0.31", "0.30")]
            self.assertEqual(install.candidate_user_dirs(), want)
            os.makedirs(native()[1])
            self.assertEqual(install.candidate_user_dirs(), [native()[1], *want])
            log = Path(want[2]) / "beamng.log"
            log.write_bytes(b"")
            self.assertEqual(install.candidate_user_dirs()[0], want[2], "the folder the game ran from")
            self.assertFalse(install.flatpak_steam())
            (self.root / ".var/app/com.valvesoftware.Steam/.local/share/Steam").mkdir(parents=True)
            self.assertTrue(install.flatpak_steam())

    @unittest.skipUnless(sys.platform == "linux", "file names that are not UTF-8")
    def test_a_folder_the_encoder_cannot_name(self):
        """Refused before anything is encoded; the DDS never goes to a folder of nearly that name."""
        mod = os.path.join(str(self.root), os.fsdecode(b"mod\xff"))
        os.mkdir(mod)
        todo = {"art/a.dds": dict(path="source.png", key="k", format="BC4", role="data")}
        encode = mock.Mock(return_value=[""])
        with mock.patch.object(modtextures, "native", return_value=mock.Mock(texture_dds_files=encode)):
            with self.assertRaisesRegex(OSError, "not a Unicode path"):
                modtextures.build(mod, todo)
        encode.assert_not_called()
        self.assertEqual(os.listdir(self.root), [os.path.basename(mod)])

    def test_a_module_without_the_stock_interface(self):
        """Decoration only: a line, not the end of the start."""
        lines = []
        with mock.patch.object(fast._ef, "STOCK_ASSETS_ABI", 0):
            self.assertIsNone(cliffstock.prepare(self.root, self.root, enabled=True, diagnostic=lines.append))
        self.assertEqual(len(lines), 1)
        self.assertIn("contact decoration unavailable", lines[0])
        self.assertIn("STOCK_ASSETS_ABI", lines[0])


if __name__ == "__main__":
    unittest.main()
