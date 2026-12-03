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
        self.game, self.bak, self.user = (os.path.join(d, n) for n in ("game", "bak", "user"))
        self.mod = os.path.join(self.user, "mods", "unpacked", install.MOD_NAME)    # (where the launcher has it)
        self.make_game(self.game)
        self.shaders = os.path.join(self.user, "temp", "shaders")
        os.makedirs(self.shaders)
        os.makedirs(self.bak)
        os.makedirs(self.mod)                   # (installed before the patch, as by the launcher)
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

    def user_snapshot(self):
        """snapshot of the user folder without our own mod folder (the one place in it the module may write)."""
        rel = os.path.relpath(self.mod, self.user)
        return {k: v for k, v in snapshot(self.user).items() if k != rel and not k.startswith(rel + os.sep)}

    def assert_unchanged(self, before):
        self.assertEqual(snapshot(self._d.name), before)

    def finishes(self, fn, *a, unblock=(), **k):
        """fn(*a, **k) within 5 s (a reader blocked on a FIFO fails the test; the FIFOs in unblock are then opened
        for writing so the run can end)."""
        import threading
        box = []

        def run():
            try:
                box.append((True, fn(*a, **k)))
            except BaseException as e:      # (raised again here: an assertion or error inside is not lost)
                box.append((False, e))
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(5)
        if t.is_alive():
            for f in unblock:
                try:
                    os.close(os.open(f, os.O_WRONLY | os.O_NONBLOCK))
                except OSError:
                    pass
            t.join(5)
            self.fail(f"{getattr(fn, '__name__', fn)} blocked")
        ok, got = box[0]
        if not ok:
            raise got
        return got


class ApplyTouchesNoCacheTest(CacheFixture, unittest.TestCase):
    """C0 (tq259, Codex d258): patching the game never touches the user folder; the caches are only told about."""

    def test_patch_and_restore_leave_the_user_folder_alone(self):
        user_before = self.user_snapshot()
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak), "patched")    # (the old line gets its id)
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak), "current")
        self.assertEqual(skypatch.restore(self.game, self.mod), "restored")
        self.assertEqual(self.user_snapshot(), user_before)

    def test_no_cache_api_left_in_apply(self):
        import inspect
        self.assertEqual(list(inspect.signature(skypatch.apply).parameters), ["game_dir", "mod_dir", "backup_dir"])
        for gone in ("RECORD", "cache_key", "cache_line", "WRITTEN", "reset_cache", "reset_line", "RESET_FLAG",
                     "ASIDE_MARK", "WINDOWS_HINT", "Refused", "_Shaders", "_alive"):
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


class StaleTest(CacheFixture, unittest.TestCase):
    """stale_caches: a hint, read only, in every case; the same path-based listing on every OS."""

    def age(self, names, seconds):
        for n in names:
            p = os.path.join(self.shaders, n)
            st = os.lstat(p)
            os.utime(p, (st.st_atime - seconds, st.st_mtime - seconds), follow_symlinks=False)

    def test_states(self):
        before = snapshot(self._d.name)
        out = skypatch.stale_caches(self.game, self.user, True)
        self.assertEqual((out["state"], out["names"], out["folder"]), ("may", sorted(self.ALL), self.shaders))
        line = skypatch.stale_line(out)
        for want in ("close BeamNG.drive", "delete", self.shaders, "another user folder", "never deletes"):
            self.assertIn(want, line)
        for n in self.ALL:
            self.assertIn(n, line)
        out = skypatch.stale_caches(self.game, self.user, False)
        self.assertEqual((out["state"], out["names"], out["newer"]), ("none", [], sorted(self.ALL)))   # (all newer)
        self.assert_unchanged(before)
        self.age(["shaders.d3d12.db"], 3600)
        out = skypatch.stale_caches(self.game, self.user, False)
        self.assertEqual((out["state"], out["names"]), ("may", ["shaders.d3d12.db"]))
        line = skypatch.stale_line(out)
        self.assertIn("delete shaders.d3d12.db in", line)
        self.assertNotIn("shaders.vk.db", line)                     # (only the files that may be stale)
        self.assertEqual(skypatch.stale_line({"state": "none"}), "")
        self.assertEqual(skypatch.stale_line(None), "")
        for rel in (skypatch.SHADER, skypatch.MAIN):
            os.remove(os.path.join(self.game, *rel.split("/")))
        self.assertEqual(skypatch.stale_caches(self.game, self.user, False)["state"], "unknown")
        self.assertEqual(skypatch.stale_caches(None, self.user, False)["state"], "unknown")

    def test_names_in_any_case(self):
        for n in self.ALL:
            os.rename(os.path.join(self.shaders, n), os.path.join(self.shaders, n.upper()))
        os.rename(self.shaders, os.path.join(self.user, "temp", "Shaders"))
        os.rename(os.path.join(self.user, "temp"), os.path.join(self.user, "TEMP"))
        out = skypatch.stale_caches(self.game, self.user, True)
        self.assertEqual(out["state"], "may")
        self.assertEqual(out["names"], sorted(n.upper() for n in self.ALL))
        self.assertEqual(out["folder"], os.path.join(self.user, "TEMP", "Shaders"))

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
        self.assertFalse(os.path.exists(self.user))

    def test_odd_objects_exact_state_read_only_and_never_blocking(self):
        """Links, FIFOs, sockets, hard links, folders, twins where the caches or their folders are: each gives its
        exact state ('unknown' with its reason and the manual step, never passed over as 'none'), nothing is
        opened in the user folder, nothing waits, nothing changes anywhere."""
        for i in range(len(odd_objects(self))):
            case, make, want = odd_objects(self)[i]        # (made afresh: setUp gives a new folder)
            with self.subTest(case=case):
                fifos = make()
                before = snapshot(self._d.name)
                out = self.finishes(skypatch.stale_caches, self.game, self.user, True, unblock=fifos)
                self.assertEqual(out["state"], want)
                if want == "unknown":
                    self.assertTrue(out["why"])
                    line = skypatch.stale_line(out)
                    self.assertIn("could not look", line)
                    self.assertIn(out["why"], line)
                    for n in self.ALL:
                        self.assertIn(n, line)
                self.assert_unchanged(before)
                self.tearDown()
                self.setUp()

    def test_same_on_every_os(self):
        """Windows gets the same hint (no descriptor-relative calls are used for it)."""
        with mock.patch.object(skypatch, "_fd_ok", return_value=False):
            out = skypatch.stale_caches(self.game, self.user, True)
        self.assertEqual(out["state"], "may")

    def test_listing_bounded(self):
        """More than ENTRY_MAX entries: 'unknown', and the listing stops at ENTRY_MAX + 1 entries (never read whole
        first)."""
        for i in range(skypatch.ENTRY_MAX + 50):
            open(os.path.join(self.shaders, f"x{i}"), "w").close()
        real, taken = os.scandir, []

        class Count:
            def __init__(self, it):
                self.it = it

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return self.it.__exit__(*a)

            def __iter__(self):
                for e in self.it:
                    taken.append(e.name)
                    yield e

        with mock.patch.object(skypatch.os, "scandir", lambda p: Count(real(p))):
            out = skypatch.stale_caches(self.game, self.user, True)
        self.assertEqual(out["state"], "unknown")
        self.assertIn("more than", out["why"])
        self.assertLessEqual(len(taken), 2 + 1 + skypatch.ENTRY_MAX + 1)   # (user, temp, then the cap)

    def test_listing_error_is_unknown_not_none(self):
        real = os.scandir

        def scandir(p):
            if os.path.basename(p) == "shaders":
                raise PermissionError(13, "Permission denied", p)
            return real(p)

        with mock.patch.object(skypatch.os, "scandir", scandir):
            out = skypatch.stale_caches(self.game, self.user, True)
        self.assertEqual((out["state"], out["why"]), ("unknown", "Permission denied"))


def odd_objects(t):
    """(case, make, state) triples: each make() puts one odd object into t's user folder and returns the FIFOs it
    made; state is what stale_caches(patched_now=True) must say."""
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

    def socket_at(p):
        import socket
        s = socket.socket(socket.AF_UNIX)
        try:
            s.bind(p)
        finally:
            s.close()

    def case_twins():
        os.makedirs(os.path.join(t.user, "Temp", "shaders"))
        return []

    def shaders_twins():
        os.makedirs(os.path.join(temp, "SHADERS"))
        return []

    def file_twins():
        with open(os.path.join(sh, "SHADERS.DB"), "w") as fh:
            fh.write("twin")
        return []

    db = os.path.join(sh, "shaders.vk.db")
    return [("linked shaders", replace(sh, lambda p: os.symlink(t.elsewhere, p)), "unknown"),
            ("linked temp", replace(temp, linked_temp), "unknown"),
            ("file for shaders", replace(sh, lambda p: open(p, "w").close()), "unknown"),
            ("fifo for shaders", replace(sh, os.mkfifo), "unknown"),
            ("fifo for temp", replace(temp, os.mkfifo), "unknown"),
            ("socket for shaders", replace(sh, socket_at), "unknown"),
            ("linked cache", replace(db, lambda p: os.symlink(ext, p)), "unknown"),
            ("dangling link cache", replace(db, lambda p: os.symlink(os.path.join(t.elsewhere, "none"), p)), "unknown"),
            ("fifo cache", replace(db, os.mkfifo), "unknown"),
            ("socket cache", replace(db, socket_at), "unknown"),
            ("folder cache", replace(db, os.mkdir), "unknown"),
            ("hard link to elsewhere", replace(db, lambda p: os.link(ext, p)), "may"),
            ("hard link inside", replace(db, lambda p: os.link(os.path.join(sh, "shaders.db"), p)), "may"),
            ("folder twins", case_twins, "unknown"),
            ("shaders twins", shaders_twins, "unknown"),
            ("cache twins", file_twins, "unknown")]


class FileCallSpy:
    """Every file call that can change something (os.open/open for writing or creating, rename/replace, remove/
    unlink/rmdir, mkdir/makedirs, utime, chmod/fchmod, truncate/ftruncate, link/symlink, mkfifo/mknod, write) and
    every open at all, with the path each acts on resolved (dir_fd and fd through /proc/self/fd). The real call is
    made after recording."""

    MUTATE = ("rename", "replace", "remove", "unlink", "rmdir", "removedirs", "mkdir", "makedirs", "utime", "chmod",
              "fchmod", "chown", "truncate", "ftruncate", "link", "symlink", "mkfifo", "mknod", "write")
    WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def __init__(self):
        self.mutations, self.opens = [], []

    @staticmethod
    def where(path, dir_fd=None):
        if isinstance(path, int):
            return os.readlink(f"/proc/self/fd/{path}")
        path = os.fsdecode(path)
        if dir_fd is not None and not os.path.isabs(path):
            return os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}"), path)
        return os.path.abspath(path)

    def __enter__(self):
        import builtins
        self._patches = []
        for name in self.MUTATE:
            real = getattr(os, name, None)
            if real is None:
                continue

            def spy(*a, _real=real, _name=name, **k):
                fd = k.get("dir_fd", k.get("src_dir_fd"))
                self.mutations.append((_name, self.where(a[0], fd) if a else None))
                return _real(*a, **k)
            self._patches.append(mock.patch.object(os, name, spy))
        real_open, real_bopen = os.open, builtins.open

        def os_open(path, flags, *a, **k):
            w = self.where(path, k.get("dir_fd"))
            self.opens.append(w)
            if flags & self.WRITE_FLAGS:
                self.mutations.append(("open", w))
            return real_open(path, flags, *a, **k)

        def b_open(file, mode="r", *a, **k):
            w = self.where(file)
            self.opens.append(w)
            if any(c in mode for c in "wax+"):
                self.mutations.append(("open", w))
            return real_bopen(file, mode, *a, **k)
        self._patches += [mock.patch.object(os, "open", os_open), mock.patch.object(builtins, "open", b_open)]
        for x in self._patches:
            x.start()
        return self

    def __exit__(self, *a):
        for x in reversed(self._patches):
            x.stop()


def under(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


@unittest.skipUnless(os.path.isdir("/proc/self/fd"), "resolves descriptors through /proc (Linux)")
class NoUserFolderChangeTest(CacheFixture, unittest.TestCase):
    """The whole invariant (tq259 C0-minus): nothing in the module ever creates, writes, renames or removes anything
    in the user folder outside our own mod folder; the hint opens nothing in it at all. Every file call spied, the
    whole tree compared, in every cache state and with every odd object."""

    def hint_calls(self):
        out = skypatch.stale_caches(self.game, self.user, True)
        skypatch.stale_line(out)
        skypatch.stale_line(skypatch.stale_caches(self.game, self.user, False))
        skypatch.graphics_api(self.user)
        skypatch.game_build(self.game)
        return out

    def check_hint(self):
        before = snapshot(self._d.name)
        with FileCallSpy() as spy:
            self.hint_calls()
        self.assertEqual(spy.mutations, [])
        self.assertEqual([p for p in spy.opens if under(p, self.user)],
                         [os.path.join(self.user, "beamng.log")])     # (the log, read only; never a cache file)
        self.assert_unchanged(before)

    def test_hint_changes_nothing_anywhere(self):
        open(os.path.join(self.user, "beamng.log"), "w").close()
        self.check_hint()
        for i in range(len(odd_objects(self))):
            case, make, _ = odd_objects(self)[i]
            with self.subTest(case=case):
                fifos = make()
                open(os.path.join(self.user, "beamng.log"), "w").close()
                self.finishes(self.check_hint, unblock=fifos)
                self.tearDown()
                self.setUp()

    def test_patch_writes_only_game_backup_and_mod(self):
        for case in ("fresh", "current", "restore", "stock game"):
            with self.subTest(case=case):
                if case == "stock game":
                    with open(os.path.join(self.game, *skypatch.SHADER.split("/")), "w") as fh:
                        fh.write(SHADER)
                for rel in skypatch.OLD_MOD_FILES:          # (the obsolete copies apply() removes: in our mod)
                    p = os.path.join(self.mod, *rel.split("/"))
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    open(p, "w").close()
                user_before = self.user_snapshot()
                with FileCallSpy() as spy:
                    if case == "restore":
                        skypatch.restore(self.game, self.mod)
                    else:
                        skypatch.apply(self.game, self.mod, self.bak)
                self.assertTrue(spy.mutations)
                for what, path in spy.mutations:
                    self.assertTrue(any(under(path, r) for r in (self.game, self.bak, self.mod)), (what, path))
                self.assertEqual(self.user_snapshot(), user_before)

    def test_no_reset_entry_point_anywhere(self):
        """No way to move, rename or delete a cache: the module's API, the launcher's flags and the launcher's every
        use of skypatch."""
        import ast
        for name in dir(skypatch):
            self.assertNotIn("reset", name.lower())
        src = (ROOT / "launcher.py").read_text(encoding="utf-8")
        self.assertNotIn("reset-shader-cache", src)
        self.assertNotIn("reset_shader_cache", src)
        used = {n.attr for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Attribute)
                and isinstance(n.value, ast.Name) and n.value.id == "skypatch"}
        self.assertEqual(used, {"apply", "stale_caches", "stale_line", "game_build", "graphics_api", "_read_regular"})


class SteamReadTest(unittest.TestCase):
    """Codex r259-skypatch #8: Steam's files and the installed mod's tree are read bounded and never wait on a
    FIFO (install.read_text, install._file_digest)."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.d = self._d.name

    def tearDown(self):
        self._d.cleanup()

    finishes = CacheFixture.finishes

    def put(self, rel, data=None, fifo=False):
        p = os.path.join(self.d, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if fifo:
            os.mkfifo(p)
        else:
            with open(p, "wb") as fh:
                fh.write(data)
        return p

    def test_read_text(self):
        p = self.put("a.vdf", b"x\r\ny\rz\n")
        self.assertEqual(install.read_text(p, 100), "x\ny\nz\n")
        self.assertEqual(install.read_text(p, 7), "x\ny\nz\n")                # (exactly the bound)
        with self.assertRaises(OSError):
            install.read_text(p, 6)                                         # (over: never cut short)
        f = self.put("f.vdf", fifo=True)
        os.symlink(f, os.path.join(self.d, "l.vdf"))
        for bad in (f, os.path.join(self.d, "l.vdf"), self.d):
            with self.subTest(bad=bad):
                with self.assertRaises(OSError):
                    self.finishes(install.read_text, bad, 100, unblock=[f])

    def test_steam_roots_libraryfolders_fifo_or_oversize(self):
        root = os.path.join(self.d, "home", ".steam", "steam")
        lib = os.path.join(self.d, "lib")
        os.makedirs(lib)
        vdf = "steamapps/libraryfolders.vdf"
        rel = "home/.steam/steam/" + vdf
        with mock.patch.object(install, "homes", return_value=[os.path.join(self.d, "home")]):
            self.put(rel, ('"path"\t\t"%s"\n' % lib).encode())
            self.assertEqual(install._steam_roots(), [root, lib])
            os.remove(os.path.join(self.d, *rel.split("/")))
            f = self.put(rel, fifo=True)
            self.assertEqual(self.finishes(install._steam_roots, unblock=[f]), [root])
            os.remove(f)
            self.put(rel, ('"path"\t\t"%s"\n' % lib).encode() + b" " * install.LIBS_MAX)
            self.assertEqual(install._steam_roots(), [root])

    def test_steam_config_fifo(self):
        import launcher
        root = os.path.join(self.d, "steam")
        f = self.put("steam/config/config.vdf", fifo=True)
        with mock.patch.object(install, "_steam_roots", return_value=[root]):
            self.assertIsNone(self.finishes(launcher.steam_launch_options, unblock=[f]))
            self.assertIsNone(self.finishes(launcher.steam_compat_tool, unblock=[f]))

    def test_tree_hash_streams_and_never_waits(self):
        import hashlib
        tree = os.path.join(self.d, "mod")
        self.put("mod/a.lua", b"a")
        self.put("mod/sub/big.bin", b"b" * (3 << 20))
        h = hashlib.sha256()                                    # (the same value the whole-file read gave)
        for rel, data in (("a.lua", b"a"), ("sub/big.bin", b"b" * (3 << 20))):
            h.update(rel.encode())
            h.update(hashlib.sha256(data).digest())
        real, sizes = os.read, []

        def read(fd, n):
            sizes.append(n)
            return real(fd, n)

        with mock.patch.object(install.os, "read", read):
            self.assertEqual(install.tree_hash(tree), h.hexdigest())
        self.assertLessEqual(max(sizes), 1 << 20)
        f = self.put("mod/sub/pipe.lua", fifo=True)
        self.assertNotEqual(self.finishes(install.tree_hash, tree, unblock=[f]), h.hexdigest())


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
        user_before = self.user_snapshot()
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
        self.assertEqual(self.user_snapshot(), user_before)             # (never the user folder but our mod)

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

    def test_proton_manifest_unreadable_or_cut_short_is_not_guessed(self):
        """Codex r259-skypatch #6: only a missing manifest is 'not in this library'; one that cannot be read, or that
        fills the read's bound (cut short), makes the copy unknown, not the other library's."""
        import install
        import launcher
        libs, native = self.proton_libs()
        win = os.path.join(libs[1], "steamapps", "common", "BeamNG.drive")
        self.manifest(libs[1])
        real = skypatch._read_regular
        third = os.path.join(libs[2], "steamapps", "appmanifest_%s.acf" % launcher.APP_ID)

        def read(path, *a, **k):
            if path == third:
                raise PermissionError(13, "Permission denied", path)
            return real(path, *a, **k)

        with mock.patch.object(launcher.os, "name", "posix"), \
                mock.patch.object(install, "_steam_roots", return_value=libs):
            self.assertEqual(launcher.proton_game_dir(), win)
            with mock.patch.object(skypatch, "_read_regular", read):
                self.assertIsNone(launcher.proton_game_dir())                   # (unreadable: not 'absent')
            os.makedirs(os.path.join(libs[2], "steamapps", "appmanifest_%s.acf" % launcher.APP_ID))
            self.assertIsNone(launcher.proton_game_dir())                       # (a folder in the way)
            os.rmdir(third)
            self.manifest(libs[1], '"AppState"\n{\n\t"installdir"\t\t"BeamNG.drive"\n}\n' + " " * (1 << 16))
            self.assertIsNone(launcher.proton_game_dir())                       # (cut short at the bound)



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
