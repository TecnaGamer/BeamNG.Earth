"""The installer and the launcher without the native module (an antivirus removed it, an older glibc): one plain
message with the loader's reason, exit code 1, no traceback."""
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# (None in sys.modules: `import earthfast` raises ImportError, as for a missing file)
BLOCKED = ("import runpy, sys; sys.modules['earthfast'] = None; script = sys.argv.pop(1); "
           "sys.path.insert(0, sys.argv.pop(1)); runpy.run_path(script, run_name='__main__')")


class NativeMissingTest(unittest.TestCase):
    def check(self, script, *args, folder=True):
        with tempfile.TemporaryDirectory() as home:
            user = os.path.join(home, "user")
            old = os.path.join(user, "mods", "unpacked", "beamng_earth", "old.txt")
            os.makedirs(os.path.dirname(old))
            with open(old, "w", encoding="utf-8") as f:
                f.write("old mod")
            env = {k: v for k, v in os.environ.items() if not k.startswith(("BNE_", "BNGE_", "BNGEARTH_"))}
            env.update(HOME=home, USERPROFILE=home, LOCALAPPDATA=os.path.join(home, "local"), CI="1",
                       PYTHONDONTWRITEBYTECODE="1")
            # (no window: on a desktop the launcher shows its message with kdialog / zenity and waits for a click)
            if os.name != "nt":
                env["PATH"] = os.path.join(home, "no-programs")
            for k in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR"):
                env.pop(k, None)
            r = subprocess.run([sys.executable, "-B", "-c", BLOCKED, os.path.join(ROOT, script), ROOT,
                                *(["--user-dir", user] if folder else []), *args], env=env, cwd=home, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
            out = r.stdout
            log = os.path.join(home, ".cache", "beamng-earth", "logs", "launcher.log")
            if os.path.isfile(log):     # (the launcher's output without a terminal)
                with open(log, encoding="utf-8") as f:
                    out += f.read()
            self.assertEqual(r.returncode, 1, out)
            self.assertNotIn("Traceback", out)
            flat = " ".join(out.split())        # (the launcher wraps its message)
            for part in ("could not be loaded", "None in sys.modules", "reinstall the release"):
                self.assertIn(part, flat)
            with open(old, encoding="utf-8") as f:
                self.assertEqual(f.read(), "old mod")

    def test_installer(self):
        self.check("install.py", "--no-venv", "--yes")

    def test_installer_looking_for_the_folder(self):
        self.check("install.py", "--no-venv", "--yes", folder=False)

    def test_launcher(self):
        self.check("launcher.py", "--no-game", "--no-terminal", "--no-update-check")


if __name__ == "__main__":
    unittest.main()
