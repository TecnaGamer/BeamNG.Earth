"""Spain's regional houses (spainhouses, spainhouse_mesh): zones, models, data. No network."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tools"), str(Path(__file__).parent)]
import buildings as b  # noqa: E402
import francehouses as fr  # noqa: E402
import spainhouses as es  # noqa: E402

ZONES = [(43.37, -8.40, 30, "galicia_costa"), (43.01, -7.56, 480, "galicia_interior"), (43.36, -5.85, 280, "cantabrico"),
         (43.26, -2.93, 60, "vasco"), (42.82, -1.64, 500, "ebro"), (43.16, -1.60, 250, "vasco"),
         (42.63, .55, 1300, "pirineo"), (41.65, -.89, 250, "ebro"), (40.41, -1.44, 1200, "maestrazgo"),
         (42.01, -4.75, 780, "tierra_de_campos"), (42.46, -6.06, 920, "tierra_de_campos"),
         (42.55, -6.59, 590, "montana_leonesa"), (40.96, -5.66, 850, "castilla_piedra"), (40.74, -4.06, 1230, "sierra_central"),
         (41.15, -3.40, 1250, "arquitectura_negra"), (40.42, -3.70, 700, "madrid_sagra"), (39.45, -3.61, 750, "mancha"),
         (41.39, 2.17, 60, "cataluna"), (39.47, -.376, 65, "levante"), (37.98, -1.13, 90, "sureste"),
         (36.95, -3.36, 1480, "alpujarra"), (37.18, -3.60, 730, "andalucia"), (36.53, -6.29, 60, "andalucia"),
         (38.88, -6.97, 230, "extremadura"), (40.12, -5.56, 560, "entramado_vera"), (39.57, 2.65, 70, "mallorca_menorca"),
         (38.91, 1.43, 60, "pitiusas"), (28.96, -13.55, 80, "lanzarote_fuerteventura"), (28.47, -16.25, 60, "canarias"),
         (35.89, -5.31, 60, "ceuta_melilla")]


def on():
    return (patch.object(es, "ON", True), patch.object(fr, "INFER", True))


def rect(w=11., d=8.):
    return np.array([[0, 0], [w, 0], [w, d], [0, d]], float)


class On(unittest.TestCase):
    def setUp(self):
        for p in on():
            p.start()
            self.addCleanup(p.stop)

    def house(self, lat, lon, alt, seed="1", w=11., d=8., **at):
        return b.plan(rect(w, d), {"class": "house", "num_floors": 2, "seed_id": seed, "_fr_altitude": alt, **at},
                      neighbours=int(at.get("_fr_neighbours", 0)), lat=lat, lon=lon)


class ZoneTest(On):
    def test_places(self):
        for la, lo, alt, want in ZONES:
            self.assertEqual(es.zone(la, lo, alt), want, (la, lo))

    def test_outside_spain(self):
        for la, lo in ((38.72, -9.14), (41.15, -8.61), (43.48, -1.55), (48.85, 2.35), (42.51, 1.52), (36.14, -5.35),
                       (35.17, -3.93), (40., -74.), (float("nan"), 1.)):
            self.assertIsNone(es.zone(la, lo, 100.), (la, lo))

    def test_every_zone_is_complete_and_reachable(self):
        t = es.table()
        self.assertEqual({r["region"] for r in t["rules"]}, set(t["regions"]))
        for name, z in t["regions"].items():
            self.assertTrue(set(z["families"]) <= set(es.WALL_MATERIAL), name)
            self.assertIn(z["modern"], es.WALL_MATERIAL)
            self.assertTrue(set(z["roofs"]) <= set(es.ROOFS), name)
            self.assertTrue(set(z["front"]) <= {"iron", "wood", "solana", "gallery", "canary"}, name)
            self.assertEqual(es._style(name).name, "es_" + name)
            self.assertIn(b.STEEPLE_KIND["es_" + name], {"campanile", "espadana", "spire"})
        provs = {p for r in t["rules"] for p in r["prov"]}
        self.assertEqual(provs, {f"{k:02d}" for k in range(1, 53)})
        for p in provs:         # (no height, no luck with a box: still a zone for every province)
            self.assertTrue(any(p in r["prov"] for r in t["rules"]))

    def test_off_is_the_stock_look(self):
        with patch.object(es, "ON", False):
            self.assertIsNone(self.house(39.45, -3.61, 750).fr_house)
            self.assertEqual(b.region_style(39.45, -3.61).name, "mediterranean")
        self.assertEqual(b.region_style(39.45, -3.61).name, "es_mancha")
        self.assertEqual(b.region_style(38.72, -9.14).name, "mediterranean")
        self.assertEqual(b.region_style(48.85, 2.35).name, "europe_north")


class HouseTest(On):
    def test_every_zone_builds_near_far_and_solid(self):
        for la, lo, alt, _ in ZONES:
            for seed in range(6):
                s = self.house(la, lo, alt, str(seed), _fr_neighbours=seed % 2)
                self.assertEqual(s.fr_house["kit"], "es")
                near, far, solid = b.build([(s, 0., 0.)]), b.build([(s, 0., 0.)], True), b.collision_mesh([(s, 0., 0.)])
                for mesh in (near, far, solid):
                    self.assertTrue(np.isfinite(mesh[0]).all())
                    self.assertLess(int(mesh[2].max()), len(mesh[0]))
                self.assertLess(len(far[2]), len(near[2]))
                self.assertLess(len(solid[2]), 40)
                self.assertLess(len(near[2]), 3000)

    def test_the_same_seed_the_same_house(self):
        a, c = (b.build([(self.house(37.38, -5.5, 80, "x"), 0., 0.)]) for _ in range(2))
        self.assertTrue(all(np.array_equal(p, q) for i, (p, q) in enumerate(zip(a, c)) if i != 4))

    def test_the_map_wins(self):
        s = self.house(39.45, -3.61, 750, facade_material="brick", roof_shape="flat", height=6.4)
        self.assertEqual((s.fr_house["family"], s.roof), ("brick", "flat"))
        self.assertAlmostEqual(s.height, 6.4)
        s = self.house(39.45, -3.61, 750, facade_color="#804020")
        self.assertIn("0.502_0.251_0.125", s.fr_house["wall"])

    def test_a_height_too_low_for_its_storeys(self):
        s = self.house(39.45, -3.61, 750, num_floors=3, height=4.)     # (3 storeys mapped in 4 m)
        self.assertGreaterEqual(s.height / s.floors, 2.3)

    def test_a_recent_house_is_seldom_adobe(self):
        share = lambda year: np.mean([self.house(42.01, -4.75, 780, str(k), _osm_year=year).fr_house["family"] == "adobe"
                                      for k in range(200)])
        self.assertGreater(share(1900), .3)
        self.assertLess(share(1995), .15)

    def test_other_buildings_keep_the_stock_generator(self):
        for cls in ("apartments", "school", "church", "industrial"):
            self.assertIsNone(self.house(39.45, -3.61, 750, **{"class": cls}).fr_house)

    def test_a_row_house_turns_its_eaves_to_the_street(self):
        s = self.house(37.38, -5.5, 80, "r", w=6., d=13., _fr_neighbours=2, roof_shape="gabled")
        self.assertTrue(s.fr_house["across"])
        import spainhouse_mesh
        s.door = (0, 1.5)
        ring = b.drawn_ring(s)
        e = ring[1] - ring[0]
        _, u, _, _, _ = spainhouse_mesh.axes(s, ring)
        self.assertGreater(abs(float(u @ e)) / float(np.hypot(*e)), .99)

    def test_doors_finds_the_street_and_adds_no_fence(self):
        s = self.house(37.38, -5.5, 80, "r", w=6., d=13., _fr_neighbours=2)
        road = [(np.array([[-30., -6.], [40., -6.]]), 2.5, "residential", True)]
        rows = b.doors([(s, 0., 0.)], road, 0., 0., drives=(drives := []))
        self.assertEqual((rows, drives), ([], []))
        ring = b.drawn_ring(s)
        i = s.door[0]
        self.assertLess(float((ring[i] + ring[(i + 1) % 4])[1]) / 2, .1)

    def test_a_bell_gable(self):
        seen = set()
        for k in range(12):
            s = b.plan(rect(18., 8.), {"class": "church", "seed_id": str(k), "_fr_altitude": 80}, lat=37.38, lon=-5.5)
            seen.add(s.steeple)
            if s.steeple:
                self.assertTrue(np.isfinite(b.build([(s, 0., 0.)])[0]).all())
        self.assertIn("espadana", seen)

    def test_materials_ship(self):
        art = ROOT / "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/es_houses/main.materials.json"
        self.assertEqual(set(json.loads(art.read_text())), set(es.MATERIALS))
        self.assertTrue(set(es.MATERIALS) <= set(b.MATERIALS))

    def test_the_tables_are_in_the_cache_key(self):
        code = "import revisit; print(revisit.code_key())"
        run = lambda env: subprocess.check_output([sys.executable, "-c", code], cwd=ROOT / "server", text=True,
                                                  env={**os.environ, "BNE_ES_HOUSES": env}).strip()
        self.assertNotEqual(run("on"), run("off"))
        es.data_bytes.cache_clear()
        self.addCleanup(es.data_bytes.cache_clear)
        a = es.signature.__wrapped__()
        with tempfile.TemporaryDirectory() as d:
            for p in ("es_styles.json", "es_provinces.bin"):
                (Path(d) / p).write_bytes((es.DATA / p).read_bytes() + (b" " if "styles" in p else b""))
            with patch.object(es, "DATA", Path(d)):
                es.data_bytes.cache_clear()
                self.assertNotEqual(es.signature.__wrapped__(), a)


class GroundTest(On):
    """Spain's built-up land paved (surface.spain_paving, genground.base_kinds): there only, and only on."""

    def grid(self, lat, lon, n=64):
        la, lo = np.meshgrid(np.linspace(lat, lat + .002, n), np.linspace(lon, lon + .0025, n), indexing="ij")
        return np.full(la.shape, 50, np.uint8), la, lo

    def test_only_in_spain(self):
        for lat, lon, inside in ((41.3918, 2.1658, True), (40.42, -3.70, True), (28.10, -15.41, True),
                                 (42.70, 2.90, False), (38.71, -9.14, False), (36.14, -5.35, False),
                                 (42.51, 1.52, False), (48.85, 2.35, False), (40.71, -74.0, False)):
            with tempfile.TemporaryDirectory() as d, borders(border_folder(d)):
                self.assertEqual(bool(es.in_spain(np.array([lat]), np.array([lon]))[0]), inside, (lat, lon))

    def test_built_up_land_is_paved(self):
        import genground
        import surface
        cls, la, lo = self.grid(41.3918, 2.1658)
        out = surface.classify(cls, np.zeros(cls.shape), 1.0, la, lo)
        self.assertEqual(set(np.unique(out).tolist()), {surface.LAWN, surface.PAVERS})
        self.assertGreater((out == surface.PAVERS).mean(), .7)
        kinds = genground.base_kinds(cls, la, lo)
        self.assertTrue(np.array_equal(kinds == genground.LAWN, out == surface.LAWN))     # (the same patches)
        self.assertTrue(((kinds == genground.CONCRETE) | (kinds == genground.LAWN)).all())

    def test_other_classes_and_places_unchanged(self):
        import genground
        import surface
        for lat, lon in ((41.3918, 2.1658), (48.85, 2.35)):
            cls, la, lo = self.grid(lat, lon)
            cls[: cls.shape[0] // 2] = 10
            with patch.object(es, "ON", False):
                off = surface.classify(cls, np.zeros(cls.shape), 1.0, la, lo)
                off_k = genground.base_kinds(cls, la, lo)
            on = surface.classify(cls, np.zeros(cls.shape), 1.0, la, lo)
            on_k = genground.base_kinds(cls, la, lo)
            self.assertTrue(np.array_equal(on[cls == 10], off[cls == 10]))
            self.assertTrue(np.array_equal(on_k[cls == 10], off_k[cls == 10]))
            if lat > 45:                                    # (Paris: nothing changes)
                self.assertTrue(np.array_equal(on, off) and np.array_equal(on_k, off_k))


@contextlib.contextmanager
def borders(folder=None, env=None):
    """regionaldata, countrybounds and the look's own decision as a fresh process has them: the border data of folder
    (None: none), the run's decision env (None: this process decides); as they were afterwards."""
    import blockcache
    import countrybounds
    import germany
    import regionaldata
    import revisit
    keep = {k: v for k, v in os.environ.items() if k not in ("BNE_REGIONAL_DIR", "BNGE_ES_BORDERS")}
    keep.update({"BNGE_ES_BORDERS": env} if env else {})

    def fresh():
        countrybounds._loaded.cache_clear()
        germany._failed[:] = [-float("inf"), 0]
        getattr(es, "_borders", [])[:] = []
        es.signature.cache_clear()
    fresh()
    try:
        with patch.dict(os.environ, keep, clear=True), patch.object(regionaldata, "LOCAL", str(folder) if folder else None), \
                patch.object(revisit, "_code", []), patch.object(revisit, "_switches", []), \
                patch.object(blockcache, "_code", []), \
                patch.object(regionaldata, "_state", {"cache": None, "fetcher": None, "pages": None, "cells": {}}):
            yield
    finally:
        fresh()


def border_folder(d, built="es-test-1"):
    """A regional data folder with rough borders: the country at each of BordersTest's places a 0.01 deg square."""
    import hashlib
    import build_regional_data
    import countrybounds
    parts = {}
    for code, la, lo in BORDER_PLACES:
        x0, y0, x1, y1 = lo - .005, la - .005, lo + .005, la + .005
        parts.setdefault(code, []).append([[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]])
    rows = [(c, [ring]) for c, rings in parts.items() for ring in rings]
    body = build_regional_data.band_file(rows, sorted(parts), tol=0.)
    (Path(d) / countrybounds.FILE).write_bytes(body)
    (Path(d) / "manifest.json").write_text(json.dumps(
        {"built": built, "files": {countrybounds.FILE: hashlib.sha256(body).hexdigest()}}))
    return d


HENDAYE, GIBRALTAR_N = (43.3587, -1.7745), (36.1500, -5.3480)       # up to ~700 m outside a province's outline
LE_PERTHUS_ES = (42.4627, 2.8640)       # Spain by the fine borders, just off its province's rough outline
IRUN = (43.3380, -1.7890)               # inside its province's outline
LAS_PALMAS = (28.10, -15.41)            # its sea front, just off its province's outline
BORDER_PLACES = (("FR", *HENDAYE), ("GI", *GIBRALTAR_N), ("ES", *LE_PERTHUS_ES), ("ES", *IRUN),
                 ("ES", *LAS_PALMAS))


class BordersTest(On):
    """The provinces' outlines are rough (~200 m): only the project's fine borders tell what lies just off them, and
    whether this run has those is in the keys. No network."""

    def faults(self, fn):
        import revisit
        before = revisit.faults()
        got = fn()
        return got, revisit.faults() - before

    def test_without_the_fine_borders_only_the_outline_is_spain(self):
        with borders(), self.assertLogs("countrybounds", "WARNING"):
            for p in (HENDAYE, GIBRALTAR_N, LE_PERTHUS_ES):
                self.assertIsNone(es.province(*p), p)
            got, n = self.faults(lambda: es.province(*IRUN))
            self.assertEqual((got, n), ("20", 0))           # (its key says the borders are absent: kept)

    def test_with_them_a_place_just_off_the_outline_is_spain_where_they_say_so(self):
        with tempfile.TemporaryDirectory() as d, borders(border_folder(d)):
            got, n = self.faults(lambda: [es.province(*p) for p in (HENDAYE, GIBRALTAR_N, LE_PERTHUS_ES, IRUN)])
            self.assertEqual((got, n), ([None, None, "17", "20"], 0))

    def test_the_state_of_the_borders_is_in_the_keys(self):
        import revisit
        sigs, keys = [], []
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as d2:
            for folder in (None, border_folder(d), border_folder(d2, "es-test-2")):
                with borders(folder), patch.object(revisit, "_code", []), patch.object(revisit, "_switches", []):
                    sigs.append(es.signature())
                    keys.append((revisit.code_key(), revisit.switches_key(), revisit.plans_switches_key()))
        self.assertEqual(len(set(sigs)), 3)
        self.assertEqual([len({k[i] for k in keys}) for i in range(3)], [3, 3, 1])      # (no plan reads them)

    def test_a_failed_read_is_not_kept(self):
        import countrybounds
        import germany
        with tempfile.TemporaryDirectory() as d, borders(border_folder(d)):
            es.signature()                                  # (the key names the borders ...)
            raising = unittest.mock.Mock(codes_at=unittest.mock.Mock(side_effect=ValueError("bad band")),
                                         at=unittest.mock.Mock(return_value=None))
            for broken in (dict(return_value=countrybounds.Absent()), dict(side_effect=OSError("gone")),
                           dict(return_value=raising)):
                germany._failed[:] = [-float("inf"), 0]
                with patch.object(countrybounds, "bundled", **broken):          # (... and they cannot be read)
                    got, n = self.faults(lambda: (es.province(*LE_PERTHUS_ES), es.province(*IRUN)))
                self.assertEqual(got, (None, "20"))
                self.assertGreaterEqual(n, 2, broken)

    def test_the_run_decides_once_whoever_asks_first(self):
        """Borders that arrive (or go) during a run change neither the answers nor the key: every process of the run
        has the decision made before the workers start, whatever it finds itself."""
        with tempfile.TemporaryDirectory() as d:
            border_folder(d)
            with borders():
                es.start_run()
                absent = os.environ["BNGE_ES_BORDERS"]
                key = es.signature()
            with borders(d):
                es.start_run()
                there = os.environ["BNGE_ES_BORDERS"]
                key_there = es.signature()
            self.assertNotEqual(key, key_there)
            for order in ((LE_PERTHUS_ES, HENDAYE, IRUN), (IRUN, HENDAYE, LE_PERTHUS_ES)):
                with borders(d, env=absent):                # (a worker started once the file was there)
                    got, n = self.faults(lambda: {p: es.province(*p) for p in order})
                    self.assertEqual((got, n), ({LE_PERTHUS_ES: None, HENDAYE: None, IRUN: "20"}, 0))
                    self.assertEqual(es.signature(), key)
                with borders(d, env=there):
                    got, n = self.faults(lambda: {p: es.province(*p) for p in order})
                    self.assertEqual((got, n), ({LE_PERTHUS_ES: "17", HENDAYE: None, IRUN: "20"}, 0))
                    self.assertEqual(es.signature(), key_there)
                with borders(env=there):                    # (a worker that cannot read what the key names)
                    got, n = self.faults(lambda: es.province(*LE_PERTHUS_ES))
                    self.assertIsNone(got)
                    self.assertGreater(n, 0)
                    self.assertEqual(es.signature(), key_there)

    def test_a_slow_border_file_does_not_hold_the_start(self):
        """The start waits BORDERS_WAIT_S at most: then the run goes without the fine borders, whatever comes later; the
        next start has them. No network: the file held back by an event."""
        import threading
        import time
        import regionaldata
        import revisit
        there, asked, real = threading.Event(), [], regionaldata.file
        self.addCleanup(there.set)

        def slow(name):
            asked.append(threading.current_thread())
            there.wait(20)
            return real(name)
        with tempfile.TemporaryDirectory() as d, borders(border_folder(d)):
            with patch.object(regionaldata, "file", slow), patch.object(es, "BORDERS_WAIT_S", .2, create=True), \
                    self.assertLogs("spainhouses", "WARNING"):
                t0 = time.monotonic()
                es.start_run()
                self.assertLess(time.monotonic() - t0, 10.)
                self.assertTrue(os.environ["BNGE_ES_BORDERS"].endswith(":absent"))
                key, before = es.signature(), revisit.faults()
                self.assertIsNone(es.province(*LE_PERTHUS_ES))
                self.assertTrue(asked[0].daemon)            # (it holds up no exit of the server either)
                there.set()                                 # (the file arrives late)
                asked[0].join(20)
                self.assertFalse(asked[0].is_alive())
                self.assertEqual([es.province(*p) for p in (LE_PERTHUS_ES, HENDAYE, IRUN)], [None, None, "20"])
                self.assertEqual((es.signature(), revisit.faults()), (key, before))
            with borders(d):                                # (the next start)
                es.start_run()
                self.assertEqual(es.province(*LE_PERTHUS_ES), "17")
                self.assertNotEqual(es.signature(), key)

    def test_half_a_border_file_is_none(self):
        """A border file cut short on the disk (a server stopped while it came) fails its checksum: the run goes
        without, and the next start fetches it again. A part file beside it is never read."""
        import countrybounds
        import regionaldata

        class Net:
            def __init__(self, folder):
                self.folder = folder

            def get(self, url, kind="demand", **_):
                if self.folder is None:
                    raise OSError("offline")
                return unittest.mock.Mock(body=(Path(self.folder) / url.rsplit("/", 1)[-1]).read_bytes(), headers={})

        def start(net):
            with borders(), patch.dict(os.environ), self.assertLogs(level="INFO"):
                os.environ.pop("BNGE_PAGES_SESSION", None)
                import pagesdata
                pagesdata.session_reset()
                regionaldata.configure(cache, net)
                import logging
                logging.getLogger("spainhouses").info("start")
                es.start_run()
                return os.environ["BNGE_ES_BORDERS"], es.province(*LE_PERTHUS_ES)
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as cache:
            border_folder(d)
            whole = (Path(d) / countrybounds.FILE).read_bytes()
            got = start(Net(d))
            self.assertEqual((got[0].endswith(":absent"), got[1]), (False, "17"))
            kept = [p for p in Path(cache).rglob(countrybounds.FILE)]
            self.assertEqual([p.read_bytes() for p in kept], [whole])
            kept[0].write_bytes(whole[:len(whole) // 2])
            kept[0].with_name(countrybounds.FILE + ".1-2.part").write_bytes(whole[:9])
            got = start(Net(None))
            self.assertEqual((got[0].endswith(":absent"), got[1]), (True, None))
            self.assertEqual(start(Net(d))[1], "17")
            self.assertEqual(kept[0].read_bytes(), whole)

    def test_borders_of_another_build_are_not_the_runs(self):
        """A process that reads another build of the borders than the decision it was handed: the outlines alone, and
        what it builds is not kept."""
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as d2:
            with borders(border_folder(d)):
                es.start_run()
                run = os.environ["BNGE_ES_BORDERS"]
            with borders(border_folder(d2, "es-test-2"), env=run):
                got, n = self.faults(lambda: es.province(*LE_PERTHUS_ES))
                self.assertIsNone(got)
                self.assertGreater(n, 0)

    def test_a_key_made_too_early_keeps_its_decision(self):
        """start_run after a key of this process was made: said as an error, and the workers get the decision that key
        was made with, not another."""
        import blockcache
        import revisit
        with tempfile.TemporaryDirectory() as d:
            border_folder(d)
            for early in (revisit.code_key, revisit.switches_key, blockcache._code_id):
                with borders(), patch.object(revisit, "_code", []), patch.object(revisit, "_switches", []), \
                        patch.object(blockcache, "_code", []):
                    import countrybounds
                    import regionaldata
                    early()
                    key, first = revisit.code_key(), es.borders()
                    countrybounds._loaded.cache_clear()
                    with patch.object(regionaldata, "LOCAL", d), self.assertLogs("spainhouses", "ERROR"):
                        es.start_run()                      # (the file there by now)
                    self.assertEqual((os.environ["BNGE_ES_BORDERS"], es.borders()), (first, first))
                    revisit._code.clear()
                    self.assertEqual(revisit.code_key(), key)       # (a worker's)

    def test_the_server_decides_before_its_first_key(self):
        """earthd: before the block cache's warm-up and the generation's record (threads that ask revisit.code_key),
        after the weekly builds' session."""
        src = (ROOT / "server/earthd.py").read_text("utf-8")
        at = src.index("spainhouses.start_run")
        self.assertLess(src.index("pagesdata.start_session("), at)
        self.assertLess(at, src.index("blockcachemod.warm()"))
        self.assertLess(at, src.index("target=revisitmod.register"))

    def test_off_reads_nothing_and_moves_no_key(self):
        import countrybounds
        import geodesy
        import germany
        import regionaldata
        import revisit

        def refused(*a, **k):
            raise AssertionError("asked with BNE_ES_HOUSES off")
        frame = geodesy.EnuFrame(*IRUN)
        with patch.object(es, "ON", False), patch.object(revisit, "_code", []), \
                patch.object(revisit, "_switches", []), borders(env="left-by-another-run"):
            with patch.object(es, "data_bytes", refused), patch.object(es, "signature", refused), \
                    patch.object(countrybounds, "bundled", refused), patch.object(regionaldata, "manifest", refused), \
                    patch.object(germany, "signature", refused), patch.object(germany, "_index", refused):
                es.start_run()
                self.assertNotIn("BNGE_ES_BORDERS", os.environ)     # (blockcache.env_key holds BNGE_ names)
                off = revisit.code_key(), revisit.switches_key(), revisit.plans_switches_key()
                self.assertIsNone(es.style(*IRUN))
                self.assertFalse(es.touches(frame, (-10., -10., 10., 10.)))
                self.assertFalse(es.needs_residential_land(frame, (-10., -10., 10., 10.)))
                self.assertFalse(es.in_spain(np.array([IRUN[0]]), np.array([IRUN[1]])).any())
                self.assertFalse(es.credited_near(None, *IRUN, 1000))
                self.assertEqual(b.region_style(*IRUN).name, "mediterranean")
                self.assertIsNone(self.house(*IRUN, 10).fr_house)
            env = {k: v for k, v in os.environ.items() if k != "BNE_ES_HOUSES"}
        code = "import sys; sys.modules['spainhouses'] = type(sys)('spainhouses'); sys.modules['spainhouses'].ON = False; " \
               "import revisit; print(revisit.code_key(), revisit.switches_key(), revisit.plans_switches_key())"
        out = subprocess.check_output([sys.executable, "-c", code], cwd=ROOT / "server", text=True, env=env)
        self.assertEqual(tuple(out.split()), off)           # (the keys of a server without the look's module)


class DeterminismTest(unittest.TestCase):
    def test_no_float_powers(self):
        """CONTRIBUTING: the same bits on every machine: products, not ** (pow is the platform's)."""
        import re
        for name in ("spainhouses", "spainhouse_mesh"):
            code = re.sub(r"#.*|\"\"\"[\s\S]*?\"\"\"", "", (ROOT / "server" / f"{name}.py").read_text("utf-8"))
            self.assertNotRegex(code, r"[^*]\*\*[^*]", name)


class DataCacheTest(unittest.TestCase):
    """The look's tables: one read a process, bounded, and in every key that can hand out an older build (a stale revisit under the same switches served buildings of older tables; a link read past the key)."""

    def setUp(self):
        import spainhouses
        self.sh = spainhouses
        spainhouses.data_bytes.cache_clear()
        spainhouses.signature.cache_clear()
        self.addCleanup(spainhouses.data_bytes.cache_clear)
        self.addCleanup(spainhouses.signature.cache_clear)

    def test_switches_key_follows_the_tables(self):
        import revisit
        from unittest import mock
        keys = []
        for sig in ("tables-a", "tables-b"):
            with mock.patch.object(self.sh, "ON", True), mock.patch.object(self.sh, "signature", lambda s=sig: s), \
                    mock.patch.object(revisit, "_switches", []):
                keys.append((revisit.switches_key(), revisit.plans_switches_key()))
        self.assertNotEqual(keys[0][0], keys[1][0])     # an older generation of other tables is no stand-in
        self.assertEqual(keys[0][1], keys[1][1])        # the road plans do not depend on them
        with mock.patch.object(self.sh, "ON", False), mock.patch.object(revisit, "_switches", []):
            off = revisit.switches_key()
        with mock.patch.object(self.sh, "ON", False), mock.patch.object(self.sh, "signature", lambda: "x"), \
                mock.patch.object(revisit, "_switches", []):
            self.assertEqual(revisit.switches_key(), off)   # off: the key as without the look

    def test_files_are_bounded_and_read_once(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "es_styles.json").write_bytes(b"{}")
            (d / "es_provinces.bin").write_bytes(b"x" * 200)
            with mock.patch.object(self.sh, "DATA", d), mock.patch.object(self.sh, "MAX_FILE_BYTES", 100):
                self.assertEqual(self.sh.data_bytes("es_styles.json"), b"{}")
                with self.assertRaises(ValueError):
                    self.sh.data_bytes("es_provinces.bin")                          # too big
                with self.assertRaises(ValueError):
                    self.sh.data_bytes("../secrets.json")                           # not one of its files
                (d / "es_styles.json").write_bytes(b"{\"changed\": 1}")
                self.assertEqual(self.sh.data_bytes("es_styles.json"), b"{}")       # the bytes first read stay
                with self.assertRaises(ValueError):
                    self.sh.data_path("es_styles.json")                             # and a reader by path is stopped

    def test_a_link_is_not_read(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "real.json").write_bytes(b"{}")
            try:
                os.symlink(d / "real.json", d / "es_styles.json")
            except (OSError, NotImplementedError):
                self.skipTest("no symbolic links here")
            with mock.patch.object(self.sh, "DATA", d), self.assertRaises(ValueError):
                self.sh.data_bytes("es_styles.json")


class CreditsTest(unittest.TestCase):
    """The overlay's credits (credits.FEATURES, through the native host's credited_near calls): the Spanish look
    named in Spain only, and only with its switch on."""

    def test_the_look_is_credited_in_spain_only(self):
        with patch.object(es, "ON", True):
            self.assertTrue(es.credited_near(None, 41.3870, 2.1700, 1000))      # Barcelona
            self.assertFalse(es.credited_near(None, 48.8566, 2.3522, 1000))     # Paris
        with patch.object(es, "ON", False):
            self.assertFalse(es.credited_near(None, 41.3870, 2.1700, 1000))

    def test_the_ids_have_their_credit(self):
        import credits
        for k in ("bld:spain-es",):
            self.assertIn(k, credits.FEATURES)
            self.assertIn(k, credits.LONG)

    def test_the_outlines_licence_ships(self):
        """es-atlas is MIT: its notice goes with the bundled outlines, in the repository and in the package, and
        CREDITS.md says where."""
        import package
        rel = "docs/licenses/es-atlas-LICENSE.txt"
        text = (ROOT / rel).read_text("utf-8")
        self.assertIn("Copyright (c) 2016-2018 Mart\u00edn Gonz\u00e1lez", text)
        self.assertIn("The above copyright notice and this permission notice shall be included in all", text)
        self.assertIn(rel, package.collect())       # (the apps too: test_licence_texts)
        row = next(r for r in (ROOT / "CREDITS.md").read_text("utf-8").splitlines() if "es_provinces.bin" in r)
        self.assertIn(rel, row)


if __name__ == "__main__":
    unittest.main()
