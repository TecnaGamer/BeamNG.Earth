"""Deck plans use the requested box's complete inputs in the calling worker."""
import concurrent.futures
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import blockcache
import deckseat
import fast
import geotiles
import heightmap
import roadsys


class Plane:
    lat0 = lon0 = 0.

    def enu_to_geodetic(self, x, y, z):
        return y, x, z

    def geodetic_to_enu(self, lat, lon, h):
        return lon, lat, h


class DeckSeatTest(unittest.TestCase):
    def setUp(self):
        self.frame = Plane()
        self.box = (-4., -7., 6., 7.)
        self.ends = fast._ef.RoadsysEnds([(np.array([[.3, .2], [60., .2]]), 4.)],
                                         [(np.array([[-40., .2], [.3, .2]]), 4.)], [], 1.)
        for m in (patch.object(roadsys, 'ends_for_box', return_value=self.ends),
                  patch.object(deckseat, 'tiles_of_box', return_value=[(1, 2)]),
                  patch.object(geotiles, 'geobox', return_value=SimpleNamespace(frame=self.frame))):
            m.start()
            self.addCleanup(m.stop)

    def build(self, delay=0., top=10.12, chain="profile", ground=10., status="ok"):
        owner = threading.get_ident()
        def tops(gx, gy):
            self.assertEqual(threading.get_ident(), owner)
            self.assertEqual((gx, gy), (1, 2))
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

    def test_only_intersecting_ends_request_tops(self):
        with patch.object(deckseat, 'tiles_of_box', side_effect=AssertionError("unrelated tops")):
            self.box = (800., 30., 900., 40.)
            self.assertFalse(self.build().raises(self.box))

    def test_missing_tops_can_be_retried(self):
        with self.assertRaises(deckseat.InputsUnavailable):
            self.build(status="short")
        self.assertTrue(self.build().raises(self.box))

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
        self.bands.boxes = lambda cell: ((-2., -2., 2., 2.),)

    def test_full_track_crossing_band_between_vertices(self):
        from tests.test_roads import features
        f = features([[(-180., 0.), (180., 0.)], [(-180., 65.), (180., 65.)], [(-180., 0.), (180., 0.)]],
                     ["tram", "standard_gauge", "primary"], subtypes=["rail", "rail", "road"])
        filtered, = self.bands.rail_cells([f])
        self.assertEqual(filtered.ids.tolist(), ["id001", "id002"])
        self.assertEqual(len(f), 3)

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
