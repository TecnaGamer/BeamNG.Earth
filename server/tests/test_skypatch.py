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


def closed():
    return False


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
            self.assertEqual(skypatch.apply(game, mod, bak, user, running=closed), "patched")
            self.assertFalse(os.path.exists(db))
            self.assertTrue(os.path.exists(db + ".bnge-old"))
            with open(db, "w") as fh:
                fh.write("new")
            self.assertEqual(skypatch.apply(game, mod, bak, user, running=closed), "current")
            self.assertTrue(os.path.exists(db))            # (patched already: the cache is the patched one)


class CacheFixture:
    """A game patched by an earlier launcher (the marker line without a patch id), a user folder with every
    graphics API's cache."""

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

    def go(self, game=None, user=None, running=closed):
        cache = {}
        state = skypatch.apply(game or self.game, self.mod, self.bak, user or self.user, running=running, cache=cache)
        return state, cache

    def record(self, folder=None):
        try:
            with open(os.path.join(folder or self.shaders, skypatch.RECORD)) as fh:
                return fh.read().strip()
        except OSError:
            return None

    def game_text(self, rel, game=None):
        try:
            with open(os.path.join(game or self.game, *rel.split("/")), newline="") as fh:
                return fh.read()
        except OSError:
            return None

    def patch_id(self, game=None):
        return skypatch._main_split(self.game_text(skypatch.MAIN, game) or "")[0]


class AllCachesTest(CacheFixture, unittest.TestCase):
    """tq249: the compiled-shader caches of every graphics API set aside once per patch (a stale shaders.d3d12.db
    kept the unpatched camera volume: objects black above the atmosphere on D3D12)."""

    def test_every_api_set_aside_once(self):
        state, cache = self.go()
        self.assertEqual(state, "patched")                  # (the earlier launcher's line gets its patch id)
        self.assertEqual((cache["state"], cache["moved"], cache["failed"]), ("reset", sorted(self.ALL), []))
        self.assertEqual(self.names(), sorted([n + ".bnge-old" for n in self.ALL] + [skypatch.RECORD]))
        self.assertIn("set aside", skypatch.cache_line(cache))
        self.fill("new")
        state, cache = self.go()
        self.assertEqual((state, cache["state"], cache["moved"]), ("current", "done", []))
        self.assertEqual(skypatch.cache_line(cache), "")
        self.assertEqual(self.caches(), sorted(self.ALL))

    def test_record_is_in_the_folder_it_speaks_for(self):
        self.go()
        self.assertEqual(self.record(), skypatch.cache_key(self.game))
        self.assertEqual([n for n in os.listdir(self.bak) if "reset" in n], [])

    def test_backups_not_accumulated(self):
        self.go()
        self.fill("second")
        os.remove(os.path.join(self.shaders, skypatch.RECORD))
        self.assertEqual(self.go()[1]["state"], "reset")
        self.assertEqual(len(self.names()), len(self.ALL) + 1)
        with open(os.path.join(self.shaders, "shaders.db.bnge-old")) as fh:
            self.assertEqual(fh.read(), "second")

    def test_only_known_names_in_temp_shaders_touched(self):
        other = os.path.join(self.shaders, "other.db")
        sub = os.path.join(self.shaders, "sub")
        os.makedirs(sub)
        up = os.path.join(self.user, "temp", "shaders.db")
        for p in (other, os.path.join(sub, "shaders.db"), up):
            with open(p, "w") as fh:
                fh.write("x")
        self.go()
        for p in (other, os.path.join(sub, "shaders.db"), up):
            self.assertTrue(os.path.isfile(p))

    def test_names_in_any_case(self):
        """Codex r249b P2: Wine's lookups ignore case: Shaders.D3D12.db is the game's cache, set aside under its
        own spelling; Temp/Shaders is the folder (never a second one made beside it)."""
        os.rename(os.path.join(self.shaders, "shaders.d3d12.db"), os.path.join(self.shaders, "Shaders.D3D12.db"))
        os.rename(self.shaders, os.path.join(self.user, "temp", "Shaders"))
        os.rename(os.path.join(self.user, "temp"), os.path.join(self.user, "Temp"))
        folder = os.path.join(self.user, "Temp", "Shaders")
        self.assertEqual(self.go()[1]["state"], "reset")
        self.assertEqual(os.listdir(self.user), ["Temp"])
        self.assertIn("Shaders.D3D12.db.bnge-old", self.names(folder))
        self.assertEqual(self.caches(folder), [])

    def test_two_folders_of_one_name_refused(self):
        os.makedirs(os.path.join(self.user, "Temp", "shaders"))
        state, cache = self.go()
        self.assertEqual(cache["state"], "failed")
        self.assertEqual(self.caches(), sorted(self.ALL))

    def test_no_temp_shaders_yet_is_made_and_recorded(self):
        import shutil
        shutil.rmtree(os.path.join(self.user, "temp"))
        state, cache = self.go()
        self.assertEqual((cache["state"], cache["moved"]), ("reset", []))
        self.assertEqual(self.names(), [skypatch.RECORD])
        self.fill("built from the patched files")
        self.assertEqual(self.go()[1]["state"], "done")
        self.assertEqual(self.caches(), sorted(self.ALL))

    def test_no_user_folder_nothing_made(self):
        import shutil
        shutil.rmtree(self.user)
        self.assertEqual(self.go()[1]["state"], "none")
        self.assertFalse(os.path.exists(self.user))
        self.assertEqual(skypatch.reset_cache(self.game, None, closed)["state"], "none")

    def test_unsupported_touches_nothing(self):
        """No descriptor-relative calls (Windows): the shaders are patched, the caches and the folder untouched,
        the manual step said."""
        before = self.names()
        with mock.patch.object(skypatch, "_fd_ok", return_value=False):
            state, cache = self.go()
        self.assertEqual((state, cache["state"]), ("patched", "unsupported"))
        self.assertEqual(self.names(), before)
        self.assertIn("delete the .db files", skypatch.cache_line(cache))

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
class TreeTest(CacheFixture, unittest.TestCase):
    """Invariant I1 (Codex r249a #1, r249b #1 #2, r249c #1): every cache operation and the record act on the one
    directory that was listed; nothing is renamed out of it, written through a link, or recorded for another tree."""

    def elsewhere(self):
        e = os.path.join(self._d.name, "elsewhere")
        os.makedirs(e)
        self.fill("precious", e)
        return e

    def assert_untouched(self, e):
        self.assertEqual(self.names(e), sorted(self.ALL))

    def test_linked_shaders_refused(self):
        import shutil
        e = self.elsewhere()
        shutil.rmtree(self.shaders)
        os.symlink(e, self.shaders)
        cache = self.go()[1]
        self.assertEqual(cache["state"], "failed")
        self.assertIn("link", skypatch.cache_line(cache))
        self.assert_untouched(e)

    def test_linked_temp_refused(self):
        e = self.elsewhere()
        real = os.path.join(self._d.name, "realtemp")
        os.rename(os.path.join(self.user, "temp"), real)
        os.makedirs(os.path.join(e, "shaders"))
        self.fill("precious", os.path.join(e, "shaders"))
        os.symlink(e, os.path.join(self.user, "temp"))
        self.assertEqual(self.go()[1]["state"], "failed")
        self.assertEqual(self.names(os.path.join(e, "shaders")), sorted(self.ALL))

    def test_plain_file_where_a_folder_should_be(self):
        import shutil
        shutil.rmtree(self.shaders)
        open(self.shaders, "w").close()
        self.assertEqual(self.go()[1]["state"], "failed")

    def test_linked_user_folder_is_the_players_own(self):
        link = os.path.join(self._d.name, "userlink")
        os.symlink(self.user, link)
        self.assertEqual(self.go(user=link)[1]["state"], "reset")
        self.assertEqual(self.go()[1]["state"], "done")     # (one folder under either name: one record)

    def test_entry_that_is_not_a_plain_file_all_or_nothing(self):
        e = self.elsewhere()
        cases = {"link": lambda p: os.symlink(os.path.join(e, "shaders.db"), p),
                 "folder": os.mkdir,
                 "fifo": os.mkfifo}
        for what, make in cases.items():
            for slot in ("", ".bnge-old"):
                with self.subTest(what=what, slot=slot):
                    p = os.path.join(self.shaders, "shaders.vk.db" + slot)
                    if os.path.lexists(p):
                        os.remove(p)
                    make(p)
                    cache = self.go()[1]
                    self.assertEqual((cache["state"], cache["moved"]), ("failed", []))
                    self.assertEqual([n for n, _ in cache["failed"]], ["shaders.vk.db"])
                    self.assertIsNone(self.record())
                    self.assertEqual(len(self.caches()), len(self.ALL))
                    self.assert_untouched(e)
                    os.rmdir(p) if what == "folder" else os.remove(p)
                    with open(os.path.join(self.shaders, "shaders.vk.db"), "w") as fh:
                        fh.write("old")

    def test_record_slot(self):
        """Something else where the record goes: a link is never read or written through, a FIFO never blocks, and
        what cannot be removed stops the reset before any rename (no reset repeated at every start)."""
        victim = os.path.join(self._d.name, "victim")
        slot = os.path.join(self.shaders, skypatch.RECORD)
        with open(victim, "w") as fh:
            fh.write(skypatch.cache_key(self.game))         # (even a link to the right key is not "done")
        os.symlink(victim, slot)
        state, cache = self.go()
        self.assertEqual(cache["state"], "reset")
        self.assertFalse(os.path.islink(slot))
        self.assertEqual(self.record(), skypatch.cache_key(self.game))
        os.remove(slot)
        os.mkfifo(slot)
        self.fill("old")
        self.assertEqual(self.go()[1]["state"], "reset")
        self.assertTrue(os.path.isfile(slot))
        os.remove(slot)
        os.mkdir(slot)
        self.fill("old")
        cache = self.go()[1]
        self.assertEqual((cache["state"], cache["moved"]), ("failed", []))
        self.assertEqual(self.caches(), sorted(self.ALL))

    def test_folder_replaced_after_a_reset_is_not_done(self):
        """Codex r249c P1 #1: another shaders folder at the path (moved aside and replaced, a restored backup)
        holds no record: its caches are set aside."""
        self.assertEqual(self.go()[1]["state"], "reset")
        os.rename(self.shaders, self.shaders + ".away")
        os.makedirs(self.shaders)
        self.fill("stale")
        cache = self.go()[1]
        self.assertEqual((cache["state"], cache["moved"]), ("reset", sorted(self.ALL)))
        os.rename(os.path.join(self.user, "temp"), os.path.join(self.user, "temp.away"))
        os.makedirs(self.shaders)
        self.fill("stale")
        self.assertEqual(self.go()[1]["state"], "reset")

    def test_folder_replaced_during_a_reset_is_not_certified(self):
        """The same at every point of a reset (each question to the game, each rename, each listing, the record):
        whatever folder is at the path afterwards is either the one whose caches were set aside, or has no record."""
        points = ["known", "set_aside", "certify", "forget", "record", "why_not"]
        for point in points:
            for level in ("shaders", "temp", "user"):
                with self.subTest(point=point, level=level):
                    self.tearDown()
                    self.setUp()
                    done = []
                    real = getattr(skypatch._Shaders, point)

                    def hook(tree, *a, _real=real, _level=level):
                        if not done:
                            done.append(1)
                            target = {"shaders": self.shaders, "temp": os.path.join(self.user, "temp"),
                                      "user": self.user}[_level]
                            os.rename(target, target + ".away")
                            os.makedirs(self.shaders)
                            self.fill("stale")
                        return _real(tree, *a)

                    with mock.patch.object(skypatch._Shaders, point, hook):
                        self.go()
                    self.assertTrue(done)
                    self.assertIsNone(self.record())                    # (the folder at the path: no record)
                    self.assertEqual(self.caches(), sorted(self.ALL))   # (and not one of its files touched)
                    cache = self.go()[1]
                    self.assertEqual((cache["state"], cache["moved"]), ("reset", sorted(self.ALL)))

    def test_no_user_folder_path_resolved_twice(self):
        """The whole invariant by its mechanism: after the one open of the user folder, no call of a reset names a
        path inside it (each is relative to a held descriptor), in every mode and outcome."""
        seen = []

        def spy(name):
            real = getattr(os, name)

            def call(*a, **k):
                seen.append((name, a, k))
                return real(*a, **k)
            return mock.patch.object(skypatch.os, name, call)

        runs = [("certify", closed), ("certify", lambda: True), ("forget", closed), ("aside", closed)]
        for mode, running in runs:
            for prepared in (False, True):
                with self.subTest(mode=mode, prepared=prepared):
                    self.fill("old")
                    if prepared:
                        with open(os.path.join(self.shaders, skypatch.RECORD), "w") as fh:
                            fh.write("another key\n")
                    del seen[:]
                    names = ("open", "stat", "lstat", "rename", "replace", "unlink", "remove", "mkdir", "listdir",
                             "rmdir", "chmod", "symlink", "link", "makedirs", "scandir", "truncate")
                    ctx = [spy(n) for n in names]
                    for c in ctx:
                        c.start()
                    try:
                        skypatch.reset_cache(self.game, self.user, running, mode)
                    finally:
                        for c in ctx:
                            c.stop()
                    inside = [(n, a) for n, a, k in seen for x in a
                              if isinstance(x, (str, bytes)) and os.fsdecode(x).startswith(self.user)]
                    self.assertEqual(inside, [("open", (self.user, skypatch._DIR))])
                    for n, a, k in seen:        # (every other call on a bare name carries a descriptor)
                        if isinstance(a[0], str) and not os.path.isabs(a[0]):
                            self.assertTrue(any(isinstance(k.get(x), int) for x in ("dir_fd", "src_dir_fd")), (n, a))

    def test_listing_error_leaves_reset_pending(self):
        """Codex r249a #2: a folder that cannot be listed is reported, never taken as "no caches"."""
        real = os.listdir

        def listdir(p="."):
            if isinstance(p, int) and os.path.samestat(os.fstat(p), os.stat(self.shaders)):
                raise PermissionError(13, "Permission denied")
            return real(p)

        with mock.patch.object(skypatch.os, "listdir", listdir):
            cache = self.go()[1]
        self.assertEqual(cache["state"], "failed")
        self.assertEqual(cache["failed"][0][0], skypatch.CACHE_DIR)
        self.assertIsNone(self.record())
        self.assertEqual(self.go()[1]["state"], "reset")

    def test_rename_error_reported_and_no_record(self):
        real = os.rename

        def rename(a, b, **k):
            if a == "shaders.d3d12.db":
                raise PermissionError(13, "Permission denied", a)
            return real(a, b, **k)

        with mock.patch.object(skypatch.os, "rename", rename):
            cache = self.go()[1]
        self.assertEqual(cache["state"], "failed")
        self.assertEqual(cache["failed"], [("shaders.d3d12.db", "Permission denied")])
        self.assertEqual(len(cache["moved"]), len(self.ALL) - 1)
        self.assertIsNone(self.record())
        self.assertIn("shaders.d3d12.db (Permission denied)", skypatch.cache_line(cache))

    def test_record_not_written_is_failed(self):
        with mock.patch.object(skypatch._Shaders, "certify", lambda tree, key: False):
            cache = self.go()[1]
        self.assertEqual(cache["state"], "failed")
        self.assertEqual(cache["failed"][0][0], skypatch.RECORD)

    def test_two_resets_at_once(self):
        """A second launcher: a cache already moved by the other is 'gone', its record of the same key is ours."""
        real = skypatch._Shaders.certify

        def certify(tree, key):
            real(tree, key)
            return real(tree, key)                          # (EEXIST: the record read back)

        with mock.patch.object(skypatch._Shaders, "certify", certify):
            self.assertEqual(self.go()[1]["state"], "reset")
        self.fill("old")
        with open(os.path.join(self.shaders, skypatch.RECORD), "w") as fh:
            fh.write("")
        real_forget = skypatch._Shaders.forget
        with mock.patch.object(skypatch._Shaders, "forget", lambda tree: True):     # (an emptied record stays)
            self.assertEqual(self.go()[1]["state"], "failed")
        self.assertEqual(real_forget.__name__, "forget")


@unittest.skipUnless(skypatch._fd_ok(), "descriptor-relative calls (POSIX)")
class RunningTest(CacheFixture, unittest.TestCase):
    """Invariant I2 (Codex r249a #3, r249b #4, r249c #2): a record is written only when no game that could hold or
    write back a cache from before the renames exists."""

    def test_running_nothing_moved(self):
        for answer in (True, None, "boom"):
            with self.subTest(answer=answer):
                def running():
                    if answer == "boom":
                        raise RuntimeError("process query")
                    return answer
                state, cache = self.go(running=running)
                self.assertEqual((cache["state"], cache["moved"]), ("running", []))
                self.assertEqual(self.caches(), sorted(self.ALL))
                self.assertIsNone(self.record())
                self.assertIn("next start", skypatch.cache_line(cache))
        self.assertEqual(self.go(running=None)[1]["state"], "running")      # (no way to ask: not "closed")
        self.assertEqual(self.go()[1]["state"], "reset")

    def test_done_needs_no_question(self):
        self.go()
        self.assertEqual(self.go(running=lambda: self.fail("asked"))[1]["state"], "done")

    def test_question_after_the_checks_and_no_lookup_between_it_and_the_renames(self):
        """Codex r249c P1 #2: nothing but renames between the first question and the second."""
        log = []
        for name in ("known", "why_not", "set_aside", "certify", "record", "forget"):
            real = getattr(skypatch._Shaders, name)
            p = mock.patch.object(skypatch._Shaders, name,
                                  lambda tree, *a, _n=name, _r=real: (log.append(_n), _r(tree, *a))[1])
            p.start()
            self.addCleanup(p.stop)
        self.go(running=lambda: (log.append("ask"), False)[1])
        n = len(self.ALL)
        self.assertEqual(log, ["record", "forget", "known"] + ["why_not"] * n + ["ask"] + ["set_aside"] * n +
                         ["ask", "known", "certify"])

    def test_every_game_timeline(self):
        """Every start / write-back / exit of a game at every step of a reset: with a record at the end there is no
        cache from before the renames under a cache name, and no game alive that started before the last rename.
        Steps: 0 before the listing, 1 at the first question, 2-6 before each rename, 7 at the second question,
        8 before the last listing, 9 before the record."""
        n = len(self.ALL)
        last = 9
        timelines = [(None, None, None)]
        for s in range(last + 1):
            for w in [None] + list(range(s, last + 1)):
                for e in [None] + list(range(w if w is not None else s, last + 1)):
                    timelines.append((s, w, e))
        real = {name: getattr(skypatch._Shaders, name) for name in ("known", "set_aside", "certify")}
        records = 0
        for s, w, e in timelines:
            import shutil
            shutil.rmtree(self.shaders)
            os.makedirs(self.shaders)
            self.fill("old")
            game = {"alive": False, "calls": {"known": 0, "set_aside": 0, "ask": 0}}

            def step(i, game=game, s=s, w=w, e=e):
                if i == s:
                    game["alive"] = True
                if i == w:              # (a game from before the last rename writes what it loaded back, by path)
                    with open(os.path.join(self.shaders, "shaders.d3d12.db"), "w") as fh:
                        fh.write("stale" if s <= 1 + n else "clean")
                if i == e:
                    game["alive"] = False

            def count(what, game=game):
                game["calls"][what] += 1
                return game["calls"][what]

            def known(tree, step=step, count=count):
                step(0 if count("known") == 1 else 8)
                return real["known"](tree)

            def set_aside(tree, name, step=step, count=count):
                step(1 + count("set_aside"))
                return real["set_aside"](tree, name)

            def certify(tree, key, step=step):
                step(9)
                return real["certify"](tree, key)

            def running(game=game, step=step, count=count):
                step(1 if count("ask") == 1 else 7)
                return game["alive"]

            with mock.patch.object(skypatch._Shaders, "known", known), \
                    mock.patch.object(skypatch._Shaders, "set_aside", set_aside), \
                    mock.patch.object(skypatch._Shaders, "certify", certify):
                cache = skypatch.reset_cache(self.game, self.user, running)
            with self.subTest(start=s, write=w, exit=e, state=cache["state"]):
                stale_game = s is not None and s <= 1 + n
                if self.record() is not None:
                    records += 1
                    self.assertEqual(cache["state"], "reset")
                    for name in self.caches():
                        with open(os.path.join(self.shaders, name)) as fh:
                            self.assertEqual(fh.read(), "clean", name)
                    self.assertFalse(stale_game and game["alive"])
                else:
                    self.assertNotEqual(cache["state"], "reset")
                if s is None:
                    self.assertEqual(cache["state"], "reset")
                if s is not None and s <= 1 and (e is None or e > 1):
                    self.assertEqual(cache["moved"], [])        # (seen at the first question: nothing moved)
        self.assertGreater(records, 10)                         # (the table is not vacuous)

    def test_running_at_start_then_closed(self):
        state, cache = self.go(running=lambda: True)
        self.assertEqual((state, cache["state"]), ("patched", "running"))
        state, cache = self.go()
        self.assertEqual((state, cache["state"], cache["moved"]), ("current", "reset", sorted(self.ALL)))


@unittest.skipUnless(skypatch._fd_ok(), "descriptor-relative calls (POSIX)")
class PatchIdTest(CacheFixture, unittest.TestCase):
    """The key follows every write of a game file (Codex r249a P2, r249b P2, r249c P2 #3: a record surviving a
    rewrite, a partial patch, another build in between): a new patch id is written before any game file, so no
    earlier record - in any user folder - is this key."""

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
        for shader in ("stock", "patched", "unknown"):
            for sky in ("stock", "patched", "unknown", "absent"):
                for main in ("stock", "old", "id", "absent"):
                    for fail in (None,) + rels:
                        with self.subTest(shader=shader, sky=sky, main=main, fail=fail):
                            self.set_game(shader, sky, main)
                            before = {rel: self.game_text(rel) for rel in rels}
                            key, old_id = skypatch.cache_key(self.game), self.patch_id()
                            wrote = []

                            def write(path, text, fail=fail, wrote=wrote):
                                rel = os.path.relpath(path, self.game).replace(os.sep, "/")
                                if rel in rels:
                                    if rel == fail:
                                        raise PermissionError(13, "Permission denied", path)
                                    wrote.append(rel)
                                return real(path, text)

                            with mock.patch.object(skypatch, "_write", write):
                                state = skypatch._apply(self.game, self.mod, self.bak)
                            after = {rel: self.game_text(rel) for rel in rels}
                            changed = [rel for rel in rels if after[rel] != before[rel]]
                            self.assertEqual(sorted(changed), sorted(wrote))
                            if wrote:
                                self.assertEqual(wrote[0], skypatch.MAIN)       # (the id first)
                                new_id = self.patch_id()
                                self.assertTrue(new_id and new_id != old_id)
                                self.assertNotEqual(skypatch.cache_key(self.game), key)
                                self.assertIn(state, ("patched", "failed"))
                            else:
                                self.assertEqual(skypatch.cache_key(self.game), key)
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
                            # the game's own text is all that restore() leaves
                            if state in ("patched", "current"):
                                skypatch.restore(self.game, self.mod)
                                self.assertEqual(self.game_text(skypatch.MAIN), self.STOCK_MAIN)
                                self.assertEqual(self.game_text(skypatch.SHADER), SHADER)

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

    def test_steam_repair_then_repatch_resets_every_user_folder(self):
        user2 = os.path.join(self._d.name, "user2")
        os.makedirs(os.path.join(user2, "temp", "shaders"))
        self.assertEqual(self.go()[1]["state"], "reset")
        self.assertEqual(self.go(user=user2)[1]["state"], "reset")
        self.set_game("stock", "absent", "stock")           # (Steam's repair; the game then run without us)
        self.fill("stale")
        self.fill("stale", os.path.join(user2, "temp", "shaders"))
        state, cache = self.go()
        self.assertEqual((state, cache["state"], cache["moved"]), ("patched", "reset", sorted(self.ALL)))
        cache = self.go(user=user2)[1]
        self.assertEqual((cache["state"], cache["moved"]), ("reset", sorted(self.ALL)))

    def test_restore_then_repatch_resets(self):
        self.go()
        self.fill("patched builds")
        self.assertEqual(skypatch.restore(self.game, self.mod, self.user, running=closed), "restored")
        self.assertEqual(self.caches(), [])                 # (set aside, no record)
        self.assertIsNone(self.record())
        self.fill("stock builds")
        state, cache = self.go()
        self.assertEqual((state, cache["state"], cache["moved"]), ("patched", "reset", sorted(self.ALL)))

    def test_restore_with_the_game_running_moves_nothing(self):
        self.go()
        self.fill("patched builds")
        self.assertEqual(skypatch.restore(self.game, self.mod, self.user), "restored")
        self.assertEqual(self.caches(), sorted(self.ALL))
        self.assertIsNone(self.record())                    # (the record goes either way)

    def test_compute_shader_rewrite_resets(self):
        self.go()
        self.fill("new")
        with open(os.path.join(self.game, *skypatch.MAIN.split("/")), "w") as fh:
            fh.write("x\n")                                 # (only that file came back stock)
        state, cache = self.go()
        self.assertEqual((state, cache["state"], cache["moved"]), ("patched", "reset", sorted(self.ALL)))

    def other_game(self, patched_copy=True):
        game2 = os.path.join(self._d.name, "game2")
        self.make_game(game2, build="0.41.0.0")
        if not patched_copy:
            with open(os.path.join(game2, *skypatch.SHADER.split("/")), "w") as fh:
                fh.write("// a newer game: other code\n")
        return game2

    def test_other_build_then_back_resets(self):
        """A -> B -> A with one user folder, B reset, deferred (the game running), skipped (code we do not know)
        or failed: B's start leaves no record of A, so A's caches are set aside again."""
        for what in ("reset", "running", "skipped", "failed"):
            with self.subTest(b=what):
                self.tearDown()
                self.setUp()
                self.assertEqual(self.go()[1]["state"], "reset")
                key_a = self.record()
                game2 = self.other_game(patched_copy=what != "skipped")
                self.fill("a's builds")
                if what == "failed":
                    with mock.patch.object(skypatch, "_write", side_effect=PermissionError(13, "denied")):
                        state, cache = self.go(game=game2)
                    self.assertEqual(state, "failed")
                else:
                    state, cache = self.go(game=game2, running=(lambda: True) if what == "running" else closed)
                    if what != "skipped":
                        self.assertEqual(cache["state"], what)
                self.assertNotEqual(self.record(), key_a)
                self.fill("b's builds")
                state, cache = self.go()
                self.assertEqual((state, cache["state"], cache["moved"]), ("current", "reset", sorted(self.ALL)))

    def test_record_of_another_build_not_removable_is_reported(self):
        """Codex r249c P2 #3: a record that cannot be removed is never passed over in silence: 'failed', named,
        nothing moved; emptied where it cannot be unlinked."""
        self.go()
        game2 = self.other_game()
        real_unlink, real_open = os.unlink, os.open

        def unlink(p, **k):
            if p == skypatch.RECORD:
                raise PermissionError(13, "Permission denied", p)
            return real_unlink(p, **k)

        def no_trunc(p, flags, *a, **k):
            if p == skypatch.RECORD and flags & os.O_TRUNC:
                raise PermissionError(13, "Permission denied", p)
            return real_open(p, flags, *a, **k)

        self.fill("a's builds")
        with mock.patch.object(skypatch.os, "unlink", unlink), mock.patch.object(skypatch.os, "open", no_trunc):
            state, cache = self.go(game=game2)
        self.assertEqual((cache["state"], cache["moved"]), ("failed", []))
        self.assertEqual(cache["failed"][0][0], skypatch.RECORD)
        self.assertIn(skypatch.RECORD, skypatch.cache_line(cache))
        with mock.patch.object(skypatch.os, "unlink", unlink):      # (not unlinked, but emptied)
            state, cache = self.go(game=game2)
        self.assertEqual(self.record(), "")
        self.fill("b's builds")
        cache = self.go()[1]
        self.assertEqual((cache["state"], cache["moved"]), ("reset", sorted(self.ALL)))

    def test_sky_write_failure_no_record(self):
        for volume in ("patched", "stock"):
            with self.subTest(volume=volume):
                self.set_game(volume, "stock", "old")
                real = skypatch._write

                def write(path, text):
                    if os.path.basename(path) == os.path.basename(skypatch.SKY):
                        raise PermissionError(13, "Permission denied", path)
                    return real(path, text)

                with mock.patch.object(skypatch, "_write", write):
                    state, cache = self.go()
                self.assertEqual((state, cache["state"]), ("failed", "none"))
                self.assertEqual(self.caches(), sorted(self.ALL))
                self.assertIsNone(self.record())


class BoundedReadTest(CacheFixture, unittest.TestCase):
    """Codex r249a P1: the launcher's reads (the game's log, integrity.json, the record, the shaders hashed for the
    key, Steam's app manifest) never block on a FIFO and never read without a bound."""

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

    def test_fifo_record(self):
        f = self.fifo(os.path.join(self.shaders, skypatch.RECORD))
        out = self.finishes(f, skypatch.reset_cache, self.game, self.user, closed)
        self.assertEqual(out["state"], "reset")         # (not read; removed, the record created in its place)
        self.assertTrue(os.path.isfile(f))

    def test_fifo_shader(self):
        for rel in (skypatch.SKY, skypatch.MAIN, skypatch.SHADER):
            with self.subTest(rel=rel):
                f = self.fifo(os.path.join(self.game, *rel.split("/")))
                self.finishes(f, skypatch.cache_key, self.game)
                self.finishes(f, skypatch.apply, self.game, self.mod, self.bak, self.user, closed)
                self.finishes(f, skypatch.restore, self.game, self.mod, self.user, closed)

    def test_fifo_manifest(self):
        """Codex r249c P2: Steam's app manifest is read like every other file here."""
        import install
        import launcher
        lib = os.path.join(self._d.name, "lib")
        os.makedirs(os.path.join(lib, "steamapps"))
        f = self.fifo(os.path.join(lib, "steamapps", "appmanifest_%s.acf" % launcher.APP_ID))
        with mock.patch.object(install, "_steam_roots", return_value=[lib]):
            self.assertIsNone(self.finishes(f, launcher.proton_game_dir))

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
        with open(os.path.join(self.shaders, skypatch.RECORD), "wb") as fh:
            fh.write(b"k" * 5000)
        tree = skypatch._Shaders(self.user, False)
        try:
            self.assertEqual(len(tree.record()), skypatch.RECORD_MAX)
        finally:
            tree.close()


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
            self.assertEqual(skypatch.apply(game, mod, bak, user, running=closed), "patched")
            with open(sky) as fh:
                text = fh.read()
            self.assertIn(skypatch.SKY_NEW, text)
            self.assertNotIn(skypatch.SKY_OLD, text)
            self.assertTrue(any(n.startswith("skyLutSkyP.") for n in os.listdir(bak)))
            self.assertEqual(skypatch.apply(game, mod, bak, user, running=closed), "current")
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
