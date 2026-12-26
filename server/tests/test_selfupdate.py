"""selfupdate.py: the in-game "Update now" (GitHub #140): only this project's release assets with a digest, the file
checked against it, staged beside the running copy and handed over to at the next start."""
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import selfupdate  # noqa: E402
import symlinks  # noqa: E402  (#427: whether this machine lets a test make a link)

DATA = b"new BeamNG.Earth build" * 1000
ELF = b"\x7fELF"
DIGEST = hashlib.sha256(DATA).hexdigest()
URL = selfupdate.ASSET_PREFIX + "v9.9.9-beta/BeamNG.Earth-9.9.9-beta.exe"


def release(digest=DIGEST, url=URL, name="BeamNG.Earth-9.9.9-beta.exe"):
    return {"tag_name": "v9.9.9-beta", "assets": [
        {"name": "BeamNG.Earth-9.9.9-beta-x86_64.AppImage", "size": 5,
         "browser_download_url": selfupdate.ASSET_PREFIX + "v9.9.9-beta/BeamNG.Earth-9.9.9-beta-x86_64.AppImage",
         "digest": "sha256:" + "0" * 64},
        {"name": name, "size": len(DATA), "browser_download_url": url, "digest": "sha256:" + digest}]}


class FakeNet:
    @contextlib.contextmanager
    def session(self, url, kind="demand"):
        class S:
            headers = {"User-Agent": "test"}
            status, nbytes = 200, 0
        yield S()


class FakeResp(io.BytesIO):
    def __init__(self, body, url):
        super().__init__(body)
        self.status, self._url = 200, url

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener(rel, body=DATA):
    def urlopen(req, timeout=None):
        u = req.full_url
        if u == selfupdate.API_URL:
            return FakeResp(json.dumps(rel).encode(), u)
        return FakeResp(body, "https://release-assets.githubusercontent.com/x")
    return urlopen


class PickTest(unittest.TestCase):
    def test_platform_asset_with_digest(self):
        v, name, url, size, digest = selfupdate.pick(release(), ".exe")
        self.assertEqual((v, name, digest), ("9.9.9-beta", "BeamNG.Earth-9.9.9-beta.exe", DIGEST))

    def test_foreign_or_unchecked_assets_refused(self):
        self.assertIsNone(selfupdate.pick(release(url="https://example.com/x.exe"), ".exe"))
        self.assertIsNone(selfupdate.pick(release(digest=""), ".exe"))
        self.assertIsNone(selfupdate.pick(release(name="../evil.exe"), ".exe"))

    def test_packaged_path(self):
        self.assertEqual(selfupdate.packaged_path({"APPIMAGE": "/a/B.AppImage"}, False), "/a/B.AppImage")
        self.assertIsNone(selfupdate.packaged_path({}, False))
        self.assertEqual(selfupdate.packaged_path({}, True, "C:/x/B.exe"), "C:/x/B.exe")


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.meta = tempfile.mkdtemp()
        self.adir = tempfile.mkdtemp()
        p = mock.patch.object(selfupdate, "META_DIR", self.meta)
        p.start()
        self.addCleanup(p.stop)
        for k in ("APPIMAGE", "APPDIR", "BNE_APP_PATH"):
            q = mock.patch.dict(os.environ)
            q.start()
            self.addCleanup(q.stop)
            os.environ.pop(k, None)
        self.me = os.path.join(self.dir, "BeamNG.Earth-1.5.5-beta.exe")
        open(self.me, "wb").close()

    def test_downloads_checks_and_hands_over(self):
        with mock.patch.object(selfupdate, "_open", opener(release())):
            version, path = selfupdate.download(FakeNet(), "1.5.5-beta", self.me)
        self.assertEqual(version, "9.9.9-beta")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), DATA)
        self.assertEqual(selfupdate._downloaded(self.dir), ["BeamNG.Earth-9.9.9-beta.exe"],
                         "noted as the updater's own download (prune_old may delete it later, GitHub #900)")
        self.assertEqual(selfupdate.staged("1.5.5-beta", self.me), path, "the old copy hands over")
        self.assertIsNone(selfupdate.staged("9.9.9-beta", path), "the new copy runs itself")
        self.assertEqual(selfupdate.staged("1.5.5-beta", self.me), path, "... and the old one still hands over")

    def test_changed_offer_does_not_download_or_stage_anything(self):
        with mock.patch.object(selfupdate, "_get_json", return_value=release()), \
                mock.patch.object(selfupdate, "_open") as asset, \
                self.assertRaisesRegex(selfupdate.UpdateOfferChanged, "version changed"):
            selfupdate.download(FakeNet(), "1.5.5-beta", self.me, expected_version="2.0.0-beta")
        asset.assert_not_called()
        self.assertEqual(os.listdir(self.dir), [os.path.basename(self.me)])
        self.assertIsNone(selfupdate.staged("1.5.5-beta", self.me))

    def appimage_release(self):
        name = "BeamNG.Earth-9.9.9-beta-x86_64.AppImage"
        rel = release(url=selfupdate.ASSET_PREFIX + "v9.9.9-beta/" + name, name=name)
        rel["assets"] = rel["assets"][1:]        # (the fixture's placeholder AppImage entry: this one instead)
        return rel

    @unittest.skipUnless(sys.platform.startswith("linux"), "the AppImage's in-place update: Linux only (POSIX file modes, owners, dir fds)")
    def test_a_renamed_appimage_is_replaced_in_place(self):
        # (an AppImage manager renamed the file: the player keeps their own name and gets no second file)
        for fname in ("BeamNG.Earth-1.5.5-beta-x86_64.appimage", "BeamNG.Earth", "gear_lever_name.AppImage"):
            me = os.path.join(self.adir, fname)
            with open(me, "wb") as f:
                f.write(ELF + b"old")
            os.environ["APPIMAGE"] = me
            old_inode = os.stat(me).st_ino
            held = open(me, "rb")               # (the running process keeps the old inode)
            try:
                with mock.patch.object(selfupdate, "_open", opener(self.appimage_release())):
                    version, path = selfupdate.download(FakeNet(), "1.5.5-beta", me)
                self.assertEqual(held.read(), ELF + b"old")
            finally:
                held.close()
            self.assertEqual(path, os.path.realpath(me))
            self.assertEqual(Path(me).read_bytes(), DATA)
            self.assertTrue(os.access(me, os.X_OK))
            self.assertNotEqual(os.stat(me).st_ino, old_inode)
            self.assertIsNone(selfupdate.staged("1.5.5-beta", me), "nothing to hand over to")
            os.remove(me)
        self.assertEqual(os.listdir(self.adir), [], "no second file, no .part, no notes beside it")
        self.assertEqual(os.listdir(self.meta), [])
        self.assertIsNone(selfupdate.asset_suffix("/a/BeamNG.Earth.tar.gz", {}))

    def test_appimage_bad_checksum_leaves_the_old_file(self):
        me = os.path.join(self.adir, "B.AppImage")
        os.environ["APPIMAGE"] = me
        Path(me).write_bytes(ELF + b"old")
        with mock.patch.object(selfupdate, "_open", opener(self.appimage_release(), body=b"tampered")):
            with self.assertRaises(selfupdate.UpdateError):
                selfupdate.download(FakeNet(), "1.5.5-beta", me)
        self.assertEqual(Path(me).read_bytes(), ELF + b"old")
        self.assertEqual(os.listdir(self.adir), ["B.AppImage"], "the temp file is deleted")

    def test_redirect_to_another_host_refused(self):
        me = os.path.join(self.adir, "B.AppImage")
        os.environ["APPIMAGE"] = me
        Path(me).write_bytes(ELF + b"old")

        def urlopen(req, timeout=None):
            if req.full_url == selfupdate.API_URL:
                return FakeResp(json.dumps(self.appimage_release()).encode(), req.full_url)
            return FakeResp(DATA, "https://evil.example.com/x")
        with mock.patch.object(selfupdate, "_open", urlopen):
            with self.assertRaises(selfupdate.UpdateError):
                selfupdate.download(FakeNet(), "1.5.5-beta", me)
        self.assertEqual(os.listdir(self.adir), ["B.AppImage"])
        self.assertEqual(Path(me).read_bytes(), ELF + b"old")

    @unittest.skipUnless(sys.platform.startswith("linux"), "the AppImage's in-place update: Linux only (POSIX file modes, owners, dir fds)")
    def test_unwritable_folder_says_so(self):
        me = os.path.join(self.adir, "B.AppImage")
        os.environ["APPIMAGE"] = me
        Path(me).write_bytes(ELF + b"old")
        with mock.patch.object(selfupdate, "_open", opener(self.appimage_release())), \
                mock.patch("os.access", return_value=False):
            with self.assertRaises(selfupdate.UpdateError) as c:
                selfupdate.download(FakeNet(), "1.5.5-beta", me)
        self.assertIn("not writable", str(c.exception))

    def key(self, path):
        return selfupdate._note_file(selfupdate.STAGED, path)

    def test_linux_notes_live_in_the_data_folder_keyed_by_the_file(self):
        with mock.patch.object(selfupdate, "IS_WIN", False):
            with mock.patch.object(selfupdate, "_open", opener(release())):
                _v, path = selfupdate.download(FakeNet(), "1.5.5-beta", self.me)
            note = self.key(self.me)
            self.assertEqual(os.path.dirname(note), self.meta)
            self.assertTrue(os.path.isfile(note))
            self.assertNotIn(selfupdate.STAGED, os.listdir(self.dir))
            other = os.path.join(self.adir, "BeamNG.Earth-1.5.5-beta.exe")
            Path(other).write_bytes(b"x")
            self.assertNotEqual(self.key(other), note, "two files do not share a note")
            self.assertIsNone(selfupdate.staged("1.5.5-beta", other))
            self.assertEqual(selfupdate.staged("1.5.5-beta", self.me), path)

    def test_old_notes_beside_the_file_move_once(self):
        with mock.patch.object(selfupdate, "IS_WIN", False):
            Path(self.dir, "BeamNG.Earth-9.9.9-beta.exe").write_bytes(DATA)
            old = Path(self.dir, selfupdate.STAGED)
            old.write_text(json.dumps({"version": "9.9.9-beta", "path": "BeamNG.Earth-9.9.9-beta.exe", "sha256": DIGEST}))
            Path(self.dir, selfupdate.BLOCKED).write_text(json.dumps({"version": "9.0.0", "by": "x"}))
            Path(self.dir, selfupdate.STAGED + ".tmp").write_text("{")
            self.assertEqual(selfupdate.staged("1.5.5-beta", self.me), os.path.join(self.dir, "BeamNG.Earth-9.9.9-beta.exe"))
            self.assertEqual(selfupdate.blocked(self.me), {"version": "9.0.0", "by": "x"})
            self.assertFalse(old.exists())
            self.assertFalse(Path(self.dir, selfupdate.BLOCKED).exists())
            self.assertTrue(Path(self.dir, selfupdate.STAGED + ".tmp").exists(), "a stray .tmp is left alone")
            self.assertTrue(os.path.isfile(self.key(self.me)))

    @symlinks.needed
    def test_migration_deletes_only_what_it_verified_and_moved(self):
        with mock.patch.object(selfupdate, "IS_WIN", False):
            old = Path(self.dir, selfupdate.STAGED)
            good = json.dumps({"version": "9.9.9-beta", "path": "x.exe", "sha256": DIGEST})
            # a bad shape, a link, a collision and a failed write: the old entry stays every time
            old.write_text('{"version": 5}')
            selfupdate._migrate_note(selfupdate.STAGED, self.me)
            self.assertTrue(old.exists())
            old.write_text(json.dumps({"version": "9", "path": "../x.exe", "sha256": DIGEST}))
            selfupdate._migrate_note(selfupdate.STAGED, self.me)
            self.assertTrue(old.exists(), "a path with a separator is not a note")
            old.unlink()
            target = Path(self.adir, "elsewhere.json")
            target.write_text(good)
            os.symlink(target, old)
            selfupdate._migrate_note(selfupdate.STAGED, self.me)
            self.assertTrue(os.path.islink(old) and target.exists(), "a link is not followed or deleted")
            old.unlink()
            old.write_text(good)
            Path(self.key(self.me)).write_text("other")
            selfupdate._migrate_note(selfupdate.STAGED, self.me)
            self.assertTrue(old.exists(), "the collision is left alone")
            self.assertEqual(Path(self.key(self.me)).read_text(), "other")
            os.remove(self.key(self.me))
            with mock.patch("os.link", side_effect=OSError("disk full")):
                selfupdate._migrate_note(selfupdate.STAGED, self.me)
            self.assertTrue(old.exists(), "a failed write keeps the only valid note")
            self.assertEqual([n for n in os.listdir(self.meta) if n.startswith(".note-")], [], "no temp left")

    def test_windows_notes_stay_beside_each_install(self):
        with mock.patch.object(selfupdate, "IS_WIN", True):
            other_dir = tempfile.mkdtemp()
            other = os.path.join(other_dir, "BeamNG.Earth-1.5.5-beta.exe")
            Path(other).write_bytes(b"x")
            with mock.patch.object(selfupdate, "_open", opener(release())):
                _v, path = selfupdate.download(FakeNet(), "1.5.5-beta", self.me)
            self.assertIn(selfupdate.STAGED, os.listdir(self.dir))
            self.assertEqual(os.listdir(self.meta), [])
            self.assertIsNone(selfupdate.staged("1.5.5-beta", other), "another install has no note, and erases none")
            self.assertEqual(selfupdate.staged("1.5.5-beta", self.me), path, "this install still hands over")

    @unittest.skipUnless(sys.platform.startswith("linux"), "the AppImage's in-place update: Linux only (POSIX file modes, owners, dir fds)")
    def test_untrusted_path_inputs(self):
        real = os.path.join(self.adir, "Real.AppImage")
        Path(real).write_bytes(ELF + b"old")
        link = os.path.join(self.adir, "link.AppImage")
        os.symlink(real, link)
        victim = os.path.join(self.adir, "victim")
        Path(victim).write_bytes(ELF + b"precious")
        ok = selfupdate.verified_appimage({"APPIMAGE": link})[0]
        self.assertEqual(ok, os.path.realpath(real), "symlinks are resolved in every component")
        self.assertEqual(selfupdate.verified_appimage({"APPIMAGE": real, "BNE_APP_PATH": link})[0], ok)
        with self.assertRaises(selfupdate.UpdateError):         # the two variables disagree: no guessing
            selfupdate.verified_appimage({"APPIMAGE": real, "BNE_APP_PATH": victim})
        with self.assertRaises(selfupdate.UpdateError):         # a relative path
            selfupdate.verified_appimage({"BNE_APP_PATH": "Real.AppImage"})
        with self.assertRaises(selfupdate.UpdateError):         # a directory, a missing file, a non-ELF file
            selfupdate.verified_appimage({"APPIMAGE": self.adir})
        with self.assertRaises(selfupdate.UpdateError):
            selfupdate.verified_appimage({"APPIMAGE": os.path.join(self.adir, "nope")})
        Path(self.adir, "text").write_text("hello")
        with self.assertRaises(selfupdate.UpdateError):
            selfupdate.verified_appimage({"APPIMAGE": os.path.join(self.adir, "text")})
        # inside the mount, by a symlinked route
        mount = os.path.join(self.adir, "mnt")
        os.mkdir(mount)
        Path(mount, "bin").write_bytes(ELF)
        route = os.path.join(self.adir, "route")
        os.symlink(mount, route)
        with self.assertRaises(selfupdate.UpdateError):
            selfupdate.verified_appimage({"APPIMAGE": os.path.join(route, "bin"), "APPDIR": mount})
        # download() refuses a path other than the verified one
        os.environ["APPIMAGE"] = real
        with mock.patch.object(selfupdate, "_open", opener(self.appimage_release())):
            with self.assertRaises(selfupdate.UpdateError):
                selfupdate.download(FakeNet(), "1.5.5-beta", victim + ".AppImage")
        self.assertEqual(Path(victim).read_bytes(), ELF + b"precious")
        # the launcher never keeps an inherited BNE_APP_PATH
        env = {"BNE_APP_PATH": victim}
        self.assertIsNone(selfupdate.note_app_path(env))
        self.assertNotIn("BNE_APP_PATH", env)
        env = {"BNE_APP_PATH": victim, "APPIMAGE": real}
        self.assertEqual(selfupdate.note_app_path(env), real)
        self.assertEqual(env["BNE_APP_PATH"], real)

    def test_file_identity_from_the_launcher_start(self):
        real = os.path.join(self.adir, "B.AppImage")
        Path(real).write_bytes(ELF + b"old")
        env = {"APPIMAGE": real, "BNE_APP_ID": "1:2"}
        self.assertIsNotNone(selfupdate.note_app_path(env))
        self.assertNotEqual(env["BNE_APP_ID"], "1:2", "set afresh, never inherited")
        st = os.stat(real)
        self.assertEqual(env["BNE_APP_ID"], f"{st.st_dev}:{st.st_ino}")
        selfupdate.verified_appimage(env)
        os.replace(Path(self.adir, "x").write_bytes(ELF + b"other") and Path(self.adir, "x"), real)   # another file now
        with self.assertRaises(selfupdate.UpdateError) as c:
            selfupdate.verified_appimage(env)
        self.assertIn("start BeamNG.Earth again", str(c.exception))

    @unittest.skipUnless(sys.platform.startswith("linux"), "the AppImage's in-place update: Linux only (POSIX file modes, owners, dir fds)")
    def test_a_shared_folder_is_not_updated_unattended(self):
        shared = tempfile.mkdtemp()
        os.chmod(shared, 0o777)
        real = os.path.join(shared, "B.AppImage")
        Path(real).write_bytes(ELF + b"old")
        os.environ["APPIMAGE"] = real
        self.assertIn("releases", selfupdate.folder_problem(shared))
        with mock.patch.object(selfupdate, "_open", opener(self.appimage_release())):
            with self.assertRaises(selfupdate.UpdateError) as c:
                selfupdate.download(FakeNet(), "1.5.5-beta", real)
        self.assertIn("other users", str(c.exception))
        self.assertEqual(os.listdir(shared), ["B.AppImage"], "no temp file staged there")
        os.chmod(shared, 0o700)
        self.assertIsNone(selfupdate.folder_problem(shared))
        os.chmod(shared, 0o770)         # (an ancestor too)
        inner = os.path.join(shared, "in")
        os.mkdir(inner, 0o700)
        with mock.patch.object(selfupdate, "_private_group", return_value=False):
            self.assertIsNotNone(selfupdate.folder_problem(inner, home="/"))
        os.chmod(shared, 0o700)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the AppImage's in-place update: Linux only (POSIX file modes, owners, dir fds)")
    def test_user_private_group_folders_are_accepted(self):
        import pwd
        d = tempfile.mkdtemp()
        os.chmod(d, 0o775)
        me = pwd.getpwuid(os.getuid())
        fake = type("G", (), {"gr_name": me.pw_name, "gr_mem": []})()
        with mock.patch("grp.getgrgid", return_value=fake):
            real = os.stat(d)
            if real.st_gid == me.pw_gid:
                self.assertIsNone(selfupdate.folder_problem(d), "775 user:user is the usual private-group home")
            # a shared group: another member, or a different name, or not the primary group
            for g in (type("G", (), {"gr_name": me.pw_name, "gr_mem": ["bob"]})(),
                      type("G", (), {"gr_name": "staff", "gr_mem": []})()):
                with mock.patch("grp.getgrgid", return_value=g):
                    self.assertIn("other users", selfupdate.folder_problem(d))
        with mock.patch.object(selfupdate, "_private_group", return_value=False):
            self.assertIn("other users", selfupdate.folder_problem(d))
        self.assertTrue(selfupdate._private_group.__doc__)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the AppImage's in-place update: Linux only (POSIX file modes, owners, dir fds)")
    def test_temp_file_swap_and_target_swap_are_caught(self):
        real = os.path.join(self.adir, "B.AppImage")
        Path(real).write_bytes(ELF + b"old")
        os.environ["APPIMAGE"] = real
        original = selfupdate._stream

        def swapping(net, url, size, digest, f, progress):
            original(net, url, size, digest, f, progress)
            part = [n for n in os.listdir(self.adir) if n.startswith(selfupdate.PART_PREFIX)][0]
            os.remove(os.path.join(self.adir, part))                    # (someone swaps the temp name)
            Path(self.adir, part).write_bytes(b"evil")
        with mock.patch.object(selfupdate, "_open", opener(self.appimage_release())), \
                mock.patch.object(selfupdate, "_stream", swapping):
            with self.assertRaises(selfupdate.UpdateError):
                selfupdate.download(FakeNet(), "1.5.5-beta", real)
        self.assertEqual(Path(real).read_bytes(), ELF + b"old", "the unchecked bytes were not installed")

        def swapping_target(net, url, size, digest, f, progress):
            original(net, url, size, digest, f, progress)
            os.remove(real)
            Path(real).write_bytes(ELF + b"someone else's")
        with mock.patch.object(selfupdate, "_open", opener(self.appimage_release())), \
                mock.patch.object(selfupdate, "_stream", swapping_target):
            with self.assertRaises(selfupdate.UpdateError):
                selfupdate.download(FakeNet(), "1.5.5-beta", real)
        self.assertEqual(Path(real).read_bytes(), ELF + b"someone else's")
        self.assertEqual([n for n in os.listdir(self.adir) if n.startswith(selfupdate.PART_PREFIX)], [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "the AppImage's in-place update: Linux only (POSIX file modes, owners, dir fds)")
    def test_part_is_never_executable_and_leftovers_are_cleaned(self):
        real = os.path.join(self.adir, "B.AppImage")
        Path(real).write_bytes(ELF + b"old")
        os.environ["APPIMAGE"] = real
        seen = []
        original = selfupdate._stream

        def watching(net, url, size, digest, f, progress):
            seen.append(os.fstat(f.fileno()).st_mode & 0o777)
            original(net, url, size, digest, f, progress)
        mine = Path(self.adir, selfupdate.PART_PREFIX + "dead.part")
        mine.write_bytes(b"half")
        mine.chmod(0o755)
        keep = Path(self.adir, "notes.part")
        keep.write_bytes(b"x")
        with mock.patch.object(selfupdate, "_open", opener(self.appimage_release())), \
                mock.patch.object(selfupdate, "_stream", watching):
            selfupdate.download(FakeNet(), "1.5.5-beta", real)
        self.assertEqual(seen, [0o600], "not executable while it is a partial file")
        self.assertFalse(mine.exists(), "a leftover of ours is removed")
        self.assertTrue(keep.exists(), "other files are not touched")

    def test_redirect_hops_are_checked_before_they_are_followed(self):
        import urllib.request
        h = selfupdate._GuardRedirect()
        req = urllib.request.Request("https://github.com/x")
        for bad in ("http://github.com/y", "https://evil.example.com/y", "https://github.com.evil.com/y",
                    "https://github.com:8443/y", "https://user@github.com/y", "file:///etc/passwd"):
            with self.assertRaises(selfupdate.UpdateError, msg=bad):
                h.redirect_request(req, None, 302, "Found", {}, bad)
        for good in ("https://release-assets.githubusercontent.com/a", "https://objects.githubusercontent.com/a",
                     "https://github.com/y"):
            self.assertIsNotNone(h.redirect_request(req, None, 302, "Found", {}, good))
        with self.assertRaises(selfupdate.UpdateError):
            selfupdate._open(urllib.request.Request("https://evil.example.com/x"), 5)
        with self.assertRaises(selfupdate.UpdateError):             # (the metadata answer's own final URL)
            selfupdate._check_url("https://example.com/")

    def test_not_packaged_messages_name_the_path(self):
        env = {}
        m = selfupdate.not_packaged_message("/tmp/.mount_BeamNGabc/usr/bin/BeamNG.Earth", env)
        self.assertIn("/tmp/.mount_BeamNGabc/usr/bin/BeamNG.Earth", m)
        self.assertIn("own AppImage", m)
        self.assertIn("extracted", selfupdate.not_packaged_message("/h/squashfs-root/AppRun", env))
        self.assertIn("Host", selfupdate.not_packaged_message("/h/BeamNG.Earth-Host", env))
        self.assertIn("/h/foo/start.bin", selfupdate.not_packaged_message("/h/foo/start.bin", env))
        with mock.patch("selfupdate.packaged_path", return_value="/h/squashfs-root/AppRun"):
            with self.assertRaises(selfupdate.UpdateError) as c:
                selfupdate.download(FakeNet(), "1.5.5-beta")
        self.assertIn("squashfs-root", str(c.exception))

    def test_app_path_survives_a_stripped_environment(self):
        """The mount's binary is what sys.executable is: the AppImage's path comes from BNE_APP_PATH / ARGV0."""
        mount = "/tmp/.mount_BeamNGx/usr/bin/BeamNG.Earth"
        self.assertEqual(selfupdate.packaged_path({"BNE_APP_PATH": "/d/B"}, True, mount), "/d/B")
        self.assertEqual(selfupdate.asset_suffix("/d/B", {"BNE_APP_PATH": "/d/B"}), ".AppImage")
        me = os.path.join(self.dir, "B")
        Path(me).write_bytes(b"x")
        env = {"APPDIR": "/tmp/.mount_BeamNGx", "ARGV0": "./B", "OWD": self.dir}
        self.assertEqual(selfupdate.packaged_path(env, True, mount), me)
        env = {"APPIMAGE": me}
        self.assertEqual(selfupdate.note_app_path(env), me)
        self.assertEqual(env["BNE_APP_PATH"], me)
        self.assertEqual(selfupdate.packaged_path({"BNE_APP_PATH": env["BNE_APP_PATH"]}, True, mount), me)

    def test_bad_checksum_deleted(self):
        with mock.patch.object(selfupdate, "_open", opener(release(), body=b"tampered")):
            with self.assertRaises(selfupdate.UpdateError):
                selfupdate.download(FakeNet(), "1.5.5-beta", self.me)
        self.assertEqual(sorted(os.listdir(self.dir)), ["BeamNG.Earth-1.5.5-beta.exe"], "nothing left behind")
        self.assertIsNone(selfupdate.staged("1.5.5-beta", self.me))

    def test_up_to_date_and_source(self):
        with mock.patch.object(selfupdate, "_open", opener(release())):
            with self.assertRaises(selfupdate.UpdateError):
                selfupdate.download(FakeNet(), "9.9.9-beta", self.me)
        with mock.patch.object(selfupdate, "packaged_path", return_value=None):
            with self.assertRaises(selfupdate.UpdateError):
                selfupdate.download(FakeNet(), "1.5.5-beta")

    def test_blocked_version_remembered(self):
        """GitHub #823: a downloaded copy Windows would not start (Smart App Control) is dropped and its version kept,
        so the update check does not offer it again; a plain drop remembers nothing."""
        with mock.patch.object(selfupdate, "_open", opener(release())):
            selfupdate.download(FakeNet(), "1.5.5-beta", self.me)
        self.assertIsNone(selfupdate.blocked(self.me))
        selfupdate.drop_staged(self.me, blocked_by="smart_app_control")
        self.assertIsNone(selfupdate.staged("1.5.5-beta", self.me), "dropped")
        self.assertEqual(selfupdate.blocked(self.me), {"version": "9.9.9-beta", "by": "smart_app_control"})

    def test_changed_file_not_run(self):
        with mock.patch.object(selfupdate, "_open", opener(release())):
            _v, path = selfupdate.download(FakeNet(), "1.5.5-beta", self.me)
        with open(path, "ab") as f:
            f.write(b"x")
        self.assertIsNone(selfupdate.staged("1.5.5-beta", self.me))


class PruneTest(unittest.TestCase):
    """GitHub #900: the old copies beside the running one go, except the ones a shortcut or a way back needs."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def files(self, *names, fetched=True):
        """The files, noted as downloaded by the updater (fetched) unless told otherwise."""
        for n in names:
            Path(self.dir, n).write_bytes(b"x")
            if fetched:
                selfupdate.note_downloaded(os.path.join(self.dir, n))

    def left(self):
        """The files in the folder, less the updater's notes."""
        return sorted(n for n in os.listdir(self.dir) if n not in (selfupdate.KEEP, selfupdate.DOWNLOADED))

    def test_keeps_the_previous_and_the_oldest_while_no_shortcut_is_known(self):
        self.files("BeamNG.Earth-1.8.0-beta.exe", "BeamNG.Earth-1.8.1-beta.exe", "BeamNG.Earth-1.8.1-beta.dev.3.exe",
                   "BeamNG.Earth-1.8.2-beta.exe", "BeamNG.Earth-1.9.0-beta.exe", "BeamNG.Earth-1.8.0-beta.zip",
                   "notes.txt", "BeamNG.Earth-1.8.0-beta-x86_64.AppImage")
        me = os.path.join(self.dir, "BeamNG.Earth-1.8.2-beta.exe")
        gone = selfupdate.prune_old("1.8.2-beta", me)
        self.assertEqual(sorted(gone), ["BeamNG.Earth-1.8.1-beta.exe"], "(beta.dev.3 is after beta: the previous)")
        self.assertEqual(self.left(), ["BeamNG.Earth-1.8.0-beta-x86_64.AppImage", "BeamNG.Earth-1.8.0-beta.exe",
                                       "BeamNG.Earth-1.8.0-beta.zip", "BeamNG.Earth-1.8.1-beta.dev.3.exe",
                                       "BeamNG.Earth-1.8.2-beta.exe", "BeamNG.Earth-1.9.0-beta.exe", "notes.txt"],
                         "this copy, a newer one, other kinds of file and the AppImage are left alone")

    def test_the_hand_over_source_is_kept_and_the_oldest_then_goes(self):
        self.files("BeamNG.Earth-1.7.0.exe", "BeamNG.Earth-1.7.4.exe", "BeamNG.Earth-1.8.0-beta.exe",
                   "BeamNG.Earth-1.8.1-beta.exe", "BeamNG.Earth-1.8.2-beta.exe")
        me = os.path.join(self.dir, "BeamNG.Earth-1.8.2-beta.exe")
        selfupdate.note_started_from(os.path.join(self.dir, "BeamNG.Earth-1.7.4.exe"), me)
        selfupdate.note_started_from(os.path.join(self.dir, "BeamNG.Earth-1.7.4.exe"), me)
        selfupdate.note_started_from(os.path.join(tempfile.gettempdir(), "BeamNG.Earth-1.0.0.exe"), me)
        self.assertEqual(json.loads(Path(self.dir, selfupdate.KEEP).read_text())["started_from"],
                         ["BeamNG.Earth-1.7.4.exe"], "noted once, only from this folder")
        gone = selfupdate.prune_old("1.8.2-beta", me)
        self.assertEqual(sorted(gone), ["BeamNG.Earth-1.7.0.exe", "BeamNG.Earth-1.8.0-beta.exe"])
        self.assertIn("BeamNG.Earth-1.7.4.exe", self.left(), "the shortcut's copy kept")
        self.assertIn("BeamNG.Earth-1.8.1-beta.exe", self.left(), "the previous version kept")

    def test_nothing_for_a_source_copy_or_a_single_old_copy(self):
        self.files("BeamNG.Earth-1.8.1-beta.exe", "BeamNG.Earth-1.8.2-beta.exe")
        me = os.path.join(self.dir, "BeamNG.Earth-1.8.2-beta.exe")
        self.assertEqual(selfupdate.prune_old("1.8.2-beta", me), [])
        self.assertEqual(selfupdate.prune_old("1.8.2-beta", os.path.join(self.dir, "start.py")), [])
        self.assertEqual(selfupdate.prune_old("not a version", me), [])
        self.assertEqual(len(self.left()), 2)

    def test_only_the_updaters_own_downloads_go(self):
        """A copy the player downloaded by hand (a shortcut may point at it before any hand-over noted it), and every
        copy from before the downloaded list existed, stays, even on the first run after an update."""
        self.files("BeamNG.Earth-1.7.0.exe", "BeamNG.Earth-1.7.4.exe", fetched=False)
        self.files("BeamNG.Earth-1.8.0-beta.exe", "BeamNG.Earth-1.8.1-beta.exe", "BeamNG.Earth-1.8.2-beta.exe")
        me = os.path.join(self.dir, "BeamNG.Earth-1.8.2-beta.exe")
        gone = selfupdate.prune_old("1.8.2-beta", me)
        self.assertEqual(gone, [], "of the two fetched older copies, the previous and the oldest are both kept")
        self.files("BeamNG.Earth-1.7.9-beta.exe")
        gone = selfupdate.prune_old("1.8.2-beta", me)
        self.assertEqual(gone, ["BeamNG.Earth-1.8.0-beta.exe"])
        self.assertIn("BeamNG.Earth-1.7.0.exe", self.left(), "a hand-downloaded copy is never touched")
        self.assertIn("BeamNG.Earth-1.7.4.exe", self.left())

    def test_nothing_without_the_downloaded_list(self):
        self.files("BeamNG.Earth-1.8.0.exe", "BeamNG.Earth-1.8.1.exe", "BeamNG.Earth-1.8.2.exe",
                   "BeamNG.Earth-1.8.3.exe", fetched=False)
        me = os.path.join(self.dir, "BeamNG.Earth-1.8.3.exe")
        self.assertEqual(selfupdate.prune_old("1.8.3", me), [])
        self.assertEqual(len(self.left()), 4)

    def test_a_locked_copy_is_not_reported(self):
        self.files("BeamNG.Earth-1.8.0.exe", "BeamNG.Earth-1.8.1.exe", "BeamNG.Earth-1.8.2.exe", "BeamNG.Earth-1.8.3.exe")
        me = os.path.join(self.dir, "BeamNG.Earth-1.8.3.exe")
        self.assertEqual(selfupdate.prune_old("1.8.3", me, remove=lambda p: None), [])


class UpdateNowTest(unittest.TestCase):
    """earthd's update_now: the in-game "Update now" downloads only the version the notice showed (PR #1484)."""
    def connection(self):
        import asyncio
        from types import SimpleNamespace
        import earthd
        c = earthd.Connection.__new__(earthd.Connection)
        c.s = SimpleNamespace(ui_pool=None, net=FakeNet())
        c.out = []
        c.send = c.out.append
        c.check_update = mock.AsyncMock()
        return c, asyncio.run

    def test_a_request_without_a_version_downloads_nothing_and_says_why(self):
        """A mod older than this app (the launcher's --keep-mod, or a game that kept its Lua) sends update_now without
        the version it showed: nothing is downloaded, and its notice says why (Codex r1 P2-7 on #1484)."""
        c, run = self.connection()
        with mock.patch.object(selfupdate, "download") as download:
            run(c.update_now(None))
        download.assert_not_called()
        self.assertEqual(len(c.out), 1)
        self.assertEqual((c.out[0]["type"], c.out[0]["state"], c.out[0].get("reason")),
                         ("update_status", "error", "mod_too_old"))
        self.assertIn("older than the app", c.out[0]["text"])
        self.assertIn("Nothing was downloaded", c.out[0]["text"])

    def test_a_malformed_version_downloads_nothing(self):
        for value in ("", "latest", "1.0.0/../x", ["1.0.0"], 1, True):
            with self.subTest(value=value):
                c, run = self.connection()
                with mock.patch.object(selfupdate, "download") as download:
                    run(c.update_now(value))
                download.assert_not_called()
                self.assertEqual([m["state"] for m in c.out], ["error"])

    def test_the_shown_version_is_pinned_and_every_status_names_it(self):
        c, run = self.connection()
        with mock.patch.object(selfupdate, "download", return_value=("9.9.9-beta", "/x/BeamNG.Earth-9.9.9-beta.exe")) \
                as download, mock.patch.object(selfupdate, "packaged_path", return_value="/x/BeamNG.Earth-1.0.0.exe"):
            run(c.update_now("9.9.9-beta"))
        self.assertEqual(download.call_args.kwargs["expected_version"], "9.9.9-beta")
        self.assertEqual([m["state"] for m in c.out], ["progress", "ready"])
        self.assertTrue(all(m["offerVersion"] == "9.9.9-beta" for m in c.out))

    def test_a_changed_release_downloads_nothing_and_offers_the_current_one(self):
        c, run = self.connection()
        with mock.patch.object(selfupdate, "download", side_effect=selfupdate.UpdateOfferChanged(selfupdate.OFFER_CHANGED)):
            run(c.update_now("9.9.9-beta"))
        self.assertEqual((c.out[-1]["state"], c.out[-1]["reason"], c.out[-1]["offerVersion"]),
                         ("error", "offer_changed", "9.9.9-beta"))
        c.check_update.assert_awaited_once()

    def test_an_unexpected_error_is_logged_readably(self):
        import earthd
        c, run = self.connection()
        with mock.patch.object(selfupdate, "download", side_effect=RuntimeError("boom")), \
                self.assertLogs(earthd.log, "WARNING") as logs:
            run(c.update_now("9.9.9-beta"))
        self.assertEqual([r.getMessage() for r in logs.records], ["update now: RuntimeError: boom"])
        self.assertEqual(c.out[-1]["text"], "RuntimeError: boom")


if __name__ == "__main__":
    unittest.main()
