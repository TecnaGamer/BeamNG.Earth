"""The engine patches found by code, and never silent when they do not apply (2026-11-22: BeamNG 0.40.6 moved one
vtable by 0x20 and the Linux terfast / texkeep, pinned to exact addresses, dropped out for every player unseen).

- tools/gcpatch/bngearth_sigscan.h + bngearth_sigs.h: the Linux patches' masked whole-function signatures, searched
  in a BeamNG.drive.x64 laid out as the loader does (tools/gcpatch/test_sigs.c): found with the expected targets, and
  refused for a changed byte and for a second copy (needs gcc and the game's Linux executable: BNGE_GAME_BIN, else the
  Steam library's copy; skipped without them);
- launcher.patch_state: the status lines' states (the mod's enginepatches.lua has the same rules, its own test);
- enginepatch.keep_saying: a Windows patch that does not act says so again when the level starts."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import enginepatch  # noqa: E402
import launcher  # noqa: E402

GCPATCH = ROOT / "tools/gcpatch"
REF_BUILD_ID = "1ec1c227b48210ede9094f925c42793bffe35aef"     # BeamNG.drive 0.40.6.0.312033 Linux (Steam build 26758896; the signatures' reference)
REF = {"terfast": {"bounds": "0x1735dc0", "mats": "0x1735c00", "vb": "0x1734b30", "xform": "0x12b00d0",
                   "mats_tail": "0x1733c30", "get_transform": "0x80cd80", "vb_scan": "0x1734c55",
                   "vb_body": "0x1734c61", "vb_after": "0x1734d72"},
       "texkeep": {"create": "0xc6ece0", "loader": "0x173ec40", "request_delete": "0xc6a630",
                   "destroy_self": "0xc7d4d0", "ret_cached": "0x173f2ee", "ret_packed": "0x173f71e"}}


def game_binary():
    p = os.environ.get("BNGE_GAME_BIN") or os.path.expanduser(
        "~/.local/share/Steam/steamapps/common/BeamNG.drive/BinLinux/BeamNG.drive.x64")
    return p if os.path.isfile(p) else None


def build_id(path):
    out = subprocess.run(["readelf", "-n", path], capture_output=True, text=True).stdout
    for line in out.splitlines():
        if "Build ID:" in line:
            return line.split("Build ID:")[1].strip()
    return None


@unittest.skipUnless(shutil.which("gcc") and game_binary(), "needs gcc and BeamNG.drive.x64 (Linux)")
class LinuxSignatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="bnge_sigs_")
        cls.bin = game_binary()
        cls.exe = {}
        for patch in ("terfast", "texkeep"):
            exe = os.path.join(cls.tmp, "test_sigs_" + patch)
            subprocess.run(["gcc", "-O2", "-o", exe, str(GCPATCH / "test_sigs.c"), "-DPATCH_" + patch.upper(),
                            "-lm", "-pthread"], check=True, cwd=GCPATCH, capture_output=True)
            cls.exe[patch] = exe

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_sig(self, patch, mode="ok"):
        r = subprocess.run([self.exe[patch], self.bin, mode], capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout.strip()

    def test_found(self):
        ref = build_id(self.bin) == REF_BUILD_ID
        for patch in ("terfast", "texkeep"):
            code, out = self.run_sig(patch)
            self.assertEqual(code, 0, out)
            self.assertTrue(out.startswith(patch + ":"), out)
            words = out.split()
            got = {words[i]: words[i + 1] for i in range(1, len(words) - 1, 2) if words[i] in REF[patch]}
            if ref:       # (another build: found is all that can be said; the addresses may have moved)
                self.assertEqual(got, REF[patch])
            if patch == "texkeep":
                self.assertEqual(len(out.split("slots")[1].split()), 3 if ref else len(out.split("slots")[1].split()))

    def test_refused(self):
        for patch in ("terfast", "texkeep"):
            for mode, want in (("flip", "0 matches"), ("dup", "2 matches")):
                code, out = self.run_sig(patch, mode)
                self.assertEqual(code, 0, out)          # (the refusal is the pass)
                self.assertIn("refused", out)
                self.assertIn(want, out)

    @unittest.skipUnless(shutil.which("objdump"), "needs objdump")
    def test_header_is_current(self):
        if build_id(self.bin) != REF_BUILD_ID:
            self.skipTest("not the reference build")
        try:
            import elftools  # noqa: F401
        except ImportError:
            self.skipTest("needs pyelftools")
        out = subprocess.run([sys.executable, str(GCPATCH / "mksigs.py"), self.bin], capture_output=True, text=True,
                             check=True, timeout=600).stdout
        self.assertEqual(out, (GCPATCH / "bngearth_sigs.h").read_text())


def c_sources():
    return {p.name: p.read_text() for p in sorted(GCPATCH.glob("bngearth_*.c"))}


def c_function(text, header):
    """The body of the C function whose definition starts with `header` (to its closing brace at column 0)."""
    i = text.index(header)
    return text[i:text.index("\n}\n", i) + 3]


class RefusalContract(unittest.TestCase):
    """r290 whole invariant: every Linux locate function (tf_locate, tk_locate, cc_locate) returns NULL or its why
    buffer, always written (bnge_refuse / bnge_found_once), and every caller prints what it returned: a refusal can
    never print an unwritten buffer (tf_locate / tk_locate returned a string literal after their first searches and the
    constructors printed `why`)."""

    def locates(self):
        found = {}
        for name, text in c_sources().items():
            for m in re.finditer(r"^static (?:const char \*|int )(\w+_locate)\(", text, re.M):
                found[m.group(1)] = (name, text, m.group(0))
        return found

    def test_every_locate_returns_null_or_its_written_why(self):
        found = self.locates()
        self.assertEqual(sorted(found), ["cc_locate", "tf_locate", "tk_locate"])
        for fn, (name, text, header) in found.items():
            with self.subTest(fn):
                self.assertTrue(header.startswith("static const char *"), f"{name}: {header} (the one contract)")
                body = c_function(text, header)
                rets = re.findall(r"\breturn\b([^;]*);", body)
                self.assertTrue(rets)
                for r in rets:
                    r = r.strip()
                    self.assertTrue(r in ("NULL", "why") or r.startswith("bnge_refuse(why,"), f"{fn}: return {r}")
                # the first searches: each through bnge_found_once into this why
                self.assertNotIn("bnge_sig_find(", body, fn)

    def test_every_caller_prints_the_returned_reason(self):
        calls = 0
        for name, text in c_sources().items():
            for m in re.finditer(r"(\w+_locate)\(&m", text):
                calls += 1
                line = text[text.rindex("\n", 0, m.start()) + 1:text.index("\n", m.end())]
                self.assertRegex(line, r"refused\s*=\s*" + m.group(1), f"{name}: {line.strip()}")
            # no message prints the buffer itself (the format's argument after the string)
            self.assertNotRegex(text, r'"\s*,\s*why\s*,', name)
        self.assertEqual(calls, 3)
        test_sigs = (GCPATCH / "test_sigs.c").read_text()
        self.assertNotIn("? NULL : why", test_sigs)       # (the harness prints what the function returns too)

    @unittest.skipUnless(shutil.which("gcc"), "needs gcc")
    def test_a_later_check_refuses_with_its_reason(self):
        # no game file: each first-searched function laid alone in a fake code segment; a callee / constant / global
        # check refuses, and what comes back is the written why buffer (fail-first on 555bd753d: "not the why buffer")
        for patch in ("terfast", "texkeep", "cloudctl"):
            with self.subTest(patch):
                r = subprocess.run([harness(patch), "--synthetic"], capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("PASS", r.stdout)


_HARNESS = {}


def harness(patch):
    """tools/gcpatch/test_sigs.c built once for `patch` (niced; removed at exit)."""
    if patch not in _HARNESS:
        import atexit
        d = tempfile.mkdtemp(prefix="bnge_sigs_")
        atexit.register(shutil.rmtree, d, True)
        exe = os.path.join(d, "test_sigs_" + patch)
        subprocess.run(["nice", "-n", "19", "gcc", "-O2", "-o", exe, str(GCPATCH / "test_sigs.c"),
                        "-DPATCH_" + patch.upper(), "-lm", "-pthread"], check=True, cwd=GCPATCH, capture_output=True)
        _HARNESS[patch] = exe
    return _HARNESS[patch]


class TerfastInstallVerdict(unittest.TestCase):
    """r290: terfast's install lines (tf_status_lines) for every hook outcome: the constructor's first line (the one
    the launcher keeps) and each line of the watcher (they carry the targets line: what the mod and the telemetry
    read) give one verdict: on only with all hooks in, else failed (a failed hole hook said "installed" first)."""

    WATCHER = ("applied (BeamNG.Earth level)", "ready (stock outside the BeamNG.Earth level)",
               "ready (held stock by BNGEARTH_TERFAST_CTL)")

    def test_watcher_lines_carry_the_targets_line(self):
        body = c_function((GCPATCH / "bngearth_terfast.c").read_text(), "static void *watch_flag(")
        for w in self.WATCHER:
            self.assertIn(f'"{w}"', body)
        self.assertRegex(body, re.compile(r'stock %llu \(%s\)".*?g_found\);', re.S), "every watcher line has g_found")
        ctor = c_function((GCPATCH / "bngearth_terfast.c").read_text(), "__attribute__((constructor)) static void bngearth_terfast(")
        self.assertNotIn('"installed', ctor, "the first line comes from tf_status_lines only")
        self.assertIn("tf_status_lines(msg, sizeof msg, g_found, sizeof g_found, mats_ok, holes_ok", ctor)

    @unittest.skipUnless(shutil.which("gcc"), "needs gcc")
    def test_one_verdict_for_every_hook_outcome(self):
        r = subprocess.run([harness("terfast"), "--status"], capture_output=True, text=True, timeout=60, check=True)
        rows = [line.split("\t") for line in r.stdout.strip().splitlines()]
        self.assertEqual(len(rows), 4, r.stdout)
        t = 1795300000
        for head, _, first, _, found in rows:
            with self.subTest(head):
                ok = head == "mats 1 holes 1"
                want = "on" if ok else "failed"
                self.assertEqual(launcher.patch_state(f"{t} pid 1: {first}", t)[0], want, first)
                for w in self.WATCHER:
                    line = f"{t} pid 1: {w}: cell scans fast 0 bounds / 0 layers / 0 holes, stock 0 ({found})"
                    self.assertEqual(launcher.patch_state(line, t)[0], want, line)
                if not ok:
                    self.assertIn("could not be patched", first)
                    for part, bit in (("layer scan", "mats 0"), ("hole scan", "holes 0")):
                        self.assertEqual(part in first, bit in head, first)


class StaleLibrary(unittest.TestCase):
    """launcher.gcpatch_stale_source: a source checkout's tools/gcpatch/build library older than its sources is named
    (2026-12-05: a 2026-11-14 build reported texkeep / terfast off on 0.40.6.0.312033, the signatures' own build)."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="bnge_stale_")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.src = os.path.join(self.root, "tools", "gcpatch")
        os.makedirs(os.path.join(self.src, "build"))
        os.makedirs(os.path.join(self.root, "gcpatch"))
        self.lib = os.path.join(self.src, "build", launcher.GCPATCH_NAME)
        self.bundled = os.path.join(self.root, "gcpatch", launcher.GCPATCH_NAME)
        for p in (self.lib, self.bundled):
            Path(p).write_bytes(b"\x7fELF")
        for n in ("bngearth_texkeep.c", "bngearth_sigs.h", "README.md", "test_sigs.c"):
            Path(self.src, n).write_text("x")
        p = mock.patch.object(launcher, "ROOT", self.root)
        p.start()
        self.addCleanup(p.stop)

    def age(self, path, t):
        os.utime(path, (t, t))

    def test_newer_library_is_current(self):
        for n in os.listdir(self.src):
            if os.path.isfile(os.path.join(self.src, n)):
                self.age(os.path.join(self.src, n), 1000)
        self.age(self.lib, 2000)
        self.assertIsNone(launcher.gcpatch_stale_source(self.lib))

    def test_older_library_names_the_newest_source(self):
        for n in os.listdir(self.src):
            if os.path.isfile(os.path.join(self.src, n)):
                self.age(os.path.join(self.src, n), 1000)
        self.age(os.path.join(self.src, "bngearth_sigs.h"), 3000)
        self.age(self.lib, 2000)
        self.assertEqual(launcher.gcpatch_stale_source(self.lib), os.path.join(self.src, "bngearth_sigs.h"))

    def test_only_patch_sources_count(self):          # (a README or the offline test is not in the library)
        for n in os.listdir(self.src):
            if os.path.isfile(os.path.join(self.src, n)):
                self.age(os.path.join(self.src, n), 1000)
        self.age(os.path.join(self.src, "README.md"), 3000)
        self.age(os.path.join(self.src, "test_sigs.c"), 3000)
        self.age(self.lib, 2000)
        self.assertIsNone(launcher.gcpatch_stale_source(self.lib))

    def test_bundled_library_is_never_stale(self):
        self.age(self.bundled, 1)
        self.assertIsNone(launcher.gcpatch_stale_source(self.bundled))

    def test_gcpatch_lib_says_so_and_still_preloads(self):
        os.unlink(self.bundled)
        self.age(os.path.join(self.src, "bngearth_sigs.h"), 1000)
        self.age(os.path.join(self.src, "bngearth_texkeep.c"), 3000)      # the newest source
        self.age(self.lib, 1)
        said = []
        with mock.patch.object(launcher, "data_dir", return_value=os.path.join(self.root, "data")), \
                mock.patch.object(launcher, "problem", side_effect=lambda m, h=None: said.append((m, h))):
            got = launcher.gcpatch_lib()
        self.assertEqual(got, os.path.join(self.root, "data", "gcpatch", launcher.GCPATCH_NAME))
        self.assertEqual(len(said), 1)
        self.assertIn("older than its source", said[0][0])
        self.assertIn("bngearth_texkeep.c", said[0][0])           # the newest source's basename
        self.assertEqual(Path(got).read_bytes(), Path(self.lib).read_bytes())   # the copy is the (stale) library, as before
        self.assertIn("tools/gcpatch/build.sh", said[0][1])


class PatchState(unittest.TestCase):
    def test_states(self):
        t = 1795300000
        cases = [
            (f"{t} pid 1: applied: grass kept across terrain block moves (BeamNG.Earth level)", "on"),
            (f"{t} pid 1: ready: applied while the BeamNG.Earth level runs", "on"),
            (f"{t} launcher pid 2: ready: applied while the BeamNG.Earth level runs (launcher patch, block at 0x1)", "on"),
            (f"{t} pid 1: not applied: another game build (tf_bounds: 0 matches of its code; build id x); stock", "failed"),
            (f"{t} pid 1: applied (BeamNG.Earth level): x (found by signature; HALF APPLIED: y)", "failed"),
            (f"{t} pid 1: off (BNGEARTH_TERFAST_OFF set)", "off"),
            (f"{t} pid 1: something nobody wrote yet", "failed"),
            ("", "none"), ("junk", "none"),
        ]
        for text, want in cases:
            self.assertEqual(launcher.patch_state(text, t)[0], want, text)
        self.assertEqual(launcher.patch_state(f"{t - 100} pid 1: applied: x", t)[0], "none")   # an earlier run's


class KeepSaying(unittest.TestCase):
    def test_said_again_at_the_level_start(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "temp"))
            name = "beamngEarth_test.txt"
            enginepatch.write_status(d, name, "not applied: x")
            path = os.path.join(d, "temp", name)
            os.utime(path, (0, 0))
            enginepatch.keep_saying(d, name, "not applied: x")
            time.sleep(2 * enginepatch.FLAG_POLL_S)
            self.assertEqual(os.path.getmtime(path), 0)                  # no level: not written again
            open(os.path.join(d, "temp", enginepatch.LEVEL_FLAG), "w").close()
            t0 = time.time()
            while os.path.getmtime(path) == 0 and time.time() - t0 < 5:
                time.sleep(0.05)
            self.assertGreater(os.path.getmtime(path), 0)
            # (the file is opened, and so emptied, before its line is written: read until the line is there)
            said = ""
            while "not applied: x" not in said and time.time() - t0 < 5:
                with open(path) as f:
                    said = f.read()
                time.sleep(0.01)
            self.assertIn("not applied: x", said)


if __name__ == "__main__":
    unittest.main()
