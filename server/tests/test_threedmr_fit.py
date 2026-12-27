"""A 3dmr.eu model on its own building (threedmr.osm_yaw with the mesh, building relations' outlines) and the ordinary
building it stands for left out of whichever tile owns it (buildings.leave_out_under, models_key). Synthetic shapes: a
five-sided building mapped as a relation with a kiosk in its courtyard, as seen in a player's video, and rectangles."""

import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import buildings as bld  # noqa: E402
import geodesy  # noqa: E402
import roads  # noqa: E402
import threedmr  # noqa: E402
from test_buildings import rect  # noqa: E402

LAT, LON = 10.0, 20.0
MODEL = 900001


def ngon(n, r, turn=0.0):
    a = np.radians(np.arange(n) * 360.0 / n + turn)
    return np.stack([r * np.cos(a), r * np.sin(a)], 1)


def turned(xy, deg):
    a = math.radians(deg)
    return np.asarray(xy) @ np.array([[math.cos(a), math.sin(a)], [-math.sin(a), math.cos(a)]])


def slab(ring, h=20.0, step=4.0):
    """(positions, tris) of a prism over ring: its roof and, every step m, its walls (as a real model's base has)."""
    pts = []
    for a, b in zip(ring, np.roll(ring, -1, axis=0)):
        k = max(1, int(np.hypot(*(b - a)) // step))
        pts += [a + (b - a) * i / k for i in range(k)]
    p, n = np.array(pts), len(pts)
    c = ring.mean(0)
    pos = np.concatenate([np.c_[p, np.zeros(n)], np.c_[p, np.full(n, h)], [[c[0], c[1], h]]])
    tris = []
    for i in range(n):
        j = (i + 1) % n
        tris += [[i, j, n + j], [i, n + j, n + i], [n + i, n + j, 2 * n]]
    return pos, np.array(tris)


class Osm:
    """An OSM API 0.6 map response put together from outlines in metres round (LAT, LON)."""

    def __init__(self):
        self.nodes, self.items, self.n = [], [], 0

    def _nodes(self, ring):
        refs = []
        for e, n in ring:
            self.n += 1
            lon = LON + e / (111320.0 * math.cos(math.radians(LAT)))
            self.nodes.append(f'<node id="{self.n}" lat="{LAT + n / 111132.0:.9f}" lon="{lon:.9f}"/>')
            refs.append(self.n)
        return refs

    def _way(self, refs, tags):
        self.n += 1
        self.items.append(f'<way id="{self.n}">' + "".join(f'<nd ref="{r}"/>' for r in refs)
                          + "".join(f'<tag k="{k}" v="{v}"/>' for k, v in tags.items()) + "</way>")
        return self.n

    def way(self, ring, **tags):
        refs = self._nodes(ring)
        return self._way(refs + refs[:1], tags or {"building": "yes"})

    def relation(self, outer, inner, cut=False, **tags):
        """outer in two ways that run against each other, as mappers leave them."""
        r = self._nodes(outer)
        h = len(r) // 2
        a, b = self._way(r[:h + 1], {}), self._way((r[h:] + r[:1])[::-1], {})
        c = self.way(inner, note="courtyard")
        self.n += 1
        members = [(a, "outer"), (b + 1000 if cut else b, "outer"), (c, "inner")]
        self.items.append(f'<relation id="{self.n}">'
                          + "".join(f'<member type="way" ref="{m}" role="{role}"/>' for m, role in members)
                          + "".join(f'<tag k="{k}" v="{v}"/>' for k, v in dict(tags, type="multipolygon").items())
                          + "</relation>")

    def xml(self):
        return ("<?xml version='1.0'?><osm version='0.6'>" + "".join(self.nodes) + "".join(self.items)
                + "</osm>").encode()


def yaw_of(osm, mesh_ring, model=MODEL):
    """The yaw buildings._model_mesh turns a slab over mesh_ring by, the model at (LAT, LON)."""
    pos, tris = slab(mesh_ring)
    got = (pos, np.zeros((len(pos), 2)), tris, None, [], np.zeros(len(tris), np.int64))
    c = {"id": model, "latlon": (LAT, LON)}
    with tempfile.TemporaryDirectory() as d, mock.patch.object(threedmr, "_osm_down_until", 0.0), \
            mock.patch("threedmr.fetch_model", return_value=b"glb"), \
            mock.patch("threedmr.gltf_mesh", return_value=got), \
            mock.patch("threedmr._urllib_fetch", return_value=osm.xml()):
        out = bld._model_mesh(c, d)[0]
    a = pos[0, :2] - pos[-1, :2]
    b = out[0, :2] - out[-1, :2]
    return round(math.degrees(math.atan2(a[0] * b[1] - a[1] * b[0], a[0] * b[0] + a[1] * b[1])), 3)


class YawTest(unittest.TestCase):
    PENTAGON = ngon(5, 120.0, 18.0)
    YARD = ngon(5, 50.0, 18.0)
    KIOSK = turned(rect(-12.0, -8.0, 24.0, 16.0), 15.0)

    def relation(self, **tags):
        osm = Osm()
        osm.way(self.KIOSK)
        osm.relation(self.PENTAGON, self.YARD, **(tags or {"building": "yes"}))
        return osm

    def test_a_building_relation_wins_over_the_kiosk_in_its_courtyard(self):
        with mock.patch("threedmr._urllib_fetch", return_value=self.relation().xml()):
            rings, tagged = threedmr._osm_building_rings(LAT, LON, MODEL, None, 1.0)
        self.assertEqual((sorted(len(r) for r in rings), tagged), ([4, 5], False))
        self.assertEqual(yaw_of(self.relation(), self.PENTAGON), 0.0, "it stands right as downloaded")

    def test_the_relation_s_own_tag_places_the_model(self):
        # (on its box's centre, where write_model puts the model's: not its corners' mean)
        lop = np.array([[-60.0, -20.0], [-58.0, -20.0], [-56.0, -20.0], [40.0, -20.0], [40.0, 30.0], [-60.0, 30.0]])
        osm = Osm()
        osm.relation(lop, rect(-10.0, 0.0, 10.0, 10.0), building="yes", **{"3dmr": str(MODEL)})
        with tempfile.TemporaryDirectory() as d, mock.patch.object(threedmr, "_osm_down_until", 0.0), \
                mock.patch("threedmr._urllib_fetch", return_value=osm.xml()):
            la, lo = threedmr.osm_polygon_position(LAT, LON, MODEL, d)
        self.assertAlmostEqual((la - LAT) * 111132.0, 5.0, delta=0.01)
        self.assertAlmostEqual((lo - LON) * 111320.0 * math.cos(math.radians(LAT)), -10.0, delta=0.01)

    def test_a_relation_and_its_way_with_one_tag_are_one_building(self):
        osm = Osm()
        w = osm.way(self.PENTAGON, building="yes", **{"3dmr": str(MODEL)})
        osm.items.append(f'<relation id="99999"><member type="way" ref="{w}" role="outer"/><tag k="type" '
                         f'v="multipolygon"/><tag k="building" v="yes"/><tag k="3dmr" v="{MODEL}"/></relation>')
        with mock.patch("threedmr._urllib_fetch", return_value=osm.xml()):
            rings, tagged = threedmr._osm_building_rings(LAT, LON, MODEL, None, 1.0)
        self.assertEqual((len(rings), tagged), (1, True))

    def test_a_tagged_relation_cut_by_the_map_asked_for_turns_nothing(self):
        osm = Osm()
        osm.way(self.KIOSK)
        osm.relation(self.PENTAGON, self.YARD, cut=True, building="yes", **{"3dmr": str(MODEL)})
        self.assertEqual(yaw_of(osm, turned(rect(-12.0, -8.0, 24.0, 16.0), 0.0)), 0.0)

    def test_a_five_sided_plan(self):
        osm = Osm()
        osm.way(self.PENTAGON)
        self.assertEqual(yaw_of(osm, self.PENTAGON), 0.0)
        self.assertEqual(yaw_of(osm, turned(self.PENTAGON, -25.0)), 25.0, "one turned wrongly is still set right")

    def test_a_rectangle_keeps_its_turn(self):
        # (dev's answers, by the edges' directions: the same now)
        box = rect(-30.0, -15.0, 60.0, 30.0)
        for turn in (0.0, 5.0, 20.0, -35.0):
            with self.subTest(turn=turn):
                osm = Osm()
                osm.way(turned(box, turn))
                self.assertEqual(yaw_of(osm, box), turn)

    def test_a_rectangle_its_overlap_cannot_place_keeps_its_turn(self):
        # (a tower mapped alone, modelled with its podium: the outline lies inside the plan whatever the turn)
        osm = Osm()
        osm.way(turned(rect(-10.0, -8.0, 20.0, 16.0), 20.0))
        self.assertEqual(yaw_of(osm, rect(-30.0, -30.0, 60.0, 60.0)), 20.0)

    def test_a_neighbour_s_direction_turns_no_statue(self):
        osm = Osm()
        osm.way(turned(rect(-10.0, -8.0, 20.0, 16.0), 20.0) + (40.0, 0.0))
        self.assertEqual(yaw_of(osm, rect(-0.5, -0.5, 1.0, 1.0)), 0.0)

    def test_two_models_in_one_place_keep_their_own_outlines(self):
        osm = Osm()
        osm.way(rect(-20.0, -10.0, 40.0, 20.0), building="yes", **{"3dmr": "1"})
        osm.way(rect(-5.0, -5.0, 10.0, 10.0), building="yes", **{"3dmr": "2"})
        for order in ((1, 2), (2, 1)):
            with tempfile.TemporaryDirectory() as d, mock.patch.object(threedmr, "_osm_down_until", 0.0), \
                    mock.patch("threedmr._urllib_fetch", return_value=osm.xml()):
                got = {m: threedmr._osm_ring_cached(LAT, LON, m, d) for m in order}
            self.assertEqual({m: round(float(np.ptp(r[:, 0]))) for m, (r, _t) in got.items()}, {1: 40, 2: 10})


class OutageTest(unittest.TestCase):
    """OpenStreetMap out of reach: the model stands as downloaded for now, and nothing of that is kept."""

    def test_nothing_made_without_the_outline_is_kept(self):
        import revisit
        pos, tris = slab(YawTest.PENTAGON)
        osm = Osm()
        osm.way(turned(YawTest.PENTAGON, 30.0), building="yes")
        got = (pos, np.zeros((len(pos), 2)), tris, None, [], np.zeros(len(tris), np.int64))
        frame = geodesy.EnuFrame(LAT, LON)
        tx, ty = roads.tile_of(0.0, 0.0) if hasattr(roads, "tile_of") else (0, 0)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(threedmr, "_osm_down_until", 0.0), \
                mock.patch("threedmr.fetch_model", return_value=b"glb"), \
                mock.patch("threedmr.gltf_mesh", return_value=got), \
                mock.patch("threedmr.cached_info", return_value={}), \
                mock.patch("threedmr.region_ids", return_value=[MODEL]), \
                mock.patch("threedmr.model_position", return_value=(LAT, LON, False, "api")), \
                mock.patch("threedmr._urllib_fetch", side_effect=OSError("no network")) as fetch:
            def build():
                before, solids = revisit.thread_faults(), []
                bld.bridge_footprints(frame, tx, ty, d, solids=solids)
                return solids, revisit.thread_faults() - before
            blind, faults = build()
            self.assertEqual(len(blind), 1)
            self.assertGreater(faults, 0)
            self.assertGreater(build()[1], 0)                      # (not asked again yet: still not kept)
            cache = os.path.join(d, "threedmr_cache")
            self.assertEqual(os.listdir(cache) if os.path.isdir(cache) else [], [])
            threedmr._osm_down_until = 0.0
            fetch.side_effect, fetch.return_value = None, osm.xml()
            right, faults = build()
            self.assertEqual(faults, 0)
            self.assertNotEqual(right[0][0], blind[0][0])
            self.assertEqual(build(), (right, 0))


class NextDoorTest(unittest.TestCase):
    """A model in tile (0, 0) whose building's own centre is in tile (1, 0)."""
    AT = (roads.TILE - 6.0, 60.0)
    RING = ngon(5, 120.0, 18.0)

    def setUp(self):
        self.f = geodesy.EnuFrame(LAT, LON)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = d.name
        la, lo, _ = self.f.enu_to_geodetic(*self.AT, 0.0)
        self.latlon = (float(la), float(lo))
        pos, tris = slab(self.RING)
        self.mesh = (pos, np.zeros((len(pos), 2)), tris, None, [], np.zeros(len(tris), np.int64))
        i, j = math.floor(LAT / threedmr.REGION_DEG), math.floor(LON / threedmr.REGION_DEG)
        cla, clo, _ = self.f.enu_to_geodetic(roads.TILE / 2, roads.TILE / 2, 0.0)
        i, j = math.floor(float(cla) / threedmr.REGION_DEG), math.floor(float(clo) / threedmr.REGION_DEG)
        for name in ("a", "b"):
            c = os.path.join(self.root, name, "threedmr_cache")
            os.makedirs(c)
            for di in (-1, 0, 1):           # (the frame's origin is on a region's corner)
                for dj in (-1, 0, 1):
                    with open(os.path.join(c, f"region_{i + di}_{j + dj}.json"), "w") as fh:
                        json.dump([MODEL], fh)
        for p in (mock.patch("threedmr.model_position", return_value=(*self.latlon, True, "osm")),
                  mock.patch.object(bld, "_model_mesh", return_value=self.mesh)):
            p.start()
            self.addCleanup(p.stop)

    def solids(self, cache, tx, ty=0):
        got = []
        self.assertEqual(bld.bridge_footprints(self.f, tx, ty, cache, solids=got), [])
        return got

    def items(self, tx):
        """The big building and a house beyond it, in tile (tx, 0)'s frame."""
        x0, y0, _, _ = roads.tile_bbox(tx, 0)
        big = self.RING + (self.AT[0] + 8.0, self.AT[1]) - (x0, y0)
        house = rect(self.AT[0] + 140.0 - x0, 50.0 - y0, 12.0, 10.0)
        return [(bld.Spec(ring=r, height=8.0, min_h=0.0, cls=c), 0.0, 8.0)
                for r, c in ((big, ""), (house, "house"), (big, "toll_booth"))]

    def left(self, cache, tx):
        x0, y0, _, _ = roads.tile_bbox(tx, 0)
        return [it[0].cls for it in bld.leave_out_under(self.items(tx), self.solids(cache, tx), x0, y0)]

    def test_the_building_owned_next_door_is_left_out(self):
        self.assertEqual(self.left(os.path.join(self.root, "a"), 1), ["house", "toll_booth"])

    def test_a_big_building_s_outer_parts_go_with_it_in_its_own_tile(self):
        # (a 450 m five-sided building mapped in parts: its outer roofs' centres are 190 m from the model's middle,
        # past the circle the tile clears; the houses past the model stay)
        ring = ngon(5, 235.0, 18.0)
        ring = ring - threedmr.box_centre(ring)         # (as a model is baked: on its box's centre)
        pos, tris = slab(ring)
        mesh = (pos, None, tris, None, [], None)
        x0, y0, _, _ = roads.tile_bbox(0, 0)
        parts = [np.array([a, b, b * 0.9, a * 0.9]) + self.AT - (x0, y0) for a, b in zip(ring, np.roll(ring, -1, 0))]
        house = rect(self.AT[0] + 235.0 - x0, 50.0 - y0, 12.0, 10.0)
        items = [(bld.Spec(ring=r, height=8.0, min_h=0.0, cls=""), 0.0, 8.0) for r in (*parts, house)]
        circle = [(MODEL, *self.AT, bld.SUPPRESS_MAX_M)]
        self.assertEqual(len(bld._suppress_under_models(items, circle, x0, y0)), 6, "all of them past the circle")
        left = []
        with mock.patch.object(bld, "_model_mesh", return_value=mesh), \
                mock.patch.object(bld, "build_parts", side_effect=lambda rows, **k: left.extend(rows)):
            bld.road_tile(self.f, 0, 0, None, None, items=items, entries=[], radii=circle,
                          solids=self.solids(os.path.join(self.root, "a"), 0))
        self.assertEqual([it[0].ring is house for it in left], [True])

    def test_far_tiles_know_nothing_of_it(self):
        self.assertEqual(self.solids(os.path.join(self.root, "a"), 4), [])

    def test_a_town_inside_a_modelled_wall_stays(self):
        a, b = self.RING, self.RING * 0.95
        pos = np.c_[np.concatenate([a, b]), np.zeros(10)]
        tris = np.array([t for i in range(5) for j in [(i + 1) % 5] for t in ([i, j, 5 + j], [i, 5 + j, 5 + i])])
        with mock.patch.object(bld, "_model_mesh", return_value=(pos, None, tris, None, [], None)):
            self.assertEqual(self.left(os.path.join(self.root, "a"), 1), ["", "house", "toll_booth"])

    def test_the_order_of_the_tiles_changes_nothing(self):
        got = []
        for name, order in (("a", (0, 1, 2)), ("b", (2, 1, 0))):
            cache = os.path.join(self.root, name)
            seen = {tx: (self.solids(cache, tx), self.left(cache, tx)) for tx in order}
            keys = {tx: bld.models_key(self.f, roads.tile_bbox(tx, 0), cache) for tx in order}
            got.append(json.dumps([[seen[tx], keys[tx]] for tx in (0, 1, 2)]))
        self.assertEqual(got[0], got[1])

    def test_a_model_too_wide_to_be_placed_hides_nothing(self):
        pos, tris = slab(self.RING * 5.0, step=50.0)
        with mock.patch.object(bld, "_model_mesh", return_value=(pos, None, tris, None, [], None)):
            self.assertEqual(self.solids(os.path.join(self.root, "a"), 1), [])

    def test_the_tile_s_key_names_the_model(self):
        cache = os.path.join(self.root, "a")
        key = lambda tx: bld.models_key(self.f, roads.tile_bbox(tx, 0), cache)
        self.assertEqual(key(1), (), "nothing found yet: the key as before")
        self.solids(cache, 0)
        first = key(1)
        self.assertEqual((first[0], key(4)), ("3dmr", ()))
        la, lo, _ = self.f.enu_to_geodetic(self.AT[0] + 5.0, self.AT[1], 0.0)       # (the model moved)
        with mock.patch("threedmr.model_position", return_value=(float(la), float(lo), True, "osm")):
            self.solids(cache, 0)
        self.assertNotEqual(key(1), first)
        with mock.patch.dict(os.environ, {threedmr.ENABLE_ENV: "off"}):
            self.assertEqual(key(1), ())

    def test_a_tile_is_kept_only_under_the_models_it_was_built_with(self):
        import blockworker
        import revisit
        out = os.path.join(self.root, "a", "s1")
        os.makedirs(out)
        built, kept, hits = [], {}, []

        def build(aid, lat, lon, zoom, tx, ty, *a, **k):
            built.append(len(self.solids(os.path.dirname(out), tx)))
            with open(os.path.join(out, f"roads_1_{tx}_0.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            return f"/temp/x/roads_1_{tx}_0.json", 0, []

        def visit():
            blockworker._roads_tile_cached(1, LAT, LON, 15, 1, 0, out, "/temp/x", True, 0.05, True, False, True,
                                           None, False, 0.0, None, "XX", None)
        moved = self.f.enu_to_geodetic(self.AT[0] + 5.0, self.AT[1], 0.0)
        old = blockworker._s
        blockworker._s = SimpleNamespace(md=SimpleNamespace(cache_dir=self.root), cache_dir=self.root)
        self.addCleanup(setattr, blockworker, "_s", old)
        with mock.patch.object(blockworker, "_roads_tile", build), mock.patch.object(revisit, "ON", True), \
                mock.patch.object(blockworker, "_md_versions", lambda *a: None), \
                mock.patch.object(blockworker, "_nyc_key", lambda *a: None), \
                mock.patch.object(blockworker, "_tile_seat", lambda *a: None), \
                mock.patch.object(revisit, "load", side_effect=lambda c, kind, k: hits.append(k in kept) or kept.get(k)), \
                mock.patch.object(revisit, "store", side_effect=lambda c, kind, k, b, e, **kw: kept.update({k: (b, e)})):
            visit()
            self.assertEqual((built, len(kept)), ([1], 0), "it found the model itself: not kept under the key without")
            visit()
            visit()
            self.assertEqual((built, len(kept), hits), ([1, 1], 1, [False, False, True]))
            with mock.patch("threedmr.model_position", return_value=(float(moved[0]), float(moved[1]), True, "osm")):
                self.solids(os.path.dirname(out), 0)        # (the tile next door found it elsewhere)
                visit()
            self.assertEqual((len(built), hits[-1]), (3, False), "the old tile is not served for the moved model")


if __name__ == "__main__":
    unittest.main()
