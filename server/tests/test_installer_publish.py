"""Update consent, publication order and safe refusal of a stale native installer."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "server")]
import fast  # noqa: E402
import install  # noqa: E402


class PublicationTest(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.user = Path(home.name) / "profile"
        self.source = Path(home.name) / "src"
        self.source.mkdir()
        self.dest = self.user / "mods" / "unpacked" / install.MOD_NAME
        self.dest.mkdir(parents=True)
        (self.dest / "old").write_bytes(b"old")
        (self.source / "new").write_bytes(b"new")
        for mock in (patch.object(install, "MOD_SRC", str(self.source)),
                     patch.object(install.modtextures, "plan", return_value={}),
                     patch.object(install, "say")):
            mock.start()
            self.addCleanup(mock.stop)

    def test_dry_run_still_asks_before_replacement(self):
        with patch.object(install, "ask", return_value=False) as prompt:
            self.assertEqual(install.install_mod(self.user, False, True), "kept")
            prompt.assert_called_once()
            prompt.return_value = True
            self.assertIsNone(install.install_mod(self.user, False, True))
        self.assertEqual((self.dest / "old").read_bytes(), b"old")
        self.assertFalse((self.dest / "new").exists())

    def test_copy_exclusions_and_retained_texture(self):
        texture = self.dest / "art" / "base.dds"
        texture.parent.mkdir()
        texture.write_bytes(b"old texture")
        os.utime(texture, (1600000000, 1600000000))
        for name in ("skip.pyc", ".DS_Store", "__pycache__/ignore"):
            file = self.source / name
            file.parent.mkdir(exist_ok=True)
            file.write_bytes(b"ignored")
        with patch.object(install.modtextures, "reusable", return_value={"art/base.dds"}), \
                patch.object(install.modtextures, "build", return_value=(0, 1, 0.0)):
            self.assertEqual(install.install_mod(self.user, True, False, quiet=True), "updated")
        self.assertEqual(texture.stat().st_mtime, 1600000000)
        self.assertEqual(texture.read_bytes(), b"old texture")
        self.assertEqual({p.name for p in self.dest.iterdir()}, {"new", "art"})

    def test_the_texture_plan_runs_outside_the_kernel(self):
        """The plan may download the cliff sources (clifftextures.source_overrides): no native frame waits for it."""
        native, steps, inside = fast._ef, [], []

        def tracked(name):
            call = getattr(native, name)

            def run(*args):
                steps.append(name)
                inside.append(name)
                try:
                    return call(*args)
                finally:
                    inside.pop()
            return patch.object(native, name, run)

        def plan(env):
            steps.append(("plan", list(inside), env))
            return {}
        with tracked("install_begin"), tracked("install_apply"), \
                patch.object(install.modtextures, "plan", side_effect=plan) as asked:
            self.assertIsNone(install.install_mod(self.user, True, True, env={"A": "1"}))
            self.assertEqual(steps, ["install_begin", ("plan", [], {"A": "1", "BNGE_USER_DIR": self.user}),
                                     "install_apply"])
            steps.clear()
            asked.side_effect = install.modtextures.TexturesError("no source")
            with patch.object(install, "fail", side_effect=SystemExit) as fail, self.assertRaises(SystemExit):
                install.install_mod(self.user, True, False)
            fail.assert_called_once_with("the mod's textures cannot be made: no source")
            self.assertEqual(steps, ["install_begin"])
        self.assertEqual((self.dest / "old").read_bytes(), b"old")

    def test_version_gates_precede_writes(self):
        db = self.user / "mods" / "db.json"
        original = b'{"mods":{"beamng_earth":{"active":false}}}'
        db.write_bytes(original)
        for marker in ("INSTALL_FLOW_ABI", "PROFILE_ENABLE_ABI"):
            with self.subTest(marker=marker), patch.object(fast._ef, marker, 0):
                with self.assertRaisesRegex(fast.NativeMissing, marker):
                    install.install_mod(self.user, True, False, quiet=True)
                self.assertEqual(db.read_bytes(), original)
                self.assertEqual((self.dest / "old").read_bytes(), b"old")
        for marker in ("RELOAD_FILES_ABI", "RELOAD_PIPE_ABI"):
            with self.subTest(marker=marker), patch.object(fast._ef, marker, 0):
                with self.assertRaisesRegex(fast.NativeMissing, marker):
                    install.reload_running_game(self.user)
                self.assertFalse(any(Path(p).exists() for p in
                                     (self.user / rel for rel in install.RELOADED_FILES)))


if __name__ == "__main__":
    unittest.main()
