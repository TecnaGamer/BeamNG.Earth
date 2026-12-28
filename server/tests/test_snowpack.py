"""Exercise the BSNP reader through the earthfast Python bindings."""
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.append(str(Path(__file__).resolve().parents[1]))
import fast
import cdn
import netfetch
import pagesdata
import revisit
import roadstate
import snow
import snowcover
import snowfield
import snowpack


BINDINGS = ("snowpack_sample", "snowpack_index", "snowpack_pick", "snowpack_manifest", "snowpack_shard",
            "snowpack_shard_of", "snowpack_lat_e2", "snowpack_selftest")
MISSING_BINDINGS = [name for name in BINDINGS if not callable(getattr(fast._ef, name, None))]
MISSING_BINDINGS.extend(f"SnowShard.{name}" for name in ("point", "road_levels")
                        if not callable(getattr(getattr(fast._ef, "SnowShard", None), name, None)))


class RequiredSnowpackTest(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("BNE_REQUIRE_SNOWPACK") == "1", "set BNE_REQUIRE_SNOWPACK=1 to require bindings")
    def test_bindings_present(self):
        self.assertGreaterEqual(getattr(fast._ef, "VERSION", 0), snowpack.NATIVE)
        self.assertEqual(MISSING_BINDINGS, [], "required earthfast snowpack bindings are missing")


@unittest.skipIf(MISSING_BINDINGS, "earthfast lacks bindings: " + ", ".join(MISSING_BINDINGS))
class SnowpackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ef = fast._ef
        cls.file, cls.manifest, cls.index = cls.ef.snowpack_sample(1, 6)
        cls.entry, = cls.ef.snowpack_index(cls.index)
        cls.h0, cls.hours, _, _, refs = cls.ef.snowpack_manifest(cls.manifest, cls.entry)
        cls.ref, = refs

    def test_roundtrip(self):
        ef = self.ef
        inventory = json.dumps(json.loads(self.manifest)["shards"], sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(self.entry[0].split("-")[1], hashlib.sha256(inventory).hexdigest()[:12])
        self.assertEqual(ef.snowpack_pick(self.index, self.h0), self.entry)
        shard = ef.snowpack_shard(self.file, *self.ref, self.h0, self.hours)
        self.assertEqual((shard.x, shard.y, shard.h0, shard.hours), (*self.ref[:2], self.entry[1], 36))
        cells = shard.cells()
        self.assertEqual(len(cells), 6)
        self.assertEqual(cells, sorted(set(cells), key=lambda c: (c[1], c[0])))
        for ci, cj in cells:
            self.assertEqual(ef.snowpack_shard_of(ci, cj), self.ref[:2])
            self.assertEqual(len(shard.forcing(ci, cj)), self.hours + 6)
            self.assertIsNone(shard.roads(ci, cj, 0, self.hours))
            self.assertEqual(len(shard.roads(ci, cj, 0, self.hours - 1)), 10)

    def test_decoded_look_contributes_to_key(self):
        shard = self.ef.snowpack_shard(self.file, *self.ref, self.h0, self.hours)

        def texture_key(cell, h):
            tables = {}
            for coords in shard.cells():
                look = shard.look(*coords, h)
                if look:
                    tables[coords] = snowcover.Table(look, (0,) * 5)
            field = snowcover.Field(cells=tables)
            with patch.multiple(snowcover, ON=True, MODE="real", _provider=lambda *box: field,
                                _provider_climate=False, _packs=None):
                return snowcover.key_parts(snowcover.spec_for_box(*snowfield.cell_box(*cell)))

        # The sample's northeast corner has no covered neighbours. Its cell at (1144, 219)
        # has cover at both hours and changes its visible table at hour 20.
        absent = (1151, 208)
        covered = (1144, 219)
        self.assertIsNone(shard.look(*absent, 0))
        self.assertEqual(texture_key(absent, 0), ())
        initial = texture_key(covered, 0)
        later = texture_key(covered, 20)
        self.assertTrue(initial and later)
        self.assertNotEqual(initial, later)

    def test_rejects_invalid_shards(self):
        x, y, size, digest = self.ref
        corrupt = b'X' + self.file[1:]
        truncated = self.file[:-1]
        # Match the damaged files' outer metadata so these cases reach the codec.
        for name, data, length, sha in (
            ("magic", corrupt, size, hashlib.sha256(corrupt).hexdigest()),
            ("truncated", truncated, len(truncated), hashlib.sha256(truncated).hexdigest()),
            ("sha", self.file, size, ("0" if digest[0] != "0" else "1") + digest[1:]),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.ef.snowpack_shard(data, x, y, length, sha, self.h0, self.hours)

    def test_latitude_matches_snowfield(self):
        for cj in range(720):
            south = snowfield.cell_box(0, cj)[0]
            self.assertEqual(self.ef.snowpack_lat_e2(cj), round((south + 0.125) * 100), cj)

    def test_selftest_golden(self):
        # (6581596832940474639 until 712: the sample's roads start by the live replays' rule, snowpack.rs cold_roads)
        self.assertEqual(self.ef.snowpack_selftest(1, 6), 3874082706092066711)


class OffTest(unittest.TestCase):
    def test_absent_and_disabled_switches_make_no_requests(self):
        with tempfile.TemporaryDirectory() as cache, patch.dict(os.environ), \
                patch.multiple(snow, ON=True, WINTER=True, MODE="real", WET_ROADS=False), \
                patch.multiple(snowcover, ON=True, _provider=None, _provider_climate=False), \
                patch.multiple(snowfield, ON=False), patch.object(roadstate, "FIELD", None), \
                patch.object(snow.weather, "fetch_hourly") as hourly:
            os.environ.pop("BNGE_SNOWPACK", None)

            def get(url, **kwargs):
                self.assertEqual(url, cdn.SWITCH_URL)
                return SimpleNamespace(body=b"{}")

            net = SimpleNamespace(get=get)
            self.assertIsNone(snow.load_pack(net, cache))
            switch = Path(cache) / "cdn" / "cdn.json"
            for setting in ({}, {"snowpack": {"enabled": False, "version": "v1"}}):
                switch.write_text(json.dumps(setting), encoding="utf-8")
                self.assertIsNone(snow.load_pack(net, cache))
                svc = snow.make(None, net, cache, None)
                self.assertTrue(svc.winter)
                self.assertEqual(svc.window, snow.WINDOW_WINTER)
                self.assertIsNone(svc.field)
                self.assertFalse((Path(cache) / "snowpack").exists())
            hourly.assert_not_called()
            self.assertIs(svc.fetch(10, 20, *svc.window), hourly.return_value)
            hourly.assert_called_once_with(10, 20, *snow.WINDOW_WINTER, net=net)
            self.assertIn("BNGE_SNOWPACK", revisit.NOT_SWITCHES)
            self.assertFalse(revisit.keyed_env("BNGE_SNOWPACK"))

    def test_stale_cdn_switch_is_refreshed_before_opening_pack(self):
        with tempfile.TemporaryDirectory() as cache, patch.dict(os.environ, {"BNGE_SNOWPACK": ""}), \
                patch.dict(cdn._refresh, {"backoff": netfetch.Backoff(1, 5)}):
            switch = Path(cache) / "cdn" / "cdn.json"
            switch.parent.mkdir()
            switch.write_text('{"snowpack":{"enabled":true,"version":"v1"}}', encoding="utf-8")
            stale = time.time() - cdn.SWITCH_TTL_S - 1
            os.utime(switch, (stale, stale))
            requested = []

            def get(url, **kwargs):
                requested.append(url)
                return SimpleNamespace(body=b'{"snowpack":{"enabled":false}}')

            self.assertIsNone(snowpack.open_pack(SimpleNamespace(get=get), cache))
            self.assertEqual(requested, [cdn.SWITCH_URL])

    def test_local_road_state_requires_winter(self):
        with patch.multiple(snow, ON=True, WINTER=False, MODE="real", WET_ROADS=True), \
                patch.multiple(roadstate, SWITCH=True, FIELD=None), patch.dict(os.environ, {"BNGE_SNOWPACK": "off"}):
            self.assertIsNone(snow.load_pack(None, "."))
            self.assertFalse(roadstate.enabled())
            svc = snow.make(None, None, ".", None)
            self.assertFalse(svc.winter)
            self.assertEqual(svc.window, snow.WINDOW_WET)

    def test_boolean_overrides_warn_instead_of_selecting_a_pack(self):
        with tempfile.TemporaryDirectory() as cache:
            for override in ("on", "1", "true"):
                with self.subTest(override=override), patch.dict(os.environ, {"BNGE_SNOWPACK": override}), \
                        self.assertLogs(snowpack.log, "WARNING") as logged:
                    self.assertIsNone(snowpack.open_pack(None, cache))
                self.assertIn("directory containing index.json", logged.output[0])

    def test_unsupported_configured_version_logs_once(self):
        with tempfile.TemporaryDirectory() as cache, patch.dict(os.environ, {"BNGE_SNOWPACK": "v2"}), \
                self.assertLogs(snowpack.log, "WARNING") as logged:
            self.assertIsNone(snowpack.open_pack(None, cache))
        self.assertEqual(len(logged.records), 1)

    def test_experimental_local_snow_names_stage_a(self):
        import experimental
        self.assertEqual(experimental.env_for({"expWinter": True, "expLocalSnow": True})["BNE_LOCAL_WEATHER"],
                         "snowfield=om")
        for spelling in ("snowfield=om", "snowfield"):
            subprocess.run([sys.executable, "-c", "import snowfield; assert snowfield.ON"],
                           cwd=Path(__file__).resolve().parents[1],
                           env={**os.environ, "BNE_LOCAL_WEATHER": spelling}, check=True)

    def test_planning_imports_do_not_load_pack_reader(self):
        code = ("import sys; import plancache, decisions, mapdata; "
                "assert 'snowpack' not in sys.modules")
        subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                       env={**os.environ, "BNGE_SNOWPACK": "v1"}, check=True)


@unittest.skipIf(MISSING_BINDINGS, "earthfast lacks the pack reader bindings")
class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = str(self.root / "cache")
        self.local = self.root / "local"
        self.local.mkdir()
        self.enterContext(patch.dict(os.environ, {"BNGE_SNOWPACK": str(self.local)}))
        self.enterContext(patch.multiple(snow, ON=True, WINTER=True, MODE="real", WET_ROADS=False))
        self.enterContext(patch.multiple(snowcover, ON=True, MODE="real", _provider=None,
                                         _provider_climate=False, _packs=None))
        self.enterContext(patch.object(snow.weather, "fetch_hourly", side_effect=AssertionError("Open-Meteo blocked")))
        self.enterContext(patch.object(snowfield, "ON", True))
        self.enterContext(patch.object(snowfield, "make", side_effect=AssertionError("stage A was selected")))
        self.net = SimpleNamespace(get=lambda *a, **kw: self.fail("local pack used the network"))
        self.ef = fast._ef
        self.entry, self.ref, self.file, self.manifest, self.index = self.write_build(1, 6)
        self.h0, self.hours = self.entry[1:3]
        self.now = (self.h0 + 20) * 3600
        pagesdata.start_session(self.cache)
        self.addCleanup(pagesdata.session_reset)

    def write_build(self, seed, cells, h0=None):
        file, manifest, index = self.ef.snowpack_sample(seed, cells, h0)
        entry, = self.ef.snowpack_index(index)
        _, _, _, _, (ref,) = self.ef.snowpack_manifest(manifest, entry)
        x, y = ref[:2]
        path = self.local / entry[0] / str(x) / f"{y}.bsp"
        path.parent.mkdir(parents=True)
        path.write_bytes(file)
        (self.local / entry[0] / "manifest.json").write_bytes(manifest)
        (self.local / "index.json").write_bytes(index)
        return entry, ref, file, manifest, index

    def open(self):
        return snowpack.open_pack(self.net, self.cache, clock=lambda: self.now)

    @staticmethod
    def point(cell):
        s, w, n, e = snowfield.cell_box(*cell)
        return (s + n) * 0.5, (w + e) * 0.5

    def test_local_pack_serves_s1_and_replays_point_and_l1_with_open_meteo_blocked(self):
        pack = self.open()
        self.assertIsNotNone(pack)
        shard = pack.shard(self.ref[:2])
        ci, cj = 1144, 219
        lat, lon = self.point((ci, cj))
        svc = snow.make(None, self.net, self.cache, pack)
        invalidations = []
        server = SimpleNamespace(snow_changed=lambda **kw: invalidations.append(kw["cells"]))
        svc._publish(server, svc.field, svc.field.anchor(lat, lon))
        field = svc.provider(-90, -180, 90, 180)
        expected = {cell: snowcover.Table(tuple(map(tuple, shard.look(*cell, 20))), snowcover.NO_ROAD)
                    for cell in shard.cells() if shard.look(*cell, 20) is not None}
        self.assertEqual(field.cells, expected)
        self.assertEqual(invalidations, [sorted(expected)])
        box = snowfield.cell_box(ci, cj)
        packed_key = snowcover.key_parts(snowcover.spec_for_box(*box))
        with patch.object(snowcover, "_provider", lambda *box: snowcover.Field(cells=expected)):
            self.assertEqual(snowcover.key_parts(snowcover.spec_for_box(*box)), packed_key)
        self.assertTrue(packed_key)
        # (the pack knows no lake ice: its rows of six columns are open lakes)
        self.assertFalse(snowcover._window(field, *box)[4][:, :, snowcover.S1_SNOW_COLS:].any())
        self.assertFalse(snowcover.key_parts(snowcover.spec_for_box(*snowfield.cell_box(1151, 208))))

        _, _, _, k_lo, rows, *_ = shard.info(ci, cj)
        z = (k_lo + rows // 2) * 150
        raw = {}
        msg = svc.get(lat, lon, z, raw=raw)
        self.assertEqual((msg["src"], msg["t"]), ("pack", self.now))
        self.assertEqual(raw["conds"], [r[0] for r in shard.roads(ci, cj, rows // 2, 20)[:5]])
        self.assertEqual(svc.get(lat, lon, z, prev_bin=6), msg)
        self.assertEqual(svc.get(*self.point((1151, 208)), z)["ground"][:3], [0, 0, 0])

        rs = roadstate.RoadState(svc, None)
        key = ((ci, cj), z // 25, -1, 1000)
        rs.sites = {(0, 0): key}
        want, = shard.road_levels(ci, cj, 20, [key[1:]])
        self.assertEqual(rs._outputs(rs.sites, self.now), {key: want})
        self.assertIn((key, (pack.identity, 20)), rs.keys)
        self.assertEqual(rs._outputs(rs.sites, self.now), {key: want})
        self.assertEqual(rs.stats["evals"], 1)

    def test_new_index_is_inert_in_all_workers_until_next_session(self):
        pack = self.open()
        svc = snow.make(None, self.net, self.cache, pack)
        lat, lon = self.point((1144, 219))
        svc.field.publish(svc.field.anchor(lat, lon))
        key = snowcover.key_parts(snowcover.spec_for_box(*snowfield.cell_box(1144, 219)))
        msg = svc.get(lat, lon, 2800)
        newer, _, _, _, new_index = self.write_build(1, 6, self.h0 + 6)
        combined = json.loads(new_index)
        combined["builds"] = json.loads(self.index)["builds"] + combined["builds"]
        (self.local / "index.json").write_text(json.dumps(combined), encoding="utf-8")
        pagesdata.session_reset()  # emulate another process reading the on-disk decision
        self.assertEqual(self.open().build, self.entry[0])
        self.assertEqual(svc.get(lat, lon, 2800), msg)
        self.assertEqual(snowcover.key_parts(snowcover.spec_for_box(*snowfield.cell_box(1144, 219))), key)
        pagesdata.start_session(self.cache)
        self.assertEqual(self.open().build, newer[0])

    def test_cdn_requests_anchor_first_and_offline_holds_only_the_same_cell(self):
        x, y = self.ref[:2]
        rel = f"{self.entry[0]}/{x}/{y}.bsp"
        resources = {"index.json": self.index, f"{self.entry[0]}/manifest.json": self.manifest, rel: self.file}
        requests = []

        def get(url, **kw):
            self.assertTrue(url.startswith("https://"))
            name = url.split("/snowpack/v1/")[1]
            requests.append((name, kw["kind"], kw["max_bytes"]))
            return SimpleNamespace(body=resources[name])

        self.net = SimpleNamespace(get=get)
        switch = Path(self.cache) / "cdn" / "cdn.json"
        switch.parent.mkdir()
        switch.write_text('{"snowpack":{"enabled":true,"version":"v1"}}', encoding="utf-8")
        with patch.dict(os.environ, {"BNGE_SNOWPACK": ""}):
            pack = self.open()
            svc = snow.make(None, self.net, self.cache, pack)
            lat, lon = self.point((1144, 219))
            svc.field.publish(svc.field.anchor(lat, lon))
            self.assertEqual(requests, [("index.json", "demand", 64 << 10),
                                        (f"{self.entry[0]}/manifest.json", "demand", len(self.manifest)),
                                        (rel, "urgent", len(self.file))])
            pagesdata.start_session(self.cache)
            self.net = SimpleNamespace(offline_flag=True, get=lambda *a, **k: self.fail("offline requested data"))
            self.now = (self.h0 + self.hours + 23) * 3600
            held = self.open()
            self.assertEqual(held.hour(), self.hours - 1)
            svc = snow.make(None, self.net, self.cache, held)
            self.assertEqual(svc.get(lat, lon, 2800)["t"], (self.h0 + self.hours - 1) * 3600)
            self.assertEqual(svc.get(*self.point((43, 57)), 2800)["ground"][:3], [0, 0, 0])
            svc.field.publish(svc.field.anchor(lat, lon))
            self.assertIsNotNone(svc.provider(-90, -180, 90, 180))
            self.now += 3600
            self.assertIsNone(held.hour())
            self.assertIsNone(svc.provider(-90, -180, 90, 180))
            svc.field.publish(svc.field.update(lat, lon, "near"))
            self.assertIsNone(svc.field.provider(-90, -180, 90, 180))
            self.assertEqual(svc.get(lat, lon, 2800)["ground"][:3], [0, 0, 0])
            pagesdata.start_session(self.cache)
            self.assertIsNone(self.open())

    def test_manifest_before_schema_and_shard_before_inflate(self):
        manifest = self.local / self.entry[0] / "manifest.json"
        manifest.write_bytes(b"X" + self.manifest[1:])
        with self.assertLogs(snowpack.log, "WARNING") as logged:
            self.assertIsNone(self.open())
        self.assertEqual(len(logged.records), 1)
        self.assertIn("manifest SHA-256", logged.output[0])
        manifest.write_bytes(self.manifest)
        pagesdata.start_session(self.cache)
        pack = self.open()
        x, y = self.ref[:2]
        (self.local / self.entry[0] / str(x) / f"{y}.bsp").write_bytes(b"X" + self.file[1:])
        with self.assertLogs(snowpack.log, "WARNING") as logged:
            self.assertIsNone(pack.shard((x, y), "urgent"))
            self.assertIsNone(pack.shard((x, y), "urgent"))
        self.assertEqual(len(logged.records), 1)
        self.assertIn("shard SHA-256", logged.output[0])

    def test_shard_integrity_retries_and_verified_schema_is_permanent(self):
        pack = self.open()
        key = self.ref[:2]
        corrupt = b"X" + self.file[1:]
        with patch.object(pack, "_get", side_effect=(corrupt, self.file)) as get:
            self.assertIsNotNone(pack.shard(key))
            self.assertEqual(get.call_count, 2)
            self.assertAlmostEqual(get.call_args.kwargs["timeout"], 5 + len(self.file) / 100_000)

        pagesdata.start_session(self.cache)
        pack = self.open()
        with patch.object(pack, "_get", return_value=corrupt) as get, self.assertLogs(snowpack.log, "WARNING"):
            self.assertIsNone(pack.shard(key))
            self.assertEqual(get.call_count, 2)
            self.assertTrue(pack.retryable(key))

        pack.failed.clear()
        pack.refs[key] = (*self.ref[:3], hashlib.sha256(corrupt).hexdigest())
        with patch.object(pack, "_get", return_value=corrupt) as get, self.assertLogs(snowpack.log, "WARNING"):
            pack.warned.clear()
            self.assertIsNone(pack.shard(key))
            self.assertIsNone(pack.shard(key))
            self.assertEqual(get.call_count, 1)
            self.assertFalse(pack.retryable(key))

    def test_binding_panic_releases_shard_waiters(self):
        panic = type("PanicException", (BaseException,), {"__module__": "pyo3_runtime"})
        pack = self.open()
        pack.ef = SimpleNamespace(snowpack_shard=lambda *args: self.raise_error(panic("injected panic")))
        key = self.ref[:2]
        with self.assertLogs(snowpack.log, "WARNING") as logged:
            self.assertIsNone(pack.shard(key))
        self.assertIn("injected panic", logged.output[0])
        self.assertFalse(pack.retryable(key))
        self.assertEqual(pack.inflight, {})
        with self.assertRaises(KeyboardInterrupt):
            snowpack.native_call(self.raise_error, KeyboardInterrupt())

    def test_native_replay_panic_evicts_shard_for_all_consumers(self):
        panic = type("PanicException", (BaseException,), {"__module__": "pyo3_runtime"})
        key = self.ref[:2]
        cell = (1144, 219)
        lat, lon = self.point(cell)
        site = (cell, 0, -1, 1000)
        for method in ("look", "point", "road_levels"):
            with self.subTest(method=method):
                pack = self.open()
                svc = snow.make(None, self.net, self.cache, pack)
                state = roadstate.RoadState(svc, None)
                raw = {}
                use_shard = {
                    "look": lambda: svc.field._read(key, 20, "demand"),
                    "point": lambda: svc.get(lat, lon, 2800, raw=raw),
                    "road_levels": lambda: state._outputs({(0, 0): site}, self.now),
                }
                replay = Mock(side_effect=panic("injected replay panic"))
                shard = SimpleNamespace(decoded_bytes=1024, cells=lambda: [cell], info=lambda *args: (0,) * 6)
                setattr(shard, method, replay)
                with patch.object(pack, "_load_shard", return_value=shard) as load:
                    self.assertIs(pack.shard(key), shard)
                    self.assertEqual(pack.decoded_bytes, 1024)
                    with self.assertLogs(snowpack.log, "WARNING") as logged:
                        first = use_shard[method]()
                        self.assertEqual(use_shard[method](), first)
                    self.assertEqual(len(logged.records), 1)
                    self.assertIn("injected replay panic", logged.output[0])
                    if method == "point":
                        self.assertFalse(raw["pack_pending"])
                    self.assertNotIn(key, pack.decoded)
                    self.assertEqual(pack.decoded_bytes, 0)
                    self.assertEqual(pack.failed[key], float("inf"))
                    self.assertIsNone(pack.shard(key))
                    replay.assert_called_once()
                    load.assert_called_once()

    @staticmethod
    def raise_error(error):
        raise error

    def test_online_hold_fetches_manifest_from_fresh_or_saved_index(self):
        resources = {"index.json": self.index, f"{self.entry[0]}/manifest.json": self.manifest}
        requested = []

        def get(url, **kwargs):
            rel = url.split("/snowpack/v1/")[1]
            requested.append(rel)
            if rel not in resources:
                raise netfetch.Offline("injected index fetch failure")
            return SimpleNamespace(body=resources[rel])

        self.net = SimpleNamespace(get=get)
        self.now = (self.h0 + self.hours + 12) * 3600
        with patch.dict(os.environ, {"BNGE_SNOWPACK": "v1"}):
            pack = self.open()
            self.assertEqual(pack.hour(), self.hours - 1)
            self.assertEqual(requested, list(resources))
            (pack.cache / pack.build / f"{self.entry[-1]}.json").unlink()
            requested.clear()
            del resources["index.json"]
            pagesdata.start_session(self.cache)
            pack = self.open()
            self.assertEqual(pack.hour(), self.hours - 1)
            self.assertEqual(requested, ["index.json", *resources])

    def test_fresh_index_retracts_build_with_cached_manifest(self):
        b2, _, _, m2, i2 = self.write_build(1, 6, self.h0 + 6)
        b3, _, _, m3, i3 = self.write_build(1, 6, self.h0 + 12)
        index = json.loads(self.index)
        index["builds"] += json.loads(i2)["builds"] + json.loads(i3)["builds"]
        resources = {"index.json": json.dumps(index).encode(),
                     f"{b2[0]}/manifest.json": m2, f"{b3[0]}/manifest.json": m3}

        def get(url, **kwargs):
            rel = url.split("/snowpack/v1/")[1]
            if rel == "index.json" and rel not in resources:
                raise netfetch.Offline("injected index fetch failure")
            return SimpleNamespace(body=resources[rel])

        self.net = SimpleNamespace(get=get)
        with patch.dict(os.environ, {"BNGE_SNOWPACK": "v1"}):
            pack = self.open()
            self.assertEqual(pack.build, b3[0])
            self.assertTrue((pack.cache / b3[0] / f"{b3[-1]}.json").is_file())

            index["builds"].pop()
            resources["index.json"] = json.dumps(index).encode()
            pagesdata.start_session(self.cache)
            self.assertEqual(self.open().build, b2[0])

            index["builds"].clear()
            resources["index.json"] = json.dumps(index).encode()
            pagesdata.start_session(self.cache)
            self.assertIsNone(self.open())
            del resources["index.json"]
            pagesdata.start_session(self.cache)
            self.assertIsNone(self.open())

    def test_decoded_cache_bounds_keep_pinned_home(self):
        pack = self.open()
        home = self.ref[:2]
        pack.pin_home(home)
        shard = pack.shard(home)
        self.assertGreater(shard.decoded_bytes, len(self.file))
        fake = SimpleNamespace(decoded_bytes=shard.decoded_bytes)
        with pack.lock:
            for x in range(50):
                pack._remember((x, 0), fake)
        self.assertEqual(len(pack.decoded), 48)
        self.assertIs(pack.shard(home), shard)
        with pack.lock, patch.object(snowpack, "DECODED_BYTES_MAX", 2 * fake.decoded_bytes):
            pack._remember((0, 1), fake)
        self.assertEqual(set(pack.decoded), {home, (0, 1)})
        self.assertEqual(pack.decoded_bytes, 2 * fake.decoded_bytes)

    def test_pack_hour_roll_keeps_far_cells_until_replacement(self):
        lat, lon = self.point((1144, 219))
        pack = self.open()
        field = snowfield.PackField(pack)
        near, far = (71, 13), (71, 14)
        near_cell, far_cell = (1144, 219), (1144, 224)
        pack.refs = dict.fromkeys((near, far))
        finished = True
        read = []

        def read_tables(key, hour, kind):
            read.append((key, hour))
            cell = near_cell if key == near else far_cell
            return {cell: hour} if key == near or finished else None

        with patch.object(field, "_read", side_effect=read_tables):
            field.publish(field.update(lat, lon, "near"))
            field.publish(field.update(lat, lon, "far"))
            self.assertEqual(field.snapshot[2].cells, {near_cell: 20, far_cell: 20})
            self.now += 3600
            self.assertEqual(field.publish(field.update(lat, lon, "near")), [near_cell])
            self.assertEqual(field.snapshot[2].cells, {near_cell: 21, far_cell: 20})
            finished = False
            self.assertEqual(field.publish(field.update(lat, lon, "far")), [])
            self.assertEqual(field.snapshot[2].cells, {near_cell: 21, far_cell: 20})
            finished = True
            with patch.object(snowfield, "PACK_RETRY_S", 0), patch.object(time, "monotonic", return_value=float("inf")):
                self.assertEqual(field.publish(field.update(lat, lon, "far")), [far_cell])
            self.assertEqual(field.snapshot[2].cells, {near_cell: 21, far_cell: 21})
        self.assertEqual(read, [(near, 20), (far, 20), (near, 21), (far, 21), (far, 21)])

    def test_pack_hour_roll_drops_stale_cells_outside_the_rings(self):
        pack = self.open()
        field = snowfield.PackField(pack)
        visited, near = (0, 0), self.ref[:2]
        visited_cell, near_cell = (8, 8), (1144, 219)
        pack.refs = dict.fromkeys((visited, near))
        cells = {visited: visited_cell, near: near_cell}

        with patch.object(field, "_read", side_effect=lambda key, hour, kind: {cells[key]: hour}) as read:
            field.publish(field.update(*self.point(visited_cell), "near"))
            field.publish(field.update(*self.point(near_cell), "near"))
            self.assertEqual(field.snapshot[2].cells, {visited_cell: 20, near_cell: 20})
            self.now += 3600
            changed = field.publish(field.update(*self.point(near_cell), "near"))
            self.assertEqual(changed, [visited_cell, near_cell])
            self.assertEqual(field.snapshot[2].cells, {near_cell: 21})
            self.assertNotIn(visited, field.snapshot[1])
            self.assertEqual([call.args[:2] for call in read.call_args_list],
                             [(visited, 20), (near, 20), (near, 21)])

    def test_anchor_wait_is_bounded_and_late_tables_still_invalidate(self):
        pack = self.open()
        svc = snow.make(None, self.net, self.cache, pack)
        lat, lon = self.point((1144, 219))
        release = threading.Event()
        original = svc.field.anchor

        def blocked(*args):
            if not release.wait(3):
                raise AssertionError("anchor worker did not resume")
            return original(*args)

        async def check():
            changed = asyncio.Event()
            server = SimpleNamespace(snow_changed=lambda **kw: changed.set())
            conn = SimpleNamespace(loop=asyncio.get_running_loop(), s=server)
            with patch.object(svc.field, "anchor", side_effect=blocked), patch.object(svc, "field_tick"), \
                    patch.object(snow, "PACK_ANCHOR_WAIT_S", 0.01):
                try:
                    await asyncio.wait_for(svc.prepare_pack(conn, lat, lon), timeout=0.5)
                    self.assertFalse(changed.is_set())
                    (task,) = svc.pack_anchor_tasks
                finally:
                    release.set()
                await asyncio.wait_for(changed.wait(), timeout=1)
                await task
                await asyncio.sleep(0)
                self.assertFalse(svc.pack_anchor_tasks)
            self.assertEqual(pack.home, self.ref[:2])

        asyncio.run(check())

    def test_index_is_bounded_and_unknown_formats_are_refused(self):
        index = self.local / "index.json"
        wrong = json.loads(self.index)
        wrong["version"] = 2
        for data, reason in ((b" " * ((64 << 10) + 1), "size cap"),
                             (json.dumps(wrong).encode(), "not a snow pack v1 file")):
            with self.subTest(reason=reason):
                index.write_bytes(data)
                pagesdata.start_session(self.cache)
                with self.assertLogs(snowpack.log, "WARNING") as logged:
                    self.assertIsNone(self.open())
                self.assertEqual(len(logged.records), 1)
                self.assertIn(reason, logged.output[0])
