"""A 3dmr.eu model on its own building (threedmr.osm_yaw with the mesh, building relations' outlines) and the ordinary
building it stands for left out of whichever tile owns it (buildings.leave_out_under, models_key). Synthetic shapes: a
five-sided building mapped as a relation with a kiosk in its courtyard, as seen in a player's video, and rectangles."""

import contextlib
import http.client
import json
import math
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import buildings as bld  # noqa: E402
import geodesy  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import threedmr  # noqa: E402
import xproc  # noqa: E402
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
    """The first visit after an update to YAW_FORMAT 2, with OpenStreetMap out of reach."""

    def yaw(self, d, **fetch):
        pos, tris = slab(YawTest.PENTAGON)
        with mock.patch.object(threedmr, "_osm_down_until", 0.0), mock.patch("threedmr._urllib_fetch", **fetch):
            return threedmr.osm_yaw(LAT, LON, MODEL, pos[pos[:, 2] <= 2.0][:, :2], d, mesh=(pos[:, :2], tris))

    def test_the_outline_an_older_version_kept_still_turns_the_model(self):
        ring = turned(YawTest.PENTAGON, 30.0)
        osm = Osm()
        osm.way(ring, building="yes")
        with tempfile.TemporaryDirectory() as d:
            right = self.yaw(d, return_value=osm.xml())
        self.assertGreater(abs(right), 1.0)
        for fetch in ({"side_effect": OSError("no network")}, {"return_value": b"<osm><way"}):
            with tempfile.TemporaryDirectory() as d:
                self.assertEqual(self.yaw(d, **fetch), 0.0)
            with tempfile.TemporaryDirectory() as d:
                os.makedirs(os.path.join(d, "threedmr_cache"))
                with open(os.path.join(d, "threedmr_cache", f"yaw_{LAT}_{LON}.json"), "w") as f:
                    json.dump({"ring": ring.tolist(), "tagged": False, "yaw": 0.0}, f)
                self.assertAlmostEqual(self.yaw(d, **fetch), right, places=3)

    def test_an_answer_of_today_wins_over_the_old_file(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "threedmr_cache"))
            with open(os.path.join(d, "threedmr_cache", f"yaw_{LAT}_{LON}.json"), "w") as f:
                json.dump({"ring": turned(YawTest.PENTAGON, 30.0).tolist(), "tagged": False, "yaw": 0.0}, f)
            self.assertEqual(self.yaw(d, return_value=Osm().xml()), 0.0)


class FailedLookupTest(unittest.TestCase):
    """A lookup of a model's outline that fails is no answer: nothing of it is kept, and one server run goes by one
    stand-in in every tile and process."""
    RING = turned(YawTest.PENTAGON, 30.0)

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = d.name
        osm = Osm()
        osm.way(self.RING, building="yes")
        self.up, self.down = {"return_value": osm.xml()}, {"side_effect": OSError("no network")}
        p = mock.patch.object(threedmr, "_osm_down_until", 0.0)
        p.start()
        self.addCleanup(p.stop)

    @contextlib.contextmanager
    def process(self, run, **fetch):
        """A process of server run `run`: nothing remembered but what is on disk."""
        with mock.patch.dict(os.environ, {xproc.RUN_ENV: run}), mock.patch.object(threedmr, "_run_dirs", {}), \
                mock.patch.object(threedmr, "_standin_answers", {}), \
                mock.patch.object(threedmr, "_standin_shapes", {}), \
                mock.patch("threedmr._urllib_fetch", **fetch) as asked, revisit.scope() as build:
            yield asked, build

    def yaw(self):
        pos, tris = slab(YawTest.PENTAGON)
        return threedmr.osm_yaw(LAT, LON, MODEL, pos[pos[:, 2] <= 2.0][:, :2], self.d, mesh=(pos[:, :2], tris))

    def kept(self):
        return sorted(n for n in os.listdir(os.path.join(self.d, "threedmr_cache")) if n.endswith(".json"))

    def test_nothing_is_kept_and_the_next_run_asks_again(self):
        with self.process("a", **self.down) as (_asked, build):
            self.assertEqual(self.yaw(), 0.0)
            self.assertFalse(build.complete, "the tile is built again next visit")
        self.assertEqual(self.kept(), [])
        with self.process("b", **self.up) as (_asked, build):
            self.assertGreater(abs(self.yaw()), 1.0)
            self.assertTrue(build.complete)
        self.assertEqual(self.kept(), [os.path.basename(threedmr._ring_cache_path(self.d, LAT, LON, MODEL)[1])])

    def test_one_run_goes_by_one_answer(self):
        with self.process("a", **self.down):
            self.assertEqual(self.yaw(), 0.0)
        for run in ("a", "a-late"):             # (OpenStreetMap is back: another process, the late pool)
            with self.process(run, **self.up) as (asked, build):
                self.assertEqual(self.yaw(), 0.0)
                asked.assert_not_called()
                self.assertFalse(build.complete)

    def test_an_answer_of_the_run_outlives_a_failure(self):
        with self.process("a", **self.up):
            right = self.yaw()
        os.remove(threedmr._ring_cache_path(self.d, LAT, LON, MODEL)[1])
        with self.process("a", **self.down) as (_asked, build):
            self.assertEqual(self.yaw(), right)
            self.assertTrue(build.complete)

    def test_a_turn_kept_without_its_outline_is_still_read(self):
        os.makedirs(os.path.join(self.d, "threedmr_cache"))
        with open(threedmr._path_before(self.d, LAT, LON), "w") as f:
            json.dump({"yaw": 12.5}, f)
        with self.process("a", **self.down):
            self.assertEqual(self.yaw(), 12.5)

    def test_a_reply_cut_short_is_a_failure(self):
        with self.process("a", side_effect=http.client.IncompleteRead(b"<osm", 64)) as (_asked, build):
            self.assertEqual(self.yaw(), 0.0)
            self.assertFalse(build.complete)
        self.assertEqual(self.kept(), [])

    def footprints(self, bridge, tx=0):
        """bridge_footprints of tile (tx, 0) with the model on the frame's origin: (its fps, its solids)."""
        frame = geodesy.EnuFrame(LAT, LON)
        pos, tris = slab(YawTest.PENTAGON)
        mesh = (pos, np.zeros((len(pos), 2)), tris, None, [], np.zeros(len(tris), np.int64))
        solids = []
        shape = {"ax": 0, "u0": -20.0, "du": 2.0, "cols": [[-5.0, 5.0]] * 21}
        with mock.patch("threedmr.region_ids", return_value=[MODEL]), \
                mock.patch("threedmr.model_position", return_value=(LAT, LON, True, "osm")), \
                mock.patch("threedmr.fetch_model", return_value=b"glb"), \
                mock.patch("threedmr.gltf_mesh", return_value=mesh), \
                mock.patch.object(bld, "_is_bridge", return_value=bridge), \
                mock.patch("threedmr.bridge_deck_surface", return_value={}), \
                mock.patch("threedmr.bridge_footprint_of", return_value=shape):
            return bld.bridge_footprints(frame, tx, 0, self.d, solids=solids), solids

    def test_no_plan_and_no_deck_are_kept_of_a_stand_in(self):
        for bridge in (False, True):
            with self.subTest(bridge=bridge):
                with self.process("a%d" % bridge, **self.down) as (_asked, build):
                    first = self.footprints(bridge)
                    self.assertEqual((len(first[0]), len(first[1])), (1, 0) if bridge else (0, 1))
                    self.assertEqual(self.footprints(bridge), first)
                    self.assertFalse(build.complete)
                self.assertEqual(self.kept(), [])
                with self.process("a%d" % bridge, **self.up) as (_asked, build):    # (the tile next door, later)
                    self.assertEqual(self.footprints(bridge), first)
                    self.assertFalse(build.complete)
                self.assertEqual(self.kept(), [])

    def test_a_deck_kept_from_a_turn_that_is_gone_is_not_taken_without_asking(self):
        with self.process("a", **self.up):
            self.footprints(True)
        name = os.path.basename(threedmr._ring_cache_path(self.d, LAT, LON, MODEL)[1])
        self.assertIn(name, self.kept())
        os.remove(os.path.join(self.d, "threedmr_cache", name))
        with self.process("b", **self.down) as (_asked, build):
            self.footprints(True)
            self.assertFalse(build.complete)
        with self.process("c", **self.up) as (_asked, build):
            self.footprints(True)
            self.assertTrue(build.complete)
        self.assertIn(name, self.kept())

    def test_only_tiles_the_model_can_reach_are_not_kept(self):
        for bridge, tx, whole in ((False, 0, False), (False, 5, True), (True, 5, False)):
            with self.subTest(bridge=bridge, tx=tx), self.process(f"r{bridge}{tx}", **self.down) as (_asked, build):
                self.footprints(bridge, tx)
                self.assertEqual(build.complete, whole)

    def outlines(self, n=5):
        for mid in range(1, n + 1):
            threedmr._osm_ring_cached(LAT, LON, mid, self.d)

    def test_a_dead_openstreetmap_is_asked_once_a_run(self):
        for i, err in enumerate((TimeoutError("timed out"), urllib.error.URLError("no route"),
                                 urllib.error.HTTPError(threedmr.OSM_MAP_URL, 503, "down", {}, None))):
            with self.subTest(err=err):
                with self.process(f"a{i}", side_effect=err) as (asked, _build):
                    self.outlines()
                    self.assertEqual(asked.call_count, 1)
                for run in (f"a{i}", f"a{i}-late"):     # (another process, and the late pool: models of their own)
                    with self.process(run, side_effect=err) as (asked, _build):
                        self.outlines(9)
                        asked.assert_not_called()

    def test_the_back_off_ends(self):
        with self.process("a", **self.down):
            self.outlines(1)
        now = time.time()
        with self.process("a", **self.up) as (asked, _build), \
                mock.patch("threedmr.time.time", return_value=now + threedmr.OSM_RETRY_S + 60.0):
            self.outlines(2)
            self.assertEqual(asked.call_count, 1, "model 1 has its stand-in, 2 is asked for")

    def test_a_bad_reply_for_one_box_holds_no_other_back(self):
        with self.process("a", side_effect=http.client.IncompleteRead(b"<osm", 64)) as (asked, _build):
            self.outlines(3)
            self.assertEqual(asked.call_count, 3)

    def test_a_live_build_never_asks_where_the_server_asks_ahead(self):
        with self.process("a", **self.up) as (asked, build):
            threedmr.Ahead(self.d)
            self.assertEqual(self.yaw(), 0.0)
            asked.assert_not_called()
            self.assertFalse(build.complete)
        with self.process("b", **self.up) as (_asked, build):
            threedmr.Ahead(self.d)
            with threedmr.waits():
                self.assertGreater(abs(self.yaw()), 1.0)
            self.assertTrue(build.complete)

    def test_a_small_step_back_of_the_clock_ends_no_back_off(self):
        now = time.time()
        with self.process("a", **self.down) as (asked, _build):
            with mock.patch("threedmr.time.time", return_value=now):
                self.outlines(1)
            for back, held in ((0.5, True), (threedmr.OSM_CLOCK_BACK_S - 1.0, True), (600.0, False)):
                with self.subTest(back=back), mock.patch("threedmr.time.time", return_value=now - back):
                    self.assertEqual(threedmr._osm_held(self.d), held)
            with mock.patch("threedmr.time.time", return_value=now - 0.5):
                self.outlines(4)
            self.assertEqual(asked.call_count, 1)

    def looked(self, ahead, lat=LAT, lon=LON):
        """Ahead.look, and its thread waited for."""
        ahead.look(lat, lon)
        for t in threading.enumerate():
            if t.name == "3dmr-ahead":
                t.join(30)
                self.assertFalse(t.is_alive())

    def test_a_look_that_ended_early_is_repeated_where_the_player_stays(self):
        clock, down = [1000.0], [True]

        def fetch(url, _timeout):
            if down[0]:
                raise OSError("no network")
            if "/search/" in url:
                return json.dumps([MODEL] if url.endswith("/1") else []).encode()
            if "/info/" in url:
                return json.dumps({"id": MODEL, "lat": LAT, "lon": LON}).encode()
            return self.up["return_value"]
        with mock.patch.object(threedmr, "_region_backoff", {}), \
                self.process("a", side_effect=fetch) as (asked, _build):
            a = threedmr.Ahead(self.d)
            a.clock = lambda: clock[0]
            self.looked(a)
            self.assertEqual(asked.call_count, 1, "the search")
            for s in (0.0, 2.0, threedmr.AHEAD_RETRY_S - 3.0):      # (the pause)
                clock[0] += s
                self.looked(a)
            self.assertEqual(asked.call_count, 1)
            clock[0] += 1.0
            self.looked(a)
            self.assertEqual(asked.call_count, 2, "after the pause")
            clock[0] += threedmr.AHEAD_RETRY_S
            self.looked(a)
            self.assertEqual(asked.call_count, 2, "the pause doubles")
            down[0] = False
            clock[0] += threedmr.AHEAD_RETRY_S
            self.looked(a)
            path = threedmr._ring_cache_path(self.d, LAT, LON, MODEL)[1]
            self.assertIn("ring", threedmr._read_ring(path))
            n = asked.call_count
            clock[0] += 1e6
            self.looked(a)
            self.assertEqual(asked.call_count, n, "a whole look is not repeated")

    def test_what_ends_a_look_early(self):
        info = {"id": MODEL, "lat": LAT, "lon": LON}
        for run, fetch, record, whole in (("a", self.up, {"return_value": info}, True),
                                          ("b", self.down, {"return_value": info}, False),
                                          ("c", self.up, {"side_effect": OSError("no network")}, False)):
            with self.subTest(run=run), tempfile.TemporaryDirectory() as d, self.process(run, **fetch), \
                    mock.patch("threedmr.region_ids", return_value=[MODEL]), \
                    mock.patch("threedmr.model_info", **record):
                a = threedmr.Ahead(d)
                self.assertEqual(a.ask(LAT, LON), whole)
                self.assertEqual(a.ask(LAT, LON), whole, "(b: held back)")

    def test_looks_never_run_beside_each_other(self):
        began, go, clock = threading.Event(), threading.Event(), [0.0]
        with self.process("a", **self.down):
            a = threedmr.Ahead(self.d)
            a.clock = lambda: clock[0]
            asks = []

            def ask(lat, _lon):
                asks.append(lat)
                began.set()
                go.wait(30)
                return False
            a.ask = ask
            a.look(LAT, LON)
            self.assertTrue(began.wait(30))
            clock[0] += 1e6
            a.look(LAT, LON)                # (still at it)
            self.assertEqual(sum(t.name == "3dmr-ahead" for t in threading.enumerate()), 1)
            go.set()
            self.looked(a)
            self.assertEqual(len(asks), 1)
            self.looked(a, LAT + 1.0)       # (a new place: no pause)
            self.assertEqual(asks, [LAT, LAT + 1.0])
            self.assertEqual(a.pause, 2 * threedmr.AHEAD_RETRY_S, "the new place's own")

    def ahead(self):
        """The server's look round the model."""
        with mock.patch("threedmr.region_ids", return_value=[MODEL]), \
                mock.patch("threedmr.model_info", return_value={"id": MODEL, "lat": LAT, "lon": LON}):
            threedmr.Ahead(self.d).ask(LAT, LON)

    def test_what_was_asked_ahead_is_there_for_the_tiles(self):
        with self.process("a", **self.up) as (asked, _build):
            self.ahead()
            self.assertEqual(asked.call_count, 1)
        with self.process("a", **self.down) as (asked, build):
            self.assertGreater(abs(self.yaw()), 1.0)
            asked.assert_not_called()
            self.assertTrue(build.complete)

    def test_an_answer_that_comes_late_is_the_next_runs(self):
        with self.process("a", **self.up):
            threedmr.Ahead(self.d)
            self.assertEqual(self.yaw(), 0.0)
            self.ahead()
        with self.process("a", **self.up) as (_asked, build):       # (the tile next door: turned as the first)
            self.assertEqual(self.yaw(), 0.0)
            self.assertFalse(build.complete)
        with self.process("b", **self.down) as (_asked, build):
            self.assertGreater(abs(self.yaw()), 1.0)
            self.assertTrue(build.complete)

    def prefetch(self):
        """A picked place's look at its region's models (prefetch_near), in a server that asks ahead."""
        threedmr.Ahead(self.d)
        with mock.patch("threedmr.region_ids", return_value=[MODEL]), \
                mock.patch("threedmr.model_info", return_value={"id": MODEL, "lat": LAT, "lon": LON}):
            self.assertEqual(threedmr.prefetch_near(LAT, LON, self.d), 1)

    def test_a_picked_places_look_asks_too_and_decides_no_stand_in(self):
        with self.process("a", **self.down) as (asked, _build):
            self.prefetch()
            self.assertEqual(asked.call_count, 1)
        now = time.time()
        with self.process("a", **self.up) as (asked, _build), \
                mock.patch("threedmr.time.time", return_value=now + threedmr.OSM_RETRY_S + 60.0):
            self.prefetch()                                         # (back again, no tile built meanwhile)
            self.assertEqual(asked.call_count, 1)
        with self.process("a", **self.down) as (asked, build):
            self.assertGreater(abs(self.yaw()), 1.0)
            asked.assert_not_called()
            self.assertTrue(build.complete)

    def test_lookups_that_wait_for_a_dead_openstreetmap_do_not_ask_it_again(self):
        def slow(_url, _timeout):
            time.sleep(0.3)
            raise OSError("no network")
        with self.process("a", side_effect=slow) as (asked, _build):
            ts = [threading.Thread(target=threedmr._osm_ring_cached, args=(LAT, LON, MODEL, self.d)) for _ in range(4)]
            [t.start() for t in ts]
            [t.join(30) for t in ts]
            self.assertEqual(asked.call_count, 1)
        self.assertEqual(self.kept(), [])

    def test_a_model_out_of_reach_is_not_looked_up(self):
        info = {"id": MODEL, "lat": LAT, "lon": LON}
        with self.process("a", **self.up) as (asked, build), mock.patch("threedmr.model_info", return_value=info):
            self.assertEqual(threedmr.model_position(MODEL, self.d, near=lambda _la, _lo, _slack: False)[:2], (LAT, LON))
            asked.assert_not_called()
            threedmr.model_position(MODEL, self.d, near=lambda _la, _lo, slack: slack > 0.0)
            self.assertEqual(asked.call_count, 1)
            self.assertTrue(build.complete)

    def test_a_run_longer_than_a_day_keeps_its_folder(self):
        root = os.path.join(self.d, "runs")
        for run, late, name in (("a", True, "a"), ("a-late", True, "a-late"), ("a", True, "a"), ("a-late", False, "a"),
                                ("b", True, "b")):
            with mock.patch.dict(os.environ, {xproc.RUN_ENV: run}):
                self.assertEqual(xproc.run_dir(root, late=late), os.path.join(root, name))
            old = time.time() - 2 * xproc.RUN_KEEP_S
            left = sorted(os.listdir(root))
            if run == "b":
                self.assertEqual(left, ["b"])
            elif len(left) == 2:
                self.assertEqual(left, ["a", "a-late"])
            for n in left:
                os.utime(os.path.join(root, n), (old, old))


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

    def test_a_build_s_own_finds_give_the_key(self):
        for bridge in (False, True):
            cache = os.path.join(self.root, "b" if bridge else "a")
            fp = {"bridge": True, "ax": 0, "u0": -20.0, "du": 2.0, "cols": [[-4.0, 4.0]] * 21}
            with mock.patch("threedmr.bridge_footprint", return_value=fp if bridge else {"bridge": False}):
                found, solids = [], []
                bld.bridge_footprints(self.f, 0, 0, cache, solids=solids, reaching=found)
            key = bld.models_key(self.f, roads.tile_bbox(0, 0), cache)
            self.assertEqual(key[0], "3dmr")
            self.assertEqual(bld.models_digest(found), key)
            self.assertEqual(len(solids), 0 if bridge else 1, "a bridge hides no buildings")
        self.assertEqual(bld.models_digest([]), ())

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
