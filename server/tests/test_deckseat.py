"""Deck plans use the requested box's complete inputs in the calling worker."""
import concurrent.futures
from pathlib import Path
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blockcache
import deckseat
import fast
import geotiles
import heightmap
import roadsys
import revisit


class Plane:
    lat0 = lon0 = 0.

    def enu_to_geodetic(self, x, y, z):
        return y, x, z

    def geodetic_to_enu(self, lat, lon, h):
        return lon, lat, h


class DeckSeatTest(unittest.TestCase):
    def setUp(self):
        self.tiles_of_box = deckseat.tiles_of_box
        self.frame = Plane()
        self.box = (-4., -7., 6., 7.)
        self.ends = fast._ef.RoadsysEnds([(np.array([[.3, .2], [60., .2]]), 4.)],
                                         [(np.array([[-40., .2], [.3, .2]]), 4.)], [], 1.)
        for m in (patch.object(roadsys, 'ends_for_box', return_value=self.ends),
                  patch.object(deckseat, 'tiles_of_box', return_value=[(1, 2)]),
                  patch.object(geotiles, 'geobox', return_value=SimpleNamespace(frame=self.frame))):
            m.start()
            self.addCleanup(m.stop)

    def build(self, delay=0., top=10.12, chain="profile", ground=10., status="ok", offline_box=None):
        owner = threading.get_ident()
        def tops(gx, gy, frame, end_box, features):
            self.assertEqual(threading.get_ident(), owner)
            self.assertEqual((gx, gy), (1, 2))
            if end_box == offline_box:
                raise OSError("deck tops offline")
            time.sleep(delay)
            if status != "ok":
                return status, chain
            return ("ok", [[.3, -4.45, top], [40., -4.45, top], [40., 4.45, top], [.3, 4.45, top]],
                    [[0, 1, 2], [0, 2, 3]], chain)

        def inputs(box):
            def pre(la, lo):
                return np.full(la.shape, ground)
            def cut(la, lo, before):
                return before - np.asarray(self.ends.drops(np.ascontiguousarray(lo.ravel()),
                                                                np.ascontiguousarray(la.ravel()))).reshape(la.shape)
            return pre, cut
        return deckseat.Seat(self.frame, None, inputs, 1/256, tops, self.box)

    def test_pool_size_and_delayed_tops_do_not_change_bytes(self):
        def run(delay):
            seat = self.build(delay)
            self.assertTrue(seat.raises(self.box))
            grid = seat.apply_grid(np.zeros((24, 24)), -12, -12, self.box)
            return seat.key, grid.tobytes(), np.asarray(seat.tops(self.box)).tobytes()
        expected = run(0.)
        for size in (1, 2, 8):
            with self.subTest(size=size), concurrent.futures.ThreadPoolExecutor(size) as pool:
                self.assertEqual(list(pool.map(run, [.008, 0., .002])), [expected] * 3)

    def test_a_kept_seat_is_the_seat_itself(self):
        """snapshot() / again(): the rebuild of a block for its paint takes its last seat, to the bit and in order, from
        plain data that crosses processes; none of a short seat, none for another box or quantum."""
        import pickle
        seat = self.build()
        kept = pickle.loads(pickle.dumps(seat.snapshot()))
        with patch.object(roadsys, "ends_for_box", side_effect=AssertionError("solved again")):
            again = deckseat.Seat.again(self.frame, None, 1/256, self.box, kept)
        self.assertEqual(again.key, seat.key)
        self.assertTrue(again.cacheable)
        self.assertEqual(list(again.raises(self.box).items()), list(seat.raises(self.box).items()))
        self.assertEqual([t[:2] for t in again.tops(self.box)], [t[:2] for t in seat.tops(self.box)])
        self.assertEqual(np.asarray(again.tops(self.box)).tobytes(), np.asarray(seat.tops(self.box)).tobytes())     # (NaNs)
        grid = np.linspace(-1., 1., 24 * 24).reshape(24, 24)
        self.assertEqual(again.apply_grid(grid.copy(), -12, -12, self.box).tobytes(),
                         seat.apply_grid(grid.copy(), -12, -12, self.box).tobytes())
        e, n = np.meshgrid(np.linspace(-6., 6., 41), np.linspace(-9., 9., 41))
        self.assertEqual(again.raise_at(e, n).tobytes(), seat.raise_at(e, n).tobytes())
        self.assertIsNone(deckseat.Seat.again(self.frame, None, 1/128, self.box, kept))
        self.assertIsNone(deckseat.Seat.again(self.frame, None, 1/256, (-4., -7., 6., 8.), kept))
        self.assertIsNone(self.build(status="short").snapshot())
        empty = deckseat.Seat.again(self.frame, None, 1/256, self.box, dict(
            kept, raises=(np.zeros((0, 2), np.int64), np.zeros(0)), tops=(np.zeros((0, 2), np.int64), np.zeros(0))))
        self.assertEqual((empty.raises(self.box), empty.tops(self.box), empty._raise_extent), ({}, [], None))

    def test_only_intersecting_ends_request_tops(self):
        with patch.object(deckseat, 'tiles_of_box', side_effect=AssertionError("unrelated tops")):
            self.box = (800., 30., 900., 40.)
            self.assertFalse(self.build().raises(self.box))

    def test_missing_tops_can_be_retried(self):
        with revisit.scope() as reads:
            seat = self.build(status="short")
        self.assertFalse(reads.complete)
        self.assertIsNone(seat.key)
        self.assertFalse(seat.raises(self.box))
        self.assertTrue(self.build().raises(self.box))

    def test_missing_discovery_and_end_inputs(self):
        def missing(*args):
            revisit.fault()
            return None

        for discovery_missing in (True, False):
            def ends(*args):
                return missing() if discovery_missing or len(args) == 4 else self.ends

            with self.subTest(discovery_missing=discovery_missing), patch.object(roadsys, "ends_for_box", ends), \
                    revisit.scope() as reads:
                seat = self.build()
                self.assertIsNone(seat.key)
                self.assertFalse(seat.tops(self.box))
                self.assertFalse(reads.complete)

    def test_end_budgets_skip_all_partial_faces_and_keep_the_result(self):
        for limit, cap, tile_count in (("MAX_GRID_NODES", 1, 1), ("MAX_SOUP_VERTICES", 3, 1),
                                       ("MAX_SOUP_TRIANGLES", 1, 1), ("MAX_SOUP_VERTICES", 7, 2),
                                       ("MAX_SOUP_TRIANGLES", 3, 2)):
            with self.subTest(limit=limit, tiles=tile_count), patch.object(deckseat, limit, cap), \
                    patch.object(deckseat, "tiles_of_box", return_value=[(1, 2)] * tile_count), \
                    patch.object(fast._ef, "roadsys_seat_plan") as plan, revisit.scope() as reads:
                seat = self.build()
                self.assertFalse(seat.raises(self.box))
                self.assertFalse(seat.tops(self.box))
                self.assertIsNotNone(seat.key)
                self.assertTrue(reads.complete)
                plan.assert_not_called()

    def test_geotile_budget_skips_the_end(self):
        # The plane fixture maps metres to degrees, so this small lattice spans
        # thousands of drawing tiles under the real geotile enumerator.
        with patch.object(deckseat, "tiles_of_box", self.tiles_of_box), \
                patch.object(fast._ef, "roadsys_seat_plan") as plan, revisit.scope() as reads:
            seat = self.build()
            self.assertFalse(seat.tops(self.box))
            self.assertIsNotNone(seat.key)
            self.assertTrue(reads.complete)
            plan.assert_not_called()

    def test_short_end_keeps_an_independent_complete_end(self):
        first = (-8., -8., 8., 8.)
        second = (-7., -7., 7., 7.)
        with patch.object(deckseat.Seat, "_end_boxes", return_value=[first, second]):
            seat = self.build(offline_box=first)
        self.assertTrue(seat.raises(self.box))
        self.assertIsNone(seat.key)

    def test_key_covers_profiles_tops_ground_and_format(self):
        keys = [self.build().key, self.build(chain="changed").key, self.build(top=10.15).key,
                self.build(ground=10.02).key]
        with patch.object(deckseat, 'FORMAT', deckseat.FORMAT + 1):
            keys.append(self.build().key)
        self.assertEqual(len(set(keys)), len(keys))

    def test_block_and_skin_keys_use_the_snapshot(self):
        import blockworker
        import geodesy
        import revisit
        frame = geodesy.EnuFrame(0., 0.)

        def keys(seat):
            b = blockcache.Build("", frame, 12, 0., 0., heightmap.CHUNK * 2, 1 / 256, (), None, None, None, seat)
            try:
                skin = blockworker._skin_key("fixture", 0., 0., 12, False, 0., 1 / 256, seat=seat)
                return b.block_key, skin, b.chunk_keys
            finally:
                revisit.end(b.scope)

        base = keys(self.build())
        for other in (self.build(top=10.15), self.build(chain="other")):
            block, skin, chunks = keys(other)
            self.assertNotEqual(base[0], block)
            self.assertNotEqual(base[1], skin)
            self.assertEqual(base[2], chunks)  # Chunks store the unseated lattice.

    def test_chunk_cache_restores_cold_grid_without_mutating_chunks(self):
        seat = self.build()
        b = blockcache.Build.__new__(blockcache.Build)
        b.dir, b.cx, b.cy, b.size, b.seat = "", 0., 0., 32, seat
        base = np.full((32, 32), 10.)
        start = heightmap.lattice_index(0., 32)
        cold = seat.apply_grid(base.copy(), start, start, self.box)
        with patch.object(fast._ef, 'blockstore_get_block', return_value=(None, None, b'{}')), \
                patch.object(heightmap, 'chunk_grid', return_value=base):
            hot = b._read("fixture", None, None, False)[3]
        self.assertFalse(np.array_equal(base, cold))
        self.assertEqual(hot.tobytes(), cold.tobytes())
        self.assertTrue((base == 10.).all())


class ContentTest(unittest.TestCase):
    def setUp(self):
        from tests.test_roads import FRAME
        self.bands = deckseat.ContentBands(FRAME, None)
        self.bands.nearby = True
        self.bands.window = lambda xy, pad: (FRAME, [(-2., -2., 2., 2.)])

    def test_a_run_loses_only_its_modules_in_the_band(self):
        xy = np.c_[np.arange(-60., 60., 3.), np.zeros(40)]
        hit = self.bands.modules(xy, 1.5)
        self.assertEqual(xy[hit, 0].tolist(), [-3., 0., 3.])
        self.assertFalse(self.bands.modules(xy + [0., 40.], 1.5).any())
        self.assertEqual(self.bands.modules(np.zeros((0, 2)), 1.5).tolist(), [])
        self.assertEqual(self.bands.modules([[np.nan, 0.], [50., 0.]], 1.5).tolist(), [True, False])
        order = np.random.default_rng(3).permutation(len(xy))       # (each module on its own, whatever its tile holds)
        self.assertEqual(self.bands.modules(xy[order], 1.5).tolist(), hit[order].tolist())

    def test_a_module_in_the_end_box_but_out_of_the_seat_band_stays(self):
        from tests.test_roads import FRAME
        ends = SimpleNamespace(seat_band=lambda x, y: [abs(a) < 1. and abs(b) < 1. for a, b in zip(x, y)])
        bands = deckseat.ContentBands(FRAME, None)
        bands.nearby = True
        bands._window_ends = {"w": ends}

        def window(xy, pad):
            bands._last = "w"
            return FRAME, [(-20., -20., 20., 20.)]
        bands.window = window
        self.assertEqual(bands.modules([[-10., 0.], [0., 0.], [1.5, 0.], [10., 0.]], 1.).tolist(),
                         [False, True, True, False])

    def test_full_track_crossing_band_between_vertices(self):
        from tests.test_roads import features
        f = features([[(-180., 0.), (180., 0.)], [(-180., 65.), (180., 65.)], [(-180., 0.), (180., 0.)]],
                     ["tram", "standard_gauge", "primary"], subtypes=["rail", "rail", "road"])
        filtered, = self.bands.rail_cells([f])
        self.assertEqual(filtered.ids.tolist(), ["id001", "id002"])
        self.assertEqual(len(f), 3)

    def test_long_runs_read_only_the_tiles_local_deck_cells(self):
        import tempfile
        import blockworker
        import mapcells
        from tests.test_blockworker import FakeMapData, FakeDem
        from tests.test_roads import features

        # Centre-to-centre fixture runs follow the observed cell displacements. Count
        # distinct roads cells in the pre-fix footprint too, with complete inputs.
        cases = [((2593, 5608), [(2594, 5605)], 24), ((4203, 6088), [(4198, 6083)], 64),
                 ((4826, 6157), [(4832, 6157)], 27), ((4824, 6159), [(4824, 6154), (4830, 6161)], 60)]
        self.addCleanup(roadsys.clear_memory)
        for (x, y), destinations, old_count in cases:
            with self.subTest(home=(x, y)):
                roadsys.clear_memory()
                home = mapcells.CellKey(14, x, y)
                tile = geotiles.geobox(8 * x + 4, 8 * y + 4)
                frame = tile.frame
                local = {home, *home.neighbours()}
                seen, old = set(), set()

                def cell(key):
                    seen.add(key)
                    return [] if key in local else None

                lines = []
                for dst in destinations:
                    lat, lon = mapcells.CellKey(14, *dst).center()
                    xy = np.array([[0., 0.], frame.geodetic_to_enu(lat, lon, 0.)[:2]])
                    footprint = (*xy.min(axis=0), *xy.max(axis=0))
                    for key in mapcells.cells_for_frame_box(frame, footprint, 16., max_cells=128):
                        old.update([key, *key.neighbours()])
                    lines.append([(frame.lon0, frame.lat0), (lon, lat)])
                f = features([[(0., 0.), (1., 1.)]] * len(lines), ["tram"] * len(lines),
                             subtypes=["rail"] * len(lines))
                f.lonlat[:] = np.vstack(lines)
                # Track ordinary demand reads separately. Dev passes those roads
                # straight to the track builder. Both seat versions add band reads.
                baseline = set()
                class MapData(FakeMapData):
                    def cell(self, key, layers=(), kind="demand"):
                        if "roads" in layers and kind == "demand":
                            baseline.add(key)
                        return super().cell(key, layers, kind)

                with tempfile.TemporaryDirectory() as tmp, revisit.scope() as reads:
                    st = SimpleNamespace(md=MapData(f, home), dem=FakeDem(), grading=False, widths=None, airports=None,
                                         surface=None, sea=None, lock=threading.Lock(), cache_dir=tmp)
                    with patch.object(blockworker, "_s", st), patch.object(blockworker, "_roads_cell", cell), \
                            patch.object(roadsys, "CEIL", True):
                        result = blockworker.roads_geo(1, frame.lat0, frame.lon0, 15, tile.gx, tile.gy, 15, tmp,
                                                       "/fixture", False, .05, False, False, False, None, False,
                                                       skin=False)
                    self.assertGreater(result["content"][1], 0)
                self.assertEqual(baseline, {home})
                self.assertEqual((len(baseline | old), len(baseline | seen)), (old_count, 9))
                self.assertTrue(reads.complete)
                self.assertEqual(seen, local)
                self.assertEqual(len(old), old_count)

    def test_remote_end_of_local_geometry_does_not_cull_a_tram(self):
        frame = geotiles.frame(4826, 6157, 14)
        bands = deckseat.ContentBands(frame, lambda k: [])
        bands.nearby = True
        # An over-budget whole feature takes its ordinary geometry from both ends.
        for reverse in (False, True):
            run = [(-120., 0.), (12120., 0.)]
            with patch.object(roadsys, "_ends_from", side_effect=AssertionError("remote end read")):
                self.assertFalse(bands.intersects(run[::-1] if reverse else run, 16.))

    def test_road_geotile_writes_a_long_tram_with_offline_cells(self):
        import tempfile
        from pathlib import Path
        import blockworker
        import mapcells
        from tests.test_blockworker import FakeMapData, FakeDem
        from tests.test_roads import features

        home = mapcells.CellKey(14, 4826, 6157)
        local = {home, *home.neighbours()}
        tile = geotiles.geobox(home.x * 8 + 4, home.y * 8 + 4)
        frame = tile.frame
        tram = features([[(0., 0.), (1., 1.)]], ["tram"], subtypes=["rail"])
        tram.lonlat[:] = [(frame.lon0, frame.lat0), mapcells.CellKey(14, home.x + 6, home.y).center()[::-1]]
        md = FakeMapData(tram, home)
        seen = set()

        def deck_cell(k):
            seen.add(k)
            return [] if k in local and k != missing else None

        roadsys.clear_memory()
        self.addCleanup(roadsys.clear_memory)
        with tempfile.TemporaryDirectory() as tmp:
            st = SimpleNamespace(md=md, dem=FakeDem(), grading=False, widths=None, airports=None, surface=None,
                                 sea=None, lock=threading.Lock(), cache_dir=tmp, anchor=lambda *a: (None, None))
            with patch.object(blockworker, "_s", st), patch.object(blockworker, "_roads_cell", deck_cell), \
                    patch.object(roadsys, "CEIL", True), patch.object(revisit, "ON", True):
                for missing in (home, None):
                    seen.clear()
                    with revisit.scope() as reads, patch.object(revisit, "store", wraps=revisit.store) as store:
                        got = blockworker.roads_geo(1, frame.lat0, frame.lon0, 15, tile.gx, tile.gy, 15, tmp,
                                                    "/fixture", False, .05, False, False, False, None, False)
                    self.assertGreater(got["content"][1], 0)
                    for part in ("content", "skin"):
                        self.assertTrue(Path(tmp, Path(got[part][0]).name).is_file())
                    self.assertLessEqual(seen, local)
                    if missing:
                        self.assertFalse(reads.complete)
                        self.assertFalse({c.args[1] for c in store.call_args_list} & {"roadsg", "rskin"})
                    else:
                        self.assertEqual(seen, local)
                        self.assertIn("rskin", [c.args[1] for c in store.call_args_list])

                # Seat construction precedes the skin cache's own write scope. A
                # stand-in here must still reach the tile caller and veto that write.
                args = (1, frame.lat0, frame.lon0, 15, tile.gx, tile.gy, tmp, "/fixture", False, .05, 1/256,
                        lambda: got["content"])
                read_ends = roadsys.ends_for_box
                def stand_in(*a):
                    revisit.fault(lidar=True)
                    return read_ends(*a)

                with patch.object(roadsys, "ends_for_box", stand_in), revisit.scope() as reads, \
                        patch.object(revisit, "store", wraps=revisit.store) as store:
                    provisional = blockworker._geo_skin(*args, ckey="content")
                    self.assertTrue(Path(tmp, Path(provisional[0]).name).is_file())
                    self.assertGreater(reads.lidar, 0)
                    store.assert_not_called()
                    legacy = blockworker.roads_tile(1, frame.lat0, frame.lon0, 15, 0, 0, tmp, "/fixture",
                                                    False, .05, q=1/256)
                    self.assertTrue(Path(tmp, Path(legacy[0]).name).is_file())
                    self.assertNotIn("roads", [c.args[1] for c in store.call_args_list])
                with patch.object(revisit, "store", wraps=revisit.store) as store:
                    retry = blockworker._geo_skin(*args, ckey="content")
                    self.assertEqual(store.call_args.args[1], "rskin")
                    direct = blockworker._geo_skin(*args, ckey="independent")
                    self.assertEqual(retry, direct)
                    self.assertEqual(store.call_count, 2)
                    self.assertEqual(store.call_args_list[0].args[3], store.call_args_list[1].args[3])

                # A fixed grid budget has no pending input. The second call can
                # serve the skin made with that end omitted directly from disk.
                with patch.object(deckseat.Seat, "_end_boxes", return_value=[(-1000., -1000., 1000., 1000.)]), \
                        patch.object(revisit, "store", wraps=revisit.store) as store, revisit.scope() as reads:
                    budget = blockworker._geo_skin(*args, ckey="budget")
                    with patch.object(blockworker, "_geo_skin_build", side_effect=AssertionError("expected cache hit")):
                        self.assertEqual(blockworker._geo_skin(*args, ckey="budget"), budget)
                    self.assertTrue(reads.complete)
                    self.assertEqual(store.call_count, 1)

    def test_missing_local_band_is_retried_in_the_next_tile_build(self):
        import mapcells
        from tests.test_roads import FRAME
        key = mapcells.cell_of(FRAME.lat0, FRAME.lon0)
        local = {key, *key.neighbours()}
        roadsys.clear_memory()
        self.addCleanup(roadsys.clear_memory)
        for missing in (True, False):
            seen = set()
            def cell(k):
                seen.add(k)
                return None if missing and k == key else []
            with revisit.scope() as reads:
                bands = deckseat.ContentBands(FRAME, cell)
                self.assertFalse(bands.intersects([[0., 0.], [12000., 0.]]))
            self.assertEqual(reads.complete, not missing)
            self.assertEqual(bands.short, missing)
            self.assertIn(key, seen)
            self.assertLessEqual(seen, local)
            self.assertFalse(bands._windows)

    def test_span_follows_remote_support_even_when_endpoints_clear(self):
        import furniture
        import racedig
        near = [furniture.G_POLE, -40., 0., 0., 0., 1., 9., 0.]
        far = [furniture.G_POLE, 0., 0., 0., 0., 1., 9., 0.]
        span = np.array([[-40., 0., 8.], [3., 0., 8.]])
        wires = furniture.with_ends([span], near, far)
        self.assertFalse(self.bands.points(span[:, :2]).any())
        racedig.clear_assemblies([near], wires, self.bands.points)
        self.assertEqual(wires, [])

    def test_sign_filtered_with_both_posts(self):
        import roads
        import townentry
        rows = [[townentry.G_ENTRY, x, 0., 0., 0., 1., 1., 0., "Springfield", "", "FR", 0.] for x in (0., 60.)]
        props, signs = [], []
        roads.kit_town_boards(rows, [], (-100., -100., 100., 100.), signs, props, bands=self.bands)
        mesh, records = signs[0]
        self.assertEqual(len(records), 1)
        self.assertTrue(mesh.t)
        self.assertTrue(props)
        self.assertTrue(all(p[1] > 50 for p in props))

    def test_bus_station_collision_filtered_before_tiling(self):
        import busstationmesh
        st = SimpleNamespace(confident=lambda: True, canopies=[dict(ring=np.array([[-8., -8.], [8., -8.], [0., 8.]]))])
        elev = lambda la, lo: np.zeros_like(la)
        elev.content_bands = self.bands
        with patch.object(busstationmesh, 'walk_field', return_value=(0., 0., np.zeros((2, 2)))), \
                patch.object(busstationmesh, 'zone', side_effect=AssertionError("rejected station")):
            self.assertEqual(busstationmesh.collision(self.bands.frame, (4., 4., 25., 25.), [st], elev, (4., 4., 0.)),
                             (None, []))


class BudgetTest(unittest.TestCase):
    def test_geotile_budget_including_wrapped_columns(self):
        for west, east in ((15., 17.), (179., -179.)):
            with self.subTest(west=west), revisit.scope() as reads:
                self.assertEqual(deckseat.tiles_of_box(Plane(), (west, 0., east, 1.)), [])
                self.assertTrue(reads.complete)

    def test_exact_tile_keeps_the_sheared_deck_when_ground_is_offline(self):
        import json
        import tempfile
        from pathlib import Path
        import blockworker
        import cdae
        import roadmesh
        tile = geotiles.geobox(65536, 64004)
        names = blockworker.geo_names(tile.key)
        blob = cdae.encode(np.array([[0., 0., 1.], [0., 2., 1.], [2., 0., 1.]]), np.array([[0, 1, 2]]),
                           material=roadmesh.DECK_TOP)
        with tempfile.TemporaryDirectory() as out, patch.object(roadsys, "STRUCTURES", True), \
                patch.object(roadsys, "CEIL", True):
            Path(out, names["json"]).write_text(json.dumps({"deck": {"pos": [0., 0., 0.]}}))
            Path(out, names["deck"]).write_bytes(blob)
            def exact():
                result = blockworker._geo_exact(1, tile.frame.lat0, tile.frame.lon0, tile.gx, tile.gy, out, "/fixture",
                                                {"deck": {"pivot": 0.}}, 15, 1/256)
                return Path(out, Path(result["deck"]).name).read_bytes()
            with patch.object(blockworker, "_deck_handover", return_value=None):
                expected = exact()
            with patch.object(blockworker, "_deck_handover", side_effect=OSError("offline")), revisit.scope() as reads:
                self.assertEqual(exact(), expected)
                self.assertFalse(reads.complete)

            with patch.object(blockworker, "_deck_handover", side_effect=ValueError("invalid triangles")):
                self.assertEqual(exact(), expected)
            import pools
            with patch.object(blockworker, "_deck_handover", side_effect=pools.Abandoned), self.assertRaises(pools.Abandoned):
                exact()

    def test_oversized_discovery_box_skips_the_end(self):
        with revisit.scope() as reads:
            ends = roadsys.ends_for_box(Plane(), self.fail, (-5., -5., 5., 5.))
            self.assertIsNone(ends)
            self.assertTrue(reads.complete)

    def test_topology_budget_is_final(self):
        frame = geotiles.frame(65536, 64004)
        box = (-5., -5., 5., 5.)
        with patch.object(roadsys, "MAX_ROUNDS", 0), revisit.scope() as reads:
            result = roadsys.deck_tops(frame, box, SimpleNamespace(cell_fn=lambda key: []), None, box, ["deck"])
        self.assertEqual(result[0], "budget")
        self.assertTrue(reads.complete)

class SeatReadTest(unittest.TestCase):
    @staticmethod
    def worker(md):
        def sample(la, lo, zoom):
            return np.full(np.shape(la), 10.)
        return SimpleNamespace(md=md, surface=None, sea=None, widths=None, airports=None,
                               dem=SimpleNamespace(sample=sample), regional_poles="europe",
                               anchor=lambda *args: (None, heightmap.ChunkCache()))

    def test_antimeridian_block_visits_both_local_columns(self):
        import tempfile
        from pathlib import Path
        import blockworker
        import mapcells

        seen = set()
        def cell(key, **kw):
            seen.add(key)
            return SimpleNamespace(layers={"roads": []})

        state = self.worker(SimpleNamespace(cell=cell))
        with tempfile.TemporaryDirectory() as tmp, patch.object(blockworker, "_s", state), \
                patch.object(roadsys, "CEIL", True), patch.object(roadsys, "STRUCTURES", True), \
                patch.object(roadsys, "_decks_view", return_value=None), \
                patch.object(blockworker, "tunnel_profiles", return_value=SimpleNamespace(parts=lambda *a: [])):
            state.cache_dir = tmp
            for lon in (179.9999, -179.9999):
                seen.clear()
                name = str(lon)
                blockworker._build(1, 7., lon, 14, 1 / 256, 0., 0., heightmap.CHUNK * 2,
                                   tmp, name + ".png", name + ".ter")
                self.assertTrue(Path(tmp, name + ".ter").is_file())
                self.assertEqual({k.x for k in seen}, {0, (1 << mapcells.ZOOM) - 1})
                self.assertLessEqual(len(seen), 4)

    def test_unavailable_neighbour_on_cold_and_cached_block(self):
        import tempfile
        from pathlib import Path
        import blockworker
        import geodesy
        import mapcells
        import roads
        from tests.test_roads import features

        # A short bridge in the eastern half of the first geotile of a road cell.
        # The western neighbour is inside the geotile build window, outside the block.
        tile = geotiles.geobox(65536, 64004)
        lat, lon, _ = tile.frame.enu_to_geodetic(84., 0., 0.)
        frame = geodesy.EnuFrame(lat, lon)
        home = mapcells.cell_of(lat, lon)
        west = mapcells.CellKey(home.z, home.x - 1, home.y)
        self.assertIn(west, roads.cells_of_tile(tile.frame, tile, None, 200))
        line = np.array([[-35., 0.], [0., 0.], [35., 0.], [70., 0.]])
        # Its lane table also holds an unconnected ground road which extends far west.
        other = np.array([[-600., 48.], [100., 48.]])
        distant = line + [-150., -195.]
        geometry = [line, other, distant]
        road = features(geometry, ["primary", "secondary", "primary"],
                        flags=[(0, "is_bridge", 1/3, 2/3), (2, "is_bridge", 1/3, 2/3)])
        coordinates = [frame.enu_to_geodetic(*g.T, 0.) for g in geometry]
        road.lonlat[:] = np.vstack([np.column_stack((lo, la)) for la, lo, _ in coordinates])
        solved = []
        empty = []
        seen = []
        blocked = False
        infos = []

        def cell(key, layers, kind):
            seen.append(key)
            feats = None if blocked and key == west else road if key == home else empty
            return SimpleNamespace(layers={"roads": feats})

        state = self.worker(SimpleNamespace(cell=cell))

        def view(_aid, fr, elev):
            def solve(todo, part_ids=False, **kw):
                out = []
                for pid, feats, i in todo:
                    solved.append(pid[0])
                    la, lo, _ = coordinates[i]
                    x, y, z = fr.geodetic_to_enu(la[1:3], lo[1:3], [10.12, 10.12])
                    out.append((pid if part_ids else pid[0], roads.bridge_specs(feats)[i],
                                np.column_stack((x, y)), z, lon))
                return out
            store = SimpleNamespace(region=(0, 0), frame=fr, parts_todo=solve, lock=threading.Lock())
            cs = SimpleNamespace(cls=roads.BridgeProfiles, stores={store.region: store}, store_at=lambda *a: store,
                                 cell_fn=lambda k: cell(k, ("roads",), "demand").layers["roads"],
                                 elev=lambda la, lo: state.dem.sample(la, lo, 14))
            return roads.ChainView(cs, fr)

        with tempfile.TemporaryDirectory() as tmp, patch.object(blockworker, "_s", state), \
                patch.object(blockworker, "_frame_grader", return_value=None), \
                patch.object(blockworker, "_bridges", view), patch.object(roadsys, "CEIL", True), \
                patch.object(roadsys, "STRUCTURES", True), patch.object(roadsys, "_decks_view", lambda fr, gs: view(None, fr, None)), \
                patch.object(blockworker, "tunnel_profiles", return_value=SimpleNamespace(parts=lambda *a: [])), \
                patch.object(blockworker, "_tunnel_holes", side_effect=lambda a, f, e, k, x, y, idx, info, g: idx):
            def build(cache, out, reset=True, **kw):
                state.cache_dir = str(Path(tmp, cache))
                Path(state.cache_dir).mkdir(exist_ok=True)
                folder = Path(tmp, out)
                folder.mkdir()
                if reset:
                    roadsys.clear_memory()
                seen.clear()
                solved.clear()
                planner = fast._ef.roadsys_seat_plan
                sampled = []
                def plan(*args):
                    nodes, tops = planner(*args)
                    sampled.extend(tops)
                    return nodes, tops
                with patch.object(fast._ef, "roadsys_seat_plan", plan), \
                        patch.object(heightmap, "generate", wraps=heightmap.generate) as generate:
                    infos.append(blockworker._build(1, lat, lon, 14, 1 / 256, 0., 0., heightmap.CHUNK * 2,
                                                    str(folder), "hm.png", "hm.ter", **kw))
                    self.assertEqual(bool(sampled), not infos[-1]["stages"].get("seatKept"),
                                     "the planner sampled actual deck tops, or the last build's seat was taken")
                if blocked:
                    self.assertNotIn(west, seen)
                    self.assertEqual(set(solved), {"id000"})
                return (folder / "hm.png").read_bytes(), (folder / "hm.ter").read_bytes(), generate.call_count

            # Use the ordinary whole-geotile drawing call for the reference terrain.
            draw = roadsys._deck_faces
            def whole_tile(fr, exact, bridges, cells, country, raw, *scope):
                return draw(fr, exact, bridges, [road], country, raw)
            with patch.object(roadsys, "_deck_faces", whole_tile):
                expected = build("reference", "normal")
            self.assertIn("id002", solved)
            blocked = True
            tops = blockworker._seat_tops
            def stand_in(*args):
                got = tops(*args)
                if got[0] != "ok":
                    return got
                revisit.fault(lidar=True)
                return got[0], got[1] + [0., 0., -.055], got[2], got[3]

            chunks = heightmap.ChunkCache()
            state.anchor = lambda *args: (None, chunks)
            with patch.object(blockworker, "_seat_tops", stand_in), revisit.scope() as reads, \
                    patch.object(blockcache._writer, "write") as write:
                provisional = build("candidate", "stand-in")
            self.assertGreater(reads.lidar, 0)
            write.assert_not_called()
            self.assertEqual(provisional[2], 1)
            self.assertNotEqual(provisional[:2], expected[:2])
            self.assertFalse(chunks.chunks)
            layer_ids = patch.object(roadsys, "_layer_id", lambda fn, k, seen: (str(k), 0))    # (these layers name no cell)
            layer_ids.start()
            self.addCleanup(layer_ids.stop)
            cold = build("candidate", "cold", reset=False)
            state.anchor = lambda *args: (None, heightmap.ChunkCache())
            hot = build("candidate", "restored")
            self.assertEqual(cold[2], 1)
            self.assertEqual(hot[2], 0)
            self.assertEqual(cold[:2], expected[:2])
            self.assertEqual(hot[:2], expected[:2])

            # Built again for its paint (no whole-block hit, as with a new pad): the kept seat, the same bytes.
            blocked = False
            first, stood_in = infos[2], infos[1]
            self.assertNotIn("seatKept", stood_in, "a short seat is never taken again")
            with patch.object(blockcache.Build, "hit", return_value=None):
                again = build("candidate", "again", seat_kept=first["seatKept"])
                self.assertEqual(infos[-1]["stages"]["seatKept"], 1.0)
                self.assertEqual(again[:2], expected[:2])
                self.assertEqual(infos[-1]["seatKept"]["guard"], first["seatKept"]["guard"])
                # Anything the ground is made of changed: solved again.
                with patch.object(blockcache, "_versions", return_value="another"):
                    changed = build("candidate", "changed", seat_kept=first["seatKept"])
                self.assertNotIn("seatKept", infos[-1]["stages"])
                self.assertEqual(changed[:2], expected[:2])
                # It changed while the block was built: not handed on.
                real = blockcache.ground_guard
                guards = iter((first["seatKept"]["guard"], b"changed since"))
                with patch.object(blockcache, "ground_guard", lambda *a: next(guards)):
                    build("candidate", "raced", seat_kept=first["seatKept"])
                self.assertNotIn("seatKept", infos[-1])
                self.assertIs(blockcache.ground_guard, real)


class DeckBoundaryTest(unittest.TestCase):
    def setUp(self):
        import mapcells
        self.frame = geotiles.WorldFrame(4.2, 0.)  # the boundary between two map columns
        self.east = mapcells.cell_of(self.frame.lat0, .001)
        self.west = mapcells.cell_of(self.frame.lat0, -.001)
        roadsys.clear_memory()
        self.addCleanup(roadsys.clear_memory)

    def ll(self, line):
        la, lo, _ = self.frame.enu_to_geodetic(*np.asarray(line, np.float64).T, 0.)
        return np.column_stack((lo, la))

    def test_selected_top_uses_the_drawing_ends_chain_and_crossing(self):
        import roads
        import roadshape
        import roadsurf3
        from tests.test_roads import features

        # The end at x=93 leads west onto two other strokes. The first 93 m can skew
        # along the waterway. The last stroke across the cell edge makes it a viaduct.
        main = [(61., 0.), (125., 0.)]
        middle = [(.25, 0.), (60.75, 0.)]
        last = [(-45., 0.), (-.25, 0.)]
        east = features([main, middle], ["primary", "secondary"], ids=["main", "middle"],
                        flags=[(0, "is_bridge", 0., .5), (1, "is_bridge", 0., 1.)])
        east.lonlat[:] = np.vstack([self.ll(main), self.ll(middle)])
        def continuation(line):
            road = features([line], ["secondary"], ids=["last"], flags=[(0, "is_bridge", 0., 1.)])
            road.lonlat[:] = self.ll(line)
            return road
        west = continuation(last)
        cells = {self.east: east, self.west: west}
        seen = []

        def cell(k):
            seen.append(k)
            return cells.get(k, [])

        exact = (80., -12., 112., 12.)
        box = (90., -8., 99., 8.)
        line = np.array([[61., 0.], [93., 0.]])
        bridges = SimpleNamespace(cell_fn=cell, _ground=lambda xy: np.full(len(xy), 10.),
                                  parts=lambda *_a, **_kw: [("main", roads.bridge_specs(east)[0], line,
                                                             np.full(2, 10.2), 0.)])
        crossing = [self.ll([(64., -24.), (88., 24.)])]

        def tops(selected):
            roadsys.clear_memory()
            seen.clear()
            if selected:
                return roadsys.deck_tops(self.frame, exact, bridges, None, box, ["main"])
            # Same clipped-top extraction with the production drawing read and profile selection.
            draw = roadsys._deck_faces
            with patch.object(roadsys, "_deck_faces", lambda f, ex, br, _, co, raw, *sel:
                              draw(f, ex, br, list(cells.values()), co, raw)):
                return roadsys.deck_tops(self.frame, exact, bridges, None, box, ["main"])

        with patch.object(roadsys, "SKEW", True), patch.object(roadsys, "XSEC", False), \
                patch.object(roadsurf3, "ON", False), \
                patch.object(roadshape, "nbi_record", return_value=None), \
                patch.object(roadsys, "_waterways_ll", lambda k: crossing if k == self.east else []):
            read = roadsys._deck_read(self.frame, cell, box, roadsys._style_of(None, 0.), exact, ["main"])
            self.assertEqual(read[2], [self.east])
            self.assertEqual(read[3], {"main"})
            reference = tops(False)
            result = tops(True)
            self.assertEqual((reference[0], result[0]), ("ok", "ok"))
            self.assertGreater(len(result[2]), 0)
            np.testing.assert_array_equal(result[1][result[2]], reference[1][reference[2]])
            self.assertCountEqual(seen, [self.east, self.west])

            # Shorten the remote stroke. Another long chain keeps its square edge but
            # must change the digest. Removing that stroke lets the waterway skew the end.
            cells[self.west] = continuation([(-33., 0.), (-.25, 0.)])
            changed = tops(True)
            np.testing.assert_array_equal(changed[1][changed[2]], result[1][result[2]])
            self.assertNotEqual(changed[-1], result[-1])
            del cells[self.west]
            skew = tops(True)
            self.assertFalse(np.array_equal(skew[1][skew[2]], result[1][result[2]]))
            drawn_skew = tops(False)
            np.testing.assert_array_equal(skew[1][skew[2]], drawn_skew[1][drawn_skew[2]])
            # The drawing call hands the matched skewed ends on (rs_skews: the ground roads' ends cut along them).
            roadsys.clear_memory()
            faces = roadsys._deck_faces(self.frame, exact, bridges, list(cells.values()), None, None)
            self.assertIsNotNone(faces)
            self.assertTrue(faces[0][0]["rs_skews"], "the skewed end reaches the ground roads")
            crossing.clear()
            square = tops(True)
            np.testing.assert_array_equal(square[1][square[2]], result[1][result[2]])
            self.assertNotEqual(square[-1], skew[-1])
            cells[self.west] = None
            self.assertEqual(tops(True)[0], "short")

    def test_full_width_discovery_across_cell_boundary(self):
        import mapcells
        import revisit
        import roads
        import structures
        from tests.test_roads import features

        box = (65., -1., 66., 1.)
        self.assertNotIn(self.west, mapcells.cells_for_frame_box(self.frame, box, 60.))
        line = np.array([[-5., -50.], [-5., 50.]])
        deck = features([line], ["primary"], flags=[(0, "is_bridge", 0., 1.)])
        deck.lonlat[:] = self.ll(line)
        spec = SimpleNamespace(width=30.)
        cells = {self.west: deck}
        seen = set()
        def cell(k):
            seen.add(k)
            return cells.get(k, [])

        # ChainView's centreline query includes NEAR_M beyond the requested profile box.
        def published(feats, reg):
            if any(f is deck for f in feats) and reg[0] - roads.NEAR_M <= line[0, 0]:
                return [(("id000", 0), spec, line, np.full(2, 10.), 0.)]
            return []
        view = SimpleNamespace(parts_published=published, depth_of_part=lambda k: 1.)
        ends = fast._ef.RoadsysEnds([], [], [], 1.)
        with patch.object(roadsys, "ends_for_box", return_value=ends), \
                patch.object(roadsys, "_decks_view", return_value=view), patch.object(roadsys, "XSEC", False), \
                patch.object(roads, "bridge_specs", return_value=[spec]):
            c = roadsys.ceil_of_cell(self.frame, cell, self.east, box)
            self.assertEqual(c.count(), 1)
            self.assertEqual(seen, {self.east, self.west})
            self.assertIs(roadsys.ceil_of_cell(self.frame, cell, self.east, box), c)
            roadsys.clear_memory()
            cells[self.west] = None
            for _ in range(2):
                with revisit.scope() as read:
                    self.assertEqual(roadsys.ceil_of_cell(self.frame, cell, self.east, box).count(), 0)
                self.assertFalse(read.complete)
            cells[self.west] = deck
            with patch.object(roadsys, "CEIL_SHORT_TTL_S", 0.):
                self.assertEqual(roadsys.ceil_of_cell(self.frame, cell, self.east, box).count(), 1)
            spec.width = 2 * structures.HALF_MAX_M
            self.assertGreaterEqual(roadsys.CEIL_DISCOVERY_PAD_M,
                                    roadsys.ceil_reach(cell, [self.west]) + roads.NEAR_M)
            roadsys.clear_memory()
            cells.clear()
            seen.clear()
            self.assertEqual(roadsys.ceil_of_cell(self.frame, cell, self.east, box).count(), 0)
            self.assertEqual(seen, {self.east, self.west})

    def test_old_binary_fails_before_selected_read(self):
        with patch.object(fast._ef, "VERSION", 669), \
                patch.object(fast._ef, "roadsys_reads", side_effect=TypeError("unexpected keyword features")) as read:
            # (669 is under both floors: deck_tops' roadsys_decks one, SURFACE_KERNEL (708 since the road train), is
            # checked first, the roadsys_reads(features=) 670 one after it; either way before any read)
            with self.assertRaisesRegex(fast.NativeMissing, r"roadsys_(decks|reads)\b.* needs .* version (670|%d) "
                                        % roadsys.SURFACE_KERNEL):
                roadsys.deck_tops(self.frame, (0., 0., 1., 1.), SimpleNamespace(cell_fn=lambda k: []),
                                  None, (0., 0., 1., 1.), ["deck"])
            read.assert_not_called()


class WireSeatTest(unittest.TestCase):
    def mapped_span(self, ax, bx, wire_xy, split=False, clear=False):
        import furniture
        import geodesy
        import mappedpoles
        import racedig
        from tests.test_mapped_poles import infrastructure, pole, line

        left = geotiles.geobox(65535, 64004)
        right = geotiles.geobox(65536, 64004)
        frame = geodesy.EnuFrame(left.frame.lat0, 0.)
        f = infrastructure(frame, [pole("a", ax, 0.), pole("b", bx, 0.),
                                   line([[ax, 0.], [bx, 0.]])])
        rows, spans = [], []
        for tile in ([right, left] if split else [None]):
            fr = tile.frame if tile else frame
            box = tile.box if tile else (-150., -100., 150., 100.)
            bands = deckseat.ContentBands(fr, None)
            def ends(origin, cell, key):
                x, y, _ = origin.geodetic_to_enu(frame.lat0, frame.lon0, 0.)
                return SimpleNamespace(boxes=lambda grow: [(x - 2., y - 2., x + 2., y + 2.)])
            def elev(la, lo):
                return np.zeros(np.shape(la))
            elev.content_bands = bands
            xy = np.array(wire_xy, float)
            la, lo, _ = frame.enu_to_geodetic(*xy.T, 0.)
            points = np.column_stack(fr.geodetic_to_enu(la, lo, 9.))
            local, wires = [], []
            with patch.object(deckseat.ContentBands, "nearby", True), patch.object(deckseat.ContentBands, "window",
                    lambda bands, xy, pad: (bands.frame, ends(bands.frame, None, None).boxes(pad))), patch.object(furniture, "wire_lines", return_value=[points]):
                mappedpoles.place(fr, box, [f], elev, local, wires, None, everywhere=True)
                racedig.clear_assemblies(local, wires, bands.points)
            rows.extend(local)
            spans.extend(wires)
        self.assertEqual((len(rows), len(spans)), (2, 1) if clear else (0, 0))

    def test_polyline_crossing_between_outside_supports(self):
        self.mapped_span(-40., 40., [(-40., 10.), (-15., 0.), (15., 0.), (40., 10.)])
        self.mapped_span(-40., 40., [(-40., 0.), (0., 12.), (40., 0.)], clear=True)

    def test_one_support_inside_drops_both(self):
        self.mapped_span(-40., 0., [(-40., 10.), (0., 10.)])

    def test_old_binary_fails_at_wire_cull(self):
        real = fast.require         # (the span's frames ask for a newer module first, geodesy: let through here)
        with patch.object(fast._ef, "VERSION", 669), \
                patch.object(fast, "require", lambda v, what: None if what == "local coordinate frames" else real(v, what)), \
                self.assertRaisesRegex(fast.NativeMissing, "wire_assembly_cull"):
            self.mapped_span(-40., 0., [(-40., 10.), (0., 10.)])

    def test_two_geotiles_decide_before_ownership(self):
        self.mapped_span(-40., 40., [(-40., 0.), (40., 0.)], split=True)
        self.mapped_span(-40., 40., [(-40., 10.), (40., 10.)], split=True, clear=True)

    def test_transmission_span_and_both_towers_across_tiles(self):
        import geodesy
        import powerlines
        from tests.test_mapped_poles import infrastructure, line

        tiles = [geotiles.geobox(x, 64004) for x in (65535, 65536)]
        frame = geodesy.EnuFrame(tiles[0].frame.lat0, 0.)
        f = infrastructure(frame, [line([[-90., 0.], [110., 0.]], "power_line", voltage="110000")])
        md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"infrastructure": f}))

        def placed(fr, md, ll, clear, box):
            return fr.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.)[:2]

        for offset, expected in [(0., (0, 0)), (80., (2, len(powerlines.ARMS)))]:
            la, lo, _ = frame.enu_to_geodetic(0., offset, 0.)

            def ends(fr, cell, key):
                x, y, _ = fr.geodetic_to_enu(la, lo, 0.)
                return SimpleNamespace(boxes=lambda grow: [(x - 12., y - 12., x + 12., y + 12.)])

            rows, wires = [], []
            with patch.object(deckseat.ContentBands, "nearby", True), patch.object(deckseat.ContentBands, "window",
                    lambda bands, xy, pad: (bands.frame, ends(bands.frame, None, None).boxes(pad))), patch.object(powerlines, "_placed", placed), \
                    patch.object(powerlines, "_substations", return_value=[]), patch.object(powerlines, "YARDS_ON", False):
                for tile in reversed(tiles):
                    def elev(la, lo):
                        return np.zeros(np.shape(la))
                    elev.content_bands = deckseat.ContentBands(tile.frame, None)
                    powerlines.tile_lines(tile.frame, tile, None, md, elev, rows, wires)
            self.assertEqual((len(rows), len(wires)), expected)

    def test_inferred_pole_shared_with_a_clear_span(self):
        import furniture
        from tests.test_furniture import road
        from tests.test_roads import FRAME

        spacing = furniture.POLE_SPACING
        end = (furniture._h01("c", "pphase") + 2.) * spacing + 1.
        source = road("c", "tertiary", False, x0=0., x1=end)
        box = (-1., 0., end + 1., 100.)
        plain = furniture.place([source], [], box, wires=[])
        poles = [r for r in plain if r[0] == furniture.G_POLE]
        self.assertEqual(len(poles), 3)
        x = (poles[0][1] + poles[1][1]) / 2.
        la, lo, _ = FRAME.enu_to_geodetic(x, poles[0][2], 0.)

        def ends(fr, cell, key):
            x, y, _ = fr.geodetic_to_enu(la, lo, 0.)
            return SimpleNamespace(boxes=lambda grow: [(x - 1., y - 2., x + 1., y + 2.)])

        wires = []
        with patch.object(deckseat.ContentBands, "nearby", True), patch.object(deckseat.ContentBands, "window",
                    lambda bands, xy, pad: (bands.frame, ends(bands.frame, None, None).boxes(pad))):
            got = furniture.place([source], [], box, wires=wires, bands=deckseat.ContentBands(FRAME, None))
        self.assertEqual([r for r in got if r[0] == furniture.G_POLE], poles[1:])
        self.assertEqual(len(wires), len(furniture.WIRE_ARMS))
        self.assertTrue(all(furniture.wire_ends(w) == tuple(poles[1:]) for w in wires))


class ReviewTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from tests.test_blockworker import FakeMapData, FakeDem
        import blockworker
        import mapcells

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tile = geotiles.geobox(65539, 64004)
        self.frame = self.tile.frame
        self.home = mapcells.cell_of(self.frame.lat0, self.frame.lon0)
        self.state = SimpleNamespace(md=FakeMapData([], self.home), dem=FakeDem(), grading=False, widths=None,
                                     airports=None, surface=None, sea=None, lock=threading.Lock(),
                                     cache_dir=str(self.root / "cache"), anchor=lambda *a: (None, None))
        self.enterContext(patch.object(blockworker, "_s", self.state))
        self.enterContext(patch.object(roadsys, "CEIL", True))
        self.enterContext(patch.object(revisit, "ON", True))
        self.enterContext(patch.object(revisit, "CACHE_DIR", self.state.cache_dir))
        roadsys.clear_memory()
        self.addCleanup(roadsys.clear_memory)

    def layer(self, line, cls="standard_gauge", **kw):
        from tests.test_roads import features
        f = features([line], [cls], subtypes=["rail" if cls in ("standard_gauge", "tram") else "road"], **kw)
        la, lo, _ = self.frame.enu_to_geodetic(*np.asarray(line, float).T, 0.)
        f.lonlat[:] = np.column_stack((lo, la))
        return f

    def tile_build(self, folder="session", **kw):
        import blockworker
        out = self.root / folder
        out.mkdir(exist_ok=True)
        return blockworker.roads_geo(1, self.frame.lat0, self.frame.lon0, 15, self.tile.gx, self.tile.gy, 15,
                                     str(out), "/fixture", False, .05, False, False, False, None, False, **kw)

    def test_equal_count_fallback_never_shares_road_facts(self):
        import roads
        def road(width):
            f = self.layer([(-40., 0.), (40., 0.)], "primary", widths=[(0, width, 0., 1.)])
            f._bnge_cell = (str(self.home), "roads", "{}")
            return f
        fallback, real = road(6.), road(15.)
        fallback._bnge_fallback = 1.
        calls = []
        def cell(k):
            calls.append(k)
            if len(calls) == 1:
                revisit.fault()
                return fallback
            return real

        roads.clear_facts_memory()
        self.addCleanup(roads.clear_facts_memory)
        cc = roadsys._Cells(cell_fn=cell)
        with patch.object(revisit, "store", wraps=revisit.store) as store, revisit.scope() as reads:
            first = cc.table(self.home)
            self.assertFalse(reads.complete)
            self.assertFalse(cc.rows or roads._FACTS_MEM)
            self.assertNotIn("cellfacts", [c.args[1] for c in store.call_args_list])
            self.assertEqual(calls, [self.home])
        retry = cc.table(self.home)
        self.assertNotEqual(first["nums"], retry["nums"])
        roads.clear_facts_memory()
        with patch.object(revisit, "CACHE_DIR", str(self.root / "cold")):
            direct = roadsys._Cells(cell_fn=lambda k: road(15.)).table(self.home)
        self.assertEqual(retry["nums"], direct["nums"])
        self.assertEqual(retry["ids"], direct["ids"])

    def test_live_terrain_retries_seat_only_lidar(self):
        import asyncio
        from collections import OrderedDict
        import blockworker
        import earthd
        server = earthd.Server.__new__(earthd.Server)
        server.hm, server.hm_inflight, server.hm_removing = OrderedDict(), {}, {}
        server.hm_pool, server.block_pools = None, None
        server.roads_rebuild, server.roads_need = set(), {}
        server.evict_heightmaps = lambda **kw: None
        anchor = SimpleNamespace(id=1)
        calls = []
        import roadz
        provider = roadz.RoadZ.__new__(roadz.RoadZ)
        provider.md = SimpleNamespace(cip=None)  # exercise the local file appearing on retry, even with direct CIP enabled
        provider._lock = threading.Lock()
        provider._off = {("gapans", "lidar", str(self.home)): None}
        provider._dropped = {str(self.home)}
        provider.lidar_sources = lambda k: ["lidar"]
        path = self.root / "lidar-fixture"
        provider._path = lambda *a, **kw: str(path)
        provider.lines = lambda *a, **kw: SimpleNamespace(gaps=[])
        def discover(*a):
            result = provider.gap_answers([self.home])
            self.assertEqual(result[self.home], None if len(calls) == 1 else [])
            return None
        def make(*args):
            calls.append(1)
            with revisit.scope():
                info = blockworker._build(1, self.frame.lat0, self.frame.lon0, 15, 1/256, 0, 0,
                                          2 * heightmap.CHUNK, str(self.root), "block.png", "block.ter")
            return dict(info, zoom=15, seconds=0.)
        server.make_heightmap = make
        async def requests():
            first = await server.terrain(anchor, 0, 0)
            self.assertFalse(first["seatComplete"])
            self.assertEqual(server.roads_need[(1, 0, 0)], "seat")
            path.touch()
            # (the mod's request keeps the short block; the retry is a background build once its backoff is over, tq187)
            self.assertIs(await server.terrain(anchor, 0, 0), first)
            self.assertIs(await server.terrain(anchor, 0, 0, lane=earthd.LANE_PREFETCH), first)
            server.hm[(1, 0, 0)]["seatRetryAt"] = 0.
            second = await server.terrain(anchor, 0, 0, lane=earthd.LANE_PREFETCH)
            self.assertNotIn("seatComplete", second)
            self.assertFalse(server.roads_rebuild)
            self.assertIs(await server.terrain(anchor, 0, 0), second)
        with patch.object(roadsys, "ends_for_box", discover), \
                patch.object(blockworker, "tunnel_profiles", return_value=SimpleNamespace(parts=lambda *a: [])):
            asyncio.run(requests())
        self.assertEqual(len(calls), 2)

    def test_skin_only_fault_leaves_live_tracker_due(self):
        import blockworker
        import roads
        from unittest.mock import Mock
        self.state.md.feats = self.layer([(-40., 0.), (40., 0.)], "tram")
        key = self.tile.gx, self.tile.gy
        tracker = roads.GeoTracker()
        tracker.aid, tracker.frame = 1, self.frame
        conn = SimpleNamespace(send=Mock())
        def deliver(result):
            fut = concurrent.futures.Future()
            fut.set_result(result)
            tracker._built(conn, 1, key, fut, bool(result["content"]), True, None)
        original = blockworker._geo_skin_build
        def skin(*args, **kw):
            revisit.fault(lidar=True)
            return original(*args, **kw)
        with patch.object(blockworker, "_roads_cell", return_value=[]), patch.object(blockworker, "_geo_skin_build", skin):
            first = self.tile_build()
        self.assertFalse(first["skin"][1]["complete"])
        deliver(first)
        self.assertIn(key, tracker.sent)
        self.assertNotIn(key, tracker.redo | tracker.skins)
        self.assertIn(key, tracker.retry)
        with patch.object(blockworker, "_roads_cell", return_value=[]):
            deliver(self.tile_build(content=False))
        self.assertIn(key, tracker.skins)
        self.assertEqual([c.args[0]["type"] for c in conn.send.call_args_list], ["roads_tile", "roads_skin", "roads_skin"])

    def test_clean_skin_only_result_clears_the_short_count(self):
        """Codex tq205b r1: a short skin counts once per result (shorts 1, 2), and an accepted clean skin-only result
        (content None, nothing of it short) clears the count and its short wait: the next short build waits
        SHORT_RETRY_S again."""
        import blockworker
        import roads
        from unittest.mock import Mock
        self.state.md.feats = self.layer([(-40., 0.), (40., 0.)], "tram")
        key = self.tile.gx, self.tile.gy
        tracker = roads.GeoTracker()
        tracker.aid, tracker.frame = 1, self.frame
        conn = SimpleNamespace(send=Mock())

        def deliver(result, content):
            fut = concurrent.futures.Future()
            fut.set_result(result)
            tracker._built(conn, 1, key, fut, content, True, None)
        original = blockworker._geo_skin_build

        def skin(*args, **kw):
            revisit.fault(lidar=True)
            return original(*args, **kw)
        with patch.object(blockworker, "_roads_cell", return_value=[]), patch.object(blockworker, "_geo_skin_build", skin):
            first = self.tile_build()
            again = self.tile_build(content=False)
        self.assertFalse(first["skin"][1]["complete"])
        self.assertIsNone(again["content"])
        deliver(first, True)
        deliver(again, False)
        self.assertEqual(tracker.shorts[key], 2)
        self.assertIn(key, tracker.short_due)
        with patch.object(blockworker, "_roads_cell", return_value=[]):
            clean = self.tile_build(content=False)
        self.assertIsNone(clean["content"])
        self.assertIsNot(clean["skin"][1].get("complete"), False)
        deliver(clean, False)
        self.assertIn(key, tracker.skins)
        self.assertNotIn(key, tracker.shorts)
        self.assertNotIn(key, tracker.short_due)

    def _tile(self, short):
        """A tile's worker result, built while the home cell's first roads read faults (short) or whole."""
        import blockworker
        from tests.test_blockworker import FakeMapData
        real = self.layer([(-40., 0.), (40., 0.)], "tram")
        ordinary = self.state.md = FakeMapData(real, self.home)
        calls = []

        def cell(key, layers, kind):
            if short and "roads" in layers and key == self.home:
                calls.append(key)
                if len(calls) == 1:
                    revisit.fault(here=True)
            return FakeMapData.cell(ordinary, key, layers, kind)
        with patch.object(ordinary, "cell", cell), patch.object(blockworker, "_roads_cell", return_value=[]):
            return self.tile_build()

    def _deliver(self, tracker, result):
        from unittest.mock import Mock
        key = self.tile.gx, self.tile.gy
        fut = concurrent.futures.Future()
        fut.set_result(result)
        tracker._built(SimpleNamespace(send=Mock()), 1, key, fut, bool(result["content"]), True, None)
        return key

    def test_short_tile_backs_off_once_per_result(self):
        """tq206: a tile built short stays due, its wait growing by one integer step per worker result (not per short
        part of it: content and skin are both short here); a whole build and a new visit of the tile start from
        SHORT_RETRY_S again."""
        import time
        import roads
        from unittest.mock import Mock
        got = self._tile(short=True)
        self.assertIs(got["content"][2]["complete"], False)
        tracker = roads.GeoTracker()
        tracker.aid, tracker.frame = 1, self.frame
        for n in (1, 2, 3):
            t0 = time.monotonic()
            key = self._deliver(tracker, got)
            self.assertEqual(tracker.shorts[key], n)
            wait = tracker.retry[key] - t0
            self.assertGreaterEqual(wait, roads.short_retry_s(n) - 0.01)
            self.assertLessEqual(tracker.retry[key] - time.monotonic(), roads.short_retry_s(n))
        self.assertIn(key, tracker.redo)
        self.assertIn(key, tracker.sent)
        # (the tile left behind: its short builds in a row go with it)
        tracker._drop_tile(SimpleNamespace(send=Mock()), 1, key)
        self.assertNotIn(key, tracker.shorts)
        self._deliver(tracker, got)
        self.assertEqual(tracker.shorts[key], 1)
        whole = self._tile(short=False)
        self.assertIsNot(whole["content"][2].get("complete"), False)
        self._deliver(tracker, whole)
        self.assertNotIn(key, tracker.shorts)   # (a whole build: the next short one waits SHORT_RETRY_S again)
        self._deliver(tracker, got)
        self.assertEqual(tracker.shorts[key], 1)

    def test_dropped_short_tile_revisited_before_its_wait_is_built(self):
        """Codex tq205b r1 #2: a short tile the car leaves (the native scheduler drops it) and comes back to before its
        short wait ran out is built again at once on the revisit, through on_pose's scheduler, not held for up to
        SHORT_RETRY_MAX_S by the departed tile's retry deadline. A failure's cooldown is not a short wait: kept."""
        import time
        import roads
        from concurrent.futures import Future
        from unittest.mock import Mock

        class Loop:
            def __init__(self):
                self.jobs = []

            def now(self):
                return time.monotonic()

            def run_in_executor(self, _pool, _build, aid, gx, gy, content, skin, make):
                self.jobs.append((gx, gy))
                return Future()             # (never done: the tile's result is delivered by hand)

        got = self._tile(short=True)
        key = self.tile.gx, self.tile.gy
        conn = SimpleNamespace(s=None, send=Mock())

        def pose(x, tracker):
            loop = Loop()
            tracker.on_pose(conn, 1, x, 0.0, loop, None, frame=self.frame)
            tracker.building.clear()
            tracker.futs.clear()
            return loop.jobs

        for fail in (False, True):
            tracker = roads.GeoTracker()
            tracker.pool = object()
            self.assertIn(key, pose(0.0, tracker))
            for _ in range(3):          # (three short builds in a row: a 12 s wait)
                self._deliver(tracker, got)
            if fail:                    # (then a failed build: its cooldown over the short wait)
                tracker.retry[key] = time.monotonic() + 300.
            self.assertNotIn(key, pose(0.0, tracker), "cooling down")
            far = roads.DROP_M + 4 * roads.TILE
            pose(far, tracker)
            self.assertIn(("roads_drop", 1), [(c.args[0]["type"], c.args[0]["anchorId"])
                                              for c in conn.send.call_args_list])
            self.assertNotIn(key, tracker.sent)
            back = pose(0.0, tracker)
            if fail:
                self.assertNotIn(key, back, "a failure's cooldown stays")
            else:
                self.assertIn(key, back, "the revisit builds it at once")

    def test_short_tile_left_unsent_forgets_its_short_state(self):
        """Codex r205g #5: a short tile taken out of sent by again() (or a local swap's short result never sent) that
        the car leaves is never dropped by the native scheduler (it drops sent tiles only); its shorts / short_due go
        once nothing holds it (not sent, not building, its wait over, not wanted by the pose), and stay while it is
        wanted or its wait runs."""
        import time
        import roads
        from concurrent.futures import Future
        from unittest.mock import Mock

        class Loop:
            def __init__(self):
                self.jobs = []

            def now(self):
                return time.monotonic()

            def run_in_executor(self, _pool, _build, aid, gx, gy, content, skin, make):
                self.jobs.append((gx, gy))
                return Future()

        got = self._tile(short=True)
        key = self.tile.gx, self.tile.gy
        conn = SimpleNamespace(s=None, send=Mock())

        def pose(x, tracker):
            loop = Loop()
            tracker.on_pose(conn, 1, x, 0.0, loop, None, frame=self.frame)
            tracker.building.clear()
            tracker.futs.clear()
            return loop.jobs

        tracker = roads.GeoTracker()
        tracker.pool = object()
        self.assertIn(key, pose(0.0, tracker))
        for _ in range(3):
            self._deliver(tracker, got)
        tracker.again([key])                    # (its inputs changed: out of sent, to be built again)
        self.assertNotIn(key, tracker.sent)
        pose(0.0, tracker)                      # (wanted, its wait running: kept)
        self.assertEqual(tracker.shorts.get(key), 3)
        far = roads.DROP_M + 4 * roads.TILE
        pose(far, tracker)                      # (left, its wait still running: kept)
        self.assertIn(key, tracker.short_due)
        # (Codex r205h P2: a tile the deck guard waits on (deck_first) is eligible whatever the pose; its wait over
        # while every build slot is taken, it is not started, and keeps its count for when it is)
        tracker.retry[key] = time.monotonic() - 1.0
        tracker.deck_first = (key,)
        busy = {(10 ** 6 + i, 0) for i in range(roads.BUILD_PER_POSE)}
        tracker.building.update(busy)
        loop = Loop()
        tracker.on_pose(conn, 1, far, 0.0, loop, None, frame=self.frame)
        self.assertNotIn(key, loop.jobs)        # (the slots full)
        self.assertEqual(tracker.shorts.get(key), 3)
        self.assertIn(key, tracker.short_due)
        tracker.building.difference_update(busy)
        tracker.deck_first = None
        tracker.retry[key] = time.monotonic() - 1.0     # (its wait over, nothing holds it)
        pose(far, tracker)
        self.assertNotIn(key, tracker.shorts)
        self.assertNotIn(key, tracker.short_due)
        self.assertNotIn(("roads_drop", 1), [(c.args[0]["type"], c.args[0]["anchorId"])
                                             for c in conn.send.call_args_list])     # (never sent again: no drop)

    def test_short_retry_backoff_is_integer_shifts(self):
        import roads
        got = [roads.short_retry_s(n) for n in range(0, 10)]
        self.assertEqual(got, [3, 3, 6, 12, 24, 48, 96, 120, 120, 120])
        self.assertTrue(all(isinstance(v, int) for v in got))
        self.assertEqual(roads.short_retry_s(10 ** 6), 120)

    def test_clean_pack_after_provisional_rail_collider(self):
        import blockworker
        self.state.md.feats = self.layer([(-75., 0.), (75., 0.)])
        bridge = self.layer([(0., -40.), (0., 0.), (0., 40.)], "primary", flags=[(0, "is_bridge", 0.5, 1.)])
        names = blockworker.geo_names(self.tile.key)
        with patch.object(blockworker, "_roads_cell", return_value=None):
            first = self.tile_build(skin=False)
        self.assertIn("railcol", first["content"][2]["parts"])
        self.assertTrue((self.root / "session" / names["railcol"]).exists())
        def clean_pack(folder, overlap=False):
            owner = threading.get_ident()
            def cell(k):
                if threading.get_ident() != owner:
                    return None
                return bridge if k == self.home else []
            write = blockworker._write_geo_content
            def serialize(*args):
                result = write(*args)
                if overlap and threading.get_ident() == owner:
                    # Publish a provisional collider and pickle after clean serialization
                    # and before its pack collection. Both jobs target the same session.
                    with concurrent.futures.ThreadPoolExecutor(1) as pool:
                        other = pool.submit(self.tile_build, folder, skin=False).result()
                    self.assertIn("railcol", other["content"][2]["parts"])
                return result
            with patch.object(blockworker, "_roads_cell", cell), patch.object(blockworker, "_write_geo_content", serialize), \
                    patch.object(revisit, "store", wraps=revisit.store) as store:
                result = self.tile_build(folder, skin=False)
            self.assertNotIn("railcol", result["content"][2]["parts"])
            key, = [c.args[2] for c in store.call_args_list if c.args[1] == "roadsg"]
            pack = revisit.load(self.state.cache_dir, "roadsg", key)
            self.assertIsNotNone(pack)
            self.assertNotIn(names["railcol"], pack[0])
            return pack
        retry = clean_pack("session", overlap=True)
        self.state.cache_dir = str(self.root / "cold")
        roadsys.clear_memory()
        self.assertEqual(retry, clean_pack("direct"))

    def test_content_snapshot_fault_survives_real_band_read(self):
        import blockworker
        import pickle
        import mapgeom
        from tests.test_blockworker import FakeMapData
        real = self.layer([(-40., 0.), (40., 0.)], "tram")
        ordinary = self.state.md = FakeMapData(real, self.home)
        empty = mapgeom.empty("roads")
        calls = []
        def cell(key, layers, kind):
            if "roads" in layers and key == self.home:
                calls.append(key)
                if len(calls) == 1:
                    revisit.fault()
                    return SimpleNamespace(layers={"roads": mapgeom.take(real, np.array([False]))})
            if key != self.home and "roads" in layers:
                return SimpleNamespace(layers={"roads": empty})
            return FakeMapData.cell(ordinary, key, layers, kind)
        band_layers = []
        def band_cell(k):
            f = ordinary.cell(k, layers=("roads",), kind="demand").layers.get("roads")
            if k == self.home:
                band_layers.append(f)
            return f
        with patch.object(ordinary, "cell", cell), patch.object(blockworker, "_roads_cell", band_cell):
            got = self.tile_build(skin=False)
            self.assertIs(band_layers[0], real)
            path = self.root / "session" / blockworker.geo_names(self.tile.key)["inputs"]
            with path.open("rb") as f:
                self.assertTrue(pickle.load(f)["surface_short"])
            with revisit.scope() as reads:
                short = blockworker._skin_inputs(self.tile.key, str(path.parent), lambda: got["content"])
            self.assertFalse(reads.complete)
            with patch.object(revisit, "store", wraps=revisit.store) as store:
                sk = blockworker._geo_skin(1, self.frame.lat0, self.frame.lon0, 15, self.tile.gx, self.tile.gy,
                                           str(path.parent), "/fixture", False, .05, None, lambda: got["content"], "key")
                self.assertFalse(sk[1]["complete"])
                self.assertNotIn("rskin", [c.args[1] for c in store.call_args_list])
            with revisit.scope() as reads:
                clean = blockworker._skin_inputs(self.tile.key, str(path.parent), lambda: self.tile_build(skin=False))
            self.assertTrue(reads.complete)
            self.assertGreater(len(clean["chunks"]), len(short["chunks"]))
            self.assertFalse(clean.get("surface_short"))

    def test_mapdata_neighbour_rail_exception_builds_provisional_skin(self):
        import blockworker
        import mapcells
        import mapdata
        import railways
        import roads
        self.tile = geotiles.geobox(65537, 40204)
        self.frame = self.tile.frame
        home = mapcells.cell_of(self.frame.lat0, self.frame.lon0)
        reach = set(roads.cells_of_tile(self.frame, self.tile, None, railways.REACH_M))
        ordinary = set(roads.cells_of_tile(self.frame, self.tile, None))
        self.assertTrue(reach - ordinary)
        missing = min(reach - ordinary)
        f = self.layer([(-55., 0.), (55., 0.)], "tram")
        seen = []
        unavailable = True
        def cell(_md, key, layers, kind):
            seen.append(key)
            if key == missing and unavailable:
                raise OSError("rail map unavailable")
            return SimpleNamespace(layers={"roads": f if key == home else None})
        md = self.state.md = mapdata.MapData.__new__(mapdata.MapData)
        with patch.object(md, "warm", return_value=0), patch.object(md, "versions", return_value={}), \
                patch.object(md, "cells", lambda keys, layers, kind: [md.cell(k, layers, kind) for k in keys]), \
                patch.object(mapdata.MapData, "cell", cell), patch.object(blockworker, "_roads_cell", return_value=[]), \
                patch.object(revisit, "store", wraps=revisit.store) as store:
            got = self.tile_build()
            self.assertIn(missing, seen)
            self.assertFalse(got["content"][2]["complete"])
            self.assertFalse(got["skin"][1]["complete"])
            self.assertFalse({c.args[1] for c in store.call_args_list} & {"roadsg", "rskin"})
            unavailable = False
            retry = self.tile_build()
            self.assertNotIn("complete", retry["content"][2])
            self.assertNotIn("complete", retry["skin"][1])
            self.assertEqual({c.args[1] for c in store.call_args_list} & {"roadsg", "rskin"}, {"roadsg", "rskin"})

    def test_collider_triangles_change_content_hash(self):
        import blockworker
        import railways
        self.state.md.feats = self.layer([(-75., 0.), (75., 0.)])
        collide = railways.collision_mesh
        def flipped(mesh):
            result = collide(mesh)
            if result is None:
                return None
            pts, triangles, uv, mats, material = result
            return pts, triangles[:, ::-1].copy(), uv, mats, material
        with patch.object(blockworker, "_roads_cell", return_value=[]), patch.object(revisit, "ON", False):
            first = self.tile_build(skin=False)["content"][2]
            with patch.object(railways, "collision_mesh", flipped):
                second = self.tile_build(skin=False)["content"][2]
        for field in ("pivot", "relief"):
            self.assertEqual(first["parts"]["railcol"][field], second["parts"]["railcol"][field])
        self.assertNotEqual(first["h"], second["h"])

    def test_z14_boundary_guardrail_and_wire_supports(self):
        import guardrails
        import mappedpoles
        import mapcells
        from tests.test_mapped_poles import infrastructure, pole, line
        from tests.test_guardrails import GuardrailForestTest

        west, east = [geotiles.geobox(x, 64004) for x in (65535, 65536)]
        self.frame = geotiles.WorldFrame(west.frame.lat0, 0.)
        owner = mapcells.cell_of(self.frame.lat0, -.001)
        bridge = self.layer([(-150., -35.), (-150., 0.), (-150., 35.)], "primary",
                            flags=[(0, "is_bridge", .5, 1.)])
        rows = GuardrailForestTest()
        rows.frame = self.frame
        fence = rows.features("guard_rail", xy=[[-220., 0.], [110., 0.]])
        poles = infrastructure(self.frame, [pole("a", -190., 0.), pole("b", 35., 0.),
                                           line([[-190., 0.], [35., 0.]])])
        for short in (False, True):
            modules, support_ids, at = [], [], []
            for tile in (east, west):
                def elev(la, lo):
                    return np.zeros(np.shape(la))
                elev.content_bands = deckseat.ContentBands(tile.frame, lambda k: bridge if short and k == owner else [])
                if short:
                    unit = geotiles.world_xy_map(self.frame, tile.frame, np.array([[-220., 0.], [110., 0.]]))
                    self.assertEqual(elev.content_bands.window(unit, 3.), elev.content_bands.window(unit[::-1], 3.))
                modules.append(guardrails._mapped_forest_rows(tile.frame, lambda k: fence, tile.box, elev))
                if modules[-1]:
                    at.append(geotiles.world_xy_map(tile.frame, self.frame, np.array(modules[-1])[:, 1:3])[:, 0])
                props, spans = [], []
                mappedpoles.place(tile.frame, tile.box, [poles], elev, props, spans, None, everywhere=True)
                support_ids.extend(tuple(w.support_ids) for w in spans)
                self.assertEqual(len(props), 0 if short else 1)
            # (the run keeps its modules in both tiles, less those at the deck's end: GitHub #1650)
            self.assertEqual([bool(r) for r in modules], [True, True])
            near_end = np.abs(np.concatenate(at) + 150.) < 3.
            self.assertEqual(bool(near_end.any()), not short)
            self.assertEqual(len(set(support_ids)), 0 if short else 1)
            if support_ids:
                self.assertEqual(len(set(support_ids[0])), 2)

    def test_skew_match_crossing_boundary_and_ordinary_warm_submissions(self):
        import blockworker
        import gradesep
        import mapcells
        from unittest.mock import Mock
        self.tile = geotiles.geobox(65535, 64004)
        self.frame = self.tile.frame
        west = mapcells.cell_of(self.frame.lat0, -.001)
        east = mapcells.cell_of(self.frame.lat0, .001)
        boundary = geotiles.WorldFrame(self.frame.lat0, 0.)
        read = set()
        def cell(k):
            read.add(k)
            return []
        self.state.md.warm = Mock()
        self.state.md.first = west
        self.state.md.feats = self.layer([(-45., 0.), (45., 0.)], "tram")
        with patch.object(roadsys, "SKEW", True), patch.object(gradesep, "ON", True), \
                patch.object(blockworker, "_roads_cell", cell):
            self.tile_build(skin=False)
            warm = {k for k, layer in self.state.md.warm.call_args.args[0] if layer == "roads"}
            self.assertEqual(len(warm), 30)  # dev's two ordinary z14 cells and two gradesep rings
            self.assertEqual(read, {west, *west.neighbours()})
            read.clear()
            with revisit.scope() as reads:
                self.assertEqual(roadsys.tile_skews(boundary, cell, (-10., -10., 10., 10.),
                                                     [(-2., -2., 2., 2.)]), [])
            self.assertEqual(read, {east, west})
            self.assertTrue(reads.complete)

    def test_exact_budget_is_independent_of_an_unrelated_end(self):
        import blockworker
        from tests.test_roadsys import _ends, _deck
        def ends(ys):
            return _ends([([[0.3, y], [60., y]], 4.) for y in ys],
                         [([[-40., y], [0.3, y]], 4.) for y in ys])
        local, both = ends([.2]), ends([.2, 300.2])
        p, uv, t, m = _deck(-5., 40., 4.45, .03)
        box = (-5., -6., 40., 306.)
        def run(es, extent):
            def drawn(la, lo):
                x, y, _ = self.frame.geodetic_to_enu(la, lo, 0.)
                return -es.drops(x.ravel(), y.ravel()).reshape(x.shape)
            with patch.object(roadsys, "handover_drop", side_effect=lambda fr, fn, la, lo: -drawn(la, lo)):
                return blockworker._handover_zone(es, p, uv, t, m, 1, self.frame, drawn, None, None, None, extent,
                                                  1/64, 1, self.tile)
        with patch.object(roadsys, "CEIL", False), patch.object(heightmap, "SQUARE", 1.), \
                patch.object(blockworker, "HANDOVER_GRID_MAX", 2000):
            direct = run(local, box)
            together = run(both, box)
            edge = run(both, (box[0], -4., box[2], 4.))
            self.assertIsNotNone(direct)
            for expected, other, clipped in zip(direct, together, edge):
                np.testing.assert_array_equal(expected, other)
                np.testing.assert_array_equal(expected, clipped)

    def test_end_groups_require_671(self):
        import blockworker
        with patch.object(fast._ef, "VERSION", 670), self.assertRaisesRegex(fast.NativeMissing, "roadsys_end_groups"):
            blockworker._end_groups([(0., 0., 8., 8.)], 1.)

    def test_overlapping_group_extends_beyond_the_shape(self):
        import blockworker
        # The first shape sees one end. Its neighbour sees the whole connected chain.
        boxes = [(0., 0., 8., 8.), (8., 0., 16., 8.), (16., 0., 24., 8.)]
        def resolve(box):
            return SimpleNamespace(boxes=lambda grow: [b for b in boxes if b[0] <= box[2] and box[0] <= b[2]])
        def run(box):
            return blockworker._handover_zone(resolve(box), None, None, None, None, 1, self.frame, None, None,
                                              None, None, box, 1/64, 1, self.tile, resolve=resolve)
        with patch.object(heightmap, "SQUARE", 1.), patch.object(blockworker, "HANDOVER_GRID_MAX", 210), \
                patch.object(fast._ef, "roadsys_handover_zone") as kernel:
            self.assertIsNone(run((0., 0., 2., 2.)))
            self.assertIsNone(run((0., 0., 24., 8.)))
            kernel.assert_not_called()

    def test_multipart_rail_keeps_the_gap_between_parts(self):
        bands = deckseat.ContentBands(self.frame, None)
        bands.window = lambda xy, pad: (self.frame, [(-2., -2., 2., 2.)])
        points = [(-40., 0.), (-20., 0.), (20., 0.), (40., 0.)]
        self.assertTrue(bands.intersects(points))
        self.assertFalse(bands.intersects(points, part_starts=[2]))

    def test_over_budget_span_keeps_both_supports(self):
        import furniture
        import racedig
        bands = deckseat.ContentBands(self.frame, None)
        bands.nearby = True
        def window(xy, pad):
            return self.frame, None if np.ptp(xy[:, 0]) > 2_000 else [(-5., -5., 5., 5.)]
        bands.window = window
        a, b = ["pole", 0., 0., 0., 0.], ["pole", 3000., 0., 0., 0.]
        spans = furniture.with_ends([np.array([[0., 0., 8.], [3000., 0., 8.]])], a, b, support_ids=("a", "b"))
        rows, owned = [a, b], list(spans)
        bands.clear_wires(rows, owned, spans)
        racedig.clear_assemblies(rows, None, bands.points, keep=bands.kept_supports)
        self.assertEqual(rows, [a, b])
        self.assertEqual(len(owned), 1)

    def test_orphan_fault_allows_clean_chunk_hits_and_vetoes_store(self):
        import blockworker
        chunk_cache = heightmap.ChunkCache()
        self.state.anchor = lambda *a: (None, chunk_cache)
        self.state.md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"roads": []}))
        def discovery(*a):
            thread = threading.Thread(target=revisit.fault)
            thread.start()
            thread.join()
            return None
        # Keep the disk cold for both runs and reuse the actual unseated memory chunks.
        with patch.object(roadsys, "ends_for_box", discovery), \
                patch.object(blockworker, "tunnel_profiles", return_value=SimpleNamespace(parts=lambda *a: [])), \
                patch.object(blockcache._writer, "write") as store:
            for _ in range(2):
                info = blockworker._build(1, self.frame.lat0, self.frame.lon0, 15, 1/256, 0., 0.,
                                          2 * heightmap.CHUNK, str(self.root), "block.png", "block.ter")
                self.assertNotIn("seatComplete", info)
            self.assertTrue(chunk_cache.chunks)
            self.assertEqual(info["stages"]["newShare"], 0.)
            store.assert_not_called()
