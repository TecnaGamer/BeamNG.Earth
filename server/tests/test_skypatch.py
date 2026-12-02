"""skypatch.py: the sky's haze from above the atmosphere, patched from the game's own shader into the installed mod."""
import os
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


class CacheTest(unittest.TestCase):
    def test_patch_sets_the_shader_cache_aside(self):
        with tempfile.TemporaryDirectory() as d:
            game, mod, bak, user = (os.path.join(d, n) for n in ("game", "mod", "bak", "user"))
            src = os.path.join(game, *skypatch.SHADER.split("/"))
            os.makedirs(os.path.dirname(src))
            with open(src, "w") as fh:
                fh.write(SHADER)
            with open(os.path.join(game, *skypatch.MAIN.split("/")), "w") as fh:
                fh.write("x\n")
            db = os.path.join(user, "temp", "shaders", "shaders.vk.db")
            os.makedirs(os.path.dirname(db))
            with open(db, "w") as fh:
                fh.write("old")
            self.assertEqual(skypatch.apply(game, mod, bak, user), "patched")
            self.assertFalse(os.path.exists(db))
            self.assertTrue(os.path.exists(db + ".bnge-old"))
            with open(db, "w") as fh:
                fh.write("new")
            self.assertEqual(skypatch.apply(game, mod, bak, user), "current")
            self.assertTrue(os.path.exists(db))            # (patched already: the cache is the patched one)



class FakeWinApi:
    """skypatch._WinApi (NtCreateFile relative to a held handle, FILE_OPEN_REPARSE_POINT; the listing and the rename
    through handles) played on POSIX descriptors, so _NtDir's logic runs on a real folder here. The Win32 calls
    themselves are only mock-tested: there is no Windows run in these tests."""

    DIR, REPARSE = 0x10, 0x400
    reparse_names = ()                  # (names reported as reparse points: a junction in place)

    def __init__(self):
        self.where = {}

    def open_root(self, path):
        return os.open(path, os.O_RDONLY | os.O_DIRECTORY)

    def open_at(self, dir_h, name, directory=None, delete=False):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | (os.O_DIRECTORY if directory else 0), dir_fd=dir_h)
        except OSError as e:
            import errno
            if e.errno not in (errno.ELOOP, errno.ENOTDIR):
                raise
            if not stat_islnk(os.stat(name, dir_fd=dir_h, follow_symlinks=False)):
                raise
            if directory:               # (Windows opens a directory link itself; a file link is not a folder)
                if not os.path.isdir(os.path.join(f"/proc/self/fd/{dir_h}", name)):
                    raise NotADirectoryError(errno.ENOTDIR, "not a folder", name)
            fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=dir_h)     # (the link itself, as Windows does)
        st = os.fstat(fd)
        if directory is False and stat_isdir(st):
            os.close(fd)
            raise IsADirectoryError(21, "a folder", name)
        self.where[fd] = (dir_h, name)
        return fd

    def info(self, h):
        st = os.fstat(h)
        attrs = (self.DIR if stat_isdir(st) else 0) | (self.REPARSE if stat_islnk(st) else 0)
        if self.where.get(h, (None, None))[1] in self.reparse_names:
            attrs |= self.REPARSE
        return attrs, (st.st_dev, st.st_ino)

    def listdir(self, h):
        out = []
        for n in os.listdir(h):
            st = os.stat(n, dir_fd=h, follow_symlinks=False)
            attrs = (self.DIR if stat_isdir(st) else 0) | (self.REPARSE if stat_islnk(st) else 0)
            out.append((n, attrs | (self.REPARSE if n in self.reparse_names else 0)))
        return out

    def rename_at(self, h, dir_h, new_name):
        src_dir, name = self.where[h]
        os.replace(name, new_name, src_dir_fd=src_dir, dst_dir_fd=dir_h)

    def close(self, h):
        self.where.pop(h, None)
        os.close(h)


def stat_isdir(st):
    import stat
    return stat.S_ISDIR(st.st_mode)


def stat_islnk(st):
    import stat
    return stat.S_ISLNK(st.st_mode)

class CacheFixture:
    """A game patched on the old logic, a user folder with every graphics API's cache, an old-style marker."""

    ALL = ("shaders.db", "shaders.d3d12.db", "pipelinecache.d3d12.db", "shaders.vk.db", "pipelinecache.vk.db")

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        d = self._d.name
        self.game, self.mod, self.bak, self.user = (os.path.join(d, n) for n in ("game", "mod", "bak", "user"))
        src = os.path.join(self.game, *skypatch.SHADER.split("/"))
        os.makedirs(os.path.dirname(src))
        with open(src, "w") as fh:
            fh.write(skypatch.patched(SHADER))      # (patched on the old logic already: only the vk dbs were moved)
        with open(os.path.join(self.game, *skypatch.MAIN.split("/")), "w") as fh:
            fh.write(skypatch.MAIN_MARK + "x\n")
        with open(os.path.join(self.game, "integrity.json"), "w") as fh:
            fh.write('{"buildinfo": "buildbot 1 on GitLab", "integritydata": [], "version": "0.40.6.0"}')
        self.shaders = os.path.join(self.user, "temp", "shaders")
        os.makedirs(self.shaders)
        os.makedirs(self.bak)
        with open(os.path.join(self.bak, "cache-reset"), "w") as fh:    # (an old-style marker: not ours)
            fh.write("done\n")
        self.fill("old")
        self.real_win_api = getattr(skypatch, "_win_api", None)
        if hasattr(skypatch, "_win_api"):           # (the Windows mode (_fd_ok False) on a fake of its calls)
            p = mock.patch.object(skypatch, "_win_api", FakeWinApi)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self._d.cleanup()

    def fill(self, text):
        for n in self.ALL:
            with open(os.path.join(self.shaders, n), "w") as fh:
                fh.write(text)

    def names(self):
        return sorted(os.listdir(self.shaders))


class AllCachesTest(CacheFixture, unittest.TestCase):
    """tq249: the compiled-shader caches of every graphics API set aside once per patched sky (a stale
    shaders.d3d12.db kept the unpatched camera volume: objects black above the atmosphere on D3D12)."""

    def test_every_api_set_aside_once(self):
        cache = {}
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache), "current")
        self.assertEqual(cache["state"], "reset")
        self.assertEqual(sorted(cache["moved"]), sorted(self.ALL))
        self.assertEqual(self.names(), sorted(n + ".bnge-old" for n in self.ALL))
        self.assertTrue(os.path.isfile(os.path.join(self.bak, skypatch.RESET_MARKER)))
        self.fill("new")                            # (the game built them again from the patched shaders)
        cache = {}
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache), "current")
        self.assertEqual(cache["state"], "done")    # second start: nothing moved
        self.assertEqual(len(self.names()), 10)
        with open(os.path.join(self.shaders, "shaders.d3d12.db")) as fh:
            self.assertEqual(fh.read(), "new")

    def test_backups_not_accumulated(self):
        skypatch.apply(self.game, self.mod, self.bak, self.user)
        self.fill("new")
        os.remove(os.path.join(self.bak, skypatch.RESET_MARKER))    # (as after a game update: a new key)
        skypatch.apply(self.game, self.mod, self.bak, self.user)
        self.assertEqual(self.names(), sorted(n + ".bnge-old" for n in self.ALL))
        with open(os.path.join(self.shaders, "shaders.db.bnge-old")) as fh:
            self.assertEqual(fh.read(), "new")      # one generation: the newer copy replaced the older

    def test_game_update_resets_again(self):
        skypatch.apply(self.game, self.mod, self.bak, self.user)
        self.fill("new")
        with open(os.path.join(self.game, "integrity.json"), "w") as fh:
            fh.write('{"buildinfo": "buildbot 2 on GitLab", "integritydata": [], "version": "0.40.7.0"}')
        cache = {}
        skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        self.assertEqual(cache["state"], "reset")

    def test_locked_file_leaves_no_marker_and_is_reported(self):
        real = os.replace
        locked = os.path.join(self.shaders, "shaders.d3d12.db")

        def replace(a, b, **kw):      # (POSIX: names relative to the folder's descriptor)
            if os.path.basename(a) == os.path.basename(locked):
                raise PermissionError(32, "The process cannot access the file", a)
            return real(a, b, **kw)

        cache = {}
        with mock.patch.object(skypatch.os, "replace", side_effect=replace):
            skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        self.assertEqual(cache["state"], "failed")
        self.assertEqual([n for n, _ in cache["failed"]], ["shaders.d3d12.db"])
        self.assertFalse(os.path.exists(os.path.join(self.bak, skypatch.RESET_MARKER)))
        self.assertIn("shaders.d3d12.db", skypatch.cache_line(cache))
        cache = {}                                  # the next start retries (the file free again)
        skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        self.assertEqual(cache["state"], "reset")
        self.assertEqual(cache["moved"], ["shaders.d3d12.db"])
        self.assertTrue(os.path.isfile(os.path.join(self.bak, skypatch.RESET_MARKER)))

    def test_game_running_nothing_happens(self):
        cache = {}
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak, self.user, game_running=True, cache=cache),
                         "current")
        self.assertEqual(cache["state"], "running")
        self.assertEqual(self.names(), sorted(self.ALL))
        self.assertFalse(os.path.exists(os.path.join(self.bak, skypatch.RESET_MARKER)))

    def test_restore_resets_the_marker(self):
        skypatch.apply(self.game, self.mod, self.bak, self.user)
        self.assertTrue(os.path.isfile(os.path.join(self.bak, skypatch.RESET_MARKER)))
        self.fill("patched build")
        self.assertEqual(skypatch.restore(self.game, self.mod, self.user, backup_dir=self.bak), "restored")
        self.assertFalse(os.path.exists(os.path.join(self.bak, skypatch.RESET_MARKER)))
        self.assertEqual(self.names(), sorted(n + ".bnge-old" for n in self.ALL))

    def test_only_temp_shaders_touched(self):
        other = os.path.join(self.user, "temp", "shaders.db")      # (same name, outside temp/shaders)
        with open(other, "w") as fh:
            fh.write("x")
        sub = os.path.join(self.shaders, "sub")
        os.makedirs(sub)
        with open(os.path.join(sub, "shaders.db"), "w") as fh:
            fh.write("x")
        skypatch.apply(self.game, self.mod, self.bak, self.user)
        self.assertTrue(os.path.isfile(other))
        self.assertTrue(os.path.isfile(os.path.join(sub, "shaders.db")))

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
        """Codex r249b P2: a malformed long line of repeated device prefixes is parsed in linear time (the regex
        rescanned the rest of the line for each prefix: seconds on the launcher's start path)."""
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

    def test_user_dir_key_is_case_blind_on_windows(self):
        import ntpath
        self.assertEqual(skypatch._norm_dir("C:\\Users\\A\\BeamNG\\", ntpath),
                         skypatch._norm_dir("c:/users/a/beamng", ntpath))


class LinkTest(CacheFixture, unittest.TestCase):
    """Codex r249a P1: the set-aside never leaves <user>/temp/shaders through a link (a symlink, a Windows junction)
    at temp, at shaders or at a cache file, never renames a name outside the known cache files, and the marker's
    write never opens an existing file or link."""

    def outside(self):
        out = os.path.join(self._d.name, "outside")
        os.makedirs(out, exist_ok=True)
        for n in self.ALL:
            with open(os.path.join(out, n), "w") as fh:
                fh.write("precious")
        return out

    def untouched(self, out):
        self.assertEqual(sorted(os.listdir(out)), sorted(self.ALL))
        for n in self.ALL:
            with open(os.path.join(out, n)) as fh:
                self.assertEqual(fh.read(), "precious")

    def no_marker(self):
        self.assertFalse(os.path.exists(os.path.join(self.bak, skypatch.RESET_MARKER)))

    def test_linked_shaders_dir_refused(self):
        out = self.outside()
        os.rename(self.shaders, self.shaders + ".real")
        os.symlink(out, self.shaders)
        cache = {}
        skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        self.untouched(out)
        self.assertEqual(cache["state"], "failed")
        self.assertIn("temp/shaders", skypatch.cache_line(cache))
        self.no_marker()

    def test_linked_temp_refused(self):
        out = self.outside()
        outer = os.path.join(self._d.name, "outer")
        os.makedirs(outer)
        os.rename(out, os.path.join(outer, "shaders"))
        temp = os.path.join(self.user, "temp")
        os.rename(temp, temp + ".real")
        os.symlink(outer, temp)
        cache = {}
        skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        self.untouched(os.path.join(outer, "shaders"))
        self.assertEqual(cache["state"], "failed")
        self.no_marker()

    def test_linked_cache_file_left_alone(self):
        out = self.outside()
        link = os.path.join(self.shaders, "shaders.vk.db")
        os.remove(link)
        os.symlink(os.path.join(out, "shaders.vk.db"), link)
        cache = {}
        skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        self.untouched(out)
        self.assertTrue(os.path.islink(link))
        self.assertIn("shaders.vk.db", [n for n, _ in cache["failed"]])
        self.no_marker()

    def test_link_swapped_in_after_the_listing(self):
        """The folder replaced by a link between the listing and the renames (a race): the renames stay in the
        folder that was checked (POSIX: bound to its open descriptor) or stop (Windows: pinned, checked again)."""
        out = self.outside()
        real_listdir = os.listdir
        shaders = self.shaders

        def listdir(p="."):
            names = real_listdir(p)
            if not os.path.islink(shaders):
                os.rename(shaders, shaders + ".moved")
                os.symlink(out, shaders)
            return names

        for fd_mode in (True, False):
            with self.subTest(fd_mode=fd_mode):
                with mock.patch.object(skypatch.os, "listdir", side_effect=listdir), \
                        mock.patch.object(skypatch, "_fd_ok", return_value=fd_mode):
                    moved, failed = skypatch.refresh_cache(self.user)
                self.untouched(out)
                # (bound to the folder that was opened, its descriptor or handle: renamed there; the swap seen when
                # the tree is walked again: not certified)
                self.assertEqual((sorted(moved), [n for n, _ in failed]), (sorted(self.ALL), ["temp/shaders"]))
                self.assertTrue(os.path.isfile(os.path.join(shaders + ".moved", "shaders.db.bnge-old")))
                for n in os.listdir(shaders + ".moved"):
                    os.rename(os.path.join(shaders + ".moved", n),
                              os.path.join(shaders + ".moved", n.replace(skypatch.OLD_SUFFIX, "")))
                os.remove(shaders)
                os.rename(shaders + ".moved", shaders)
                self.fill("old")

    def test_junction_refused_without_dir_fd(self):
        """Windows: no dir_fd; a junction is a reparse point that is not a symlink (its attributes, read through the
        handle opened with FILE_OPEN_REPARSE_POINT)."""
        class Junction(FakeWinApi):
            reparse_names = ("shaders",)

        with mock.patch.object(skypatch, "_fd_ok", return_value=False), \
                mock.patch.object(skypatch, "_win_api", Junction):
            moved, failed = skypatch.refresh_cache(self.user)
        self.assertEqual(moved, [])
        self.assertEqual([n for n, _ in failed], ["temp/shaders"])
        self.assertEqual(self.names(), sorted(self.ALL))

    def test_links_refused_in_windows_mode(self):
        """The link cases above through the Windows mode's handle calls (mock-tested: played on POSIX)."""
        with mock.patch.object(skypatch, "_fd_ok", return_value=False):
            for case in (self.test_linked_cache_file_left_alone, self.test_linked_shaders_dir_refused):
                with self.subTest(case=case.__name__):
                    case()

    def test_no_safe_rename_refused_elsewhere(self):
        if os.name == "nt":
            self.skipTest("Windows has the handle calls")
        with mock.patch.object(skypatch, "_fd_ok", return_value=False), \
                mock.patch.object(skypatch, "_win_api", self.real_win_api):
            moved, failed = skypatch.refresh_cache(self.user)
        self.assertEqual((moved, [n for n, _ in failed]), ([], ["temp/shaders"]))

    def test_reparse_change_between_check_and_rename(self):
        """Codex r249b P1 #1: shaders turned into a junction in place after the last check (FILE_WRITE_ATTRIBUTES is
        outside the share check): the Windows mode renames through the held handles (NtCreateFile relative to the
        shaders handle, FileRenameInformation with that RootDirectory), never by a path that resolves again."""
        out = self.outside()
        shaders = self.shaders
        real = os.replace

        def replace(a, b, **k):
            if not os.path.islink(shaders):             # (right before the first rename: a link at its name)
                os.rename(shaders, shaders + ".moved")
                os.symlink(out, shaders)
            return real(a, b, **k)

        with mock.patch.object(skypatch, "_fd_ok", return_value=False), \
                mock.patch.object(skypatch.os, "replace", side_effect=replace):
            moved, failed = skypatch.refresh_cache(self.user)
        self.untouched(out)
        self.assertEqual(sorted(moved), sorted(self.ALL))       # (renamed in the folder that was opened)
        self.assertTrue(os.path.isfile(os.path.join(shaders + ".moved", "shaders.db" + skypatch.OLD_SUFFIX)))
        self.assertEqual([n for n, _ in failed], ["temp/shaders"])      # (the change seen: not certified)

    def test_cache_name_casing(self):
        """Codex r249b P2: Windows finds Shaders.D3D12.db under the lowercase name (and Wine / Proton too): matched
        without regard to case, renamed under its own spelling."""
        os.rename(os.path.join(self.shaders, "shaders.d3d12.db"), os.path.join(self.shaders, "Shaders.D3D12.db"))
        for fd_mode in (True, False):
            with self.subTest(fd_mode=fd_mode), mock.patch.object(skypatch, "_fd_ok", return_value=fd_mode):
                moved, failed = skypatch.refresh_cache(self.user)
                self.assertIn("Shaders.D3D12.db", moved)
                self.assertEqual(failed, [])
                self.assertIn("Shaders.D3D12.db" + skypatch.OLD_SUFFIX, self.names())
                self.assertNotIn("Shaders.D3D12.db", self.names())
                self.fill("old")
                os.rename(os.path.join(self.shaders, "shaders.d3d12.db"),
                          os.path.join(self.shaders, "Shaders.D3D12.db"))

    @unittest.skipIf(os.name != "posix", "symlinks")
    def test_user_folder_alias_one_reset(self):
        """Another spelling of the same user folder (an 8.3 name on Windows; a link here): one key and one profile,
        both from the folder resolved once - no reset again."""
        alias = os.path.join(self._d.name, "alias")
        os.symlink(self.user, alias)
        cache = {}
        skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        self.assertEqual(cache["state"], "reset")
        cache = {}
        skypatch.apply(self.game, self.mod, self.bak, alias, cache=cache)
        self.assertEqual(cache["state"], "done")
        self.assertEqual(skypatch.cache_key(self.game), skypatch.cache_key(self.game))

    def test_descriptor_mode_on_posix(self):
        if os.name == "posix":
            self.assertTrue(skypatch._fd_ok())

    def test_path_mode_moves_plain_files(self):
        with mock.patch.object(skypatch, "_fd_ok", return_value=False):
            moved, failed = skypatch.refresh_cache(self.user)
        self.assertEqual((sorted(moved), failed), (sorted(self.ALL), []))

    def test_only_known_names_renamed(self):
        for n in ("future.db", "notes.txt"):
            with open(os.path.join(self.shaders, n), "w") as fh:
                fh.write("x")
        moved, failed = skypatch.refresh_cache(self.user)
        self.assertEqual(sorted(moved), sorted(self.ALL))
        self.assertTrue(os.path.isfile(os.path.join(self.shaders, "future.db")))

    def test_old_copy_slot_not_a_file(self):
        os.makedirs(os.path.join(self.shaders, "shaders.db" + skypatch.OLD_SUFFIX))
        moved, failed = skypatch.refresh_cache(self.user)
        self.assertEqual([n for n, _ in failed], ["shaders.db"])
        self.assertTrue(os.path.isfile(os.path.join(self.shaders, "shaders.db")))

    def test_marker_temp_link_not_written_through(self):
        victim = os.path.join(self._d.name, "victim")
        with open(victim, "w") as fh:
            fh.write("precious")
        os.symlink(victim, os.path.join(self.bak, skypatch.RESET_MARKER + ".bnge-tmp"))
        cache = {}
        skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        self.assertEqual(cache["state"], "reset")
        with open(victim) as fh:
            self.assertEqual(fh.read(), "precious")



class TreeIdentityTest(CacheFixture, unittest.TestCase):
    """Codex r249b P1 #2: the scan, the renames and the marker are bound to one user tree: the folder resolved once,
    the marker naming the tree that was scanned (its identity kept in the marker), and a shaders folder moved aside
    and replaced during the set-aside never certified."""

    def marker(self):
        return os.path.exists(os.path.join(self.bak, skypatch.RESET_MARKER))

    def state(self, user):
        cache = {}
        skypatch.apply(self.game, self.mod, self.bak, user, cache=cache)
        return cache

    def other_tree(self, name):
        other = os.path.join(self._d.name, name)
        os.makedirs(os.path.join(other, "temp", "shaders"))
        for n in self.ALL:
            with open(os.path.join(other, "temp", "shaders", n), "w") as fh:
                fh.write("stale " + name)
        return other

    def test_shaders_replaced_during_the_scan_not_certified(self):
        real = os.listdir
        shaders = self.shaders
        done = []

        def listdir(p="."):
            names = real(p)
            if not done:                        # (moved aside, a new folder with stale caches in its place)
                done.append(1)
                os.rename(shaders, shaders + ".moved")
                os.makedirs(shaders)
                for n in self.ALL:
                    with open(os.path.join(shaders, n), "w") as fh:
                        fh.write("stale")
            return names

        for fd_mode in (True, False):
            with self.subTest(fd_mode=fd_mode):
                done.clear()
                if self.marker():
                    os.remove(os.path.join(self.bak, skypatch.RESET_MARKER))
                with mock.patch.object(skypatch.os, "listdir", side_effect=listdir), \
                        mock.patch.object(skypatch, "_fd_ok", return_value=fd_mode):
                    cache = self.state(self.user)
                self.assertNotEqual(cache["state"], "reset")
                self.assertFalse(self.marker())
                import shutil
                shutil.rmtree(shaders + ".moved", ignore_errors=True)

    @unittest.skipIf(os.name != "posix", "symlinks")
    def test_root_alias_repointed_during_the_scan(self):
        a, b = self.user, self.other_tree("userB")
        link = os.path.join(self._d.name, "userlink")
        os.symlink(a, link)
        real = os.listdir
        done = []

        def listdir(p="."):
            names = real(p)
            if not done:                        # (the configured folder now names another tree)
                done.append(1)
                os.remove(link)
                os.symlink(b, link)
            return names

        with mock.patch.object(skypatch.os, "listdir", side_effect=listdir):
            self.state(link)
        cache = self.state(link)                # (tree B was never set aside: not "done")
        self.assertEqual(cache["state"], "reset")
        self.assertEqual(len(cache["moved"]), len(self.ALL))

    def test_missing_user_folder_not_certified(self):
        for fd_mode in (True, False):
            with self.subTest(fd_mode=fd_mode), mock.patch.object(skypatch, "_fd_ok", return_value=fd_mode):
                cache = self.state(os.path.join(self._d.name, "nowhere"))
                self.assertEqual(cache["state"], "failed")
                self.assertFalse(self.marker())

    def test_user_folder_replaced_after_a_reset(self):
        self.assertEqual(self.state(self.user)["state"], "reset")
        os.rename(self.user, self.user + ".old")
        self.other_tree("user")                 # (a restored backup: the same path, another tree, stale caches)
        cache = self.state(self.user)
        self.assertEqual(cache["state"], "reset")
        self.assertEqual(len(cache["moved"]), len(self.ALL))


class WinLayoutTest(unittest.TestCase):
    """The Windows mode's buffers, checked off Windows (the calls themselves are not run here)."""

    def test_rename_info_layout(self):
        import ctypes
        import struct
        ptr = ctypes.sizeof(ctypes.c_void_p)
        buf = skypatch._rename_info(0x1234, "shaders.db.bnge-old")
        self.assertEqual(buf.raw[0], 1)                                 # ReplaceIfExists
        self.assertEqual(struct.unpack_from("Q" if ptr == 8 else "I", buf, ptr)[0], 0x1234)    # RootDirectory
        n = len("shaders.db.bnge-old") * 2
        self.assertEqual(struct.unpack_from("I", buf, 2 * ptr)[0], n)
        self.assertEqual(buf.raw[2 * ptr + 4:2 * ptr + 4 + n].decode("utf-16-le"), "shaders.db.bnge-old")

    def test_full_dir_info_parse(self):
        import struct

        def entry(name, attrs, last=False):
            raw = name.encode("utf-16-le")
            size = (68 + len(raw) + 7) & ~7
            b = bytearray(size)
            struct.pack_into("I", b, 0, 0 if last else size)
            struct.pack_into("II", b, 56, attrs, len(raw))
            b[68:68 + len(raw)] = raw
            return bytes(b)

        raw = entry(".", 0x10) + entry("Shaders.D3D12.db", 0x20) + entry("j", 0x410, last=True) + b"\0" * 64
        self.assertEqual(skypatch._parse_full_dir_info(raw), [("Shaders.D3D12.db", 0x20), ("j", 0x410)])

    def test_nt_errors(self):
        self.assertIsInstance(skypatch._nt_error(-0x3fffffcc, "x"), FileNotFoundError)      # 0xC0000034
        self.assertIsInstance(skypatch._nt_error(0xC0000043, "x"), PermissionError)
        self.assertIsInstance(skypatch._nt_error(0xC0000103, "x"), NotADirectoryError)
        self.assertEqual(type(skypatch._nt_error(0xC0000001, "x")), OSError)

class ScanErrorTest(CacheFixture, unittest.TestCase):
    """Codex r249a P1: a listing or stat that fails is not "no caches": reported, the reset left pending (no
    marker); only a folder confirmed absent or empty counts as done."""

    def marker(self):
        return os.path.exists(os.path.join(self.bak, skypatch.RESET_MARKER))

    def test_listing_error_leaves_reset_pending(self):
        real = os.listdir

        def listdir(p="."):
            if isinstance(p, int) or os.path.basename(str(p)) == "shaders":
                raise PermissionError(13, "Permission denied", "shaders")
            return real(p)

        for fd_mode in (True, False):
            with self.subTest(fd_mode=fd_mode):
                cache = {}
                with mock.patch.object(skypatch.os, "listdir", side_effect=listdir), \
                        mock.patch.object(skypatch, "_fd_ok", return_value=fd_mode):
                    skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
                self.assertEqual(cache["state"], "failed")
                self.assertEqual([n for n, _ in cache["failed"]], ["temp/shaders"])
                self.assertFalse(self.marker())
                self.assertEqual(self.names(), sorted(self.ALL))

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "needs a non-root POSIX user")
    def test_unreadable_folder_leaves_reset_pending(self):
        os.chmod(self.shaders, 0)
        try:
            cache = {}
            skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        finally:
            os.chmod(self.shaders, 0o755)
        self.assertEqual(cache["state"], "failed")
        self.assertFalse(self.marker())
        self.assertIn("temp/shaders", skypatch.cache_line(cache))

    def test_entry_stat_error_reported(self):
        real = skypatch._FdDir.lstat

        def lstat(d, name):
            if name == "shaders.vk.db":
                raise PermissionError(13, "Permission denied", name)
            return real(d, name)

        cache = {}
        with mock.patch.object(skypatch._FdDir, "lstat", lstat):
            skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        self.assertEqual(cache["state"], "failed")
        self.assertEqual([n for n, _ in cache["failed"]], ["shaders.vk.db"])
        self.assertFalse(self.marker())

    def test_absent_folder_is_done(self):
        for n in self.ALL:
            os.remove(os.path.join(self.shaders, n))
        os.rmdir(self.shaders)
        cache = {}
        skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        self.assertEqual((cache["state"], cache["failed"]), ("reset", []))
        self.assertTrue(self.marker())


class RunningTest(CacheFixture, unittest.TestCase):
    """Codex r249a P1: the launcher's game check is old by the time the caches are touched (a prompt, the mod
    install in between): asked again right before the renames (an unknown answer, a failed process query, defers)
    and again before the marker (a game started meanwhile may write its stale cache back: retried)."""

    def marker(self):
        return os.path.exists(os.path.join(self.bak, skypatch.RESET_MARKER))

    def run_apply(self, answers):
        calls = list(answers)               # (asked after the listing, before each rename, before the last listing;
                                            # the last answer repeats)
        cache = {}
        state = skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache,
                               still_running=lambda: calls.pop(0) if len(calls) > 1 else calls[0])
        return state, cache

    def test_started_before_the_renames_defers(self):
        for answer in (True, None):         # (None: the process query failed: not "closed")
            with self.subTest(answer=answer):
                state, cache = self.run_apply([answer])
                self.assertEqual(cache["state"], "running")
                self.assertEqual(self.names(), sorted(self.ALL))
                self.assertFalse(self.marker())

    def test_started_during_the_renames_no_marker(self):
        state, cache = self.run_apply([False, True])
        self.assertEqual(cache["state"], "running")
        self.assertEqual(len(cache["moved"]), 1)       # (stopped right before the second rename)
        self.assertFalse(self.marker())
        self.fill("stale")                  # (the game wrote its cache back at exit: the next start sets it aside)
        state, cache = self.run_apply([False, False])
        self.assertEqual(cache["state"], "reset")
        self.assertTrue(self.marker())

    def test_closed_throughout_resets(self):
        state, cache = self.run_apply([False, False])
        self.assertEqual(cache["state"], "reset")
        self.assertTrue(self.marker())

    def test_running_at_start_patches_then_resets_next_closed_start(self):
        """The shader write while the game runs is a whole-file os.replace (the game reads the old or the new text);
        the caches wait for a closed start."""
        with open(os.path.join(self.game, *skypatch.SHADER.split("/")), "w") as fh:
            fh.write(SHADER)
        cache = {}
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak, self.user, game_running=True, cache=cache),
                         "patched")
        self.assertEqual((cache["state"], self.names()), ("running", sorted(self.ALL)))
        cache = {}
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache), "current")
        self.assertEqual(cache["state"], "reset")



class RunningOrderTest(CacheFixture, unittest.TestCase):
    """Codex r249b P1 #4: the game is asked about only after the folder's listing and checks (a game started during
    the scan is seen), again right before each rename, and the folder is listed once more before the marker: a game
    that started, wrote its cache and exited between two closed answers leaves the reset pending."""

    def marker(self):
        return os.path.exists(os.path.join(self.bak, skypatch.RESET_MARKER))

    def test_first_question_after_the_listing(self):
        events = []
        real = os.listdir

        def listdir(p="."):
            events.append("list")
            return real(p)

        def still():
            events.append("ask")
            return False

        cache = {}
        with mock.patch.object(skypatch.os, "listdir", side_effect=listdir):
            skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache, still_running=still)
        self.assertEqual(cache["state"], "reset")
        self.assertIn("list", events)
        self.assertLess(events.index("list"), events.index("ask"))

    def test_asked_before_each_rename(self):
        n = {"asks": 0}

        def still():                        # (closed after the snapshot and for two renames, then started)
            n["asks"] += 1
            return n["asks"] > 2

        cache = {}
        skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache, still_running=still)
        self.assertEqual(cache["state"], "running")
        self.assertEqual(len(cache["moved"]), 2)
        self.assertEqual(len([x for x in self.names() if x in self.ALL]), 3)     # (the rest left for the game)
        self.assertFalse(self.marker())

    def test_cache_written_back_between_closed_answers(self):
        real = os.replace
        shaders = self.shaders

        def replace(a, b, **k):
            real(a, b, **k)
            if str(a).endswith("shaders.vk.db"):        # (a game started, wrote its old build, exited meanwhile)
                with open(os.path.join(shaders, "shaders.db"), "w") as fh:
                    fh.write("stale")

        cache = {}
        with mock.patch.object(skypatch.os, "replace", side_effect=replace):
            skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache, still_running=lambda: False)
        self.assertNotEqual(cache["state"], "reset")
        self.assertFalse(self.marker())
        self.assertIn("shaders.db", [n for n, _ in cache["failed"]])

@unittest.skipIf(not hasattr(os, "mkfifo"), "needs FIFOs")
class BoundedReadTest(CacheFixture, unittest.TestCase):
    """Codex r249a P1: the launcher's reads (the game's log, integrity.json, the marker, the shaders hashed for the
    key) never block on a FIFO and never read without a bound; the renderer line found past the log's first MiB."""

    def finishes(self, fifo, fn, *a, **k):
        import threading
        box = []
        t = threading.Thread(target=lambda: box.append(fn(*a, **k)), daemon=True)
        t.start()
        t.join(5)
        if t.is_alive():                    # (unblock the reader so the run can end)
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            t.join(5)
            self.fail(f"{fn.__name__} blocked on the FIFO {os.path.basename(fifo)}")
        return box[0]

    def fifo(self, path):
        if os.path.exists(path):
            os.remove(path)
        os.mkfifo(path)
        return path

    def test_fifo_log(self):
        f = self.fifo(os.path.join(self.user, "beamng.log"))
        self.assertEqual(self.finishes(f, skypatch.graphics_api, self.user), "unknown")

    def test_fifo_integrity(self):
        f = self.fifo(os.path.join(self.game, "integrity.json"))
        self.assertEqual(self.finishes(f, skypatch.game_build, self.game), "")

    def test_fifo_marker(self):
        f = self.fifo(os.path.join(self.bak, skypatch.RESET_MARKER))
        out = self.finishes(f, skypatch.reset_cache, self.game, self.user, self.bak)
        self.assertEqual(out["state"], "reset")         # (not read; replaced by the new marker file)
        self.assertTrue(os.path.isfile(f))

    def test_fifo_shader(self):
        f = self.fifo(os.path.join(self.game, *skypatch.SKY.split("/")))
        self.finishes(f, skypatch.cache_key, self.game)
        self.assertEqual(self.finishes(f, skypatch.apply, self.game, self.mod, self.bak, self.user), "current")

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


class PatchFailureTest(CacheFixture, unittest.TestCase):
    """Codex r249a P2: a failed skyLutSkyP.hlsl write is 'failed' (no cache reset, no marker certifying it), and the
    launcher patches the copy of the game it starts."""

    SKY_SRC = "float4 main(Conn In) : SV_Target\n{\n    " + skypatch.SKY_OLD + "\n    return 0;\n}\n"

    def sky_fails(self, unpatched_volume):
        if unpatched_volume:
            with open(os.path.join(self.game, *skypatch.SHADER.split("/")), "w") as fh:
                fh.write(SHADER)
        sky = os.path.join(self.game, *skypatch.SKY.split("/"))
        with open(sky, "w") as fh:
            fh.write(self.SKY_SRC)
        real = skypatch._write

        def write(path, text):
            if os.path.basename(path) == os.path.basename(sky):
                raise PermissionError(13, "Permission denied", path)
            return real(path, text)

        cache = {}
        with mock.patch.object(skypatch, "_write", side_effect=write):
            state = skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache)
        return state, cache

    def test_sky_write_failure_already_patched_volume(self):
        state, cache = self.sky_fails(False)
        self.assertEqual(state, "failed")
        self.assertEqual(cache, {})
        self.assertEqual(self.names(), sorted(self.ALL))
        self.assertFalse(os.path.exists(os.path.join(self.bak, skypatch.RESET_MARKER)))

    def test_sky_write_failure_fresh_patch(self):
        state, cache = self.sky_fails(True)
        self.assertEqual(state, "failed")
        self.assertEqual(self.names(), sorted(self.ALL))
        self.assertFalse(os.path.exists(os.path.join(self.bak, skypatch.RESET_MARKER)))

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


    def test_proton_patches_the_copy_steam_starts(self):
        """Codex r249b P2: under Proton the game starts through Steam by app id (launch.install unset): the copy
        patched is the Windows build in the library holding Steam's appmanifest for the game, never a saved native
        copy or an earlier native-only library; none found: nothing patched (not another install)."""
        import install
        import launcher
        libs = [os.path.join(self._d.name, n) for n in ("native", "proton")]
        native = os.path.join(libs[0], "steamapps", "common", "BeamNG.drive")
        os.makedirs(os.path.dirname(os.path.join(native, launcher.GAME_EXE_LINUX)))
        open(os.path.join(native, launcher.GAME_EXE_LINUX), "w").close()       # (a native-only library first)
        win = os.path.join(libs[1], "steamapps", "common", "BeamNG.drive")
        os.makedirs(win)
        open(os.path.join(win, "BeamNG.drive.exe"), "w").close()
        with open(os.path.join(libs[1], "steamapps", "appmanifest_%s.acf" % launcher.APP_ID), "w") as fh:
            fh.write('"AppState"\n{\n\t"appid"\t\t"284160"\n\t"installdir"\t\t"BeamNG.drive"\n}\n')
        with mock.patch.object(launcher.apppaths, "saved_game_dir", return_value=native), \
                mock.patch.object(launcher.os, "name", "posix"), \
                mock.patch.object(install, "_steam_roots", return_value=libs):
            self.assertEqual(launcher.sky_game_dir(None, "proton"), win)
            os.remove(os.path.join(libs[1], "steamapps", "appmanifest_%s.acf" % launcher.APP_ID))
            self.assertIsNone(launcher.sky_game_dir(None, "proton"))
            self.assertEqual(launcher.sky_game_dir(None, "native"), native)     # (native: as before)

class MarkerHistoryTest(CacheFixture, unittest.TestCase):
    """Codex r249a P2: the marker holds the last reset per user folder, not every key ever seen (A -> B -> A with two
    builds sharing one user folder resets each time), and is cleared whenever a shader file is written again (a
    Steam repair, a stock start, a repatch to the same text) or restored."""

    def state(self, game=None, user=None):
        cache = {}
        skypatch.apply(game or self.game, self.mod, self.bak, user or self.user, cache=cache)
        return cache.get("state")

    def second_game(self, build):
        import shutil
        other = os.path.join(self._d.name, "gameB")
        shutil.copytree(self.game, other)
        with open(os.path.join(other, "integrity.json"), "w") as fh:
            fh.write('{"buildinfo": "buildbot %d on GitLab", "integritydata": [], "version": "0.40.%d.0"}'
                     % (build, build))
        return other

    def test_two_builds_one_user_folder(self):
        b = self.second_game(7)
        self.assertEqual(self.state(), "reset")
        self.fill("A")
        self.assertEqual(self.state(b), "reset")
        self.fill("B")
        self.assertEqual(self.state(), "reset")         # (B used the cache since A's reset)
        self.assertEqual(self.state(), "done")

    def test_two_user_folders_kept_apart(self):
        other = os.path.join(self._d.name, "user2")
        os.makedirs(os.path.join(other, "temp", "shaders"))
        self.assertEqual(self.state(), "reset")
        self.assertEqual(self.state(user=other), "reset")
        self.assertEqual(self.state(), "done")
        self.assertEqual(self.state(user=other), "done")

    def stock_files(self):
        with open(os.path.join(self.game, *skypatch.SHADER.split("/")), "w") as fh:
            fh.write(SHADER)
        with open(os.path.join(self.game, *skypatch.MAIN.split("/")), "w") as fh:
            fh.write("x\n")

    def test_steam_repair_then_repatch_resets(self):
        self.assertEqual(self.state(), "reset")
        self.stock_files()                              # (Steam's repair: the stock shaders back)
        self.fill("stock build")                        # (a start through Steam: the unpatched camera volume cached)
        cache = {}
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache), "patched")
        self.assertEqual(cache["state"], "reset")

    def test_restore_three_arguments_then_repatch_resets(self):
        self.assertEqual(self.state(), "reset")
        self.assertEqual(skypatch.restore(self.game, self.mod, self.user), "restored")
        self.fill("stock build")
        self.assertEqual(self.state(), "reset")

    def test_compute_shader_rewrite_resets(self):
        """Codex r249b P2 (reproduced): only skyCameraVolume.hlsl back to stock (its marker line gone) with the other
        shaders current: the rewrite is a shader write, the marker cleared, the caches set aside."""
        self.assertEqual(self.state(), "reset")
        with open(os.path.join(self.game, *skypatch.MAIN.split("/")), "w") as fh:
            fh.write("x\n")
        self.fill("stock build")
        cache = {}
        self.assertEqual(skypatch.apply(self.game, self.mod, self.bak, self.user, cache=cache), "patched")
        self.assertEqual(cache["state"], "reset")

    def test_patch_stopped_partway_clears_marker_first(self):
        self.assertEqual(self.state(), "reset")
        self.stock_files()
        real = skypatch._write
        game = os.path.realpath(self.game)

        def write(path, text):
            if os.path.realpath(path).startswith(game) and path.endswith("skyCameraVolume.hlsl"):
                raise PermissionError(13, "Permission denied", path)
            return real(path, text)

        with mock.patch.object(skypatch, "_write", side_effect=write):
            self.assertEqual(skypatch.apply(self.game, self.mod, self.bak, self.user, cache={}), "failed")
        self.assertEqual(skypatch._marker_entries(self.bak), [])

    def test_marker_not_removable_no_shader_write(self):
        self.assertEqual(self.state(), "reset")
        self.stock_files()
        with mock.patch.object(skypatch.os, "remove", side_effect=PermissionError(13, "Permission denied")), \
                mock.patch.object(skypatch, "_write_marker", return_value=False):
            self.assertEqual(skypatch.apply(self.game, self.mod, self.bak, self.user, cache={}), "failed")
        with open(os.path.join(self.game, *skypatch.SHADER.split("/"))) as fh:
            self.assertEqual(fh.read(), SHADER)         # (left stock: a marker certifying old caches never stays)

    def test_other_build_deferred_then_back_resets(self):
        b = self.second_game(7)
        self.assertEqual(self.state(), "reset")
        cache = {}
        skypatch.apply(b, self.mod, self.bak, self.user, game_running=True, cache=cache)
        self.assertEqual(cache["state"], "running")     # (B's reset deferred; B then runs with this folder)
        self.fill("B")
        self.assertEqual(self.state(), "reset")

    def test_other_build_skipped_then_back_resets(self):
        b = self.second_game(7)
        self.assertEqual(self.state(), "reset")
        with open(os.path.join(b, *skypatch.SHADER.split("/")), "w") as fh:
            fh.write("// code we do not know\n")
        self.assertEqual(skypatch.apply(b, self.mod, self.bak, self.user, cache={}), "skipped")
        self.fill("B")
        self.assertEqual(self.state(), "reset")

    def test_restore_original_clears_marker(self):
        self.assertEqual(self.state(), "reset")
        self.stock_files()
        self.assertEqual(skypatch.restore(self.game, self.mod, self.user, backup_dir=self.bak), "original")
        self.assertFalse(os.path.exists(os.path.join(self.bak, skypatch.RESET_MARKER)))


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
            self.assertEqual(skypatch.apply(game, mod, bak, user), "patched")
            with open(sky) as fh:
                text = fh.read()
            self.assertIn(skypatch.SKY_NEW, text)
            self.assertNotIn(skypatch.SKY_OLD, text)
            self.assertTrue(any(n.startswith("skyLutSkyP.") for n in os.listdir(bak)))
            self.assertEqual(skypatch.apply(game, mod, bak, user), "current")
            self.assertEqual(skypatch.restore(game, mod, user), "restored")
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
                self.assertTrue(fh.read().startswith(skypatch.MAIN_MARK))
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
    """Codex r249b P1 #3: the temporary file's permissions are set through its descriptor (a link swapped in for the
    temporary name in a writable folder redirects nothing), published relative to the folder opened once, and a
    temporary file a hard kill left beside the flag is not a change of the mod."""

    @unittest.skipIf(os.name != "posix", "symlinks and modes")
    def test_chmod_not_redirected_through_a_link(self):
        with tempfile.TemporaryDirectory() as d:
            victim = os.path.join(d, "victim")
            with open(victim, "w") as fh:
                fh.write("precious")
            os.chmod(victim, 0o600)
            dest = os.path.join(d, "dir", "file.txt")
            os.makedirs(os.path.dirname(dest))
            with open(dest, "w") as fh:
                fh.write("old")
            os.chmod(dest, 0o755)
            real_chmod, real_fdopen = os.chmod, os.fdopen

            def swap(name):                 # (the race: the temporary entry becomes a link to the victim)
                for n in os.listdir(os.path.dirname(dest)):
                    if n.endswith(".bnge-tmp"):
                        t = os.path.join(os.path.dirname(dest), n)
                        os.rename(t, t + ".x")
                        os.symlink(victim, t)

            def chmod(p, *a, **k):
                swap(p)
                return real_chmod(p, *a, **k)

            with mock.patch.object(skypatch.os, "chmod", side_effect=chmod):
                try:
                    skypatch._write(dest, "new")
                except OSError:
                    pass
            self.assertEqual(os.stat(victim).st_mode & 0o777, 0o600)
            with open(victim) as fh:
                self.assertEqual(fh.read(), "precious")
            with open(dest) as fh:
                self.assertEqual(fh.read(), "new")
            self.assertEqual(os.stat(dest).st_mode & 0o777, 0o755)        # (its permissions kept)
            self.assertFalse(os.path.islink(dest))

    def test_no_chmod_by_name_in_either_mode(self):
        """The Windows path (mock-tested here: no dir_fd) sets the mode through the descriptor too, never by name."""
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "file.txt")
            with open(dest, "w") as fh:
                fh.write("old")
            for fd_mode in (True, False):
                with self.subTest(fd_mode=fd_mode), \
                        mock.patch.object(skypatch, "_fd_ok", return_value=fd_mode), \
                        mock.patch.object(skypatch.os, "chmod", side_effect=AssertionError("chmod by name")):
                    skypatch._write(dest, f"new {fd_mode}")
                with open(dest) as fh:
                    self.assertEqual(fh.read(), f"new {fd_mode}")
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
