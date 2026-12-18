import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mapcells
import mapillaryinputs
import mapillarypoles
import revisit
from test_pmtiles import mvt


class MapillaryPolesTest(unittest.TestCase):
    def test_saved_token_survives_restart_and_can_be_removed(self):
        with patch.object(mapillaryinputs, "START_TOKEN", ""), tempfile.TemporaryDirectory() as directory, patch.dict(
                os.environ, BNGE_USER_DIR=directory, HOME=directory, LOCALAPPDATA=directory,
                MAPILLARY_ACCESS_TOKEN="env-token", MAPILLARY_TOKEN="research-token"):
            config = Path(directory) if os.name == "nt" else Path(directory) / ".config"
            research = config / "beamng-earth" / "mapillary.token"
            research.parent.mkdir(parents=True)
            research.write_text("research-only")
            folder = Path(directory) / "settings"
            folder.mkdir()
            path = folder / "beamngearth-mapillary.json"
            for profile, expected in [(None, ""), ({"token": "test-client"}, ""),
                                      ({"token": "test-client", "enabled": False}, ""),
                                      ({"token": "test-client", "enabled": 1}, ""),
                                      ({"token": "test-client", "enabled": True}, "test-client"),
                                      ({"token": "bad token", "enabled": True}, ""),
                                      ({"token": "", "enabled": True}, "")]:
                if profile is not None:
                    path.write_text(json.dumps(profile))
                mapillaryinputs.START_TOKEN = mapillaryinputs.read_profile_token(directory)
                self.assertEqual(mapillarypoles.token(), expected)

            path.write_text(json.dumps({"token": "test-client", "enabled": True}))
            mapillaryinputs.START_TOKEN = mapillaryinputs.read_profile_token(directory)
            path.unlink()
            self.assertTrue(mapillarypoles.enabled())  # The running server keeps its choice until restart.
            mapillaryinputs.START_TOKEN = mapillaryinputs.read_profile_token(directory)
            self.assertFalse(mapillarypoles.enabled())
            path.write_bytes(b'{"token":"test","enabled":true}' + b" " * (32 * 1024))
            self.assertEqual(mapillaryinputs.read_profile_token(directory), "")

    def test_disabled_profile_never_schedules_a_download_or_reads_old_points(self):
        extent = (52.2, 21., 52.2001, 21.0001)
        with patch.object(mapillaryinputs, "START_TOKEN", ""), mapillarypoles.build_inputs(), \
                patch.object(mapillarypoles, "_cell_points", side_effect=AssertionError), \
                patch.object(mapillarypoles.netfetch, "default_fetcher", side_effect=AssertionError):
            self.assertEqual(mapillarypoles.points(extent), [])
            self.assertEqual(mapillarypoles._tile(mapcells.cell_of(*extent[:2])), ())

    def test_new_workers_use_the_startup_choice(self):
        from concurrent.futures import ProcessPoolExecutor
        import multiprocessing
        import blockworker

        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, BNGE_USER_DIR=root):
            path = Path(root, "settings", "beamngearth-mapillary.json")
            path.parent.mkdir()
            path.write_text(json.dumps({"token": "test-client", "enabled": True}))
            for initializer, enabled, edited in ((blockworker.init, True, ""), (blockworker.init_late, False, "new")):
                token = mapillaryinputs.read_profile_token(root)
                path.write_text(json.dumps({"token": edited, "enabled": True}))
                with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"),
                                         initializer=initializer,
                                         initargs=(root, True, False, False, False, False, None, 20, False,
                                                   False, 0, None, False, "off", token)) as pool:
                    self.assertEqual(pool.submit(mapillarypoles.enabled).result(timeout=45), enabled)

    def test_road_content_key_tracks_opt_in_and_the_observations(self):
        import blockworker
        import geotiles
        import polishpoles

        lat, lon = 52.23, 21.01
        tile = geotiles.key(*geotiles.tile_of(lat, lon))

        def key():
            return blockworker._geo_content_key(tile, 15, True, False, False, False, 0., None, "PL",
                                                md=(), rules=(), models_dir=directory)

        with tempfile.TemporaryDirectory() as directory, patch.object(mapillaryinputs, "START_TOKEN", ""), \
                patch.object(mapillarypoles, "_cell_points", return_value=()) as observations:
            disabled = key()
            observations.assert_not_called()
            self.assertTrue(revisit.store(directory, "roadsg", disabled, {"a": b"disabled"}))
            mapillaryinputs.START_TOKEN = "test-client"
            empty = key()
            self.assertIsNone(revisit.load(directory, "roadsg", empty))
            self.assertTrue(revisit.store(directory, "roadsg", empty, {"a": b"empty"}))
            observations.return_value = ((lon, lat),)
            # Even a stale-generation lookup must not replay the old pole policy
            # with exactly the same observations and survey digest.
            legacy = "pl-poles-v2-" + polishpoles._signature().rsplit("-", 1)[-1]
            with patch.object(polishpoles, "_signature", return_value=legacy):
                with patch.object(revisit, "code_key", return_value="previous-release"):
                    old = revisit.generation()
                    self.assertTrue(revisit.store(directory, "roadsg", key(), {"a": b"old policy"}))
                with revisit.stale([old]):
                    self.assertTrue(revisit.has(directory, "roadsg", key()))
            with revisit.stale([old]):
                self.assertFalse(revisit.has(directory, "roadsg", key()))
            populated = key()
            self.assertIsNone(revisit.load(directory, "roadsg", populated))
            self.assertTrue(revisit.store(directory, "roadsg", populated, {"a": b"populated"}))
            mapillaryinputs.START_TOKEN = "another-client"
            self.assertEqual(revisit.load(directory, "roadsg", key())[0], {"a": b"populated"})
            observations.return_value = ((lon, lat + .00001),)
            self.assertIsNone(revisit.load(directory, "roadsg", key()))

    def test_feature_filter_coordinates_and_cache(self):
        cell = mapcells.cell_of(52.23, 21.01)
        body = mvt({"point": [(1, [[(2048, 1024)]], {"value": "object--support--utility-pole"}),
                              (1, [[(3000, 2000)]], {"value": "object--street-light"})]})
        fetcher = Mock()
        fetcher.get.return_value.body = body
        with patch.object(mapillarypoles, "token", return_value="dummy"), patch.object(
                mapillarypoles.netfetch, "default_fetcher", return_value=fetcher):
            expected = ((mapcells._lon_of(cell.x + .5, 16384), mapcells._lat_of(cell.y + .25, 16384)),)
            self.assertEqual(mapillarypoles._tile(cell), expected)
            fetcher.get.assert_called_once()
            self.assertNotIn("dummy", fetcher.get.call_args.args[0])
            self.assertEqual(fetcher.get.call_args.kwargs["headers"]["Authorization"], "OAuth dummy")

            with patch.object(mapillarypoles, "MAX_CELL_BYTES", mapillarypoles.COORD.size - 1):
                with self.assertRaises(OSError):
                    mapillarypoles._tile(cell)

    def test_oversized_saved_snapshot_is_a_miss(self):
        cell = mapcells.cell_of(52.23, 21.01)
        with tempfile.TemporaryDirectory() as folder, patch.object(mapillarypoles.netfetch, "SHARED_DIR", folder), \
                patch.object(mapillarypoles, "MAX_CELL_BYTES", mapillarypoles.COORD.size):
            path = Path(folder) / "mapillary-poles-v1" / str(cell.x) / f"{cell.y}.bin"
            path.parent.mkdir(parents=True)
            path.write_bytes(mapillarypoles.COORD.pack(21.01, 52.23) * 2)
            self.assertIsNone(mapillarypoles._cell_points(cell, False))

    @patch.object(mapillaryinputs, "START_TOKEN", "test-client")
    def test_point_content_is_pinned_for_both_key_and_build(self):
        extent = (52.2, 21.0, 52.2001, 21.0001)
        a, b = (21.00002, 52.20002), (21.00003, 52.20003)
        self.assertEqual(len(mapcells.cells_for_bbox(*extent, z=14)), 1)
        with patch.object(mapillarypoles, "_cell_points", side_effect=[(a,), (b,), None]) as read:
            with mapillarypoles.build_inputs():
                first = mapillarypoles.signature(extent)
                with mapillarypoles.build_inputs():
                    self.assertEqual(mapillarypoles.points(extent), [a])
            with mapillarypoles.build_inputs():
                second = mapillarypoles.signature(extent)
                self.assertNotEqual(first, second)
                self.assertEqual(mapillarypoles.points(extent), [b])
            missing = mapillarypoles.signature(extent)
            self.assertFalse(missing[1])
            self.assertFalse(read.call_args.args[1])  # A main-process probe does not fill a cold miss.
            self.assertEqual(read.call_count, 3)

    @patch.object(mapillaryinputs, "START_TOKEN", "test-client")
    def test_shared_disk_probe_and_expiry(self):
        extent = (52.2, 21.0, 52.2001, 21.0001)
        cell = mapcells.cells_for_bbox(*extent, z=14)[0]
        with tempfile.TemporaryDirectory() as folder, patch.object(mapillarypoles.netfetch, "SHARED_DIR", folder), patch.object(
                mapillarypoles, "_tile", side_effect=[((21., 52.2),), OSError("offline"), ()]) as download:
            self.assertFalse(mapillarypoles.signature(extent)[1])
            download.assert_not_called()
            with mapillarypoles.build_inputs():
                self.assertFalse(mapillarypoles.signature(extent)[1])
            mapillarypoles._refresh_pool.submit(lambda: None).result(timeout=5)
            key = mapillarypoles.signature(extent)
            self.assertTrue(key[1])
            self.assertEqual(key, mapillarypoles.signature(extent))
            path = Path(folder) / "mapillary-poles-v1" / str(cell.x) / f"{cell.y}.bin"
            tile_key = revisit.key("roadsg", *key)
            blobs = {"tile.json": b"complete road tile"}
            self.assertTrue(revisit.store(folder, "roadsg", tile_key, blobs))
            os.utime(path, (1, 1))
            with patch.object(mapillarypoles, "_retry_after", 0.):
                # The saved-area probe has no build_inputs scope and still hits its old road tile.
                self.assertEqual(mapillarypoles.signature(extent), key)
                self.assertTrue(revisit.has(folder, "roadsg", tile_key))
                mapillarypoles._refresh_pool.submit(lambda: None).result(timeout=5)
                self.assertEqual(download.call_count, 2)
                offline = mapillarypoles.signature(extent)
                self.assertEqual(offline, key)
                self.assertEqual(mapillarypoles.points(extent), [(21., 52.2)])
                self.assertEqual(revisit.load(folder, "roadsg", revisit.key("roadsg", *offline))[0], blobs)
            with patch.object(mapillarypoles, "_retry_after", 0.):
                self.assertEqual(mapillarypoles.signature(extent), key)
                mapillarypoles._refresh_pool.submit(lambda: None).result(timeout=5)
            changed = mapillarypoles.signature(extent)
            with self.subTest("refreshed"):
                self.assertNotEqual(key, changed)
                self.assertTrue(changed[1])
                self.assertFalse(revisit.has(folder, "roadsg", revisit.key("roadsg", *changed)))
            self.assertEqual(download.call_count, 3)


    @patch.object(mapillaryinputs, "START_TOKEN", "test-client")
    def test_offline_tile_is_cacheable_and_live_points_recover(self):
        extent = (52.2, 21., 52.2001, 21.0001)
        release = threading.Event()
        point = (21.00002, 52.20002)

        def unavailable(cell):
            if not release.wait(5):
                raise AssertionError("tile waited for the optional fetch")
            raise mapillarypoles.netfetch.HostUnavailable("offline")

        with tempfile.TemporaryDirectory() as folder, patch.object(mapillarypoles.netfetch, "SHARED_DIR", folder), \
                patch.object(mapillarypoles, "_retry_after", 0.), patch.object(mapillarypoles, "_tile", side_effect=unavailable) as fetch:
            with mapillarypoles.build_inputs(), mapillarypoles.revisit.scope() as tile:
                missing = mapillarypoles.signature(extent)
                self.assertEqual(mapillarypoles.points(extent), [])
                release.set()
                mapillarypoles._refresh_pool.submit(lambda: None).result(timeout=5)
                keep, until = tile.kept_until()
                self.assertTrue(keep)
                self.assertIsNotNone(until)
            with mapillarypoles.build_inputs():
                self.assertEqual(mapillarypoles.signature(extent), missing)
            fetch.assert_called_once()
            with patch.object(mapillarypoles, "_retry_after", 0.):
                fetch.side_effect = None
                fetch.return_value = [point]
                with mapillarypoles.build_inputs():
                    self.assertEqual(mapillarypoles.signature(extent), missing)
                    mapillarypoles._refresh_pool.submit(lambda: None).result(timeout=5)
                    self.assertEqual(mapillarypoles.points(extent), [])
                self.assertNotEqual(mapillarypoles.signature(extent), missing)
                self.assertEqual(mapillarypoles.points(extent), [point])
