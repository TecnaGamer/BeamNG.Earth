"""Exercise the BSNP reader through the earthfast Python bindings."""
import asyncio
import collections
import contextlib
import functools
import graphlib
import hashlib
import json
import math
import os
import pickle
import random
import shutil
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
        # (6581596832940474639 until 712: the sample's roads start by the live replays' rule, snowpack.rs cold_roads)
        self.assertEqual(self.ef.snowpack_selftest(1, 6), 123051874231218456)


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


def arrive(field, lat, lon, ring="near"):
    """The player at (lat, lon): a ring's tables, then every road share due; returns the cells each publish changed."""
    field.pin_home(lat, lon)
    staged = field.update(lat, lon, ring)
    out = [field.publish(staged)] if staged is not None else []
    while field.roads_due():
        out.append(field.publish_roads(field.roads_pass()))
    return out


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
        svc = snow.make(None, self.net, self.cache, pack)
        invalidations = []
        server = SimpleNamespace(snow_changed=lambda **kw: invalidations.append(kw["cells"]))
        svc.field.prepare(lat, lon, 1)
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

    def test_a_plowed_main_road_is_not_as_white_as_the_fields(self):
        """A real shard's snowy M2 cell: its main roads dry, its small ones snowy; the snow first, without a DEM."""
        _, ref, *_ = self.write_build(1, 16)
        self.now = (self.h0 + 17) * 3600
        pack = self.open()
        cell = (1144, 219)
        shard = pack.shard(ref[:2])
        self.assertEqual(shard.info(*cell)[5], 2, "regime M2")
        self.assertEqual(self.ef.snow_conditions()[shard.point(*cell, 17, 1200)[1][0][0]], "dry")
        field = snow.make(FlatDem(), self.net, self.cache, pack).field
        field.prepare(*self.point(cell), 1)
        field.publish(field.anchor(*self.point(cell)))
        self.assertEqual(field.snapshot[2].cells[cell].road, snowcover.NO_ROAD)
        arrive(field, *self.point(cell))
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
            arrive(followed, lat, lon)
            fresh = snowfield.PackField(pack, FlatDem(), self.cache)
            arrive(fresh, lat, lon - 0.5)
            a, b = ({c: t for c, t in f.snapshot[2].cells.items() if t.road != snowcover.NO_ROAD}
                    for f in (followed, fresh))
            self.assertIn((1144, 219), a)
            for cell in a.keys() & b.keys():
                self.assertEqual(a[cell], b[cell], (hour, cell))
            seen.add(a[1144, 219].road)
        self.assertGreater(len(seen), 2)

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
            svc.field.prepare(lat, lon, 1)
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
            pack._path(pack.build, "manifest", self.entry[-1], "json").unlink()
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
            self.assertTrue(pack._path(b3[0], "manifest", b3[-1], "json").is_file())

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

    def test_the_files_of_a_pack_have_short_names(self):
        """tq754: Windows takes no path of 260 characters or more, and a build's shards and manifest are first written
        under a temporary name. The longest here leaves 160 characters for the player's cache folder."""
        resources = {"index.json": self.index, f"{self.entry[0]}/manifest.json": self.manifest,
                     "{}/{}/{}.bsp".format(self.entry[0], *self.ref[:2]): self.file}
        self.net = SimpleNamespace(get=lambda url, **kw: SimpleNamespace(body=resources[url.split("/snowpack/v1/")[1]]))
        written = []
        real = pagesdata.write_atomic
        with patch.dict(os.environ, {"BNGE_SNOWPACK": "v1"}), patch.object(
                pagesdata, "write_atomic", lambda path, data: (written.append(Path(path)), real(path, data))):
            self.assertIsNotNone(self.open().shard(self.ref[:2]))
        files = [path for path in written if "snowpack" in path.relative_to(self.cache).parts]
        self.assertEqual(sorted(path.suffix for path in files), [".bsp", ".json", ".json"])
        x, y = self.ref[:2]
        longest = max(len(str(path.relative_to(self.cache))) for path in files) + len("89-44") - len(f"{x}-{y}")
        longest += len(f".{2 ** 32 - 1}-{2 ** 32 - 1}.part")
        user = "C:\\Users\\" + "n" * 64 + "\\"
        for folder in (user + ".cache\\beamng-earth", user + "AppData\\Local\\beamng-earth\\cache", "n" * 160):
            self.assertLess(len(folder) + 1 + longest, 260, folder)
        self.assertTrue(all(self.entry[0] in str(path) for path in files if path.name != "index.json"))
        (shard,) = [path for path in files if path.suffix == ".bsp"]
        self.assertTrue(shard.name.startswith(f"{x}-{y}-"), "readable")

    def test_folders_of_other_names_in_the_cache_do_no_harm(self):
        """The long names of before, and files or folders where the pack's own should be."""
        resources = {"index.json": self.index, f"{self.entry[0]}/manifest.json": self.manifest,
                     "{}/{}/{}.bsp".format(self.entry[0], *self.ref[:2]): self.file}
        self.net = SimpleNamespace(get=lambda url, **kw: SimpleNamespace(body=resources[url.split("/snowpack/v1/")[1]]))
        x, y, _, digest = self.ref
        with patch.dict(os.environ, {"BNGE_SNOWPACK": "v1"}):
            pack = self.open()
            old = pack.cache.parent / pack.namespace / self.entry[0]
            (old / str(x)).mkdir(parents=True)
            (old / str(x) / f"{y}-{digest}.bsp").write_bytes(b"old")
            (old / f"{self.entry[-1]}.json").write_bytes(b"old")
            (old.parent / "index.json").write_bytes(b"old")
            self.assertIsNotNone(pack.shard((x, y)))
            for harm in ("a file for the folder", "folders for the files", "other bytes"):
                with self.subTest(harm=harm):
                    shutil.rmtree(pack.cache)
                    files = [pack.cache / "index.json", pack._path(pack.build, "manifest", self.entry[-1], "json"),
                             pack._path(pack.build, f"{x}-{y}", digest, "bsp")]
                    if harm == "a file for the folder":
                        pack.cache.write_bytes(b"x")
                    for path in files if harm != "a file for the folder" else ():
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.mkdir() if harm == "folders for the files" else path.write_bytes(b"x")
                    pagesdata.start_session(self.cache)
                    again = self.open()
                    self.assertIsNotNone(again.shard((x, y)))
                    if pack.cache.is_file():
                        pack.cache.unlink()
                        pack.cache.mkdir()
            self.assertEqual((old / str(x) / f"{y}-{digest}.bsp").read_bytes(), b"old")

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

        def read_tables(key, hour, kind):
            read.append((key, hour))
            cell = near_cell if key == near else far_cell
            return {cell: hour} if key == near or finished else None

        field.pin_home(lat, lon)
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
        field = snowfield.PackField(pack, None, self.cache)
        visited, near = (0, 0), self.ref[:2]
        visited_cell, near_cell = (8, 8), (1144, 219)
        pack.refs = dict.fromkeys((visited, near))
        cells = {visited: visited_cell, near: near_cell}

        with patch.object(field, "_read", side_effect=lambda key, hour, kind: {cells[key]: hour}) as read:
            field.pin_home(*self.point(visited_cell))
            field.publish(field.update(*self.point(visited_cell), "near"))
            field.pin_home(*self.point(near_cell))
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

    def test_the_packs_clock(self):
        """It stands still where the computer's is set back a little, follows any other step, and all go by it: the
        field, the state at the player and the local road state (the Service's clock)."""
        start = self.h0 * 3600 + 20 * 3600
        pack = self.open()
        svc = snow.make(None, self.net, self.cache, pack)
        self.assertIs(svc.clock, pack.clock)
        self.assertIs(svc.field.pack, pack)
        limit = snowpack.STEP_BACK_S
        for step, want in ((5, 5), (-1, 5), (-200, 5), (4, 5), (6, 6), (6 - limit, 6), (5 - limit, 5 - limit),
                           (90000, 90000), (90000 - limit, 90000), (3, 3), (-86400, -86400), (0, 0)):
            self.now = start + step
            self.assertEqual(pack.clock() - start, want, step)
            self.assertEqual(pack.hour(), pack.hour(start + want), step)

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
    """The pack's near cells have the live field's road shares (snowfield.PackField._step): a stand-in pack whose
    window starts at T0, with the live field's rows and, for the replay, the same weather through the road kernel."""

    AT = (39.9, -105.1)
    om = test_snowfield.RoadShareTest.om

    def setUp(self):
        self.enterContext(patch.object(snowroad, "ON", True))
        self.enterContext(patch.object(snow, "regime_lookup", lambda la, lo: (2, True)))
        self.enterContext(patch.object(snow.weather, "fetch_hourly", side_effect=AssertionError("Open-Meteo blocked")))

    def fields(self, hours, near_km=30.0):
        """(the live field's near tables by cell each hour from T0, a pack of the same weather)."""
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
        return tables, pack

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
        tables, pack = self.fields(14)
        field = snowfield.PackField(pack, self.Dem(), self.dir)
        for hour, want in enumerate(tables):
            self.now = self.T0 + 3600 * hour
            arrive(field, *self.AT)
            self.assertEqual(field.snapshot[2].cells, want, hour)
        cell = snowfield.cell_of(*self.AT)
        self.assertLessEqual(tables[0][cell].road[0], 2)
        self.assertGreater(tables[0][cell].road[4], tables[0][cell].road[0])
        self.assertGreater(len({t[cell].road for t in tables}), 1, "the shares moved")

    def test_an_unchanged_hour_changes_nothing(self):
        tables, pack = self.fields(6)
        self.assertEqual(tables, [tables[0]] * 6)
        field = snowfield.PackField(pack, self.Dem(), self.dir)
        self.assertEqual([sorted(c) for c in arrive(field, *self.AT)], [sorted(tables[0])] * 2, "snow, then its roads")
        for hour in range(1, 6):
            self.now = self.T0 + 3600 * hour
            del self.points[:]
            self.assertEqual(arrive(field, *self.AT), [[], []])
            self.assertEqual(sorted(self.points), sorted((cell, hour) for cell in tables[0]), "one replay a cell")
        del self.points[:]
        self.assertEqual(arrive(field, *self.AT), [])
        arrive(field, self.AT[0], self.AT[1] + 0.25)
        self.assertEqual(self.points, [], "the same hour's are kept round the next cell")

    def test_a_flicker_waits_whenever_the_field_opened(self):
        """The shares are settled over the pack's own hours since the rows' last change, not over the hours played."""
        _, pack = self.fields(6)
        cell = snowfield.cell_of(*self.AT)
        slot4 = [8, 5, 8, 5, 5, 8]
        followed = snowfield.PackField(pack, self.Dem(), self.dir)
        real = snow._message_parts

        def parts(ground, roads, bands, lake, t, *args):
            pack.hour_read = t // 3600 - pack.h0
            return real(ground, roads, bands, lake, t, *args)
        with patch.object(snowfield, "road_shares", lambda raw: (0,) * 4 + (slot4[pack.hour_read],) + (8,) * 10), \
                patch.object(snow, "_message_parts", parts):
            for hour, want in enumerate((8, 8, 8, 8, 5, 8)):
                self.now = self.T0 + 3600 * hour
                for field in (followed, snowfield.PackField(pack, self.Dem(), self.dir)):
                    arrive(field, *self.AT)
                    self.assertEqual(field.snapshot[2].cells[cell].road[4], want if hour < 5 else 5, hour)

    def test_a_panic_in_the_replay_drops_the_shard(self):
        """Its cells' snow stays without road shares for the hour, and nothing is asked again."""
        panic = type("PanicException", (BaseException,), {"__module__": "pyo3_runtime"})
        tables, pack = self.fields(1)
        for key in pack.refs:
            pack.shard(key).point = Mock(side_effect=panic("injected replay panic"))
        shards, broken = pack.shard, set()
        pack.fail_shard = Mock(side_effect=lambda key, e: broken.add(key))
        pack.retryable = lambda key: key not in broken
        pack.shard = lambda key, kind="demand": None if key in broken else shards(key)
        field = snowfield.PackField(pack, self.Dem(), self.dir)
        arrive(field, *self.AT)
        self.assertEqual(sorted(c.args[0] for c in pack.fail_shard.call_args_list), sorted(pack.refs))
        self.assertEqual({t.road for t in field.snapshot[2].cells.values()}, {snowcover.NO_ROAD})
        self.assertEqual({r.tries for r in field.roads.values()}, {0})

    def test_the_nearest_cells_at_the_poles(self):
        """The nearest PACK_ROAD_CELLS within NEAR_KM are the ones with shares, at a pole too, where the rings' span of
        longitudes is cut short (rings)."""
        field = snowfield.PackField(SimpleNamespace(shard_of=fast._ef.snowpack_shard_of), None, "unused")
        for cj in (0, 1, 3, 9, 14, 60, 360, 705, 712, 716, 718, 719):
            with self.subTest(cj=cj):
                lat = 89.875 - 0.25 * cj
                d = sorted((snowfield._km(lat, 30.125, 89.875 - 0.25 * j, 0.25 * i - 179.875), (i, j))
                           for i in range(1440) for j in range(max(cj - 4, 0), min(cj + 5, 720)))
                want = [cell for km, cell in d[:snowfield.PACK_ROAD_CELLS] if km <= snowfield.NEAR_KM]
                self.assertEqual(list(field._near((840, cj))), want, "nearest first")

    def test_the_missing_ones(self):
        """_missing by hand: the hour's tables without a record of theirs; the never failed first, then the nearest."""
        field = snowfield.PackField(SimpleNamespace(shard_of=lambda ci, cj: ci // 16), None, "unused")
        place = (299, 200)
        near = list(field._near(place))
        rows, now = ((0, 8, 0, 8, 0, 0),), 100.0
        table = snowcover.Table(rows, snowcover.NO_ROAD)
        visible = {}
        for cell in near:
            visible.setdefault(cell[0] // 16, (7, {}))[1][cell] = table
        record = snowfield._Road(7, rows, 900, (8,) * 15, None, 0, 0.0)
        ask = lambda roads, hour=7, visible=visible: [
            c for c, _, _ in field._missing((place,), hour, visible, roads, now)]
        self.assertEqual(ask({}), near)
        done = dict.fromkeys(near, record)
        self.assertEqual(ask(done), [])
        self.assertEqual(ask(done, hour=8), [], "the last hour's tables wait for their ring")
        self.assertEqual(ask(done, hour=None), [])
        later = {key: (8, tables) for key, (_, tables) in visible.items()}
        self.assertEqual(ask(done, 8, later), near, "another hour")
        self.assertEqual(ask({**done, near[3]: record._replace(rows=rows * 2)}), [near[3]], "other rows")
        failed = record._replace(tries=1, retry_at=now)
        self.assertEqual(ask({**done, near[3]: failed}), [near[3]])
        self.assertEqual(ask({**done, near[3]: failed._replace(retry_at=now + 1)}), [])
        got = ask({near[0]: failed})
        self.assertEqual(sorted(got), sorted(near))
        self.assertEqual(got[-1], near[0], "the failed one last")
        clean = [c for c in near if not snowfield._tiles(c) & snowfield._tiles(near[0])]
        self.assertTrue(clean)
        self.assertEqual(got[:len(clean)], clean, "first those on none of its tiles, nearest first")


    def test_which_record_stays(self):
        """publish_roads by hand: a batch of the last hour is taken where nothing newer is, but this hour's before a
        later one's (the clock was set back from it); in one hour with the same rows the final record stays, or the one
        that failed last."""
        rows, cell = ((0, 8, 0, 8, 0, 0),), (299, 200)
        record = snowfield._Road(7, rows, 900, (8,) * 15, None, 0, 0.0)
        failed, again = record._replace(tries=1, retry_at=5.0), record._replace(tries=2, retry_at=9.0)
        early = failed._replace(hour=6)
        for have, new, stays, hour in (
                (None, record, False, 7), (record, record._replace(hour=6), True, 7), (record, early, True, 7),
                (early, record, False, 7), (record._replace(hour=6), failed, False, 7), (record, failed, True, 7),
                (failed, record, False, 7), (failed, again, False, 7), (again, failed, True, 7),
                (record, failed._replace(rows=rows * 2), False, 7), (record, early, False, 6), (early, record, True, 6),
                (record, early, True, None), (record, early, True, 5), (early, record, False, 5), (None, record, False, 5)):
            field = snowfield.PackField(SimpleNamespace(shard_of=Weather.shard_of, hour=lambda: hour), None, "unused")
            field.roads = {} if have is None else {cell: have}
            self.assertEqual(field.publish_roads((new.hour, {cell: new})), [])
            with self.subTest(have=have, new=new, hour=hour):
                self.assertEqual(field.roads[cell], have if stays else new)


class Weather:
    """A pack with snow in the cells given: rows that change at some of a cell's hours (still: never), and shares by
    cell, hour and height alone (kernel)."""

    h0, first, hours = 1000, 5, 1 << 20

    def __init__(self, cells, still=True):
        self.still, self.t = still, self.first      # t: the computer's clock, in hours of the pack
        self.clock = snowpack.SteadyClock(lambda: round((self.h0 + self.t) * 3600))
        self.shards = {}
        for cell in cells:
            self.shards.setdefault(self.shard_of(*cell), []).append(cell)
        self.refs = dict.fromkeys(self.shards)
        self.home, self.inside, self.outside = None, False, []

    hour = snowpack.Pack.hour
    shard_of = staticmethod(lambda ci, cj: (ci // 16, cj // 16))
    retryable = staticmethod(lambda key: True)

    def pin_home(self, key):
        self.home = key

    def fail_shard(self, key, error):
        raise AssertionError((key, error))

    @staticmethod
    @functools.lru_cache(None)
    def dice(*key):
        return int.from_bytes(hashlib.blake2b(repr(key).encode(), digest_size=8).digest(), "big")

    def look(self, ci, cj, hour):
        new = 0 if self.still else sum(self.dice(ci, cj, h) % 3 == 0 for h in range(1, hour + 1))
        return [[0, 8, 0, 8, 0, 0], [1500, 8, new % 5, 8, 0, 0]]

    def shard(self, key, kind="demand"):
        if not self.inside:
            self.outside.append(key)
        return SimpleNamespace(cells=lambda: self.shards[key], look=self.look, info=lambda ci, cj: (100, 0, 0, 0, 0, 2),
                               point=lambda ci, cj, hour, z: ((ci, cj, hour, z), None))

    def kernel(self):
        """snow and snowfield with the road kernel's part played by this weather."""
        def parts(ground, roads, bands, lake, t, la, lo, z, z_cell, regime, src, raw, *more):
            raw["at"] = ground

        def shares(raw):
            ci, cj, hour, z = raw["at"]
            return tuple(self.dice(ci, cj, z, i, 0 if self.still else hour // 2) % 9 for i in range(15))
        return patch.object(snow, "_message_parts", parts), patch.object(snowfield, "road_shares", shares)


class CellDem:
    """A height a cell (0: the sea); bad: what a cell's read does instead ("dead": it fails, "sea" / "land": the
    heights stand in for a failed download, and the reader is told: revisit.fault)."""

    def __init__(self, sea=()):
        self.sea, self.bad, self.read = set(sea), {}, []

    def sample(self, la, lo, zoom):
        cell = snowfield.cell_of(float(np.mean(la)), float(np.mean(lo)))
        self.read.append(cell)
        z, bad = 0.0 if cell in self.sea else 300.0 + Weather.dice(cell) % 900, self.bad.get(cell)
        if bad == "dead":
            raise OSError("no tile")
        if bad:
            revisit.fault(here=True)
            z = 2500.0 if bad == "land" else 0.0
        return np.full(np.broadcast(la, lo).shape, z, np.float32)


class Frame:
    """An anchor's frame, the player at its origin."""

    def __init__(self, at):
        self.lat0, self.lon0 = at

    def enu_to_geodetic(self, x, y, z):
        return self.lat0, self.lon0, z


class Game:
    """The real snow.Service over a pack, its executor's jobs run and handed back by hand, in any order; the player's
    poses through the real snow.Tracker. A teleport is the game's: an anchor is asked for (prepare), the poses go on at
    the old place under the old anchor until it is committed (or fails: there is no other), then the new one's."""

    def __init__(self, pack, dem, cache):
        self.pack, self.dem, self.at, self.told = pack, dem, None, []
        self.aid = self.ids = 0     # the anchor the poses are under, the last one asked for
        self.asked = None           # (the anchor waited for, its place)
        self.watch, self.keys = {}, {}  # name -> a place; the snow parts of its texture's key, one after another
        self.svc = snow.make(dem, None, cache, pack)
        self.field = self.svc.field
        self.jobs = []              # [future, function, arguments, its result or None before it ran]
        self.conn = SimpleNamespace(loop=self, s=SimpleNamespace(snow_changed=self.changed, snow=self.svc))
        self.tracker = snow.Tracker()
        self.tracker.due = lambda *args: False      # (the state at the player's place is not played)
        self.last = None

    def changed(self, fields, cells):
        self.told.append((self.last, cells, self.shares()))
        self.look()

    def look(self, **watch):
        """Notes the keys of the places watched (more, by name: from now on)."""
        self.watch.update(watch)
        for name, (lat, lon) in self.watch.items():
            with patch.object(snowcover, "_provider", self.svc.provider):
                spec = snowcover.spec_for_box(lat - 0.01, lon - 0.01, lat + 0.01, lon + 0.01, roads=True)
            key, had = repr(snowcover.key_parts(spec)) if spec is not None else None, self.keys.setdefault(name, [])
            if not had or had[-1] != key:
                had.append(key)

    create_task = staticmethod(lambda co: asyncio.get_running_loop().create_task(co))

    def run_in_executor(self, _pool, fn, *args):
        future = asyncio.get_running_loop().create_future()
        self.jobs.append([future, fn, args, None])
        return future

    @staticmethod
    async def turn():
        for _ in range(5):
            await asyncio.sleep(0)

    def shares(self):
        field = self.field.snapshot[2]
        return {c: t.road for c, t in (field.cells if field else {}).items() if t.road != snowcover.NO_ROAD}

    async def prepare(self, at):
        self.ids += 1
        self.asked = self.ids, at
        await self.svc.prepare_pack(self.conn, *at, self.ids)
        await self.turn()

    async def commit(self):
        (self.aid, self.at), self.asked = self.asked, None
        self.svc.anchor_end(self.conn, self.aid, True)
        await self.pose()

    async def fail(self):
        (aid, _), self.asked = self.asked, None
        self.svc.anchor_end(self.conn, aid)
        await self.turn()

    async def teleport(self, at):
        """One whose ground is there at once."""
        await self.prepare(at)
        await self.pose()
        await self.commit()

    async def pose(self):
        if self.at is not None:
            self.tracker.on_pose(self.conn, Frame(self.at), 0.0, 0.0, 1500.0, self.aid)
        await self.turn()

    def compute(self, job):
        self.pack.inside = True
        try:
            job[3] = (job[1](*job[2]), None)
        except Exception as e:
            job[3] = (None, e)
        finally:
            self.pack.inside = False

    async def deliver(self, job):
        self.jobs.remove(job)
        self.last = job[1].__name__
        value, error = job[3]
        job[0].set_exception(error) if error else job[0].set_result(value)
        await self.turn()

    async def step(self):
        """The oldest job, from its start to what it publishes; its name."""
        job = self.jobs[0]
        if job[3] is None:
            self.compute(job)
        await self.deliver(job)
        return job[1].__name__

    async def rest(self):
        """Poses at the same place until no job is due at this time; returns the number of jobs."""
        n = await self.finish()
        while True:
            await self.pose()
            if not self.jobs:
                return n
            n += await self.finish()
            if n > 2000:
                raise AssertionError("the jobs never end")

    async def finish(self):
        """The jobs there are and those they start, without a pose; returns their number."""
        for n in range(2000):
            if not self.jobs:
                return n
            await self.step()
        raise AssertionError("the jobs never end")

    @staticmethod
    def name(job):
        _, fn, args, result = job
        return fn.__name__, repr(args), repr(result)

    def state(self):
        """Everything the next job can depend on, for the search of all orders."""
        f, s = self.field, self.svc
        extra = [repr(sorted(getattr(f, name).items())) for name in ("roads", "late")]
        extra += [repr(getattr(f, name)) for name in ("places", "shown")]
        hour, shards, _ = f.snapshot
        return (hour, repr(sorted((k, h, sorted(t.items())) for k, (h, t) in shards.items())), repr(self.shares()),
                *extra, s.field_busy, s.roads_task is None, self.at, self.asked, self.pack.t, self.pack.hour(),
                self.tracker.pose, self.tracker.frame,
                tuple(sorted(set(self.dem.read))),
                tuple(self.name(job) for job in sorted(self.jobs, key=self.name)))


def middle(at):
    south, west, north, east = snowfield.cell_box(*snowfield.pack_cell_of(*at))
    return 0.5 * (south + north), 0.5 * (west + east)


def every_shard(*places):
    """A cell of each shard within FAR_KM of the places, and some more."""
    out = []
    for x in range(90):
        for y in range(45):
            for lat, lon in places:
                dx = max(abs((lon + 178 - 4 * x + 180) % 360 - 180) - 2, 0) * math.cos(math.radians(lat))
                if math.hypot(max(abs(lat - 88 + 4 * y) - 2, 0), dx) * 111.2 < snowfield.FAR_KM + 100:
                    out.append((16 * x + 8, 16 * y + 8))
                    break
    return out


class PackGameTest(unittest.TestCase):
    """The road shares of the pack through the real Service: the player's teleports, poses and hours with the jobs in
    any order and a DEM that is slow, dead or stood in for."""

    A = (40.125, -105.125)

    def setUp(self):
        self.enterContext(patch.multiple(snow, ON=True, WINTER=True, MODE="real", PACK_ANCHOR_WAIT_S=0.0))
        self.enterContext(patch.multiple(snowcover, ON=True, MODE="real", _provider=None, _provider_climate=False,
                                         _packs=None))
        self.now = 1000.0
        self.enterContext(patch.object(snowfield, "time", SimpleNamespace(monotonic=lambda: self.now,
                                                                         time=lambda: self.now)))
        self.enterContext(patch.object(snowfield, "GROUND_RES", 0.05))
        self.root = self.enterContext(tempfile.TemporaryDirectory())
        self.played = {}                # fresh's sessions
        # (the ground files, thousands of them here, without numpy's zip: most of these tests' time)
        self.enterContext(patch.object(np, "savez", lambda path, **arrays: Path(path).write_bytes(pickle.dumps(arrays))))
        self.enterContext(patch.object(np, "load", lambda path: contextlib.nullcontext(
            pickle.loads(Path(path).read_bytes()))))

    def near(self, *places):
        """The cells within NEAR_KM of places, nearest first."""
        out = {}
        for at in places:
            south, west, north, east = snowfield.cell_box(*snowfield.pack_cell_of(*at))
            mid = 0.5 * (south + north), 0.5 * (west + east)
            out.update(dict.fromkeys(snowfield.rings(*mid, snowfield.NEAR_KM, snowfield.NEAR_KM)[0]))
        return list(out)

    def game(self, *places, still=True, sea=(), cache=None, more=()):
        pack = Weather(self.near(*places) + list(more), still)
        for p in pack.kernel():
            self.enterContext(p)
        return Game(pack, CellDem(sea), cache or tempfile.mkdtemp(dir=self.root))

    @staticmethod
    def reach(pack, at):
        """{shard: km to its edge} of the pack's within FAR_KM of a spot, by hand."""
        out = {}
        for x, y in pack.refs:
            dx = max(abs((at[1] + 178 - 4 * x + 180) % 360 - 180) - 2, 0) * math.cos(math.radians(at[0]))
            km = 111.2 * math.hypot(max(abs(at[0] - 88 + 4 * y) - 2, 0), dx)
            if km <= snowfield.FAR_KM:
                out[x, y] = km
        return out

    def snowed(self, game, *places, note=None):
        """This hour's tables are drawn for every shard round the places (30 km short of FAR_KM: a place is a cell)."""
        drawn = game.field.snapshot[1]
        for at in places:
            for key, km in self.reach(game.pack, at).items():
                if km < snowfield.FAR_KM - 30:
                    self.assertEqual(drawn.get(key, (None,))[0], game.pack.hour(), (note, at, key, km))

    async def fresh(self, game):
        """What a session that starts at the game's place and hour draws, with a sound DEM (each played once)."""
        cells = [c for cells in game.pack.shards.values() for c in cells]
        key = (tuple(cells), game.pack.still, game.pack.hour(), frozenset(game.dem.sea), snowfield.pack_cell_of(*game.at),
               snowfield.PACK_VISIBLE_MAX, snowfield.NEAR_KM)
        if key not in self.played:
            pack = Weather(cells, game.pack.still)
            pack.t = game.pack.hour()
            new = Game(pack, CellDem(game.dem.sea), tempfile.mkdtemp(dir=self.root))
            await new.teleport(game.at)
            await new.rest()
            self.snowed(new, new.at)
            self.played[key] = new.shares()
        return dict(self.played[key])

    async def pass_time(self, game, seconds, step=30.0):
        for _ in range(int(seconds / step)):
            self.now += step
            await game.rest()

    # -- the snow and the DEM
    def test_the_first_snow_is_one_job_and_no_ring_reads_the_dem(self):
        """As without road shares: the anchor's shard is drawn by the first job, a stalled DEM is not asked before."""
        async def check():
            at = (40.125, -104.125)         # (near a shard's edge: the near ring has more to do than the anchor)
            game = self.game(at, more=every_shard(at))
            await game.teleport(at)
            self.assertEqual(await game.step(), "anchor")
            self.assertEqual(game.dem.read, [])
            home = game.pack.shard_of(*snowfield.pack_cell_of(*at))
            self.assertLessEqual(set(game.pack.shards[home]), set(game.field.snapshot[2].cells))
            self.assertEqual(game.shares(), {})
            for ring in ("near", "far"):
                game.pack.inside = True
                _, tables, _ = game.field.update(*at, ring)
                self.assertTrue(tables)
                self.assertEqual({t.road for shard in tables.values() for t in shard.values()} - {snowcover.NO_ROAD},
                                 set())
            self.assertEqual(game.dem.read, [])
        asyncio.run(check())

    def test_a_stalled_dem_holds_no_snow_back(self):
        """Real threads. The DEM stalls at A (a tile that times out, or behind a queue): A's snow and rings come without
        it; after a teleport to B, whose ground is on disk, so do B's snow, its rings and the road shares round the
        player."""
        B = (47.125, -111.125)
        stalled, sound = threading.Event(), threading.Event()
        pack = Weather(self.near(self.A, B))
        pack.inside = True
        for p in pack.kernel():
            self.enterContext(p)

        class Stalled(CellDem):
            def sample(dem, la, lo, zoom):
                stalled.set()
                if not sound.wait(20):
                    raise AssertionError("never released")
                return super().sample(la, lo, zoom)

        async def check():
            cache = tempfile.mkdtemp(dir=self.root)
            with patch.object(snow, "PACK_ANCHOR_WAIT_S", 0.0):     # (its jobs are run by hand, after the wait)
                warm = Game(pack, CellDem(), cache)
                await warm.teleport(B)
                await warm.rest()
            pack.inside = True
            loop = asyncio.get_running_loop()
            svc = snow.make(Stalled(), None, cache, pack)
            conn = SimpleNamespace(loop=loop, s=SimpleNamespace(snow_changed=lambda **kw: None))
            drawn = lambda: svc.field.snapshot[2].cells if svc.field.snapshot[2] else {}

            async def until(done):
                for _ in range(1000):
                    if done():
                        return
                    await asyncio.sleep(0.01)
                self.fail("held back by the DEM")
            try:
                for aid, at in enumerate((self.A, B)):
                    await svc.prepare_pack(conn, *at, aid)
                    self.assertIn(snowfield.pack_cell_of(*at), drawn(), "its snow when the anchor's wait ends")
                    svc.field_tick(conn, *self.A)
                    svc.anchor_end(conn, aid, True)
                    if at == self.A:
                        await until(stalled.is_set)
                    await until(lambda: not svc.field_busy)
                    svc.field_tick(conn, *at)
                    await until(lambda: not svc.field_busy and not svc.field.due(*at))
                    self.assertLessEqual(set(self.near(at)), set(drawn()))
                    self.assertFalse(sound.is_set())
                ci, cj = snowfield.pack_cell_of(*B)
                self.assertGreaterEqual({c for c, t in drawn().items() if t.road != snowcover.NO_ROAD},
                                        {(ci + i, cj + j) for i in (-1, 0, 1) for j in (-1, 0, 1)})
            finally:
                sound.set()
            await until(lambda: svc.roads_task is None and not svc.pack_anchor_tasks)
            await until(lambda: not svc.field.roads_due())
        with patch.object(snow, "PACK_ANCHOR_WAIT_S", 5.0):
            asyncio.run(check())

    # -- which shards a place has
    def test_the_two_rings_have_every_shard_wherever_in_the_cell_they_start(self):
        """The near ring asked for at one spot of the player's cell, the far one at another; also at the poles and the
        dateline, and where more than PACK_VISIBLE_MAX shards are round the place (the nearest then)."""
        rng = random.Random(7)
        cells = [(234, 130), (0, 100), (1439, 200), (840, 0), (0, 4), (700, 719), (1439, 712), (300, 24)]
        cells += [(rng.randrange(1440), rng.randrange(720)) for _ in range(40)]
        pack = SimpleNamespace(refs=dict.fromkeys((x, y) for x in range(90) for y in range(45)), hour=lambda: 5,
                               shard_of=Weather.shard_of, pin_home=lambda key: None)
        for cell in cells:
            field = snowfield.PackField(pack, None, "unused")
            at = middle((89.875 - 0.25 * cell[1], 0.25 * cell[0] - 179.875))
            spot = lambda: tuple(v + rng.uniform(-0.124, 0.124) for v in at)
            with self.subTest(cell=cell), patch.object(field, "_read", lambda key, hour, kind: {}):
                rings = [set(field.update(*spot(), ring)[1]) for ring in ("near", "far")]
                self.assertFalse(rings[0] & rings[1])
                want = sorted((km, key) for key, km in self.reach(pack, at).items())
                got = rings[0] | rings[1]
                self.assertEqual(len(got), min(len(want), snowfield.PACK_VISIBLE_MAX))
                self.assertLessEqual({key for km, key in want[:100] if km < snowfield.FAR_KM - 30}, got)
                self.assertLessEqual({field.pack.shard_of(*c) for c in field._near(cell)}, got)

    def test_a_player_who_moves_in_the_cell_between_the_rings(self):
        """Codex: at (57.251, -121.499) the shard (15, 8) is 90.17 km away, at (57.251, -121.490) in the same cell 89.63
        km: neither the near ring of the first nor the far one of the second had it."""
        async def check():
            game = self.game((57.251, -121.499))
            self.assertIn((240, 130), self.near((57.251, -121.499)))
            await game.teleport((57.251, -121.499))
            while game.jobs[0][1].__name__ != "update":
                await game.step()
            game.compute(game.jobs[0])
            game.at = (57.251, -121.490)
            await game.pose()
            await game.rest()
            self.assertIn((240, 130), game.field.snapshot[2].cells)
            self.assertEqual(game.shares(), await self.fresh(game))
        asyncio.run(check())

    def test_a_ring_asked_for_again_elsewhere_in_the_cell(self):
        """The shard did not come at the first spot, its ring is asked for again at the second."""
        async def check():
            game = self.game((57.251, -121.499))
            shard, down = game.pack.shard, [True]
            game.pack.shard = lambda key, kind="demand": None if down[0] and key == (15, 8) else shard(key, kind)
            await game.teleport((57.251, -121.499))
            await game.rest()
            self.assertNotIn((240, 130), game.field.snapshot[2].cells)
            down[0], game.at = False, (57.251, -121.490)
            self.now += 31.0
            await game.rest()
            self.assertIn((240, 130), game.field.snapshot[2].cells)
            self.assertEqual(game.shares(), await self.fresh(game))
        asyncio.run(check())

    def test_a_prepared_place_pushes_none_of_the_players_shards_out(self):
        """Codex: A's 10 shards and the 124 round a place near the south pole are more than PACK_VISIBLE_MAX. The
        prepared place has its nearest, the others are asked for once it is the player's, and none again and again."""
        async def check(end):
            B = (-88.25, 0.125)
            game = self.game(self.A, B, more=every_shard(self.A, B))
            await game.teleport(self.A)
            await game.rest()
            game.look(A=self.A)
            read = []
            shard = game.pack.shard
            game.pack.shard = lambda key, kind="demand": (read.append(key), shard(key, kind))[1]
            theirs = self.reach(game.pack, B)
            self.assertGreater(len(theirs) + len(self.reach(game.pack, self.A)), snowfield.PACK_VISIBLE_MAX)
            await game.prepare(B)
            await game.rest()
            self.snowed(game, self.A)
            self.assertEqual(len(game.field.snapshot[1]), snowfield.PACK_VISIBLE_MAX)
            missing = set(theirs) - set(game.field.snapshot[1])
            self.assertLessEqual(max(km for key, km in theirs.items() if key not in missing),
                                 min(theirs[key] for key in missing) + 30, "the farthest")
            self.assertEqual(len(game.keys["A"]), 1, "A's key while waiting")
            del read[:]
            await self.pass_time(game, 300)
            self.assertEqual(read, [], "nothing asked for again")
            await getattr(game, end)()
            await game.rest()
            self.assertEqual(game.at, B if end == "commit" else self.A)
            self.snowed(game, game.at)
            self.assertEqual(game.shares(), await self.fresh(game))
        for end in ("fail", "commit"):
            with self.subTest(end=end):
                asyncio.run(check(end))

    def test_a_commit_while_the_prepared_places_far_ring_runs(self):
        """Codex: the shards there was no room for are asked for by the ring job that runs, whose first pose finds it
        busy; no other pose follows."""
        async def check(part):
            B = (-88.25, 0.125)
            game = self.game(self.A, B, more=every_shard(self.A, B))
            await game.teleport(self.A)
            await game.rest()
            await game.prepare(B)
            at = middle(B)
            while not (game.jobs[0][1].__name__ == "update" and game.jobs[0][2] == (*at, "far")):
                await game.step()
            if part == "computed":
                game.compute(game.jobs[0])
            await game.commit()
            await game.finish()
            self.assertEqual(set(self.reach(game.pack, B)) - set(game.field.snapshot[1]), set())
            self.snowed(game, B)
            self.assertEqual(game.shares(), await self.fresh(game))
        for part in ("started", "computed"):
            with self.subTest(part=part):
                asyncio.run(check(part))

    def test_a_place_come_back_to_has_its_snow(self):
        """Its shards were pushed out by places visited since, in one hour: they are asked for again."""
        async def check():
            places = [self.A, (40.125, -75.125), (40.125, 25.125), (52.125, 60.125), self.A]
            game = self.game(*places, more=every_shard(*places))
            most = max(len(self.reach(game.pack, at)) for at in places) + 4
            with patch.object(snowfield, "PACK_VISIBLE_MAX", most):
                for at in places:
                    if at == self.A and game.at:
                        self.assertFalse(set(self.reach(game.pack, at)) & set(game.field.snapshot[1]))
                    await game.teleport(at)
                    await game.rest()
                    self.assertLessEqual(len(game.field.snapshot[1]), most)
                    self.snowed(game, at)
                    self.assertEqual(game.shares(), await self.fresh(game))
        asyncio.run(check())

    def test_the_last_hours_snow_goes_from_a_place_left(self):
        """Also where the place the player is at now has no shard of its own, and when the pack's hours end."""
        async def check():
            for over in (False, True):
                game = self.game(self.A)
                await game.teleport(self.A)
                await game.rest()
                if not over:
                    await game.teleport((-20.125, 60.125))
                    await game.rest()
                self.assertTrue(game.field.snapshot[1], "a visited place's, within the hour")
                game.pack.t += 1
                if over:
                    game.pack.hours = game.pack.t - snowpack.HOLD_HOURS
                await game.rest()
                self.assertEqual((game.field.snapshot[1], game.shares()), ({}, {}))
        asyncio.run(check())

    # -- what a tile that fails costs
    @staticmethod
    def tiles(cell):
        """The zoom 9 tiles under a cell."""
        south, west, north, east = snowfield.cell_box(*cell)
        y = lambda la: int((1 - math.asinh(math.tan(math.radians(la))) / math.pi) * 256)
        x = lambda lo: int((lo + 180) / 360 * 512)
        return {(i, j) for i in range(x(west - 0.1), x(east + 0.1) + 1)
                for j in range(y(north + 0.1), y(south - 0.1) + 1)}

    def test_a_dead_tile_costs_its_own_cells_alone(self):
        """Any one tile near the player dead for good: the others have their shares before any time passes, the player's
        cell first, and the dead one's cells the shares at the pack's cell height meanwhile; also the cell (240, 130)
        near (57.251, -121.499), whose table is the far ring's (its shard's edge is past NEAR_KM)."""
        for at, more in ((self.A, None), ((57.251, -121.499), (240, 130))):
            own, near = snowfield.pack_cell_of(*at), self.near(at)
            if more:
                self.assertIn(more, near)
            keep = self.tiles(own) | (self.tiles(more) if more else set())
            for tile in sorted({t for c in near for t in self.tiles(c)} - keep):
                async def check():
                    game = self.game(at)
                    game.dem.bad = {c: "dead" for c in near if tile in self.tiles(c)}
                    want = await self.fresh_at(game, at)
                    sound = set(near) - set(game.dem.bad)
                    await game.teleport(at)
                    await game.rest()
                    got = game.shares()
                    self.assertEqual({c: got.get(c) for c in sound}, {c: want[c] for c in sound})
                    self.assertEqual(game.dem.read[0], own)
                    self.assertEqual(set(got), set(near), "at the pack's height")
                    self.assertEqual(len(game.dem.read), len(near), "a read a cell")
                    dead = [i for i, c in enumerate(game.dem.read) if c in game.dem.bad]
                    if len(dead) > 1 and not more:      # (there one pass has them all)
                        clean = {c for c in near if not self.tiles(c) & self.tiles(game.dem.read[dead[0]])}
                        self.assertLessEqual(clean, set(game.dem.read[:dead[1]]), "one failure before the clean ones")
                with self.subTest(at=at, tile=tile):
                    asyncio.run(check())

    async def fresh_at(self, game, at):
        game.at = at
        return await self.fresh(game)

    def test_a_dead_cell_is_asked_for_ever_less_often(self):
        async def check():
            game = self.game(self.A)
            cell = self.near(self.A)[3]
            game.dem.bad = {cell: "dead"}
            await game.teleport(self.A)
            await game.rest()
            start, asked = self.now, []
            del game.dem.read[:]
            for _ in range(800):
                self.now += 5.0
                await game.rest()
                asked += [self.now - start] * len(game.dem.read)
                self.assertLessEqual(set(game.dem.read), {cell})
                del game.dem.read[:]
            self.assertEqual(asked, [30, 90, 210, 450, 930, 1890, 2850, 3810])
            self.assertEqual(game.told[-1][0], "roads_pass", "its stand-in shares once, no texture again at a retry")
            game.dem.bad.clear()
            await self.pass_time(game, 960)
            self.assertEqual(game.shares(), await self.fresh(game))
        asyncio.run(check())

    def test_a_failure_as_the_hour_rolls_is_not_asked_for_at_once(self):
        """A dead read that ends in the next hour, after its rings: the retry it earned counts."""
        async def check():
            game = self.game(self.A)
            cell = self.near(self.A)[0]
            game.dem.bad = {cell: "dead"}
            await game.teleport(self.A)
            while True:
                late = game.jobs[0]
                game.compute(late)
                if game.dem.read:
                    break
                await game.deliver(late)
                await game.pose()
            game.pack.t += 1
            await game.pose()
            while jobs := [job for job in game.jobs if job is not late]:
                game.compute(jobs[0])
                await game.deliver(jobs[0])
                await game.pose()
            await game.deliver(late)
            await game.rest()
            self.assertEqual(game.dem.read.count(cell), 1)
            await self.pass_time(game, 25.0, 5.0)
            self.assertEqual(game.dem.read.count(cell), 1)
            await self.pass_time(game, 10.0, 5.0)
            self.assertEqual(game.dem.read.count(cell), 2)
        asyncio.run(check())

    def test_the_tiles_of_a_cell_at_the_dateline(self):
        for cell in ((1439, 100), (0, 100), (1438, 100), (720, 300)):
            self.assertEqual(snowfield._tiles(cell), {(x % 512, y) for x, y in self.tiles(cell)}, cell)

    def test_a_failure_does_not_follow_the_player(self):
        async def check():
            B = (47.125, -112.125)
            game = self.game(self.A, B)
            game.dem.bad = dict.fromkeys(self.near(self.A), "dead")
            await game.teleport(self.A)
            await game.rest()
            self.now += 3.0
            await game.teleport(B)
            await game.rest()
            self.assertEqual(game.shares(), await self.fresh(game))
        asyncio.run(check())

    def test_heights_that_stand_in_for_a_failed_download(self):
        """0 m is not taken for the sea, land not for the cell's own; the sea once read clean takes the shares away,
        also in the same hour, and nothing of a stand-in is on disk."""
        async def check():
            near = self.near(self.A)
            sea = near[2]
            game = self.game(self.A, sea=[sea])
            cache = tempfile.mkdtemp(dir=self.root)
            game = Game(game.pack, game.dem, cache)
            files = lambda: list(Path(cache).rglob("*.npz"))
            game.dem.bad = {c: "land" if i % 2 == 0 else "sea" for i, c in enumerate(near)}
            await game.teleport(self.A)
            await game.rest()
            self.assertEqual(files(), [])
            low = game.shares()
            self.assertEqual(set(low), set(near), "at the pack's height")
            again = Game(Weather(near), CellDem(), tempfile.mkdtemp(dir=self.root))
            again.dem.bad = dict.fromkeys(near, "dead")
            await again.teleport(self.A)
            await again.rest()
            self.assertEqual(again.shares(), low, "the same whatever failed")
            game.dem.bad.clear()
            await self.pass_time(game, 60)
            want = await self.fresh(game)
            self.assertNotIn(sea, want)
            self.assertEqual(game.shares(), want)
            self.assertEqual(len(files()), len(near) - 1)
        asyncio.run(check())

    def test_the_sea_once_known_has_no_shares_after_the_hour(self):
        """A stand-in's land in one hour, the sea's own 0 m in the next (rows of snow in both)."""
        async def check():
            sea = self.near(self.A)[2]
            game = self.game(self.A, sea=[sea])
            game.dem.bad = {sea: "land"}
            await game.teleport(self.A)
            await game.rest()
            game.dem.bad.clear()
            for _ in range(2):
                game.pack.t += 1
                await self.pass_time(game, 60)
                self.assertNotIn(sea, game.shares())
                self.assertEqual(game.shares(), await self.fresh(game))
        asyncio.run(check())

    def test_the_sea_is_asked_for_once(self):
        async def check():
            near = self.near(self.A)
            game = self.game(self.A, still=False, sea=near)
            for _ in range(4):
                await game.teleport(self.A)
                await game.rest()
                await game.teleport((self.A[0], self.A[1] + 1.5))
                await game.rest()
                game.pack.t += 1
            self.assertEqual(sorted(game.dem.read), sorted(near))
            self.assertEqual(game.shares(), {})
        asyncio.run(check())

    # -- the order of the jobs
    def every_order(self, game, events, whole=()):
        """Plays events (teleports to a place, ("prepare", a place), "commit", "fail", "roll": the hour, "back": the
        clock set back an hour, "pose") with
        the jobs' starts and ends in every order (those named in whole: started and ended in one step): however it went,
        once all is done the player's place looks as in a session that starts there. Orders that come to the same state
        are played on once; none comes back to a state it was in (jobs that ask for the same again and again). Returns
        the number of states."""
        want, seen, todo = {}, {}, [((), None)]     # seen: state -> its number; nexts: its number -> the next ones'
        nexts = collections.defaultdict(set)

        async def play(path, before):
            g, left = game(), list(events)

            def ways():
                return ["player"] * bool(left) + [("end" if job[3] else "start", job) for job in
                                                  sorted(g.jobs, key=g.name)]

            async def go(way):
                if way != "player":
                    part, job = way
                    if part == "start":
                        g.compute(job)
                    if part == "end" or job[1].__name__ in whole:
                        await g.deliver(job)
                    return
                event = left.pop(0)
                if event in ("roll", "back"):
                    g.pack.t += 1 if event == "roll" else -1
                    event = "pose"
                if event in ("pose", "commit", "fail"):
                    await getattr(g, event)()
                else:
                    await (g.prepare(event[1]) if event[0] == "prepare" else g.teleport(event))
            for i in path:
                await go(ways()[i])
            while True:                 # (the first way is gone on with, the others are played later)
                state = len(left), g.state()
                new = state not in seen
                now = seen.setdefault(state, len(seen))
                nexts[before].add(now)
                if not new:
                    return
                before, more = now, ways()
                if not more:
                    break
                todo.extend((path + (i,), now) for i in range(1, len(more)))
                path += (0,)
                await go(more[0])
            await g.rest()
            for _ in range(2):
                self.now += 31.0
                await g.rest()
            self.now -= 62.0
            k = g.at, g.pack.hour()
            if k not in want:
                want[k] = await self.fresh(g)
            self.assertEqual(g.shares(), want[k], (path, "missing", set(want[k]) - set(g.shares()), "extra",
                                                   set(g.shares()) - set(want[k])))
            self.snowed(g, g.at, note=path)
            self.assertEqual(g.pack.outside, [], "no shard or replay on the event loop")
        while todo:
            asyncio.run(play(*todo.pop()))
        try:
            graphlib.TopologicalSorter(nexts).prepare()
        except graphlib.CycleError as e:
            self.fail(f"the jobs go round for ever: {len(e.args[1]) - 1} states")
        return len(seen)

    def orders(self, events, whole=(), still=True):
        """every_order over four cells of a row, each two from the last, two each of two shards: "A" at the second, near
        the first and the third, "B" at the last, near the third. The other's shard is A's near ring, B's far one."""
        self.enterContext(patch.multiple(snowfield, NEAR_KM=45.0, FAR_KM=60.0))
        ci, cj = 302, 199
        cells = [(ci + i, cj) for i in (-2, 0, 2, 4)]
        self.assertEqual([Weather.shard_of(*c)[0] for c in cells], [18, 18, 19, 19])
        places = {name: (89.875 - 0.25 * cj, 0.25 * i - 179.875) for name, i in (("A", ci), ("B", ci + 4))}
        self.assertEqual([set(self.near(places[p])) & set(cells) for p in "AB"], [set(cells[:3]), set(cells[2:])])
        rounds = snowfield.PackField(Weather(cells), None, "unused")
        self.assertEqual([rounds._round(snowfield.pack_cell_of(*places[p])) for p in "AB"],
                         [{(18, 12): "near", (19, 12): "near"}, {(19, 12): "near", (18, 12): "far"}])
        for p in Weather(cells, still).kernel():
            self.enterContext(p)
        disk, grounds = set(), {}       # (the disk's part in memory: a game has the ground of the cells it read)
        real = snowfield.SnowField._ground

        def game():
            return Game(Weather(cells, still), CellDem(), tempfile.mkdtemp(dir=self.root))

        def ground(field, cell):
            if (field.dir, cell.key) not in disk:
                south, west, north, east = snowfield.cell_box(*cell.key)
                field.dem.sample(0.5 * (south + north), 0.5 * (west + east), 9)
                disk.add((field.dir, cell.key))
            if cell.key not in grounds:
                grounds[cell.key] = real(field, cell)
            cell.ground = grounds[cell.key]
            return cell.ground
        with patch.object(snowfield.SnowField, "_ground", ground):
            return self.every_order(game, [places.get(e, ("prepare", places[e[-1]]) if e.startswith("prepare ") else e)
                                           for e in events], whole)

    def test_there_and_back_in_every_order(self):
        """A, B, A: a ring of either ends when it will, before, between or after the teleports and the road jobs."""
        self.assertGreater(self.orders("ABA", whole=("anchor", "roads_pass")), 40)

    def test_a_teleport_in_every_order(self):
        """The anchors' and the rings' starts and ends, then the road jobs'."""
        self.assertGreater(self.orders("AB", whole=("roads_pass",)), 40)
        self.assertGreater(self.orders("AB", whole=("anchor", "update")), 40)

    def test_a_teleport_waited_for_in_every_order(self):
        """The poses go on at A until B is committed, or its request fails and the player stays at A."""
        for end in ("commit", "fail"):
            with self.subTest(end=end):
                events = ["A", "prepare B", "pose", end]
                self.assertGreater(self.orders(events, whole=("anchor", "roads_pass", "update")), 40)

    def test_the_clock_set_back_in_every_order(self):
        """Over the start of the hour, with the jobs of the hour before, of the one it left, or of a teleport."""
        self.assertGreater(self.orders(["A", "back", "pose"], whole=("anchor", "roads_pass"), still=False), 40)
        self.assertGreater(self.orders(["A", "roll", "back"], whole=("anchor", "update"), still=False), 40)
        self.assertGreater(self.orders(["A", "prepare B", "back", "commit"], still=False,
                                       whole=("anchor", "roads_pass", "update")), 40)

    def test_an_hour_roll_in_every_order(self):
        self.assertGreater(self.orders(["A", "roll", "pose"], whole=("anchor", "roads_pass"), still=False), 40)
        self.assertGreater(self.orders(["A", "roll", "pose"], whole=("anchor", "update"), still=False), 40)

    def test_any_play_ends_as_a_fresh_session(self):
        """Random teleports (waited for, committed, failed, asked again, never answered), hours, a clock set, waits and
        faults, the jobs in random order; then a sound DEM and time to retry."""
        places = [self.A, (40.125, -104.375), (40.625, -105.125), (47.125, -112.125), (40.125, -104.875)]
        self.enterContext(patch.object(snowfield, "NEAR_KM", 45.0))
        far = every_shard(*places)

        async def play(seed):
            rng = random.Random(seed)
            cells = self.near(*places)
            game = self.game(*places, still=seed % 3 == 0, sea=[c for c in cells if Weather.dice(c, "sea") % 6 == 0],
                             more=far)
            await game.teleport(self.A)
            for _ in range(40):
                todo = rng.choice(["go", "prepare", "commit", "fail", *["start"] * 4, *["end"] * 4, "pose", "pose",
                                   "wait", "roll", "fault", "creep", "clock"])
                jobs = [job for job in game.jobs if (job[3] is None) == (todo == "start")]
                if todo == "go":
                    await game.teleport(rng.choice(places))
                elif todo == "prepare":
                    await game.prepare(rng.choice(places))
                elif todo in ("commit", "fail") and game.asked:
                    await getattr(game, todo)()
                elif todo == "start" and jobs:
                    game.compute(rng.choice(jobs))
                elif todo == "end" and jobs:
                    await game.deliver(rng.choice(jobs))
                elif todo == "pose":
                    await game.pose()
                elif todo == "creep":       # (anywhere in its cell)
                    game.at = tuple(v + rng.uniform(-0.12, 0.12) for v in middle(game.at))
                    await game.pose()
                elif todo == "wait":
                    self.now += rng.choice([1.0, 31.0])
                elif todo == "roll" and rng.random() < 0.5:
                    game.pack.t += 1
                elif todo == "clock":       # (set: a little or by hours, on or back)
                    game.pack.t = max(game.pack.t + rng.choice([-0.01, -0.01, 0.01, -0.5, -1, 1, -4, 4]), 0)
                elif todo == "fault":
                    game.dem.bad = {c: rng.choice(["dead", "sea", "land"]) for c in cells if rng.random() < 0.15}
            game.dem.bad = {}
            await game.rest()
            await self.pass_time(game, 1000, 100.0)
            self.assertEqual(game.shares(), await self.fresh(game), seed)
            self.snowed(game, game.at)
            self.assertLessEqual(len(game.field.snapshot[1]), snowfield.PACK_VISIBLE_MAX)
            self.assertEqual(game.pack.outside, [], "no shard or replay on the event loop")
            told, read = len(game.told), len(game.dem.read)
            for _ in range(20):
                self.now += 30.0
                await game.pose()
                self.assertEqual(game.jobs, [], "settled")
            self.assertEqual((len(game.told), len(game.dem.read)), (told, read), "settled")
        for seed in range(120):
            # (every other play: no more shards kept than one of the places needs)
            with self.subTest(seed=seed), patch.object(snowfield, "PACK_VISIBLE_MAX", 24 if seed % 2 else 128):
                asyncio.run(play(seed))

    def test_a_late_anchor_brings_no_shares_back(self):
        """A teleport in one shard; the anchor of the place left ends after the rings of the next."""
        async def check():
            B = (40.125, -103.625)
            game = self.game(self.A, B)
            await game.teleport(self.A)
            late = game.jobs[0]
            game.compute(late)
            await game.teleport(B)
            for job in [job for job in game.jobs if job is not late]:
                game.compute(job)
                await game.deliver(job)
            await game.deliver(late)
            self.assertLessEqual(set(game.shares()), set(self.near(B)))
            await game.rest()
            self.assertEqual(game.shares(), await self.fresh(game))
        asyncio.run(check())

    # -- the wait of a teleport: two places
    FAR, NEXT, EDGE = (47.125, -112.625), (40.125, -104.375), (47.125, -112.125)

    async def waits(self, game, to, name="B"):
        """Asks for an anchor at to and waits, poses at the old place, until nothing is due; the keys there noted."""
        game.look(**{name: to})
        await game.prepare(to)
        await game.rest()

    async def settled(self, *places, still=True, cache=None, at=None):
        """A game at A (at) with every job done, the key there watched."""
        game = self.game(self.A, *places, still=still, cache=cache)
        await game.teleport(at or self.A)
        await game.rest()
        game.look(A=at or self.A)
        return game

    def test_a_teleport_is_waited_for_at_the_old_place(self):
        """A's keys stay while B is prepared; B's change once at most from its snow on (at a shard's edge again with the
        next shard's snow and roads), and not at the commit. Then A's plowed roads go with the player."""
        async def check(to, warm):
            cache = tempfile.mkdtemp(dir=self.root)
            if warm:
                await self.settled(to, cache=cache, at=to)
            game = await self.settled(to, cache=cache)
            game.look(B=to)
            await game.prepare(to)
            for mine in ("anchor", to), ("roads_pass", (False,)):       # (prepare_pack's own two)
                job = next(job for job in game.jobs if (job[1].__name__, job[2]) == mine)
                game.compute(job)
                await game.deliver(job)
                await game.pose()
            ready = list(game.keys["B"])
            await game.rest()
            self.assertEqual(len(game.keys["A"]), 1, "A's key while waiting")
            self.assertLessEqual(len([k for k in game.keys["B"] if k is not None]), 4 if to == self.EDGE else 2,
                                 "B's snow, its roads")
            if warm and to != self.EDGE:
                self.assertEqual(game.keys["B"], ready, "B's last key when the anchor's wait ends")
            self.assertEqual(set(game.shares()), set(self.near(self.A)) | set(self.near(to)))
            before = list(game.keys["B"])
            told = len(game.told)
            await game.commit()
            await game.rest()
            self.assertEqual(game.keys["B"], before, "B's key at the commit")
            self.assertLessEqual(len(game.told) - told, 1)
            self.assertEqual(game.shares(), await self.fresh(game))
            gone = set(self.near(self.A)) - set(self.near(to))
            self.assertEqual({c for _, cells, _ in game.told[told:] for c in cells}, gone)
            self.assertEqual(len(game.keys["A"]), 2 if snowfield.pack_cell_of(*self.A) in gone else 1)
        for to in (self.FAR, self.NEXT, self.EDGE):
            for warm in (False, True):
                with self.subTest(to=to, warm=warm):
                    asyncio.run(check(to, warm))

    def test_a_teleport_that_never_comes(self):
        """The request fails, or is never answered; at any step of A's or B's jobs. The player's place looks as if it
        had not been, its key the same throughout."""
        async def check(steps, busy, end):
            game = self.game(self.A, self.FAR)
            await game.teleport(self.A)
            if busy:                        # (A's rings still run)
                await game.step()
            else:
                await game.rest()
                game.look(A=self.A)
            await game.prepare(self.FAR)
            for _ in range(steps):
                if game.jobs:
                    await game.step()
                await game.pose()
            if end == "fail":
                await game.fail()
            else:
                self.assertEqual(game.field.places[1].cell, snowfield.pack_cell_of(*self.FAR))
                self.now += snowfield.PACK_PREPARED_S
            await game.rest()
            self.assertEqual(game.field.places[1], None)
            self.assertEqual(game.shares(), await self.fresh(game))
            if not busy:
                self.assertEqual(len(game.keys["A"]), 1, "A's key")
        for steps in range(8):
            for busy in (False, True):
                for end in ("fail", "never answered"):
                    with self.subTest(steps=steps, busy=busy, end=end):
                        asyncio.run(check(steps, busy, end))

    def test_a_first_request_that_fails(self):
        """No place is left, and no pose follows: what was drawn for it is taken away."""
        async def check():
            game = self.game(self.A)
            await game.prepare(self.A)
            await game.rest()
            self.assertEqual(set(game.shares()), set(self.near(self.A)))
            await game.fail()
            await game.finish()
            self.assertEqual(game.shares(), {})
        asyncio.run(check())

    def test_no_snow_stays_of_a_first_request_that_fails(self):
        """Codex: with no place left no job is due, so the tables of its hour would stay for good. The hour rolls, the
        clock leaves the pack's hours or stays, before the request fails, at any step of its jobs; or after."""
        async def check(steps, t, first):
            game = self.game(self.A, still=False)
            game.pack.hours = 50
            await game.prepare(self.A)
            for _ in range(steps):
                if game.jobs:
                    await game.step()
            if first:
                game.pack.t = t
            await game.fail()
            game.pack.t = t
            await game.finish()
            for back in (t, game.pack.first):
                game.pack.t = back
                self.assertEqual((game.field.snapshot[1:], game.svc.provider(0, 0, 1, 1)), (({}, None), None))
                self.assertEqual(game.jobs, [])
            await game.teleport(self.A)
            await game.rest()
            self.snowed(game, self.A)
            self.assertEqual(game.shares(), await self.fresh(game))
        for steps in (0, 1, 2, 3, 30):
            for t in (5, 6, 90, -2):
                for first in (True, False):
                    with self.subTest(steps=steps, t=t, first=first):
                        asyncio.run(check(steps, t, first))

    def test_a_texture_across_the_cells_edge_has_its_key_at_once(self):
        """Its ground on disk: a texture over the player reads a cell more past the next one's."""
        async def check():
            cache, at = tempfile.mkdtemp(dir=self.root), (40.125, -105.0)
            await self.settled(at, cache=cache, at=at)
            game = self.game(at, cache=cache)
            game.look(B=at)
            await game.prepare(at)
            for mine in ("anchor", at), ("roads_pass", (False,)):       # (prepare_pack's own two)
                job = next(job for job in game.jobs if (job[1].__name__, job[2]) == mine)
                game.compute(job)
                await game.deliver(job)
            ready = list(game.keys["B"])
            await game.commit()
            await game.rest()
            self.assertEqual(game.keys["B"], ready)
        asyncio.run(check())

    def test_two_requests_in_a_row(self):
        """The later one's place takes the other's; the first one's end, which comes after, is not its."""
        async def check(steps):
            C = (44.125, -99.125)
            game = await self.settled(self.FAR, C)
            await game.prepare(self.FAR)
            first = game.asked[0]
            for _ in range(steps):
                if game.jobs:
                    await game.step()
                await game.pose()
            await self.waits(game, C, "C")
            game.svc.anchor_end(game.conn, first)
            await game.rest()
            self.assertEqual(set(game.shares()), set(self.near(self.A)) | set(self.near(C)))
            before = list(game.keys["C"])
            self.assertLessEqual(len([k for k in before if k is not None]), 2)
            self.assertEqual(len(game.keys["A"]), 1)
            await game.commit()
            await game.rest()
            self.assertEqual(game.keys["C"], before)
            self.assertEqual(game.shares(), await self.fresh(game))
        for steps in range(6):
            with self.subTest(steps=steps):
                asyncio.run(check(steps))

    def test_the_hour_rolls_while_a_teleport_is_waited_for(self):
        """Both places have the new hour's tables and shares, neither's snow goes meanwhile: unchanged weather changes
        no key, else each changes with its snow and with its roads."""
        async def check(still):
            game = await self.settled(self.FAR, still=still)
            await self.waits(game, self.FAR)
            for _ in range(3):
                had = {name: len(keys) for name, keys in game.keys.items()}
                game.pack.t += 1
                await game.rest()
                for name, keys in game.keys.items():
                    self.assertLessEqual(len(keys) - had[name], 0 if still else 2, name)
                    self.assertNotIn(None, keys[had[name]:])
                both = await self.fresh_at(game, self.FAR)
                both.update(await self.fresh_at(game, self.A))
                self.assertEqual(game.shares(), both)
            before = list(game.keys["B"])
            await game.commit()
            await game.rest()
            self.assertEqual(game.keys["B"], before)
            self.assertEqual(game.shares(), await self.fresh(game))
        for still in (True, False):
            with self.subTest(still=still):
                asyncio.run(check(still))

    def test_poses_while_waiting_start_no_job(self):
        async def check():
            game = await self.settled(self.FAR)
            await self.waits(game, self.FAR)
            told = len(game.told)
            for _ in range(20):
                self.now += 1.0
                await game.pose()
                self.assertEqual(game.jobs, [])
            self.assertEqual(len(game.told), told)
        asyncio.run(check())

    def test_places_never_reached_push_no_snow_out(self):
        """Many requests given up in one hour, over PACK_VISIBLE_MAX shards in all: the player's snow stays."""
        async def check():
            asked = [(40.125 + 5 * i, -95.125 - 12 * j) for i in range(2) for j in range(3)]
            game = await self.settled(*asked)
            own = {game.pack.shard_of(*c) for c in self.near(self.A)}
            reach = lambda at: set(self.reach(game.pack, at))
            most = max(len(reach(self.A) | reach(at)) for at in asked)
            self.assertLess(most, len(set().union(*map(reach, (self.A, *asked)))))
            with patch.object(snowfield, "PACK_VISIBLE_MAX", most):
                for at in asked:
                    await game.prepare(at)
                    await game.rest()
                    self.assertLessEqual(len(game.field.snapshot[1]), most)
                    await game.fail()
                    await game.rest()
                    self.assertLessEqual(own, set(game.field.snapshot[1]))
            self.assertEqual(len(game.keys["A"]), 1)
            self.assertEqual(game.shares(), await self.fresh(game))
        asyncio.run(check())

    # -- how often the textures are made again
    def test_the_publishes_of_an_arrival(self):
        """Nothing on disk: the snow, then the shares of the nine cells round the player at once. Its ground on disk:
        they come with the anchor, before any ring, and stay."""
        async def check():
            cache = tempfile.mkdtemp(dir=self.root)
            ci, cj = snowfield.pack_cell_of(*self.A)
            nine = {(ci + i, cj + j) for i in (-1, 0, 1) for j in (-1, 0, 1)}
            read = {(ci + i, cj + j) for i in range(-2, 3) for j in range(-2, 3)}   # by a texture across an edge
            for warm in (False, True):
                game = self.game(self.A, cache=cache)
                await game.teleport(self.A)
                if warm:
                    self.assertEqual(await game.step(), "anchor")
                    job = next(job for job in game.jobs if job[2] == (False,))
                    game.compute(job)
                    await game.deliver(job)
                    self.assertEqual(set(game.shares()), read)
                await game.rest()
                made = [cells for _, cells, _ in game.told]
                self.assertEqual(sum(bool(nine & set(cells)) for cells in made), 2, "their snow, their roads")
                self.assertTrue(any(nine <= set(cells) for cells in made[1:]))
                self.assertEqual(set(game.shares()), set(self.near(self.A)))
                self.assertEqual(len(game.dem.read), 0 if warm else len(self.near(self.A)))
        asyncio.run(check())

    def test_a_ring_drawn_while_the_dem_is_read(self):
        """At a shard's edge the near ring brings some of the nine cells round the player after their pass began: they
        are in its batch, so the textures there are made again once."""
        async def check():
            at = (40.125, -107.875)
            ci, cj = snowfield.pack_cell_of(*at)
            self.assertEqual(ci % 16, 0)
            game = self.game(at)
            await game.teleport(at)
            self.assertEqual(await game.step(), "anchor")
            ring = next(job for job in game.jobs if job[1].__name__ == "update")
            sample = game.dem.sample

            def first(*args):
                game.dem.sample = sample
                game.compute(ring)
                game.pack.inside = True
                game.field.publish(ring[3][0])
                return sample(*args)
            game.dem.sample = first
            while not game.dem.read:
                game.compute(next(job for job in game.jobs if job[1].__name__ == "roads_pass" and job[3] is None))
                for job in [job for job in game.jobs if job[3] and job is not ring]:
                    await game.deliver(job)
            self.assertLessEqual({(ci + i, cj + j) for i in (-1, 0, 1) for j in (-1, 0, 1)}, set(game.shares()))
        asyncio.run(check())

    def test_a_slow_dems_shares_come_in_batches(self):
        async def check():
            game = self.game(self.A)
            sample = game.dem.sample

            def slow(*args):
                self.now += 0.7
                return sample(*args)
            game.dem.sample = slow
            await game.teleport(self.A)
            await game.rest()
            steps = [len(shares) for job, _, shares in game.told if job == "roads_pass"]
            self.assertEqual(steps, [min(4 * i, len(self.near(self.A))) for i in range(1, len(steps) + 1)])
            self.assertGreater(len(steps), 3)
        asyncio.run(check())

    def test_the_hour_rolls(self):
        """The anchor first in the new hour, then the rings: the shares drawn stay until their own next. Unchanged
        weather changes no cell; else a cell's snow and its roads change once each."""
        async def check(still):
            game = self.game(self.A, still=still)
            await game.teleport(self.A)
            await game.rest()
            for _ in range(4):
                before, told = game.shares(), len(game.told)
                game.pack.t += 1
                await game.teleport(self.A)
                self.assertEqual(await game.step(), "anchor")
                self.assertEqual(game.shares(), before)
                await game.rest()
                changed = [c for _, cells, _ in game.told[told:] for c in cells]
                self.assertEqual(game.shares(), await self.fresh(game))
                if still:
                    self.assertEqual(changed, [])
                else:
                    self.assertTrue(changed)
                    self.assertLessEqual(max(map(changed.count, changed)), 2)
        for still in (True, False):
            with self.subTest(still=still):
                asyncio.run(check(still))

    # -- the computer's clock set, which hour it is
    def test_the_clock_set_back_a_little(self):
        """A time sync over the start of the hour, once or again and again: the hour stays, no job, no texture again,
        also in the hour's own jobs; no longer than STEP_BACK_S."""
        async def check():
            game = self.game(self.A, still=False)
            game.pack.t = 7
            await game.teleport(self.A)
            await game.step()
            for back in (-1, -200, 2, 2 - snowpack.STEP_BACK_S, 0, -5):
                game.pack.t = 7 + back / 3600
                await game.rest()
                self.assertEqual({hour for hour, _ in game.field.snapshot[1].values()}, {7})
                self.assertEqual(game.shares(), await self.fresh(game))
                if back == -1:
                    game.look(A=self.A)
                    told = len(game.told)
                self.assertEqual((len(game.told), len(game.keys["A"])), (told, 1))
            self.assertEqual(game.svc.clock() // 3600 - game.pack.h0, 7, "the state at the player's too")
            game.pack.t = 7 - (snowpack.STEP_BACK_S + 60) / 3600
            await game.rest()
            self.assertEqual(game.field.snapshot[0], 6)
            self.assertEqual(game.shares(), await self.fresh(game))
        asyncio.run(check())

    def test_the_clock_set_far_off_and_right_again(self):
        """Hours or days back, before the pack's first hour, on, past its end: the snow is that hour's after as many
        jobs as an hour roll takes, no more start, and each hour come back to looks as it did."""
        async def check(prepared):
            game = await self.settled(self.FAR, still=False)
            game.pack.hours = 100
            if prepared:
                await self.waits(game, self.FAR)
            game.pack.t += 1
            roll = await game.rest()
            for t in (5, 80, 6.99, 0, -30, 7, 2, 200, 3, -1, 110, 99, 4):
                game.pack.t = t
                self.assertLessEqual(await game.rest(), roll + 4, t)
                hour = {6.99: 6, -30: None, 200: None, -1: None, 110: 99}.get(t, t)
                self.assertEqual(game.pack.hour(), hour)
                self.assertEqual({of for of, _ in game.field.snapshot[1].values()}, {hour} - {None})
                want = {}
                for at in (self.A, self.FAR)[:1 + prepared] if hour is not None else ():
                    want.update(await self.fresh_at(game, at))
                game.at = self.A
                self.assertEqual(game.shares(), want, t)
                told = len(game.told)
                for _ in range(10):         # (390 s in all: the prepared place is not given up)
                    self.now += 3.0
                    await game.pose()
                    self.assertEqual(game.jobs, [], t)
                self.assertEqual(len(game.told), told)
        for prepared in (False, True):
            with self.subTest(prepared=prepared):
                asyncio.run(check(prepared))

    def test_the_clock_set_back_while_the_ground_fails(self):
        """The retry a dead cell earned counts in the hour come back to."""
        async def check():
            game = self.game(self.A, still=False)
            cell = self.near(self.A)[3]
            game.dem.bad = {cell: "dead"}
            await game.teleport(self.A)
            await game.rest()
            for t in (3, 9, 8, 2):
                game.pack.t = t
                await game.rest()
            self.assertEqual(game.dem.read.count(cell), 1)
            game.dem.bad.clear()
            await self.pass_time(game, 60)
            self.assertEqual(game.shares(), await self.fresh(game))
        asyncio.run(check())

    def test_a_shard_that_raises_is_late_and_holds_no_other_back(self):
        """A bug's exception, not a failed download: no job at every pose, the other shards drawn."""
        async def check():
            game = self.game(self.A, more=every_shard(self.A))
            home, shard = game.pack.shard_of(*snowfield.pack_cell_of(*self.A)), game.pack.shard
            asked, bug = [], [True]

            def broken(key, kind="demand"):
                asked.append(key)
                got = shard(key, kind)
                return SimpleNamespace(cells=Mock(side_effect=KeyError("a bug"))) if bug[0] and key == home else got
            game.pack.shard = broken
            with self.assertLogs(snowfield.log, "WARNING"):
                await game.teleport(self.A)
                await game.rest()
                for _ in range(20):
                    await game.pose()
                    self.assertEqual(game.jobs, [])
            self.assertEqual(asked.count(home), 1)
            self.assertEqual(set(game.field.snapshot[1]), set(self.reach(game.pack, self.A)) - {home})
            bug[0] = False
            await self.pass_time(game, 60)
            self.assertEqual(game.shares(), await self.fresh(game))
        asyncio.run(check())

    def test_an_error_in_a_ring_is_not_repeated_at_every_pose(self):
        async def check():
            game = self.game(self.A, more=every_shard(self.A))
            bug = Mock(side_effect=KeyError("a bug"), __name__="update")
            with patch.object(game.field, "update", bug), self.assertLogs(snow.log, "WARNING"):
                await game.teleport(self.A)
                await game.rest()
                for _ in range(20):
                    await game.pose()
                self.assertEqual((bug.call_count, game.jobs), (1, []))
        asyncio.run(check())

    def test_a_settled_place_costs_nothing(self):
        async def check():
            game = self.game(self.A)
            await game.teleport(self.A)
            await game.rest()
            told, read = len(game.told), len(game.dem.read)
            for _ in range(20):
                self.now += 31.0
                await game.pose()
                self.assertEqual(game.jobs, [])
            self.assertEqual((len(game.told), len(game.dem.read)), (told, read))
        asyncio.run(check())

    def test_the_records_kept_are_bounded(self):
        """Over the limit those away from the player go; back there, they are made again from the ground on disk."""
        async def check():
            places = [(40.125 + 2 * i, -105.125 - 3 * i) for i in range(6)]
            game = self.game(*places)
            most = max(len(self.near(at)) for at in places)
            with patch.object(snowfield, "PACK_ROADS_MAX", 2 * most):
                for at in places + places[:1]:
                    await game.teleport(at)
                    await game.rest()
                    self.assertLessEqual(len(game.field.roads), 2 * most)
                    self.assertEqual(set(game.shares()), set(self.near(at)))
            self.assertEqual(len(game.dem.read), len(set(game.dem.read)))
        asyncio.run(check())

    def test_an_error_in_the_road_job_is_not_repeated_at_every_pose(self):
        async def check():
            game = self.game(self.A)
            bug = Mock(side_effect=KeyError("a bug"), __name__="roads_pass")
            with patch.object(game.field, "roads_pass", bug), self.assertLogs(snow.log, "ERROR") as logged:
                await game.teleport(self.A)
                await game.rest()
                for _ in range(20):
                    await game.pose()
                self.assertLessEqual(bug.call_count, 2)
            self.assertLessEqual(len(logged.records), 2)
            self.assertLessEqual(set(self.near(self.A)), set(game.field.snapshot[2].cells), "its snow")
        asyncio.run(check())
