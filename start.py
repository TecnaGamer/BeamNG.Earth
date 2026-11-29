#!/usr/bin/env python3
"""Compatibility entry point for the BeamNG.Earth launcher.

    python start.py                 start the world server and BeamNG.drive
    python start.py --no-game        start only the world server
    python start.py --keep-mod       leave the installed mod copy as it is
    python start.py -- --verbose    pass options to server/earthd.py

The app launcher owns game detection, server restarts, logging and the coloured
console UI. Keep this file as a small alias so older shortcuts keep working.
"""

import importlib
import os
import subprocess
import sys


ROOT = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(ROOT, "app")
if APP not in sys.path:
    sys.path.insert(0, APP)


def main():
    # Options accepted by the previous start.py. Mod updates are already the
    # launcher's default, and it installs without prompting; consume these
    # aliases while preserving server options after `--` verbatim.
    args = []
    server_args = False
    for arg in sys.argv[1:]:
        if not server_args and arg == "--":
            server_args = True
            args.append(arg)
        elif not server_args and arg in ("--update-mod", "--yes", "-y"):
            continue
        else:
            args.append(arg)

    # Preserve start.py's managed environment. Starting the launcher with the
    # system Python can make server-only packages (notably truststore) appear
    # missing even though install.py put them in .venv.
    install = importlib.import_module("install")
    py = install.venv_python()
    if not os.path.isfile(py):
        install.fail("the server's Python environment (.venv) is missing. Run the installer first: python install.py")
    try:
        with open(install.REQ_STAMP, encoding="utf-8") as stamp_file:
            stamped = stamp_file.read().strip()
    except OSError:
        stamped = None
    if stamped != install.requirements_hash():
        install.say("Python packages: checking the server's packages ...")
        install.setup_venv(dry_run=False)

    cmd = [py, os.path.join(APP, "launcher.py"), *args]
    return subprocess.call(cmd, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())
