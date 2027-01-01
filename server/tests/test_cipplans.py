"""A pre-generated plan may substitute only for its own complete local result."""
import hashlib
import json
import shutil
import os
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "server"))
import bakepack
import build_cip_plans
import build_cip_region
import cipelevation
import dem
import fast
import cipplans
import grading
import plancache
import revisit

KEY = (14, 4000, 6000)


class InstructionsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name) / "source"
        self.dest = Path(temp.name) / "dest"
        self.pack = self.dest / bakepack.SUBDIR / cipplans.FILE
        self.run = self.source / "plans" / "seed"
        self.archive = SimpleNamespace(covers_xy=lambda k: True)
        self.reader = SimpleNamespace(build="one", release="2026", opened=lambda: self.archive)
        self.versions = {"overture": "2026", "dem": "first"}
        self.md = SimpleNamespace(cip=self.reader, versions=lambda: self.versions.copy())
        self.enterContext(patch.object(plancache, "CIP_PLANS", True))
        self.enterContext(patch.object(revisit, "endpoint_session", return_value=False))
        self.enterContext(patch.object(revisit, "namespace", return_value=()))
        self.writer = self.cache(self.source, "seed")
        self.client = self.cache(self.dest, "play")
        self.heights = np.array([-0., 1., np.nextafter(1., 2.)])
        self.xy = np.array([[10., 12.], [11., 12.], [12., 12.]])
        p = grading.Plan(self.xy, self.heights, 3., (True, False), None, 2.5)
        self.plans = [("id", p)]
        self.write(KEY)
        self.assertEqual(self.export()["cells"], 1)

    def cache(self, path, run):
        with patch.dict(os.environ, {plancache.RUN_ENV: run}):
            return plancache.for_grader(str(path), SimpleNamespace(md=self.md), None, None)

    def write(self, key, persist=True):
        self.writer._note_planning(key)
        self.assertTrue(self.writer.store(key, self.plans, [(self.xy, 3.)], [], [],
                                          persist=persist, stage=self.plans))

    def export(self):
        return build_cip_plans.build(self.run, self.dest)

    def mirror(self):
        source = dem.Dem(str(self.source / "dem"))
        source.cdn_release = "0.0.13"
        source.ground_filter = True
        source.hkdtm = source.lidarbc = None
        source.hrdem_near = False
        path = Path(source._mirror_path(KEY)).with_suffix(".f32z")
        path.parent.mkdir(parents=True, exist_ok=True)
        heights = np.arange(dem.TILE**2, dtype=np.float32)
        heights[:3] = [-0., 0., np.nextafter(np.float32(1), np.float32(2))]
        path.write_bytes(fast._ef.f32_pack(heights))
        return source, path, heights

    def test_region_serves_exact_heights_without_creating_a_mirror(self):
        source, path, heights = self.mirror()
        folder = self.source.parent / "region"
        result = build_cip_region.build([self.run], folder, source.cdn_release)
        self.assertEqual(result["coverage"]["missing"], [])
        info = result["elevation"]
        self.assertEqual(info["tiles"], 1)
        pack = folder / bakepack.SUBDIR / info["file"]
        entry, = info["ranges"].values()
        start = entry["offset"]
        raw = pack.read_bytes()
        self.assertEqual(hashlib.sha256(raw[start:start + entry["length"]]).hexdigest(), entry["sha256"])
        source.cache_dir = str(folder / "dem")
        with patch.object(cipelevation, "ENABLED", True), patch.object(source, "_make_tile", side_effect=AssertionError):
            self.assertTrue(source._packed_elevation(KEY, probe=True))
            got = source._load_tile(KEY)
            self.assertEqual(got.tobytes(), heights.tobytes())
            self.assertFalse((folder / "dem").exists())
        with patch.object(revisit, "endpoint_session", return_value=True):
            self.assertIsNone(source._packed_elevation(KEY))
        with patch.object(revisit, "namespace", return_value=("dec", "test")):
            self.assertIsNone(source._packed_elevation(KEY))
        for attr, value in (("ground_filter", False), ("cdn_release", "0.0.14"), ("cdn_release", None),
                            ("hrdem_near", True)):
            with patch.object(source, attr, value):
                self.assertIsNone(source._packed_elevation(KEY))
        with patch.object(dem, "MIRROR_MAX_AGE_S", -1):
            self.assertIsNone(source._packed_elevation(KEY))
        pack.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        self.assertIsNone(source._packed_elevation(KEY))
        pack.write_bytes(raw[:start])
        self.assertIsNone(source._packed_elevation(KEY))

    def test_region_rejects_stale_and_bad_tiles_and_uncovered_area(self):
        source, path, _ = self.mirror()
        folder = self.source.parent / "region"
        def export(**kw):
            with self.assertRaises(ValueError):
                build_cip_region.build([self.run], folder, source.cdn_release, **kw)
            self.assertFalse(folder.exists())
        export(bbox=(0., 0., 0.001, 0.001), require_complete=True)
        os.utime(path, (1., 1.))
        export()
        path.write_bytes(fast._ef.f32_pack(np.zeros(100, np.float32)))
        export()
        path.write_bytes(b"x" * (cipelevation.MAX_TILE + 1))
        export()

    def test_read_only_pack_restores_writable_plans_no_extra_files(self):
        snapshot = self.pack.read_bytes()
        self.assertTrue(self.client.has(KEY))
        got, mine = self.client.claim(KEY)
        self.assertFalse(mine)
        self.assertEqual(self.client.stats["cip"], 1)
        self.assertTrue(self.client.known_complete(KEY))
        self.assertFalse(self.client.is_short(KEY))
        plans, keeps, _, _, _, stage = got
        for rows in [plans, stage]:
            self.assertEqual(rows[0][1].z.tobytes(), self.heights.tobytes())
            rows[0][1].z[0] = 42.
        np.testing.assert_array_equal(keeps[0][0], self.xy)
        self.assertEqual(self.client.load(KEY)[0][0][1].z.tobytes(), self.heights.tobytes())
        self.assertEqual(snapshot, self.pack.read_bytes())
        self.assertEqual([p for p in self.dest.rglob("*") if p.is_file()], [self.pack])

    def test_inputs_and_opt_out(self):
        for obj, attr, value in [(self.reader, "build", "next"), (self.reader, "release", "next"),
                                 (self.reader, "opened", lambda: None), (self.archive, "covers_xy", lambda k: False),
                                 (self.client, "_cip", None), (plancache, "PLANS_FORMAT", -1)]:
            with self.subTest(attr=attr), patch.object(obj, attr, value):
                self.assertIsNone(self.client.load(KEY))
                self.assertFalse(self.client.has(KEY))
        for target in ("revisit.endpoint_session", "roadz.hk_cell", "roadz.tlm_tags", "roadsurf.cell_tags"):
            with self.subTest(target=target), patch(target, return_value=True):
                self.assertIsNone(self.client.load(KEY))
        self.versions["dem"] = "new"
        self.assertIsNone(self.client.load(KEY))
        self.assertFalse(self.client.has(KEY))
        self.versions["dem"] = "first"
        self.assertIsNotNone(self.client.load(KEY))
        with patch.object(plancache, "CIP_PLANS", False):
            self.assertIsNone(self.cache(self.dest, "off").load(KEY))

    def test_corruption_and_bad_index_fall_back(self):
        data = self.pack.read_bytes()
        for broken in (data[:-1], data[:-1] + bytes([data[-1] ^ 1]), b"", bakepack.MAGIC,
                       bakepack.MAGIC + struct.pack("<Q", 2**63)):
            self.pack.write_bytes(broken)
            self.assertIsNone(self.client.load(KEY))
        self.pack.write_bytes(data)
        self.assertIsNotNone(self.client.load(KEY))

    def test_short_or_tampered_plan_cannot_replace_pack(self):
        previous = self.pack.read_bytes()
        src = Path(self.writer._path(KEY))
        src.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.export()
        self.write(KEY, False)
        with self.assertRaises(ValueError):
            self.export()
        self.assertEqual(previous, self.pack.read_bytes())

    def test_short_run_file_keeps_precedence_and_stays_short(self):
        self.client.store(KEY, [], [], [], [], persist=False)
        self.assertFalse(self.client.load(KEY)[0])
        self.assertTrue(self.client.is_short(KEY))
        self.client.fresh = True
        self.assertIsNone(self.client.load(KEY))

    def test_multiple_runs_are_order_independent_and_each_range_decodes(self):
        other = self.run.with_name("other")
        shutil.copytree(self.run, other)
        second = (14, KEY[1] + 1, KEY[2])
        self.write(second)
        first = build_cip_plans.build(self.run, self.dest, include=[other], ranges=True)
        packed = self.pack.read_bytes()
        self.assertEqual(first["sha256"], hashlib.sha256(packed).hexdigest())
        self.assertEqual((first["cells"], first["duplicates"]), (2, 1))
        at = first["index_bytes"]
        for identity, item in sorted(first["ranges"].items(), key=lambda kv: kv[1]["offset"]):
            self.assertEqual(at, item["offset"])
            record = packed[at:at + item["length"]]
            self.assertEqual(record[:32], cipplans.digest(identity, record[32:]))
            key = tuple(map(int, item["cell"].split("_")))
            self.assertIn(key, (KEY, second))
            self.assertTrue(cipplans.decode(key, record[32:]))
            at += len(record)
        self.assertEqual(at, len(packed))
        build_cip_plans.build(other, self.dest, include=[self.run])
        self.assertEqual(self.pack.read_bytes(), packed)

    def test_conflicting_runs_do_not_publish(self):
        other = self.run.with_name("other")
        shutil.copytree(self.run, other)
        packed = self.pack.read_bytes()
        self.heights[0] = 10.
        self.write(KEY)
        with self.assertRaisesRegex(ValueError, "conflicting plans"):
            build_cip_plans.build(self.run, self.dest, include=[other])
        self.assertEqual(self.pack.read_bytes(), packed)

    def test_ineligible_marker_not_exported(self):
        with patch.object(revisit, "endpoint_session", return_value=True):
            self.write(KEY)
        marker = Path(self.writer._path(KEY) + ".complete")
        self.assertNotIn("cip_plan", json.loads(marker.read_bytes()))
        with self.assertRaises(ValueError):
            self.export()
