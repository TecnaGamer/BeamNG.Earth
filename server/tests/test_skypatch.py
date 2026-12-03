"""skypatch.py: the sky's haze from above the atmosphere, patched from the game's own shader into the installed mod."""
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import install  # noqa: E402
import skypatch  # noqa: E402

SHADER = """// before
float4 Other() { return float4(0.0, 0.0, 0.0, 1.0); }
float4 RenderCameraVolumePS(GeometryOutput Input)
{
\tif (viewHeight >= Atmosphere.TopRadius)
\t{
\t\tif (!MoveToTopAtmosphere(WorldPos, WorldDir, Atmosphere.TopRadius))
\t\t{
\t\t\treturn float4(0.0, 0.0, 0.0, 1.0);
\t\t}
\t\tif (tMaxMax < LengthToAtmosphere)
\t\t{
\t\t\treturn float4(0.0, 0.0, 0.0, 1.0);
\t\t}
\t}
\treturn float4(ss.L, 1.0 - Transmittance);
}
float4 After() { return float4(0.0, 0.0, 0.0, 1.0); }
"""



def closed():
    return False


def snapshot(root):
    """Every entry under root (links not followed): relative path -> (kind, inode, link count, content or target,
    mtime). A change anywhere shows."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            if stat.S_ISREG(st.st_mode):
                with open(p, "rb") as fh:
                    what = ("file", fh.read())
            elif stat.S_ISLNK(st.st_mode):
                what = ("link", os.readlink(p))
            elif stat.S_ISDIR(st.st_mode):
                what = ("dir", None)
            else:
                what = ("other", stat.S_IFMT(st.st_mode))
            out[os.path.relpath(p, root)] = (what, st.st_ino, st.st_nlink, st.st_mtime_ns)
    return out


class CacheFixture:
    """A game patched by an earlier launcher (the marker line without a patch id), a user folder with every
    graphics API's cache, and a folder elsewhere that must never change."""

    ALL = ("shaders.db", "shaders.d3d12.db", "pipelinecache.d3d12.db", "shaders.vk.db", "pipelinecache.vk.db")
    SKY_SRC = "float4 main(Conn In) : SV_Target\n{\n    " + skypatch.SKY_OLD + "\n    return 0;\n}\n"

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        d = self._d.name
        self.game, self.mod, self.bak, self.user = (os.path.join(d, n) for n in ("game", "mod", "bak", "user"))
        self.make_game(self.game)
        self.shaders = os.path.join(self.user, "temp", "shaders")
        os.makedirs(self.shaders)
        os.makedirs(self.bak)
        self.fill("old")
        self.elsewhere = os.path.join(d, "elsewhere")
        os.makedirs(self.elsewhere)
        self.fill("precious", self.elsewhere)

    def tearDown(self):
        self._d.cleanup()

    def make_game(self, game, build="0.40.6.0"):
        src = os.path.join(game, *skypatch.SHADER.split("/"))
        os.makedirs(os.path.dirname(src))
        with open(src, "w") as fh:
            fh.write(skypatch.patched(SHADER))
        with open(os.path.join(game, *skypatch.MAIN.split("/")), "w") as fh:
            fh.write(skypatch.MAIN_MARK + "x\n")
        with open(os.path.join(game, "integrity.json"), "w") as fh:
            fh.write('{"buildinfo": "buildbot 1 on GitLab", "integritydata": [], "version": "%s"}' % build)

    def fill(self, text, folder=None):
        for n in self.ALL:
            with open(os.path.join(folder or self.shaders, n), "w") as fh:
                fh.write(text)

    def names(self, folder=None):
        return sorted(os.listdir(folder or self.shaders))

    def caches(self, folder=None):
        return sorted(n for n in os.listdir(folder or self.shaders) if n.lower() in skypatch.CACHE_FILES)

    def game_text(self, rel, game=None):
        try:
            with open(os.path.join(game or self.game, *rel.split("/")), newline="") as fh:
                return fh.read()
        except OSError:
            return None

    def patch_id(self, game=None):
        return skypatch._main_split(self.game_text(skypatch.MAIN, game) or "")[0]

    def reset(self, alive=closed, user=None):
        return skypatch.reset_cache(user or self.user, alive)

    def assert_unchanged(self, before):
        self.assertEqual(snapshot(self._d.name), before)

    def finishes(self, fn, *a, unblock=(), **k):
        """fn(*a, **k) within 5 s (a reader blocked on a FIFO fails the test; the FIFOs in unblock are then opened
        for writing so the run can end)."""
        import threading
        box = []
        t = threading.Thread(target=lambda: box.append(fn(*a, **k)), daemon=True)
        t.start()
        t.join(5)
        if t.is_alive():
            for f in unblock:
                try:
                    os.close(os.open(f, os.O_WRONLY | os.O_NONBLOCK))
                except OSError:
                    pass
            t.join(5)
            self.fail(f"{fn.__name__} blocked")
        return box[0]


class ApplyTouchesNoCacheTest(CacheFixture, unittest.TestCase):
    """C0 (tq259, Codex d258): patching the game never touches the user folder; the caches are only told about."""

    def test_patch_and_restore_leave_the_user_folder_alone(self):
        user_before = snapshot(self.user)
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak), "patched")    # (the old line gets its id)
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak), "current")
        self.assertEqual(skypatch.restore(self.game, self.mod), "restored")
        self.assertEqual(snapshot(self.user), user_before)

    def test_no_cache_api_left_in_apply(self):
        import inspect
        self.assertEqual(list(inspect.signature(skypatch.apply).parameters), ["game_dir", "mod_dir", "backup_dir"])
        for gone in ("RECORD", "cache_key", "cache_line", "WRITTEN"):
            self.assertFalse(hasattr(skypatch, gone), gone)

    def test_game_build_and_api(self):
        self.assertEqual(skypatch.game_build(self.game), "0.40.6.0 (buildbot 1)")
        self.assertEqual(skypatch.game_build(None), "")
        with open(os.path.join(self.user, "beamng.log"), "w") as fh:
            fh.write("  5.9|D|gfx|  - name:NVIDIA GeForce RTX 3060 (D3D12), outputName:x, gfx:D3D12\n"
                     "  5.9|D|gfx| Attempting to create GFX device 0: NVIDIA GeForce RTX 3060 (D3D12) "
                     "[with output \\\\.\\DISPLAY1]\n")
        self.assertEqual(skypatch.graphics_api(self.user), "D3D12 (last run)")
        self.assertEqual(skypatch.graphics_api(self.user, "vk"), "Vulkan (--gfx)")
        self.assertEqual(skypatch.graphics_api(None), "unknown")

    def test_renderer_line_parse_is_linear(self):
        """Codex r249b P2: a malformed long line of repeated device prefixes is parsed in linear time."""
        import time
        p = b"Attempting to create GFX device 0: ("
        with open(os.path.join(self.user, "beamng.log"), "wb") as fh:
            fh.write((p * ((128 << 10) // len(p))) + b"\n")
        t = time.monotonic()
        self.assertEqual(skypatch.graphics_api(self.user), "unknown")
        self.assertLess(time.monotonic() - t, 0.5)
        lines = [b"Attempting to create GFX device 0: AMD Radeon (TM) (Vulkan) [x]",       # (the last group wins)
                 b"x Attempting to create GFX device 12: NVIDIA (RTX) 3060 (D3D12)\r",      # (at the line end)
                 b"Attempting to create GFX device 1: Intel (DirectX 11)   [out]",
                 b"Attempting to create GFX device 1: bad (too long a name for it here) [x]",
                 b"Attempting to create GFX device x: bad (Vulkan) [x]"]
        self.assertEqual([skypatch._gfx_device(x) for x in lines], [b"Vulkan", b"D3D12", b"DirectX 11", None, None])


@unittest.skipUnless(skypatch._fd_ok(), "descriptor-relative calls (POSIX)")
class StaleTest(CacheFixture, unittest.TestCase):
    """stale_caches: a hint, read only, in every case."""

    def age(self, names, seconds):
        for n in names:
            p = os.path.join(self.shaders, n)
            st = os.lstat(p)
            os.utime(p, (st.st_atime - seconds, st.st_mtime - seconds), follow_symlinks=False)

    def test_states(self):
        before = snapshot(self._d.name)
        out = skypatch.stale_caches(self.game, self.user, True)
        self.assertEqual((out["state"], out["names"]), ("may", sorted(self.ALL)))
        self.assertIn(skypatch.RESET_FLAG, skypatch.stale_line(out))
        self.assertEqual(skypatch.stale_caches(self.game, self.user, False)["state"], "none")   # (all newer)
        self.assert_unchanged(before)
        self.age(["shaders.d3d12.db"], 3600)
        out = skypatch.stale_caches(self.game, self.user, False)
        self.assertEqual((out["state"], out["names"]), ("may", ["shaders.d3d12.db"]))
        self.assertEqual(skypatch.stale_line({"state": "none"}), "")
        for rel in (skypatch.SHADER, skypatch.MAIN):
            os.remove(os.path.join(self.game, *rel.split("/")))
        self.assertEqual(skypatch.stale_caches(self.game, self.user, False)["state"], "unknown")

    def test_nothing_there(self):
        import shutil
        for n in self.ALL:
            os.remove(os.path.join(self.shaders, n))
        self.assertEqual(skypatch.stale_caches(self.game, self.user, True)["state"], "none")
        shutil.rmtree(os.path.join(self.user, "temp"))
        self.assertEqual(skypatch.stale_caches(self.game, self.user, True)["state"], "none")
        self.assertFalse(os.path.exists(os.path.join(self.user, "temp")))        # (nothing made)
        self.assertEqual(skypatch.stale_caches(self.game, None, True)["state"], "none")
        shutil.rmtree(self.user)
        self.assertEqual(skypatch.stale_caches(self.game, self.user, True)["state"], "none")

    def test_odd_objects_read_only_and_never_blocking(self):
        """Links, FIFOs, hard links, folders where the caches or their folders are: looked at with lstat only,
        never opened, never blocking, nothing changed anywhere."""
        for case in [c for c, _ in odd_objects(self)]:
            with self.subTest(case=case):
                fifos = dict(odd_objects(self))[case]()
                before = snapshot(self._d.name)
                out = self.finishes(skypatch.stale_caches, self.game, self.user, True, unblock=fifos)
                self.assertIn(out["state"], ("may", "none", "unknown"))
                if out["state"] == "unknown":           # (told, with the reason)
                    self.assertIn("could not look", skypatch.stale_line(out))
                self.assert_unchanged(before)
                self.tearDown()
                self.setUp()

    def test_unsupported(self):
        with mock.patch.object(skypatch, "_fd_ok", return_value=False):
            out = skypatch.stale_caches(self.game, self.user, True)
        self.assertEqual(out["state"], "unsupported")
        self.assertIn("delete the .db files", skypatch.stale_line(out))


def odd_objects(t):
    """(case, make) pairs: each make() puts one odd object into t's user folder and returns the FIFOs it made."""
    sh, temp = t.shaders, os.path.join(t.user, "temp")
    ext = os.path.join(t.elsewhere, "shaders.db")

    def replace(p, fn):
        def make():
            import shutil
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)
            elif os.path.lexists(p):
                os.remove(p)
            fn(p)
            return [p] if stat.S_ISFIFO(os.lstat(p).st_mode) else []
        return make

    def linked_temp(p):
        os.makedirs(os.path.join(t.elsewhere, "shaders"))
        t.fill("precious", os.path.join(t.elsewhere, "shaders"))
        os.symlink(t.elsewhere, p)

    def case_twins():
        os.makedirs(os.path.join(t.user, "Temp", "shaders"))
        return []

    def file_twins():
        with open(os.path.join(sh, "SHADERS.DB"), "w") as fh:
            fh.write("twin")
        return []

    db = os.path.join(sh, "shaders.vk.db")
    return [("linked shaders", replace(sh, lambda p: os.symlink(t.elsewhere, p))),
            ("linked temp", replace(temp, linked_temp)),
            ("file for shaders", replace(sh, lambda p: open(p, "w").close())),
            ("fifo for shaders", replace(sh, os.mkfifo)),
            ("fifo for temp", replace(temp, os.mkfifo)),
            ("linked cache", replace(db, lambda p: os.symlink(ext, p))),
            ("dangling link cache", replace(db, lambda p: os.symlink(os.path.join(t.elsewhere, "none"), p))),
            ("fifo cache", replace(db, os.mkfifo)),
            ("folder cache", replace(db, os.mkdir)),
            ("hard link to elsewhere", replace(db, lambda p: os.link(ext, p))),
            ("hard link inside", replace(db, lambda p: os.link(os.path.join(sh, "shaders.db"), p))),
            ("folder twins", case_twins),
            ("cache twins", file_twins)]


@unittest.skipUnless(skypatch._fd_ok(), "descriptor-relative calls (POSIX)")
class ResetTest(CacheFixture, unittest.TestCase):
    """reset_cache, the player's explicit reset: the whole invariant (only renames of plain one-link cache files to
    fresh names inside the held temp/shaders; never with the game possibly running; nothing else anywhere)."""

    def assert_only_moved(self, before, moved):
        """The tree is `before` except that each cache name in moved now lives under its new name in temp/shaders,
        the same inode and bytes (a rename, nothing written)."""
        after = snapshot(self._d.name)
        rel = os.path.relpath(self.shaders, self._d.name)
        expect = dict(before)
        for name, dst in moved:
            self.assertTrue(dst.startswith(name + skypatch.ASIDE_MARK), dst)
            self.assertRegex(dst[len(name + skypatch.ASIDE_MARK):], r"^[0-9a-f]{12}$")
            what, ino, nlink, mtime = expect.pop(os.path.join(rel, name))
            expect[os.path.join(rel, dst)] = (what, ino, nlink, mtime)
        folder = os.path.join(rel)
        self.assertEqual({k: v for k, v in after.items() if k != folder}, {k: v for k, v in expect.items() if k != folder})

    def test_moves_every_cache_and_nothing_else(self):
        other = os.path.join(self.shaders, "other.db")
        os.makedirs(os.path.join(self.shaders, "sub"))
        for p in (other, os.path.join(self.shaders, "sub", "shaders.db"), os.path.join(self.user, "temp", "shaders.db"),
                  os.path.join(self.shaders, "shaders.vk.db.bnge-old")):     # (dev's set-aside name: not ours now)
            with open(p, "w") as fh:
                fh.write("x")
        before = snapshot(self._d.name)
        out = self.reset()
        self.assertEqual((out["state"], out["failed"]), ("reset", []))
        self.assertEqual(sorted(n for n, _ in out["moved"]), sorted(self.ALL))
        self.assert_only_moved(before, out["moved"])
        self.assertIn("moved aside", skypatch.reset_line(out))
        self.assertEqual(self.reset()["state"], "reset")       # (nothing left: nothing moved, nothing else either)

    def test_names_in_any_case(self):
        """Wine's lookups ignore case: Temp/Shaders/Shaders.D3D12.db is the game's cache, moved under its own
        spelling; nothing made beside it."""
        os.rename(os.path.join(self.shaders, "shaders.d3d12.db"), os.path.join(self.shaders, "Shaders.D3D12.db"))
        os.rename(self.shaders, os.path.join(self.user, "temp", "Shaders"))
        os.rename(os.path.join(self.user, "temp"), os.path.join(self.user, "Temp"))
        self.shaders = os.path.join(self.user, "Temp", "Shaders")
        before = snapshot(self._d.name)
        out = self.reset()
        self.assertEqual(out["state"], "reset")
        self.assertIn("Shaders.D3D12.db", [n for n, _ in out["moved"]])
        self.assert_only_moved(before, out["moved"])

    def test_refused_while_the_game_may_run(self):
        def boom():
            raise RuntimeError("query failed")
        for alive in (lambda: True, lambda: None, lambda: 1, boom, None):
            with self.subTest(alive=alive):
                before = snapshot(self._d.name)
                out = self.reset(alive)
                self.assertEqual((out["state"], out["moved"]), ("running", []))
                self.assert_unchanged(before)
                self.assertIn("running", skypatch.reset_line(out))

    def test_game_asked_once_after_the_checks_before_any_rename(self):
        calls = []
        real = os.rename

        def rename(*a, **k):
            calls.append("rename")
            return real(*a, **k)

        def alive():
            calls.append("alive")
            return False

        with mock.patch.object(skypatch.os, "rename", rename):
            self.reset(alive)
        self.assertEqual(calls, ["alive"] + ["rename"] * len(self.ALL))

    def test_odd_objects_refused_with_nothing_changed(self):
        """Every odd object (link, FIFO, hard link, folder, case twins, a link or FIFO for a folder): 'refused' (or
        nothing to do), never blocking, nothing changed anywhere, the game not even asked."""
        for case in [c for c, _ in odd_objects(self)]:
            with self.subTest(case=case):
                fifos = dict(odd_objects(self))[case]()
                before = snapshot(self._d.name)
                asked = []
                out = self.finishes(self.reset, lambda: asked.append(1) or False, unblock=fifos)
                self.assertEqual((out["state"], out["moved"]), ("refused", []), out)
                self.assertEqual(asked, [])
                self.assert_unchanged(before)
                self.assertIn("left alone", skypatch.reset_line(out))
                self.tearDown()
                self.setUp()

    def test_linked_user_folder_is_the_players_own(self):
        link = os.path.join(self._d.name, "userlink")
        os.symlink(self.user, link)
        before = snapshot(self._d.name)
        out = self.reset(user=link)
        self.assertEqual(out["state"], "reset")
        self.assert_only_moved(before, out["moved"])

    def test_no_folder_nothing_made(self):
        import shutil
        shutil.rmtree(os.path.join(self.user, "temp"))
        before = snapshot(self._d.name)
        self.assertEqual(self.reset()["state"], "none")
        self.assert_unchanged(before)
        shutil.rmtree(self.user)
        self.assertEqual(self.reset()["state"], "none")
        self.assertFalse(os.path.exists(self.user))
        self.assertEqual(skypatch.reset_cache(None, closed)["state"], "none")
        self.assertIn("nothing to move", skypatch.reset_line({"state": "none"}))

    def test_unsupported_touches_nothing(self):
        before = snapshot(self._d.name)
        with mock.patch.object(skypatch, "_fd_ok", return_value=False):
            out = self.reset()
        self.assertEqual(out["state"], "unsupported")
        self.assert_unchanged(before)
        self.assertIn("delete the .db files", skypatch.reset_line(out))

    def test_destination_never_replaced(self):
        """The fresh name is checked free: an entry already there (any kind) is never replaced."""
        taken = "pipelinecache.d3d12.db" + skypatch.ASIDE_MARK + "a" * 12     # (the first name in order)
        os.mkfifo(os.path.join(self.shaders, taken))
        before = snapshot(self._d.name)
        tokens = iter(["a" * 12] + ["b" * 12, "c" * 12, "d" * 12, "e" * 12, "f" * 12] * 2)
        with mock.patch.object(skypatch.secrets, "token_hex", lambda n: next(tokens)):
            out = self.reset()
        self.assertEqual(out["state"], "reset")
        self.assertNotIn(taken, [d for _, d in out["moved"]])
        self.assert_only_moved(before, out["moved"])

    def test_listing_error_is_failed_not_none(self):
        real = os.scandir

        def scandir(p="."):
            if isinstance(p, int) and os.path.samestat(os.fstat(p), os.stat(self.shaders)):
                raise PermissionError(13, "Permission denied")
            return real(p)

        before = snapshot(self._d.name)
        with mock.patch.object(skypatch.os, "scandir", scandir):
            out = self.reset()
        self.assertEqual(out["state"], "failed")
        self.assert_unchanged(before)

    def test_listing_bounded(self):
        for i in range(12):
            open(os.path.join(self.shaders, f"f{i}"), "w").close()
        before = snapshot(self._d.name)
        with mock.patch.object(skypatch, "ENTRY_MAX", 10):
            out = self.reset()
            stale = skypatch.stale_caches(self.game, self.user, True)
        self.assertEqual((out["state"], stale["state"]), ("refused", "unknown"))
        self.assert_unchanged(before)

    def test_rename_error_and_reappearing_name_reported(self):
        real = os.rename

        def rename(src, dst, **k):
            if src == "shaders.vk.db":
                raise PermissionError(13, "Permission denied")
            real(src, dst, **k)
            if src == "shaders.db":                         # (written again at once: a game started meanwhile)
                with open(os.path.join(self.shaders, "shaders.db"), "w") as fh:
                    fh.write("again")

        with mock.patch.object(skypatch.os, "rename", rename):
            out = self.reset()
        self.assertEqual(out["state"], "failed")
        self.assertEqual(sorted(n for n, _ in out["failed"]), ["shaders.db", "shaders.vk.db"])
        self.assertEqual(len(out["moved"]), len(self.ALL) - 1)
        line = skypatch.reset_line(out)
        self.assertIn("shaders.vk.db", line)
        self.assertIn("there again", line)

    def test_no_path_inside_the_user_folder_resolved_twice_and_nothing_written(self):
        """The mechanism: after the one open of the user folder, every call names an entry relative to a held
        descriptor; no call that writes, truncates, removes, links or makes anything is made at all (reset and
        hint, every outcome)."""
        seen = []

        def spy(name):
            real = getattr(os, name)

            def call(*a, **k):
                seen.append((name, a, k))
                return real(*a, **k)
            return mock.patch.object(skypatch.os, name, call)

        names = ("open", "stat", "lstat", "rename", "replace", "unlink", "remove", "mkdir", "listdir", "rmdir",
                 "chmod", "fchmod", "symlink", "link", "makedirs", "scandir", "truncate", "ftruncate", "write",
                 "utime")
        runs = [("reset", closed), ("reset", lambda: True), ("hint", True), ("hint", False)]
        for what, arg in runs:
            with self.subTest(what=what, arg=arg):
                self.fill("old")
                del seen[:]
                ctx = [spy(n) for n in names]
                for c in ctx:
                    c.start()
                try:
                    if what == "reset":
                        skypatch.reset_cache(self.user, arg)
                    else:
                        skypatch.stale_caches(self.game, self.user, arg)
                finally:
                    for c in ctx:
                        c.stop()
                inside = [(n, a) for n, a, k in seen for x in a
                          if isinstance(x, (str, bytes)) and os.fsdecode(x).startswith(self.user)]
                self.assertEqual(inside, [("open", (self.user, skypatch._DIR))])
                for n, a, k in seen:
                    self.assertIn(n, ("open", "stat", "scandir", "rename"), n)
                    if n == "open":
                        self.assertEqual(a[1] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC), 0)
                    if isinstance(a[0], str) and not os.path.isabs(a[0]):
                        self.assertTrue(any(isinstance(k.get(x), int) for x in ("dir_fd", "src_dir_fd")), (n, a))
                    if n == "rename":
                        self.assertEqual(k.get("src_dir_fd"), k.get("dst_dir_fd"))


class PatchIdTest(CacheFixture, unittest.TestCase):
    """The patch id: written new before any other game file, in the game's copy only (Codex r249a-c: every write of
    a game file gives the compute shader a text no build of it had)."""

    STOCK_MAIN = "x\n"

    def set_game(self, shader, sky, main):
        files = {skypatch.SHADER: {"stock": SHADER, "patched": skypatch.patched(SHADER), "unknown": "// other\n"},
                 skypatch.SKY: {"stock": self.SKY_SRC, "patched": self.SKY_SRC.replace(skypatch.SKY_OLD, skypatch.SKY_NEW),
                                "unknown": "// other\n", "absent": None},
                 skypatch.MAIN: {"stock": self.STOCK_MAIN, "old": skypatch.MAIN_MARK + self.STOCK_MAIN,
                                 "id": skypatch._main_line("0123456789abcdef") + self.STOCK_MAIN, "absent": None}}
        for rel, which in ((skypatch.SHADER, shader), (skypatch.SKY, sky), (skypatch.MAIN, main)):
            p = os.path.join(self.game, *rel.split("/"))
            if os.path.lexists(p):
                os.remove(p)
            if files[rel][which] is not None:
                with open(p, "w", newline="") as fh:
                    fh.write(files[rel][which])

    def test_every_start_state_and_write_failure(self):
        rels = (skypatch.MAIN, skypatch.SHADER, skypatch.SKY)
        real = skypatch._write
        user_before = snapshot(self.user)
        for shader in ("stock", "patched", "unknown"):
            for sky in ("stock", "patched", "unknown", "absent"):
                for main in ("stock", "old", "id", "absent"):
                    for fail in (None,) + rels:
                        with self.subTest(shader=shader, sky=sky, main=main, fail=fail):
                            self.set_game(shader, sky, main)
                            before = {rel: self.game_text(rel) for rel in rels}
                            old_id = self.patch_id()
                            wrote = []

                            def write(path, text, fail=fail, wrote=wrote):
                                rel = os.path.relpath(path, self.game).replace(os.sep, "/")
                                if rel in rels:
                                    if rel == fail:
                                        raise PermissionError(13, "Permission denied", path)
                                    wrote.append(rel)
                                return real(path, text)

                            with mock.patch.object(skypatch, "_write", write):
                                state = skypatch.apply(self.game, self.mod, self.bak)
                            after = {rel: self.game_text(rel) for rel in rels}
                            changed = [rel for rel in rels if after[rel] != before[rel]]
                            self.assertEqual(sorted(changed), sorted(wrote))
                            if wrote:
                                self.assertEqual(wrote[0], skypatch.MAIN)       # (the id first)
                                new_id = self.patch_id()
                                self.assertTrue(new_id and new_id != old_id)
                                self.assertIn(state, ("patched", "failed"))
                            else:
                                self.assertIn(state, ("current", "skipped", "failed"))
                            if state == "current":
                                self.assertEqual((shader, main), ("patched", "id"))
                                self.assertIn(sky, ("patched", "unknown", "absent"))
                            if state in ("patched", "current"):
                                self.assertIsNotNone(skypatch.unpatched(after[skypatch.SHADER]))
                                self.assertTrue(self.patch_id())
                                if sky == "stock":
                                    self.assertIn(skypatch.SKY_NEW, after[skypatch.SKY])
                            if state == "skipped":
                                self.assertEqual(changed, [])
                            if fail is None and main != "absent":
                                self.assertNotEqual(state, "failed")
                            if state in ("patched", "current"):       # (the game's own text is all restore leaves)
                                skypatch.restore(self.game, self.mod)
                                self.assertEqual(self.game_text(skypatch.MAIN), self.STOCK_MAIN)
                                self.assertEqual(self.game_text(skypatch.SHADER), SHADER)
        self.assertEqual(snapshot(self.user), user_before)              # (never the user folder)

    def test_marker_line_forms(self):
        self.assertEqual(skypatch._main_split("x\n"), (None, "x\n"))
        self.assertEqual(skypatch._main_split(skypatch.MAIN_MARK + "x\n"), ("", "x\n"))
        self.assertEqual(skypatch._main_split(skypatch._main_line("ab" * 8) + "x\r\n"), ("ab" * 8, "x\r\n"))
        for bad in ("zz" * 8, "ab" * 7, "ab" * 9, ""):
            text = skypatch.MAIN_MARK[:-1] + f" [patch {bad}]\nx\n"
            self.assertEqual(skypatch._main_split(text), (None, text))
        self.assertEqual(skypatch._main_split(skypatch.MAIN_MARK[:-1]), (None, skypatch.MAIN_MARK[:-1]))
        both = skypatch.MAIN_MARK + skypatch._main_line("ab" * 8) + "x\n"     # (an earlier launcher run in between)
        self.assertEqual(skypatch._main_split(both), ("", "x\n"))

    def test_marker_lines_parsed_in_linear_time(self):
        """r249d: a compute shader of many marker lines (up to READ_MAX) is split in linear time."""
        import time
        n = (8 << 20) // len(skypatch.MAIN_MARK)
        text = skypatch.MAIN_MARK * n + "x\n"
        t = time.monotonic()
        self.assertEqual(skypatch._main_split(text), ("", "x\n"))
        self.assertLess(time.monotonic() - t, 5.0)


class BoundedReadTest(CacheFixture, unittest.TestCase):
    """Codex r249a P1: the launcher's reads (the game's log, integrity.json, the shaders, Steam's app manifest)
    never block on a FIFO and never read without a bound."""

    def fifo(self, path):
        if os.path.exists(path):
            os.remove(path)
        os.mkfifo(path)
        return path

    def test_fifo_log(self):
        f = self.fifo(os.path.join(self.user, "beamng.log"))
        self.assertEqual(self.finishes(skypatch.graphics_api, self.user, unblock=[f]), "unknown")

    def test_fifo_integrity(self):
        f = self.fifo(os.path.join(self.game, "integrity.json"))
        self.assertEqual(self.finishes(skypatch.game_build, self.game, unblock=[f]), "")

    def test_fifo_shader(self):
        for rel in (skypatch.SKY, skypatch.MAIN, skypatch.SHADER):
            with self.subTest(rel=rel):
                f = self.fifo(os.path.join(self.game, *rel.split("/")))
                self.finishes(skypatch.apply, self.game, self.mod, self.bak, unblock=[f])
                self.finishes(skypatch.restore, self.game, self.mod, unblock=[f])
                self.finishes(skypatch.stale_caches, self.game, self.user, False, unblock=[f])

    def test_fifo_manifest(self):
        """Codex r249c P2: Steam's app manifest is read like every other file here."""
        import install
        import launcher
        lib = os.path.join(self._d.name, "lib")
        os.makedirs(os.path.join(lib, "steamapps"))
        f = self.fifo(os.path.join(lib, "steamapps", "appmanifest_%s.acf" % launcher.APP_ID))
        with mock.patch.object(install, "_steam_roots", return_value=[lib]):
            self.assertIsNone(self.finishes(launcher.proton_game_dir, unblock=[f]))

    def test_renderer_line_past_the_first_mib(self):
        with open(os.path.join(self.user, "beamng.log"), "w") as fh:
            fh.write("  1.0|D|gfx| Attempting to create GFX device 0: Old GPU (D3D12) [with output x]\n")
            fh.write(("  2.0|I|filler| " + "x" * 100 + "\n") * 20000)
            fh.write("  9.0|D|gfx| Attempting to create GFX device 0: AMD Radeon (Vulkan) [with output y]\n")
        self.assertEqual(skypatch.graphics_api(self.user), "Vulkan (last run)")

    def test_regular_reads_bounded(self):
        p = os.path.join(self._d.name, "big")
        with open(p, "wb") as fh:
            fh.write(b"a" * 5000 + b"b" * 5000)
        head, tail = skypatch._read_regular(p, 100, tail=100)
        self.assertEqual((head, tail), (b"a" * 100, b"b" * 100))
        self.assertIsNone(skypatch._read_regular(self._d.name, 100))     # (a folder: not read)
        with open(os.path.join(self.game, *skypatch.MAIN.split("/")), "wb") as fh:
            fh.write(b"x" * (skypatch.READ_MAX + 1))                    # (over a shader's size: not patched)
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak), "failed")
        self.assertEqual(os.path.getsize(os.path.join(self.game, *skypatch.MAIN.split("/"))), skypatch.READ_MAX + 1)


class GameCopyTest(CacheFixture, unittest.TestCase):
    """Which copy of the game is patched (Codex r249a P2, r249b P2, r249c P2): the one this start runs; under Proton
    only a copy that cannot be mistaken."""

    def test_launcher_patches_the_resolved_copy(self):
        import gameinstall
        import launcher
        inst = gameinstall.Install(self.game, "steam", "steam")
        launch = gameinstall.Launch(inst, "native", None, "auto", "direct", None)
        with mock.patch.object(launcher, "game_install_dir", return_value="/elsewhere"):
            self.assertEqual(launcher.sky_game_dir(launch), self.game)
            self.assertEqual(launcher.sky_game_dir(launch._replace(install=None)), "/elsewhere")
            self.assertEqual(launcher.sky_game_dir(None), "/elsewhere")

    def test_linux_discovery_prefers_a_library_with_the_game(self):
        import install
        import launcher
        libs = [os.path.join(self._d.name, n) for n in ("lib1", "lib2")]
        for lib in libs:
            os.makedirs(os.path.join(lib, "steamapps", "common", "BeamNG.drive", "shaders"))
        exe = os.path.join(libs[1], "steamapps", "common", "BeamNG.drive", launcher.GAME_EXE_LINUX)
        os.makedirs(os.path.dirname(exe))
        open(exe, "w").close()
        with mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=None), \
                mock.patch.object(launcher.os, "name", "posix"), \
                mock.patch.object(install, "_steam_roots", return_value=libs):
            self.assertEqual(launcher.game_install_dir(), os.path.dirname(os.path.dirname(exe)))

    def proton_libs(self):
        import launcher
        libs = [os.path.join(self._d.name, n) for n in ("native", "proton", "third")]
        native = os.path.join(libs[0], "steamapps", "common", "BeamNG.drive")
        os.makedirs(os.path.dirname(os.path.join(native, launcher.GAME_EXE_LINUX)))
        open(os.path.join(native, launcher.GAME_EXE_LINUX), "w").close()       # (a native-only library first)
        for lib in libs[1:]:
            win = os.path.join(lib, "steamapps", "common", "BeamNG.drive")
            os.makedirs(win)
            open(os.path.join(win, "BeamNG.drive.exe"), "w").close()
        return libs, native

    def manifest(self, lib, text='"AppState"\n{\n\t"appid"\t\t"284160"\n\t"installdir"\t\t"BeamNG.drive"\n}\n'):
        import launcher
        p = os.path.join(lib, "steamapps", "appmanifest_%s.acf" % launcher.APP_ID)
        if text is None:
            os.remove(p)
        else:
            with open(p, "w") as fh:
                fh.write(text)

    def test_proton_only_the_one_copy_steam_can_start(self):
        import install
        import launcher
        libs, native = self.proton_libs()
        win = os.path.join(libs[1], "steamapps", "common", "BeamNG.drive")
        with mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=native), \
                mock.patch.object(launcher.os, "name", "posix"), \
                mock.patch.object(install, "_steam_roots", return_value=libs):
            self.assertIsNone(launcher.sky_game_dir(None, "proton"))            # (no manifest: nothing, not native)
            self.manifest(libs[1])
            self.assertEqual(launcher.sky_game_dir(None, "proton"), win)
            self.assertEqual(launcher.sky_game_dir(None, "native"), native)     # (native: as before)
            self.manifest(libs[2])                                              # (a second Steam's copy: not guessed)
            self.assertIsNone(launcher.sky_game_dir(None, "proton"))
            self.manifest(libs[2], None)
            self.manifest(libs[1], '"AppState"\n{\n\t"appid"\t\t"284160"\n}\n')  # (no installdir: no default name)
            self.assertIsNone(launcher.sky_game_dir(None, "proton"))
            self.manifest(libs[1], '"AppState"\n{\n\t"installdir"\t\t"Other"\n}\n')
            self.assertIsNone(launcher.sky_game_dir(None, "proton"))            # (not the Windows build there)
            self.manifest(libs[1], None)
            self.manifest(libs[0])                                              # (the native build's manifest)
            self.assertIsNone(launcher.sky_game_dir(None, "proton"))



class SkyColourTest(unittest.TestCase):
    """skyLutSkyP.hlsl: the sky's colour from the camera's own place on the planet (curved world far from the
    origin), patched, upgraded on an already patched game, backed up and restored."""

    def test_sky_camera_line(self):
        sky_src = "float4 main(Conn In) : SV_Target\n{\n    " + skypatch.SKY_OLD + "\n    return 0;\n}\n"
        with tempfile.TemporaryDirectory() as d:
            game, mod, bak, user = (os.path.join(d, n) for n in ("game", "mod", "bak", "user"))
            src = os.path.join(game, *skypatch.SHADER.split("/"))
            os.makedirs(os.path.dirname(src))
            with open(src, "w") as fh:
                fh.write(skypatch.patched(SHADER))          # (the camera volume patched already: an upgrade)
            with open(os.path.join(game, *skypatch.MAIN.split("/")), "w") as fh:
                fh.write("x\n")
            sky = os.path.join(game, *skypatch.SKY.split("/"))
            with open(sky, "w") as fh:
                fh.write(sky_src)
            self.assertEqual(skypatch.apply(game, mod, bak), "patched")
            with open(sky) as fh:
                text = fh.read()
            self.assertIn(skypatch.SKY_NEW, text)
            self.assertNotIn(skypatch.SKY_OLD, text)
            self.assertTrue(any(n.startswith("skyLutSkyP.") for n in os.listdir(bak)))
            self.assertEqual(skypatch.apply(game, mod, bak), "current")
            self.assertEqual(skypatch.restore(game, mod), "restored")
            with open(sky) as fh:
                self.assertEqual(fh.read(), sky_src)


class PatchTest(unittest.TestCase):
    def test_only_the_camera_volume_returns(self):
        out = skypatch.patched(SHADER)
        self.assertEqual(out.count(skypatch.MARK), 2)
        self.assertIn("float4 Other() { return float4(0.0, 0.0, 0.0, 1.0); }", out)
        self.assertIn("float4 After() { return float4(0.0, 0.0, 0.0, 1.0); }", out)
        self.assertIn("return float4(ss.L, 1.0 - Transmittance);", out)

    def test_unknown_code_left_alone(self):
        self.assertIsNone(skypatch.patched(SHADER.replace("RenderCameraVolumePS", "SomethingElse")))
        one = SHADER.replace("\t\t\treturn float4(0.0, 0.0, 0.0, 1.0);\n\t\t}\n\t\tif", "\t\t}\n\t\tif", 1)
        self.assertIsNone(skypatch.patched(one))

    def test_game_file_patched_in_place_backed_up_and_restored(self):
        with tempfile.TemporaryDirectory() as d:
            game, mod, bak = os.path.join(d, "game"), os.path.join(d, "mod"), os.path.join(d, "bak")
            src = os.path.join(game, *skypatch.SHADER.split("/"))
            os.makedirs(os.path.dirname(src))
            with open(src, "w") as fh:
                fh.write(SHADER)
            main = os.path.join(game, *skypatch.MAIN.split("/"))
            with open(main, "w") as fh:
                fh.write('#include "RenderSkyRayMarching.h.hlsl"\n')
            old_copy = os.path.join(mod, *skypatch.SHADER.split("/"))      # (an earlier version's mod copy)
            os.makedirs(os.path.dirname(old_copy))
            with open(old_copy, "w") as fh:
                fh.write("x")
            self.assertEqual(skypatch.apply(game, mod, bak), "patched")
            self.assertFalse(os.path.exists(old_copy))
            with open(src) as fh:
                self.assertEqual(fh.read().count(skypatch.MARK), 2)
            self.assertEqual(len(os.listdir(bak)), 1)
            with open(os.path.join(bak, os.listdir(bak)[0])) as fh:
                self.assertEqual(fh.read(), SHADER)
            self.assertTrue(os.path.isfile(os.path.join(mod, *skypatch.FLAG.split("/"))))
            with open(main) as fh:
                self.assertTrue(skypatch._main_split(fh.read())[0])
            self.assertEqual(skypatch.apply(game, mod, bak), "current")
            self.assertEqual(skypatch.restore(game, mod), "restored")
            with open(main) as fh:
                self.assertEqual(fh.read(), '#include "RenderSkyRayMarching.h.hlsl"\n')
            with open(src) as fh:
                self.assertEqual(fh.read(), SHADER)
            self.assertFalse(os.path.exists(os.path.join(mod, *skypatch.FLAG.split("/"))))
            self.assertEqual(skypatch.restore(game, mod), "original")

    def test_unknown_game_code_left_alone(self):
        with tempfile.TemporaryDirectory() as d:
            game, mod, bak = os.path.join(d, "game"), os.path.join(d, "mod"), os.path.join(d, "bak")
            src = os.path.join(game, *skypatch.SHADER.split("/"))
            os.makedirs(os.path.dirname(src))
            with open(src, "w") as fh:
                fh.write("// a newer game: other code\n")
            self.assertEqual(skypatch.apply(game, mod, bak), "skipped")
            with open(src) as fh:
                self.assertEqual(fh.read(), "// a newer game: other code\n")
            self.assertEqual(skypatch.apply(None, mod, bak), "skipped")

    def test_generated_file_is_not_part_of_the_mods_hash(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "a.lua"), "w") as fh:
                fh.write("x")
            before = install.tree_hash(d)
            p = os.path.join(d, *skypatch.FLAG.split("/"))
            os.makedirs(os.path.dirname(p))
            with open(p, "w") as fh:
                fh.write("patched")
            self.assertEqual(install.tree_hash(d), before)
            self.assertIn(skypatch.FLAG, install.GENERATED)


class TempWriteTest(unittest.TestCase):
    """Codex r249b P1 #3, r249c P2: a file is written through a temporary file of our own, published relative to the
    folder opened once; an entry swapped in for the temporary name is never written through, never has its mode
    changed, and its publication in our file's place is an error, not a write; a temporary file a hard kill left
    beside the flag is not a change of the mod."""

    @unittest.skipUnless(skypatch._fd_ok(), "descriptor-relative calls (POSIX)")
    def test_substituted_temporary_entry_is_an_error(self):
        for at in ("write", "fchmod", "replace"):
            with self.subTest(at=at), tempfile.TemporaryDirectory() as d:
                victim = os.path.join(d, "victim")
                with open(victim, "w") as fh:
                    fh.write("precious")
                os.chmod(victim, 0o600)
                folder = os.path.join(d, "dir")
                dest = os.path.join(folder, "file.txt")
                os.makedirs(folder)
                with open(dest, "w") as fh:
                    fh.write("old")
                os.chmod(dest, 0o755)
                real = getattr(os, at)
                swapped = []

                def swap(*a, _real=real, **k):   # (the race: the temporary entry becomes a link to the victim)
                    for n in os.listdir(folder):
                        if n.endswith(".bnge-tmp") and not swapped:
                            swapped.append(n)
                            os.rename(os.path.join(folder, n), os.path.join(d, "moved-away"))
                            os.symlink(victim, os.path.join(folder, n))
                    return _real(*a, **k)

                with mock.patch.object(skypatch.os, at, swap):
                    with self.assertRaises(OSError):
                        skypatch._write(dest, "new")
                self.assertTrue(swapped)
                self.assertEqual(os.stat(victim).st_mode & 0o777, 0o600)
                with open(victim) as fh:
                    self.assertEqual(fh.read(), "precious")

    @unittest.skipUnless(skypatch._fd_ok(), "descriptor-relative calls (POSIX)")
    def test_substituted_publication_is_a_failed_patch(self):
        with tempfile.TemporaryDirectory() as d:
            game, mod, bak = os.path.join(d, "game"), os.path.join(d, "mod"), os.path.join(d, "bak")
            src = os.path.join(game, *skypatch.SHADER.split("/"))
            os.makedirs(os.path.dirname(src))
            with open(src, "w") as fh:
                fh.write(SHADER)
            with open(os.path.join(game, *skypatch.MAIN.split("/")), "w") as fh:
                fh.write("x\n")
            real = os.replace

            def replace(a, b, **k):
                if b == os.path.basename(src):
                    fd = k["src_dir_fd"]
                    os.unlink(a, dir_fd=fd)
                    os.symlink("/dev/null", a, dir_fd=fd)
                return real(a, b, **k)

            with mock.patch.object(skypatch.os, "replace", replace):
                self.assertEqual(skypatch.apply(game, mod, bak), "failed")
            self.assertFalse(os.path.exists(os.path.join(mod, *skypatch.FLAG.split("/"))))

    def test_mode_kept_and_no_chmod_by_name(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "file.txt")
            with open(dest, "w") as fh:
                fh.write("old")
            os.chmod(dest, 0o755)
            for fd_mode in (True, False):
                if fd_mode and not skypatch._fd_ok():
                    continue
                with self.subTest(fd_mode=fd_mode), \
                        mock.patch.object(skypatch, "_fd_ok", return_value=fd_mode), \
                        mock.patch.object(skypatch.os, "chmod", side_effect=AssertionError("chmod by name")):
                    skypatch._write(dest, f"new {fd_mode}")
                with open(dest) as fh:
                    self.assertEqual(fh.read(), f"new {fd_mode}")
                if fd_mode:
                    self.assertEqual(os.stat(dest).st_mode & 0o777, 0o755)
            self.assertEqual(os.listdir(d), ["file.txt"])

    def test_published_relative_to_the_folder_opened_once(self):
        if not skypatch._fd_ok():
            self.skipTest("descriptor-relative calls (POSIX)")
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "dir", "file.txt")
            os.makedirs(os.path.dirname(dest))
            calls = []
            real = os.replace

            def replace(a, b, **k):
                calls.append(k)
                return real(a, b, **k)

            with mock.patch.object(skypatch.os, "replace", side_effect=replace):
                skypatch._write(dest, "new")
            self.assertEqual(len(calls), 1)
            self.assertIsInstance(calls[0].get("src_dir_fd"), int)
            self.assertEqual(calls[0].get("src_dir_fd"), calls[0].get("dst_dir_fd"))
            self.assertEqual(os.listdir(os.path.dirname(dest)), ["file.txt"])

    def test_leftover_temp_beside_the_flag_is_not_a_mod_change(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "a.lua"), "w") as fh:
                fh.write("x")
            before = install.tree_hash(d)
            p = os.path.join(d, *skypatch.FLAG.split("/"))
            os.makedirs(os.path.dirname(p))
            with open(p + ".k2j3h4.bnge-tmp", "w") as fh:     # (a hard kill mid-write)
                fh.write("half")
            self.assertEqual(install.tree_hash(d), before)
            with open(os.path.join(os.path.dirname(p), "other.lua.bnge-tmp"), "w") as fh:
                fh.write("not ours")        # (only the generated files' own temporaries are left out)
            self.assertNotEqual(install.tree_hash(d), before)


if __name__ == "__main__":
    unittest.main()
