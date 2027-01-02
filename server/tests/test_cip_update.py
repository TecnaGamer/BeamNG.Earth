"""The regional update carries data only. Installation is all or nothing."""
import gzip
import hashlib
import io
import json
from pathlib import Path
import shutil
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

    def test_metadata_roundtrip_and_compact_base(self):
        # Introduce a new index, then update it from an overlay. Keep the
        # target bytes exact even when indentation and key order change.
        small = self.root / "small"
        region(small, 0, facts=False)
        index = self.b / "manifest.json"
        index.write_text(json.dumps(json.loads(index.read_bytes()), sort_keys=True, indent=2))
        old = small
        for i, target in enumerate((self.a, self.b, self.a, small)):
            delta = self.root / f"spans{i}.cipd"
            self.out = self.root / f"dest{i}"
            info = update.build(old, target, delta, delta_metadata=True)
            self.assertTrue(gzip.decompress(delta.read_bytes()).startswith(update.METADATA_MAGIC))
            got = update.apply(old, delta, self.out, info["sha256"], compact=i == 1)
            if i == 1:
                self.assertTrue(got["overlay_bytes"])
            else:
                self.check(target)
            self.assertEqual(got["target"], digest((target / "manifest.json").read_bytes()))
            old = self.out

    def test_metadata_spans_and_partial_windows(self):
        base = bytes(range(256)) * 100
        for target in (base, b"xyz" + base[54:] + b"tail", base[:31], base[:32], base[:33],
                       b"other data", base[::-1], b"X" * 999):
            stream = io.BytesIO()
            update._write_spans(stream, base, target)
            if target == base:
                self.assertLess(stream.tell(), len(base) // 10)
            stream.seek(0)
            self.assertEqual(update._read_spans(stream, base, len(target)), target)
            self.assertEqual(stream.read(), b"")

    def test_reject_invalid_spans_and_target_digest(self):
        for span in ((0, 0, 0), (0, 0, 31), (1, 0, 32), (0, 1, 32), (31, 0, 0), (32, 1, 0), (32, 0, 0)):
            with self.subTest(span=span), self.assertRaises(ValueError):
                update._read_spans(io.BytesIO(update.SPAN.pack(*span)), bytes(32), 32)
        for n in (0, update.MAX_META + 1):
            with self.assertRaises(ValueError):
                update._read_spans(io.BytesIO(), b"", n)
        delta = self.root / "spans.cipd"
        update.build(self.a, self.b, delta, delta_metadata=True)
        raw = bytearray(gzip.decompress(delta.read_bytes()))
        raw[len(update.METADATA_MAGIC) + 32 + update.U32.size] ^= 1
        delta.write_bytes(gzip.compress(raw))
        with self.assertRaisesRegex(ValueError, "target manifest"):
            update.apply(self.a, delta, self.out, digest(delta.read_bytes()))
        self.assertFalse(self.out.exists())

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

    def test_introduce_and_remove_companions_across_versions(self):
        path = self.b / "manifest.json"
        new = json.loads(path.read_bytes())
        for kind, name, _ in update.EXTRAS:
            data = b"index" + kind.encode() * 50
            (self.b / "bake" / name).write_bytes(data)
            new[kind] = dict(file=name, sha256=digest(data), index_bytes=5, packed_bytes=len(data),
                             ranges={"0": dict(offset=5, length=len(data) - 5)})
        with self.assertRaisesRegex(ValueError, "region manifest"):
            update._manifest(json.dumps(new).encode())
        new["format"] = 2
        path.write_text(json.dumps(new))
        first, second = self.root / "first", self.root / "second"
        upgrade = update.build(self.a, self.b, first)
        update.apply(self.a, first, self.out, upgrade["sha256"], compact=True)
        for _, name, _ in update.EXTRAS:
            self.assertEqual((self.out / "bake" / name).read_bytes(), (self.b / "bake" / name).read_bytes())
        downgrade = update.build(self.out, self.a, second)
        back = self.root / "back"
        update.apply(self.out, second, back, downgrade["sha256"])
        saved, self.out = self.out, back
        self.check(self.a)
        (saved / "bake" / update.EXTRAS[0][1]).write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "wrong pack"):
            update.apply(saved, second, self.root / "failed", downgrade["sha256"])
        self.assertFalse((self.root / "failed").exists())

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

    def test_compact_updates_flatten_and_materialize(self):
        got = update.apply(self.a, self.delta, self.out, self.info["sha256"], compact=True)
        self.assertEqual(sorted(got["overlay_bytes"]), ["elevation", "facts"])
        self.assertEqual(got["linked"], ["plans"])
        base = self.a / "bake" / "cip-elevation.cipe"
        current = self.out
        for i in (1, 2):
            target = self.root / f"release{i}"
            region(target, i)
            # Keep one old replacement header and replace the other. The
            # last item was a literal in the first release.
            if i == 2:
                for kind, name, prefix in update.PACKS[1:]:
                    path = target / "bake" / name
                    path.write_bytes(path.read_bytes().replace(b"\2" * prefix, b"\1" * prefix, 1))
                    manifest = target / "manifest.json"
                    data = json.loads(manifest.read_bytes())
                    data[kind]["sha256"] = update._digest(path)
                    entry = data[kind]["ranges"]["0"]
                    entry["sha256"] = digest(path.read_bytes()[entry["offset"]:][:entry["length"]])
                    manifest.write_text(json.dumps(data))
            delta = self.root / f"change{i}"
            stats = update.build(self.b, target, delta)
            self.out = self.root / f"updated{i}"
            update.apply(current, delta, self.out, stats["sha256"], compact=True)
            self.assertTrue(base.samefile(self.out / "bake" / (base.name + ".base")))
            shutil.rmtree(current)
            current = self.out
        shutil.rmtree(self.a)
        self.out = self.root / "full"
        delta = self.root / "unchanged"
        stats = update.build(target, target, delta)
        update.apply(current, delta, self.out, stats["sha256"])
        self.check(target)

    def test_unchanged_compact_pair_is_reported_as_linked(self):
        update.apply(self.a, self.delta, self.out, self.info["sha256"], compact=True)
        delta, next_dir = self.root / "same", self.root / "next"
        info = update.build(self.b, self.b, delta, delta_metadata=True)
        got = update.apply(self.out, delta, next_dir, info["sha256"], compact=True)
        self.assertEqual(set(got["linked"]), {"plans", "elevation", "facts"})
        for path in (self.out / "bake").iterdir():
            self.assertTrue(path.samefile(next_dir / "bake" / path.name))

    def test_publish_from_compact_and_to_compact(self):
        update.apply(self.a, self.delta, self.out, self.info["sha256"], compact=True)
        self.assertTrue((self.out / "bake" / "cip-elevation.cipe.base").exists())
        third = self.root / "third"
        region(third, 2)
        for i, (old, new) in enumerate(((self.b, third), (self.a, self.b))):
            full = self.root / f"full{i}"
            compact = self.root / f"compact{i}"
            expected = update.build(old, new, full)
            actual = update.build(self.out if old == self.b else old, self.out if new == self.b else new, compact)
            self.assertEqual(actual, expected)
            self.assertEqual(compact.read_bytes(), full.read_bytes())
        base = self.out / "bake" / "cip-elevation.cipe.base"
        data = base.read_bytes()
        base.write_bytes(data.replace(b"a" * 297, b"x" * 297))
        with self.assertRaisesRegex(ValueError, "wrong pack"):
            update.build(self.out, third, self.root / "bad")
        self.assertFalse((self.root / "bad").exists())

    def test_no_hard_links_or_low_reuse(self):
        with patch.object(update.os, "link", side_effect=OSError("cross-device")):
            update.apply(self.a, self.delta, self.out, self.info["sha256"], compact=True)
        self.check(self.b)
        self.out = self.root / "low"
        # Replacing a second body leaves too little shared data to keep the base.
        manifest = self.b / "manifest.json"
        data = json.loads(manifest.read_bytes())
        for kind, name, prefix in update.PACKS[1:]:
            path = self.b / "bake" / name
            path.write_bytes(path.read_bytes().replace(b"c" * 299, b"x" * 299))
            data[kind]["sha256"] = update._digest(path)
            data[kind]["ranges"]["0"]["sha256"] = digest(bytes([1]) * prefix + b"x" * 299)
        manifest.write_text(json.dumps(data))
        delta = self.root / "low.cipd"
        info = update.build(self.a, self.b, delta)
        got = update.apply(self.a, delta, self.out, info["sha256"], compact=True)
        self.assertFalse(got["overlay_bytes"])
        self.check(self.b)

    def test_reject_damaged_overlay(self):
        update.apply(self.a, self.delta, self.out, self.info["sha256"], compact=True)
        delta = self.root / "unchanged"
        info = update.build(self.b, self.b, delta)
        path = self.out / "bake" / "cip-facts.cipf"
        data = path.read_bytes()
        view = update.view
        start = len(view.MAGIC) + view.HEADER.size + len(b"indexi")
        for bad in (data[:-1], data + b"x", data[:-1] + b"x", data[:start] + b"\xff" * 8 + data[start + 8:]):
            path.write_bytes(bad)
            with self.assertRaises(ValueError):
                update.apply(self.out, delta, self.root / "next", info["sha256"], compact=True)
            self.assertFalse((self.root / "next").exists())
        path.write_bytes(data)
        Path(view.backing(path)).unlink()
        with self.assertRaises(OSError):
            update.apply(self.out, delta, self.root / "next", info["sha256"], compact=True)
        self.assertFalse((self.root / "next").exists())

    def test_regional_pack_reads_logical_offsets(self):
        import bakepack
        for root, version in ((self.a, 0), (self.b, 1)):
            path = root / "bake" / "cip-facts.cipf"
            writer = bakepack.Writer(str(path))
            for k in ("a", "b", "c"):
                writer.add(k, bytes([version]) * 32 + k.encode() * (1000 + (version if k == "b" else 0)))
            writer.close(dict(version=version))
            pack = bakepack.Pack(str(path))
            manifest = root / "manifest.json"
            data = json.loads(manifest.read_bytes())
            spans = {k: dict(offset=pack.base + off, length=n) for k, (off, n) in pack.items.items()}
            data["facts"].update(sha256=update._digest(path), ranges=spans,
                                 packed_bytes=path.stat().st_size, index_bytes=pack.base)
            manifest.write_text(json.dumps(data))
        delta = self.root / "packs"
        info = update.build(self.a, self.b, delta)
        update.apply(self.a, delta, self.out, info["sha256"], compact=True)
        path = self.out / "bake" / path.name
        overlay = bakepack.Pack(str(path), regional=True)
        self.assertLess(path.stat().st_size, overlay.overlay.size)
        self.assertEqual(overlay.meta, pack.meta)
        for k in ("c", "b", "a", "absent"):
            self.assertEqual(overlay.get(k), pack.get(k))
        for k, (off, n) in overlay.items.items():
            for prefix in (0, 32, 40, n):
                self.assertEqual(overlay.overlay.get(path, overlay.base + off, n, prefix=prefix),
                                 pack.get(k)[:prefix])
        with self.assertRaises(ValueError):
            bakepack.Pack(str(path), regional=True, max_index=4)
        with self.assertRaises(ValueError):
            overlay.overlay.locate(overlay.base, 99)

        a, length = overlay.items["a"]
        size = path.stat().st_size
        self.assertTrue(overlay.contains(a, length, size, probe=True))
        base = Path(update.view.backing(path))
        base.unlink()
        with self.assertRaises(FileNotFoundError):
            overlay.contains(a, length, size, probe=True)
        base.write_bytes(b"damaged")
        self.assertFalse(overlay.contains(a, length, size, probe=True))
        self.assertTrue(overlay.contains(*overlay.items["b"], size, probe=True))

    def test_bad_ranges(self):
        info = json.loads((self.a / "manifest.json").read_text())
        for n in (-1, 0, 1, update.MAX_RECORD + 1):
            info["plans"]["ranges"]["0"]["length"] = n
            with self.assertRaises(ValueError):
                update._manifest(json.dumps(info).encode())


if __name__ == "__main__":
    unittest.main()
