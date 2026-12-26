"""Every data file the server ships in git goes into the frozen app (tools/build_app.py --add-data): 1.8.0's exe left
out server/data/billboards.npz (a "billboards.npz is missing" warning per worker, no mapped billboards)."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools import build_app

NOT_DATA = {"server/README.md", "server/requirements.txt", "server/earthfast.abi3.so", "server/earthfast.pyd",
            # (the message protocol's table: read by test_protocol_agreement only, nothing at run time; the Rust host
            # takes it in at build time: Rust port phase 0c, 2026-11-16)
            "server/protocol_table.json"}


class AppDataTest(unittest.TestCase):
    # (git's list of the tracked files: a machine without the git command line, as the agents' Windows host by the
    # user's decision, cannot run it, #428)
    @unittest.skipUnless(shutil.which("git"), "needs the git command line for the tracked files (none on this machine)")
    def test_every_tracked_server_data_file_is_bundled(self):
        # (git by the path `which` found: on Windows "git" alone does not find a git.cmd, as cafe's shim is: WinError 2)
        files = subprocess.run([shutil.which("git"), "ls-files", "server"], cwd=ROOT, capture_output=True, text=True,
                               check=True).stdout.split()
        # (server/evals: the junction evals, run by hand from a checkout, never shipped with the app, #836)
        data = [f for f in files if not f.endswith(".py") and not f.startswith(("server/tests/", "server/evals/"))
                and "/__" not in f and f not in NOT_DATA]
        self.assertTrue(data)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_app.subprocess, "run") as run:
            build_app.pyinstaller(tmp, "icon.ico", onefile=True, ver="0.0.0")
        command = run.call_args.args[0]
        sources = [os.path.realpath(command[i + 1].split(build_app.SEP, 1)[0])
                   for i, a in enumerate(command[:-1]) if a == "--add-data"]
        for f in data:
            p = os.path.realpath(ROOT / f)
            covered = any(p == s or p.startswith(s + os.sep) for s in sources)
            self.assertTrue(covered, f"{f} is not in tools/build_app.py's --add-data list")


if __name__ == "__main__":
    unittest.main()
