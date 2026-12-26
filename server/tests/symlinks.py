"""Whether this machine lets a test make a symbolic link, probed once: Windows refuses one without Developer Mode or
the right (WinError 1314), whatever hasattr(os, "symlink") says. A test that needs a link skips at once there, saying
why (the user's decision, #427: "symlink tests: skip")."""
import os
import shutil
import tempfile
import unittest


def _probe():
    d = tempfile.mkdtemp()
    try:
        os.symlink(d, os.path.join(d, "link"), target_is_directory=True)
        return True
    except (OSError, NotImplementedError, AttributeError):
        return False
    finally:
        shutil.rmtree(d, ignore_errors=True)


CAN = _probe()
needed = unittest.skipUnless(CAN, "needs symbolic links, which this machine refuses (no Developer Mode or right, #427)")
