import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blockworker as bw
import geotiles
import mapcells
import plmapillary
import revisit


class GeoContentPublication(unittest.TestCase):
    def test_cold_content_publishes_geometry_and_town_texture(self):
        for face in (False, True):
            with self.subTest(face=face), tempfile.TemporaryDirectory() as root:
                self._cold_content_publishes_geometry_and_town_texture(Path(root), face)

    def _cold_content_publishes_geometry_and_town_texture(self, tmp_path, face):
        gx, gy = geotiles.tile_of(53.69411, 17.55708)
        names = bw.geo_names(geotiles.geobox(gx, gy).key)
        out = tmp_path / "session"
        out.mkdir()
        vfs = "/temp/test"
        props = SimpleNamespace(fuel_pads=[], surface_short=False)
        def write(private, vfs_dir, tile, parts):
            files = {"road.cdae": b"geometry", names["inputs"]: b"inputs"}
            doc = {"road": {"shape": vfs + "/road.cdae"}}
            if face:
                files["town.dds"] = b"town texture"
                doc["towns"] = [{"texture": vfs + "/town.dds"}]
            for name, data in files.items():
                Path(private, name).write_bytes(data)
            Path(private, names["json"]).write_text(json.dumps(doc, separators=(",", ":")))
            return vfs + "/" + names["json"], 1, {}
        with patch.object(bw, "_s", SimpleNamespace(cache_dir=str(tmp_path), md=None)), \
             patch.object(bw, "_geo_content_key", return_value="abcd1234"), \
             patch.object(bw, "_frame_grader", return_value=None), \
             patch.object(bw, "_tile_parts", return_value=props), \
             patch.object(bw, "_write_geo_content", side_effect=write), \
             patch.object(bw, "_md_versions", return_value=()), patch.object(revisit, "ON", True):
            result = bw._geo_content(gx, gy, 15, str(out), vfs, True, False, False, False, 0., None, "PL", towns_on=face)
            replay = tmp_path / "replay"
            replay.mkdir()
            with patch.object(bw, "_tile_parts", side_effect=AssertionError("unexpected rebuild")):
                cached = bw._geo_content(gx, gy, 15, str(replay), vfs, True, False, False, False, 0., None, "PL", towns_on=face)
            assert cached[1:] == result[1:]
            assert {f.name: f.read_bytes() for f in out.iterdir()} == {f.name: f.read_bytes() for f in replay.iterdir()}
        assert result[1] == 1
        assert (out / "road.cdae").read_bytes() == b"geometry"
        assert (out / names["inputs"]).read_bytes() == b"inputs"
        assert (out / names["json"]).exists()
        if face:
            assert (out / "town.dds").read_bytes() == b"town texture"
        assert not list(tmp_path.glob(".roadsg-*"))

    def test_mapillary_short_read_in_content_key_keeps_tile_retryable(self):
        for pinned_before_build in (False, True):
            with self.subTest(pinned_before_build=pinned_before_build), tempfile.TemporaryDirectory() as root:
                self._mapillary_short_read_in_content_key_keeps_tile_retryable(Path(root), pinned_before_build)

    def _mapillary_short_read_in_content_key_keeps_tile_retryable(self, tmp_path, pinned_before_build):
        gx, gy = geotiles.tile_of(53.69411, 17.55708)
        names = bw.geo_names(geotiles.geobox(gx, gy).key)
        cell = mapcells.cell_of(53.69411, 17.55708)
        out = tmp_path / "session"
        out.mkdir()
        fetcher = SimpleNamespace(offline_flag=True, get=lambda *a, **k: self.fail("offline fetch"))
        cache_dir = str(tmp_path)
        key = "test-mapillary-fallback"

        def content_key(*args, **kwargs):
            assert plmapillary.snapshot(cell, cache_dir, fetcher) == ()
            return key

        def tile_parts(*args, **kwargs):
            self.assertFalse(revisit.scope_short(), "the geometry build starts with its own clean scope")
            return SimpleNamespace(fuel_pads=[])

        def write(private, vfs_dir, tile, parts):
            Path(private, names["inputs"]).write_bytes(b"inputs")
            Path(private, names["json"]).write_bytes(b"{}")
            return f"{vfs_dir}/{names['json']}", 1, {}

        with patch.object(bw, "_s", SimpleNamespace(cache_dir=cache_dir, md=None)), \
             patch.object(bw, "_geo_content_key", side_effect=content_key), \
             patch.object(bw, "_frame_grader", return_value=None), \
             patch.object(bw, "_tile_parts", side_effect=tile_parts) as build, \
             patch.object(bw, "_write_geo_content", side_effect=write), \
             patch.object(revisit, "ON", True), patch.object(plmapillary, "token", return_value="test"), \
             plmapillary.build_inputs():
            if pinned_before_build:
                assert plmapillary.snapshot(cell, cache_dir, fetcher) == ()
            args = (gx, gy, 15, str(out), "/temp/test", True, False, False, False, 0., None, "PL")
            assert bw._geo_content(*args)[2]["complete"] is False
            assert (out / names["json"]).is_file()
            build.assert_called_once()
            assert not revisit.has(cache_dir, "roadsg", key)

            # A previous complete generation can have identical rows. Reusing its bytes must still request a retry.
            revisit.store(cache_dir, "roadsg", key, {names["json"]: b"{}", names["inputs"]: b"inputs"}, {"info": {}})
            assert bw._geo_content(*args)[2]["complete"] is False
            with patch.object(bw, "_geo_content_key", return_value=key):
                self.assertIsNot(bw._geo_content(*args)[2].get("complete"), False)
            build.assert_called_once()
