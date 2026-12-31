"""The lidar bridge heights stay measured along the roads by the lane rules from before 2026-12-29 (MapData.measuring,
roads.MEASURING_LANES_2026_12_28): every height file made until then stays valid. WANT was made once with the code of
d2e448a5b (the last before those rules), by this file's inputs() run in that tree."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import cip  # noqa: E402
import fast  # noqa: E402
import lidarz  # noqa: E402
import mapcells  # noqa: E402
import mapdata  # noqa: E402
import mapgeom as mg  # noqa: E402
import netfetch  # noqa: E402
import revisit  # noqa: E402
import roadlayercache  # noqa: E402
import roads  # noqa: E402
import roadz  # noqa: E402

KEY = mapcells.CellKey(14, 4426, 6122)
# (id, class, subclass, line in m from the cell's centre, bridge from..to, one-way, its ways [(way, from, to)])
MOTORWAY = [("mot", "motorway", "", [(-600, 0), (600, 0)], (0.4, 0.6), True, [(1, 0, 1)]),
            ("on", "motorway", "", [(600, 0), (900, 0)], None, True, [(1, 0, 1)])]
MERGED = [("merged", "primary", "", [(-500, 200), (500, 200)], (0.45, 0.6), False, [(90, 0, 0.5), (11, 0.5, 0.8), (12, 0.8, 1)])]
PAIR = [("two", "primary", "", [(-600, -300), (0, -300)], None, False, [(20, 0, 1)]),
        ("east", "primary", "", [(0, -300), (60, -306), (500, -306)], (0.0, 0.5), True, [(21, 0, 1)]),
        ("west", "primary", "", [(500, -294), (60, -294), (0, -300)], (0.5, 1.0), True, [(22, 0, 1)])]
RAMP = [("main", "motorway", "", [(-700, 500), (700, 500)], None, True, [(30, 0, 1)]),
        ("ramp", "motorway", "link", [(0, 500), (120, 480), (300, 380)], (0.5, 1.0), True, [(31, 0, 1)]),
        ("rampon", "motorway", "link", [(300, 380), (380, 300)], None, True, [(32, 0, 1)])]
OVER = [("under", "motorway", "", [(-600, -600), (600, -600)], None, True, [(40, 0, 1)]),
        ("over", "tertiary", "", [(100, -800), (100, -400)], (0.4, 0.6), False, [(41, 0, 1)])]
SCENES = {"motorway": MOTORWAY, "merged": MERGED, "pair": PAIR, "ramp": RAMP, "over": OVER}
LANES = {1: 3, 11: 4, 12: 4, 20: 4, 21: 2, 22: 2, 30: 4, 31: 1, 32: 1, 40: 3, 41: 2}
WANT = {
    "merged": ([5.0], [("merged", 5.0), ("merged", 5.0)], "68b9b14695f536f52080"),
    "motorway": ([9.0], [("mot", 9.0), ("mot", 9.0)], "1223652f8488639c545c"),
    "over": ([3.1], [("over", 3.1), ("over", 3.1)], "c4e3487ec264ab6d3bc4"),
    "pair": ([4.3, 4.3], [("two", 7.6), ("east", 4.3), ("west", 4.3)], "4d40d4692168c2496656"),
    "ramp": ([4.15], [("ramp", 4.15), ("rampon", 4.15)], "cd9ef60530aece22b91e")}
DRAWN = 8.55                # m: half of three lanes of 3.7 m and the shoulders (9.0: of 4.0 m)


def layer(rows):
    lon0, lat0, lon1, lat1 = KEY.bounds()
    lon, lat = (lon0 + lon1) / 2, (lat0 + lat1) / 2
    kx = 111320.0 * float(np.cos(np.radians(lat)))
    pts = [np.array([(lon + x / kx, lat + y / 111320.0) for x, y in r[3]]) for r in rows]
    n = len(rows)
    off = np.cumsum([0] + [len(p) for p in pts]).astype(np.int64)
    f = mg.Features("roads", mg.text_column([r[0] for r in rows]), np.full(n, mg.LINE, np.uint8),
                    np.arange(n + 1, dtype=np.int64), np.arange(n + 1, dtype=np.int64), off,
                    np.concatenate(pts) if n else np.zeros((0, 2)))
    f.attrs.update({"class": mg.text_column([r[1] for r in rows]), "subclass": mg.text_column([r[2] for r in rows]),
                    "subtype": mg.text_column(["road"] * n), "name": mg.text_column(["Road"] * n),
                    "src_record": mg.text_column([f"w{r[6][0][0]}@1" for r in rows])})
    f.rules["flags"] = mg.rule_table([(i, "is_bridge", list(r[4])) for i, r in enumerate(rows) if r[4]])
    f.rules["level"] = mg.rule_table([(i, 1.0, list(r[4])) for i, r in enumerate(rows) if r[4]], "float")
    f.rules["oneway"] = mg.rule_table([(i, 1.0, None) for i, r in enumerate(rows) if r[5]], "float")
    f.rules["src_ways"] = mg.rule_table([(i, f"w{w}@1", (a, b)) for i, r in enumerate(rows) if len(r[6]) > 1
                                         for w, a, b in r[6]])
    return f


def map_data(case, rows):
    """MapData whose cell KEY holds rows and every other one no road."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    md = mapdata.MapData(tmp.name, fetcher=netfetch.Fetcher(offline=True))
    case.addCleanup(md.close)
    md.rail_tags = md.lane_tags = md.station_tags = None
    md.osm_tags_build = lambda network=True: "20261228T0000Z"
    md._osm_read = lambda key, kind: ({w: {"lanes": n} for w, n in LANES.items()}, [], lambda need: {}, "20261228T0000Z")
    md.layer_arrays = mock.Mock(side_effect=lambda key, name, kind="demand": (
        dict(layer(rows if str(key) == str(KEY) else []).to_arrays(""), provenance="{}"), True))
    return md


def inputs(rz):
    """{name: value} of what KEY is measured along: every half width, the ends in m, and a digest of all of it."""
    parts, cands = rz._bridge_parts(KEY), rz._gap_candidates(KEY)
    h = hashlib.sha256()
    for r, half, lv in parts:
        h.update(np.ascontiguousarray(r, "<f8").tobytes() + np.array([half, lv], "<f8").tobytes())
    for fid, r, half in cands:
        h.update(fid.encode() + np.ascontiguousarray(r, "<f8").tobytes() + np.array([half], "<f8").tobytes())
    return [round(p[1], 4) for p in parts], [(c[0], round(c[2], 4)) for c in cands], h.hexdigest()[:20]


class Base(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(roadlayercache, "ON", False), mock.patch.object(roadz, "PROVIDER", None)):
            p.start()
            self.addCleanup(p.stop)

    def provider(self, scene):
        md = map_data(self, SCENES[scene])
        return md, roadz.RoadZ(md.cache_dir, md.fetcher, md)


class MeasuringInputsTest(Base):
    def test_as_before_the_new_lane_rules(self):
        for scene in SCENES:
            with self.subTest(scene):
                self.assertEqual(inputs(self.provider(scene)[1]), WANT[scene])

    def drawn(self, md, rz):
        f = md.cell(KEY, ("roads",)).layers["roads"]
        return f, [round(h, 4) for _r, h, _l in rz._bridge_parts(KEY, f)]

    def test_drawn_and_measured_stay_apart_in_both_orders(self):
        """The widths, rule ranges and lidar answers kept on a layer are one rule set's."""
        for first in ("drawn", "measured"):
            with self.subTest(first):
                md, rz = self.provider("motorway")
                if first == "drawn":
                    f, got = self.drawn(md, rz)
                    roads._lidar_answers(f)
                    self.assertEqual(inputs(rz), WANT["motorway"])
                else:
                    self.assertEqual(inputs(rz), WANT["motorway"])
                    f, got = self.drawn(md, rz)
                    roads._lidar_answers(f)
                self.assertEqual(got, [DRAWN])
                m = rz._measured_roads(KEY)
                self.assertIsNot(m, f)
                self.assertNotEqual(m.__dict__["_bnge_cell"], f.__dict__["_bnge_cell"])
                for name in ("_structure_w", "_rule_near"):
                    self.assertIn(name, f.__dict__)
                    self.assertIsNot(m.__dict__[name], f.__dict__[name], name)
                self.assertIn("_lidar_answers", f.__dict__)
                self.assertNotIn("_lidar_answers", m.__dict__, "nothing measured is asked for on the measuring layer")
                self.assertEqual(inputs(rz), WANT["motorway"], "asked again")
                self.assertEqual(self.drawn(md, rz)[1], [DRAWN])

    def test_german_decks_are_sampled_across_the_old_width(self):
        _md, rz = self.provider("motorway")
        halves = []

        class Done(Exception):
            pass

        def grid(xy, half):
            halves.append(round(half - roadz.LIDAR_PAD_M, 4))
            if len(halves) == 3:
                raise Done
            return np.zeros((1, 2))
        with mock.patch.object(roadz.dedom, "grid_along", grid), self.assertRaises(Done):
            rz.dedom_samples(KEY, {"name": "test"}, sample=lambda la, lo: (la, la))
        self.assertEqual(halves, [9.0] * 3)

    @unittest.skipIf(getattr(fast._ef, "osm_own_way_lanes", None) is None, "needs earthfast 726")
    def test_a_merged_road_is_drawn_wider_than_measured(self):
        md, rz = self.provider("merged")
        self.assertGreater(self.drawn(md, rz)[1][0], 5.5)
        self.assertEqual(inputs(rz), WANT["merged"])


    def test_the_measuring_table_is_fixed(self):
        """Every height file made is measured along these numbers: a change here is a new roadz.VERSION."""
        want = {"motorway": 4.0, "trunk": 3.8, "primary": 3.3, "secondary": 3.3, "tertiary": 3.1}
        self.assertEqual(roads.MEASURING_LANES_2026_12_28, want)
        self.assertEqual(roads.LANE_W_DEFAULT, 3.0, "read by the measuring rules too: freeze it before changing it")
        self.assertIsNot(roads.lane_widths(), roads.MEASURING_LANES_2026_12_28)


class KeptTest(Base):
    """What a cell is measured along is on disk after the first asker: no other process decodes the measuring layer."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, v in (("CACHE_DIR", tmp.name), ("ON", True)):
            p = mock.patch.object(revisit, name, v)
            p.start()
            self.addCleanup(p.stop)

    def no_decode(self, rz):
        return mock.patch.object(rz, "_measured_roads", side_effect=AssertionError("decoded"))

    def test_read_back_bit_for_bit_without_a_decode(self):
        for scene in SCENES:
            with self.subTest(scene), mock.patch.object(revisit, "CACHE_DIR", tempfile.mkdtemp(dir=revisit.CACHE_DIR)):
                first = self.provider(scene)[1]
                self.assertEqual(inputs(first), WANT[scene])
                rz = self.provider(scene)[1]            # (another process: nothing in memory)
                with self.no_decode(rz):
                    self.assertEqual(inputs(rz), WANT[scene])

    def test_other_versions_and_rules_are_another_answer(self):
        inputs(self.provider("motorway")[1])
        md, rz = self.provider("motorway")
        md.osm_tags_build = lambda network=True: "20270104T0000Z"
        with self.no_decode(rz), self.assertRaisesRegex(AssertionError, "decoded"):
            inputs(rz)
        rz = self.provider("motorway")[1]
        with self.no_decode(rz), mock.patch.object(roads, "LIDAR_GAP_TOUCH_M", 2.0), \
                self.assertRaisesRegex(AssertionError, "decoded"):
            inputs(rz)

    def test_one_made_short_is_not_kept(self):
        rz = self.provider("motorway")[1]
        real = rz._measured_roads

        def short(key):
            revisit.fault(here=True)
            return real(key)
        with mock.patch.object(rz, "_measured_roads", side_effect=short) as asked:
            rz._bridge_parts(KEY)
            rz._gap_candidates(KEY)
        self.assertEqual(asked.call_count, 2)

    def test_a_damaged_file_reads_as_missing(self):
        inputs(self.provider("motorway")[1])
        k = self.provider("motorway")[1]._measured_key(KEY)[1]
        good = revisit.load(revisit.CACHE_DIR, "cellfacts", k)[0]
        head, pts = good["measured.json"], good["lonlat.f8"]
        for name, bad in {"cut json": {"measured.json": head[:-9], "lonlat.f8": pts}, "no lines": {"measured.json": head},
                          "cut lines": {"measured.json": head, "lonlat.f8": pts[:-16]},
                          "odd bytes": {"measured.json": head, "lonlat.f8": pts[:-3]},
                          "other json": {"measured.json": b"[]", "lonlat.f8": pts}}.items():
            with self.subTest(name), mock.patch.object(revisit, "load", return_value=(bad, None)):
                rz = self.provider("motorway")[1]
                with mock.patch.object(rz, "_measured_roads", side_effect=rz._measured_roads) as asked:
                    self.assertEqual(inputs(rz), WANT["motorway"])
                self.assertTrue(asked.called)

    def test_a_kept_hong_kong_cell_is_checked_once(self):
        def kept(rz):
            parts, cands, feats, covered = rz._hk_map(KEY)
            fid, r, _h = cands[0]
            gap = (fid, tuple(map(float, r[0])), tuple(map(float, r[1])))
            asked, got = roadz._hk_rounds(feats, cands, covered, lambda new, it=iter([[gap]]): next(it, []))
            ln = roadz.Lines.build([], corrected=True)
            ln.gaps, ln.hkid = [gap], roadz._hk_identity(KEY, parts, asked, got)
            return ln
        first = self.provider("motorway")[1]
        ln = kept(first)
        self.assertTrue(first._hk_kept_ok(KEY, ln))
        rz = self.provider("motorway")[1]
        with self.no_decode(rz):
            self.assertTrue(rz._hk_kept_ok(KEY, ln))
            with mock.patch.object(roadz, "HK_KEPT_FORMAT", 0):
                self.assertFalse(rz._hk_kept_ok(KEY, ln), "another format's yes: checked anew")
            ln.gaps = [(ln.gaps[0][0], ln.gaps[0][1], (0.0, 0.0))]
            self.assertFalse(rz._hk_kept_ok(KEY, ln), "other stretches: checked anew")


class FirstVisitTest(Base):
    """Which height files are checked against the measuring layer (a decode of the cell and those round it, ~0.1 s): the
    ones that carry an identity (Hong Kong's, the lidarz product's while it is on). A cell measured on a PC and one of
    the CIP build carry none: a first visit with them on disk or in the build decodes nothing."""

    def lines_file(self, folder, identity=None):
        ln = roadz.Lines.build([], corrected=True)
        if identity is not None:
            ln.lidarz = identity
        p = os.path.join(folder, "made", "1.npz")
        ln.save(p)
        return p

    def visit(self, identity=None, cip_cell=False, product="off"):
        """(lines, inputs asked) of a first visit whose lidar file is kept (or the CIP cell's); no other source."""
        md, rz = self.provider("motorway")
        made, gaps = self.lines_file(md.cache_dir, identity), json.dumps([["mot", [-82.7, 41.2], [-82.71, 41.2]]]).encode()
        p = rz._path("lidar", KEY)
        reader = None
        if cip_cell:
            # Supply the same build at the reader boundary. Direct mode reads
            # sections from md.cip without calling the standalone file writer.
            name = "z:" + rz._section_source(p)
            with np.load(made, allow_pickle=False) as arrays:
                sections = {name: dict(arrays), name + ".gaps": gaps}
            reader = mock.Mock()
            reader.one.side_effect = lambda key, part: sections.get(part)
            reader.many.side_effect = lambda key, parts: {part: sections[part] for part in parts}
        else:
            with open(made, "rb") as fh:
                npz = fh.read()
            os.makedirs(os.path.dirname(p))
            for path, data in ((p, npz), (p + ".gaps.json", gaps)):
                with open(path, "wb") as fh:
                    fh.write(data)
        with mock.patch.dict(os.environ, {lidarz.ENV: product}), \
                mock.patch.object(cip, "any_reader", return_value=reader), \
                mock.patch.object(md, "cip", reader), \
                mock.patch.object(rz, "_lidar", side_effect=OSError("offline")) as read, \
                mock.patch.object(rz, "_measured", side_effect=rz._measured) as asked:
            got = rz.lines("lidar", KEY)
            if cip_cell:
                self.assertEqual(os.path.isfile(p), not cip.DIRECT)
                self.assertEqual(os.path.isfile(p + ".gaps.json"), not cip.DIRECT)
        return got, asked.call_count, read.call_count

    def test_a_file_without_identity_asks_nothing(self):
        for cip_cell in (False, True):
            with self.subTest(cip_cell=cip_cell):
                got, asked, read = self.visit(cip_cell=cip_cell)
                self.assertEqual((asked, read), (0, 0))
                self.assertEqual(got.gaps, [("mot", (-82.7, 41.2), (-82.71, 41.2))])

    def test_a_product_file_is_checked(self):
        """An identity of other inputs: checked while the product is on, and not taken; not taken unchecked when off."""
        ident = (lidarz.lkey()[0], "c/14_4426_6122@00", b"")
        got, asked, read = self.visit(ident, product="on")
        self.assertGreater(asked, 0)
        self.assertEqual((got, read), (None, 1))
        got, asked, read = self.visit(ident)
        self.assertEqual((got, asked, read), (None, 0, 1))


class DrawnStartTest(unittest.TestCase):
    """A stretch measured from the old deck end goes on from the drawn one (roads._drawn_start)."""

    def test_moved_ends(self):
        m = 1 / 111320.0
        starts = [(8.0, 50.0), (8.0, 50.0 + 300 * m)]
        self.assertEqual(roads._drawn_start(starts, (8.0, 50.0), 5.0), (8.0, 50.0))
        self.assertEqual(roads._drawn_start(starts, (8.0, 50.0 + 3.4 * m), 5.0), starts[0])
        self.assertEqual(roads._drawn_start(starts, (8.0, 50.0 + 297 * m), 5.0), starts[1])
        far = (8.0, 50.0 + 8 * m)
        self.assertEqual(roads._drawn_start(starts, far, 5.0), far, "not this deck's end")
        self.assertEqual(roads._drawn_start(None, far, 5.0), far)

    def answers(self, start, files):
        """(roads._lidar_answers of a layer whose one candidate, road r's, starts at start, the cells asked): files are
        the cells' stretches {cell: [(fid, from, to)]}."""
        prov = mock.Mock(enabled=True, lidar=True)
        prov.gap_answers.side_effect = lambda keys: {k: files.get(k, []) for k in keys}
        f = layer([])
        f.__dict__["_bnge_cell"] = (str(KEY), "roads", "{}")
        cands = [("r", np.array([start, (start[0] + 0.001, start[1])]), 5.0)]
        with mock.patch.object(roadz, "PROVIDER", prov), mock.patch.object(roads, "_lidar_cell", lambda cid: ["lidar"]), \
                mock.patch.object(roads, "lidar_gap_candidates", lambda feats: cands):
            return roads._lidar_answers(f), [k for c in prov.gap_answers.call_args_list for k in c[0][0]]

    def test_answers_start_at_the_drawn_end(self):
        lon0, lat0, lon1, lat1 = KEY.bounds()
        lat = (lat0 + lat1) / 2
        m = 1 / (111320.0 * float(np.cos(np.radians(lat))))
        start, to = ((lon0 + lon1) / 2, lat), (lon1, lat)
        got, asked = self.answers(start, {KEY: [("r", (start[0] - 3 * m, lat), to), ("other", start, to)]})
        self.assertEqual((got, asked), ({"r": [(start, to)]}, [KEY]))

    def test_the_old_ends_cell_is_asked_too(self):
        """The drawn deck end 2 m inside KEY, the measured one 1 m over its western edge: filed in the cell there."""
        lon0, lat0, lon1, lat1 = KEY.bounds()
        lat = (lat0 + lat1) / 2
        m = 1 / (111320.0 * float(np.cos(np.radians(lat))))
        west = mapcells.CellKey(KEY.z, KEY.x - 1, KEY.y)
        start, old, to = (lon0 + 2 * m, lat), (lon0 - m, lat), (lon1, lat)
        self.assertEqual(mapcells.cell_of(lat, old[0]), west)
        got, asked = self.answers(start, {west: [("r", old, to), ("r", (lon0 - 40 * m, lat), to)]})
        self.assertEqual(got, {"r": [(start, to)]}, "its own stretch, not the road's other one there")
        self.assertEqual(set(asked), {KEY, west})


if __name__ == "__main__":
    unittest.main()
