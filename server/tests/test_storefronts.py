"""The storefronts' names, paints and marks are our own (storeidentity; PR #1512), and what their files depend on."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "tools"))
import buildings  # noqa: E402
import geodesy  # noqa: E402
import storefront_draw  # noqa: E402
import storefront_paints  # noqa: E402
import storeidentity  # noqa: E402
import streamedstores  # noqa: E402
import threedmr  # noqa: E402
from test_streamedstores import tile  # noqa: E402

ROAD = [np.array([[0., 15.], [256., 15.]])]


def build(folder, name, tenants=(), kind="supermarket"):
    """The storefronts of one mapped building, and the tile's written files' digests."""
    frame = geodesy.EnuFrame(40., -83.)
    md = tile(frame, name, list(tenants), kind)
    session = Path(folder) / "s1"
    session.mkdir(exist_ok=True)

    def flat(lat, lon):
        return np.zeros(np.shape(lat))
    with (patch.dict(os.environ, BNE_STOREFRONTS="1"), patch("threedmr.region_ids", return_value=[]),
          patch("threedmr.update_materials"), patch("buildings.road_lines", return_value=ROAD),
          patch("roads.cells_of_tile", return_value=[None]), patch("streamedstores.pylons", return_value=[])):
        custom = buildings.road_tile_items(frame, 0, 0, md, flat, cache_dir=str(folder))[1]
        buildings.road_tile(frame, 0, 0, md, flat, out_dir=str(session), vfs_dir="/temp/beamngEarth/s1")
    files = sorted(p for p in Path(folder).rglob("*") if p.suffix in (".glb", ".cdae"))
    return custom, {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


# Labels the first version had that are real businesses or marks, or read as the chain they stand for
REAL = ("L&L", "Binders", "Benny's", "Winnie's", "Marcy's", "Mitchell's", "Mariners", "Crown Cinemas", "ARC Theatres", "HAY",
        "Loft's", "Loft", "Keel's", "Keells", "Ember's", "Dippin'", "Pizza Loft", "Apex Hardware", "PFC", "IDRA", "RXS",
        "Rowan's Roadhouse", "Dex's Sporting Goods", "ALLDEEZ", "IFLIP")


class OwnNames(unittest.TestCase):
    def test_no_label_is_a_real_name(self):
        real = {storeidentity.normalized_name(n) for n in storeidentity.SOURCES}
        for identity in storeidentity.SOURCES.values():
            self.assertNotIn(storeidentity.normalized_name(identity.label), real)

    def test_no_label_is_another_business_or_a_letter_off_its_chain(self):
        """The review of #1512: a made-up name was another real business (REAL: found by name, not a full search), or
        its chain's with a letter or two changed (PFC, IDRA, ARC Theatres, Benny's)."""
        import difflib

        def letters(name):
            return "".join(c for c in name.casefold() if c.isalnum())
        real = {letters(n) for n in REAL}
        for name, identity in storeidentity.SOURCES.items():
            label, source = letters(identity.label), letters(name)
            with self.subTest(name, label=identity.label):
                self.assertNotIn(label, real)
                self.assertLess(difflib.SequenceMatcher(None, label, source, autojunk=False).ratio(), 0.8)
                if len(source) <= 4:        # (initials: a letter kept in its place is the chain's look)
                    self.assertLessEqual(sum(a == b for a, b in zip(label, source)), 1)

    def test_a_mapped_name_is_never_lettered(self):
        labels = {i.label for i in storeidentity.SOURCES.values()} | set(storeidentity.GENERIC_LABELS.values()) \
            | set(storeidentity.SHOP_WORDS.values())
        panels = ("shop", "brand", "bank", "atm", "venue", "mall_entrance", "mall_banner", "mall_shop", "mall_brand", "?",
                  *storeidentity.CATEGORY_RULES)
        for name in ("Zaxby's", "Corner Books of Elm Street", "Walmart", "River Bank", ""):
            for panel in panels:
                self.assertIn(storeidentity.identity_for(name, panel).label, labels, (name, panel))

    def test_a_chain_outside_the_catalogue_gets_its_kind(self):
        """Its building's own map name went on the sign when no place record was inside."""
        for name, kind in (("Zaxby's", "fast_food"), ("Hy-Vee", "supermarket"), ("Quantum Shoes", "retail")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                custom, _ = build(tmp, name, kind=kind)
                self.assertTrue(custom)
                for entry in custom:
                    self.assertNotIn(name.split()[0].casefold(), json.dumps(entry["local"]).casefold())

    def test_mall_directory_lists_the_storefronts_labels(self):
        from storefront_build import directory_labels
        self.assertEqual(directory_labels(("Walmart", "Walmart Supercenter", "Zaxby's", "Elm Books")),
                         tuple(sorted((storeidentity.identity_for("Walmart").label, "Bookshop", "Shop"))))


class OwnColours(unittest.TestCase):
    def test_every_paint_keeps_away_from_the_chains_own_colours(self):
        rows = json.loads(storefront_paints.CATALOG.read_text(encoding="utf-8"))["identities"]
        for key, row in rows.items():
            with self.subTest(key):
                self.assertIn(row["paint"], storefront_paints.allowed(storeidentity.PAINTS, row["avoid"]))
                self.assertEqual(row["paint"], storefront_paints.pick(storeidentity.PAINTS, key, row["avoid"]))
                self.assertNotIn("ink", row)
                self.assertNotIn("mark", row)

    def test_one_ink_and_plain_marks(self):
        for identity in storeidentity.SOURCES.values():
            self.assertEqual(identity.ink, storeidentity.INK)
            self.assertIn(identity.mark, storeidentity.MARKS)
        self.assertEqual(len(set(storeidentity.MARKS)), 12)
        for mark in storeidentity.MARKS:
            self.assertRegex(mark, r"\A[.#]{5}(/[.#]{5}){4}\Z")


class Keys(unittest.TestCase):
    def test_the_tile_key_changes_only_with_the_switch_on(self):
        with patch.dict(os.environ, BNE_STOREFRONTS="0"):
            self.assertEqual(threedmr.local_signature(None), ())
        with patch.dict(os.environ, BNE_STOREFRONTS="1"):
            self.assertEqual(threedmr.local_signature(None), (storeidentity.signature(),))
        self.assertIn(storeidentity.CATALOG_DIGEST, storeidentity.signature())

    def test_the_indexes_content_is_in_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seen = [storeidentity.data_digest(root)]
            for name in storeidentity.DATA_FILES:
                for text in (b"", b"a\nb\n", b"a\nc\n"):
                    (root / name).write_bytes(text)
                    seen.append(storeidentity.data_digest(root))
            self.assertEqual(len(set(seen)), len(seen))
            (root / name).write_bytes(b"a\r\nc\r\n")
            self.assertEqual(storeidentity.data_digest(root), seen[-1])
        for name in storeidentity.DATA_FILES:
            self.assertTrue((HERE.parent / "data" / name).is_file())

    def test_a_catalogue_change_is_another_model(self):
        panel = np.array([[0., 0.], [.0001, 0.]])
        with tempfile.TemporaryDirectory() as tmp:
            first = streamedstores.cached_entry(Path(tmp), "Target", panel, None, None)
            with patch.object(streamedstores, "CATALOG_DIGEST", "revised"):
                self.assertNotEqual(first["file"], streamedstores.cached_entry(Path(tmp), "Target", panel, None, None)["file"])
        raw = storeidentity.catalog.replace(b"\r\n", b"\n")
        self.assertEqual(storeidentity.catalog_digest(raw.replace(b"\n", b"\r\n")), storeidentity.CATALOG_DIGEST)

    def test_float_noise_in_the_footprint_is_the_same_store(self):
        footprint = np.array([[-82.9994, 40.0004], [-82.9993, 40.0004], [-82.9993, 40.0005], [-82.9994, 40.0005]])
        with tempfile.TemporaryDirectory() as tmp:
            def ident(coords):
                return streamedstores.cached_entry(Path(tmp), "Target", coords, 90, "")["file"]
            base = ident(footprint)
            for noise in (1e-9, -1e-9, 3e-9, -3e-9):
                self.assertEqual(ident(footprint + noise), base)
            self.assertNotEqual(ident(footprint + 1e-7), base)


class Files(unittest.TestCase):
    def test_two_cold_builds_are_the_same_bytes(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            (custom, first), (_, second) = build(a, "Walmart"), build(b, "Walmart")
            self.assertTrue(custom)
            self.assertTrue(any(name.endswith(".glb") for name in first), first)
            self.assertTrue(any(name.endswith(".cdae") for name in first), first)
            self.assertEqual(first, second)

    def test_lettering_uses_the_shipped_font_and_the_plain_layout(self):
        """Raqm is in Linux Pillow and not in the Windows wheel; the two place glyphs a sub-pixel apart."""
        from PIL import ImageFont
        self.assertTrue(storefront_draw.SIGN_FONT.is_file())
        opened, real = [], ImageFont.truetype

        def spy(*args, **kwargs):
            opened.append(kwargs.get("layout_engine"))
            return real(*args, **kwargs)
        with tempfile.TemporaryDirectory() as tmp, patch.object(ImageFont, "truetype", spy):
            build(tmp, "Kroger")
        self.assertEqual(set(opened), {ImageFont.Layout.BASIC})


if __name__ == "__main__":
    unittest.main()
