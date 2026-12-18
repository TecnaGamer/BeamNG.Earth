"""The player-run model preparer and the server must agree about installed signs."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tools")]
import netfetch
import plmapillary
import plsignart
import plsigns


class PreparedSigns(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.user = Path(tmp.name)
        self.root = plsignart.folder(self.user)
        self.root.mkdir(parents=True)
        self.registry = self.root / "ready.json"
        self.materials = self.root / "extra.materials.json"
        self.originals = self.user / "originals"
        self.originals.mkdir()
        self.inventory = json.loads((plsigns.DATA / "commons.json").read_bytes())
        self.base = tuple(json.loads((plsigns.DATA / "catalog.json").read_bytes()))
        profile = mock.patch.dict(os.environ, BNGE_USER_DIR=tmp.name)
        profile.start()
        self.addCleanup(profile.stop)
        self.addCleanup(plsigns.supported_codes.cache_clear)
        offline = mock.patch.object(plsignart, "download", side_effect=AssertionError("unexpected download"))
        self.download = offline.start()
        self.addCleanup(offline.stop)

    def supported(self):
        plsigns.supported_codes.cache_clear()
        return plsigns.supported_codes()

    def test_all_artwork_has_pinned_provenance_and_distinct_model_paths(self):
        from build_pl_signs import PANEL_MM, plate_mm
        self.assertEqual(len(self.inventory), 364)
        self.assertFalse(PANEL_MM.keys() - self.inventory.keys())
        self.assertEqual(len({plsigns.group(code) for code in self.inventory}), len(self.inventory))
        for code, entry in self.inventory.items():
            with self.subTest(code=code):
                self.assertRegex(entry["sha1"], r"^[0-9a-f]{40}$")
                self.assertTrue(entry["file"].startswith("https://commons.wikimedia.org/wiki/File:"))
                self.assertTrue(entry["url"].startswith("https://upload.wikimedia.org/wikipedia/commons/"))
                self.assertIn(entry["license"], plsignart.LICENSES)
                if entry["license"].startswith("CC BY"):
                    self.assertTrue(entry["credit"].strip())
                # Preparing from the corresponding local SVG needs no online lookup.
                self.assertIs(plsignart.provenance(code, entry), entry)
                self.assertGreater(min(plate_mm(code, 1.)), 0.)
        self.download.assert_not_called()

    def prepare(self, online=False):
        output = io.StringIO()
        with redirect_stdout(output):
            plsignart.prepare(self.user, None if online else self.originals)
        return output.getvalue()

    def test_bad_registry_never_enables_models_or_keeps_stale_materials(self):
        self.assertEqual(self.supported(), self.base)
        for raw in (b"{", b"[]", b"null", b"123", b'{"C-1":null}', b"{}" + b" " * plsignart.MAX_REGISTRY_BYTES):
            with self.subTest(size=len(raw)):
                self.registry.write_bytes(raw)
                self.materials.write_bytes(b'{"stale":{}}')
                self.assertEqual(self.supported(), self.base)
                self.assertEqual(self.registry.read_bytes(), raw)  # Server startup is read-only.
                self.assertIn(f"{len(self.base)}/364", self.prepare())
                self.assertEqual(json.loads(self.materials.read_bytes()), {})
                self.assertEqual(json.loads(self.registry.read_bytes()), {})

    def test_partial_download_and_pause_only_count_verified_models(self):
        records = {"unknown": {}, "C-7": None}
        for code in ("C-1", "C-3", "C-5", "C-10", "C-18", "C-19", "C-9"):
            group = plsigns.group(code)
            records[code] = dict(self.inventory[code], group=group)
            if code != "C-5":
                (self.root / (group + "_plate.dae")).touch()
            if code != "C-10":
                (self.root / (group + "_face_256.dds")).touch()
        records["C-1"]["group"] = "pl_c_3"
        records["C-3"]["sha1"] = "old"
        self.registry.write_text(json.dumps(records))
        keep = ("C-18", "C-19")
        self.assertEqual(self.supported(), self.base + keep)
        self.download.side_effect = netfetch.FetchError("busy", status=429, retry_after=600, fault=False)
        missing = sorted(self.inventory.keys() - set(self.base) - set(keep))
        for _ in range(2):
            report = self.prepare(online=True)
            self.assertIn(f"{len(self.base) + len(keep)}/364", report)
            self.assertIn("Brakujace warianty: " + ", ".join(missing), report)
            self.assertEqual(json.loads(self.registry.read_bytes()), {c: records[c] for c in keep})
            self.assertEqual(set(json.loads(self.materials.read_bytes())), {plsigns.group(c) for c in keep})
            self.assertEqual(self.supported(), self.base + keep)
        self.download.assert_called_once()

    def test_legacy_face_only_converted_by_preparer(self):
        from PIL import Image
        records = {}
        for code in ("C-18", "C-19"):
            records[code] = dict(self.inventory[code], group=plsigns.group(code))
            (self.root / (plsigns.group(code) + "_plate.dae")).touch()
        self.registry.write_text(json.dumps(records))
        Image.new("RGB", (256, 256)).save(self.root / "pl_c_18_face_256.png")
        (self.root / "pl_c_19_face_256.png").write_bytes(b"bad")
        self.assertEqual(self.supported(), self.base)
        self.prepare()
        self.assertEqual(self.supported(), self.base + ("C-18",))
        self.assertTrue((self.root / "pl_c_18_face_256.dds").is_file())

    def test_metadata_limit_allows_other_verified_local_originals(self):
        data = self.user / "data"
        data.mkdir()
        inventory = {c: self.inventory[c] for c in ("C-9", "D-1")}
        del inventory["C-9"]["license"]
        (data / "catalog.json").write_text("[]")
        (data / "commons.json").write_text(json.dumps(inventory))
        (data / "mapillary.json").write_text("[]")
        for code in inventory:
            filename = code + ".svg"
            (self.originals / filename).write_bytes((ROOT / "tools/sign_art/pl" / filename).read_bytes())
        self.download.side_effect = netfetch.FetchError("busy", status=429, retry_after=600, fault=False)
        with mock.patch.object(plmapillary, "DATA", data), mock.patch.object(plsigns, "DATA", data), \
                mock.patch.object(plmapillary, "classes", return_value={}):
            for _ in range(2):
                self.assertIn("Brakujace warianty: C-9", self.prepare())
                self.assertEqual(self.supported(), ("D-1",))
        self.download.assert_called_once()

    def test_resume_from_verified_original_keeps_attribution_and_reaches_full_count(self):
        # Treat one bundled original as an extra so this exercises the real renderer offline.
        data = self.user / "data"
        data.mkdir()
        (data / "catalog.json").write_text(json.dumps([c for c in self.base if c != "C-9"]))
        (data / "commons.json").write_text(json.dumps({c: self.inventory[c] for c in self.base}))
        (data / "mapillary.json").write_text("[]")
        original = (ROOT / "tools/sign_art/pl/C-9.svg").read_bytes()
        (self.originals / "C-9.svg").write_bytes(original)
        with mock.patch.object(plmapillary, "DATA", data), mock.patch.object(plsigns, "DATA", data), \
                mock.patch.object(plmapillary, "classes", return_value={}):
            with mock.patch("build_pl_signs.make_model"):
                self.assertIn("Brakujace warianty: C-9", self.prepare())
            self.assertNotIn("C-9", self.supported())
            self.assertIn(f"{len(self.base)}/{len(self.base)}", self.prepare())
            credit = json.loads(self.registry.read_bytes())["C-9"]
            self.assertEqual(credit["credit"], self.inventory["C-9"]["credit"])
            self.assertEqual(credit["license_url"], "https://creativecommons.org/licenses/by-sa/2.5/")
            self.assertEqual((self.root / "C-9.svg").read_bytes(), original)
            self.assertIn("C-9", self.supported())
            self.assertNotIn("Brakujace warianty", self.prepare(online=True))

    def test_metric_svg_keeps_its_aspect_ratio(self):
        import xml.etree.ElementTree as ET
        from build_pl_signs import make_model
        # The D-51 family uses physical units for both dimensions.
        original = (b'<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="125mm" viewBox="0 0 100 125">'
                    b'<rect width="100" height="125" fill="blue"/></svg>')
        (self.originals / "D-51.svg").write_bytes(original)
        name = make_model("D-51", {"sha256": hashlib.sha256(original).hexdigest()}, self.originals, self.root)
        self.assertTrue((self.root / (name + "_face_256.dds")).is_file())
        tree = ET.parse(self.root / (name + "_plate.dae"))
        coords = iter(map(float, tree.find(".//{*}float_array").text.split()))
        x, z = zip(*[(x, z) for x, y, z in zip(coords, coords, coords) if y < -0.04])
        self.assertAlmostEqual((max(z) - min(z)) / (max(x) - min(x)), 1.25, delta=0.01)
        self.assertAlmostEqual(max(x) - min(x), .6, places=5)
        self.assertAlmostEqual(max(z) - min(z), .75, places=5)

    def test_distant_crossbuck_does_not_bridge_the_gap_between_arms(self):
        import xml.etree.ElementTree as ET
        import numpy as np
        from build_pl_signs import make_model
        original = (b'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100">'
                    b'<path stroke="red" stroke-width="14" d="M5 8L155 92M5 92L155 8"/></svg>')
        (self.originals / "G-3.svg").write_bytes(original)
        name = make_model("G-3", {"sha256": hashlib.sha256(original).hexdigest()}, self.originals, self.root)
        close, far, _ = ET.parse(self.root / (name + "_plate.dae")).findall(".//{*}geometry")
        def front(geometry):
            pos = np.fromstring(geometry.find(".//{*}float_array").text, sep=" ").reshape(-1, 3)
            face = geometry.find(f".//{{*}}triangles[@material='{name}-mat']")
            return pos[np.fromstring(face.find("{*}p").text, sep=" ", dtype=int)].reshape(-1, 3, 3)
        near, distant = front(close), front(far)
        self.assertLess(len(distant), len(near) // 2)
        np.testing.assert_array_equal(distant.min((0, 1)), near.min((0, 1)))
        np.testing.assert_array_equal(distant.max((0, 1)), near.max((0, 1)))
        tips = distant[distant[:, :, 2].min(1) > distant[:, :, 2].max() - .1]
        self.assertTrue(len(tips))
        self.assertTrue(np.all(np.abs(tips[:, :, 0]) > .2))
        self.assertTrue(np.all(np.ptp(tips[:, :, 0], axis=1) < .5))

    def test_preparer_upgrades_previous_plates_from_retained_svg_offline(self):
        from build_pl_signs import PLATE_REVISION
        data = self.user / "data"
        data.mkdir()
        code = "B-33-50"
        source = self.inventory[code]
        (data / "catalog.json").write_text("[]")
        (data / "commons.json").write_text(json.dumps({code: source}))
        (data / "mapillary.json").write_text("[]")
        (self.root / (code + ".svg")).write_bytes((ROOT / "tools/sign_art/pl" / (code + ".svg")).read_bytes())
        name = plsigns.group(code)
        plate = self.root / (name + "_plate.dae")
        face = self.root / (name + "_face_256.dds")
        plate.write_bytes(b"old mesh")
        face.write_bytes(b"old texture")
        self.registry.write_text(json.dumps({code: dict(source, group=name)}))
        with mock.patch.object(plmapillary, "DATA", data), mock.patch.object(plmapillary, "classes", return_value={}):
            self.assertIn("1/1", self.prepare(online=True))
            self.assertNotEqual(plate.read_bytes(), b"old mesh")
            self.assertEqual(json.loads(self.registry.read_bytes())[code]["plate_revision"], PLATE_REVISION)
            self.assertEqual(int.from_bytes(face.read_bytes()[28:32], "little"), 9)
            with mock.patch("build_pl_signs.make_model", side_effect=AssertionError("already current")):
                self.prepare(online=True)
        self.download.assert_not_called()
