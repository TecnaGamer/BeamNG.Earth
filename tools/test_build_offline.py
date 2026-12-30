"""Offline texture packaging checks with no compiler or repository access."""
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from tools import build_offline as build


def sha(data):
    return hashlib.sha256(data).hexdigest()


class TextureBundleTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        entry = dict(source="a.webp", format="BC4", role="data", derive="coverage:100")
        data = json.dumps({"textures": {"a.dds": entry, "b.dds": entry}}).encode()
        self.inputs = {"texture_sources/textures.json": data, "texture_sources/a.webp": b"image",
                       "beamng_earth/test.webp": b"game"}
        for name in ("natural_base", "canyon_far_base", "arid_far_base"):
            self.inputs[f"texture_sources/levels/beamng_earth/art/shapes/beamngEarth/cliff/{name}.color.webp"] = b"cliff"
        mock = patch.object(build, "inputs", return_value=self.inputs.items())
        mock.start()
        self.addCleanup(mock.stop)
        self.key = sha(b"texdds-1 texture-compressor-0.2.4 quality\0BC4\0data\0coverage:100\0" + sha(b"image").encode())
        # 4x4 BC4 with three mips, one eight-byte block per mip.
        self.dds = bytearray(148 + 24)
        struct.pack_into("<4s7I", self.dds, 0, b"DDS ", 124, 0xA1007, 4, 4, 8, 1, 3)
        struct.pack_into("<II4s", self.dds, 76, 32, 4, b"DX10")
        struct.pack_into("<I", self.dds, 108, 0x401008)
        struct.pack_into("<5I", self.dds, 128, 80, 3, 0, 1, 0)
        for name in ("a.dds", "b.dds"):
            (self.root / name).write_bytes(self.dds)
        self.record = dict(key=self.key, sha256=sha(self.dds), size=len(self.dds))
        self.stamp = self.root / ".bne_textures.json"
        self.stamp.write_text(json.dumps(dict.fromkeys(["a.dds", "b.dds"], self.record)))

    def test_default_keeps_originals(self):
        self.assertEqual(dict(build.package_inputs(None)), self.inputs)

    def test_shared_output_and_cliff_sources(self):
        bundle = dict(build.package_inputs(self.root))
        info = json.loads(bundle.pop("texture_sources/prebuilt.json"))
        self.assertEqual(info["manifest_sha256"], sha(self.inputs["texture_sources/textures.json"]))
        record = dict(self.record, source_sha256=sha(b"image"))
        self.assertEqual(info["textures"], {"a.dds": record, "b.dds": record})
        self.assertEqual(bundle.pop(f"texture_sources/ready/{self.key}.dds"), self.dds)
        self.assertEqual(bundle, {k: v for k, v in self.inputs.items() if k != "texture_sources/a.webp"})

    def test_changed_source_or_bad_stamp(self):
        self.inputs["texture_sources/a.webp"] = b"changed"
        with self.assertRaisesRegex(ValueError, "stamp mismatch"):
            list(build.package_inputs(self.root))
        self.inputs["texture_sources/a.webp"] = b"image"
        for edit in ({"key": "0" * 64}, {"sha256": "0" * 64}, {"size": 1}):
            self.stamp.write_text(json.dumps({"a.dds": self.record | edit, "b.dds": self.record}))
            with self.subTest(edit=edit), self.assertRaisesRegex(ValueError, "stamp mismatch"):
                list(build.package_inputs(self.root))

    def test_bad_header_and_missing_mip(self):
        for bad in (b"junk" + self.dds[4:], self.dds[:-8]):
            (self.root / "a.dds").write_bytes(bad)
            with self.assertRaisesRegex(ValueError, "DDS"):
                list(build.package_inputs(self.root))

    def test_unclassified_source_rejected(self):
        self.inputs["texture_sources/extra.webp"] = b"unknown use"
        with self.assertRaisesRegex(ValueError, "outside"):
            list(build.package_inputs(self.root))

    def test_extra_output_rejected(self):
        (self.root / "extra.dds").write_bytes(self.dds)
        with self.assertRaisesRegex(ValueError, "manifest outputs"):
            list(build.package_inputs(self.root))


if __name__ == "__main__":
    unittest.main()
