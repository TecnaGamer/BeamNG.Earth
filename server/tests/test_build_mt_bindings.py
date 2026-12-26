"""tools/build_mt_bindings.py: each mirror's copy of a Mapterhorn archive read whole (ranges ahead, in order, every one
after the first If-Match its ETag) through MD5; --mirrors; exit status 3 when nothing was bound. No network."""
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import build_mt_bindings as bmb  # noqa: E402
import mtarchive  # noqa: E402

SRC, MTD = mtarchive.HOSTS


class FakeCopies:
    """{host: (bytes, ETag)} served as build_mt_bindings._get would."""

    def __init__(self, copies):
        self.copies, self.calls, self.lock = copies, [], threading.Lock()

    def get(self, url, start, end, etag=None, tries=6):
        host = url.split("/")[2]
        data, tag = self.copies[host]
        with self.lock:
            self.calls.append((host, start, end, etag))
        if etag is not None and etag != tag:
            raise bmb.Changed("412")
        return data[start:end], tag, len(data)


class HashTest(unittest.TestCase):
    def test_ranges_ahead_in_order_pinned(self):
        data = os.urandom(10_000)
        f = FakeCopies({SRC: (data, '"e-3"')})
        with mock.patch.object(bmb, "_get", f.get):
            md5, etag = bmb.hash_copy(f"https://{SRC}/x/6-1-2.pmtiles", len(data), chunk=999, ahead=4)
        self.assertEqual((md5, etag), (hashlib.md5(data).hexdigest(), '"e-3"'))
        self.assertIsNone(f.calls[0][3], "the first read learns the ETag")
        self.assertTrue(all(c[3] == '"e-3"' for c in f.calls[1:]), "every later one If-Match it")
        self.assertEqual(sorted((c[1], c[2]) for c in f.calls),
                         [(a, min(len(data), a + 999)) for a in range(0, len(data), 999)])

    def test_no_strong_etag_not_pinned(self):
        """Codex r205m P2-1: a copy answering with no strong ETag (weak, a bare token, "*", none) is never bound: the
        client would leave it out (mtarchive.strong_etag)."""
        data = os.urandom(3000)
        for tag in ('W/"e-3"', "e-3", "*", ""):
            f = FakeCopies({SRC: (data, tag)})
            with mock.patch.object(bmb, "_get", f.get), self.assertRaises(bmb.Changed, msg=tag):
                bmb.hash_copy(f"https://{SRC}/x/6-1-2.pmtiles", len(data), chunk=999, ahead=4)
            self.assertEqual(len(f.calls), 1, "nothing read past the first range")

    def _run(self, copies, items, args, version="0.0.13", existing=None):
        with tempfile.TemporaryDirectory() as d:
            lst = os.path.join(d, "urls.json")
            with open(lst, "w") as fh:
                json.dump({"version": version, "items": items}, fh)
            out = os.path.join(d, "out.json")
            if existing is not None:
                with open(out, "wb") as fh:
                    fh.write(existing)
            f = FakeCopies(copies)
            argv = ["build_mt_bindings.py", "--list", lst, "--out", out] + args
            code = 0
            with mock.patch.object(bmb, "_get", f.get), mock.patch.object(sys, "argv", argv), \
                    mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                try:
                    bmb.main()
                except SystemExit as e:
                    code = e.code
            if not os.path.exists(out):
                return code, None, f
            with open(out) as fh:
                return code, json.load(fh), f

    def test_mirrors_and_exit_status(self):
        good, bad = b"archive bytes" * 100, b"another release" * 100
        items = [{"name": "6-1-2.pmtiles", "md5sum": hashlib.md5(good).hexdigest(), "size": len(good),
                  "min_zoom": 13, "max_zoom": 14}]
        code, doc, f = self._run({SRC: (good, '"a"'), MTD: (bad[:len(good)], '"b"')}, items, [])
        self.assertEqual(code, 0)
        self.assertEqual(doc["archives"]["6-1-2.pmtiles"]["mirrors"], {SRC: '"a"'}, "the other copy's MD5 differs")
        code, doc, f = self._run({SRC: (good, '"a"'), MTD: (good, '"b"')}, items, ["--mirrors", MTD])
        self.assertEqual(doc["archives"]["6-1-2.pmtiles"]["mirrors"], {MTD: '"b"'})
        self.assertEqual({c[0] for c in f.calls}, {MTD}, "only the asked mirror read")
        code, doc, f = self._run({SRC: (bad[:len(good)], '"a"'), MTD: (good, '"b"')}, items, ["--mirrors", SRC])
        self.assertEqual((code, doc), (3, None), "asked and nothing bound: a failed run, no empty binding written")
        code, doc, f = self._run({}, items, ["--mirrors", "example.org"])
        self.assertTrue(code and doc is None and not f.calls, "an unknown mirror: refused before any read")

    def test_a_list_the_client_refuses_is_not_bound(self):
        """Codex r205n: the list is put through the client's own checks (dem.check_release_list) first: one every
        client refuses whole (a max_zoom of 31, a tile 6-64-0, no valid version, past the client's cap) binds
        nothing it reads, so exit status 2, nothing read or written."""
        good = b"archive bytes" * 100
        ok = {"name": "6-1-2.pmtiles", "md5sum": hashlib.md5(good).hexdigest(), "size": len(good),
              "min_zoom": 13, "max_zoom": 14}
        copies = {SRC: (good, '"a"'), MTD: (good, '"b"')}
        for items, version in (([ok, dict(ok, name="6-3-4.pmtiles", max_zoom=31)], "0.0.13"),
                               ([ok, dict(ok, name="6-64-0.pmtiles")], "0.0.13"), ([ok], "t")):
            code, doc, f = self._run(copies, items, [], version)
            self.assertEqual((code, doc, f.calls), (2, None, []), (items, version))
        with mock.patch.object(mtarchive, "LIST_MAX_BYTES", 50):
            code, doc, f = self._run(copies, [ok], [])
        self.assertEqual((code, doc, f.calls), (2, None, []), "past the client's cap")
        code, doc, f = self._run(copies, [ok], [])
        self.assertEqual((code, sorted(doc["archives"]["6-1-2.pmtiles"]["mirrors"])), (0, sorted(copies)))

    def test_a_binding_the_client_would_not_read_whole_is_not_written(self):
        """The output is read back by the client's parser and cap (mtarchive.bindings_of, BINDINGS_MAX_BYTES)."""
        good = b"archive bytes" * 100
        ok = {"name": "6-1-2.pmtiles", "md5sum": hashlib.md5(good).hexdigest(), "size": len(good),
              "min_zoom": 13, "max_zoom": 14}
        with mock.patch.object(mtarchive, "BINDINGS_MAX_BYTES", 50):
            code, doc, _f = self._run({SRC: (good, '"a"')}, [ok], ["--mirrors", SRC])
        self.assertEqual((code, doc), (2, None))
        with mock.patch.object(mtarchive, "bindings_of", return_value={}):
            code, doc, _f = self._run({SRC: (good, '"a"')}, [ok], ["--mirrors", SRC])
        self.assertEqual((code, doc), (2, None))


    def test_no_entry_no_binding(self):
        """Codex r205o P2-2: a run that leaves no entry (a --names filter that matches nothing, --max-gb leaving every
        archive out, nothing bound) never writes the empty binding, which withdraws every archive at each player's
        next refresh, nor replaces --out with one: exit 2 (3 when hashing bound nothing), the older file untouched.
        A --names the list does not hold is refused before any read. A withdrawal is the hand-written empty binding
        (HOSTING.md), which the client still reads as one."""
        good = b"archive bytes" * 100
        ok = {"name": "6-1-2.pmtiles", "md5sum": hashlib.md5(good).hexdigest(), "size": len(good),
              "min_zoom": 13, "max_zoom": 14}
        copies = {SRC: (good, '"a"'), MTD: (good, '"b"')}
        older = json.dumps({"format": 1, "archives": {"6-1-2.pmtiles": {
            "md5": "b" * 32, "size": 7, "mirrors": {SRC: '"old"'}}}}).encode()
        for args, want in ((["--names", "6-1-3.pmtiles"], 2), (["--names", "6-1-2.pmtiles", "6-64-0.pmtiles"], 2),
                           (["--max-gb", "0.000000001"], 2)):
            for existing in (None, older):
                code, doc, f = self._run(copies, [ok], args, existing=existing)
                self.assertEqual((code, f.calls), (want, []), args)
                self.assertEqual(doc, None if existing is None else json.loads(older), (args, "--out untouched"))
        code, doc, f = self._run({SRC: (b"x" * len(good), '"a"'), MTD: (b"y" * len(good), '"b"')}, [ok], [],
                                 existing=older)
        self.assertEqual((code, doc), (3, json.loads(older)), "hashed, nothing bound: the older file kept")
        self.assertTrue(f.calls)
        # (a --merge that keeps an entry still writes it, nothing new asked: exit 0)
        merged = json.dumps({"format": 1, "archives": {"6-1-2.pmtiles": {
            "md5": ok["md5sum"], "size": ok["size"], "mirrors": {SRC: '"a"'}}}}).encode()
        with tempfile.TemporaryDirectory() as d:     # (a closed file the tool opens by name: Windows opens no open temp file)
            m = os.path.join(d, "merge.json")
            with open(m, "wb") as fh:
                fh.write(merged)
            code, doc, f = self._run(copies, [ok], ["--merge", m, "--names", "6-1-2.pmtiles"])
        self.assertEqual((code, list(doc["archives"]), f.calls), (0, ["6-1-2.pmtiles"], []))
        self.assertEqual(mtarchive.bindings_of(json.dumps({"format": 1, "archives": {}})), {}, "the withdrawal")


if __name__ == "__main__":
    unittest.main()
