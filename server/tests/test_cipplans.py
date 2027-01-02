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
import mapcells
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

    def fact_file(self, kind, key, data):
        folder = self.run / "cip-facts"
        folder.mkdir(exist_ok=True)
        p = folder / f"14_4000_6000.{kind}.{key}.{hashlib.sha256(data).hexdigest()}.bin"
        p.write_bytes(data)
        return p

    def test_facts_use_cell_build_and_original_key_and_reject_damage(self):
        import cipfacts
        import roads
        src, _, _ = self.mirror()
        folder = self.source.parent / "region"
        f = SimpleNamespace(_bnge_cell=("14/4000/6000", "roads", "{}"),
                            _bnge_cip_stamp="cip one 14/4000/6000")
        with patch.object(revisit, "CACHE_DIR", str(folder)), patch.object(revisit, "ON", True):
            key = roads._facts_key(f, "ranges", None)
            identity = cipfacts.identity(f, key)
            self.fact_file("ranges", identity, b'{"raw": [], "lvl": []}')
            summary = build_cip_region.build([self.run], folder, src.cdn_release)
            self.assertEqual(summary["facts"]["records"], 1)
            self.assertEqual(roads._facts_load(f, "ranges", None), dict(raw=[], lvl=[]))
            self.assertIsNone(cipfacts.lookup(str(folder), f, "different"))
            f._bnge_cip_stamp = "cip two 14/4000/6000"
            self.assertIsNone(cipfacts.lookup(str(folder), f, key))
            f._bnge_cip_stamp = "cip one 14/4000/6000"
            with patch.object(revisit, "namespace", return_value=("dec", 1)):
                self.assertIsNone(cipfacts.lookup(str(folder), f, key))
            path = folder / bakepack.SUBDIR / cipfacts.FILE
            raw = path.read_bytes()
            path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
            self.assertIsNone(cipfacts.lookup(str(folder), f, key))
            self.assertFalse((folder / "revisit" / "packs").exists())

    def test_ranges_only_counts_only_persisted_requested_cells(self):
        import prepare_cip_region
        import roads
        cells = [mapcells.parse(f"14/{x}/6000") for x in range(4000, 4003)]
        requested = {str(cell) for cell in cells}
        md = SimpleNamespace(cell=lambda key, **kw: SimpleNamespace(layers={"roads": [key]}))

        def level(layer, i):
            if layer[i] == cells[0]:
                save(layer[i], "ranges", "first", b"complete")
                save(layer[i], "specs", "other", b"unrelated")
                save("14/3999/6000", "ranges", "outside", b"halo")
            elif layer[i] == cells[2]:
                raise OSError("unavailable")
            return []

        extra = self.run.with_name("retry")
        with prepare_cip_region.record_facts(extra, md, False, ranges=requested) as save:
            with patch.object(roads, "level_ranges", side_effect=level):
                result = prepare_cip_region.prepare_ranges(md, extra, cells)
        self.assertEqual(build_cip_plans.build(self.run, self.dest, include=[extra])["cells"], 1)
        self.assertEqual(result["facts"], 1)
        self.assertEqual(result["missing"], [str(c) for c in cells[1:]])
        self.assertEqual(result["errors"], {str(cells[2]): "OSError"})

    def test_sign_inputs_expand_once_and_count_each_kind_separately(self):
        import prepare_cip_region as prep
        import roads
        from unittest.mock import Mock
        homes = [mapcells.parse(f"14/{x}/6000") for x in (4000, 4001)]
        cells = prep.sign_cells(iter(homes + homes))
        self.assertEqual(cells[:2], homes)
        self.assertEqual(set(cells), {mapcells.parse(f"14/{x}/{y}") for x in range(3999, 4003)
                                     for y in range(5999, 6002)})
        self.assertEqual(len(cells), 12)
        with self.assertRaisesRegex(ValueError, "neighbours"):
            prep.sign_cells(homes, limit=11)
        md = Mock()

        def lookup(key, **kwargs):
            md.cip.manifest.assert_called_once_with()
            return SimpleNamespace(layers={"roads": [key]})

        def specs(layer):
            if layer[0] != homes[0]:
                save(layer[0], "specs", "plain", b"complete")
            save(layer[0], "walls", "ignore", b"unrelated")
            save("14/3998/6000", "specs", "ignore", b"outside")

        def level(layer, i):
            if layer[i] != homes[1]:
                save(layer[i], "ranges", "ground", b"complete")

        md.cell.side_effect = lookup
        extra = self.run.with_name("signs")
        with prep.record_facts(extra, md, False, ranges=set(map(str, cells)), signs=True) as save:
            with patch.object(roads, "road_specs", side_effect=specs), patch.object(roads, "level_ranges", side_effect=level):
                result = prep.prepare_ranges(md, extra, cells, signs=True)
        self.assertEqual(result["errors"], {})
        self.assertEqual(result["facts"], 22)
        self.assertEqual(result["missing_specs"], [str(homes[0])])
        self.assertEqual(result["missing"], [str(homes[1])])

    def test_sign_pass_does_not_capture_width_or_left_hand_variants(self):
        import cipfacts
        import prepare_cip_region as prep
        import roads
        cell = str(mapcells.CellKey(*KEY))
        feats = SimpleNamespace(_bnge_cell=(cell,), _bnge_cip_stamp="cip build " + cell)
        run = self.run.with_name("plain")
        with (patch.object(roads, "_facts_store") as local,
              patch.object(roads, "_facts_key", side_effect=lambda f, k, extra: str(extra)),
              patch.object(roads, "_specs_facts_extra", return_value=(False, False)),
              patch.object(cipfacts, "allowed", return_value=True),
              prep.record_facts(run, None, False, ranges={cell}, signs=True)):
            for widths in (False, True):
                for left in (False, True):
                    roads._facts_store(feats, "specs", (widths, left), [widths, left])
            del feats._bnge_cip_stamp
            roads._facts_store(feats, "specs", (False, False), ["local"])
        self.assertEqual(local.call_count, 5)
        only, = (run / "cip-facts").glob("*.bin")
        self.assertEqual(json.loads(only.read_bytes()), [False, False])

    def test_shield_export_requires_snapshot_and_preserves_empty_result(self):
        import cipfacts
        import prepare_cip_region
        import streamedroutes
        from unittest.mock import Mock
        src, _, _ = self.mirror()
        folder = self.source.parent / "region"
        cell = mapcells.CellKey(*KEY)
        key = hashlib.sha256(b"shields").hexdigest()
        source = Mock()
        snap = source.relations.prepare.return_value
        snap.degraded = True
        def save(k, kind, identity, data):
            self.assertEqual(k, cell)
            self.fact_file(kind, identity, data)
        with patch.object(streamedroutes, "Source", return_value=source), \
                patch.object(mapcells, "cells_for_bbox", return_value=[cell]):
            with self.assertRaisesRegex(ValueError, "verified route membership"):
                prepare_cip_region.prepare_shields(self.md, (1, 2, 3, 4), save)
            snap.degraded, snap.digest = False, "fixed"
            snap.index.ready = True
            missing = prepare_cip_region.prepare_shields(self.md, (1, 2, 3, 4), save)
            self.assertEqual(missing["missing"], [str(cell)])
            source._prepared.side_effect = lambda k, i, export: export(k, "shields", key, b"[]")
            result = prepare_cip_region.prepare_shields(self.md, (1, 2, 3, 4), save)
            source.relations.prepare.assert_called_with(download=False)
            self.assertEqual(result, dict(requested=1, prepared=1, missing=[], digest="fixed"))
        report = build_cip_region.build([self.run], folder, src.cdn_release)
        self.assertEqual(report["facts"]["kinds"], {"shields": 1})
        self.assertEqual(cipfacts.read(folder, key), b"[]")

    def test_packed_walls_replace_files_only_for_matching_source(self):
        import cipfacts
        import mapcells
        import roadwidth
        folder = self.source.parent / "region"
        md = SimpleNamespace(cip=self.reader, release="2026", cache_dir=str(folder),
                             layer_stamp=lambda key, layer: "cip one 14/4000/6000")
        cell = mapcells.CellKey(*KEY)
        key = cipfacts.walls_key(md, cell, md.layer_stamp(cell, "buildings"))
        segs = np.array([[1, 2, 3, 4], [4, 5, 6, 7]], dtype="<f4")
        self.fact_file("walls", key, segs.tobytes())
        src, _, _ = self.mirror()
        build_cip_region.build([self.run], folder, src.cdn_release)
        width = roadwidth.RoadWidths(lambda c: self.fail("should be packed"),
                                     roadwidth.store_dir(str(folder), md), md=md)
        _, walls = width._walls(cell)
        self.assertEqual(walls.segs.tobytes(), segs.tobytes())
        self.assertFalse((folder / "roadwidth").exists())
        md.release = "different"
        self.assertIsNone(width._packed_walls(cell))

    def test_layer_requires_neighbour_and_restores_fresh_arrays(self):
        import cipfacts
        import mapcells
        import roadlayercache as rc
        from test_roadlayercache import layer
        folder = self.source.parent / "region"
        want = "decoder-key"
        md = SimpleNamespace(cache_dir=str(folder), _dec_stamp=lambda layer, cell: "cip one 14/4000/6001")
        f = layer()
        _, _, table, raw, meta = rc._prepare("", want, f, [("14/4000/6001", "cip one 14/4000/6001")])
        head = json.dumps(dict(arrays=table, size=len(raw), meta=meta)).encode()
        self.fact_file("layer", cipfacts.layer_key(want), cipfacts.SIZE.pack(len(head)) + head + raw)
        src, _, _ = self.mirror()
        build_cip_region.build([self.run], folder, src.cdn_release)
        cell = mapcells.CellKey(*KEY)
        got = cipfacts.layer(md, cell, want)
        self.assertEqual(list(got.ids), list(f.ids))
        got.ids[0] = "X"
        self.assertEqual(list(cipfacts.layer(md, cell, want).ids), list(f.ids))
        self.assertIsNone(cipfacts.layer(md, cell, "old"))
        md._dec_stamp = lambda layer, cell: "changed"
        self.assertIsNone(cipfacts.layer(md, cell, want))

    def test_source_summary_skips_raw_roads_only_for_the_matching_join(self):
        import cipfacts
        import cip
        import mapdata
        import netfetch
        import roadlayercache as rc
        from test_roadlayercache import layer
        folder = self.source.parent / "region"
        cell = mapcells.CellKey(*KEY)
        stamp = f"cip one {cell}"
        src, _, _ = self.mirror()
        md = mapdata.MapData(str(folder), fetcher=netfetch.Fetcher(offline=True), release="2026")
        self.addCleanup(md.close)
        md.cip = self.reader
        md._dec_stamp = lambda *a: stamp
        md.osm_tags_build = lambda: "tags"
        md.rail_tags = SimpleNamespace(version=lambda: "rail")
        md.lane_tags = SimpleNamespace(version=lambda: "lanes")
        self.enterContext(patch.object(cip, "DIRECT", True))
        self.enterContext(patch.object(mapdata.staging, "ADAPTIVE", True))
        arrays = {"ids": np.arange(40), "attr.subtype": np.array(["rail"] * 40)}
        want, _ = md._dec_key(cell, "roads", arrays)
        self.assertIsNotNone(want)
        f = layer()
        _, _, table, raw, meta = rc._prepare("", want, f, [])
        head = json.dumps(dict(arrays=table, size=len(raw), meta=meta)).encode()
        self.fact_file("layer", cipfacts.layer_key(want), cipfacts.SIZE.pack(len(head)) + head + raw)
        source = dict(stamp=stamp, count=40, rail=True, provenance={"follow": 1}, bytes=3456)
        self.fact_file("source", cipfacts.source_key(stamp), json.dumps(source).encode())
        build_cip_region.build([self.run], folder, src.cdn_release)
        got, prov, size = cipfacts.prejoined(md, cell, stamp)
        self.assertEqual(list(got.ids), list(f.ids))
        self.assertEqual((prov, size), (source["provenance"], 3456))
        with patch.object(md, "layer_arrays", side_effect=AssertionError("raw BCIP decoded")), \
             patch.object(md, "versions", return_value=self.versions):
            entry, hit, _ = md._decoded_layer(cell, "roads", "demand", None, remember=False)
            self.assertTrue(hit)
            self.assertEqual(list(entry[0].ids), list(f.ids))
            self.assertEqual(entry[0]._bnge_cip_stamp, stamp)
            self.assertEqual(entry[1:], (prov, size))
        md.rail_tags.version = lambda: "new"
        self.assertIsNone(cipfacts.prejoined(md, cell, stamp))
        md.rail_tags.version = lambda: "rail"
        md._dec_stamp = lambda *a: "local override"
        self.assertIsNone(cipfacts.prejoined(md, cell, stamp))
        self.assertIsNone(cipfacts.prejoined(md, cell, "cip changed"))

    def test_fact_conflict_fails_the_entire_export(self):
        src, _, _ = self.mirror()
        folder = self.source.parent / "region"
        for data in (b"[]", b"{}"):
            self.fact_file("specs", "a" * 64, data)
        with self.assertRaisesRegex(ValueError, "conflicting road facts"):
            build_cip_region.build([self.run], folder, src.cdn_release)
        self.assertFalse(folder.exists())

    def test_extra_road_cells_keep_anchor_and_grid_coverage_separate(self):
        import mapcells
        src, _, _ = self.mirror()
        folder = self.source.parent / "expanded"
        lat, lon = mapcells.CellKey(*KEY).center()
        bbox = lat, lon, lat + .00001, lon + .00001
        extra = ["14/4001/6000", "14_4001_6000", "14/4000/6000"]
        self.assertEqual(build_cip_plans.road_cells(bbox, extra), [KEY, (14, 4001, 6000)])
        with self.assertRaisesRegex(ValueError, "zoom"):
            build_cip_plans.road_cells(bbox, ["15/4000/6000"])
        with self.assertRaisesRegex(ValueError, "too many"):
            build_cip_plans.road_cells(bbox, extra, limit=1)
        with self.assertRaisesRegex(ValueError, "road coverage incomplete"):
            build_cip_region.build([self.run], folder, src.cdn_release, bbox=bbox,
                                   require_complete=True, road_cells=extra)
        self.assertFalse(folder.exists())
        result = build_cip_region.build([self.run], folder, src.cdn_release, bbox=bbox,
                                        road_cells=extra, zooms=[14], ground_filter=1)
        self.assertEqual(result["coverage"]["requested"], 2)
        self.assertEqual(result["coverage"]["missing"], ["14_4001_6000"])
        self.assertEqual(result["coverage"]["elevation"]["zooms"]["14"]["requested"], 1)

    def test_grid_coverage_requires_exact_zoom_and_ground_filter(self):
        import mapcells
        src, _, _ = self.mirror()
        folder = self.source.parent / "region"
        lat, lon = mapcells.CellKey(*KEY).center()
        bbox = lat, lon, lat + .00001, lon + .00001
        def build(z, filt):
            return build_cip_region.build([self.run], folder, src.cdn_release, bbox=bbox,
                                          require_complete=True, zooms=[z], ground_filter=filt)
        for zoom, filt in ((14, 0), (15, 1)):
            with self.assertRaisesRegex(ValueError, "elevation coverage incomplete"):
                build(zoom, filt)
            self.assertFalse(folder.exists())
        result = build(14, 1)
        check = result["coverage"]["elevation"]["zooms"]["14"]
        self.assertEqual(check, dict(requested=1, missing=[]))

    def test_region_adds_only_named_public_extras(self):
        import cippads
        import cipwater
        import cip_update
        source, _, _ = self.mirror()
        root = self.source.parent
        old, new, extras = (root / k for k in ("previous", "next", "extras"))
        (extras / "bake").mkdir(parents=True)
        (extras / "revisit").mkdir()
        (extras / "revisit/private.photo").write_bytes(b"private")
        (extras / "bake/unrelated").write_bytes(b"private")

        def prepare(module, content):
            writer = bakepack.Writer(str(extras / "bake" / module.FILE))
            for key, data in content.items():
                writer.add(key, data)
            writer.close(module.META)

        prepare(cippads, {"a": b"a" * 81, "b": b"b" * 157})
        prepare(cipwater, {"c": b"c" * 104, "d": b"d" * 120})
        before = build_cip_region.build([self.run], old, source.cdn_release, extras=extras)
        self.assertEqual(before["format"], 2)
        self.assertEqual(before["water"]["records"], 2)
        self.assertFalse((old / "revisit").exists())
        self.assertFalse((old / "bake/unrelated").exists())
        prepare(cippads, {"a": b"a" * 81, "b": b"x" * 157})
        build_cip_region.build([self.run], new, source.cdn_release, extras=extras)
        delta, result = root / "update", root / "installed"
        report = cip_update.build(old, new, delta)
        self.assertEqual(report["packs"]["forecourts"]["reused_records"], 1)
        self.assertTrue(report["packs"]["water"]["unchanged"])
        cip_update.apply(old, delta, result, report["sha256"], compact=True)
        for name in (cippads.FILE, cipwater.FILE):
            self.assertEqual((result / "bake" / name).read_bytes(), (new / "bake" / name).read_bytes())
            self.assertFalse((result / "bake" / (name + ".base")).exists())
        with (extras / "bake" / cippads.FILE).open("ab") as f:
            f.write(b"trailing")
        with self.assertRaisesRegex(ValueError, "unindexed"):
            build_cip_region.build([self.run], root / "bad", source.cdn_release, extras=extras)
        self.assertFalse((root / "bad").exists())

    def test_profiled_region_verifies_the_forecourt_build_and_pack_together(self):
        import cippads
        source, _, _ = self.mirror()
        root = self.source.parent
        extras = root / "extras"
        (extras / "bake").mkdir(parents=True)
        pack = extras / "bake" / cippads.FILE
        writer = bakepack.Writer(str(pack))
        writer.add("a", b"a"*81)
        writer.close(cippads.META)
        profile = dict(build="cip", map_release="map", elevation_release=source.cdn_release,
                       plans="marker", code="a"*16)
        (self.run / "cip-profile.json").write_text(json.dumps(profile))
        stamp = extras / "forecourts.json"
        digest = hashlib.sha256(pack.read_bytes()).hexdigest()
        for code, sha in [(None, None), ("b"*16, digest), ("a"*16, "0"*64)]:
            if code:
                stamp.write_text(json.dumps(dict(code=code, sha256=sha)))
            with self.assertRaisesRegex(ValueError, "forecourt"):
                build_cip_region.build([self.run], root / "bad", source.cdn_release, extras=extras)
            self.assertFalse((root / "bad").exists())
        stamp.write_text(json.dumps(dict(code=profile["code"], sha256=digest)))
        result = build_cip_region.build([self.run], root / "good", source.cdn_release, extras=extras)
        self.assertEqual(result["forecourts"]["sha256"], digest)
        self.assertFalse((root / "good" / stamp.name).exists())

    def test_compact_elevation_probe_uses_the_replacement_timestamp(self):
        import cip_update
        source, path, heights = self.mirror()
        root = self.source.parent
        old, new, installed = (root / k for k in ("before", "after", "installed"))
        now = path.stat().st_mtime_ns
        os.utime(path, ns=(now, now - 3600 * 1000000000))
        build_cip_region.build([self.run], old, source.cdn_release)
        os.utime(path, ns=(now, now))
        build_cip_region.build([self.run], new, source.cdn_release)
        delta = root / "delta"
        publication = cip_update.build(old, new, delta)
        self.assertEqual(publication["packs"]["elevation"]["fresh_headers"], 1)
        result = cip_update.apply(old, delta, installed, publication["sha256"], compact=True)
        self.assertIn("elevation", result["overlay_bytes"])
        source.cache_dir = str(installed / "dem")
        with patch.object(dem, "MIRROR_MAX_AGE_S", 300):
            self.assertTrue(source._packed_elevation(KEY, probe=True))
            self.assertEqual(source._packed_elevation(KEY).tobytes(), heights.tobytes())
        with patch.object(dem, "MIRROR_MAX_AGE_S", -1):
            self.assertIsNone(source._packed_elevation(KEY, probe=True))
            self.assertIsNone(source._packed_elevation(KEY))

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
            self.assertIsNone(source._packed_elevation(KEY, probe=True))
        # The prefetch leaves a tile to the pack only while the read would take it.
        for age, asked in ((dem.MIRROR_MAX_AGE_S, []), (-1, [KEY])):
            with (self.subTest(age=age), patch.object(dem, "MIRROR_MAX_AGE_S", age),
                  patch.object(cipelevation, "ENABLED", True), patch.object(source, "_listed", return_value=True),
                  patch.object(source, "archives", object()),
                  patch.object(source, "_from_archives", return_value={}) as fetch):
                source._archive_batch([KEY], "demand")
                self.assertEqual([k for c in fetch.call_args_list for k in c.args[0]], asked)
        pack.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        self.assertIsNone(source._packed_elevation(KEY))
        pack.write_bytes(raw[:start])
        self.assertIsNone(source._packed_elevation(KEY))

    def test_independent_windows_limit_payloads_and_keep_plan_bytes(self):
        src, path, _ = self.mirror()
        other = path.with_name("6001.f32z")
        shutil.copyfile(path, other)
        a = self.fact_file("specs", "a"*64, b'{}')
        shutil.copyfile(a, a.with_name(a.name.replace("6000", "6001", 1).replace("a"*64, "b"*64)))
        folder = self.source.parent
        full = build_cip_region.build([self.run], folder / "full", src.cdn_release)
        def bounds(y):
            lat, lon = mapcells.CellKey(14, 4000, y).center()
            return lat, lon, lat, lon
        cut = build_cip_region.build([self.run], folder / "cut", src.cdn_release, bbox=bounds(6000),
                                     elevation_bbox=bounds(6000), road_input_bbox=bounds(6001),
                                     require_complete=True, ground_filter=1, zooms=[14])
        self.assertEqual(full["plans"], cut["plans"])
        self.assertEqual(cut["input_bounds"]["facts"], bounds(6001))
        for part in ("facts", "elevation"):
            self.assertEqual(len(full[part]["ranges"]), 2)
            key, = cut[part]["ranges"]
            self.assertEqual(cut[part]["ranges"][key]["sha256"], full[part]["ranges"][key]["sha256"])
            if part == "facts":
                self.assertEqual(key, "b"*64)
            else:
                self.assertTrue(key.endswith("/6000"))
        with self.assertRaisesRegex(ValueError, "elevation coverage incomplete"):
            build_cip_region.build([self.run], folder / "reject", src.cdn_release, bbox=bounds(6000),
                                   elevation_bbox=bounds(6001), require_complete=True, ground_filter=1, zooms=[14])
        self.assertFalse((folder / "reject").exists())

    def test_input_windows_validate_ranges_and_wrap_longitude(self):
        for bounds in ((0, 1, 2), (2, 0, 1, 0), (0, -181, 2, 3), (0, 0, float("nan"), 4)):
            with self.assertRaises(ValueError):
                build_cip_region._window(bounds)
        includes = build_cip_region._window((-0.01, 179.99, 0.01, -179.99))
        for z in (14, 16):
            self.assertTrue(includes(mapcells.cell_of(0., 179.999, z)))
            self.assertTrue(includes(mapcells.cell_of(0., -179.999, z)))
            self.assertFalse(includes(mapcells.cell_of(0., 0., z)))

    def test_sign_run_only_widens_the_clipped_window_for_adjacent_sign_inputs(self):
        src, _, _ = self.mirror()
        folder = self.source.parent
        signs = self.run.with_name("signs")
        (signs / "cip-facts").mkdir(parents=True)
        profile = dict(build="cip", map_release="map", elevation_release=src.cdn_release,
                       plans="marker", code="source")
        for run in (self.run, signs):
            (run / "cip-profile.json").write_text(json.dumps(profile))
        center = mapcells.CellKey(*KEY).center()
        home = self.fact_file("specs", "a"*64, b"home")
        shutil.copy(home, signs / "cip-facts")
        for key, name, kind in (("b", "14_3999_5999", "specs"), ("c", "14_4001_6000", "ranges"),
                                ("d", "14_4002_6000", "ranges")):
            data = key.encode()
            f = f"{name}.{kind}.{key*64}.{hashlib.sha256(data).hexdigest()}.bin"
            (signs / "cip-facts" / f).write_bytes(data)
        # A non-sign fact in the neighbouring main run remains clipped.
        other = self.fact_file("layer", "e"*64, b"outside")
        other.rename(other.with_name(other.name.replace("6000", "6001", 1)))

        def build(dest, **opts):
            return build_cip_region.build([self.run], folder / dest, src.cdn_release, **opts)

        clipped = build("clipped", road_input_bbox=(*center, *center))
        expanded = build("expanded", road_input_bbox=(*center, *center), sign_runs=[signs])
        self.assertEqual(clipped["plans"], expanded["plans"])
        self.assertEqual(clipped["elevation"], expanded["elevation"])
        self.assertEqual(expanded["input_bounds"]["sign_neighbour_rings"], 1)
        self.assertEqual(set(clipped["facts"]["ranges"]), {"a"*64})
        self.assertEqual(set(expanded["facts"]["ranges"]), {k*64 for k in "abc"})
        with self.assertRaisesRegex(ValueError, "road-input-bbox"):
            build("unbounded", sign_runs=[signs])
        with self.assertRaisesRegex(ValueError, "sign inputs only"):
            build("other", road_input_bbox=(*center, *center), sign_runs=[self.run])
        (signs / "cip-profile.json").write_text(json.dumps(dict(profile, code="different")))
        with self.assertRaisesRegex(ValueError, "profiles"):
            build("wrong", road_input_bbox=(*center, *center), sign_runs=[signs])

    def test_replay_includes_only_matching_prepared_grids(self):
        src, path, _ = self.mirror()
        outside = path.with_name("6001.f32z")
        shutil.copyfile(path, outside)
        folder = self.source.parent
        replay = folder / "replay"
        mirror = replay / outside.relative_to(self.source)
        mirror.parent.mkdir(parents=True)
        # No data, timestamps or digests may come from the drive.
        mirror.write_bytes(b"invalid")
        mirror.with_name("6002.f32z").write_bytes(b"unavailable")
        mirror.with_name("6003.f32z").write_bytes(b"wrong filter")
        alternate = Path(str(path.with_name("6003.f32z")).replace(f"{os.sep}g1{os.sep}", f"{os.sep}g0{os.sep}"))
        alternate.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, alternate)
        lat, lon = mapcells.CellKey(*KEY).center()
        bounds = (lat, lon, lat, lon)
        full = build_cip_region.build([self.run], folder / "full", src.cdn_release)
        replayed = build_cip_region.build([self.run], folder / "included", src.cdn_release,
                                          elevation_bbox=bounds, elevation_replay=replay)
        info = replayed["elevation"]
        self.assertEqual(info["replay"], dict(requested=3, added=1, unavailable=2))
        self.assertEqual(info["tiles"], 2)
        for k, record in info["ranges"].items():
            self.assertEqual(record["sha256"], full["elevation"]["ranges"][k]["sha256"])
        with self.assertRaisesRegex(ValueError, "requires --elevation-bbox"):
            build_cip_region.build([self.run], folder / "reject", src.cdn_release, elevation_replay=replay)
        self.assertFalse((folder / "reject").exists())

    def test_profiles_prevent_false_coverage_from_different_settings(self):
        import prepare_cip_region
        src, _, _ = self.mirror()
        folder = self.source.parent
        profile = dict(build="cip", map_release="map", elevation_release=src.cdn_release,
                       plans="marker", code="source")
        (self.run / "cip-profile.json").write_text(json.dumps(profile))
        out = folder / "prepared"
        manifest = build_cip_region.build([self.run], out, src.cdn_release)
        self.assertEqual(manifest["profile"], profile)
        args = SimpleNamespace(check_manifest=out / "manifest.json")
        with patch.object(prepare_cip_region, "configure"), patch.object(prepare_cip_region, "profile") as current:
            current.return_value = profile
            self.assertTrue(prepare_cip_region.prepare(args)["matches"])
            current.return_value = dict(profile, plans="other")
            with self.assertRaisesRegex(ValueError, "profile mismatch: plans"):
                prepare_cip_region.prepare(args)
        other = self.run.with_name("other")
        other.mkdir()
        for setting in (None, "code", "build", "map_release", "elevation_release", "plans"):
            if setting:
                (other / "cip-profile.json").write_text(json.dumps(dict(profile, **{setting: "other"})))
            with self.assertRaisesRegex(ValueError, "profile"):
                build_cip_region.build([self.run, other], folder / "bad", src.cdn_release)
            self.assertFalse((folder / "bad").exists())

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
            self.assertFalse(self.client.has(KEY))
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
