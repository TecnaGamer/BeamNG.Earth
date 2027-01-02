"""The regional update carries data only. Installation is all or nothing."""
import gzip
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import cip_update as update


def digest(data):
    return hashlib.sha256(data).hexdigest()


def region(root, version, facts=True):
    (root / "bake").mkdir(parents=True)
    meta = dict(format=1)
    for kind, name, prefix in update.PACKS:
        if kind == "facts" and not facts:
            continue
        # The index is opaque to the updater. Shift the payload offsets, change
        # the stamps, reorder records, drop a record and introduce a literal.
        data = b"index"
        ranges = {}
        if kind == "plans":
            seq = b"p"
        else:
            data += b"i" * version
            seq = b"abcd" if not version else b"cabe"
        for i, char in enumerate(seq):
            item = bytes([version if char != ord("a") else 0]) * prefix + bytes([char]) * (200 + char)
            ranges[str(i)] = dict(offset=len(data), length=len(item), sha256=digest(item))
            data += item
        meta[kind] = dict(file=name, sha256=digest(data), index_bytes=ranges["0"]["offset"],
                          ranges=ranges, packed_bytes=len(data))
        (root / "bake" / name).write_bytes(data)
    (root / "manifest.json").write_text(json.dumps(meta), encoding="utf-8")


class UpdateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a, self.b, self.delta, self.out = (self.root / k for k in ("a", "b", "a-b.cipd", "result"))
        region(self.a, 0)
        region(self.b, 1)
        (self.b / "revisit").write_bytes(b"private")
        self.info = update.build(self.a, self.b, self.delta)

    def check(self, target):
        for f in self.out.rglob("*"):
            if f.is_file():
                self.assertEqual(f.read_bytes(), (target / f.relative_to(self.out)).read_bytes())
        self.assertFalse((self.out / "revisit").exists())
        self.assertEqual(sorted(p.name for p in (target / "bake").iterdir()),
                         sorted(p.name for p in (self.out / "bake").iterdir()))

    def test_install(self):
        self.assertEqual(self.info["packs"]["elevation"]["reused_records"], 3)
        self.assertEqual(self.info["packs"]["facts"]["fresh_headers"], 2)
        self.assertNotIn(b"private", gzip.decompress(self.delta.read_bytes()))
        got = update.apply(self.a, self.delta, self.out, self.info["sha256"])
        self.assertEqual(got["target"], self.info["target"])
        self.assertEqual(got["linked"], ["plans"])
        self.check(self.b)
        with self.assertRaises(FileExistsError):
            update.apply(self.a, self.delta, self.out, self.info["sha256"])
        self.check(self.b)

    def test_optional_pack_added_or_removed(self):
        small = self.root / "small"
        region(small, 1, facts=False)
        for i, (old, new) in enumerate(((self.a, small), (small, self.b))):
            self.out = self.root / str(i)
            delta = self.root / f"{i}.cipd"
            info = update.build(old, new, delta)
            with patch.object(update.os, "link", side_effect=OSError("cross-device")):
                self.assertEqual(update.apply(old, delta, self.out, info["sha256"])["linked"], [])
            self.check(new)

    def test_reject_base_and_digest(self):
        with self.assertRaisesRegex(ValueError, "update digest"):
            update.apply(self.a, self.delta, self.out, "0" * 64)
        with self.assertRaisesRegex(ValueError, "base manifest"):
            update.apply(self.b, self.delta, self.out, self.info["sha256"])
        (self.a / "bake" / "cip-elevation.cipe").write_bytes(b"short")
        with self.assertRaisesRegex(ValueError, "wrong pack"):
            update.apply(self.a, self.delta, self.out, self.info["sha256"])
        self.assertFalse(self.out.exists())

    def test_bad_recipe_leaves_no_partial_install(self):
        data = gzip.decompress(self.delta.read_bytes())
        copy = b"H" + update.U32.pack(2)
        self.assertIn(copy, data)
        for bad in (data + b"tail", data[:-1], data.replace(copy, b"H" + update.U32.pack(999)),
                    data[:-1] + b"x", data.replace(b"cip-plans.cipp", b"../../evil")):
            self.delta.write_bytes(gzip.compress(bad))
            with self.assertRaises((ValueError, KeyError, json.JSONDecodeError)):
                update.apply(self.a, self.delta, self.out, digest(self.delta.read_bytes()))
            self.assertFalse(self.out.exists())
        self.assertFalse((self.root / "evil").exists())

    def test_bad_ranges(self):
        info = json.loads((self.a / "manifest.json").read_text())
        for n in (-1, 0, 1, update.MAX_RECORD + 1):
            info["plans"]["ranges"]["0"]["length"] = n
            with self.assertRaises(ValueError):
                update._manifest(json.dumps(info).encode())


if __name__ == "__main__":
    unittest.main()
