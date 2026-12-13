"""The Linux/Windows storefront parity digest: exact except for a sign image's compression."""
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "tools"))
import check_storefront_parity as parity  # noqa: E402
import test_storefront_export_bytes as export  # noqa: E402


def parts(glb):
    json_length, = struct.unpack_from("<I", glb, 12)
    doc = json.loads(glb[20:20 + json_length])
    bin_at = 20 + json_length
    bin_length, = struct.unpack_from("<I", glb, bin_at)
    return doc, glb[bin_at + 8:bin_at + 8 + bin_length]


def build(doc, binary):
    text = json.dumps(doc, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    binary += b"\0" * (-len(binary) % 4)
    return (struct.pack("<4sII", b"glTF", 2, 28 + len(text) + len(binary)) + struct.pack("<I4s", len(text), b"JSON")
            + text + struct.pack("<I4s", len(binary), b"BIN\0") + binary)


def rebuild(glb, change_image=None, change_view=None):
    """The GLB with its views laid out again (padded to 4), an image view and/or another view's bytes replaced."""
    doc, binary = parts(glb)
    images = {image["bufferView"] for image in doc["images"]}
    out = bytearray()
    for number, view in enumerate(doc["bufferViews"]):
        start = view.get("byteOffset", 0)
        data = binary[start:start + view["byteLength"]]
        if number in images and change_image:
            data = change_image(data)
        if number not in images and change_view and change_view[0] == number:
            data = change_view[1](data)
        while len(out) % 4:
            out.append(0)
        view["byteOffset"], view["byteLength"] = len(out), len(data)
        out += data
    for buffer in doc["buffers"]:
        buffer["byteLength"] = len(out) + (-len(out) % 4)
    return build(doc, bytes(out))


def repack(png, **options):
    with Image.open(io.BytesIO(png)) as picture:
        out = io.BytesIO()
        picture.save(out, "PNG", **options)
    return out.getvalue()


def flip_pixel(png):
    with Image.open(io.BytesIO(png)) as picture:
        picture = picture.convert("RGB")
        r, g, b = picture.getpixel((10, 10))
        picture.putpixel((10, 10), ((r + 1) % 256, g, b))
        out = io.BytesIO()
        picture.save(out, "PNG")
    return out.getvalue()


class ParityDigestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            export.digest_fixture(Path(tmp))
            cls.glb = next(Path(tmp).rglob("*.glb")).read_bytes()
        cls.doc, cls.binary = parts(cls.glb)
        cls.image_view = cls.doc["images"][0]["bufferView"]
        cls.digest = parity.glb_parity_digest(cls.glb)

    def test_relaying_the_same_glb_out_keeps_the_digest(self):
        self.assertEqual(parity.glb_parity_digest(rebuild(self.glb)), self.digest)

    def test_a_different_png_compression_of_the_same_pixels_is_the_same_glb(self):
        for options in ({"compress_level": 1}, {"compress_level": 9, "optimize": True}, {"compress_level": 0}):
            with self.subTest(**options):
                other = rebuild(self.glb, change_image=lambda png: repack(png, **options))
                self.assertNotEqual(other, self.glb)                      # the bytes do differ ...
                self.assertEqual(len(other) % 4, 0)
                self.assertEqual(parity.glb_parity_digest(other), self.digest)   # ... the parity digest does not

    def test_changed_pixels_are_a_different_glb(self):
        self.assertNotEqual(parity.glb_parity_digest(rebuild(self.glb, change_image=flip_pixel)), self.digest)

    def test_changed_geometry_is_a_different_glb(self):
        number = next(n for n in range(len(self.doc["bufferViews"])) if n != self.image_view)

        def nudge(data):
            return bytes([data[0] ^ 1]) + data[1:]

        self.assertNotEqual(parity.glb_parity_digest(rebuild(self.glb, change_view=(number, nudge))), self.digest)

    def test_changed_json_is_a_different_glb(self):
        doc, binary = parts(self.glb)
        doc["materials"][0]["pbrMetallicRoughness"]["baseColorFactor"][0] += .01
        self.assertNotEqual(parity.glb_parity_digest(build(doc, binary)), self.digest)

    def test_a_reordered_or_resized_non_image_view_is_a_different_glb(self):
        doc, binary = parts(self.glb)
        number = next(n for n in range(len(doc["bufferViews"])) if n != self.image_view)
        doc["bufferViews"][number]["byteLength"] -= 4
        self.assertNotEqual(parity.glb_parity_digest(build(doc, binary)), self.digest)

    def test_stray_bytes_between_views_are_a_different_glb(self):
        doc, binary = parts(self.glb)
        covered = set()
        for view in doc["bufferViews"]:
            covered.update(range(view.get("byteOffset", 0), view.get("byteOffset", 0) + view["byteLength"]))
        gaps = [i for i in range(len(binary)) if i not in covered]
        if not gaps:                              # the fixture packs its views without gaps: make one
            number = next(n for n in range(len(doc["bufferViews"])) if n != self.image_view)
            view = doc["bufferViews"][number]
            view["byteLength"] -= 1
            gaps = [view["byteOffset"] + view["byteLength"]]
            self.assertNotEqual(parity.glb_parity_digest(build(doc, binary)), self.digest)
            return
        patched = bytearray(binary)
        patched[gaps[0]] = 0x7F
        self.assertNotEqual(parity.glb_parity_digest(build(doc, bytes(patched))), self.digest)

    def test_not_a_storefront_glb_is_refused(self):
        with self.assertRaises(ValueError):
            parity.glb_parity_digest(b"not a glb at all" * 4)
        with self.assertRaises(ValueError):
            parity.glb_parity_digest(self.glb[:-4])

    def test_fixture_manifest_uses_the_parity_digest_for_the_glb_only(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            raw, manifest = export.digest_fixture(Path(first)), export.digest_fixture(Path(second), parity=True)
        glb = next(key for key in raw if key.endswith(".glb"))
        cdae = next(key for key in raw if key.endswith(".cdae"))
        self.assertNotEqual(raw[glb], manifest[glb])
        self.assertEqual(manifest[glb], self.digest)
        self.assertEqual(raw[cdae], manifest[cdae])


class ParityCheckTest(unittest.TestCase):
    script = HERE.parents[1] / "tools" / "check_storefront_parity.py"

    def run_check(self, linux, windows):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, manifest in (("linux.json", linux), ("windows.json", windows)):
                path = Path(tmp) / name
                path.write_text(json.dumps(manifest))
                paths.append(str(path))
            return subprocess.run([sys.executable, "-I", str(self.script), *paths], capture_output=True, text=True)

    def manifest(self, glb="a" * 64, cdae="b" * 64):
        return {"s1/threedmr_auto_store_x.cdae": cdae, "threedmr_cache/storefronts/store_x.glb": glb}

    def test_equal_manifests_pass(self):
        result = self.run_check(self.manifest(), self.manifest())
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_different_glb_or_cdae_digest_fails(self):
        for other in (self.manifest(glb="c" * 64), self.manifest(cdae="c" * 64)):
            with self.subTest(other=other):
                result = self.run_check(self.manifest(), other)
                self.assertEqual(result.returncode, 1)
                self.assertIn("parity failed", result.stderr)

    def test_a_missing_file_fails(self):
        other = self.manifest()
        other["threedmr_cache/storefronts/store_y.glb"] = "d" * 64
        self.assertEqual(self.run_check(self.manifest(), other).returncode, 1)

    def test_the_check_itself_needs_no_pillow(self):
        source = self.script.read_text(encoding="utf8")
        top = source.split("def glb_parity_digest")[0]
        self.assertNotIn("PIL", top)


if __name__ == "__main__":
    unittest.main()
