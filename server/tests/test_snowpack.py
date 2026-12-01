"""Exercise the BSNP reader through the earthfast Python bindings."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))
import fast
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
        self.assertEqual(self.ef.snowpack_selftest(1, 6), 5819819621169965330)


class OffTest(unittest.TestCase):
    def test_absent_and_disabled_switches_make_no_requests(self):
        with tempfile.TemporaryDirectory() as cache, patch.dict(os.environ), \
                patch.multiple(snow, ON=True, WINTER=True, MODE="real", WET_ROADS=False), \
                patch.multiple(snowfield, ON=False), patch.object(roadstate, "FIELD", None):
            os.environ.pop("BNGE_SNOWPACK", None)
            def unexpected(*args, **kwargs):
                self.fail("the disabled snow sources made a request")

            net = SimpleNamespace(get=unexpected)
            self.assertIsNone(snow.load_pack(net, cache))
            switch = Path(cache) / "cdn" / "cdn.json"
            switch.parent.mkdir()
            for setting in ({}, {"snowpack": {"enabled": False, "version": "v1"}}):
                switch.write_text(json.dumps(setting), encoding="utf-8")
                self.assertIsNone(snow.load_pack(net, cache))
                self.assertIsNone(snow.make(None, net, cache, None))
                self.assertFalse((Path(cache) / "snowpack").exists())
            self.assertIn("BNGE_SNOWPACK", revisit.NOT_SWITCHES)
            self.assertFalse(revisit.keyed_env("BNGE_SNOWPACK"))

    def test_unsupported_configured_version_logs_once(self):
        with tempfile.TemporaryDirectory() as cache, patch.dict(os.environ, {"BNGE_SNOWPACK": "v2"}), \
                self.assertLogs(snowpack.log, "WARNING") as logged:
            self.assertIsNone(snowpack.open_pack(None, cache))
        self.assertEqual(len(logged.records), 1)

    def test_experimental_local_snow_names_stage_a(self):
        import experimental
        self.assertEqual(experimental.env_for({"expWinter": True, "expLocalSnow": True})["BNE_LOCAL_WEATHER"],
                         "snowfield=om")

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
