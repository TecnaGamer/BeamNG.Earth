"""Prebuilt forecourts must match the exact road content before any paint is applied."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tools")]
import bakepack
import cippads
import earthd
import geotiles
import prepare_cip_roads
import revisit
import revisitpack
import roadassets


class ForecourtTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(revisitpack.reset)
        self.root = Path(tmp.name)
        self.src, self.out = self.root / "src", self.root / "out"
        self.gx, self.gy = geotiles.tile_of(40.71, -74.0)
        self.tile = geotiles.key(self.gx, self.gy)
        self.frame = geotiles.geobox(self.gx, self.gy).frame
        lat, lon = geotiles.centre(self.gx, self.gy)
        self.ring = [[lat, lat + 0.0001, lat], [lon, lon, lon + 0.0001]]
        self.pads = [["st", [self.ring]]]
        self.path = self.out / bakepack.SUBDIR / cippads.FILE
        self.key = "3" * 40
        self.mesh = f"rg_{self.tile}_bld.cdae"
        self.files = {f"rg_{self.tile}.json": json.dumps(dict(key=self.tile, h="h")).encode(),
                      f"rg_{self.tile}.skin.pkl": b"opaque", self.mesh: b"B" * 65536}
        self.extra = dict(pads=self.pads + [["bus:yard", [self.ring]]], info={"h": "h"})
        self.where = revisit.where(*geotiles.info(self.gx, self.gy), "")
        self.out.mkdir()

    def store(self, key=None, **kwargs):
        self.assertTrue(revisit.store(self.src, "roadsg", key or self.key, dict(self.files), self.extra,
                                      where=self.where, sources={self.mesh: None}, **kwargs))

    def nearby(self, key):
        return cippads.nearby(self.out, self.frame, 0, 0, 512, lambda x, y: key)

    def test_early_paint_requires_the_same_content(self):
        self.store()
        report = prepare_cip_roads.prepare(self.src, self.out, False)
        self.assertEqual(report["forecourts"], 1)
        self.assertFalse((self.out / "revisit").exists())
        self.assertEqual(self.nearby(self.key), self.pads)
        self.assertEqual(self.nearby("4" * 40), [])
        record = bytearray(self.path.read_bytes())
        record[-1] ^= 1
        self.path.write_bytes(record)
        self.assertEqual(self.nearby(self.key), [])

    def test_local_assets_and_skins_stay_local(self):
        self.store()
        skin = {f"rs_@A@_{self.tile}.json": b"{}"}
        self.assertTrue(revisit.store(self.src, "rskin", "4" * 40, skin, {"h": "abc"}))
        report = prepare_cip_roads.prepare(self.src, self.out, True)
        self.assertEqual(report["skins"], 1)
        self.assertEqual(revisit.load(self.out, "rskin", "4" * 40), (skin, {"h": "abc"}))
        blobs, extra = revisit.load(self.out, "roadsg", self.key)
        self.assertEqual((blobs, extra), (self.files, self.extra))
        self.assertIsInstance(blobs[self.mesh], roadassets.Asset)
        self.assertEqual(self.nearby(self.key), self.pads)

    @staticmethod
    def photo():
        from PIL import Image
        import terraincache
        f = io.BytesIO()
        Image.new("RGB", (1024, 1024)).save(f, format="JPEG")
        dds = (b"DDS " + bytes(80) + b"DX10").ljust(terraincache._bc7_bytes(1024), b"\0")
        return {"photo": f.getvalue(), "base.dds": dds, "dds.sha256": hashlib.sha256(dds).digest(),
                "classes.v1": b"\x55" * (1024 * 1024 // 4)}

    def test_finished_photos_stay_local_and_keep_original_classes(self):
        self.store()
        parts = self.photo()
        self.assertTrue(revisit.store(self.src, "basephoto", "7" * 40, parts))
        self.assertTrue(revisit.store(self.src, "basephoto", "4" * 40, parts, until=1e12))
        self.assertTrue(revisit.store(self.src, "basephoto", "5" * 40,
                                      {k: v for k, v in parts.items() if k != "classes.v1"}))
        with self.assertRaisesRegex(ValueError, "local reuse"):
            prepare_cip_roads.prepare(self.src, self.out, False, photos=True)
        report = prepare_cip_roads.prepare(self.src, self.out, True, photos=True)
        self.assertEqual(report["photos"], 1)
        blobs, _ = revisit.load(self.out, "basephoto", "7" * 40)
        self.assertEqual(blobs["classes.v1"], parts["classes.v1"])
        for name in ("photo", "base.dds"):
            self.assertEqual(blobs[name].read(), parts[name])
        self.assertIsNone(revisit.load(self.out, "basephoto", "4" * 40))
        self.assertIsNone(revisit.load(self.out, "basephoto", "5" * 40))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_local_texture_rejects_changed_jpeg(self):
        parts = self.photo()
        parts["photo.sha256"] = hashlib.sha256(parts["photo"]).digest()
        parts["photo"] += b"modified"
        self.assertTrue(revisit.store(self.src, "basephoto", self.key, parts))
        with self.assertRaisesRegex(ValueError, "changed base JPEG"):
            prepare_cip_roads.local_photos(self.src, self.out)
        self.assertFalse(revisit.has(self.out, "basephoto", self.key))

    def test_local_texture_rejects_changed_dds(self):
        parts = self.photo()
        parts["dds.sha256"] = bytes(32)
        self.assertTrue(revisit.store(self.src, "basephoto", self.key, parts))
        with self.assertRaisesRegex(ValueError, "changed base DDS"):
            prepare_cip_roads.local_photos(self.src, self.out)
        self.assertFalse(revisit.has(self.out, "basephoto", self.key))

    def test_reject_incomplete_or_ambiguous_prebuild(self):
        self.store(until=1e12)
        with self.assertRaisesRegex(ValueError, "no complete"):
            prepare_cip_roads.prepare(self.src, self.out, False)
        self.store("5" * 40)
        self.store("6" * 40)
        with self.assertRaisesRegex(ValueError, "mixed"):
            prepare_cip_roads.prepare(self.src, self.out, False)

    def test_bounds_and_kind(self):
        for value in ([["bus:yard", [self.ring]]], self.pads * 2,
                      [["st", [[[50] * 3, [-74] * 3]]]], [["st", [[[float("nan")] * 3, [-74] * 3]]]]):
            with self.assertRaises(ValueError):
                cippads.encode(self.tile, self.key, value)

    def test_stale_anchor_and_gas_toggle(self):
        self.store()
        prepare_cip_roads.prepare(self.src, self.out, False)
        anchor = SimpleNamespace(frame=self.frame, id=1, stale=("old",))
        server = SimpleNamespace(gas_stations=True, geo_tiles=True, surface=Mock(), cache_dir=self.out,
                                 layout=SimpleNamespace(block=1024), geo_content_key=Mock(return_value=self.key),
                                 pads_stale=Mock())
        server.surface.add_fuel_pads.return_value = self.pads
        with patch.object(earthd.staging, "ADAPTIVE", True), patch.object(earthd.plancachemod, "CIP_PLANS", True):
            earthd.Server._prepared_forecourts(server, anchor, 0, 0)
            anchor.stale = ()
            server.gas_stations = False
            earthd.Server._prepared_forecourts(server, anchor, 0, 0)
            server.surface.add_fuel_pads.assert_not_called()
            server.gas_stations = True
            earthd.Server._prepared_forecourts(server, anchor, 0, 0)
            server.surface.add_fuel_pads.assert_called_once_with(self.pads)
            server.pads_stale.assert_called_once_with(server.surface.add_fuel_pads.return_value, preparing=(1, 0, 0))
