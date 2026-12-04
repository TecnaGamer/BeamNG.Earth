"""Offline regressions for tree material acquisition and normal conversion."""
import hashlib
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image
import tree_textures as t


class TextureTest(unittest.TestCase):
    def test_normal_conversion_preserves_red_blue_and_flips_green(self):
        im = Image.new("RGB", (1, 1), (40, 75, 220))
        self.assertEqual(t.dx_normal(im).getpixel((0, 0)), (40, 180, 220))
        self.assertEqual(t.dx_normal(t.dx_normal(im)).tobytes(), im.tobytes())

    def test_bad_download_never_becomes_cached_source(self):
        with patch.object(Path, "mkdir"), patch.object(Path, "exists", side_effect=[True, False]), \
                patch.object(t, "records", return_value=[{"file": "test.png", "size": 10,
                    "url": "unused", "md5": "invalid"}]), patch.object(t, "get", return_value=b"corrupt"), \
                patch.object(Path, "write_bytes") as write:
            with self.assertRaisesRegex(ValueError, "Download checksum mismatch"):
                t.fetch()
            write.assert_not_called()

    def test_corrupt_cached_source_is_rejected(self):
        with patch.object(Path, "read_bytes", return_value=b"bad"):
            with self.assertRaisesRegex(ValueError, "Source checksum mismatch"):
                t.check_raw({"file": "bad.png", "size": 3, "md5": "wrong"})

    def test_matching_checksum_does_not_make_non_image_valid(self):
        data = b"this is not a png"
        with patch.object(Path, "read_bytes", return_value=data):
            with self.assertRaises(OSError):
                t.check_raw({"file": "bad.png", "size": len(data), "md5": hashlib.md5(data).hexdigest()})


if __name__ == "__main__":
    unittest.main()
