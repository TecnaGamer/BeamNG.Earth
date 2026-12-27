"""Local coverage, caching, and the connection between an original SVG and a streamed sign."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tools")]
import geodesy
import guardrails
import mapcells
import mapillaryinputs
import plmapillary as api
import plsignart
import plsigns
import plstock
import revisit
import signstream
import speedsigns


NOW = datetime(2026, 6, 10, 12, tzinfo=timezone.utc)
ROADS = [("way", SimpleNamespace(width=6., oneway=False), [[-1., -50.], [-1., 50.]])]


def feature(ident, lon, lat, kind):
    return {"id": ident, "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "last_seen_at": "2026-04-04T15:00:00+0000", "images": {"data": [{"id": str(i)} for i in (1, 2, 3)]},
            "object_type": "trafficsign", "object_value": kind}


class PolishMapillary(unittest.TestCase):
    def setUp(self):
        clock = mock.patch.object(api, "_now", return_value=NOW)
        self.now = clock.start()
        self.addCleanup(clock.stop)

    def test_game_profile_token_and_explicit_mapillary_disable(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, BNGE_USER_DIR=tmp,
                MAPILLARY_ACCESS_TOKEN="legacy-test"):
            path = Path(tmp, "settings", "beamngearth-mapillary.json")
            self.assertEqual(mapillaryinputs.read_profile_token(tmp), "")
            for data, expected in [({"token": "game-test"}, ""), ({"token": "t", "enabled": False}, ""),
                                   ({"token": "t", "enabled": 1}, ""), ({"token": "t", "enabled": "true"}, ""),
                                   ({"token": "game-test", "enabled": True}, "game-test"),
                                   ({"token": "", "enabled": True}, ""), ({"token": [], "enabled": True}, ""), ({}, "")]:
                api.atomic_write(path, json.dumps(data).encode())
                self.assertEqual(mapillaryinputs.read_profile_token(tmp), expected)

            api.atomic_write(path, b'{"token":"test","enabled":true}' + b" " * (32 * 1024))
            self.assertEqual(mapillaryinputs.read_profile_token(tmp), "")
            with mock.patch.object(api.getpass, "getpass", return_value="test"), mock.patch("builtins.print"):
                api.configure(tmp)
            self.assertEqual(mapillaryinputs.read_profile_token(tmp), "")
            self.assertIs(json.loads(path.read_bytes())["enabled"], False)

    def test_exact_classes_only_and_every_target_has_artwork(self):
        designs = json.loads((api.DATA / "commons.json").read_bytes())
        self.assertFalse(set(api.classes().values()) - designs.keys())
        self.assertEqual(len(set(api.classes().values())), 163)
        for value, code in (("information--bicycles-crossing--g1", "D-6a"),
                            ("information--end-of-built-up-area--g4", "D-43"),
                            ("warning--curve-left--g3", "A-2"),
                            ("warning--traffic-queues-likely--g5", "A-33"),
                            ("regulatory--no-right-turn--g3", "B-22"),
                            ("information--dead-end-left--g1", "D-4c"),
                            ("information--dead-end-right--g1", "D-4b"),
                            ("warning--pedestrians-crossing--g1", "A-16"),
                            ("warning--slippery-road-surface--g1", "A-15"),
                            ("regulatory--end-of-maximum-speed-limit-40--g2", "B-34-40"),
                            ("regulatory--end-of-maximum-speed-limit-50--g1", "B-34-50"),
                            ("information--minimum-speed-30--g1", "C-14-30"),
                            ("information--end-of-minimum-speed-30--g1", "C-15-30"),
                            ("regulatory--end-of-no-overtaking--g1", "B-27"),
                            ("complementary--except-bicycles--g1", "T-22")):
            self.assertEqual(api.mapillary_code(value), code, value)
        for value in (None, {}, "regulatory--maximum-speed-limit-25--g1",
                      "regulatory--maximum-speed-limit-50--g3", "regulatory--height-limit--g1",
                      "regulatory--weight-limit--g1", "regulatory--speed-limit-zone--g1",
                      "regulatory--end-of-maximum-speed-limit--g1", "regulatory--end-of-speed-limits--g1",
                      "regulatory--end-of-maximum-speed-limit-60--g1", "PL:B-33-30"):
            self.assertIsNone(api.mapillary_code(value), value)

    def test_all_designs_can_label_checked_mapillary_features(self):
        # Synthetic IDs and one fixture road exercise the mapping and Forest indices.
        # Model availability is mocked separately from the real geometry tests.
        designs = sorted(json.loads((api.DATA / "commons.json").read_bytes()))
        self.assertEqual(len(designs), 364)
        groups = guardrails.ALL_GROUPS + tuple(map(plsigns.group, designs)) + (plstock.POST,)
        self.assertEqual(len(groups), len(set(groups)))
        key = mapcells.cell_of(53.69, 17.56)
        lat, lon = key.center()
        frame = geodesy.EnuFrame(lat, lon)
        box = (-20., -20., 20., 20.)
        value = "regulatory--texts--g1"
        labels = {str(i): {"object_value": value, "traffic_sign": "PL:" + code}
                  for i, code in enumerate(designs, 1)}
        features = [feature(k, lon, lat, value) for k in labels]
        get = mock.Mock(return_value=SimpleNamespace(body=json.dumps({"data": features}).encode()))
        fetcher = SimpleNamespace(offline_flag=False, get=get)
        with (tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, BNGE_USER_DIR=tmp),
              mock.patch.object(api, "token", return_value="test"), mock.patch.object(api, "_retry_after", 0.),
              mock.patch.object(plsigns, "ON", True), mock.patch.object(plsigns, "index", return_value={}),
              mock.patch.object(plsigns, "live_cells", return_value=[key]),
              mock.patch.object(plsigns, "supported_codes", return_value=designs),
              mock.patch.object(guardrails, "polish_groups", return_value=groups)):
            path = Path(tmp, "settings", "beamngearth-mapillary-signs.json")
            api.atomic_write(path, json.dumps(labels).encode())
            rows = plsigns.tile_rows(frame, box, ROADS, None, tmp, fetcher)
            self.assertCountEqual([guardrails.groups_for(rows)[row[0]] for row in rows], map(plsigns.group, designs))
            with (mock.patch.object(api, "token", return_value=""),
                  mock.patch.object(api, "_reviewed_labels", side_effect=AssertionError("labels while offline"))):
                self.assertEqual(plsigns.tile_rows(frame, box, ROADS, None, tmp, fetcher), [])
            get.assert_called_once()

    def test_invalid_local_labels_leave_exact_matches_intact(self):
        value = "warning--curve-left--g3"
        with (tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, BNGE_USER_DIR=tmp),
              mock.patch.object(api, "snapshot", return_value=(("12", 20., 52., value),))):
            path = Path(tmp, "settings", "beamngearth-mapillary-signs.json")
            for entry in ("B-20", "PL:B-33-25", "PL:../A-2", None, ["PL:B-20"]):
                labels = {"12": {"object_value": value, "traffic_sign": entry},
                          "012": {"object_value": value, "traffic_sign": "PL:B-20"}}
                api.atomic_write(path, json.dumps(labels).encode())
                self.assertEqual(api.sign_rows(None, tmp, None), (("12", 20., 52., "A-2"),))
            for raw in (b"{", b"[]", b"{}" + b" " * api.MAX_LABEL_BYTES):
                api.atomic_write(path, raw)
                with self.assertLogs(api.log, "WARNING"):
                    self.assertEqual(api.sign_rows(None, tmp, None), (("12", 20., 52., "A-2"),))

    def test_reviewed_sign_is_scoped_to_feature_class_and_build(self):
        key = mapcells.cell_of(53.69, 17.56)
        lat, lon = key.center()
        frame = geodesy.EnuFrame(lat, lon)
        box = (-20., -20., 20., 20.)
        value = "regulatory--height-limit--g1"
        observations = [("1", lon, lat, value), ("2", lon, lat, value)]
        with (tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, BNGE_USER_DIR=tmp),
              mock.patch.object(api, "token", return_value="test"), mock.patch.object(plsigns, "ON", True),
              mock.patch.object(plsigns, "index", return_value={}), mock.patch.object(plsigns, "live_cells", return_value=[key]),
              mock.patch.object(api, "fetch_cell", return_value=observations), mock.patch.object(revisit, "ON", True),
              mock.patch.object(revisit, "SKIP", set())):
            path = Path(tmp, "settings", "beamngearth-mapillary-signs.json")
            md = SimpleNamespace(cache_dir=tmp, fetcher=object())
            def cache_key():
                return revisit.key("roadsg", *plsigns.cache_parts(frame, box, md=md))
            def render():
                return plsigns.tile_rows(frame, box, ROADS, None, tmp, md.fetcher)

            labels = {"1": {"traffic_sign": "PL:B-16-3.5m", "object_value": value},
                      "2": {"traffic_sign": "PL:B-16-3.5m", "object_value": "regulatory--width-limit--g1"}}
            api.atomic_write(path, json.dumps(labels).encode())
            with api.build_inputs():
                before = cache_key()
                self.assertTrue(revisit.store(tmp, "roadsg", before, {"tile": b"labelled"}))
                api.atomic_write(path, b"{}")
                rows = render()
                self.assertEqual([guardrails.polish_groups()[r[0]] for r in rows], ["pl_b_16_3_5m"])
            self.assertTrue(revisit.has(tmp, "roadsg", before))
            self.assertFalse(revisit.has(tmp, "roadsg", cache_key()))
            self.assertEqual(render(), [])
            for bad in (b"[]", b"{", b" " * (api.MAX_LABEL_BYTES + 1),
                        json.dumps({"1": {"traffic_sign": "PL:../missing", "object_value": value}}).encode()):
                api.atomic_write(path, bad)
                self.assertEqual(render(), [])

    def test_late_spawn_uses_startup_choice_until_server_restart(self):
        from concurrent.futures import ProcessPoolExecutor
        import multiprocessing
        import blockworker
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, BNGE_USER_DIR=tmp):
            path = Path(tmp, "settings", "beamngearth-mapillary.json")
            api.atomic_write(path, b'{"token":"first","enabled":true}')
            for initializer, saved, edited in ((blockworker.init, "first", ""), (blockworker.init_late, "", "second")):
                token = mapillaryinputs.read_profile_token(tmp)
                api.atomic_write(path, json.dumps({"token": edited, "enabled": True}).encode())
                with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"),
                                         initializer=initializer,
                                         initargs=(tmp, True, False, False, False, False, None, 20, False,
                                                   False, 0, None, False, "off", token)) as pool:
                    self.assertEqual(pool.submit(api.token).result(timeout=45), saved)

    def test_current_tile_only_and_offline_revisit(self):
        cell = mapcells.cell_of(53.69, 17.56)
        lat, lon = cell.center()
        known = feature("1", lon, lat, "regulatory--priority-road--g1")
        ambiguous = feature("2", lon, lat, "regulatory--weight-limit--g4")
        east = feature("3", lon+2, lat, "regulatory--priority-road--g1")
        calls = []
        def get(url, headers, max_bytes):
            calls.append(url)
            self.assertNotIn("private-test-token", url)
            self.assertEqual(headers["Authorization"], "OAuth private-test-token")
            params = parse_qs(urlparse(url).query)
            self.assertTrue({"images", "last_seen_at"} <= set(params["fields"][0].split(",")))
            np.testing.assert_allclose([float(v) for v in params["bbox"][0].split(",")], cell.bounds(), atol=1e-7)
            page = ({"data": [known, east], "paging": {"next": "https://unused.example/", "cursors": {"after": "page2"}}}
                    if "after" not in params else {"data": [known, ambiguous, None]})
            return SimpleNamespace(body=json.dumps(page).encode())
        fetcher = SimpleNamespace(get=get, offline_flag=False)
        box = (-20., -20., 20., 20.)
        def render(la, lo):
            return plsigns.tile_rows(geodesy.EnuFrame(la, lo), box, ROADS, lambda la, lo: np.zeros_like(la), tmp, fetcher)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(api, "token", return_value="private-test-token"), \
                mock.patch.object(plsigns, "index", return_value={}), mock.patch.object(plsigns, "ON", True):
            rows = render(lat, lon)
            self.assertEqual(len(rows), 1)
            self.assertEqual(len(calls), 2)
            self.assertEqual(rows, render(lat, lon))
            self.assertEqual(render(52.52, 13.4), [])
            self.assertEqual(render(52., 180.), [])
            fetcher.offline_flag = True
            self.now.return_value = NOW.replace(month=7)
            self.assertEqual(rows, render(lat, lon))
            with mock.patch.object(plsigns, "ON", False):
                self.assertEqual(render(lat, lon), [])
            self.assertEqual(len(calls), 2)

    def test_only_recent_multi_image_signs_pass_and_expire_on_a_warm_tile(self):
        key = mapcells.cell_of(53.69, 17.56)
        lat, lon = key.center()
        frame = geodesy.EnuFrame(lat, lon)
        box = (-20., -20., 20., 20.)
        base = feature("known", lon, lat, "regulatory--priority-road--g1")
        # Two years ago to the second, once in Graph format and once as epoch milliseconds.
        edge = NOW.replace(year=2024)
        features = [dict(base, id="a", last_seen_at="2024-06-10T14:00:00+0200"),
                    dict(base, id="b", last_seen_at=int(edge.timestamp()) * 1000, images=[1, "2", 3])]
        for i, bad in enumerate([{"images": ["1", 1, 2]}, {"images": [1, 2, True, "", {}]},
                                 {"images": None}, {"last_seen_at": None}, {"last_seen_at": "bad"},
                                 {"last_seen_at": "2024-06-10T11:59:59Z"},
                                 {"last_seen_at": "2026-06-10T12:00:01Z"}]):
            features.append(dict(base, id=str(i), **bad))
        get = mock.Mock(return_value=SimpleNamespace(body=json.dumps({"data": features}).encode()))
        fetcher = SimpleNamespace(offline_flag=False, get=get)
        with (tempfile.TemporaryDirectory() as tmp, mock.patch.object(api, "token", return_value="test"),
              mock.patch.object(api, "_retry_after", 0.), mock.patch.object(plsigns, "ON", True),
              mock.patch.object(plsigns, "live_cells", return_value=[key]), mock.patch.object(revisit, "ON", True),
              mock.patch.object(revisit, "SKIP", set())):
            md = SimpleNamespace(cache_dir=tmp, fetcher=fetcher)

            def tile_key():
                return revisit.key("roadsg", *plsigns.cache_parts(frame, box, md=md))

            with api.build_inputs():
                before = tile_key()
                self.assertEqual([r[0] for r in api.snapshot(key, tmp, fetcher)], ["a", "b"])
                self.assertTrue(revisit.store(tmp, "roadsg", before, {"tile": b"observed"}))
                self.now.return_value = NOW.replace(second=1)
                self.assertEqual(tile_key(), before)  # the time and observations are pinned together
            fetcher.offline_flag = True
            self.assertTrue(revisit.has(tmp, "roadsg", before))
            self.assertEqual(api.snapshot(key, tmp, fetcher), ())
            self.assertFalse(revisit.has(tmp, "roadsg", tile_key()))
            self.now.return_value = NOW
            self.assertEqual(tile_key(), before)
            with mock.patch.object(api, "token", return_value=""):
                self.assertFalse(revisit.has(tmp, "roadsg", tile_key()))
                self.assertEqual(api.snapshot(key, tmp, fetcher), ())
            get.assert_called_once()

    def test_legacy_and_unverified_saved_observations_cannot_supply_a_sign(self):
        key = mapcells.cell_of(53.69, 17.56)
        fetcher = SimpleNamespace(offline_flag=True, get=mock.Mock(side_effect=AssertionError))
        row = ["example", 17.56, 53.69, "regulatory--priority-road--g1"]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(api, "token", return_value="test"):
            for folder, records in (("pl-mapillary-v1", [row]), (api.CELL_SOURCE, [row]),
                                    (api.CELL_SOURCE, [row + [NOW.isoformat(), 2], row + [None, 4]])):
                path = Path(tmp, folder, str(key.z), str(key.x), f"{key.y}.json")
                api.atomic_write(path, json.dumps({"epoch": "2026-06", "rows": records}).encode())
                self.assertEqual(api.snapshot(key, tmp, fetcher), ())

    def test_key_and_placement_share_cell_snapshot(self):
        lat, lon = 53.69, 17.56
        frame = geodesy.EnuFrame(lat, lon)
        box = (-20., -20., 20., 20.)
        key = mapcells.cell_of(lat, lon)
        first = [["one", lon, lat, "regulatory--maximum-speed-limit-50--g1"]]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(api, "token", return_value="test"), \
                mock.patch.object(plsigns, "ON", True), mock.patch.object(plsigns, "index", return_value={}), \
                mock.patch.object(plsigns, "live_cells", return_value=[key]), \
                mock.patch.object(api, "fetch_cell", side_effect=[first, []]) as fetch:
            md = SimpleNamespace(cache_dir=tmp, fetcher=object())
            with api.build_inputs():
                before = plsigns.cache_parts(frame, box, md=md)
                with api.build_inputs():
                    self.assertEqual(len(plsigns.tile_rows(frame, box, ROADS, None, tmp, md.fetcher)), 1)
                fetch.assert_called_once()
            with api.build_inputs():
                self.assertNotEqual(plsigns.cache_parts(frame, box, md=md), before)
                self.assertEqual(plsigns.tile_rows(frame, box, ROADS, None, tmp, md.fetcher), [])

    def test_request_budget_covers_subdivision_pagination_and_next_cell(self):
        key = mapcells.cell_of(53.69, 17.56)
        neighbour = mapcells.cell_of(53.69, 17.6)
        self.assertNotEqual(key, neighbour)
        lat, lon = key.center()
        old = [["saved", lon, lat, "regulatory--maximum-speed-limit-50--g1"]]
        pages = [
            {"data": [None] * 1000},  # split the original area
            {"data": [], "paging": {"next": "yes", "cursors": {"after": "one"}}},
            {"data": [], "paging": {"next": "yes", "cursors": {"after": "two"}}},
        ]
        get = mock.Mock(side_effect=[SimpleNamespace(body=json.dumps(page).encode()) for page in pages])
        fetcher = SimpleNamespace(offline_flag=False, get=get)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(api, "TILE_MAX_REQUESTS", 3), \
                mock.patch.object(api, "_retry_after", 0.), mock.patch.object(api, "token", return_value="test"):
            saved = Path(tmp, api.CELL_SOURCE, str(key.z), str(key.x), f"{key.y}.json")
            api.atomic_write(saved, json.dumps({"epoch": "old", "rows": [old[0] + [NOW.isoformat(), 3]]}).encode())
            with api.build_inputs(), revisit.scope() as initial:
                self.assertEqual(api.snapshot(key, tmp, fetcher), tuple(map(tuple, old)))
                self.assertEqual(api.snapshot(neighbour, tmp, fetcher), ())
                with revisit.scope() as replay:
                    self.assertEqual(api.snapshot(key, tmp, fetcher), tuple(map(tuple, old)))
            self.assertEqual(get.call_count, 3)
            self.assertEqual(api._saved_cell(saved, NOW), ("old", old))
            self.assertGreater(initial.n, 0)
            self.assertEqual(replay.n, 1)

    def test_row_budget_counts_unusable_rows_in_all_cells(self):
        a = mapcells.cell_of(53.69, 17.56)
        b = mapcells.cell_of(53.69, 17.6)
        fetcher = SimpleNamespace(offline_flag=False, get=mock.Mock(
            return_value=SimpleNamespace(body=b'{"data":[null,null]}')))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(api, "TILE_MAX_ROWS", 3), \
                mock.patch.object(api, "_retry_after", 0.), mock.patch.object(api, "token", return_value="test"), \
                api.build_inputs(), revisit.scope() as reads:
            self.assertEqual(api.snapshot(a, tmp, fetcher), ())
            self.assertEqual(api.snapshot(b, tmp, fetcher), ())
            self.assertEqual(reads.n, 1)
            self.assertEqual(fetcher.get.call_count, 2)
            self.assertTrue(Path(tmp, api.CELL_SOURCE, str(a.z), str(a.x), f"{a.y}.json").exists())
            self.assertFalse(Path(tmp, api.CELL_SOURCE, str(b.z), str(b.x), f"{b.y}.json").exists())

    def test_deadline_is_shared_by_the_cells_and_checked_before_publication(self):
        a = mapcells.cell_of(53.69, 17.56)
        b = mapcells.cell_of(53.69, 17.6)
        now = time.monotonic()

        def get(*args, **kwargs):
            nonlocal now
            now += 1.5
            return SimpleNamespace(body=b'{"data":[]}')

        fetcher = SimpleNamespace(offline_flag=False, get=mock.Mock(side_effect=get))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(api, "TILE_MAX_SECONDS", 2.), \
                mock.patch.object(api, "_retry_after", 0.), mock.patch.object(api, "token", return_value="test"), \
                mock.patch.object(time, "monotonic", side_effect=lambda: now), api.build_inputs(), revisit.scope() as reads:
            self.assertEqual(api.snapshot(a, tmp, fetcher), ())
            self.assertEqual(api.snapshot(b, tmp, fetcher), ())
            self.assertEqual(reads.n, 1)
            self.assertEqual(fetcher.get.call_count, 2)
            self.assertTrue(Path(tmp, api.CELL_SOURCE, str(a.z), str(a.x), f"{a.y}.json").exists())
            self.assertFalse(Path(tmp, api.CELL_SOURCE, str(b.z), str(b.x), f"{b.y}.json").exists())

    def test_speed_mesh_follows_road_rows_for_either_fetch_order(self):
        frame = geodesy.EnuFrame(53.69, 17.56)
        lat, lon, _ = frame.enu_to_geodetic(3., 5., 0.)
        key = mapcells.cell_of(lat, lon)
        observed = feature("mapped", lon, lat, "regulatory--maximum-speed-limit-50--g1")
        ok = SimpleNamespace(body=json.dumps({"data": [observed]}).encode())
        stop = OSError("Mapillary unavailable")
        context = SimpleNamespace(around=lambda *a: [])
        highway = SimpleNamespace(context=lambda *a: context)
        # A west-shoulder observation on a two-way road faces the southbound traffic.
        roads = [("way", SimpleNamespace(width=6., oneway=False), [[7., -50.], [7., 50.]])]
        generated = np.array([[3., 3., 0., -1., 50., 0., 3., 3., 1., 0., 0., speedsigns.RANK["residential"]]])
        with mock.patch.object(plsigns, "ON", True), mock.patch.object(plsigns, "index", return_value={}), \
                mock.patch.object(plsigns, "live_cells", return_value=[key]), mock.patch.object(api, "token", return_value="test"), \
                mock.patch.object(signstream, "_german", return_value=False), mock.patch.object(signstream, "WORLD", False), \
                mock.patch.object(signstream.signstates, "states", return_value=np.array([""])), \
                mock.patch.object(signstream.roads, "bridge_specs", return_value=[]), \
                mock.patch.object(signstream, "_optional", return_value=(None, {})), \
                mock.patch.object(signstream, "_rsigns", return_value=None), \
                mock.patch.object(speedsigns, "place", return_value=generated), \
                mock.patch.object(signstream, "write_tile") as write:
            for first, second in ((stop, ok), (ok, stop)):
                with self.subTest(road_fetch=first is ok), tempfile.TemporaryDirectory() as tmp, \
                        mock.patch.object(api, "_retry_after", 0.), mock.patch("euguardrails.enabled", return_value=False):
                    fetcher = SimpleNamespace(offline_flag=False, get=mock.Mock(side_effect=[first, second]))
                    md = SimpleNamespace(highway_signs=highway, cache_dir=tmp, fetcher=fetcher)
                    rows = plsigns.tile_rows(frame, (0., 0., 256., 256.), roads, None, tmp, fetcher)
                    if first is ok:
                        self.assertEqual(abs(rows[0][4]), 180.)
                    replacements = plstock.published_rows({"guardrails": {
                        "items": rows, "groups": guardrails.groups_for(rows)}})
                    self.assertEqual(bool(replacements), first is ok)
                    signstream.build_tile(md, frame, 1, 0, 0, lambda la, lo: np.zeros_like(la), tmp, "/test",
                                          mph=False, country="PL", rsigns=True, replacements=replacements)
                    mesh = write.call_args.args[5][3]
                    if first is ok:
                        self.assertIsNone(mesh)
                    else:
                        self.assertIn("pl_b_33_50", mesh[3])
                    self.assertEqual(fetcher.get.call_count, 1)

    def test_verified_extra_model_is_available_after_preparation(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            user = Path(tmp)
            data = user / "data"
            data.mkdir()
            real = json.loads((api.DATA / "commons.json").read_bytes())["D-1"]
            (data / "commons.json").write_text(json.dumps({"D-1": real}))
            (data / "catalog.json").write_text("[]")
            (data / "mapillary.json").write_text("[]")
            originals = user / "originals"
            originals.mkdir()
            raw = (ROOT / "tools/sign_art/pl/D-1.svg").read_bytes()
            source = originals / "PL_road_sign_D-1.svg"
            source.write_bytes(raw)
            with mock.patch.object(api, "DATA", data), mock.patch.object(plsigns, "DATA", data), \
                    mock.patch.object(api, "classes", return_value={}), mock.patch.dict(os.environ, BNGE_USER_DIR=tmp), \
                    mock.patch.object(plsignart, "download", side_effect=AssertionError):
                self.addCleanup(plsigns.supported_codes.cache_clear)
                plsigns.supported_codes.cache_clear()
                self.assertNotIn("D-1", plsigns.supported_codes())
                plsignart.prepare(user, originals)
                root = plsignart.folder(user)
                self.assertEqual(raw, (root / "D-1.svg").read_bytes())
                self.assertTrue((root / "pl_d_1_plate.dae").is_file())
                with Image.open(root / "pl_d_1_face_256.dds") as face:
                    self.assertEqual(face.size, (256, 256))
                self.assertIn("pl_d_1", json.loads((root / "extra.materials.json").read_bytes()))
                (root / "extra.materials.json").write_text("{}")
                plsignart.prepare(user, originals)
                stages = json.loads((root / "extra.materials.json").read_bytes())["pl_d_1"]["Stages"]
                self.assertEqual(stages[0]["retroreflectivity"], 0.35)
                plsigns.supported_codes.cache_clear()
                self.assertIn("D-1", plsigns.supported_codes())
