"""addonrun.py and the add-ons' local list: a mod zip's own GE code (mod_code: its extensions and modules, not the game's
own files it replaces, never BeamNG.Earth's), the local list's entries (a Local badge, a list id's place, a file
on this computer installed with its own hash), and a companion installed, started with this app's Python, given the
feed's address, stopped and removed."""
import io
import json
import os
import shutil
import subprocess
import stat
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
import hashlib
import threading
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import addonrun  # noqa: E402
import addons  # noqa: E402
import apppaths  # noqa: E402


def zip_of(names):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in names:
            z.writestr(n, b"-- x")
    return buf.getvalue()



# (no online add-on list in these tests: addons.REGISTRY_URL points at the real data repo, and a fetch through the
# scripted transports here took minutes and replaced the lists under test)
_no_online = mock.patch.object(addons, "REGISTRY_URL", "")


def setUpModule():
    _no_online.start()


def tearDownModule():
    _no_online.stop()

class ModCodeTest(unittest.TestCase):
    def test_own_code_only(self):
        d = tempfile.mkdtemp(prefix="modcode_")
        game = os.path.join(d, "game")
        os.makedirs(os.path.join(game, "lua", "ge", "extensions", "career"))
        open(os.path.join(game, "lua", "ge", "extensions", "career", "career.lua"), "w").close()
        p = os.path.join(d, "m.zip")
        with open(p, "wb") as f:
            f.write(zip_of(["lua/ge/extensions/freight/core.lua", "lua/ge/extensions/freight/tiles/n0e10.lua",
                            "lua/ge/extensions/career/career.lua", "lua/ge/extensions/beamngEarth/x.lua",
                            "scripts/freight/modScript.lua", "ui/modules/apps/Freight/app.js"]))
        c = addonrun.mod_code(p, game)
        self.assertEqual(c["extensions"], ["freight_core", "freight_tiles_n0e10"])
        self.assertEqual(c["modules"], ["freight/core", "freight/tiles/n0e10"])
        self.assertEqual(c["overrides"], 1, "the game's own career.lua it replaces: a restart")
        self.assertTrue(c["ui"])
        self.assertFalse(c["vehicle"])
        self.assertEqual(addonrun.mod_code(p)["overrides"], 1, "without the game's folder: its stock top folders")
        self.assertEqual(addonrun.mod_code(os.path.join(d, "none.zip"))["extensions"], [])


class FakeNet:
    def get(self, url, **kw):
        raise addons.netfetch.FetchError(url, "api.github.com", status=503)


COMPANION = '''
import os, sys, time
open("seen.txt", "w").write(os.environ.get("BNE_FEED", "") + " " + " ".join(sys.argv[1:]))
while True:
    time.sleep(0.2)
'''


class LocalCompanionTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="addonlocal_")
        self.script = os.path.join(self.d, "tool_v1.py")
        with open(self.script, "w") as f:
            f.write(COMPANION)
        os.makedirs(os.path.join(self.d, "data", "addons"))
        reg = {"format": 1, "addons": [{
            "id": "tool", "name": "Tool", "author": "someone", "repo": "someone/tool", "kind": "companion",
            "summary": "s", "licence": "l", "asset": r"^tool.*\.py$",
            "local": {"file": self.script, "tag": "v1-local"},
            "run": {"args": ["--feed"], "page": "http://127.0.0.1:47999/map", "port": 47999, "lan": True}}]}
        with open(os.path.join(self.d, "data", "addons", addons.LOCAL_NAME), "w") as f:
            json.dump(reg, f)
        bundled = addons.parse_registry({"format": 1, "addons": [{
            "id": "tool", "name": "Tool", "author": "someone", "repo": "someone/tool", "kind": "companion",
            "summary": "s", "licence": "l", "asset": r"^tool.*\.py$"}]})
        self.a = addons.Addons(os.path.join(self.d, "user"), os.path.join(self.d, "cache"), FakeNet(), version="9.9",
                               registry=bundled, data_dir=os.path.join(self.d, "data"),
                               feed_url="http://127.0.0.1:47615")
        self.addCleanup(self.a.runner.stop_all)

    def offer(self):
        return self.a.cards()[0]["offer"]

    def test_local_entry_in_the_list_ids_place(self):
        cards = self.a.cards()
        self.assertEqual(len(cards), 1)
        c = cards[0]
        self.assertTrue(c["local"])
        self.assertTrue(c["canInstall"], "a local file installs although GitHub does not answer")
        self.assertEqual(c["latest"], "v1-local")

    def test_bundled_companion_without_run_is_downloads_only(self):
        os.remove(self.a.local_path())
        c = self.a.cards()[0]
        self.assertFalse(c["canInstall"])
        with self.assertRaisesRegex(addons.AddonError, "not installed from here"):
            self.a.stage("tool", consent=True)

    def test_local_entries_only_from_the_local_list(self):
        with self.assertRaises(ValueError):
            addons._entry({"id": "x1", "name": "n", "author": "a", "repo": "a/b", "kind": "companion", "summary": "s",
                           "licence": "l", "asset": "x", "local": {"file": "/tmp/x.py"}})

    def test_install_start_stop_remove(self):
        self.a.cards()
        with self.assertRaisesRegex(addons.AddonError, "notice"):
            self.a.stage("tool", consent=False)
        with self.assertRaises(addons.OfferError):
            self.a.stage("tool", consent=True, offer="0" * 64)
        self.assertIsNone(self.a.runner.installed("tool"))
        self.assertIsNone(self.a.stage("tool", consent=True, offer=self.offer()))
        d = self.a.runner.dir("tool")
        self.assertTrue(os.path.isfile(os.path.join(d, "tool_v1.py")))
        with self.assertRaisesRegex(addons.AddonError, "up to date"):
            self.a.stage("tool", consent=True, offer=self.a.cards()[0]["offer"])
        self.a.run_op("tool", "start")
        seen = os.path.join(d, "seen.txt")
        end = time.monotonic() + 20
        while not os.path.exists(seen) and time.monotonic() < end:
            time.sleep(0.1)
        with open(seen) as f:
            self.assertEqual(f.read(), "http://127.0.0.1:47615 --feed", "the feed's address and its run args")
        c = self.a.cards()[0]
        self.assertTrue(c["running"] and c["installed"])
        self.assertEqual(c["version"], "v1-local")
        self.assertTrue(self.a.openable("http://127.0.0.1:47999/map") and not self.a.openable("http://127.0.0.1:1/x"))
        self.a.run_op("tool", "autostart_on")
        self.assertTrue(self.a.cards()[0]["autostart"])
        self.a.run_op("tool", "stop")
        self.assertFalse(self.a.runner.running("tool"))
        self.assertNotIn("exitCode", self.a.cards()[0], "a Stop is no error")
        self.a.autostart()
        self.assertTrue(self.a.runner.running("tool"), "started with BeamNG.Earth")
        self.a.run_op("tool", "uninstall")
        self.assertFalse(os.path.exists(d))
        self.assertFalse(self.a.cards()[0]["installed"])


class AddFromGitHubTest(unittest.TestCase):
    def make(self, repo_info, rels):
        d = tempfile.mkdtemp(prefix="addrepo_")
        a = addons.Addons(os.path.join(d, "user"), os.path.join(d, "cache"), FakeNet(), registry=addons.parse_registry(
            {"format": 1, "addons": [{"id": "known", "name": "K", "author": "x", "repo": "Owner/Known", "kind": "link",
                                      "summary": "s", "licence": "l", "asset": ""}]}), data_dir=os.path.join(d, "data"))
        pages = {"/repos/someone/cool-mod": repo_info, "/repos/Owner/Known": {"full_name": "Owner/Known"},
                 "/repos/someone/cool-mod/releases": rels}

        def get(url, accept=None, fresh=False):
            for k, v in pages.items():
                if url.split("api.github.com")[1].split("?")[0].lower() == k.lower():     # (as GitHub: any case)
                    return json.dumps(v), 0.0, False
            raise addons.AddonError("GitHub did not answer (404)")
        a.github.get = get
        return a

    def test_a_zip_release_is_a_game_mod(self):
        a = self.make({"full_name": "someone/Cool-Mod", "description": "A mod", "license": {"name": "MIT License"}},
                      [{"tag_name": "v2", "prerelease": True, "assets": [{"name": "x.py"}]},
                       {"tag_name": "v1", "assets": [{"name": "Cool_Mod_v1.zip"}]}])
        aid = a.add_repo("https://github.com/someone/cool-mod/releases/tag/v1")
        e = a.entry(aid)
        self.assertEqual((aid, e["kind"], e["modFile"], e["added"], e["licence"]),
                         ("cool-mod", "beamng-mod", "cool-mod.zip", True, "MIT License"))
        with open(a.local_path()) as f:
            self.assertEqual([x["id"] for x in json.load(f)["addons"]], ["cool-mod"])
        self.assertTrue([c for c in a.cards() if c["id"] == aid][0]["added"])
        self.assertEqual(a.add_repo("someone/cool-mod"), aid, "pasted again: the same entry")
        a.forget(aid)
        with self.assertRaises(addons.AddonError):
            a.entry(aid)
        with self.assertRaisesRegex(addons.AddonError, "only add-ons you added"):
            a.forget("known")

    def test_a_py_release_is_a_program_and_known_ones_are_not_added_twice(self):
        a = self.make({"full_name": "someone/cool-mod"}, [{"tag_name": "v1", "assets": [{"name": "tool.py"}]}])
        self.assertEqual(a.entry(a.add_repo("someone/cool-mod"))["kind"], "companion")
        self.assertEqual(a.add_repo("owner/known"), "known")

    def test_refused(self):
        a = self.make({"full_name": "someone/cool-mod"}, [])
        with self.assertRaisesRegex(addons.AddonError, "no release"):
            a.add_repo("someone/cool-mod")
        for bad in ("not a repo", "a/../b", "https://gitlab.com/a/b", ""):
            with self.assertRaises(addons.AddonError):
                a.add_repo(bad)
        with self.assertRaisesRegex(addons.AddonError, "could not read"):
            a.add_repo("nobody/nothing")


class OptionsTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="addonopts_")
        script = os.path.join(self.d, "tool_v1.py")
        with open(script, "w") as f:
            f.write(COMPANION)
        reg = addons.parse_registry({"format": 1, "addons": [{
            "id": "tool", "name": "Tool", "author": "someone", "repo": "someone/tool", "kind": "companion",
            "summary": "s", "licence": "l", "asset": r"^tool.*\.py$", "local": {"file": script, "tag": "v1"},
            "run": {"args": ["--feed"], "page": "http://127.0.0.1:{port}/map", "lan": True},
            "options": [{"key": "port", "label": "Port", "type": "int", "default": 47700, "min": 1024, "max": 65535,
                         "arg": "--port"},
                        {"key": "fast", "label": "Fast", "type": "bool", "arg": "--fast", "env": "BNE_FAST"},
                        {"key": "units", "label": "Units", "type": "choice", "choices": ["km/h", "mph"], "env": "BNE_UNITS"}]}]},
            local=True)
        self.a = addons.Addons(os.path.join(self.d, "user"), os.path.join(self.d, "cache"), FakeNet(), registry=reg,
                               data_dir=os.path.join(self.d, "data"))
        self.addCleanup(self.a.runner.stop_all)

    def test_defaults_values_args_and_page(self):
        e = self.a.entry("tool")
        self.assertEqual(self.a.values(e), {"port": 47700, "fast": False, "units": "km/h"})
        self.assertEqual(self.a.run_args(e), (["--feed", "--port", "47700"], {"BNE_FAST": "0", "BNE_UNITS": "km/h"}))
        self.assertEqual(self.a.page(e), "http://127.0.0.1:47700/map")
        self.assertFalse(self.a.set_options("tool", {"port": 47800, "fast": True, "units": "mph", "other": 1}))
        self.assertEqual(self.a.run_args(e), (["--feed", "--port", "47800", "--fast"], {"BNE_FAST": "1", "BNE_UNITS": "mph"}))
        c = self.a.cards()[0]
        self.assertEqual(c["page"], "http://127.0.0.1:47800/map")
        self.assertEqual({o["key"]: o["value"] for o in c["options"]}, {"port": 47800, "fast": True, "units": "mph"})
        self.assertTrue(self.a.openable("http://127.0.0.1:47800/map") and not self.a.openable("http://127.0.0.1:47700/map"))
        for bad in ({"port": 80}, {"port": "x"}, {"port": True}, {"units": "knots"}, {"fast": "yes"}):
            with self.assertRaisesRegex(addons.AddonError, "not a valid value"):
                self.a.set_options("tool", bad)
        self.assertEqual(self.a.values(e)["port"], 47800, "a refused save changes nothing")

    def test_a_running_program_restarts_with_them(self):
        self.a.cards()
        self.a.stage("tool", consent=True, offer=self.a.cards()[0]["offer"])
        self.a.run_op("tool", "start")
        seen = os.path.join(self.a.runner.dir("tool"), "seen.txt")
        end = time.monotonic() + 20
        while not os.path.exists(seen) and time.monotonic() < end:
            time.sleep(0.1)
        os.remove(seen)
        self.assertTrue(self.a.set_options("tool", {"port": 47901}))
        # (the restarted program creates seen.txt and then writes its arguments: wait for the text, not the file; the
        # mini PC lane read it empty in between, gate 317)
        end, text = time.monotonic() + 20, ""
        while "--port" not in text and time.monotonic() < end:
            time.sleep(0.1)
            try:
                with open(seen) as f:
                    text = f.read()
            except OSError:
                pass
        self.assertIn("--port 47901", text)

    def test_bad_declarations_refused(self):
        for bad in ([{"key": "Port", "type": "int"}], [{"key": "p", "type": "float"}],
                    [{"key": "p", "type": "int", "env": "LD_PRELOAD"}], [{"key": "p", "type": "choice", "choices": []}],
                    [{"key": "p", "type": "int", "arg": "; rm -rf"}], [{"key": "p", "type": "int"}] * 2):
            with self.assertRaises(ValueError):
                addons.parse_options(bad)

    def test_a_mod_zips_own_declaration(self):
        p = os.path.join(self.d, "m.zip")
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("lua/ge/extensions/m/core.lua", "x")
            z.writestr(addons.MANIFEST, json.dumps({"options": [{"key": "level", "type": "int", "min": 1, "max": 5,
                                                                 "default": 3}]}))
        man = addonrun.mod_code(p)["manifest"]
        self.assertEqual(addons.parse_options(man["options"])[0]["default"], 3)


class DamagedZipTest(unittest.TestCase):
    """tq273 (Codex r273, r273b P2): a mod zip whose compressed data is damaged (zlib.error, EOFError, LZMAError,
    ZstdError) is not a usable zip; a damaged manifest alone leaves the mod's code listed (the list must not go
    blank)."""

    def zip_with(self, files, deflate, method=zipfile.ZIP_DEFLATED, skip=0):
        """The zip's bytes with deflate's compressed data (past skip header bytes: 9 for LZMA's) replaced by 0xff."""
        import struct
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w", method) as z:
            for n, data in files.items():
                z.writestr(n, data)
        raw = b.getvalue()
        zi = zipfile.ZipFile(io.BytesIO(raw)).getinfo(deflate)
        n, m = struct.unpack_from("<HH", raw, zi.header_offset + 26)
        at = zi.header_offset + 30 + n + m + skip
        k = zi.compress_size - skip
        return raw[:at] + b"\xff" * k + raw[at + k:]

    def methods(self):
        """(name, compression, header bytes kept): DEFLATE, LZMA, and Zstandard where this Python has it (3.14)."""
        out = [("deflate", zipfile.ZIP_DEFLATED, 0), ("lzma", zipfile.ZIP_LZMA, 9)]
        if hasattr(zipfile, "ZIP_ZSTANDARD"):
            out.append(("zstd", zipfile.ZIP_ZSTANDARD, 0))
        return out

    def test_damaged_manifest(self):
        d = tempfile.mkdtemp(prefix="modcode_")
        for name, method, skip in self.methods():
            with self.subTest(name):
                p = os.path.join(d, name + ".zip")
                with open(p, "wb") as f:
                    f.write(self.zip_with({"lua/ge/extensions/m/core.lua": b"x",
                                           addons.MANIFEST: json.dumps({"options": []}) * 40}, addons.MANIFEST,
                                          method, skip))
                with self.assertRaises(Exception):
                    zipfile.ZipFile(p).read(addons.MANIFEST)
                c = addonrun.mod_code(p)
                self.assertEqual(c["extensions"], ["m_core"], "its code is still known")
                self.assertIsNone(c["manifest"])


class FakeWindow:
    """apppaths.confirm's place: the answers in turn ("yes" by default), and the texts it was asked."""

    def __init__(self, *answers):
        self.answers, self.texts = list(answers), []

    def __call__(self, title, text, yes, no):
        self.texts.append(text)
        return self.answers.pop(0) if self.answers else "yes"


class PermissionTest(unittest.TestCase):
    """A companion's permission to run (docs/ADDONS.md): the question outside the game, the installed file's recorded
    source, and every start's check. No process is started: the runner's Popen is a fake."""
    REPO = "someone/tool"

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="addonperm_")
        self.data = os.path.join(self.d, "data")
        self.user = os.path.join(self.d, "user", "current")
        os.makedirs(os.path.join(self.data, "addons"))
        os.makedirs(self.user)
        self.files = {}                 # url -> bytes
        self.rels = {}                  # repo (lower case) -> its releases, newest first

        class P:
            pid, returncode = 4242, None

            def poll(self):
                return self.returncode

            def terminate(self):
                self.returncode = 0

            def wait(self, timeout=None):
                return 0
        popen = mock.patch.object(addonrun.subprocess, "Popen", side_effect=lambda *a, **k: P())
        self.popen = popen.start()
        self.addCleanup(popen.stop)

    def release(self, repo, tag, body=b"print(1)", name="tool.py"):
        url = f"https://github.com/{repo}/releases/download/{tag}/{name}"
        self.files[url] = body
        self.rels.setdefault(repo.lower(), []).insert(0, {"tag_name": tag, "assets": [{
            "name": name, "size": len(body), "digest": "sha256:" + hashlib.sha256(body).hexdigest(),
            "browser_download_url": url}]})

    def entry(self, repo=REPO, aid="tool", **over):
        return dict({"id": aid, "name": "Tool", "author": "someone", "repo": repo, "kind": "companion", "summary": "s",
                     "licence": "l", "asset": r"\.py$", "run": {"args": []}}, **over)

    def local(self, *entries):
        with open(os.path.join(self.data, "addons", addons.LOCAL_NAME), "w") as f:
            json.dump({"format": 1, "addons": list(entries)}, f)

    def make(self, *official, window=None, run="1"):
        self.window = window or FakeWindow()
        a = addons.Addons(self.user, os.path.join(self.d, "cache"), FakeNet(), data_dir=self.data,
                          registry=addons.parse_registry({"format": 1, "addons": list(official)}),
                          approvals=apppaths.Approvals(self.data, confirm=self.window, run=run))

        def get(url, accept=None, fresh=False):
            path = url.split("api.github.com/repos/")[1].split("?")[0]
            repo = "/".join(path.split("/")[:2])
            if repo.lower() in self.rels and path.endswith("/releases"):
                return json.dumps(self.rels[repo.lower()]), 0.0, False
            if repo.lower() in self.rels and path == repo:
                return json.dumps({"full_name": repo}), 0.0, False
            raise addons.AddonError("GitHub did not answer (404)")

        def download(url, dest, size, progress):
            with open(dest, "wb") as f:
                f.write(self.files[url])
        a.github.get, a._download = get, download
        return a

    def old_install(self, a, body, aid="tool", **state):
        """A copy an older version installed: no source in its state."""
        os.makedirs(a.runner.dir(aid), exist_ok=True)
        with open(os.path.join(a.runner.dir(aid), "tool.py"), "wb") as f:
            f.write(body)
        a.runner.save_state(aid, file="tool.py", tag="v0", sha256=hashlib.sha256(body).hexdigest(), **state)

    def refused(self, why, fn, *args, **kw):
        n = self.popen.call_count
        with self.assertRaisesRegex(addons.AddonError, why):
            fn(*args, **kw)
        self.assertEqual(self.popen.call_count, n, "nothing was started")

    def test_a_runner_without_a_check_starts_nothing(self):
        a = self.make(self.entry())
        self.old_install(a, b"x")
        with self.assertRaisesRegex(RuntimeError, "permission"):
            addonrun.Runner(a.data).start("tool")
        self.popen.assert_not_called()

    def test_official_and_hand_written_entries_open_no_window(self):
        self.release(self.REPO, "v1")
        script = os.path.join(self.d, "mine.py")
        with open(script, "w") as f:
            f.write("print(2)")
        self.local(self.entry("me/mine", "mine", local={"file": script}))
        a = self.make(self.entry())
        for aid in ("tool", "mine"):
            a.stage(aid, consent=True)
            a.run_op(aid, "start")
        self.assertEqual((self.window.texts, self.popen.call_count), ([], 2))

    def test_added_no_then_yes_in_the_next_run(self):
        self.release(self.REPO, "v1")
        self.local(self.entry(added=True))
        a = self.make(window=FakeWindow("no"))
        told = []
        for _ in range(2):
            self.refused("Not allowed", a.stage, "tool", consent=True, progress=lambda *p: told.append(p))
        self.assertEqual(len(self.window.texts), 1, "a No is not asked again in this run")
        self.assertEqual(told, [(0, 0, apppaths.WAITING)])
        self.assertIn("github.com/someone/tool", self.window.texts[0])
        self.assertFalse(os.path.exists(a.runner.dir("tool")), "nothing downloaded")
        b = self.make(run="2")
        b.stage("tool", consent=True)
        b.run_op("tool", "start")
        self.release(self.REPO, "v2", b"print(2)")
        b.stage("tool", consent=True)
        self.assertEqual(self.popen.call_count, 2, "the update started it again")
        self.assertEqual(len(self.window.texts), 1, "one Yes covers its later versions")
        b.run_op("tool", "uninstall")
        b.stage("tool", consent=True)
        self.assertEqual(len(self.window.texts), 2, "removed: its permission went with it")

    def test_remove_takes_the_permission_back_first(self):
        self.release(self.REPO, "v1")
        self.local(self.entry(added=True))
        a = self.make()
        a.stage("tool", consent=True)
        a.run_op("tool", "start")
        with mock.patch.object(a.approvals, "_write", side_effect=OSError("disk full")):
            self.refused("not removed.*disk full", a.run_op, "tool", "uninstall")
        self.assertTrue(a.runner.installed("tool"), "still there, for a new try")
        self.assertFalse(a.runner.running("tool"))
        key, seen, remove = apppaths.addon_key(self.REPO), [], a.runner.remove
        self.assertTrue(a.approvals.allowed(key))
        with mock.patch.object(a.runner, "remove", side_effect=lambda aid: (seen.append(a.approvals.allowed(key)),
                                                                            remove(aid))):
            a.run_op("tool", "uninstall")
        self.assertEqual(seen, [False], "taken back before the files go")
        self.assertIsNone(a.runner.installed("tool"))

    def test_remove_acts_on_the_install_shown(self):       # (PR #1484)
        self.release(self.REPO, "v1")
        self.local(self.entry(added=True))
        a = self.make()
        self.assertEqual(a.cards()[0]["removal"], "", "nothing to remove")
        a.stage("tool", consent=True)
        shown = a.cards()[0]["removal"]
        self.assertEqual(a.cards()[0]["removal"], shown)
        a.run_op("tool", "start")
        self.release(self.REPO, "v2", b"print(2)")
        a.stage("tool", consent=True)
        removes, key = a.runner.removes("tool"), apppaths.addon_key(self.REPO)
        for wrong in (shown, "", 3, {"a": 1}):
            with self.subTest(wrong), self.assertRaises(addons.RemovalError) as got:
                a.run_op("tool", "uninstall", removal=wrong)
            self.assertEqual(str(got.exception), addons.REMOVAL_CHANGED)
        self.assertEqual(a.runner.state("tool")["tag"], "v2")
        self.assertTrue(a.runner.running("tool") and a.approvals.allowed(key), "left alone: running, still allowed")
        self.assertEqual(a.runner.removes("tool"), removes, "and no install under way ended")
        shown = a.cards()[0]["removal"]
        a.run_op("tool", "uninstall", removal=shown)
        self.assertIsNone(a.runner.installed("tool"))
        self.refused("changed", a.run_op, "tool", "uninstall", removal=shown)
        a.stage("tool", consent=True)
        a.run_op("tool", "uninstall")       # (a caller that names none: as before)
        self.assertIsNone(a.runner.installed("tool"))

    def test_remove_with_a_damaged_record(self):
        self.release(self.REPO, "v1")
        self.local(self.entry(added=True))
        a = self.make()
        key, d = apppaths.addon_key(self.REPO), a.runner.dir("tool")
        records = [json.dumps({"file": "tool.py", "source": s}) for s in
                   ({"repo": [self.REPO]}, {"repo": {"a": 1}}, {"repo": 3}, {"repo": "no repository"}, {}, [self.REPO],
                    "x", None)]
        for text in records + ["{", "[]", '{"file": ["tool.py"]}', "[" * 200000]:
            with self.subTest(text[:60]):
                a.stage("tool", consent=True)
                self.assertTrue(a.approvals.allowed(key))
                with open(os.path.join(d, addonrun.STATE), "w") as f:
                    f.write(text)
                a.run_op("tool", "uninstall")
                self.assertFalse(os.path.exists(d))
                self.assertFalse(a.approvals.allowed(key))

    def test_remove_while_the_question_is_open(self):
        self.release(self.REPO, "v1", b"print(1)")
        self.release(self.REPO, "v2", b"print(2)")
        self.local(self.entry(added=True))
        texts = []

        def window(title, text, yes, no):
            texts.append(text)
            a.run_op("tool", "uninstall")
            return "yes"
        a = self.make(window=window)
        key = apppaths.addon_key(self.REPO)
        for fn, args, kw in ((a.run_op, ("tool", "start"), {}), (a.stage, ("tool",), {"consent": True})):
            with self.subTest(fn.__name__):
                self.old_install(a, b"print(1)")
                self.refused("Remove was pressed", fn, *args, **kw)
                self.assertFalse(a.approvals.allowed(key))
                self.assertFalse(os.path.exists(a.runner.dir("tool")))
        self.assertEqual(len(texts), 2)

        def blocked(aid):                   # (removed after Start's look at the files, before the window)
            a.run_op("tool", "uninstall")
            return addons.NO_PERMISSION
        self.old_install(a, b"print(1)")
        with mock.patch.object(a, "_blocked", side_effect=blocked):
            self.refused("Remove was pressed", a.run_op, "tool", "start")
        self.assertEqual(len(texts), 2, "no window for a program that is gone")
        self.assertFalse(a.approvals.allowed(key))

    def test_remove_while_github_is_read(self):
        self.release(self.REPO, "v1", b"print(1)")
        self.release(self.REPO, "v2", b"print(2)")
        key = apppaths.addon_key(self.REPO)
        for added in (True, False):
            for before in ("nothing", "a copy", "a copy and a Yes"):
                with self.subTest(added=added, before=before):
                    self.local(*[self.entry(added=True)] if added else [])
                    a = self.make(*[] if added else [self.entry()])
                    if before != "nothing":
                        self.old_install(a, b"print(1)")
                    if before == "a copy and a Yes":
                        a.approvals.allow(key)
                    get = a.github.get

                    def removed(url, accept=None, fresh=False):
                        a.run_op("tool", "uninstall")
                        return get(url, accept, fresh)
                    with mock.patch.object(a.github, "get", side_effect=removed), \
                            mock.patch.object(a, "_download") as download:
                        self.refused("Remove was pressed", a.stage, "tool", consent=True)
                    download.assert_not_called()
                    self.assertEqual(self.window.texts, [])
                    self.assertFalse(a.approvals.allowed(key))
                    self.assertFalse(os.path.exists(a.runner.dir("tool")))
                    a.stage("tool", consent=True)
                    self.assertEqual(len(self.window.texts), int(added), "Install pressed again: asked as usual")
                    a.run_op("tool", "uninstall")

    def test_remove_during_the_download(self):
        self.release(self.REPO, "v1", b"print(1)")
        self.release(self.REPO, "v2", b"print(2)")
        key = apppaths.addon_key(self.REPO)

        def before(a, fetch, *args):
            a.run_op("tool", "uninstall")
            fetch(*args)

        def written(a, fetch, rel, dest, progress):         # (gone before its checksum is read)
            get = a._download

            def download(*args):
                get(*args)
                a.run_op("tool", "uninstall")
            with mock.patch.object(a, "_download", side_effect=download):
                fetch(rel, dest, progress)

        def held(a, fetch, rel, dest, progress):            # (Windows: a file still open is not deleted)
            a.run_op("tool", "uninstall")
            os.makedirs(os.path.dirname(dest))
            fetch(rel, dest, progress)

        def checked(a, fetch, *args):
            fetch(*args)
            a.run_op("tool", "uninstall")
        for added in (True, False):
            for when in (before, written, held, checked):
                for update in (False, True):
                    with self.subTest(when.__name__, added=added, update=update):
                        self.local(*[self.entry(added=True)] if added else [])
                        a = self.make(*[] if added else [self.entry()])
                        if update:
                            self.old_install(a, b"print(1)")
                            a.approvals.allow(key)
                            a.run_op("tool", "start")
                        fetch = a._fetch
                        with mock.patch.object(a, "_fetch", side_effect=lambda *b: when(a, fetch, *b)):
                            self.refused(f"^{addons.REMOVED}$", a.stage, "tool", consent=True)
                        self.assertFalse(a.runner.running("tool"))
                        self.assertFalse(os.path.exists(a.runner.dir("tool")), "nothing left")
                        self.assertFalse(a.approvals.allowed(key))
                        self.assertFalse(a.cards()[0]["busy"])
                        a.stage("tool", consent=True)
                        self.assertTrue(a.runner.installed("tool"), "Install pressed again")
                        a.run_op("tool", "uninstall")

    def test_a_remove_that_cannot_be_saved_ends_an_update(self):
        self.release(self.REPO, "v1", b"print(1)")
        self.local(self.entry(added=True))
        a = self.make()
        a.stage("tool", consent=True)
        self.release(self.REPO, "v2", b"print(2)")
        key, fetch, args = apppaths.addon_key(self.REPO), a._fetch, a.run_args

        def remove():
            with mock.patch.object(a.approvals, "_write", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(addons.AddonError, "not removed.*disk full"):
                    a.run_op("tool", "uninstall")

        def fetched(*b):
            fetch(*b)
            remove()

        def swapped(e):                     # (the new file is in place, not started yet)
            remove()
            return args(e)
        for name, during, tag in (("_fetch", fetched, "v1"), ("run_args", swapped, "v2")):
            with self.subTest(name):
                a.run_op("tool", "start")
                with mock.patch.object(a, name, side_effect=during):
                    self.refused(f"^{addons.REMOVED}$", a.stage, "tool", consent=True)
                self.assertFalse(a.runner.running("tool"), "stopped, and not started again")
                self.assertEqual(a.runner.installed("tool")["tag"], tag)
                self.assertFalse([f for f in os.listdir(a.runner.dir("tool")) if f.endswith(addons.PART)])
                self.assertTrue(a.approvals.allowed(key), "the files and their permission stay together")
        a.run_op("tool", "uninstall")
        self.assertFalse(a.approvals.allowed(key) or os.path.exists(a.runner.dir("tool")))

    def test_off_the_list_during_an_install(self):
        self.release(self.REPO, "v1")
        key = apppaths.addon_key(self.REPO)
        for when in ("github", "question", "download"):
            with self.subTest(when):
                texts = []

                def window(title, text, yes, no):
                    texts.append(text)
                    if when == "question" and len(texts) == 1:
                        a.forget(aid)
                    return "yes"
                a = self.make(window=window)
                aid = a.add_repo(self.REPO)
                get, fetch = a.github.get, a._fetch

                def reading(*b, **k):
                    a.forget(aid)
                    return get(*b, **k)

                def fetched(*b):
                    fetch(*b)
                    a.forget(aid)
                with mock.patch.object(a.github, "get", side_effect=reading if when == "github" else get), \
                        mock.patch.object(a, "_fetch", side_effect=fetched if when == "download" else fetch):
                    self.refused("Remove was pressed", a.stage, aid, consent=True)
                self.assertEqual(len(texts), int(when != "github"))
                self.assertEqual(a.entries, [])
                self.assertFalse(a.approvals.allowed(key))
                self.assertFalse(os.path.exists(a.runner.dir(aid)))
                self.assertEqual(a.add_repo(self.REPO), aid)
                self.refused("not installed", a.run_op, aid, "start")
                a.stage(aid, consent=True)
                self.assertEqual(len(texts), 1 + int(when != "github"), "added again: asked again")
                a.run_op(aid, "uninstall")
                a.forget(aid)

    def test_off_the_list_when_it_cannot_be_saved(self):
        self.release(self.REPO, "v1")
        a = self.make()
        aid, key = a.add_repo(self.REPO), apppaths.addon_key(self.REPO)
        a.approvals.allow(key)
        for obj, name in ((a.approvals, "_write"), (a, "_write_local")):
            with self.subTest(name), mock.patch.object(obj, name, side_effect=OSError("disk full")):
                self.refused("not taken off the list.*disk full", a.forget, aid)
                self.assertEqual(a.entry(aid)["repo"], self.REPO)
        a.forget(aid)
        self.assertFalse(a.approvals.allowed(key))
        self.assertEqual(a.entries, [])

    def off_the_list_keeps_data(self, damage):
        """An installed, running program that starts with the app, damaged by damage(its folder), taken off the list
        and added again."""
        self.release(self.REPO, "v1")
        a = self.make()
        aid, key = a.add_repo(self.REPO), apppaths.addon_key(self.REPO)
        d = a.runner.dir(aid)
        a.stage(aid, consent=True)
        a.run_op(aid, "autostart_on")
        a.run_op(aid, "start")
        data = {"drives.json": "its own data", addons.OPTIONS_FILE: "{}"}

        def kept():
            for name, text in data.items():
                with open(os.path.join(d, name)) as f:
                    self.assertEqual(f.read(), text)
        for name, text in data.items():
            with open(os.path.join(d, name), "w") as f:
                f.write(text)
        damage(d)
        self.assertIsNone(a.runner.installed(aid))
        with mock.patch.object(addonrun.os, "remove", side_effect=PermissionError("in use")):
            self.refused("not taken off the list.*in use", a.forget, aid)
        self.assertEqual(a.entry(aid)["repo"], self.REPO)
        a.forget(aid)
        kept()
        self.assertEqual(a.entries, [])
        self.assertFalse(a.runner.running(aid))
        self.assertFalse(a.approvals.allowed(key))
        self.assertFalse(os.path.exists(os.path.join(d, addonrun.STATE)))
        with open(os.path.join(d, "tool.py"), "wb") as f:       # (the same file there, or back again)
            f.write(b"print(1)")
        self.assertEqual(a.add_repo(self.REPO), aid)
        self.refused("not installed", a.run_op, aid, "start")
        n = self.popen.call_count
        a.autostart()
        self.assertEqual((self.popen.call_count, len(self.window.texts)), (n, 1))
        a.stage(aid, consent=True)
        self.assertEqual(len(self.window.texts), 2, "asked again")
        self.assertFalse(a.runner.info(aid)["autostart"])
        kept()

    def test_off_the_list_with_its_program_file_missing(self):
        self.off_the_list_keeps_data(lambda d: os.remove(os.path.join(d, "tool.py")))

    def test_off_the_list_with_a_damaged_record(self):
        def damage(d):
            with open(os.path.join(d, addonrun.STATE), "w") as f:
                f.write("{")
        self.off_the_list_keeps_data(damage)

    def test_off_the_list_during_an_install_over_kept_data(self):
        self.release(self.REPO, "v1")
        a = self.make()
        aid = a.add_repo(self.REPO)
        d, fetch = a.runner.dir(aid), a._fetch
        os.makedirs(d)
        with open(os.path.join(d, "drives.json"), "w") as f:
            f.write("its own data")

        def fetched(*b):
            fetch(*b)
            a.forget(aid)
        with mock.patch.object(a, "_fetch", side_effect=fetched):
            self.refused(f"^{addons.REMOVED}$", a.stage, aid, consent=True)
        self.assertEqual(os.listdir(d), ["drives.json"])

    def test_remove_before_an_update_starts_it_again(self):
        self.release(self.REPO, "v1", b"print(1)")
        a = self.make(self.entry())
        a.stage("tool", consent=True)
        a.run_op("tool", "start")
        self.release(self.REPO, "v2", b"print(2)")
        args = a.run_args

        def removed(e):
            a.run_op("tool", "uninstall")
            return args(e)
        with mock.patch.object(a, "run_args", side_effect=removed):
            self.refused(f"^{addons.REMOVED}$", a.stage, "tool", consent=True)
        self.assertFalse(os.path.exists(a.runner.dir("tool")))

    def test_a_failed_download_without_a_remove_says_why(self):
        self.release(self.REPO, "v1", b"print(1)")
        a = self.make(self.entry())
        a.stage("tool", consent=True)
        self.release(self.REPO, "v2", b"print(2)")
        with mock.patch.object(a, "_download", side_effect=addons.AddonError("the download failed (timed out)")):
            self.refused("timed out", a.stage, "tool", consent=True)
        self.assertEqual(a.runner.installed("tool")["tag"], "v1", "the copy before it stays")

    def test_another_offer_asks_nothing_and_downloads_nothing(self):
        self.release(self.REPO, "v1", b"print(1)")
        self.local(self.entry(added=True))
        key = apppaths.addon_key(self.REPO)
        for yes in (False, True):
            with self.subTest(yes=yes):
                a = self.make()
                if yes:
                    a.stage("tool", consent=True, offer=a.cards()[0]["offer"])
                    a.run_op("tool", "start")
                    self.window.texts.clear()
                seen = a.cards()[0]["offer"]
                self.release(self.REPO, "v2", b"print(2)")
                state = a.runner.state("tool")
                with mock.patch.object(a, "_download") as download:
                    for offer in (seen, "", "0" * 64, 5, False):
                        self.refused(addons.OFFER_CHANGED, a.stage, "tool", consent=True, offer=offer)
                download.assert_not_called()
                self.assertEqual(self.window.texts, [])
                self.assertIs(a.approvals.allowed(key), yes, "the permission stays as it was")
                self.assertEqual((a.runner.state("tool"), a.runner.running("tool")), (state, yes))
                self.assertEqual(os.path.exists(a.runner.dir("tool")), yes)
                now = a.cards()[0]["offer"]             # (the page's new card: installed, asked only without a Yes)
                a.stage("tool", consent=True, offer=now)
                self.assertEqual(a.runner.installed("tool")["sha256"], now)
                self.assertEqual(len(self.window.texts), 0 if yes else 1)
                a.run_op("tool", "uninstall")
                self.rels[self.REPO].pop(0)

    def test_the_offer_alone_is_no_permission(self):
        self.release(self.REPO, "v1")
        self.local(self.entry(added=True))
        a = self.make(window=FakeWindow("no"))
        with mock.patch.object(a, "_download") as download:
            self.refused("Not allowed", a.stage, "tool", consent=True, offer=a.cards()[0]["offer"])
        download.assert_not_called()
        self.assertEqual(len(self.window.texts), 1)

    def test_a_release_published_while_the_question_is_open(self):
        self.release(self.REPO, "v1", b"print(1)")
        self.local(self.entry(added=True))

        def window(title, text, yes, no):
            self.release(self.REPO, "v2", b"print(2)")
            return "yes"
        a = self.make(window=window)
        offer = a.cards()[0]["offer"]
        a.stage("tool", consent=True, offer=offer)
        self.assertEqual(a._file_sha("tool"), offer, "the file the card showed")
        c = a.cards()[0]
        self.assertTrue(c["update"] and c["offer"] != offer, "the new one is the next Update")

    def test_remove_during_a_start_stops_it(self):
        ts = []

        def allow(aid):
            ts.append(threading.Thread(target=r.remove, args=(aid,)))
            ts[0].start()
            ts[0].join(0.3)
            return ""
        r = addonrun.Runner(os.path.join(self.data, "addons"), allow=allow)
        r.save_state("tool", file="tool.py")
        with open(os.path.join(r.dir("tool"), "tool.py"), "w") as f:
            f.write("print(1)")
        r.start("tool")
        ts[0].join(20)
        self.assertFalse(r.running("tool"))
        self.assertFalse(os.path.exists(r.dir("tool")))

    def test_no_approvals_no_added_program(self):
        self.release(self.REPO, "v1")
        self.local(self.entry(added=True))
        a = self.make()
        a.approvals = None
        self.refused("--allow-addon someone/tool", a.stage, "tool", consent=True)

    def test_an_added_entry_in_an_official_ids_place(self):
        self.release(self.REPO, "v1")
        self.release("other/tool", "v1", b"print(3)")
        a = self.make(self.entry(), window=FakeWindow("no"))
        a.stage("tool", consent=True)
        self.local(self.entry("other/tool", added=True))
        a.cards()
        self.assertEqual(a.entry("tool")["repo"], "other/tool")
        self.refused("where the installed copy came from", a.run_op, "tool", "start")
        self.assertEqual(self.window.texts, [], "no question about a file of another repository")
        self.refused("Not allowed", a.stage, "tool", consent=True)

    def test_an_added_file_under_an_entry_that_became_official(self):
        self.release(self.REPO, "v1")
        self.release("other/tool", "v1", b"print(3)")
        self.local(self.entry("other/tool", added=True))
        a = self.make(self.entry())
        a.stage("tool", consent=True)
        os.remove(a.local_path())
        a.cards()
        self.refused("where the installed copy came from", a.run_op, "tool", "start")
        a.stage("tool", consent=True)               # (the official file in its place)
        a.run_op("tool", "start")
        self.assertEqual(len(self.window.texts), 1)

    def test_another_repository_after_forget(self):
        self.release(self.REPO, "v1")
        self.release("other/tool", "v1", b"print(3)")
        a = self.make(window=FakeWindow("yes", "no"))
        aid = a.add_repo(self.REPO)
        a.stage(aid, consent=True)
        with self.assertRaisesRegex(addons.AddonError, "remove it first"):
            a.forget(aid)
        a.run_op(aid, "uninstall")
        a.forget(aid)
        self.assertEqual(a.add_repo("other/tool"), aid, "the same id")
        self.refused("Not allowed", a.stage, aid, consent=True)
        self.assertIn("github.com/other/tool", self.window.texts[1])

    def test_a_file_changed_on_disk_does_not_start(self):
        self.release(self.REPO, "v1")
        a = self.make(self.entry())
        a.stage("tool", consent=True)
        with open(os.path.join(a.runner.dir("tool"), "tool.py"), "wb") as f:
            f.write(b"print('else')")
        self.refused("where the installed copy came from", a.run_op, "tool", "start")
        a.stage("tool", consent=True)
        a.run_op("tool", "start")

    def test_a_damaged_file_of_the_latest_release_is_put_right_by_update(self):
        self.release(self.REPO, "v1")
        a = self.make(self.entry())
        a.stage("tool", consent=True)
        self.assertFalse(a.cards()[0]["update"])
        d = a.runner.dir("tool")
        with open(os.path.join(d, "drives.json"), "w") as f:
            f.write("its own data")
        with open(os.path.join(d, "tool.py"), "wb") as f:
            f.write(b"print(1")
        self.refused("press Update", a.run_op, "tool", "start")
        c = a.cards()[0]
        self.assertTrue(c["update"] and c["canInstall"], "the page has its Update button")
        self.assertEqual(c["latest"], c["version"])
        a.stage("tool", consent=True)
        self.assertFalse(a.cards()[0]["update"])
        a.run_op("tool", "start")
        self.assertTrue(os.path.isfile(os.path.join(d, "drives.json")), "its own data stays")

    def test_an_old_install_is_known_by_its_hash_only(self):
        self.release(self.REPO, "v1", b"print(1)")
        self.release(self.REPO, "v2", b"print(2)")
        a = self.make(self.entry())
        self.old_install(a, b"print('unknown')")
        self.refused("where the installed copy came from", a.run_op, "tool", "start")
        self.old_install(a, b"print(1)")
        a.run_op("tool", "start")
        self.assertEqual(a.runner.state("tool")["source"]["repo"], self.REPO)
        self.assertEqual(self.window.texts, [])

    def test_an_old_install_while_github_does_not_answer(self):
        self.release(self.REPO, "v1")
        a = self.make(self.entry())
        self.old_install(a, b"print(1)", autostart=True)
        with mock.patch.object(a.github, "get", side_effect=addons.AddonError("GitHub did not answer (timed out)")):
            self.refused("not been able to check.*timed out.*Start again", a.run_op, "tool", "start")
            a.autostart()
        self.popen.assert_not_called()
        self.assertTrue(a.runner.state("tool")["autostart"], "tried again at the next start")
        with mock.patch.object(a.github, "get", side_effect=lambda *b, **k: ("[]", 9e4, True)):     # (an old copy)
            self.refused("not been able to check", a.run_op, "tool", "start")
        a.run_op("tool", "start")
        self.assertEqual((self.popen.call_count, self.window.texts), (1, []))

    def test_an_old_install_of_a_repository_that_is_gone(self):
        self.release(self.REPO, "v1")
        a = self.make(self.entry())
        self.old_install(a, b"print(1)")
        del a.github.get                    # (GitHubCache's own again, on the answers below)
        url = a._releases_url(a.entry("tool"))
        gone = addons.netfetch.NotFound(f"{url}: HTTP 404", url, "api.github.com", status=404)
        a.github.net = mock.Mock()
        a.github.net.get.side_effect = gone
        for copy in (False, True):          # (then with an old copy of its releases on disk)
            with self.subTest(copy=copy):
                if copy:
                    a.github._write({"url": url, "etag": "", "at": 0, "body": "[]"})
                with self.assertRaises(addons.AddonError) as got:
                    a.run_op("tool", "start")
                self.assertIn("no public repository someone/tool", str(got.exception))
                self.assertNotIn("can be reached", str(got.exception))
        self.popen.assert_not_called()
        a.github.net.get.side_effect = None
        a.github.net.get.return_value = types.SimpleNamespace(
            status=200, headers={}, body=json.dumps(self.rels[self.REPO]).encode())
        a.run_op("tool", "start")
        self.assertEqual((self.popen.call_count, a.github.gone), (1, set()), "there again")

    def test_an_older_versions_update_leaves_no_valid_source(self):
        """An older BeamNG.Earth writes the file and its sha256, and leaves "source" as it was."""
        self.release(self.REPO, "v1")
        a = self.make(self.entry())
        a.stage("tool", consent=True)
        self.old_install(a, b"print('other')")
        self.refused("where the installed copy came from", a.run_op, "tool", "start")

    def test_an_old_added_install(self):
        self.release(self.REPO, "v1", b"print(1)")
        self.local(self.entry(added=True, options=[{"key": "port", "type": "int", "arg": "--port"}]))
        a = self.make(window=FakeWindow("no"))
        self.old_install(a, b"print(1)")
        self.refused("Not allowed", a.run_op, "tool", "start")
        self.assertFalse(a.set_options("tool", {"port": 5}))
        with mock.patch.object(a.runner, "running", side_effect=[True, True, False]):
            self.refused("did not start again", a.set_options, "tool", {"port": 6})

    def test_a_text_value_is_no_other_arg(self):
        a = self.make(self.entry(options=[{"key": "host", "type": "text", "arg": "--host"},
                                          {"key": "note", "type": "text"}]))
        self.assertFalse(a.set_options("tool", {"host": "a-b", "note": "-x"}))
        with self.assertRaisesRegex(addons.AddonError, "not a valid value"):
            a.set_options("tool", {"host": "--other"})
        self.assertEqual(a.run_args(a.entry("tool"))[0], ["--host", "a-b"])

    def test_states_saved_together(self):
        r = addonrun.Runner(os.path.join(self.data, "addons"))
        r.save_state("tool", file="tool.py")
        ts = [threading.Thread(target=r.save_state, args=("tool",), kwargs={f"k{i}": i}) for i in range(16)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(20)
        self.assertEqual({k: v for k, v in r.state("tool").items() if k != "file"}, {f"k{i}": i for i in range(16)})

    def test_start_when_not_installed_opens_no_window(self):
        self.release(self.REPO, "v1")
        self.local(self.entry(added=True))
        a = self.make()
        self.refused("not installed", a.run_op, "tool", "start")
        self.assertEqual(self.window.texts, [])

    def test_a_local_file_in_the_games_user_folder(self):
        script = os.path.join(self.user, "tool.py")
        with open(script, "wb") as f:
            f.write(b"print(1)")
        self.local(self.entry(local={"file": script}))
        a = self.make()
        self.refused("user folder", a.stage, "tool", consent=True)
        self.old_install(a, b"print(1)")
        self.refused("where the installed copy came from", a.run_op, "tool", "start")

    def started(self):
        return [os.path.basename(c.kwargs["cwd"]) for c in self.popen.call_args_list]

    def test_autostart(self):
        self.release(self.REPO, "v1")
        self.release("other/more", "v1")
        for answer, starts, after in (("yes", ["tool", "more"], True), ("no", ["tool"], False),
                                      ("timeout", ["tool"], True), ("none", ["tool"], True)):
            with self.subTest(answer):
                self.popen.reset_mock()
                self.local(self.entry("other/more", "more", added=True))
                a = self.make(window=FakeWindow(answer), run=answer)
                a.approvals.forget("addon:other/more")
                online = {"format": 1, "addons": [self.entry()]}

                def refresh(fresh=False, a=a):      # (an entry only the online list has)
                    a.bundled = addons.parse_registry(online)
                a.refresh_registry = refresh
                for aid in ("tool", "more"):
                    self.old_install(a, b"print(1)", aid, autostart=True)
                a.autostart()
                self.assertEqual(self.started(), starts, "those without a question first")
                self.assertIs(a.runner.state("more")["autostart"], after)

    def test_autostart_reads_the_online_list_only_for_a_program_set_to_start(self):
        self.release(self.REPO, "v1")
        a = self.make(self.entry())
        asked, get = [], a.github.get

        def counted(url, accept=None, fresh=False):
            asked.append(url)
            if url == addons.REGISTRY_URL:
                raise addons.AddonError("no answer")
            return get(url, accept, fresh)
        a.github.get = counted
        online = mock.patch.object(addons, "REGISTRY_URL", "https://pages.example/addons.json")
        online.start()
        self.addCleanup(online.stop)
        a.autostart()
        self.old_install(a, b"print(1)")
        a.autostart()
        self.assertEqual(asked, [], "nothing installed, then nothing set to start")
        a.runner.save_state("tool", autostart=True)
        a.autostart()
        self.assertEqual(asked[0], addons.REGISTRY_URL)
        self.assertEqual(self.started(), ["tool"])

    def test_autostart_does_not_hold_the_server(self):
        import earthd
        go, done = threading.Event(), []

        class Service:
            def autostart(self):
                go.wait(20)
                done.append(True)
        t = earthd.autostart_addons(Service())
        self.assertEqual(done, [], "returned while a question is open")
        go.set()
        t.join(20)
        self.assertEqual(done, [True])


class Round7AddonEnvTest(unittest.TestCase):
    """tq259 round 7 (Codex r259f-ecore #1): an add-on's extra variables cannot replace the runner's parent guard, in
    any case variant (Windows keeps the last-inserted of a case-folded name)."""

    def test_parent_guard_not_replaced(self):
        import childenv

        class P:
            pid = 4242

            def poll(self):
                return None
        with tempfile.TemporaryDirectory() as folder:
            r = addonrun.Runner(folder, allow=lambda aid: "")
            d = r.dir("x1")
            os.makedirs(d)
            with open(os.path.join(d, "x1.py"), "w") as f:
                f.write("")
            for name, win in (("bngearth_parent", True), ("Bngearth_Parent", True), ("BNGEARTH_PARENT", True),
                              ("BNGEARTH_PARENT", False)):
                with mock.patch.object(r, "installed", return_value={"file": "x1.py"}), \
                        mock.patch.object(r, "running", return_value=False), \
                        mock.patch.object(childenv, "WIN", win), \
                        mock.patch.object(addonrun.subprocess, "Popen", return_value=P()) as popen:
                    r.start("x1", (), extra_env={name: "", "MY_OPT": "1"})
                env = popen.call_args.kwargs["env"]
                seen = {}
                for k, v in env.items():
                    seen[k.upper() if win else k] = v
                self.assertEqual(seen["BNGEARTH_PARENT"], str(os.getpid()), name)
                self.assertEqual(seen["MY_OPT"], "1")
                ups = [k.upper() for k in env] if win else list(env)
                self.assertEqual(len(ups), len(set(ups)), name)


class LedgerKeyEnvTest(unittest.TestCase):
    """tq334 (Codex r1 P2-3): the session answer ledger's key (BNGE_DEM_LEDGER_KEY: its port and HMAC secret) is for
    the start's own workers (spawned from os.environ, which keeps it); a child that is no worker (a third-party
    companion, the browser, the radio synth) never gets it, in any case variant."""
    KEY = "BNGE_DEM_LEDGER_KEY"

    def test_the_ledger_variable_is_worker_only(self):
        import childenv
        import demledger
        self.assertIn(demledger.ENV, childenv.WORKER_ONLY)

    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ[self.KEY] = "4242:" + "ab" * 32

    def _gone(self, env):
        self.assertFalse([k for k in env if k.upper() == self.KEY], "the child gets the ledger key")
        self.assertFalse([k for k, v in env.items() if "ab" * 32 in v], "the child gets the ledger secret")

    def test_companion_env_has_no_ledger_key(self):
        import childenv

        class P:
            pid = 4242

            def poll(self):
                return None
        with tempfile.TemporaryDirectory() as folder:
            r = addonrun.Runner(folder, allow=lambda aid: "")
            d = r.dir("x1")
            os.makedirs(d)
            with open(os.path.join(d, "x1.py"), "w") as f:
                f.write("")
            for win, extra in ((False, {}), (True, {}), (True, {"bnge_dem_ledger_key": "1:" + "ab" * 32})):
                with self.subTest(win=win, extra=extra), \
                        mock.patch.object(r, "installed", return_value={"file": "x1.py"}), \
                        mock.patch.object(r, "running", return_value=False), \
                        mock.patch.object(childenv, "WIN", win), \
                        mock.patch.object(addonrun.subprocess, "Popen", return_value=P()) as popen:
                    r.start("x1", (), extra_env=extra)
                    self._gone(popen.call_args.kwargs["env"])
        self.assertEqual(os.environ[self.KEY], "4242:" + "ab" * 32, "the workers' environment lost the key")

    def test_browser_and_synth_env_have_no_ledger_key(self):
        import liveaudio
        import updates
        self._gone(liveaudio.child_env())
        popen = mock.Mock()
        with mock.patch.object(updates.sys, "platform", "linux"):
            self.assertTrue(updates.open_page(updates.OPEN_PREFIX + "releases", popen=popen))
        self._gone(popen.call_args.kwargs["env"])
        self.assertIn(self.KEY, os.environ)


class FakeProc:
    """Popen's place: ends after `terminate`, after `kill`, or not at all."""
    pid = 4242

    def __init__(self, ends="terminate", code=None):
        self.ends, self.returncode, self.calls = ends, code, []

    def poll(self):
        self.calls.append("poll")
        return self.returncode

    def _signal(self, name, code):
        self.calls.append(name)
        if name == self.ends:
            self.returncode = code

    def terminate(self):
        self._signal("terminate", -15)

    def kill(self):
        self._signal("kill", -9)

    def wait(self, timeout=None):
        self.calls.append(("wait", timeout))
        if self.returncode is None:
            raise subprocess.TimeoutExpired("tool", timeout)
        return self.returncode


class RunnerCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="addonrunner_")
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.r = addonrun.Runner(self.folder, "http://127.0.0.1:1", clock=lambda: 5.0, allow=lambda aid: "")
        self.d = self.r.dir("tool")

    def files(self, record=None, program="tool.py"):
        """The add-on's folder with its record (raw text, or a dict) and its program file."""
        os.makedirs(self.d, exist_ok=True)
        if record is not None:
            with open(os.path.join(self.d, addonrun.STATE), "wb") as f:
                f.write(record if isinstance(record, bytes) else json.dumps(record).encode())
        if program:
            with open(os.path.join(self.d, program), "w") as f:
                f.write("print(1)")

    def popen(self, **kw):
        p = mock.patch.object(addonrun.subprocess, "Popen", **kw)
        self.addCleanup(p.stop)
        return p.start()


class StopTest(RunnerCase):
    """Stop waits in Python, never under a native call (.agents/skills/port-module/SKILL.md, step 4)."""

    def stop(self, p):
        self.r.procs["tool"], self.r.exits["tool"] = (p, 0.0), 1
        no_kernel = mock.patch.object(addonrun, "_companion_kernel", side_effect=AssertionError("a native call"))
        with no_kernel, self.assertLogs(addonrun.log, "INFO") as logs:
            self.r.stop("tool")
        self.assertEqual((self.r.procs, self.r.exits), ({}, {}), "a Stop is no error, whatever the exit code")
        self.assertEqual([m.getMessage() for m in logs.records], ["add-ons: tool stopped"])
        return p.calls

    def test_the_steps(self):
        wait = ("wait", addonrun.STOP_WAIT_S)
        self.assertEqual(addonrun.STOP_WAIT_S, 3.0)
        for what, p, calls in (
                ("ended before", FakeProc(code=1), ["poll"]),
                ("ends when asked", FakeProc("terminate"), ["poll", "terminate", wait]),
                ("ignores terminate", FakeProc("kill"), ["poll", "terminate", wait, "kill", wait]),
                ("cannot be ended", FakeProc("never"), ["poll", "terminate", wait, "kill", wait])):
            with self.subTest(what):
                self.assertEqual(self.stop(p), calls)

    def test_other_errors_reach_the_caller(self):
        p = FakeProc("never")
        p.wait = mock.Mock(side_effect=OSError("gone"))
        self.r.procs["tool"] = (p, 0.0)
        with self.assertRaisesRegex(OSError, "gone"):
            self.r.stop("tool")
        self.assertEqual(p.calls, ["poll", "terminate"], "not killed")

    def test_nothing_runs(self):
        self.r.exits["tool"] = 3
        self.r.stop("tool")
        self.assertEqual(self.r.exits, {"tool": 3}, "how its last run ended is still shown")

    def test_a_real_program_that_ignores_terminate(self):
        p = subprocess.Popen([sys.executable, "-c", "import signal, time\n"
                              "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                              "print('ready', flush=True)\ntime.sleep(120)"], stdout=subprocess.PIPE)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.addCleanup(p.stdout.close)
        self.assertEqual(p.stdout.readline().strip(), b"ready")
        self.r.procs["tool"] = (p, 0.0)
        with mock.patch.object(addonrun, "STOP_WAIT_S", 1.0):
            began = time.monotonic()
            self.r.stop("tool")
            took = time.monotonic() - began
        self.assertIsNotNone(p.returncode, "it is gone")
        self.assertNotIn("tool", self.r.procs)
        if os.name != "nt":                 # (Windows: terminate cannot be ignored)
            self.assertEqual(p.returncode, -9)
            self.assertGreaterEqual(took, 0.9, "it had its time to end by itself")

    def test_stop_all(self):
        a, b = FakeProc(), FakeProc("kill")
        self.r.procs.update(a=(a, 0.0), b=(b, 0.0))
        self.r.stop_all()
        self.assertEqual((self.r.procs, a.returncode, b.returncode), ({}, -15, -9))


class StartOrderTest(RunnerCase):
    """installed, permission, already running, spawn: a refusal ends it before the next step."""

    def order(self, installed=True, why="", running=False):
        """The steps start() took, and its error."""
        steps, error = [], None

        def step(name, answer):
            return lambda *a, **k: steps.append(name) or answer
        self.files()
        self.r.allow = step("allow", why) if why is not None else None
        with mock.patch.object(self.r, "installed", step("installed", {"file": "tool.py"} if installed else None)), \
                mock.patch.object(self.r, "running", step("running", running)), \
                mock.patch.object(addonrun, "command", step("spawn", ["x"])), \
                mock.patch.object(addonrun, "_companion_kernel") as kernel, \
                mock.patch.object(addonrun.subprocess, "Popen", return_value=FakeProc()) as popen:
            kernel.return_value.companion_launch.return_value = ({}, {})
            try:
                self.r.start("tool")
            except RuntimeError as e:
                error = str(e)
        self.assertEqual(popen.call_count, steps.count("spawn"))
        return steps, error

    def test_each_case(self):
        for kw, steps, error in (
                (dict(installed=False, why="no", running=True), ["installed"], "not installed"),
                (dict(why=None, running=True), ["installed"], "it has no permission to run"),
                (dict(why="the player said no", running=True), ["installed", "allow"], "the player said no"),
                (dict(running=True), ["installed", "allow", "running"], None),
                (dict(), ["installed", "allow", "running", "spawn"], None)):
            with self.subTest(kw):
                self.assertEqual(self.order(**kw), (steps, error))

    def test_not_installed(self):
        popen = self.popen()
        asked = []
        self.r.allow = lambda aid: asked.append(aid) or ""
        for what, record, program in (("no folder", None, None), ("no record", None, "tool.py"),
                                      ("no program", {"file": "gone.py"}, "tool.py"),
                                      ("damaged record", b"{", "tool.py"), ("a list", [], "tool.py"),
                                      ("no name", {}, "tool.py"),
                                      ("another folder's file", {"file": "../tool.py"}, "tool.py")):
            with self.subTest(what):
                if record is not None or program:
                    self.files(record, program)
                with self.assertRaisesRegex(RuntimeError, "^not installed$"):
                    self.r.start("tool")
        self.assertEqual(asked, [])
        popen.assert_not_called()

    def test_started_once(self):
        self.files({"file": "tool.py"})
        p = FakeProc()
        popen = self.popen(return_value=p)
        self.r.start("tool", ["--feed"], {"MY_OPT": "1"})
        self.r.start("tool")
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(self.r.procs, {"tool": (p, 5.0)})
        args, kw = popen.call_args
        self.assertEqual(args, ([sys.executable, addonrun.LAUNCHER, "--run-addon", os.path.join(self.d, "tool.py"),
                                 "--feed"],))
        self.assertEqual((kw["cwd"], kw["stdin"], kw["stderr"]), (self.d, subprocess.DEVNULL, subprocess.STDOUT))
        self.assertEqual({k: kw["env"].get(k) for k in ("MY_OPT", "BNE_FEED", "PYTHONUNBUFFERED", "BNGEARTH_PARENT")},
                         {"MY_OPT": "1", "BNE_FEED": "http://127.0.0.1:1", "PYTHONUNBUFFERED": "1",
                          "BNGEARTH_PARENT": str(os.getpid())})
        if os.name == "nt":
            self.assertEqual((kw["creationflags"], "start_new_session" in kw), (0x08000200, False))
        else:
            self.assertEqual((kw["start_new_session"], "creationflags" in kw), (True, False))
        self.assertTrue(kw["stdout"].closed)
        self.assertEqual(len(self.r.log_tail("tool")), 1, "the log says when it was started")
        p.returncode = 7
        self.assertFalse(self.r.running("tool"))
        self.assertEqual((self.r.procs, self.r.exits), ({}, {"tool": 7}))
        self.r.start("tool")
        self.assertEqual(popen.call_count, 2, "started again after it ended")

    def test_the_system_refuses_the_program(self):
        self.files({"file": "tool.py"})
        self.popen(side_effect=OSError("no memory"))
        with self.assertRaisesRegex(RuntimeError, r"^could not start it \(no memory\)$"):
            self.r.start("tool")
        self.assertEqual(self.r.procs, {})


class LaunchValuesTest(unittest.TestCase):
    def test_the_command(self):
        with mock.patch.object(sys, "frozen", False, create=True):
            self.assertEqual(addonrun.command("a.py"), [sys.executable, addonrun.LAUNCHER, "--run-addon", "a.py"])
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertEqual(addonrun.command("a.py", ("x", "y")), [sys.executable, "--run-addon", "a.py", "x", "y"])

    def test_the_environment(self):
        launch = addonrun._companion_kernel().companion_launch
        base = {"Path": "p", "path": "q", "BNE_FEED": "old", "BNGE_DEM_LEDGER_KEY": "secret"}
        extra = {"bngearth_parent": "", "pythonunbuffered": "0", "Opt": "1"}
        before = dict(base), dict(extra)
        env, kw = launch(base, "", extra, 12, True, True)
        self.assertEqual(env, {"PATH": "q", "BNE_FEED": "old", "PYTHONUNBUFFERED": "0", "OPT": "1",
                               "BNGEARTH_PARENT": "12"})
        self.assertEqual(kw, {"creationflags": 0x08000000 | 0x00000200})
        env, kw = launch(base, "http://f", extra, 12, False, False)
        self.assertEqual(env, {"Path": "p", "path": "q", "BNE_FEED": "http://f", "PYTHONUNBUFFERED": "1",
                               "bngearth_parent": "", "pythonunbuffered": "0", "Opt": "1", "BNGEARTH_PARENT": "12"})
        self.assertEqual(kw, {"start_new_session": True})
        self.assertEqual((base, extra), before)


class RecordTest(RunnerCase):
    """installed.json, Remove and Forget: the file work and its order are Python's."""

    def test_file_names(self):
        for name in ("a.py", "8- 1.._X.py", "B .py", "a.py.py", "a" * 121 + ".py"):
            self.assertTrue(addonrun.safe_file(name), name)
        for name in ("", ".py", ".a.py", "_x.py", "\u03c0.py", "a\u03c0.py", "f.PY", "f.py\n", "a/b.py", "x\\y.py",
                     "../a.py", "C:a.py", "a\0b.py", "\ud800.py", "a" * 122 + ".py"):
            self.assertFalse(addonrun.safe_file(name), ascii(name))

    def test_what_counts_as_a_record(self):
        good = {"file": "tool.py", "tag": "v1", "more": [1, None]}
        for what, raw, want in (("good", good, good), ("no name", {"tag": "v1"}, None), ("a number", {"file": 3}, None),
                                ("a list", [good], None), ("cut off", b'{"file": "tool.py"', None),
                                ("not UTF-8", b'{"file": "tool.py", "tag": "\xff"}', None), ("empty", b"", None),
                                ("nested too deep", b"[" * 100000, None)):
            with self.subTest(what):
                self.files(raw)
                self.assertEqual(self.r.state("tool"), want)
                self.assertEqual(self.r.installed("tool"), want)
        self.files(good)
        os.remove(os.path.join(self.d, "tool.py"))
        self.assertEqual((self.r.state("tool"), self.r.installed("tool")), (good, None))
        self.assertIsNone(self.r.state("none"))

    def test_saving_keeps_the_other_values(self):
        self.r.save_state("tool", file="tool.py", tag="v1")
        self.r.save_state("tool", tag="v2", autostart=True)
        self.assertEqual(self.r.state("tool"), {"file": "tool.py", "tag": "v2", "autostart": True})
        self.assertEqual(os.listdir(self.d), [addonrun.STATE], "no temporary file left")
        self.files(b"{", None)
        self.r.save_state("tool", file="b.py")
        self.assertEqual(self.r.state("tool"), {"file": "b.py"}, "a damaged record is replaced")
        with self.assertRaises(TypeError):
            self.r.save_state("tool", tag=object())
        self.assertEqual(self.r.state("tool"), {"file": "b.py"}, "a failed save changes nothing")

    def test_remove(self):
        self.files({"file": "tool.py"})
        os.makedirs(os.path.join(self.d, "data"))
        p, stop, seen = FakeProc("kill"), self.r.stop, []
        self.r.procs["tool"] = (p, 0.0)

        def stopping(aid):
            seen.append((self.r.removes(aid), os.path.exists(self.d)))
            stop(aid)
        self.assertEqual(self.r.removes("tool"), 0)
        with mock.patch.object(self.r, "stop", stopping), \
                mock.patch.object(addonrun, "_store_kernel", side_effect=AssertionError("a native call")), \
                mock.patch.object(addonrun, "_companion_kernel", side_effect=AssertionError("a native call")):
            self.r.remove("tool")
        self.assertEqual(seen, [(1, True)], "installs under way end first, then the program, then its files")
        self.assertEqual((p.returncode, os.path.exists(self.d)), (-9, False))
        self.r.remove("tool")                   # (nothing there: no error)
        self.assertEqual((self.r.removes("tool"), self.r.removes("other")), (2, 0))

    @unittest.skipIf(getattr(os, "geteuid", lambda: 1)() == 0, "needs a folder that refuses a delete")
    def test_remove_that_cannot_delete_everything(self):
        self.files({"file": "tool.py"})
        data = os.path.join(self.d, "data")
        os.makedirs(data)
        kept = os.path.join(data, "drive.gpx")
        open(kept, "w").close()
        # (Windows: a write-protected file cannot be deleted; elsewhere the folder's own rights decide)
        stuck, no, yes = (kept, stat.S_IREAD, stat.S_IWRITE) if os.name == "nt" else (data, 0o500, 0o700)
        os.chmod(stuck, no)
        self.addCleanup(lambda: os.path.exists(stuck) and os.chmod(stuck, yes))
        with self.assertRaisesRegex(RuntimeError, "^Not all of its files could be deleted"):
            self.r.remove("tool")
        self.assertTrue(self.r.installed("tool"), "still installed: Remove can be pressed again")
        self.assertEqual(os.listdir(self.r.folder), ["tool"], "back under its own name")
        os.chmod(stuck, yes)
        self.r.remove("tool")
        self.assertEqual(os.listdir(self.r.folder), [])

    def test_remove_with_its_folder_in_use(self):      # (Windows: a file in it is open)
        self.files({"file": "tool.py"})
        with mock.patch.object(addonrun.os, "rename", side_effect=PermissionError("in use")), \
                self.assertRaisesRegex(RuntimeError, "^Not all of its files could be deleted"):
            self.r.remove("tool")
        self.assertEqual(sorted(os.listdir(self.d)), [addonrun.STATE, "tool.py"], "nothing was touched")

    @staticmethod
    def link_dir(target, path):
        """path as a link to folder target. Windows: a junction, which needs no right of its own."""
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(target, path)
        else:
            os.symlink(target, path)

    def test_remove_never_leaves_its_folder(self):
        other = tempfile.mkdtemp(prefix="other_")
        self.addCleanup(shutil.rmtree, other, True)
        for n in ("tool.py", addonrun.STATE, "drive.gpx"):
            with open(os.path.join(other, n), "w") as f:
                f.write('{"file": "tool.py"}')
        # links in it: the links go, what they point to stays
        self.files({"file": "tool.py"})
        self.link_dir(other, os.path.join(self.d, "folder"))
        if os.name != "nt":             # (a link to a file needs a right there)
            os.symlink(os.path.join(other, "drive.gpx"), os.path.join(self.d, "file"))
        os.makedirs(os.path.join(self.d, "data"))
        self.link_dir(other, os.path.join(self.d, "data", "deep"))
        self.r.remove("tool")
        self.assertFalse(os.path.lexists(self.d))
        self.assertEqual(len(os.listdir(other)), 3)
        # its folder itself a link: refused, the link as it was
        self.link_dir(other, self.d)
        with self.assertRaises(RuntimeError):
            self.r.remove("tool")
        self.assertTrue(addonrun._is_link(self.d))
        self.assertEqual(len(os.listdir(other)), 3)
        os.remove(self.d)
        # swapped for a link once it was checked: what is deleted is the folder that was checked
        self.files({"file": "tool.py"})
        listdir = os.listdir

        def swap(p):
            names = listdir(p)
            os.path.lexists(self.d) and os.rename(self.d, self.d + "-aside")
            self.link_dir(other, self.d)
            return names
        with mock.patch.object(addonrun.os, "listdir", swap):
            self.r.remove("tool")
        self.assertEqual(len(os.listdir(other)), 3)

    def test_forgetting_keeps_the_players_data(self):
        self.files({"file": "tool.py"})
        p = FakeProc()
        self.r.procs["tool"] = (p, 0.0)
        with mock.patch.object(addonrun, "_store_kernel", side_effect=AssertionError("a native call")), \
                mock.patch.object(addonrun, "_companion_kernel", side_effect=AssertionError("a native call")):
            self.r.drop_record("tool")
            self.assertEqual((p.returncode, os.listdir(self.d)), (-15, ["tool.py"]))
            self.r.drop_record("tool")          # (no record: no error)
            os.remove(os.path.join(self.d, "tool.py"))
            self.r.drop_record("tool")
            self.assertFalse(os.path.exists(self.d), "an empty folder goes")
            self.r.drop_record("tool")
        self.assertEqual(self.r.removes("tool"), 0)
        self.files({"file": "tool.py"})
        with mock.patch.object(addonrun.os, "remove", side_effect=PermissionError("in use")), \
                self.assertRaisesRegex(PermissionError, "in use"):
            self.r.drop_record("tool")
        self.assertEqual(sorted(os.listdir(self.d)), [addonrun.STATE, "tool.py"])

    def test_the_pages_record(self):
        self.assertEqual(self.r.info("tool"), {"installed": False, "running": False, "autostart": False})
        self.files({"file": "tool.py", "tag": 3, "autostart": 1})
        self.r.exits["tool"] = 7
        want = {"installed": True, "version": "3", "sha256": "", "running": False, "autostart": False, "exit": 7,
                "log": os.path.join(self.d, addonrun.LOG)}
        self.assertEqual(self.r.info("tool"), want)
        self.files({"file": "tool.py", "tag": "v1", "sha256": "ab", "autostart": True})
        p = FakeProc()
        self.r.procs["tool"] = (p, 0.0)
        want.update(version="v1", sha256="ab", running=True, autostart=True, exit=None)
        self.assertEqual(self.r.info("tool"), want)
        p.returncode = 2
        self.assertEqual(self.r.info("tool"), dict(want, running=False, exit=2), "it ended by itself")

    def test_the_logs_end(self):
        self.assertEqual(self.r.log_tail("tool"), [])
        self.files()
        for raw, n, want in ((b"", 20, []), (b"a\r\n\r\n  b  \n \t\nc", 20, ["a", "  b  ", "c"]),
                             (b"1\n2\n3\n", 2, ["2", "3"]), (b"10%\r20%\r30%", 1, ["30%"]),
                             (b"bad \xff\xfe\n", 20, ["bad \ufffd\ufffd"]),
                             (b"first\n" + b"x" * 16384, 20, ["x" * 16384])):
            with self.subTest(raw[:20]):
                with open(os.path.join(self.d, addonrun.LOG), "wb") as f:
                    f.write(raw)
                self.assertEqual(self.r.log_tail("tool", n), want)


if __name__ == "__main__":
    unittest.main()
