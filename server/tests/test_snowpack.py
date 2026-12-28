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

import numpy as np

sys.path.append(str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parent))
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
import snowroad
import test_snowfield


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
        self.assertEqual(self.ef.snowpack_selftest(1, 6), 6581596832940474639)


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


class FlatDem:
    """One height everywhere: the sample cell (1144, 219)'s white land, where its small roads keep their snow."""

    def sample(self, la, lo, zoom):
        return np.full(np.broadcast(la, lo).shape, 1200.0, np.float32)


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
        self.enterContext(patch.object(snowroad, "ON", True))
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
        svc = snow.make(FlatDem(), self.net, self.cache, pack)
        invalidations = []
        server = SimpleNamespace(snow_changed=lambda **kw: invalidations.append(kw["cells"]))
        svc._publish(server, svc.field, svc.field.anchor(lat, lon))
        field = svc.provider(-90, -180, 90, 180)
        near = {(ci + i, cj + j) for i in (-1, 0, 1) for j in (-1, 0, 1)}
        expected = {cell: snowcover.Table(tuple(map(tuple, shard.look(*cell, 20))),
                                          field.cells[cell].road if cell in near else snowcover.NO_ROAD)
                    for cell in shard.cells() if shard.look(*cell, 20) is not None}
        self.assertEqual(field.cells, expected)
        self.assertEqual(len(field.cells[ci, cj].road), 15)
        self.assertEqual(invalidations, [sorted(expected)])
        box = snowfield.cell_box(ci, cj)
        packed_key = snowcover.key_parts(snowcover.spec_for_box(*box))
        with patch.object(snowcover, "_provider", lambda *box: snowcover.Field(cells=expected)):
            self.assertEqual(snowcover.key_parts(snowcover.spec_for_box(*box)), packed_key)
        self.assertTrue(packed_key)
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

    def test_a_plowed_main_road_is_not_as_white_as_the_fields(self):
        """A real shard's snowy M2 cell: its main roads dry, its small ones snowy."""
        _, ref, *_ = self.write_build(1, 16)
        self.now = (self.h0 + 17) * 3600
        pack = self.open()
        cell = (1144, 219)
        shard = pack.shard(ref[:2])
        self.assertEqual(shard.info(*cell)[5], 2, "regime M2")
        self.assertEqual(self.ef.snow_conditions()[shard.point(*cell, 17, 1200)[1][0][0]], "dry")
        field = snow.make(FlatDem(), self.net, self.cache, pack).field
        field.publish(field.anchor(*self.point(cell)))
        t = field.snapshot[2].cells[cell]
        self.assertTrue(any(r[1] + r[3] == 16 for r in t.rows), t.rows)
        self.assertIn(t.road[0], range(3), t.road)
        self.assertGreater(t.road[4], t.road[0], t.road)
        self.assertLessEqual(set(t.road), set(snowfield.ROAD_LEVELS))

    def test_the_shares_follow_neither_the_player_nor_the_hours_played(self):
        """A sample's rows and shares change over its window: a field that followed every hour, one that opened at that
        hour and one round another cell draw a cell alike."""
        lat, lon = self.point((1144, 219))
        pack = self.open()
        followed = snowfield.PackField(pack, FlatDem(), self.cache)
        seen = set()
        for hour in range(self.hours):
            self.now = (self.h0 + hour) * 3600
            followed.publish(followed.update(lat, lon, "near"))
            fresh = snowfield.PackField(pack, FlatDem(), self.cache)
            fresh.publish(fresh.update(lat, lon - 0.5, "near"))
            a, b = ({c: t for c, t in f.snapshot[2].cells.items() if t.road != snowcover.NO_ROAD}
                    for f in (followed, fresh))
            self.assertIn((1144, 219), a)
            for cell in a.keys() & b.keys():
                self.assertEqual(a[cell], b[cell], (hour, cell))
            seen.add(a[1144, 219].road)
        self.assertGreater(len(seen), 2)

    def test_new_index_is_inert_in_all_workers_until_next_session(self):
        pack = self.open()
        svc = snow.make(FlatDem(), self.net, self.cache, pack)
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
            svc = snow.make(FlatDem(), self.net, self.cache, pack)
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
            svc = snow.make(FlatDem(), self.net, self.cache, held)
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
                svc = snow.make(FlatDem(), self.net, self.cache, pack)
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
        field = snowfield.PackField(pack, None, self.cache)
        near, far = (71, 13), (71, 14)
        near_cell, far_cell = (1144, 219), (1144, 224)
        pack.refs = dict.fromkeys((near, far))
        finished = True
        read = []
        table = lambda hour: snowcover.Table((hour,), snowcover.NO_ROAD)

        def read_tables(key, hour, kind):
            read.append((key, hour))
            cell = near_cell if key == near else far_cell
            return {cell: table(hour)} if key == near or finished else None

        # (tables without road shares: the rows say the hour)
        with patch.object(field, "_read", side_effect=read_tables), \
                patch.object(field, "_with_roads", side_effect=lambda tables, near, hour: (tables, True)):
            field.publish(field.update(lat, lon, "near"))
            field.publish(field.update(lat, lon, "far"))
            self.assertEqual(field.snapshot[2].cells, {near_cell: table(20), far_cell: table(20)})
            self.now += 3600
            self.assertEqual(field.publish(field.update(lat, lon, "near")), [near_cell])
            self.assertEqual(field.snapshot[2].cells, {near_cell: table(21), far_cell: table(20)})
            finished = False
            self.assertEqual(field.publish(field.update(lat, lon, "far")), [])
            self.assertEqual(field.snapshot[2].cells, {near_cell: table(21), far_cell: table(20)})
            finished = True
            with patch.object(snowfield, "PACK_RETRY_S", 0), patch.object(time, "monotonic", return_value=float("inf")):
                self.assertEqual(field.publish(field.update(lat, lon, "far")), [far_cell])
            self.assertEqual(field.snapshot[2].cells, {near_cell: table(21), far_cell: table(21)})
        self.assertEqual(read, [(near, 20), (far, 20), (near, 21), (far, 21), (far, 21)])

    def test_pack_hour_roll_drops_stale_cells_outside_the_rings(self):
        pack = self.open()
        field = snowfield.PackField(pack, None, self.cache)
        visited, near = (0, 0), self.ref[:2]
        visited_cell, near_cell = (8, 8), (1144, 219)
        pack.refs = dict.fromkeys((visited, near))
        cells = {visited: visited_cell, near: near_cell}
        table = lambda hour: snowcover.Table((hour,), snowcover.NO_ROAD)

        with patch.object(field, "_read", side_effect=lambda key, hour, kind: {cells[key]: table(hour)}) as read, \
                patch.object(field, "_with_roads", side_effect=lambda tables, near, hour: (tables, True)):
            field.publish(field.update(*self.point(visited_cell), "near"))
            field.publish(field.update(*self.point(near_cell), "near"))
            self.assertEqual(field.snapshot[2].cells, {visited_cell: table(20), near_cell: table(20)})
            self.now += 3600
            changed = field.publish(field.update(*self.point(near_cell), "near"))
            self.assertEqual(changed, [visited_cell, near_cell])
            self.assertEqual(field.snapshot[2].cells, {near_cell: table(21)})
            self.assertNotIn(visited, field.snapshot[1])
            self.assertEqual([call.args[:2] for call in read.call_args_list],
                             [(visited, 20), (near, 20), (near, 21)])

    def test_anchor_wait_is_bounded_and_late_tables_still_invalidate(self):
        pack = self.open()
        svc = snow.make(FlatDem(), self.net, self.cache, pack)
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


@unittest.skipIf(MISSING_BINDINGS, "earthfast lacks the pack reader bindings")
class RoadShareTest(test_snowfield.FieldFakes, unittest.TestCase):
    """The pack's near cells have the live field's road shares (snowfield.PackField._cell_roads): a stand-in pack whose
    window starts at T0, with the live field's rows and, for the replay, the same weather through the road kernel."""

    AT = (39.9, -105.1)
    om = test_snowfield.RoadShareTest.om

    def setUp(self):
        self.enterContext(patch.object(snowroad, "ON", True))
        self.enterContext(patch.object(snow, "regime_lookup", lambda la, lo: (2, True)))
        self.enterContext(patch.object(snow.weather, "fetch_hourly", side_effect=AssertionError("Open-Meteo blocked")))

    def fields(self, hours, near_km=30.0):
        """(the live field after its hours from T0, [its tables by cell each hour], a pack of the same weather)."""
        _, live = self.field(-3.0, 0.0, 4, near_km=near_km, far_km=2 * near_km)
        self.dir = live.dir
        recs, _, z_cell, _ = snow.records(self.om(1, -3.0, 0.0)[0])
        tables = []
        for hour in range(hours):
            self.now = self.T0 + 3600 * hour
            self.run_ring(live, *self.AT)
            tables.append({k: c.table for k, c in live.cells.items() if c.table is not None and not c.far})
        self.now = self.T0
        self.points = []

        def point(ci, cj, hour, z):
            self.points.append(((ci, cj), hour))
            ground, roads, _, _ = fast._ef.snow_state(recs, 240 + hour, z, z_cell, fast._ef.snowpack_lat_e2(cj), 0, 0,
                                                      False, 2, -1)
            return ground, roads

        shards = {}
        for cell in tables[0]:
            shards.setdefault(fast._ef.snowpack_shard_of(*cell), []).append(cell)
        shards = {key: SimpleNamespace(
            cells=lambda cells=cells: cells, info=lambda ci, cj: (z_cell, 0, 0, 0, 0, 2), point=point,
            look=lambda ci, cj, hour: list(map(list, tables[hour][ci, cj].rows))) for key, cells in shards.items()}
        h0 = self.T0 // 3600
        pack = SimpleNamespace(h0=h0, refs=dict.fromkeys(shards), hour=lambda: int(self.now // 3600) - h0,
                               shard=lambda key, kind="demand": shards[key], shard_of=fast._ef.snowpack_shard_of,
                               retryable=lambda key: True, fail_shard=Mock(side_effect=AssertionError),
                               pin_home=lambda key: None)
        return live, tables, pack

    def test_the_live_fields_shares_on_the_same_weather(self):
        """Snow falls again in the third hour: rows and shares move alike."""
        base = self.om

        def om(*args):
            got = base(*args)
            hourly = got[0]["hourly"]
            for i, t in enumerate(hourly["time"]):
                if self.T0 + 2 * 3600 <= t < self.T0 + 6 * 3600:
                    hourly["precipitation"][i] = hourly["snowfall_water_equivalent"][i] = 3.0
            return got
        self.om = om
        _, tables, pack = self.fields(14)
        field = snowfield.PackField(pack, self.Dem(), self.dir)
        for hour, want in enumerate(tables):
            self.now = self.T0 + 3600 * hour
            field.publish(field.update(*self.AT, "near"))
            self.assertEqual(field.snapshot[2].cells, want, hour)
        cell = snowfield.cell_of(*self.AT)
        self.assertLessEqual(tables[0][cell].road[0], 2)
        self.assertGreater(tables[0][cell].road[4], tables[0][cell].road[0])
        self.assertGreater(len({t[cell].road for t in tables}), 1, "the shares moved")

    def test_an_unchanged_hour_publishes_nothing(self):
        _, tables, pack = self.fields(6)
        self.assertEqual(tables, [tables[0]] * 6)
        field = snowfield.PackField(pack, self.Dem(), self.dir)
        self.assertEqual(sorted(field.publish(field.update(*self.AT, "near"))), sorted(tables[0]))
        for hour in range(1, 6):
            self.now = self.T0 + 3600 * hour
            del self.points[:]
            self.assertEqual(field.publish(field.update(*self.AT, "near")), [])
            self.assertEqual(sorted(self.points), sorted((cell, hour) for cell in tables[0]), "one replay a cell")
        del self.points[:]
        self.assertIsNone(field.update(*self.AT, "near"))
        field.publish(field.update(self.AT[0], self.AT[1] + 0.25, "near"))
        self.assertEqual(self.points, [], "the same hour's are kept round the next cell")

    def test_a_flicker_waits_whenever_the_field_opened(self):
        """The shares are settled over the pack's own hours since the rows' last change, not over the hours played."""
        _, tables, pack = self.fields(6)
        cell = snowfield.cell_of(*self.AT)
        slot4 = [8, 5, 8, 5, 5, 8]
        followed = snowfield.PackField(pack, self.Dem(), self.dir)
        with patch.object(snowfield, "road_shares", lambda raw: (0,) * 4 + (slot4[pack.hour_read],) + (8,) * 10):
            for hour, want in enumerate((8, 8, 8, 8, 5, 8)):
                self.now = self.T0 + 3600 * hour
                fresh = snowfield.PackField(pack, self.Dem(), self.dir)
                real = snow._message_parts

                def parts(ground, roads, bands, lake, t, *args):
                    pack.hour_read = t // 3600 - pack.h0
                    return real(ground, roads, bands, lake, t, *args)
                with patch.object(snow, "_message_parts", parts):
                    for field in (followed, fresh):
                        field.publish(field.update(*self.AT, "near"))
                        self.assertEqual(field.snapshot[2].cells[cell].road[4], want if hour < 5 else 5, hour)

    def test_an_anchor_that_ends_after_its_ring_takes_no_shares_away(self):
        _, tables, pack = self.fields(1, near_km=60.0)
        field = snowfield.PackField(pack, self.Dem(), self.dir)
        late = field.anchor(*self.AT)
        (staged,), (ci, cj) = late[1].values(), snowfield.cell_of(*self.AT)
        first = {cell for cell, t in staged.items() if t.road != snowcover.NO_ROAD}
        self.assertEqual(first, {c for c in staged if max(abs(c[0] - ci), abs(c[1] - cj)) <= 1}, "those round it first")
        self.assertLess(len(first), len(staged))
        field.publish(field.update(*self.AT, "near"))
        self.assertEqual(field.publish(late), [])
        self.assertEqual(field.snapshot[2].cells, tables[0])

    def retry(self, field, *at):
        """The near ring's next try, PACK_RETRY_S on."""
        with patch.object(time, "monotonic", return_value=field.refreshed["near"][1]):
            field.publish(field.update(*(at or self.AT), "near"))
        return self.shares(field)

    @staticmethod
    def shares(field):
        return {cell for cell, t in field.snapshot[2].cells.items() if t.road != snowcover.NO_ROAD}

    def test_a_tile_that_never_loads_holds_no_other_cell_back(self):
        _, tables, pack = self.fields(1)
        bad = [cell for key in pack.refs for cell in pack.shard(key).cells()][:2]
        good, asked = self.Dem(), []

        def sample(la, lo, zoom):
            asked.append(any(np.isclose(np.mean(la), 90 - 0.25 * cj - 0.125) and
                             np.isclose(np.mean(lo), 0.25 * ci - 179.875) for ci, cj in bad))
            if asked[-1]:
                raise OSError("no tile")
            return good.sample(la, lo, zoom)
        dem = SimpleNamespace(sample=sample)
        rest = set(tables[0]) - set(bad)
        # nothing on disk: a pass ends with its first failure, and the next one starts with the cells not tried yet
        field = snowfield.PackField(pack, dem, os.path.join(self.dir, "other"))
        field.publish(field.update(*self.AT, "near"))
        self.assertEqual(asked, [True])
        self.assertEqual(self.retry(field), set())
        self.assertEqual(asked, [True, True])
        self.assertEqual(self.retry(field), rest)
        self.assertEqual(sum(asked), 3, "one failure a pass")
        self.assertEqual(self.retry(field), rest)
        self.assertEqual(sum(asked), 4)
        self.assertLess(field.refreshed["near"][1], float("inf"), "still asked for")
        bad.clear()
        self.assertEqual(self.retry(field), set(tables[0]))
        self.assertEqual(field.snapshot[2].cells, tables[0])
        # the others' ground on disk: drawn in the first pass, a DEM that is down asked once
        first = next(iter(tables[0]))
        path, = Path(self.dir, "other").rglob(f"{first[0]}_{first[1]}.npz")
        path.unlink()
        dem = Mock(sample=Mock(side_effect=OSError("no tile")))
        field = snowfield.PackField(pack, dem, os.path.join(self.dir, "other"))
        field.publish(field.update(*self.AT, "near"))
        self.assertEqual(self.shares(field), set(tables[0]) - {first})
        dem.sample.assert_called_once()

    def test_a_stand_in_for_a_failed_download_is_no_sea(self):
        """The DEM's heights when a source failed: 0 m, or another source's, and the reader told (revisit.fault)."""
        _, tables, pack = self.fields(2)
        self.assertEqual(tables[0], tables[1])
        real, z = self.Dem(), 0.0

        def sample(la, lo, zoom):
            if z is None:
                return real.sample(la, lo, zoom)
            revisit.fault(here=True)
            return np.full(np.broadcast(la, lo).shape, z, np.float32)
        other = os.path.join(self.dir, "other")
        field = snowfield.PackField(pack, SimpleNamespace(sample=sample), other)
        field.publish(field.update(*self.AT, "near"))
        self.assertEqual(self.shares(field), set())
        z = 3400.0                          # land: its shares now, but nothing of it kept past the hour
        self.assertEqual(self.retry(field), set(tables[0]))
        self.assertEqual(list(Path(other).rglob("*.npz")), [])
        self.assertNotEqual(field.snapshot[2].cells, tables[0])
        z = None
        self.now += 3600
        field.land.hold = 0.0               # (PACK_RETRY_S later)
        field.publish(field.update(*self.AT, "near"))
        self.assertEqual(field.snapshot[2].cells, tables[0])
        self.assertTrue(list(Path(other).rglob("*.npz")))

    def test_the_sea_is_asked_for_once(self):
        _, tables, pack = self.fields(2)
        dem = Mock(sample=Mock(side_effect=lambda la, lo, zoom: np.zeros(np.broadcast(la, lo).shape, np.float32)))
        field = snowfield.PackField(pack, dem, os.path.join(self.dir, "other"))
        field.publish(field.update(*self.AT, "near"))
        self.assertEqual(dem.sample.call_count, len(tables[0]))
        self.assertEqual(field.refreshed["near"][1], float("inf"), "no failure")
        self.now += 3600                    # new rows
        for key in pack.refs:
            shard = pack.shard(key)
            shard.look = lambda ci, cj, hour, look=shard.look: look(ci, cj, hour)[hour:]
        field.publish(field.update(*self.AT, "near"))
        field.publish(field.update(self.AT[0], self.AT[1] + 1.5, "near"))
        field.publish(field.update(*self.AT, "near"))
        self.assertEqual(self.shares(field), set())
        self.assertEqual(dem.sample.call_count, len(tables[0]))

    def test_only_the_cells_near_the_last_place_have_shares_whatever_ends_last(self):
        """A teleport 40 mi on within a shard: the jobs of the place left, the anchor's and the ring's, end after it."""
        _, tables, pack = self.fields(1)
        field = snowfield.PackField(pack, self.Dem(), self.dir)
        there = self.AT[0], self.AT[1] + 0.75
        field.pin_home(*self.AT)
        anchor, ring = field.anchor(*self.AT), field.update(*self.AT, "near")
        self.assertTrue(any(t.road != snowcover.NO_ROAD for tables_ in anchor[1].values() for t in tables_.values()))
        field.pin_home(*there)
        field.publish(ring)
        self.assertEqual(self.shares(field), set())
        for name in ("near", "far"):
            staged = field.update(*there, name)
            if staged is not None:
                field.publish(staged)
        self.assertEqual(self.shares(field), set())
        self.assertEqual(field.publish(anchor), [])
        self.assertEqual(self.shares(field), set())
        self.assertEqual(set(field.snapshot[2].cells), set(tables[0]), "their snow is")
        field.pin_home(*self.AT)
        field.publish(field.update(*self.AT, "near"))
        self.assertEqual(field.snapshot[2].cells, tables[0])

    def test_the_shares_drawn_stay_until_their_own_job(self):
        """An anchor first after the hour rolls: the ring's cells past its nine keep theirs, no texture made again."""
        _, tables, pack = self.fields(2, near_km=60.0)
        self.assertEqual(tables[0], tables[1])
        field = snowfield.PackField(pack, self.Dem(), self.dir)
        field.pin_home(*self.AT)
        field.publish(field.update(*self.AT, "near"))
        self.now += 3600
        self.assertEqual(field.publish(field.anchor(*self.AT)), [])
        self.assertEqual(field.publish(field.update(*self.AT, "near")), [])
        self.assertEqual(field.snapshot[2].cells, tables[0])

    def test_the_nearest_cells_at_the_poles(self):
        """The nearest PACK_ROAD_CELLS within NEAR_KM are the ones with shares, at a pole too, where the rings' span of
        longitudes is cut short (rings)."""
        shard = lambda key: SimpleNamespace(
            cells=lambda: [(key[0] * 16 + i, key[1] * 16 + j) for i in range(16) for j in range(16)
                           if key[1] * 16 + j < 720], look=lambda ci, cj, hour: [[0, 8, 0, 8, 0, 0]])
        for cj in (0, 1, 3, 9, 14, 60, 360, 705, 712, 716, 718, 719):
            with self.subTest(cj=cj):
                refs = {(x, y): None for x in range(90) for y in range(45) if abs(y - cj // 16) <= 1}
                pack = SimpleNamespace(refs=refs, hour=lambda: 0, shard=lambda key, kind="demand": shard(key),
                                       shard_of=fast._ef.snowpack_shard_of, retryable=lambda key: True)
                field, got = snowfield.PackField(pack, None, "unused"), []
                with patch.object(field, "_cell_roads", lambda key, cell, rows, hour: got.append(cell) or (8,) * 15):
                    field.publish(field.update(89.875 - 0.25 * cj, 30.125, "near"))
                lat = 89.875 - 0.25 * cj
                d = sorted((snowfield._km(lat, 30.125, 89.875 - 0.25 * j, 0.25 * i - 179.875), (i, j))
                           for i in range(1440) for j in range(max(cj - 4, 0), min(cj + 5, 720)))
                want = {cell for km, cell in d[:snowfield.PACK_ROAD_CELLS] if km <= snowfield.NEAR_KM}
                self.assertEqual(set(got), want)
                self.assertEqual(self.shares(field), want)

    def test_a_panic_in_the_replay_drops_the_shard(self):
        panic = type("PanicException", (BaseException,), {"__module__": "pyo3_runtime"})
        _, tables, pack = self.fields(1)
        for key in pack.refs:
            pack.shard(key).point = Mock(side_effect=panic("injected replay panic"))
        pack.fail_shard = Mock()
        field = snowfield.PackField(pack, self.Dem(), self.dir)
        self.assertEqual(field.publish(field.update(*self.AT, "near")), [])
        self.assertEqual(sorted(c.args[0] for c in pack.fail_shard.call_args_list), sorted(pack.refs))

    def test_far_cells_keep_no_road_and_near_ones_wait_for_the_dem(self):
        _, tables, pack = self.fields(1)
        cell = snowfield.cell_of(*self.AT)
        dem = Mock(sample=Mock(side_effect=OSError("no tile")))
        field = snowfield.PackField(pack, dem, os.path.join(self.dir, "other"))
        field.publish(field.update(*self.AT, "near"))
        self.assertEqual({t.road for t in field.snapshot[2].cells.values()}, {snowcover.NO_ROAD}, "its snow meanwhile")
        dem.sample.assert_called_once()
        self.assertLess(field.refreshed["near"][1], float("inf"), "asked for again")
        field.land.source = self.Dem()
        with patch.object(time, "monotonic", return_value=field.refreshed["near"][1]):
            field.publish(field.update(*self.AT, "near"))
        self.assertEqual(field.snapshot[2].cells, tables[0])
        self.assertEqual(field.refreshed["near"][1], float("inf"))
        # 0.5 degrees on: the cells left behind are far ones, as the live field's
        field.publish(field.update(self.AT[0], self.AT[1] + 0.5, "near"))
        left = field.snapshot[2].cells
        self.assertEqual(left[cell], tables[0][cell]._replace(road=snowcover.NO_ROAD))
        self.assertEqual({len(t.road) for t in left.values()}, {5, 15})
