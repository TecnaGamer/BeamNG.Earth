"""staging: atomic writes into the game's user folder stage their temporary file outside it."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import staging  # noqa: E402


class StagingTest(unittest.TestCase):
    def test_outside_the_user_folder_same_disk(self):
        with tempfile.TemporaryDirectory() as root:
            user = os.path.join(root, "BeamNG.drive", "current")
            target = os.path.join(user, "temp", "beamngEarth", "s1", "far_1_2.cdae")
            os.makedirs(os.path.dirname(target))
            tmp = staging.tmp_for(target)
            self.assertEqual(os.path.dirname(tmp), os.path.join(root, "BeamNG.drive", staging.STAGING))
            self.assertFalse(tmp.startswith(user))
            with open(tmp, "wb") as f:
                f.write(b"x")
            os.replace(tmp, target)
            self.assertTrue(os.path.exists(target))
            self.assertNotEqual(staging.tmp_for(target), staging.tmp_for(target))   # one per write

    def test_session_folder_deleted_mid_run(self):
        """GitHub #27: the session folder was gone (temp cleared) and every terrain write after it failed."""
        with tempfile.TemporaryDirectory() as root:
            session = os.path.join(root, "BeamNG.drive", "current", "temp", "beamngEarth", "s1")
            target = os.path.join(session, "hm_11_0_0.png")
            os.makedirs(session)
            tmp = staging.tmp_for(target)
            with open(tmp, "wb") as f:
                f.write(b"x")
            os.rmdir(session)
            with self.assertLogs("earthd.staging", "WARNING"):
                staging.replace(tmp, target)
            with open(target, "rb") as f:
                self.assertEqual(f.read(), b"x")
            with self.assertRaises(FileNotFoundError):     # a missing temporary file is still an error
                staging.replace(tmp, target)

    def test_elsewhere_beside_the_file(self):
        self.assertEqual(staging.tmp_for("/home/x/.cache/beamng-earth/dem/1/2.webp"),
                         "/home/x/.cache/beamng-earth/dem/1/2.webp.tmp")

    def test_old_leftovers_swept(self):
        with tempfile.TemporaryDirectory() as root:
            d = os.path.join(root, "BeamNG.drive", staging.STAGING)
            os.makedirs(d)
            old, new = os.path.join(d, "a.tmp"), os.path.join(d, "b.tmp")
            for p in (old, new):
                open(p, "w").close()
            t = time.time() - staging.SWEEP_AGE_S - 10
            os.utime(old, (t, t))
            staging.tmp_for(os.path.join(root, "BeamNG.drive", "current", "temp", "x", "y.json"))
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(new))

    def test_cache_file_held_elsewhere(self):
        # Windows: a file open or mapped in another process cannot be replaced (PermissionError, GitHub #67)
        real, calls = os.replace, []

        def held(n):
            def fake(a, b):
                calls.append(a)
                if len(calls) <= n:
                    raise PermissionError(13, "Access is denied")
                real(a, b)
            return fake
        old_waits = staging.REPLACE_WAITS
        staging.REPLACE_WAITS = (0.0,) * len(old_waits)
        try:
            with tempfile.TemporaryDirectory() as d:
                path, tmp = os.path.join(d, "t.webp"), os.path.join(d, "t.webp.1.tmp")
                Path(tmp).write_bytes(b"new")
                staging.os.replace = held(2)                # freed after two tries: ours goes in
                self.assertTrue(staging.replace_cached(tmp, path))
                self.assertEqual(Path(path).read_bytes(), b"new")
                Path(tmp).write_bytes(b"newer")
                calls.clear()
                staging.os.replace = held(99)               # held throughout: the copy there is kept
                self.assertFalse(staging.replace_cached(tmp, path))
                self.assertEqual(Path(path).read_bytes(), b"new")
                self.assertFalse(os.path.exists(tmp))
                self.assertEqual(len(calls), len(staging.REPLACE_WAITS) + 1)
                os.remove(path)
                Path(tmp).write_bytes(b"x")
                with self.assertRaises(PermissionError):    # nothing there to keep: the error stands
                    staging.replace_cached(tmp, path)
        finally:
            staging.os.replace = real
            staging.REPLACE_WAITS = old_waits

    def test_loop_rename_runs_on_io_thread_before_return(self):
        import asyncio
        import threading
        from unittest import mock

        threads = []
        rename = os.replace

        def record(src, dst):
            threads.append(threading.get_ident())
            rename(src, dst)

        async def run(dst):
            tmp = staging.tmp_for(dst)
            Path(tmp).write_bytes(b"complete")
            with mock.patch.object(os, "replace", record):
                staging.replace(tmp, dst)
            self.assertEqual(Path(dst).read_bytes(), b"complete")
            self.assertEqual(len(threads), 1)
            self.assertNotEqual(threads[0], threading.get_ident())

        with tempfile.TemporaryDirectory() as root:
            asyncio.run(run(os.path.join(root, "tile.cdae")))

    def test_game_file_held_for_a_moment(self):
        """Windows: a file in the game's folder the game (or a virus scanner) has open cannot be replaced for a moment;
        a block's surface mask failed the whole block (PermissionError, 2026-11-13). Tried again, then the error."""
        from unittest import mock
        real, calls = os.replace, []

        def held(n):
            def fake(a, b):
                calls.append(a)
                if len(calls) <= n:
                    raise PermissionError(13, "Access is denied")
                real(a, b)
            return fake
        with tempfile.TemporaryDirectory() as root, mock.patch.object(staging, "GAME_WAITS", (0.0, 0.0, 0.0)):
            session = os.path.join(root, "BeamNG.drive", "current", "temp", "beamngEarth", "s1")
            target = os.path.join(session, "hm_2_0_0_m8.png")
            os.makedirs(session)
            Path(target).write_bytes(b"old")
            tmp = staging.tmp_for(target)
            Path(tmp).write_bytes(b"new")
            with mock.patch.object(staging.os, "replace", held(2)), self.assertLogs("earthd.staging", "INFO"):
                staging.replace(tmp, target)                # freed after two tries: it goes in
            self.assertEqual(Path(target).read_bytes(), b"new")
            self.assertEqual(len(calls), 3)
            calls.clear()
            Path(tmp).write_bytes(b"newer")
            with mock.patch.object(staging.os, "replace", held(99)), self.assertRaises(PermissionError):
                staging.replace(tmp, target)                # held throughout: the error stands
            self.assertEqual(len(calls), len(staging.GAME_WAITS) + 1)
            self.assertEqual(Path(target).read_bytes(), b"new")
            calls.clear()
            cache, ctmp = os.path.join(root, "t.webp"), os.path.join(root, "t.webp.tmp")
            Path(ctmp).write_bytes(b"x")
            with mock.patch.object(staging.os, "replace", held(99)), self.assertRaises(PermissionError):
                staging.replace(ctmp, cache)                # a cache file: one try (replace_cached has its own)
            self.assertEqual(len(calls), 1)
            calls.clear()
            Path(tmp).write_bytes(b"newest")

            async def on_loop():        # (the server's event loop, Server.reslot: one try, no sleep)
                staging.replace(tmp, target)
            import asyncio
            with mock.patch.object(staging.os, "replace", held(99)), self.assertRaises(PermissionError):
                asyncio.run(on_loop())
            self.assertEqual(len(calls), 1)



class WarmTest(unittest.TestCase):
    """Windows: a file replaced into the game's folder is read once at once (staging.warm); cache files are not."""

    def test_game_folder_files_only(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            game = os.path.join(d, "BeamNG.drive", "current", "temp", "beamngEarth", "s")
            cache = os.path.join(d, "cache")
            os.makedirs(game)
            os.makedirs(cache)
            read = []
            with mock.patch.object(staging, "WARM_READ", True), \
                    mock.patch.object(staging, "warm", lambda p: read.append(p)):
                for folder in (game, cache):
                    path = os.path.join(folder, "t.cdae")
                    tmp = staging.tmp_for(path)
                    Path(tmp).write_bytes(b"x")
                    staging.replace(tmp, path)
            self.assertEqual(read, [os.path.join(game, "t.cdae")])
            staging.warm(os.path.join(game, "t.cdae"))          # (reads it; a missing file is no error)
            staging.warm(os.path.join(game, "missing.cdae"))

    def test_event_loop_replace_waits_for_warm(self):
        """On an event loop, staging.replace runs in staging-io and waits for warm to finish before returning."""
        import asyncio
        import threading
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            game = os.path.join(d, "BeamNG.drive", "current", "temp", "beamngEarth", "s")
            os.makedirs(game)
            path = os.path.join(game, "m.cdae")
            tmp = staging.tmp_for(path)
            Path(tmp).write_bytes(b"mesh")
            entered, release = threading.Event(), threading.Event()
            seen = []

            def held_warm(p):
                seen.append((p, threading.current_thread().name))
                entered.set()
                release.wait(2.0)

            def release_after():
                entered.wait(2.0)
                time.sleep(0.05)
                release.set()

            async def run_on_loop():
                threading.Thread(target=release_after, daemon=True).start()
                staging.replace(tmp, path)
                self.assertTrue(release.is_set())

            with mock.patch.object(staging, "WARM_READ", True), mock.patch.object(staging, "warm", held_warm):
                asyncio.run(run_on_loop())

            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0][0], path)
            self.assertTrue(seen[0][1].startswith("staging-io"))


class ReadHeldTest(unittest.TestCase):
    """Windows: a cache file being replaced cannot be opened for a moment (GitHub #240 / #241)."""
    def test_tried_again(self):
        from unittest import mock
        tries = []

        def read():
            tries.append(1)
            if len(tries) < 3:
                raise PermissionError(13, "Permission denied")
            return "data"
        with mock.patch.object(staging, "READ_WAITS", (0, 0, 0)):
            self.assertEqual(staging.read_held(read), "data")
            self.assertEqual(len(tries), 3)

            def held():
                raise PermissionError(13, "Permission denied")
            with self.assertRaises(PermissionError):
                staging.read_held(held)

            def gone():
                raise FileNotFoundError(2, "gone")
            with self.assertRaises(FileNotFoundError):
                staging.read_held(gone)


class ReadNpzTest(unittest.TestCase):
    def test_damaged_files_removed_good_ones_read(self):
        """read_npz: a good file read; an empty, cut short, zeroed or member-less one None and removed (built again by
        the caller), never an exception at every ask (telemetry 2026-11-08: far tiles' EOFError / BadZipFile)."""
        import numpy as np
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.npz")
            np.savez_compressed(p, a=np.arange(1000.0))
            with open(p, "rb") as f:
                body = f.read()
            self.assertEqual(float(staging.read_npz(p, lambda f: f["a"].sum())), 499500.0)
            for name, bad in (("empty", b""), ("cut short", body[:len(body) // 2]), ("zeroed", b"\0" * len(body))):
                with open(p, "wb") as f:
                    f.write(bad)
                with self.assertLogs("earthd.staging", "WARNING"):
                    self.assertIsNone(staging.read_npz(p, lambda f: f["a"]), name)
                self.assertFalse(os.path.exists(p), name)
            np.savez_compressed(p, b=np.zeros(3))
            with self.assertLogs("earthd.staging", "WARNING"):
                self.assertIsNone(staging.read_npz(p, lambda f: f["a"]), "a member missing")
            self.assertIsNone(staging.read_npz(p, lambda f: f["a"]), "missing: None, quietly")


class InlineRawTest(unittest.TestCase):
    """A tracker's tile file read in its worker (build_inline): the same value inline_json gives the event loop, as
    text the frame carries as it is; \\u escapes written as real UTF-8; too large or unreadable: None."""

    def test_build_inline(self):
        import json
        import hashlib
        with tempfile.TemporaryDirectory() as d:
            obj = {"groups": ["tree"], "items": [[1, 2.5]], "name": "Saint-Étienne"}
            with open(os.path.join(d, "veg_a.json"), "w") as f:
                json.dump(obj, f)                   # (ensure_ascii: \u escapes)

            def build(gx, gy):
                return "/vfs/veg_a.json", 3, (gx, gy), 0.0
            got = staging.build_inline(build, d, True, 1, 2)
            self.assertEqual(got.res, ("/vfs/veg_a.json", 3, (1, 2), 0.0))
            self.assertEqual(got.data.value(), staging.inline_json(d, "/vfs/veg_a.json"))
            self.assertNotIn("\\u", got.data.text)
            self.assertIn("É", got.data.text)
            with open(os.path.join(d, "veg_a.json"), "rb") as f:
                self.assertEqual(got.digest, hashlib.sha1(f.read()).digest())
            self.assertIs(staging.inline_from(got, d, "/vfs/veg_a.json"), got.data)
            self.assertIsNone(staging.build_inline(lambda: None, d, False).res)
            self.assertIsNone(staging.inline_raw(d, "/vfs/veg_a.json", max_bytes=10))
            self.assertIsNone(staging.inline_raw(d, "/vfs/missing.json"))
            two = staging.build_inline_paths(lambda: {"a": "/v/veg_a.json"}, d, lambda r: [r["a"], None, r["a"]])
            self.assertEqual(list(two.files), ["/v/veg_a.json"])


if __name__ == "__main__":
    unittest.main()
