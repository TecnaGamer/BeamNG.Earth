"""Same-drive publication, cross-session restore and failure cases for the adaptive writer."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import blockworker
import revisit
import revisitpack
import roadassets
import staging
import terraincache


class AssetsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.addCleanup(revisitpack.reset)
        self.enterContext(patch.object(staging, "REUSE", True))
        self.enterContext(patch.object(staging, "ADAPTIVE", True))
        self.enterContext(patch.object(revisit, "ON", True))
        self.cache = str(self.root / "cache")
        self.out = self.root / "user/current/temp/beamngEarth/s1"
        self.out.mkdir(parents=True)
        self.mesh = "rg_g17_12_13_bld.cdae"
        self.data = b"abcd" * 10000
        self.key = "3d" * 20

    def store(self, kind="roadsg", file=False):
        src = None
        if file:
            src = self.root / "private"
            src.write_bytes(self.data)
        blobs = {self.mesh: self.data, "manifest.json": b"{}"}
        self.assertTrue(revisit.store(self.cache, kind, self.key, blobs, {"n": 3}, sources={self.mesh: src}))
        return blobs[self.mesh]

    def test_one_copy_during_build_and_after_restart(self):
        mesh = self.store()
        self.assertIsInstance(mesh, roadassets.Asset)
        first = self.out / self.mesh
        blockworker._publish_road_file(str(first), mesh)
        self.assertTrue(first.samefile(mesh.path))
        raw = revisitpack.store_for(self.cache).get("roadsg", self.key)
        self.assertNotIn(self.data, raw)
        revisitpack.reset()
        blobs, extra = revisit.load(self.cache, "roadsg", self.key)
        self.assertEqual(blobs, {self.mesh: self.data, "manifest.json": b"{}"})
        self.assertEqual(extra, {"n": 3})
        second = self.out / "second.cdae"
        blockworker._publish_road_file(str(second), blobs[self.mesh])
        self.assertTrue(second.samefile(first))
        blockworker._publish_road_file(str(second), self.data[::-1])
        self.assertEqual(first.read_bytes(), self.data)
        self.assertFalse(second.samefile(first))
        self.assertEqual(revisit.load(self.cache, "roadsg", self.key)[0][self.mesh], self.data)

    def test_private_skin_and_immutable_publication(self):
        mesh = self.store("rskin", True)
        private = self.root / "private"
        self.assertTrue(private.samefile(mesh.path))
        name = "rs_4_g17_1_2_walk.cdae"
        private.rename(self.root / name)
        roadassets.seed_skin(str(self.root), str(self.out), name)
        target, _ = staging._native.skin_blob(str(self.out), name, self.data, staging.replace)
        self.assertTrue((self.out / target).samefile(mesh.path))
        self.assertEqual((self.out / target).read_bytes(), self.data)

    def test_replaced_after_lookup_cannot_leak_into_a_slot(self):
        mesh = self.store()
        blob = revisit.load(self.cache, "roadsg", self.key)[0][self.mesh]
        Path(mesh.path).write_bytes(self.data[::-1])
        self.assertIsNone(revisit.load(self.cache, "roadsg", self.key))
        dest = self.out / self.mesh
        blockworker._publish_road_file(str(dest), blob)
        self.assertEqual(dest.read_bytes(), self.data)
        Path(mesh.path).unlink()
        self.assertIsNone(revisit.load(self.cache, "roadsg", self.key))

    def test_no_links_and_switch_off_fall_back(self):
        mesh = self.store()
        for i, cm in enumerate((patch.object(os, "link", side_effect=OSError("cross device")),
                                patch.object(staging, "ADAPTIVE", False))):
            with cm:
                dest = self.out / f"out{i}"
                blob = revisit.load(self.cache, "roadsg", self.key)[0][self.mesh]
                blockworker._publish_road_file(str(dest), blob)
                self.assertEqual(dest.read_bytes(), self.data)
                self.assertFalse(dest.samefile(mesh.path))

    def test_bad_names_and_tiny_blobs_stay_inside(self):
        blobs = {"../x.cdae": self.data, "x.pkl": self.data, self.mesh: b"small"}
        self.assertFalse(roadassets.keep("unused.zip", blobs, dict.fromkeys(blobs)))
        for name in ("../x.cdae", "sub/x.dds", "x.pkl", "C:x.cdae", "sub\\x.dds"):
            self.assertFalse(roadassets.eligible(name))
        self.assertTrue(roadassets.eligible("rs_@A@_g17_0_0_walk.cdae"))

    @patch.object(terraincache, "NO_PACK", False)
    def test_texture_requires_exact_pixels_alpha_and_fade_and_present_bytes(self):
        user = str(self.root / "user/current")
        rgb = np.full((512, 512, 3), 81, np.uint8)
        tex = b"x" * terraincache._bc7_bytes(512)
        def write(i, ao=251, fade=None):
            return Path(terraincache.base_entry(user, f"/{i}.jpg", "/ao", rgb, ao, fade))
        with patch.object(terraincache.bc7, "dds", return_value=tex) as encoder:
            a = write(0)
            self.assertTrue(write(1).samefile(a))
            self.assertEqual(encoder.call_count, 1)
            write(2, 252)
            rgb[0, 0, 0] += 1
            write(3)
            write(4, fade=(rgb, 1.0))
            write(5, fade=(rgb, 2.0))
            self.assertEqual(encoder.call_count, 5)
            a.write_bytes(b"z" * len(tex))
            rgb[0, 0, 0] -= 1
            fixed = write(6)
            self.assertEqual(fixed.read_bytes(), tex)
            self.assertFalse(a.samefile(fixed))
            self.assertEqual(encoder.call_count, 6)
            with patch.object(os, "link", side_effect=OSError("no links")):
                self.assertEqual(write(7).read_bytes(), tex)
            self.assertEqual(encoder.call_count, 7)
