"""Bundled index content belongs to the opt-in storefront road-tile key."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import threedmr


class StorefrontDataSignatureTests(unittest.TestCase):
    files = ("storefront_entrances.csv", "mall_exterior_access.csv", "storefront_totems.csv")

    def signature(self, data_dir, enabled):
        flags = {"BNE_STOREFRONTS": str(int(enabled))}
        digest = threedmr._storefront_data_digest(data_dir)
        with patch.dict(os.environ, flags, clear=True), patch.object(threedmr, "_STOREFRONT_DATA_DIGEST", digest):
            # Same signature consumer as the near road-tile cache keys.
            return threedmr.local_signature(None)

    def test_each_shipped_index_change_invalidates_opt_in_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_path = Path(tmp)
            for name in self.files:
                (data_path / name).write_bytes(b"field\noriginal\n")
            before_on = self.signature(data_path, True)
            before_off = self.signature(data_path, False)
            for name in self.files:
                with self.subTest(name=name):
                    path = data_path / name
                    path.write_bytes(b"field\nmodified\n")  # same length; not a file-stat key
                    self.assertNotEqual(self.signature(data_path, True), before_on)
                    self.assertEqual(self.signature(data_path, False), before_off)
                    path.write_bytes(b"field\noriginal\n")

    def test_line_endings_and_empty_versus_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / self.files[0]
            missing = self.signature(root, True)
            path.write_bytes(b"")
            self.assertNotEqual(self.signature(root, True), missing)
            path.write_bytes(b"field\nvalue\n")
            lf = self.signature(root, True)
            path.write_bytes(b"field\r\nvalue\r\n")
            self.assertEqual(self.signature(root, True), lf)

    def test_default_fingerprint_covers_the_checkout_indexes(self):
        data_path = Path(threedmr.__file__).parent / "data"
        for name in self.files:
            self.assertTrue((data_path / name).is_file(), name)
        with patch.dict(os.environ, {"BNE_STOREFRONTS": "1"}, clear=True):
            signature = threedmr.local_signature(None)
            storefront = next(row for row in signature if row[0] == "streamed-storefronts")
            self.assertEqual(storefront[-1], threedmr._storefront_data_digest(data_path))
            import mapdata
            self.assertIn(tuple(sorted(mapdata.STOREFRONT_LAYER_VERSIONS.items())), storefront)

    def test_catalog_digest_ignores_line_endings(self):
        """A Windows checkout may turn the catalog's LF into CRLF; the store ids must not change with it."""
        import storeidentity
        raw = (Path(storeidentity.__file__).resolve().parents[1] / "tools/storefronts/fictional_catalog.json").read_bytes()
        crlf = raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        self.assertNotEqual(raw.replace(b"\r\n", b"\n"), crlf)
        for mapped in (True, False):
            self.assertEqual(storeidentity.catalog_digest(raw, mapped), storeidentity.catalog_digest(crlf, mapped))
        self.assertNotEqual(storeidentity.catalog_digest(raw, True), storeidentity.catalog_digest(raw, False))
        self.assertNotEqual(storeidentity.catalog_digest(raw, True), storeidentity.catalog_digest(raw + b" ", True))
        self.assertEqual(storeidentity.CATALOG_DIGEST, storeidentity.catalog_digest(raw, storeidentity.MAPPED_NAMES))
