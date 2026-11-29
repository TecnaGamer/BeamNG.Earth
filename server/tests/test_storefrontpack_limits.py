"""Small valid assets exercise the limits without allocating large models."""
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from test_threedmr import _textured_glb
import storefrontpack as packs
import threedmr


def _sample(two_materials=False, two_instances=False):
    parts = [((-5, 0, -5), (5, 2, 5), "PNG", (20, 40, 80))]
    if two_materials:
        parts.append(((-2, 2, -2), (2, 4, 2), "PNG", (80, 40, 20)))
    doc, payload = threedmr._parse_glb(_textured_glb(parts))
    if two_instances:
        doc["nodes"].append({"mesh": 0, "translation": [0, 0, 15]})
        doc["scenes"][0]["nodes"].append(1)
    data = json.dumps(doc).encode()
    data += b" " * (-len(data) % 4)
    return (struct.pack("<4sII", b"glTF", 2, 28 + len(data) + len(payload))
            + struct.pack("<I4s", len(data), b"JSON") + data
            + struct.pack("<I4s", len(payload), b"BIN\0") + payload)


class PackLimitsTest(unittest.TestCase):
    def test_compact_ordinary_instances_are_counted_separately(self):
        data = _sample(two_instances=True)
        packs.validate_glb(data)
        for setting, cap in (("_MAX_NODE_VISITS", 1), ("_MAX_PRIMITIVES", 1),
                             ("_MAX_VERTICES", 15), ("_MAX_TRIANGLES", 23)):
            with self.subTest(setting=setting), patch.object(packs, setting, cap):
                with self.assertRaises(ValueError):
                    packs.validate_glb(data)

    def test_total_decoded_texture_budget(self):
        data = _sample(two_materials=True)
        packs.validate_glb(data)
        with patch.object(packs, "_MAX_TEXTURE_PIXELS", 127):
            with self.assertRaisesRegex(ValueError, "texture budget"):
                packs.validate_glb(data)

    def test_import_worker_validates_a_normal_staged_asset(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            (stage/"sample.glb").write_bytes(_sample())
            packs._validate_staged(stage, ["sample.glb"])

    def test_live_decoder_applies_budget_before_expansion(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"threedmr_cache/pack_test/sample.glb"
            path.parent.mkdir(parents=True)
            path.write_bytes(_sample())
            row = {"file": "pack_test/sample.glb"}
            with patch.object(packs, "_MAX_VERTICES", 7), patch.object(threedmr, "gltf_mesh") as decode:
                with self.assertRaises(threedmr.UnsupportedModelError):
                    threedmr.load_local_model(tmp, row)
                decode.assert_not_called()

    def test_sign_dimensions_checked_before_resampling(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"small.png"
            Image.new("RGB", (9, 8)).save(path)
            with patch.object(packs, "_MAX_TEXTURE_DIMENSION", 8):
                with self.assertRaises(ValueError):
                    packs._sign(path)