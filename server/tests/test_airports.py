"""OurAirports data (server/airports.py): parsing into runways (both ends, lengths, widths, surfaces ->
BeamNG ground models, elevations ft -> m, headings, displaced thresholds), the placement qualities
(surveyed / derived / arp) and the skip counts, helipads, determinism (row order, ids), the spatial
queries (near, in_cell against a brute-force sampling, groups), the download / weekly refresh / last
good copy logic of Store behind a fake netfetch transport and a fake wall clock, the host policy, the
cache directory's place in cache.py, and the CLI. No network."""
import contextlib
import gzip
import io
import json
import os
import pickle
import random
import sys
import tempfile
import unittest
from dataclasses import astuple, replace
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import airportfixtures as af  # noqa: E402
import airports  # noqa: E402
import cache as cachemod  # noqa: E402
import mapcells  # noqa: E402
import netfetch  # noqa: E402
import runwaygeom  # noqa: E402

DAY = 86400.0
T0 = 1_791_700_000.0


class SurfaceTest(unittest.TestCase):
    def test_codes(self):
        cases = {"ASP": ("asphalt", "ASPHALT"), "ASPH-G": ("asphalt", "ASPHALT"), "ASPH-P": ("asphalt", "ASPHALT_OLD"),
                 "CON": ("concrete", "ASPHALT"), "CONC-F": ("concrete", "ASPHALT"), "PEM": ("asphalt", "ASPHALT"),
                 "TURF-G": ("grass", "GRASS"), "Grass": ("grass", "GRASS"), "GRASS / SOD": ("grass", "GRASS"),
                 "Grassed brown clay": ("grass", "GRASS"), "GRE": ("gravel", "GRAVEL"), "GVL": ("gravel", "GRAVEL"),
                 "Piçarra": ("gravel", "GRAVEL"), "Earth": ("dirt", "DIRT"), "TRTD-DIRT": ("dirt", "DIRT"),
                 "SAND": ("sand", "SAND"), "WATER": ("water", None), "MATS": ("mats", "METAL"),
                 "ASPH/ CONC": ("asphalt", "ASPHALT"), "Brick": ("brick", "COBBLESTONE"), "ICE": ("ice", "ICE")}
        for raw, (cls, gm) in cases.items():
            c, _, g, paved, known = airports.surface_class(raw)
            self.assertEqual((c, g), (cls, gm), raw)
            self.assertTrue(known, raw)
            self.assertEqual(paved, cls in airports.PAVED, raw)

    def test_condition(self):
        self.assertEqual(airports.surface_class("TURF-F")[1], "fair")
        self.assertEqual(airports.surface_class("ASPH")[1], None)

    def test_unknown_follows_lighting(self):
        for raw in ("", "UNK", "X", "G", "N"):          # empty, unknown, the undocumented one-letter codes
            c, _, g, paved, known = airports.surface_class(raw, lighted=True)
            self.assertEqual((c, g, paved, known), ("asphalt", "ASPHALT", True, False))
            c, _, g, paved, known = airports.surface_class(raw, lighted=False)
            self.assertEqual((c, g, paved, known), ("dirt", "DIRT", False, False))

    def test_every_ground_model_exists(self):
        names = {"ASPHALT", "ASPHALT_OLD", "COBBLESTONE", "GRASS", "GRAVEL", "DIRT", "SAND", "SNOW", "ICE",
                 "METAL", "WOOD"}            # gameengine.zip art/groundmodels.json (0.39.4)
        self.assertTrue({g for g in airports.GROUND_MODEL.values() if g} <= names)


class ParseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = af.db()
        cls.by = {r.id: r for r in cls.db.runways}

    def test_surveyed(self):
        r = self.by[101]
        self.assertEqual(r.quality, "surveyed")
        self.assertAlmostEqual(r.length_m, 3000.0, delta=0.05)
        self.assertAlmostEqual(r.le.heading, 90.0, delta=0.01)
        self.assertAlmostEqual(r.he.heading, 270.0, delta=0.01)
        self.assertAlmostEqual(r.le.elev_m, 330 * 0.3048)
        self.assertEqual(r.le.elev_source, "data")
        self.assertAlmostEqual(r.le.displaced_m, 600 * 0.3048)
        self.assertEqual(r.he.displaced_m, 0.0)
        self.assertEqual((r.surface, r.ground_model, r.paved, r.lighted, r.closed), ("asphalt", "ASPHALT", True, True, False))
        self.assertAlmostEqual(r.width_m, 150 * 0.3048, delta=1e-9)
        self.assertEqual(r.key, "oa:101")
        self.assertEqual(r.name, "KTST 09/27")

    def test_derived_from_one_end(self):
        r = self.by[301]
        self.assertEqual(r.quality, "derived")
        self.assertEqual((r.le.position, r.he.position), ("computed", "data"))
        # the computed le end lies 900 m from the he end, back along the heading
        brg, dist = airports._bearing(r.le.lat, r.le.lon, r.he.lat, r.he.lon)
        self.assertAlmostEqual(dist, round(900 / 0.3048) * 0.3048, delta=0.05)
        self.assertAlmostEqual(brg, 120.0, delta=0.05)

    def test_arp_only_for_a_single_runway(self):
        r = self.by[601]
        self.assertEqual(r.quality, "arp")
        lat, lon = r.center
        self.assertAlmostEqual(lat, 45.3, places=6)
        self.assertAlmostEqual(lon, 7.3, places=6)
        self.assertEqual(r.width_source, "default")
        self.assertEqual(r.width_m, 18.0)               # unpaved, code 2
        self.assertIn("width_default", r.flags)
        self.assertNotIn(302, self.by)                  # SKEW has two runways: no arp placement
        self.assertNotIn(602, self.by)                  # neither ends nor heading

    def test_skip_counts(self):
        st = self.db.stats
        self.assertEqual(st["skip_no_position"], 2)     # 302, 602
        self.assertEqual(st["quality_surveyed"] + st["quality_derived"] + st["quality_arp"], st["runways"])
        self.assertEqual(st["helipads"], 2)
        self.assertEqual(st["runway_rows"], 12)

    def test_helipads_apart(self):
        hp = {h.id: h for h in self.db.helipads}
        self.assertEqual(set(hp), {401, 402})
        self.assertEqual(hp[401].position, "data")
        self.assertEqual((hp[402].lat, hp[402].lon, hp[402].position), (45.0, 7.02, "airport"))
        self.assertNotIn(401, self.by)

    def test_elevation_fallback(self):
        a, r, _ = af.world()
        rows = af.to_csv([af.airport(1, "E1", 10, 10, 1000)], af.AIRPORT_COLS)
        rw = af.to_csv([af.runway(1, af.airport(1, "E1", 10, 10, 1000), 10, 10, 0, 1000, le_elev_ft=None)],
                       af.RUNWAY_COLS)
        x = airports.AirportDB.from_csv(rows, rw).runways[0]
        self.assertEqual((x.le.elev_source, x.he.elev_source), ("airport", "data"))
        self.assertAlmostEqual(x.le.elev_m, 304.8)
        self.assertIn("le_elev_airport", x.flags)

    def test_inconsistent_ends_skipped(self):
        ap = af.airport(1, "BAD", 10, 10)
        row = af.runway(1, ap, 10, 10, 0, 3000, length_ft=1000)      # 3 km apart, "1000 ft" long
        x = airports.AirportDB.from_csv(af.to_csv([ap], af.AIRPORT_COLS), af.to_csv([row], af.RUNWAY_COLS))
        self.assertEqual(x.runways, [])
        self.assertEqual(x.stats["skip_inconsistent_ends"], 1)
        row = af.runway(1, ap, 10, 10, 0, 3000, length_ft=round(2700 / 0.3048))   # 10 % off: kept, flagged
        x = airports.AirportDB.from_csv(af.to_csv([ap], af.AIRPORT_COLS), af.to_csv([row], af.RUNWAY_COLS))
        self.assertIn("length_mismatch", x.runways[0].flags)

    def test_missing_columns(self):
        with self.assertRaises(airports.DataError):
            airports.AirportDB.from_csv(b"id,ident\n1,X\n", af.world()[1])

    def test_row_order_does_not_matter(self):
        a, r, _ = af.world()
        lines = r.decode().splitlines()
        body = lines[1:]
        random.Random(3).shuffle(body)
        r2 = ("\n".join([lines[0]] + body) + "\n").encode()
        d1 = airports.AirportDB.from_csv(a, r)
        d2 = airports.AirportDB.from_csv(a, r2)
        self.assertEqual(d1.runways, d2.runways)
        self.assertEqual(d1.helipads, d2.helipads)
        self.assertEqual([x.id for x in d1.runways], sorted(x.id for x in d1.runways))
        self.assertNotEqual(d1.snapshot, d2.snapshot)       # the snapshot names the bytes

    def test_designator(self):
        self.assertEqual(airports.designator("09", 87.0), (9, "", False))
        self.assertEqual(airports.designator("27R", 0.0), (27, "R", False))
        self.assertEqual(airports.designator("N", 4.0), (36, "", True))
        self.assertEqual(airports.designator("", 123.0), (12, "", True))


class QueryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = af.db()

    def test_near(self):
        res = self.db.near(45.0, 7.0, 3000)
        ids = [r.id for _, r in res]
        self.assertEqual(ids[:2], [101, 102])           # both cross near the point
        self.assertNotIn(103, ids)                      # closed: only on request
        self.assertIn(103, [r.id for _, r in self.db.near(45.0, 7.0, 3000, include_closed=True)])
        d = [x for x, _ in res]
        self.assertEqual(d, sorted(d))
        self.assertAlmostEqual(res[0][0], 0.0, delta=1.0)
        self.assertEqual(self.db.near(45.3, 7.3, 2000), [])                                 # arp excluded
        self.assertEqual([r.id for _, r in self.db.near(45.3, 7.3, 2000, min_quality="arp")], [601])
        self.assertEqual(self.db.near(45.2, 7.2, 2000), [])                                 # closed airport

    def test_near_distance_to_segment(self):
        r = next(x for x in self.db.runways if x.id == 101)
        lat, lon = airports._offset(*r.center, 0.0, 500.0)     # 500 m north of the middle
        (d, got), = [x for x in self.db.near(lat, lon, 600) if x[1].id == 101]
        self.assertAlmostEqual(d, 500.0, delta=0.5)
        self.assertFalse([x for x in self.db.near(lat, lon, 450) if x[1].id == 101])

    def test_in_cell_matches_sampling(self):
        r = next(x for x in self.db.runways if x.id == 102)
        g = runwaygeom.geometry(r)
        s0, s1, th = g.reach_rect(runwaygeom.B_MAX)
        ss, tt = np.meshgrid(np.linspace(s0, s1, 120), np.linspace(-th, th, 40))
        lat, lon = g.latlon(ss.ravel(), tt.ravel())
        cells = {mapcells.cell_of(a, b) for a, b in zip(lat, lon)}
        for k in cells:
            self.assertIn(102, [x.id for x in self.db.in_cell(k)], k)
        far = {mapcells.CellKey(14, k.x + dx, k.y + dy) for k in cells for dx in (-3, 3) for dy in (-3, 3)} - cells
        for k in far:
            self.assertNotIn(102, [x.id for x in self.db.in_cell(k)])

    def test_in_cell_margin(self):
        r = next(x for x in self.db.runways if x.id == 201)
        k = mapcells.cell_of(*r.center)
        self.assertEqual([x.id for x in self.db.in_cell(k, margin_m=0.0)], [201])

    def test_groups(self):
        g = self.db.group(next(x for x in self.db.runways if x.id == 102))
        self.assertEqual([x.id for x in g], [101, 102])         # longest first; 103 is closed
        g = self.db.group(next(x for x in self.db.runways if x.id == 102), include_closed=True)
        self.assertEqual([x.id for x in g], [101, 102, 103])
        k = mapcells.cell_of(45.0, 7.0)
        self.assertEqual([[x.id for x in gg] for gg in self.db.groups_in_cell(k)], [[101, 102]])

    def test_helipads_near(self):
        self.assertEqual([h.id for _, h in self.db.helipads_near(45.0, 7.02, 100)], [401, 402])

    def test_lean_grades_the_same(self):
        """The workers' copy (lean(): runways only) answers the grading's queries as the full snapshot."""
        lean = self.db.lean()
        self.assertEqual(lean.airports, {})
        self.assertEqual(lean.helipads, [])
        for r in self.db.runways:
            k = mapcells.cell_of(*r.center)
            for kk in (k, mapcells.CellKey(14, k.x + 1, k.y), mapcells.CellKey(14, k.x, k.y - 1)):
                for closed in (False, True):
                    self.assertEqual([[x.id for x in g] for g in lean.groups_in_cell(kk, include_closed=closed)],
                                     [[x.id for x in g] for g in self.db.groups_in_cell(kk, include_closed=closed)])
        self.assertTrue(self.db.helipads)               # (the full one keeps them)


class RunwayTableTest(unittest.TestCase):
    """The run file's runways as columns (airports.RunwayTable, write_run / read_run): every row back as it was, the
    grading's queries with the same answers in the same order, and only the runways asked for made."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.full = af.db()
        path, sha = airports.write_run(self.tmp.name, self.full.lean())
        self.addCleanup(airports.release_run, path)
        self.run_db = airports.read_run(path, sha)

    def test_rows_come_back_as_they_were(self):
        got, want = self.run_db.runways, self.full.runways
        self.assertIsInstance(got, airports.RunwayTable)
        self.assertEqual(len(got), len(want))
        self.assertEqual([repr(r) for r in got], [repr(r) for r in want])
        self.assertEqual([[type(v) for v in astuple(r)] for r in got], [[type(v) for v in astuple(r)] for r in want])
        self.assertEqual(got, want)
        self.assertEqual(repr(got[-1]), repr(want[-1]))
        self.assertEqual(got[1:4], want[1:4])
        self.assertIs(got[np.int64(2)], got[2], "one object a row")
        for i in (len(want), -len(want) - 1):
            with self.assertRaises(IndexError):
                got[i]

    def test_columns_keep_values_and_types(self):
        for vals in ([1.5, -0.0, 1e-300], [None, 2.0, None], [1, 2 ** 40, -3], [1, 2 ** 63], [True, False],
                     ["a", None, "a"], [("x", "y"), (), ("x", "y")], [1, 1.0, True], [None, None], [("x", 1)], []):
            col = airports._pack_column(vals)
            got = [airports._unpack_value(col, i) for i in range(len(vals))]
            self.assertEqual([(type(v), repr(v)) for v in got], [(type(v), repr(v)) for v in vals], vals)

    def test_only_the_runways_asked_for_are_made(self):
        table = self.run_db.runways
        self.assertEqual(table._made, {}, "none at the load")
        self.run_db.groups_in_box(-89.0, 10.0, -88.9, 10.1)
        self.assertEqual(table._made, {})
        self.assertTrue(self.run_db.groups_in_cell(mapcells.cell_of(*self.full.runways[0].center)))
        self.assertTrue(0 < len(table._made) < len(table))

    def test_every_query_answers_the_same(self):
        lean, run = self.full.lean(), self.run_db

        def rows(rs):
            return [repr(r) for r in rs]
        for k in ("_le", "_he", "_mid", "_half", "_qual", "_closed", "_mid_order", "_mid_lat", "_ok", "_ids", "_polar"):
            a, b = getattr(lean, k), getattr(run, k)
            self.assertEqual((a.dtype, a.shape, a.tobytes()), (b.dtype, b.shape, b.tobytes()), k)
        self.assertEqual((run._half_max, run.snapshot, run.summary()), (lean._half_max, lean.snapshot, lean.summary()))
        for q in airports.QUALITIES:
            for closed in (False, True):
                kw = {"min_quality": q, "include_closed": closed}
                for i, r in enumerate(self.full.runways):
                    mine, (la, lo) = run.runways[i], r.center
                    cell, box = mapcells.cell_of(la, lo), (la - 0.05, lo - 0.05, la + 0.05, lo + 0.05)
                    self.assertEqual([(d, repr(x)) for d, x in run.near(la, lo, 20000.0, **kw)],
                                     [(d, repr(x)) for d, x in lean.near(la, lo, 20000.0, **kw)])
                    self.assertEqual(rows(run.in_cell(cell, None, **kw)), rows(lean.in_cell(cell, None, **kw)))
                    self.assertEqual(rows(run.group(mine, **kw)), rows(lean.group(r, **kw)))
                    self.assertEqual(run.capped(mine, **kw), lean.capped(r, **kw))
                    self.assertEqual(run.count_near(mine, 6000.0, **kw), lean.count_near(r, 6000.0, **kw))
                    self.assertEqual([rows(g) for g in run.groups_in_cell(cell, **kw)],
                                     [rows(g) for g in lean.groups_in_cell(cell, **kw)])
                    self.assertEqual([rows(g) for g in run.groups_in_box(*box, **kw)],
                                     [rows(g) for g in lean.groups_in_box(*box, **kw)])
                    if lean._ok[i]:
                        self.assertEqual(run.influence_box(run.group(mine, **kw)),
                                         lean.influence_box(lean.group(r, **kw)))

    def test_an_empty_table(self):
        t = pickle.loads(pickle.dumps(airports.RunwayTable.of([])))
        self.assertEqual((len(t), bool(t), list(t), t.ids().tolist()), (0, False, [], []))


class FakeTransport:
    def __init__(self, files, gz=True):
        self.files, self.gz, self.calls, self.fail = dict(files), gz, [], None

    def request(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        if self.fail:
            return self.fail, {}, b"no"
        name = url.rsplit("/", 1)[1]
        body = self.files.get(name)
        if body is None:
            return 404, {}, b"missing"
        if self.gz and "gzip" in headers.get("Accept-Encoding", ""):
            return 200, {"Content-Type": "text/csv", "Content-Encoding": "gzip"}, gzip.compress(body)
        return 200, {"Content-Type": "text/csv"}, body


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        a, r, _ = af.world()
        self.files = {"airports.csv": a, "runways.csv": r}
        self.tr = FakeTransport(self.files)
        self.clock = Clock()
        pol = {h: replace(p, rate=1e9, burst=1e9, base_delay=0.0) for h, p in netfetch.POLICIES.items()}
        self.fetcher = netfetch.Fetcher(transport=self.tr, sleep=lambda s: None, policies=pol, wall=self.clock)
        self.store = airports.Store(self.tmp.name, self.fetcher, wall=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def gens(self):
        return sorted(d for d in os.listdir(self.store.root) if os.path.isdir(os.path.join(self.store.root, d)))

    def test_first_download_and_cache(self):
        db = self.store.load()
        self.assertEqual(len(self.tr.calls), 2)
        self.assertTrue(all(h["Accept-Encoding"] == "gzip" for _, h in self.tr.calls))
        self.assertTrue(all(u.startswith(airports.DATA_URL) for u, _ in self.tr.calls))
        self.assertEqual(db.stats["runways"], af.db().stats["runways"])
        p = self.store.pointer()
        self.assertEqual(p["snapshot"], db.snapshot)
        self.assertLess(p["wire_bytes"], sum(p["bytes"].values()))
        self.assertEqual(len(self.gens()), 1)
        # within the week: no request, same object
        self.clock.t += 6 * DAY
        self.assertIs(self.store.load(), db)
        self.assertEqual(len(self.tr.calls), 2)
        # a new Store (a restart) reads the disk copy
        db2 = airports.Store(self.tmp.name, self.fetcher, wall=self.clock).load()
        self.assertEqual(db2.runways, db.runways)
        self.assertEqual(len(self.tr.calls), 2)

    def test_weekly_refresh_new_content(self):
        self.store.load()
        old = self.gens()
        self.clock.t += 8 * DAY
        a, r, aps = af.world()
        self.tr.files["runways.csv"] = r + af.to_csv([af.runway(999, aps["KTST"], 45.01, 7.0, 90.0, 1200.0)],
                                                     af.RUNWAY_COLS).split(b"\n", 1)[1]
        db = self.store.load()
        self.assertEqual(len(self.tr.calls), 4)
        self.assertIn(999, [x.id for x in db.runways])
        self.assertEqual(len(self.gens()), 1)
        self.assertNotEqual(self.gens(), old)           # the old generation is gone
        self.assertTrue(all(c[1].get("Accept-Encoding") for c in self.tr.calls[2:]))

    def test_same_content_moves_the_check_time_only(self):
        self.store.load()
        gen = self.gens()
        self.clock.t += 8 * DAY
        self.store.load()
        self.assertEqual(self.gens(), gen)
        self.assertEqual(self.store.pointer()["checked"], self.clock.t)
        self.clock.t += 6 * DAY
        self.store.load()
        self.assertEqual(len(self.tr.calls), 4)

    def test_failed_refresh_keeps_the_copy_and_waits(self):
        db = self.store.load()
        self.clock.t += 8 * DAY
        self.tr.fail = 503
        with self.assertLogs("earthd.airports", "WARNING"):
            db2 = self.store.load()
        self.assertEqual(db2.runways, db.runways)
        n = len(self.tr.calls)
        p = self.store.pointer()
        self.assertTrue(p["error"])
        self.clock.t += airports.RETRY_S - 60          # not again before RETRY_S
        self.store.load()
        self.assertEqual(len(self.tr.calls), n)
        self.tr.fail = None
        self.clock.t += 120
        self.store.load()
        self.assertGreater(len(self.tr.calls), n)
        self.assertIsNone(self.store.pointer()["error"])

    def test_truncated_or_garbage_refused(self):
        self.store.load()
        gen = self.gens()
        self.clock.t += 8 * DAY
        lines = self.files["runways.csv"].split(b"\n")
        self.tr.files["runways.csv"] = b"\n".join(lines[:3]) + b"\n"         # 2 of 12 rows
        with self.assertLogs("earthd.airports", "WARNING"):
            self.store.load()
        self.assertEqual(self.gens(), gen)
        self.assertIn("refused", self.store.pointer()["error"])
        self.clock.t += airports.RETRY_S + 1
        self.tr.files["runways.csv"] = b"<html>sorry</html>"
        with self.assertLogs("earthd.airports", "WARNING"):
            self.store.load()
        self.assertEqual(self.gens(), gen)

    def test_offline(self):
        off = netfetch.Fetcher(offline=True)
        with self.assertRaises(airports.AirportsUnavailable):
            airports.Store(self.tmp.name, off, wall=self.clock).load()
        self.store.load()
        self.clock.t += 30 * DAY
        with self.assertLogs("earthd.airports", "WARNING"):
            db = airports.Store(self.tmp.name, off, wall=self.clock).load()     # the last good copy
        self.assertTrue(db.runways)

    def test_uncompressed_answer(self):
        self.tr.gz = False
        self.assertTrue(self.store.load().runways)

    def test_damaged_pointer_is_no_copy(self):
        self.store.load()
        with open(self.store.pointer_path, "w") as f:
            f.write("{not json")
        self.assertIsNone(self.store.pointer())
        self.store.load()                               # downloads again
        self.assertEqual(len(self.tr.calls), 4)


class PolicyTest(unittest.TestCase):
    def test_host_policy(self):
        p = netfetch.POLICIES[netfetch.host_of(airports.DATA_URL)]
        self.assertLessEqual(p.max_conc, 1)
        self.assertLessEqual(p.rate, 1.0)
        self.assertIsNotNone(p.daily_hard)
        self.assertTrue(p.offline_ok)

    def test_cache_keeps_the_copy(self):
        self.assertIn("airports", cachemod.KEPT)
        self.assertNotIn("airports", cachemod.MANAGED)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        a, r, _ = af.world()
        st = airports.Store(self.tmp.name, netfetch.Fetcher(offline=True), wall=lambda: T0)
        gen = "20260101T000000Z-test"
        d = os.path.join(st.root, gen)
        os.makedirs(d)
        for n, b in (("airports.csv", a), ("runways.csv", r)):
            with open(os.path.join(d, n), "wb") as f:
                f.write(b)
        st._write_pointer({"gen": gen, "downloaded": 4e9, "checked": 4e9, "rows": {}})   # "fresh" forever

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch("logging.basicConfig"):
            rc = airports.main(["--cache-dir", self.tmp.name, "--offline", *args])
        return rc, out.getvalue()

    def test_near(self):
        rc, out = self.run_cli("--near", "45.0,7.0", "--radius", "3")
        self.assertEqual(rc, 0)
        self.assertIn("KTST", out)
        self.assertIn("09/27", out)
        rc, out = self.run_cli("--near", "45.0,7.0", "--radius", "3", "--json")
        j = json.loads(out)
        self.assertEqual([r["key"] for r in j["runways"]][:2], ["oa:101", "oa:102"])
        self.assertEqual(j["runways"][0]["ground_model"], "ASPHALT")

    def test_preview(self):
        import airportpreview

        class FakeDem:
            served = {}

            def stats_snapshot(self):
                return {}
        fn = af.plane(100.0, 0.002, 0.0, bumps=1.5)
        png = os.path.join(self.tmp.name, "p.png")
        with mock.patch.object(airportpreview, "dem_sampler", lambda c, f, lat: (fn, 15, FakeDem())):
            rc, out = self.run_cli("--preview", "KTST", png)
        self.assertEqual(rc, 0)
        rep = json.loads(out)
        self.assertEqual([r["key"] for r in rep["runways"]], ["oa:101", "oa:102", "oa:103"])
        self.assertEqual(rep["runways"][2]["markings"]["class"], "closed")
        from PIL import Image
        with Image.open(png) as im:
            self.assertGreater(im.width, 500)



class BandTest(unittest.TestCase):
    def test_band_holds_every_point_within_reach(self):
        rng = np.random.default_rng(7)
        lat = rng.uniform(-85, 85, 20000)
        lon = rng.uniform(-180, 180, 20000)
        order = np.argsort(lat, kind="stable")
        for _ in range(300):
            qlat, qlon = rng.uniform(-88, 88), rng.uniform(-180, 180)
            r = rng.choice([1e3, 2e4, 2e5, 1e6])
            # points near the query too
            near_lat = np.clip(qlat + rng.normal(0, r / 111e3, 50), -89.9, 89.9)
            near_lon = ((qlon + rng.normal(0, r / 60e3, 50)) + 180) % 360 - 180
            la, lo = np.r_[lat, near_lat], np.r_[lon, near_lon]
            o = np.argsort(la, kind="stable")
            c = airports._band(la[o], o, qlat, qlon, lo, r)
            want = np.flatnonzero(airports._hav(qlat, qlon, la, lo) <= r)
            if c is None:
                continue
            self.assertTrue(set(want.tolist()) <= set(c.tolist()), (qlat, qlon, r))
            self.assertTrue((np.diff(c) > 0).all())


def bounds_world():
    """A real-sized runway (KTST 101, 3 km), Edwards' 11.9 km lakebed row (KEDW 801) and a hostile surveyed row from
    (0, 0) to (6, 6) without length_ft (BAD 901, ~940 km: Codex r1 #10 on #1588)."""
    A = af.airport(1, "KTST", 45.0, 7.0, 330)
    E = af.airport(8, "KEDW", 34.9, -117.9, 2300)
    B = af.airport(9, "BAD", 3.0, 3.0, 0, type="small_airport")
    rows = [af.runway(101, A, 45.0, 6.99, 90.0, 3000.0),
            af.runway(801, E, 34.86, -117.95, 45.0, 11900.0),
            af.runway(901, B, 0.0, 0.0, 45.0, 1000.0, length_ft="")]
    rows[2]["he_latitude_deg"], rows[2]["he_longitude_deg"] = "6.0", "6.0"
    return af.to_csv([A, E, B], af.AIRPORT_COLS), af.to_csv(rows, af.RUNWAY_COLS)


class BoundsTest(unittest.TestCase):
    """Codex r1 #10 / review F1 and F8 on #1588 unit G: a row longer than MAX_LENGTH_M is neither graded nor smoothed
    nor counted in the searches' radius (_half_max); the parsed snapshot an earlier version kept (unpickling runs no
    __init__) gets the same derived state and empty memos."""

    def setUp(self):
        self.db = airports.AirportDB.from_csv(*bounds_world())

    def test_max_length_is_edwards(self):
        self.assertEqual(airports.MAX_LENGTH_M, 12000.0)

    def test_hostile_row_is_not_selected(self):
        bad = next(r for r in self.db.runways if r.id == 901)
        self.assertGreater(bad.length_m, 900e3, "(the row is parsed: a surveyed row ~940 km long)")
        self.assertLessEqual(self.db._half_max, airports.MAX_LENGTH_M / 2)
        self.assertEqual([r.id for _d, r in self.db.near(3.0, 3.0, 5000.0)], [])
        self.assertEqual(self.db.in_cell(mapcells.cell_of(3.0, 3.0)), [])
        self.assertEqual(self.db.groups_in_cell(mapcells.cell_of(3.0, 3.0)), [])

    def test_edwards_stays(self):
        edw = next(r for r in self.db.runways if r.id == 801)
        lat, lon = edw.center
        self.assertEqual([[r.id for r in g] for g in self.db.groups_in_cell(mapcells.cell_of(lat, lon))], [[801]])

    def test_parsed_pickle_from_before_gets_the_derived_state(self):
        import pickle
        old = airports.AirportDB.__new__(airports.AirportDB)
        old.__dict__.update({k: v for k, v in self.db.__dict__.items() if k not in ("_ok", "_group_of")})
        old._half_max = float(self.db._half.max())          # an earlier version's: over every row
        old._cells = {}
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, f"parsed.v{airports.Store.PARSED_V}.pickle"), "wb") as f:
                pickle.dump(old, f, protocol=pickle.HIGHEST_PROTOCOL)   # (as Store._keep_parsed wrote it)
            db = airports.Store(cache_dir=d)._parsed(d)
        self.assertIsInstance(db, airports.AirportDB)
        self.assertLessEqual(db._half_max, airports.MAX_LENGTH_M / 2, "the length bound holds on a kept copy")
        rw = next(r for r in db.runways if r.id == 101)
        self.assertEqual([r.id for r in db.group(rw)], [101])
        lat, lon = rw.center
        self.assertEqual([[r.id for r in g] for g in db.groups_in_cell(mapcells.cell_of(lat, lon))], [[101]])
        self.assertEqual(db.groups_in_cell(mapcells.cell_of(3.0, 3.0)), [])
        lean = db.lean()
        self.assertEqual((lean._cells, lean._group_of), ({}, {}), "lean(): empty memos of its own")
        self.assertIsNot(lean._group_of, db._group_of)
        self.assertEqual([r.id for r in lean.group(rw)], [101])
        again = pickle.loads(pickle.dumps(db))
        self.assertEqual((again._cells, again._group_of), ({}, {}), "a loaded copy starts with empty memos")

    def test_select_is_computed_once_per_selection(self):
        """The selection mask (quality, closed, _ok) is computed once per (quality, closed) per snapshot copy, not on
        every group() miss (tq1588-g fix read 3: O(N) a search, quadratic on a dense capped cluster). The memo is a
        read-only array; lean() and a loaded copy start without it (their own, never shared)."""
        import pickle
        db, calls = self.db, []
        real = airports.AirportDB._select_mask

        def counted(s, q, c):
            calls.append((q, c))
            return real(s, q, c)
        with mock.patch.object(airports.AirportDB, "_select_mask", counted):
            a = db._select("derived", False)
            for _ in range(3):
                for rw in db.runways:
                    db.group(rw)
                    db.capped(rw)
                    db.count_near(rw, 20000.0)
                db.groups_in_box(-80.0, -179.0, 80.0, 179.0)
                db.near(45.0, 7.0, 5000.0)
            b = db._select("derived", False)
            c = db._select("arp", True)
            db._select("arp", True)
        self.assertEqual(calls, [("derived", False), ("arp", True)], "once per selection")
        self.assertIs(a, b)
        self.assertFalse(a.flags.writeable, "(a shared mask: read only)")
        np.testing.assert_array_equal(a, real(db, "derived", False))
        np.testing.assert_array_equal(c, real(db, "arp", True))
        lean = db.lean()
        self.assertEqual(lean._sel, {}, "lean(): a memo of its own")
        self.assertIsNot(lean._sel, db._sel)
        self.assertEqual(pickle.loads(pickle.dumps(db))._sel, {}, "a loaded copy starts without it")
        other = airports.AirportDB.from_csv(*bounds_world())
        self.assertIsNot(other._select("derived", False), a, "(per snapshot: never shared)")



class MalformedEndsTest(unittest.TestCase):
    """Codex r2 #8 on #1588 unit G: surveyed ends (0, -0.085) and (0, 179.905) without length_ft measure ~1,113 m in the
    le end's tangent plane (under MAX_LENGTH_M) but 12,756 km in the midpoint's (runwaygeom.geometry): the profile fit
    asked ~4.25 M DEM samples and a dense ~5.8 TB matrix. The endpoint chord bounds the selection (also for a loaded
    pickle: _derive), and runwaygeom.plan refuses a length past MAX_PLAN_LENGTH_M before allocating anything."""

    def db(self):
        ap = af.airport(1, "KBAD", 0.0, -0.085)
        row = af.runway(101, ap, 0.0, -0.085, 90.0, 1000.0, headings=False, length_ft="")
        row["he_latitude_deg"], row["he_longitude_deg"] = "0.00000000", "179.90500000"
        return airports.AirportDB.from_csv(af.to_csv([ap], af.AIRPORT_COLS), af.to_csv([row], af.RUNWAY_COLS))

    def test_far_ends_never_selected(self):
        import pickle
        db = self.db()
        self.assertEqual(len(db.runways), 1, "(the row parses: its le-plane length passes)")
        self.assertLess(db.runways[0].length_m, airports.MAX_LENGTH_M)
        w, s, e, n = mapcells.CellKey(10, 767, 511).bounds()
        for d in (db, pickle.loads(pickle.dumps(db))):
            self.assertFalse(d._select("derived", True).any(), "the endpoint chord is 20,000 km")
            self.assertEqual(d.groups_in_box(s, w, n, e), [], "z10/767/511 holds the midpoint")
            self.assertEqual(d.group(d.runways[0]), [d.runways[0]], "graded with nothing")

    def test_plan_refuses_before_allocating(self):
        def boom(la, lo):
            raise AssertionError(f"the DEM asked for {np.size(la)} samples")
        rw = self.db().runways[0]
        with self.assertRaises(runwaygeom.TooLong):
            runwaygeom.plan(rw, boom)
        bad = replace(rw, he=replace(rw.he, lat=float("nan")))
        with self.assertRaises(runwaygeom.TooLong):
            runwaygeom.plan(bad, boom)
        self.assertEqual(runwaygeom.plan_group([rw], boom), [], "plan_group leaves it out")



class RowIdTest(unittest.TestCase):
    """Codex r2 #9 on #1588 unit G: a runway row whose id is past what an int64 (and a float, exactly) holds made
    _derive's id index raise OverflowError, which no refresh, load or startup handler caught. Such a row (or one with no
    id) is left out, logged once per parse; an older parsed pickle holding one is parsed again from its CSV files."""

    def csvs(self, *ids):
        ap = af.airport(1, "KBOX", 45.0, 7.0)
        rows = [af.runway(i, ap, 45.0 + 0.05 * k, 7.0, 90.0, 2000.0) for k, i in enumerate(ids)]
        return af.to_csv([ap], af.AIRPORT_COLS), af.to_csv(rows, af.RUNWAY_COLS)

    def test_oversized_and_missing_ids_left_out(self):
        with self.assertLogs("earthd.airports", "WARNING") as cm:
            db = airports.AirportDB.from_csv(*self.csvs(101, 9223372036854775808, "", 2 ** 53 + 1, 102))
        self.assertEqual([r.id for r in db.runways], [101, 102])
        self.assertEqual(db.stats["skip_bad_id"], 3)
        self.assertEqual(len(cm.output), 1, "logged once")

    def test_old_pickle_with_an_oversized_id_parsed_again(self):
        import pickle
        db = airports.AirportDB.from_csv(*self.csvs(101))
        db.runways = [replace(db.runways[0], id=2 ** 63)]
        with tempfile.TemporaryDirectory() as d:
            st = airports.Store.__new__(airports.Store)
            with open(os.path.join(d, f"parsed.v{airports.Store.PARSED_V}.pickle"), "wb") as f:
                pickle.dump(db, f)
            self.assertIsNone(st._parsed(d), "refused: the CSV files are parsed again")


class DuplicateIdTest(unittest.TestCase):
    """Codex r2 #10 on #1588 unit G: two runway rows sharing an id (A and B far apart, B beside runway 102) made the
    id index and the group memo order-dependent: a search from 102 met B and published {101B, 102} under id 101, and a
    later query for A read B's group. The parse keeps one row per id (the first by id, then the row's every field), so
    the DB is the same in either file order; an older parsed pickle with a duplicate id is parsed again."""

    def rows(self):
        a, b = af.airport(1, "KAAA", 45.0, 7.0), af.airport(2, "KBBB", 47.0, 9.0)
        ra = af.runway(101, a, 45.0, 7.0, 90.0, 2000.0)
        rb = af.runway(101, b, 47.0, 9.0, 90.0, 2000.0)
        rc = af.runway(102, b, 47.0005, 9.0, 90.0, 2000.0)          # overlaps B (55 m north, parallel)
        return [a, b], [ra, rb, rc]

    def db(self, order):
        aps, rws = self.rows()
        return airports.AirportDB.from_csv(af.to_csv(aps, af.AIRPORT_COLS),
                                           af.to_csv([rws[i] for i in order], af.RUNWAY_COLS))

    @staticmethod
    def sig(groups):
        return [[(o.id, o.airport_ident, o.le.lat, o.le.lon) for o in g] for g in groups]

    def test_one_row_per_id_in_either_order(self):
        d1, d2 = self.db((0, 1, 2)), self.db((1, 0, 2))
        self.assertEqual([r.id for r in d1.runways], [101, 102])
        self.assertEqual(self.sig([d1.runways]), self.sig([d2.runways]), "the same row kept whichever comes first")
        self.assertEqual(d1.stats["skip_duplicate_id"], 1)
        with self.assertLogs("earthd.airports", "WARNING") as cm:
            self.db((1, 0, 2))
        self.assertEqual(len(cm.output), 1, "logged once")

    def test_groups_the_same_in_either_order_and_query_order(self):
        cells = [mapcells.cell_of(47.0, 9.01), mapcells.cell_of(45.0, 7.01)]     # B's (with 102), then A's
        out = []
        for order in ((0, 1, 2), (1, 0, 2)):
            for qs in (cells, cells[::-1]):
                db = self.db(order)
                got = [self.sig(db.groups_in_cell(k)) for k in qs]
                if qs is not cells:
                    got.reverse()
                for rw in db.runways:                              # each runway's group holds that runway itself
                    self.assertIn(rw, db.group(rw))
                out.append(got)
        self.assertTrue(all(o == out[0] for o in out), out)

    def test_old_pickle_with_a_duplicate_id_parsed_again(self):
        import pickle
        db = self.db((0, 1, 2))
        db.runways = [db.runways[0], replace(db.runways[1], id=db.runways[0].id)]
        with tempfile.TemporaryDirectory() as d:
            st = airports.Store.__new__(airports.Store)
            with open(os.path.join(d, f"parsed.v{airports.Store.PARSED_V}.pickle"), "wb") as f:
                pickle.dump(db, f)
            self.assertIsNone(st._parsed(d), "refused: the CSV files are parsed again")


if __name__ == "__main__":
    unittest.main()
