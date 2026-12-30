"""Rounded corners where curbless paved roads meet (roadcorners.py; ported from PR #363's test_pavement_corners.py by
cody196): the fills, the gravel edge decal and edge lines along their arcs, the straight lines cut at the tangents, the
ground paint (material, photo, asphalt mask), the grading under them and no trees on them; curb returns unchanged."""
import os
import sys
import unittest
from types import SimpleNamespace
from collections import OrderedDict
from unittest.mock import patch

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from test_roads import FRAME, features, flat, rules  # noqa: E402
import grading  # noqa: E402
import roadcorners  # noqa: E402
import roads  # noqa: E402
import surface  # noqa: E402
import vegetation  # noqa: E402

DECAL = roads.EDGE_DECAL["m"]


def crossing(shift=(0.0, 0.0), cls="secondary"):
    lines = [np.array([[-100.0, 0.0], [0.0, 0.0], [100.0, 0.0]]) + shift,
             np.array([[0.0, -100.0], [0.0, 0.0], [0.0, 100.0]]) + shift]
    return features(lines, [cls] * 2)


def tee(cls="tertiary"):
    return features([[(-100, 0), (0, 0), (100, 0)], [(0, 0), (0, 100)]], [cls] * 2)


def curved(chunks, m="line_white"):
    return [c for c in chunks if c["m"] == m and len(c["n"]) > 10]


class CurbCornerPaintTest(unittest.TestCase):
    def test_concurrent_pad_readers_both_inherit_a_failed_shard(self):
        self._concurrent_pad_readers(lidar=False)

    def test_concurrent_pad_readers_both_inherit_missing_lidar(self):
        self._concurrent_pad_readers(lidar=True)

    def _concurrent_pad_readers(self, lidar):
        import drivefeat
        import revisit
        from concurrent.futures import Future, ThreadPoolExecutor
        from threading import Event

        reading, waiting = Event(), Event()

        class TrackedFuture(Future):
            def result(self, *args, **kwargs):
                waiting.set()
                return super().result(*args, **kwargs)

        def fail(*args):
            reading.set()
            if not waiting.wait(5.):
                raise AssertionError("second pad reader did not join the in-flight build")
            revisit.fault(lidar=lidar)
            return None

        f = features([[(10, 80), (50, 80)]], ["residential"])
        roads.road_specs(f)

        def read():
            with revisit.scope() as build:
                roadcorners.source([f], frame=FRAME)
            return build.complete

        with patch.object(drivefeat, "ENDS", True), patch.object(roadcorners, "Future", TrackedFuture), \
                patch.object(roadcorners, "_CACHE", OrderedDict()), patch.object(roadcorners, "_PENDING", {}), \
                patch("roadends._nodes_ll", side_effect=fail) as fetch, ThreadPoolExecutor(2) as pool:
            owner = pool.submit(read)
            self.assertTrue(reading.wait(5.))
            waiter = pool.submit(read)
            self.assertFalse(owner.result(timeout=10.))
            self.assertFalse(waiter.result(timeout=10.))
            self.assertEqual(fetch.call_count, 1)
            self.assertFalse(roadcorners._CACHE)

    def test_a_warm_ground_parts_memo_does_not_hide_missing_lidar_from_paint(self):
        import paintlist
        import revisit

        f = tee()
        roads.ground_parts(f, 0)
        self.assertIn((0, "ground"), f._parts_by_level)
        f._lidar_rule = True
        paint = paintlist.cell_set(FRAME, [f])
        with patch.object(roadcorners, "_CACHE", OrderedDict()), revisit.scope() as build:
            paint.corners(-128., -128., 256., [f])
            self.assertGreater(build.lidar, 0)
            self.assertFalse(paint.corner_groups)
            self.assertFalse(roadcorners._CACHE)

    def test_failed_drive_shard_is_retried_and_paint_mask_and_kerbs_share_pads(self):
        import drivefeat
        import drivetags
        import revisit
        import roadends

        for in_ground in (False, True):
            with self.subTest(in_ground=in_ground), patch.object(drivefeat, "ENDS", True), \
                    patch.object(roads, "ROADS_IN_GROUND", in_ground), patch.object(roadcorners, "_CACHE", OrderedDict()), \
                    patch("countrybounds.bundled", return_value=SimpleNamespace(at=lambda *_: "US")):
                f = features([[(10, 80), (50, 80)]], ["residential"], widths=[(0, 6.)])
                f.attrs["osm_sidewalk"] = np.array(["separate"])
                lat, lon, _ = FRAME.enu_to_geodetic(50., 80., 0.)
                tags = drivetags.DriveTags(None, None)
                shard = {"nodes": [[123, float(lon), float(lat), {"highway": "turning_circle", "diameter": "20"}]]}
                with patch.object(tags, "version", return_value="pinned"), \
                        patch.object(tags, "shard", side_effect=[None, shard]) as read, \
                        patch.object(drivetags, "DEFAULT", [tags]):
                    with revisit.scope() as failed:
                        self.assertEqual(surface.corner_pads(FRAME, 0., 0., 256., [f]), [])
                    self.assertFalse(failed.complete)
                    self.assertFalse(roadcorners._CACHE)
                    with revisit.scope() as retried:
                        pads = surface.corner_pads(FRAME, 0., 0., 256., [f])
                    self.assertTrue(retried.complete, retried.why_not())
                    self.assertEqual(len(pads), 1)
                    walks = []
                    chunks = roads.build_tile(FRAME, 0, 0, [f], flat, walks=walks)
                    self.assertEqual(read.call_count, 2, "the tile must reuse the ground's entry")
                self.assertTrue(any(w.get("w") == roadends.CIRCLE_KERB_W for w in walks))
                fills = [c for c in chunks if c.get("poly") and c["m"] == roads.look_of(roads.road_specs(f)[0])["m"]]
                self.assertEqual(bool(fills), not in_ground)
                sf = SimpleNamespace(urban=None)
                with patch.object(surface, "_square_roads", return_value=[f]), \
                        patch.object(surface, "_square_pads", return_value=[]), \
                        patch.object(surface, "_square_lots", return_value=[]), \
                        patch.object(surface, "_photo_pavement", return_value=None):
                    mask = surface.road_mask(FRAME, 0., 0., 256., 256, sf)
                self.assertGreater(mask[256 - 87, 50], 0, "pavement beyond the carriageway under the circle's kerb")
                # Material paint uses its own frame, so allow another read of the same pinned shard.
                with patch.object(tags, "version", return_value="pinned"), \
                        patch.object(tags, "shard", return_value=shard), patch.object(drivetags, "DEFAULT", [tags]):
                    yy, xx = np.meshgrid(np.arange(76., 93.), np.arange(42., 59.), indexing="ij")
                    la, lo, _ = FRAME.enu_to_geodetic(xx, yy, 0.)
                    paint = surface.paint_roads(np.full(xx.shape, surface.LAWN), la, lo, [f], 1.)
                self.assertEqual(paint[11, 8], surface.ROAD_MATERIAL["paved"])

    def test_curb_return_fill_painted_in_the_road_tone(self):
        """The user, 2026-11-11: "side walk corners still need improvment, you can tell because the road paint is a
        diffrent shape": the asphalt between a curb return's arc and the old square corner is painted with the roads,
        in the painted road's colour beside it."""
        f = crossing(cls="residential")
        urban = lambda lat, lon: np.ones(np.shape(lat), bool)       # noqa: E731 (town streets: sidewalks)
        specs = roads.road_specs(f, urban)
        self.assertTrue(all(roads.has_sidewalks(sp) for sp in specs if sp is not None))
        pads = roadcorners.curb_pads([f], urban, None, FRAME, bounds=(-32.0, -32.0, 32.0, 32.0))
        self.assertGreaterEqual(len(pads), 4, "the four curb returns' fills")
        image = np.full((257, 257, 3), 230, np.uint8)
        photo = surface.photo_roads(image, FRAME, -32.0, -32.0, 64.0, [f], urban)
        hw = specs[0].width / 2
        # just outside both carriageway edges, inside the return's arc (residential radius 3 m): painted
        q = hw + 0.4
        c, r = int(round((q + 32.0) * 4)), int(round((32.0 - q) * 4))
        self.assertTrue(np.any(photo[r, c] != image[r, c]), "the corner's fill painted")
        road = photo[128, 128].astype(int)                             # the junction's middle
        self.assertLess(np.abs(photo[r, c].astype(int) - road).max(), 6, "in the road's colour")
        far = int(round((32.0 - (hw + 6.0)) * 4)), int(round((hw + 6.0 + 32.0) * 4))
        np.testing.assert_array_equal(photo[far], image[far], "the block's corner beyond the arc: the photo")

    def test_grading_uses_the_shared_mapped_pad(self):
        import drivefeat
        import mapcells
        import roadends
        from test_grading import FakeMD

        f = features([[(10, 80), (55, 80)]], ["residential"], widths=[(0, 6.)])
        lat, lon, _ = FRAME.enu_to_geodetic(55., 80., 0.)
        node = (123, float(lon), float(lat), {"highway": "turning_circle", "diameter": "20"})
        g = grading._Planner(FRAME, FakeMD(f), flat)
        with patch.object(drivefeat, "ENDS", True), patch.object(roadends, "_nodes_ll", return_value=[node]), \
                patch.object(roadcorners, "source", wraps=roadcorners.source) as source:
            _, plans, _ = g._make_cell_roads(mapcells.cell_of(float(lat), float(lon)))
        source.assert_called_once()
        pads = [plan for fid, plan in plans if fid.startswith("drivepad:") and ":flare:" not in fid]
        self.assertEqual(len(pads), 1)
        np.testing.assert_allclose(np.linalg.norm(pads[0].xy - (55., 80.), axis=1), 5., atol=0.001)


class PavementCornerTest(unittest.TestCase):
    def test_oneway_highway_corner_keeps_yellow_left_edges(self):
        sp = roads.Spec(14.0, "paved", False, "motorway", True, dir=1, lanes=2)
        rows = [("in", sp, np.array([[-100.0, 0.0, 10.0], [0.0, 0.0, 10.0]]), -85.0),
                ("out", sp, np.array([[0.0, 0.0, 10.0], [0.0, 100.0, 10.0]]), -85.0)]
        chunks, cuts = roadcorners.tile(rows, (-100.0, -100.0, 100.0, 100.0), False, country="US")
        lines = [c for c in chunks if c["m"] != DECAL]
        self.assertTrue(lines)
        self.assertTrue(cuts)
        self.assertTrue(all(c["m"] == "line_yellow" for c in lines))

    def test_four_rounded_corners_without_sidewalks_or_crosswalks(self):
        f = crossing((100.0, 100.0))
        frame, rows, corners = roadcorners.source([f], frame=FRAME)
        self.assertEqual(len(corners), 4)
        self.assertTrue(all(len(c["arc"]) > 15 for c in corners))
        self.assertFalse(any(roads.has_sidewalks(sp) for _, sp, *_ in rows))
        for in_ground in (False, True):
            walks = []
            with patch.object(roads, "ROADS_IN_GROUND", in_ground):
                chunks = roads.build_tile(FRAME, 0, 0, [f], flat, walks=walks)
            self.assertFalse(walks)
            self.assertFalse(any(c["m"] == "crossing_white" for c in chunks))
            self.assertEqual(sum(bool(c.get("poly")) and not c.get("puddle") for c in chunks), 0 if in_ground else 4)
            self.assertEqual(len(curved(chunks)), 4)            # edge lines along the four arcs (US: secondary)
            self.assertEqual(len(curved(chunks, DECAL)), 4)     # and the gravel edge along them

    def test_material_photo_and_asphalt_mask_fill_the_corner(self):
        f = crossing()      # secondaries 8 m wide: each corner's arc of 12 m round (16, 16), the old corner (4, 4)
        e, n = np.meshgrid(np.arange(-32.0, 32.01, 0.25), np.arange(-32.0, 32.01, 0.25))
        la, lo, _ = FRAME.enu_to_geodetic(e, n, 0.0)
        mat = surface.paint_roads(np.full(e.shape, surface.GRASS, np.uint8), la, lo, [f], 0.25)
        self.assertEqual(mat[150, 150], surface.ASPHALT, "(5.5, 5.5) is between the old square corner and the arc")
        self.assertNotEqual(mat[168, 168], surface.ASPHALT, "(10, 10) stays roadside")
        self.assertEqual(mat[162, 162], surface.VERGE, "(8.5, 8.5): a bare verge round the corner, as along the roads")
        self.assertEqual(mat[168, 168], surface.GRASS)
        image = np.full((257, 257, 3), 230, np.uint8)
        photo = surface.photo_roads(image, FRAME, -32.0, -32.0, 64.0, [f])
        self.assertTrue(np.any(photo[106, 150] != image[106, 150]))
        np.testing.assert_array_equal(photo[88, 169], image[88, 169])
        fake = SimpleNamespace(urban=None, roads=lambda *_: ([f], None))
        mask = surface.road_mask(FRAME, -32.0, -32.0, 64.0, 257, fake)
        self.assertGreater(mask[106, 150], 240)
        self.assertEqual(mask[88, 169], 0)

    def test_quick_paint_asks_no_lidar_decided_parts(self):
        # a stand-in block's paint (quick): the roads as the map tags them, no corners, nothing that waits on the
        # session's lidar answers (roads.ground_parts / the tapers' bridge specs held a cold stand-in 17 s)
        f = crossing()
        e, n = np.meshgrid(np.arange(-32.0, 32.01, 0.25), np.arange(-32.0, 32.01, 0.25))
        la, lo, _ = FRAME.enu_to_geodetic(e, n, 0.0)

        def no(*_a, **_k):
            raise AssertionError("waited on the lidar decisions")
        with patch.object(roads, "ground_parts", no), patch.object(roads, "bridge_specs", no):
            mat = surface.paint_roads(np.full(e.shape, surface.GRASS, np.uint8), la, lo, [f], 0.25, quick=True)
        self.assertEqual(mat[128, 128], surface.ASPHALT, "the crossing's middle")
        self.assertNotEqual(mat[150, 150], surface.ASPHALT, "no rounded corner in the stand-in")

    def test_corner_grading_holds_the_new_pavement_on_a_hillside(self):
        # a road with a narrow flat shoulder (grading.shoulder: a motorway's ramp terminal, an expressway) meets a
        # secondary: its 12 m corners' fans reach past the roads' graded ground
        # Keep this grading fixture's original 13 m carriageway explicit: lane defaults must not change the
        # geometry whose corner blending is measured here.
        f = features([[(-100, 0), (0, 0), (100, 0)], [(0, -100), (0, 0), (0, 100)]],
                     ["motorway", "secondary"], widths=[(0, 13.0)])
        _, rows, corners = roadcorners.source([f], frame=FRAME)
        rows = [(fid, sp, np.c_[p[:, :2], np.full(len(p), 10.0)], lon) for fid, sp, p, lon in rows]
        plans = [(fid, grading.Plan(p[:, :2], p[:, 2], sp.width / 2 + grading.shoulder(sp), road_half=sp.width / 2))
                 for fid, sp, p, _ in rows]
        extra = roadcorners.grade(rows)
        self.assertEqual(len({f.rsplit(":", 1)[0] for f, _ in extra}), 4)      # (lines along each corner)
        # in each fan: between its old square corner and its arc's middle
        q = np.array([(np.asarray(c["fill"])[0, :2] + np.asarray(c["arc"])[len(c["arc"]) // 2, :2]) / 2 for c in corners])
        base = np.full(len(q), 16.0)
        z = grading.grade_points(q[:, 0], q[:, 1], base, [p for _, p in plans + extra])
        np.testing.assert_allclose(z, 10.0, atol=0.05)
        # on a slope the roads keep their heights (the corners' lines stay off the carriageways: only grade_points'
        # blending over its transitions moves a centreline, by centimetres at the junction, as the roads move each other)
        rows = [(fid, sp, np.c_[p[:, :2], 10.0 + 0.06 * p[:, 0] + 0.03 * p[:, 1]], lon) for fid, sp, p, lon in rows]
        plans = [(fid, grading.Plan(p[:, :2], p[:, 2], sp.width / 2 + grading.shoulder(sp), road_half=sp.width / 2))
                 for fid, sp, p, _ in rows]
        extra = roadcorners.grade(rows)
        self.assertTrue(extra)
        t = np.linspace(-30.0, 30.0, 61)
        cx, cy = np.r_[t, np.zeros(61)], np.r_[np.zeros(61), t]
        base = np.full(len(cx), 16.0)
        np.testing.assert_allclose(grading.grade_points(cx, cy, base, [p for _, p in plans + extra]),
                                   grading.grade_points(cx, cy, base, [p for _, p in plans]), atol=0.09)
        # (0.09: the segments' lines carried on past their joints, grading.EXTRAP_M, 7.8 cm at 9 m from the junction)
        # two streets (a sidewalk-wide flat shoulder each, in the country too): their corners are on it already
        _, rows, _ = roadcorners.source([crossing()], frame=FRAME)
        self.assertEqual(roadcorners.grade([(fid, sp, np.c_[p[:, :2], np.full(len(p), 10.0)], lon)
                                            for fid, sp, p, lon in rows]), [])

    def test_grade_rows_take_the_plans_heights(self):
        f = features([[(-100, 0), (0, 0), (100, 0)], [(0, -100), (0, 0), (0, 100)]], ["motorway", "secondary"])
        _, rows, _ = roadcorners.source([f], frame=FRAME)
        parts, plans = [], []
        for i in range(len(f)):
            for ring in roads.ground_parts(f, i):
                parts.append((str(f.ids[i]), roads.road_specs(f)[i], ring))
                e, n, _ = FRAME.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.0)
                xy = np.c_[e, n]
                plans.append(grading.Plan(xy, 5.0 + 0.01 * xy[:, 0], 4.0))
        got, heights = roadcorners.grade_rows(parts, plans, FRAME)
        self.assertEqual([r[0] for r in got], [r[0] for r in rows])
        self.assertEqual(sorted(heights), sorted(r[0] for r in rows))
        extra = roadcorners.grade(got, heights=heights)
        self.assertEqual(len({f.rsplit(":", 1)[0] for f, _ in extra}), 4)
        for _f, p in extra:     # (the plans' heights by the tangents: 5 m + 1 %, not the rows' 0)
            self.assertTrue(np.all(np.abs(p.z - 5.0) < 0.35))

    def test_edge_curves_join_the_straight_edge_lines_at_both_tangents(self):
        _, rows, corners = roadcorners.source([crossing()], frame=FRAME)
        chunks, cuts = roadcorners.tile(rows, (-50.0, -50.0, 50.0, 50.0), False)
        lines = [c for c in chunks if c["m"] != DECAL]
        self.assertEqual(len(lines), 4)
        self.assertEqual(len(cuts), 4)
        off = 4.0 - roads.EDGE_LINE["inset"]
        for c in lines:
            p = np.array(c["n"])
            for at in (0, -1):
                self.assertAlmostEqual(min(abs(p[at, 0]), abs(p[at, 1])), off, delta=0.03)
            self.assertGreater(np.linalg.norm(np.diff(p[:, :2], axis=0), axis=1).min(), 0.1)

    def test_t_junction_and_grade_separated_crossing(self):
        f = features([[(-100, 0), (0, 0), (100, 0)], [(0, 0), (0, 100)]], ["secondary"] * 2)
        self.assertEqual(len(roadcorners.source([f], frame=FRAME)[2]), 2)
        f = crossing()
        f.rules["flags"] = rules([(1, "is_bridge")])
        self.assertEqual(roadcorners.source([f], frame=FRAME)[2], [], "no corners under an overpass")

    def test_tile_boundaries_keep_the_same_pavement(self):
        f = crossing()
        left = surface.photo_roads(np.full((128, 128, 3), 230, np.uint8), FRAME, -32.0, -16.0, 32.0, [f])
        right = surface.photo_roads(np.full((128, 128, 3), 230, np.uint8), FRAME, 0.0, -16.0, 32.0, [f])
        full = surface.photo_roads(np.full((256, 256, 3), 230, np.uint8), FRAME, -32.0, -32.0, 64.0, [f])
        np.testing.assert_array_equal(left[40:88, 88:116], full[104:152, 88:116])
        np.testing.assert_array_equal(right[40:88, 12:40], full[104:152, 140:168])

    def test_no_trees_on_the_new_corner(self):
        f = crossing()
        lon, lat = FRAME.lon0, FRAME.lat0
        mx, my = vegetation._to3857(lon, lat)
        scale = 1 / np.cos(np.radians(lat))
        chm = SimpleNamespace(x0=mx - 32 * scale, y0=my + 32 * scale, dx=0.5 * scale, dy=0.5 * scale)
        road = np.zeros((128, 128), bool)
        vegetation._mask_roads(f, road, chm, clear=0.0)
        self.assertFalse(road[53, 75], "(5.5, 5.5) is off both roads' corridors")
        vegetation._mask_corners([f], (road,), chm, (lon - 0.001, lat - 0.001, lon + 0.001, lat + 0.001))
        self.assertTrue(road[53, 75], "... and on the corner's")
        self.assertFalse(road[44, 84], "(10, 10) stays free")

    def test_no_trees_beside_a_small_islands_kerb(self):
        """A one-way loop's island (Irvine, 33.72056,-117.77967): its pointed noses past the rounded kerb are asphalt, a
        palm stood on one."""
        f = features([[(-24, 0), (0, -9), (24, 0)], [(24, 0), (0, 9), (-24, 0)]], ["tertiary"] * 2)
        f.rules["oneway"] = rules([(0, 1.0), (1, 1.0)], "float")
        lon, lat = FRAME.lon0, FRAME.lat0
        around = (lon - 0.001, lat - 0.001, lon + 0.001, lat + 0.001)
        noses = roadcorners.island_noses([f], lonlat_bounds=around)
        self.assertEqual(len(noses), 1)
        kerb = np.column_stack(FRAME.geodetic_to_enu(noses[0][1][0], noses[0][1][1], np.zeros(len(noses[0][1][0])))[:2])
        mx, my = vegetation._to3857(lon, lat)
        scale = 1 / np.cos(np.radians(lat))
        chm = SimpleNamespace(x0=mx - 32 * scale, y0=my + 32 * scale, dx=0.5 * scale, dy=0.5 * scale)
        mask = np.zeros((128, 128), bool)
        vegetation._mask_corners([f], (mask,), chm, around)
        at = int(np.ceil((32.0 + kerb[:, 0].max() + 1.0) / 0.5))
        self.assertTrue(mask[64, at], "past the kerb's nose, inside the loop")
        self.assertFalse(mask[64, 64], "the island itself stays free")
        self.assertFalse(mask[10, 64], "outside the loop too")


class PassageTest(unittest.TestCase):
    """A bus station's drive lanes are the map's roads in the corners and specs, for the road tiles and the trees alike
    (tq410: they were widened by busstations.PASSAGE_IDS, the lanes this process's road jobs had found, so the corners
    followed job order; Codex r384-vegkey r2 P1 keyed the road tiles' corners by that set's size)."""

    def test_a_station_lane_does_not_change_the_corners(self):
        import inspect
        f = crossing(cls="service")
        with patch.object(roadcorners, "_CACHE", type(roadcorners._CACHE)()):
            entry = roadcorners._entry([f], frame=FRAME)
            plain = roads.road_specs(f)[0].width
            widths = lambda e: sorted(sp.width for _, sp, *_ in e[1])       # noqa: E731
            self.assertEqual(set(widths(entry)), {plain}, "the map's width, as for any service road")
            self.assertEqual(vegetation.Vegetation(None, None)._specs(f)[0].width, plain, "the trees' specs the same")
            self.assertIs(roadcorners._entry([f], frame=FRAME), entry, "kept, keyed by the cells alone")
        for fn in (roadcorners._entry, roadcorners.pads, roads.road_specs, roads._road_specs_kept):
            self.assertNotIn("passages", inspect.signature(fn).parameters, fn.__name__)

    def test_measured_widths_memo_holds_no_widened_lane(self):
        # (Codex r384-vegkey r3 P1: the measured widths' specs were made from widened ones and remembered so; tq410:
        # nothing widens them now)
        f = crossing(cls="service")
        plain = roads.road_specs(crossing(cls="service"))[0].width
        with patch.object(roads, "_measured_widths", lambda feats, specs, widths: specs):
            w = object()
            self.assertEqual(roads.road_specs(f, None, w)[0].width, plain)
            self.assertEqual(roads.road_specs(f)[0].width, plain)

    def test_older_measured_widths_facts_not_read(self):
        # (Codex r384-vegkey r4 P1: the measured widths' facts kept before round 3 hold widened lanes, under the same
        # key; they are versioned now, roads.MEASURED_SPECS, and older ones are not asked for)
        # (7.5 m: the two-way lane width busstations.PASSAGE_W_TWOWAY_M had, deleted in tq410)
        import json
        plain = roads.road_specs(crossing(cls="service"))
        old = json.loads(json.dumps(roads._specs_json([s._replace(width=7.5) for s in plain])))
        asked = []

        def load(feats, kind, extra):
            if kind != "specs":
                return None
            asked.append(extra)
            measured_old = extra[0] and getattr(roads, "MEASURED_SPECS", None) not in extra
            return old if measured_old else None        # (an older process's measured widths' facts)
        with patch.object(roads, "_facts_load", load), \
                patch.object(roads, "_measured_widths", lambda feats, specs, widths: specs):
            got = roads.road_specs(crossing(cls="service"), None, object())
        self.assertEqual(got[0].width, plain[0].width)
        self.assertTrue(any(roads.MEASURED_SPECS in e for e in asked))
        self.assertFalse(any(roads.MEASURED_SPECS in e for e in asked if e and e[0] is False),
                         "only the measured widths' moved")


class ApplyCutsTest(unittest.TestCase):
    def test_a_cut_left_behind_its_node_ends_the_line_there(self):
        # (the line leaves the cut where it starts behind the node, along -1 m, not across t: its end was extrapolated
        # 11 m past the line's own end, and a decal ran on 3 km past its tile)
        import junctions
        line = np.c_[np.linspace(-50.0, 50.0, 11), np.full(11, 5.0), np.zeros(11)]
        pieces = junctions.apply_cuts(line, [(np.array([0.0, 0.0]), np.array([1.0, 0.0]), 10.0)])
        ends = sorted(float(p[k, 0]) for p, _ in pieces for k in (0, -1))
        self.assertEqual(len(pieces), 2)
        self.assertAlmostEqual(ends[0], -50.0)
        self.assertAlmostEqual(ends[-1], 50.0)
        self.assertAlmostEqual(ends[1], -1.0, delta=0.5)
        self.assertAlmostEqual(ends[2], 10.0, delta=0.01)

    def test_many_cuts_at_once(self):
        # (the cuts evaluated in one (samples, cuts) pass instead of a loop: the pinned pieces and their exact
        # cut ends are the per-cut loop's, bit for bit)
        import junctions
        line = np.c_[np.linspace(-50.0, 50.0, 21), np.full(21, 3.0), np.zeros(21)]
        cuts = [
            (np.array([-20.0, 0.0]), np.array([1.0, 0.0]), 0.0),     # removes -21 < x < -20
            (np.array([10.0, 0.0]), np.array([1.0, 0.0]), 4.0),      # removes 9 < x < 14
            (np.array([30.0, 0.0]), np.array([0.0, 1.0]), 5.0),      # angled: removes y < 8, |x - 30| < 40
        ]
        pieces = junctions.apply_cuts(line, cuts)
        self.assertEqual([f for _, f in pieces], [(False, True), (True, True)])
        self.assertEqual([len(p) for p, _ in pieces], [59, 21])
        for p, (x0, x1) in zip((p for p, _ in pieces), ((-50.0, -20.5), (-20.0, -10.0))):
            self.assertAlmostEqual(p[0, 0], x0, delta=1e-9)
            self.assertAlmostEqual(p[-1, 0], x1, delta=1e-9)
            np.testing.assert_array_equal(p[:, 1], 3.0)
            np.testing.assert_array_equal(p[:, 2], 0.0)

    def test_ramp_ranges_pinned(self):
        import junctions
        run = np.c_[np.linspace(0.0, 60.0, 13), np.zeros(13), np.zeros(13)]
        ramps = [
            (np.array([10.0, -2.0]), np.array([1.0, 0.0]), 8.0, 14.0),
            (np.array([35.0, 2.0]), np.array([1.0, 0.0]), 33.0, 38.0),   # past the run's end: no range
            (np.array([500.0, 0.0]), np.array([1.0, 0.0]), 1.0, 2.0),     # off the run: no range
        ]
        got = junctions.ramp_ranges(run, ramps)
        self.assertEqual(len(got), 1)
        self.assertAlmostEqual(got[0][0], 18.0, delta=1e-9)
        self.assertAlmostEqual(got[0][1], 24.0, delta=1e-9)


class RuralTeeTest(unittest.TestCase):
    """A rural T of two tertiary roads (no sidewalks): one fill per corner, the gravel edge and (where the country's
    tertiary roads have edge lines) an edge line along each arc; the straight ones end at the tangents."""

    def build(self, country, in_ground=False):
        with patch.object(roads, "ROADS_IN_GROUND", in_ground):
            return roads.build_tile(FRAME, 0, 0, [tee()], flat, walks=[], country=country) + \
                roads.build_tile(FRAME, -1, 0, [tee()], flat, walks=[], country=country)

    def test_sweden_paints_a_give_way_line_on_the_lesser_road(self):
        f = features([[(-100, 0), (0, 0)], [(0, 0), (100, 0)], [(0, 0), (0, 100)]], ["primary", "primary", "residential"])
        def teeth(country):
            return [c for t in (0, -1) for c in roads.build_tile(FRAME, t, 0, [f], flat, walks=[], country=country)
                    if c.get("layer") == "mark" and len(c.get("poly") or ()) == 3]
        got = teeth("SE")
        self.assertTrue(got, "M14's triangles")
        self.assertTrue(all(q[1] > 5.0 for c in got for q in c["poly"]), "on the side road, back from the main road")
        self.assertEqual(teeth("DE"), [])

    def test_one_fill_per_corner_and_lines_along_each_arc(self):
        chunks = self.build("DE")
        self.assertEqual(sum(bool(c.get("poly")) and not c.get("puddle") for c in chunks), 2)
        self.assertEqual(len(curved(chunks)), 2)
        self.assertEqual(len(curved(chunks, DECAL)), 2)
        self.assertEqual(sum(bool(c.get("poly")) and not c.get("puddle") for c in self.build("DE", True)), 0)     # (painted in the ground)
        # the US paints no edge lines on tertiary roads (markings._US.edge_classes): the gravel edge only
        us = self.build("US")
        self.assertEqual(len(curved(us)), 0)
        self.assertEqual(len(curved(us, DECAL)), 2)

    def test_no_gravel_edge_round_the_mouth_of_a_mapped_driveway(self):
        # (its straight sides have none either, #2162; an alley's mouth keeps the two arcs)
        def arcs(service):
            f = tee()
            f.attrs["class"] = np.array(["residential", "service"])
            f.attrs["osm_service"] = np.array(["", service])
            chunks = [c for t in (0, -1) for c in roads.build_tile(FRAME, t, 0, [f], flat, walks=[], country="US")]
            lines = [np.array([q[:2] for q in c["n"]], float) for c in chunks if c["m"] == DECAL]
            # (a service road's corners are small, fewer nodes than curved() asks: told by their turn)
            return sum(np.dot(p[1] - p[0], p[-1] - p[-2]) < 0.5 * np.linalg.norm(p[1] - p[0]) *
                       np.linalg.norm(p[-1] - p[-2]) for p in lines)
        self.assertEqual(arcs("alley"), 2)
        self.assertEqual(arcs("driveway"), 0)

    def test_straight_edges_end_at_the_tangents(self):
        chunks = self.build("DE")
        h = roads.road_specs(tee())[0].width / 2     # (the tertiary's: the frame's measured rural width, WIDTH_TABLE)
        t = h + junctions_pave()              # half the side road's width + the radius
        decal = h + (roads.EDGE_DECAL_AT - 0.5) * roads.EDGE_DECAL["w"]
        line = h - roads.EDGE_LINE["inset"]
        for m, off in ((DECAL, decal), ("line_white", line)):
            north = [np.array(c["n"]) for c in chunks if c["m"] == m and len(c["n"]) <= 10
                     and all(abs(q[1] - off) < 0.02 for q in c["n"])]
            self.assertTrue(north)
            xs = np.concatenate([p[:, 0] for p in north])
            self.assertFalse(np.any(np.abs(xs) < t - 0.02), m)        # nothing across the side road's mouth
            self.assertTrue(np.any(np.abs(np.abs(xs) - t) < 0.02), m)  # each ends at its tangent
            arcs = [np.array(c["n"]) for c in curved(chunks, m)]
            ends = np.vstack([p[[0, -1], :2] for p in arcs])
            for q in np.vstack([p[[0, -1], :2] for p in north]):
                if abs(abs(q[0]) - t) < 0.02:
                    self.assertLess(np.hypot(*(ends - q).T).min(), 0.02, m)     # the arc starts there

    def test_gravel_edge_runs_on_across_the_far_side_of_a_split_t(self):
        # the map splits the through road at the junction: its far side's gravel edge went 5 m short of the node on
        # each half (the side road's and the other half's EDGE_DECAL_GAP_M); now one edge, the corners' arcs whole
        f = features([[(-100, 0), (0, 0)], [(0, 0), (100, 0)], [(0, 0), (0, 100)]], ["tertiary"] * 3)
        chunks = [c for t in ((0, -1), (-1, -1), (0, 0), (-1, 0))
                  for c in roads.build_tile(FRAME, *t, [f], flat, walks=[], country="DE")]
        south = [np.array(c["n"]) for c in chunks if c["m"] == DECAL and np.all(np.array(c["n"])[:, 1] < 0)]
        xs = np.sort(np.concatenate([[p[0, 0], p[-1, 0]] for p in south]))
        self.assertTrue(np.any(np.abs(xs) < 0.01))                  # both halves reach the node
        self.assertEqual(len(curved(chunks, DECAL)), 2)
        # a ramp leaving a one-way carriageway keeps its gore clear (roads._going_on: no reduced gap there)
        sp = roads.Spec(7.0, "paved", False, "motorway", True, dir=1)
        rows = [("a", sp, np.array([[-100.0, 0.0, 0.0], [0.0, 0.0, 0.0]]), 0.0),
                ("b", sp, np.array([[0.0, 0.0, 0.0], [100.0, 0.0, 0.0]]), 0.0),
                ("r", sp, np.array([[0.0, 0.0, 0.0], [100.0, -30.0, 0.0]]), 0.0)]
        self.assertEqual(roads._going_on(rows), {("a", "b"), ("b", "a")})

    def test_corners_with_sidewalks_are_unchanged(self):
        f = tee("residential")
        urban = lambda la, lo: np.ones(np.shape(la), bool)      # noqa: E731
        self.assertTrue(all(roads.has_sidewalks(sp) for sp in roads.road_specs(f, urban)))
        self.assertEqual(roadcorners.source([f], urban, frame=FRAME)[2], [])
        for in_ground in (False, True):
            with patch.object(roads, "ROADS_IN_GROUND", in_ground):
                got = roads.build_tile(FRAME, 0, 0, [f], flat, urban, walks=[], country="DE")
                with patch.object(roadcorners, "tile", lambda *a, **k: ([], {})):
                    before = roads.build_tile(FRAME, 0, 0, [f], flat, urban, walks=[], country="DE")
            self.assertEqual(got, before)


def junctions_pave():
    import junctions
    return junctions.PAVE_RADIUS


if __name__ == "__main__":
    unittest.main()
