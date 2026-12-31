"""snowcover (winter W2): the snow term on the ground photos, its band tables and its keys."""
import importlib
import os
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import geodesy  # noqa: E402
import revisit  # noqa: E402
import snowcover  # noqa: E402


@contextmanager
def winter(snow=None, on=True):
    """snowcover as a server started with BNE_WINTER / BNE_SNOW would have it (module constants: reloaded)."""
    old = {k: os.environ.get(k) for k in ("BNE_WINTER", "BNE_SNOW")}
    try:
        for k in old:
            os.environ.pop(k, None)
        if on:
            os.environ["BNE_WINTER"] = "on"
        if snow is not None:
            os.environ["BNE_SNOW"] = snow
        importlib.reload(snowcover)
        yield snowcover
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        snowcover.set_provider(None)
        importlib.reload(snowcover)


ALPS = (46.55, 7.95)        # a polar / alpine Koppen class near (permanent snow possible)
PLAINS = (40.0, -89.0)      # Illinois: none
# snowlook/check.rs both(1, 8, 96) (its GOLDEN is the same number)
LOOK_SELFTEST = 2435466772393123087


def pack_cells(south, west, north, east):
    """(first row, first column, rows, columns) of the water share pack's cells a made-up pack is asked for; it refuses the
    boxes winterpacks.Packs.water_grid refuses."""
    if not (-90.0 <= south <= north <= 90.0 and west <= east and -180.0 <= west and east <= 180.0):
        raise ValueError(f"bad box {(south, west, north, east)}")
    j0, j1 = (min(int((90.0 - lat) * 250), 22499) for lat in (north, south))
    i0, i1 = (min(int((lon + 180.0) * 250), 89999) for lon in (west, east))
    return j0, i0, j1 - j0 + 1, i1 - i0 + 1


def ramp(lo, hi, n=65, axis=0):
    """A height grid rising from lo to hi to the north (axis 0) or the east (axis 1)."""
    v = np.linspace(lo, hi, n)
    return np.tile(v[:, None], (1, n)) if axis == 0 else np.tile(v[None, :], (n, 1))


class OffTest(unittest.TestCase):
    def test_off_reads_and_keys_nothing(self):
        with winter(on=False) as sc:
            self.assertFalse(sc.ON)
            self.assertEqual(sc.MODE, "none")
            self.assertIsNone(sc.spec_for_box(46.0, 7.0, 47.0, 8.0))
            self.assertIsNone(sc.spec_for_square(geodesy.EnuFrame(*ALPS), -500, -500, 1000))
            self.assertIsNone(sc.spec_for_square(geodesy.EnuFrame(*ALPS), -500, -500, 1000, water=False))
            self.assertEqual(sc.key_parts(sc.without_ice(None)), ())
            self.assertEqual(sc.key_parts(None), ())
            self.assertIsNone(sc.hello())

    def test_none_is_todays_key(self):
        """BNE_SNOW=none with winter on: no spec, no key part, and the switches stay out of the code key (every key
        that holds no snow part is today's)."""
        revisit._switches.clear()
        base = revisit.switches_key()
        with winter("none") as sc:
            revisit._switches.clear()
            self.assertEqual(revisit.switches_key(), base)
            self.assertIsNone(sc.spec_for_box(*ALPS, ALPS[0] + 0.01, ALPS[1] + 0.01))
            self.assertEqual(revisit.key("far", 1, 2, *sc.key_parts(None)), revisit.key("far", 1, 2))
        with winter("heavy") as sc:
            revisit._switches.clear()
            self.assertEqual(revisit.switches_key(), base, "BNE_WINTER / BNE_SNOW are keyed by the specs, not the code")
            sp = sc.spec_for_box(*PLAINS, PLAINS[0] + 0.01, PLAINS[1] + 0.01)
            self.assertIsNotNone(sp)
            self.assertNotEqual(revisit.key("far", 1, 2, *sc.key_parts(sp)), revisit.key("far", 1, 2))
        revisit._switches.clear()


class KeyTest(unittest.TestCase):
    def box(self, at=PLAINS, d=0.05):
        return (at[0] - d, at[1] - d, at[0] + d, at[1] + d)

    def test_the_look_s_version_is_in_the_key(self):
        """A texture of another version of the look is never taken for this one's; 3 was the last that dev or a release had."""
        with winter("heavy") as sc:
            now = sc.spec_for_box(*self.box()).sig
            self.assertGreater(sc.LOOK_VERSION, 3)
            with mock.patch.object(sc, "LOOK_VERSION", sc.LOOK_VERSION - 1):
                self.assertNotEqual(sc.spec_for_box(*self.box()).sig, now)
            self.assertEqual(sc.spec_for_box(*self.box()).sig, now)

    def test_presets_differ(self):
        sigs = {}
        for name in snowcover.PRESETS:
            with winter(name) as sc:
                sigs[name] = sc.spec_for_box(*self.box()).sig
                self.assertEqual(sc.spec_for_box(*self.box()).sig, sigs[name], "a spec is a pure function")
        self.assertEqual(len(set(sigs.values())), len(sigs), sigs)

    def test_band_tables_never_share_a_key(self):
        """Any change of a table the box reads (a row's elevation, cover, depth, age, a road share) is another key;
        a change in a cell the box does not read is not."""
        T = snowcover.Table
        base = T(((200, 0, 0, 0), (600, 8, 3, 0)), (8, 8, 8, 8, 8))
        variants = [base, T(((200, 0, 0, 0), (601, 8, 3, 0)), base.road), T(((200, 0, 0, 0), (600, 7, 3, 0)), base.road),
                    T(((200, 0, 0, 0), (600, 8, 4, 0)), base.road), T(((200, 0, 0, 0), (600, 8, 3, 1)), base.road),
                    T(base.rows, (8, 8, 8, 8, 7)), T(((600, 8, 3, 0),), base.road)]
        with winter("real") as sc:
            sigs = []
            for t in variants:
                sc.set_provider(lambda s, w, n, e, t=t: sc.Field(0.1, uniform=t))
                sigs.append(sc.spec_for_box(*self.box()).sig)
            self.assertEqual(len(set(sigs)), len(sigs))
            # a per-cell field: the box's own cells and their padding are read, a cell far away is not
            ci, cj = int((PLAINS[1] + 180) / 0.1), int((90 - PLAINS[0]) / 0.1)
            cells = {(ci + di, cj + dj): base for di in range(-3, 4) for dj in range(-3, 4)}
            sc.set_provider(lambda s, w, n, e: sc.Field(0.1, cells))
            a = sc.spec_for_box(*self.box(d=0.01)).sig
            far = dict(cells)
            far[(ci + 3, cj + 3)] = variants[1]
            sc.set_provider(lambda s, w, n, e: sc.Field(0.1, far))
            self.assertEqual(sc.spec_for_box(*self.box(d=0.01)).sig, a, "a cell the box does not read")
            near = dict(cells)
            near[(ci, cj)] = variants[1]
            sc.set_provider(lambda s, w, n, e: sc.Field(0.1, near))
            self.assertNotEqual(sc.spec_for_box(*self.box(d=0.01)).sig, a)
            # no cover anywhere round the box and no permanent snow: no spec (today's keys)
            sc.set_provider(lambda s, w, n, e: sc.Field(0.1, uniform=T(((0, 0, 0, 0),), base.road)))
            self.assertIsNone(sc.spec_for_box(*self.box()))
            sc.set_provider(None)
            self.assertIsNone(sc.spec_for_box(*self.box()), "real without W1's state: none")

    def test_permanent_snow_only_in_polar_alpine_climates(self):
        # (a preset: the climatic snowline's permanent snow drawn; the real state never: test_snow_place)
        with winter("dusting") as sc:
            sp = sc.spec_for_box(*self.box(ALPS))
            self.assertTrue(sp is not None and sp.perm)
            self.assertFalse(sc.spec_for_box(*self.box(PLAINS)).perm)
            self.assertTrue(sc.perm_possible(71.9, -40.1, 72.0, -40.0), "Greenland")
            self.assertFalse(sc.perm_possible(-1.0, 20.0, -0.9, 20.1), "the Congo")

    def test_no_climatic_snow_in_the_real_state(self):
        """The user, 2026-11-27: snow only where it really snowed. In the real mode a polar / alpine climate alone gives
        no snow (no spec, no key part) whether W1's state is there or not; W1's presets keep it."""
        with winter("real") as sc:
            self.assertFalse(sc.climate_snow())
            self.assertIsNone(sc.spec_for_box(*self.box(ALPS)), "no state: nothing")
            bare = sc.Table(((0, 0, 0, 0),), sc.NO_ROAD)
            sc.set_provider(lambda s, w, n, e: sc.Field(0.1, uniform=bare))
            self.assertIsNone(sc.spec_for_box(*self.box(ALPS)), "a state without snow: nothing")
            white = sc.Table(((0, 8, 3, 0),), sc.NO_ROAD)
            sc.set_provider(lambda s, w, n, e: sc.Field(0.1, uniform=white))
            self.assertFalse(sc.spec_for_box(*self.box(ALPS)).perm, "the state's snow, never the climate's")
            sc.set_provider(lambda s, w, n, e: sc.Field(0.1, uniform=bare), climate=True)      # (W1's preset)
            self.assertTrue(sc.climate_snow())
            self.assertTrue(sc.spec_for_box(*self.box(ALPS)).perm)
            sc.set_provider(None, climate=True)
            self.assertFalse(sc.climate_snow())

    def test_server_specs(self):
        """earthd's base photo key and render take one spec of write_base's square; the far tiles' of tile_where's."""
        import earthd
        import heightmap
        with winter("heavy") as sc:
            anchor = SimpleNamespace(frame=geodesy.EnuFrame(*PLAINS), lat=PLAINS[0], lon=PLAINS[1])
            srv = SimpleNamespace(layout=SimpleNamespace(block=1024))
            size = 1024 * heightmap.SQUARE
            got = earthd.Server.base_snow(srv, anchor, 0.0, 0.0)
            want = sc.spec_for_square(anchor.frame, -size / 2 - earthd.BASE_SHIFT_M, -size / 2 - earthd.BASE_SHIFT_M,
                                      size)
            self.assertEqual(got.sig, want.sig)
        with winter(on=False):
            self.assertIsNone(earthd.Server.base_snow(srv, anchor, 0.0, 0.0))


class FarTexKeyTest(unittest.TestCase):
    def test_fartex_key_holds_the_week_and_the_snow(self):
        """Server.tex_key ("fartex", the main process's far textures and the bulk restore's): the season's week
        (season_key, not "auto" alone: October's grade served in late November) and the snow spec's part."""
        import datetime
        import earthd
        import season
        im = SimpleNamespace(chain=[SimpleNamespace(name="eox2016")], leaf_on=True, season_mode="auto")
        srv = SimpleNamespace(imagery=im, tone="auto", tex_modes=(), road_masks=False, mapdata=None, road_widths=None,
                              surface=None, layout=SimpleNamespace(cells=64), road_mask_px=lambda lvl: 0,
                              airports=None)
        srv._far_tex_tag = earthd.Server._far_tex_tag.__get__(srv)     # (the real one: no airports, no key part)
        anchor = SimpleNamespace(lat=40.877, lon=-77.566, zooms={k: 16 - k for k in range(9)})
        tile = SimpleNamespace(key=(5, 0, 0), level=5, size=8192.0, bbox=(0.0, 0.0, 8192.0, 8192.0))
        real = season.utc_today
        try:
            season.utc_today = lambda: datetime.date(2026, 10, 20)
            october = earthd.Server.tex_key(srv, anchor, tile, 256)
            season.utc_today = lambda: datetime.date(2026, 11, 24)
            november = earthd.Server.tex_key(srv, anchor, tile, 256)
            self.assertNotEqual(october, november)
            with winter("heavy") as sc:
                sp = sc.spec_for_box(40.8, -77.6, 40.9, -77.5)
                self.assertNotEqual(earthd.Server.tex_key(srv, anchor, tile, 256, sp), november)
                self.assertEqual(earthd.Server.tex_key(srv, anchor, tile, 256, None), november)
        finally:
            season.utc_today = real


class LookTest(unittest.TestCase):
    def setUp(self):
        self.frame = geodesy.EnuFrame(*PLAINS)

    def look(self, sc, U, x0=-500.0, size=1000.0, n=65):
        sp = sc.spec_for_square(self.frame, x0, x0, size)
        return sp, sc.look(sp, self.frame, x0, x0, size, U, x0, x0, size / (n - 1))

    def table(self, sc, rows):
        sc.set_provider(lambda s, w, n, e: sc.Field(0.25, uniform=sc.Table(rows, sc.NO_ROAD)))

    def test_line_cut_by_height_and_aspect(self):
        with winter("real") as sc:
            self.table(sc, ((50, 0, 0, 0), (150, 8, 3, 0)))
            ys = np.array([-490.0, 0.0, 490.0])
            xs = np.zeros(3)
            _, up = self.look(sc, ramp(0, 300))                     # rising north: the slope faces south
            c_up, _ = up.sample(xs, ys)
            self.assertLess(c_up[0], 3)
            self.assertGreater(c_up[2], 240)
            _, down = self.look(sc, ramp(300, 0))                   # the same heights falling north: facing the pole
            c_down, _ = down.sample(xs, -ys)
            self.assertGreater(int(c_down[1]), int(c_up[1]), "the snow line lower on the slope facing the pole")
            # a 60 degree wall holds none, whatever the table says
            _, wall = self.look(sc, ramp(0, 1700))
            self.assertLess(int(wall.sample(xs, ys)[0].max()), 3)

    def test_permanent_snow(self):
        # (a preset's: W1's preset provider, climate=True; with no cover of its own below the snowline)
        frame = geodesy.EnuFrame(*ALPS)
        with winter("real") as sc:
            sc.set_provider(lambda s, w, n, e: sc.Field(0.1, uniform=sc.Table(((0, 0, 0, 0),), sc.NO_ROAD)),
                            climate=True)
            sp = sc.spec_for_square(frame, -500, -500, 1000)
            hi = sc.look(sp, frame, -500, -500, 1000, np.full((65, 65), 4200.0), -500, -500, 1000 / 64)
            lo = sc.look(sp, frame, -500, -500, 1000, np.full((65, 65), 1200.0), -500, -500, 1000 / 64)
            c, d = hi.sample(np.zeros(1), np.zeros(1))
            self.assertGreater(int(c[0]), 250)
            self.assertEqual(int(d[0]), 6)
            self.assertEqual(int(lo.sample(np.zeros(1), np.zeros(1))[0][0]), 0)

    def test_permanent_snow_alone_keeps_a_lake_s_photo(self):
        """Codex O1: without a snow table (permanent snow by the climate alone) a lake's bright cells, all water, are drawn
        as before there were open lakes' rules: snowy land. No heights are read for them, and no key names the DEM."""
        frame, photo = geodesy.EnuFrame(*ALPS), np.full((64, 64, 3), (200, 180, 160), np.uint8)
        sq, grid = (-500, -500, 1000), (np.full((65, 65), 4200.0), -500, -500, 1000 / 64)
        asked = []

        def heights(la, lo, zoom, **_):
            asked.append(zoom)
            return np.full(np.shape(la), 4200.0)
        with winter("real") as sc:
            sc.set_provider(lambda s, w, n, e: None, climate=True)
            sc.set_packs(self.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, 243)))
            self.addCleanup(sc.set_packs, None)
            sp = sc.spec_for_square(frame, *sq)
            self.assertTrue(sp.perm and sp.field is None and sp.wsh is not None and not sp.woods)
            self.assertIs(sc.with_ground(sp, frame, sq, sq, SimpleNamespace(sample=heights)), sp)
            for given in (sp, sp._replace(woods=True)):
                got = sc.look(given, frame, *sq, *grid, heights=None).apply(photo)
                self.assertGreater(int(got.min()), 200)
            self.assertEqual(asked, [])
            self.assertEqual(sp.sig, sc.spec_for_box(*sc.box_of(frame, *sq), level_m=1000).sig)

    def test_photo(self):
        with winter("heavy") as sc:
            sp, sl = self.look(sc, np.full((65, 65), 300.0))
            grass = np.zeros((256, 256, 3), np.uint8)
            grass[...] = (95, 120, 60)
            out = sl.apply(grass)
            self.assertGreater(int(out[..., 0].min()), 200, "open ground white under heavy snow")
            crowns = np.zeros_like(grass)
            crowns[...] = (24, 40, 30)
            # Illinois (hot-summer continental): its crowns mostly deciduous, a light bare grey-brown under snow; in the
            # taiga (subarctic) evergreen, near black (snowcover's climate fallback, snow_evergreen)
            bare = sl.apply(crowns).astype(int)
            self.assertTrue(90 < bare[..., 0].mean() < 200, f"deciduous crowns under snow: {bare[..., 0].mean():.0f}")
            taiga = geodesy.EnuFrame(62.0, 26.0)
            sp_t = sc.spec_for_square(taiga, -500, -500, 1000.0)
            sl_t = sc.look(sp_t, taiga, -500, -500, 1000.0, np.full((65, 65), 150.0), -500, -500, 1000 / 64)
            self.assertLess(int(sl_t.apply(crowns)[..., 0].mean()), 75, "evergreen crowns keep most of their colour")
            self.assertGreater(float(bare[..., 0].mean()), float(sl_t.apply(crowns)[..., 0].mean()) + 40)
            snowy = np.full_like(grass, 246)
            got = sl.apply(snowy)
            self.assertLessEqual(int(np.abs(got.astype(int) - 246).max()), 12,
                                 "imagery already snowy keeps its brightness (the snow's tint only)")
            firn = np.zeros_like(grass)
            firn[...] = (205, 195, 150)     # (summer firn in a photo: yellowish)
            out = sl.apply(firn).astype(int)
            self.assertLess(int(np.abs(out[..., 0] - out[..., 2]).max()), 25, "it takes the snow's colour")
            self.assertIsNone(sl.apply(np.full_like(grass, 255)), "blown-out white: left alone")
            # the paved ground (snowcover.road_classes: P2's share of the cover, a quarter under the heavy preset):
            # mostly the photo's asphalt, the yards white
            asphalt = grass.copy()          # (a street through a lawn)
            asphalt[:, 100:140] = (70, 72, 75)
            road = np.zeros(grass.shape[:2], np.uint8)
            road[:, 100:140] = sc.PHOTO_ROAD_CLASS
            out = sl.apply(asphalt, road).astype(int)
            self.assertLess(out[:, 110:130].mean(), 140, "a plowed street")
            self.assertGreater(out[:, :80].mean(), 200, "the white ground beside it")
            _, own = self.look(sc, np.full((65, 65), 300.0))
            sl2 = sc.look(sp, self.frame, -500, -500, 1000.0, np.full((65, 65), 300.0), -500, -500, 1000 / 64, road)
            self.assertTrue(np.array_equal(sl2.apply(asphalt), out), "the look's own road mask, its texture's size")
            self.assertTrue(sl.any(256))
        with winter("dusting") as sc:
            _, dust = self.look(sc, np.full((65, 65), 300.0))
            fine = np.zeros((1024, 1024, 3), np.uint8)     # (1 m texels: the patches show; coarser, an even share)
            fine[...] = grass[0, 0]
            out = dust.apply(fine).astype(int)
            white = (out[..., 0] > 160).mean()
            self.assertTrue(0.1 < white < 0.9, f"a dusting is patchy: {white:.2f} of the texels white")
        with winter("alpine") as sc:
            _, low = self.look(sc, np.full((65, 65), 300.0))
            self.assertIsNone(low.apply(grass), "below the preset's line: untouched")
            self.assertFalse(low.any(256))

    def test_water(self):
        """The map's water (snowcover.water_classes): a river and the sea stay the photo's open water; a lake freezes
        and whitens by the tables' ice share (heavy: frozen; dusting: open); the ice share is in the spec's key."""
        water_rgb = (40, 60, 90)
        img = np.zeros((256, 256, 3), np.uint8)
        img[...] = water_rgb
        mask = np.zeros((256, 256), np.uint8)
        mask[:, :80] = snowcover.WATER_MOVING
        mask[:, 80:170] = snowcover.WATER_STILL
        mask[:, 170:] = snowcover.WATER_SEA
        U = np.full((65, 65), 300.0)
        means = {}
        for preset in ("heavy", "dusting"):
            with winter(preset) as sc:
                sp = sc.spec_for_square(self.frame, -500, -500, 1000.0)
                sl = sc.look(sp, self.frame, -500, -500, 1000.0, U, -500, -500, 1000 / 64, None, mask)
                out = sl.apply(img)
                out = img if out is None else out
                means[preset] = [float(out[:, a:b].mean()) for a, b in ((0, 80), (80, 170), (170, 256))]
        river, lake, sea = means["heavy"]
        # (open water stays the photo's, darker under a winter sky: snowcover.PARAMS open_dark)
        self.assertLess(river, np.mean(water_rgb), "a river stays open, darker")
        self.assertLess(sea, np.mean(water_rgb), "the sea stays open, darker")
        self.assertGreater(lake, 200, "a lake under heavy snow: frozen and white")
        self.assertLess(means["dusting"][1], 100, "a dusting's lakes: open")
        T = snowcover.Table
        with winter("real") as sc:
            sigs = set()
            for ice in (0, 4, 8):
                sc.set_provider(lambda s_, w, n, e, ice=ice: sc.Field(0.1, uniform=T(((0, 8, 4, 0),), sc.NO_ROAD, ice)))
                sigs.add(sc.spec_for_box(40.0, -89.0, 40.1, -88.9).sig)
            self.assertEqual(len(sigs), 3, "the ice share is keyed")

    @staticmethod
    def water_packs(at):
        """A water share pack alone: at(lat, lon) of its cells' centres -> their values (0..250, 255 no data)."""
        import winterpacks

        class Packs:
            def versions(self):
                return {"leaftype": None, "watershare": "v1-0000000000000001"}

            def leaf_grid(self):
                return None

            def water_grid(self, south, west, north, east):
                j0, i0, rows, cols = pack_cells(south, west, north, east)
                la = 90.0 - (j0 + np.arange(rows) + 0.5) / 250
                lo = (i0 + np.arange(cols) + 0.5) / 250 - 180.0
                v = np.broadcast_to(at(la[:, None], lo[None, :]), (rows, cols)).astype(np.uint8)
                return winterpacks.WaterGrid(v, 90.0 - j0 / 250, i0 / 250 - 180.0, 1 / 250, 250, 255)
        return Packs()

    def s1(self, sc, small, wide, cover=8):
        """An S1 state everywhere: snow at every height, the lakes' ice as given (small None: rows without it)."""
        ice = () if small is None else (small, wide)
        rows = tuple((z, cover, 4, cover, 4, 0) + ice for z in (150, 300, 450))
        sc.set_provider(lambda *_: sc.Field(0.25, uniform=sc.Table(rows, sc.NO_ROAD, 0)))

    def test_lake_ice_by_size(self):
        """An S1 table's two lake shares: a river and the sea open, a small lake by the small lakes' share, the middle
        of a wide one (the water share pack's 3 x 3 cells) by the wide ones'; both in the key; the same lake as bright
        with the map's mask (near) as without one (far)."""
        water_rgb = (30, 40, 60)    # (dark blue, not green: the far photo's own rule must take it for water)
        img = np.zeros((256, 256, 3), np.uint8)
        img[...] = water_rgb
        mask = np.full((256, 256), snowcover.WATER_STILL, np.uint8)
        mask[:, :48], mask[:, 232:] = snowcover.WATER_MOVING, snowcover.WATER_SEA
        size = 8000.0               # (31 m a texel; the pack's cells 340 m: the wide lake from the middle to the east)
        U = np.full((65, 65), 300.0)
        parts = {"river": (8, 40), "small": (56, 92), "shore": (130, 160), "wide": (168, 224), "sea": (240, 256)}
        got, sigs = {}, set()
        with winter("real") as sc:
            sc.set_packs(self.water_packs(lambda la, lo: np.where(lo > PLAINS[1], 240, 0)))    # (JRC's 0.96)
            for ice in ((0, 0), (8, 0), (8, 8), (4, 4)):
                self.s1(sc, *ice)
                sp = sc.spec_for_square(self.frame, -size / 2, -size / 2, size)
                sigs.add(sp.sig)
                for near in (True, False):
                    out = sc.look(sp, self.frame, -size / 2, -size / 2, size, U, -size / 2, -size / 2, size / 64, None,
                                  mask if near else None).apply(img)
                    got[ice, near] = {k: float(out[:, a:b].mean()) for k, (a, b) in parts.items()}
        self.assertEqual(len(sigs), 4, "both shares are keyed")
        for ice in ((0, 0), (8, 0), (8, 8), (4, 4)):
            for k in ("river", "sea"):
                self.assertLess(got[ice, True][k], np.mean(water_rgb), (k, ice))
            self.assertAlmostEqual(got[ice, True]["wide"], got[ice, False]["wide"], delta=12, msg=f"near, far {ice}")
        dark, white = np.mean(water_rgb), 200
        self.assertLess(got[(0, 0), True]["small"], dark, "an open lake dark under a winter sky")
        self.assertLess(got[(0, 0), True]["wide"], dark)
        self.assertGreater(got[(8, 0), True]["small"], white)
        self.assertLess(got[(8, 0), True]["wide"], dark, "the wide lake open while the small one is frozen")
        self.assertLess(got[(8, 0), False]["wide"], dark)
        for near in (True, False):
            self.assertLess(got[(8, 0), near]["shore"], dark, "no rim of the small lakes' ice round a wide one")
            self.assertGreater(got[(8, 8), near]["shore"], white)
        self.assertGreater(got[(8, 8), True]["wide"], white)
        self.assertGreater(got[(8, 8), False]["wide"], white)

    def country(self, sc, share, ice, size=8000.0, px=256, photo=None):
        """A far texture (no mask) over the water shares `share` (dy, dx cells of the pack from the middle -> 0..250), snow
        everywhere and the lakes' ice as given: (picture, at(dy, dx): the mean of the texels round a cell's middle).
        photo: the summer photo (or a function of dy, dx), dark water where the shares are, light fields elsewhere without
        one."""
        c0 = (int((90.0 - PLAINS[0]) * 250), int((PLAINS[1] + 180.0) * 250))
        cell = lambda la, lo: (np.floor((90.0 - la) * 250).astype(int) - c0[0], np.floor((lo + 180.0) * 250).astype(int) - c0[1])
        sc.set_packs(self.water_packs(lambda la, lo: share(*np.broadcast_arrays(*cell(la, lo)))))
        self.s1(sc, *ice)
        t = (np.arange(px) + 0.5) / px * size - size / 2
        lat, lon, _ = self.frame.enu_to_geodetic(*(a.ravel() for a in np.meshgrid(t, -t)), 0.0)
        dy, dx = (a.reshape(px, px) for a in cell(np.asarray(lat), np.asarray(lon)))
        if photo is None:
            photo = np.where((share(dy, dx) >= 100)[..., None], (40, 46, 52), (130, 128, 100)).astype(np.uint8)
        elif callable(photo):
            photo = photo(dy, dx)
        sq = (self.frame, -size / 2, -size / 2, size)
        sp = sc.spec_for_square(*sq, water=False)
        out = sc.look(sp, *sq, np.full((65, 65), 300.0), -size / 2, -size / 2, size / 64).apply(photo)
        sc.set_packs(None)

        def at(j, i):
            m = (dy == j) & (dx == i)
            r, c = np.nonzero(m)
            k = (np.abs(r - r.mean()) < 0.3 * np.ptp(r)) & (np.abs(c - c.mean()) < 0.3 * np.ptp(c))
            return float(out[r[k], c[k]].mean())
        return out, at

    def test_ponds_and_arms_freeze_rivers_do_not(self):
        """The water share pack's still water whatever its width: a pond of one cell, a wide lake's arm one cell wide, its
        ends; a river of the same shares stays open. As white as the land's snow, and dark without ice."""
        def share(j, i):
            v = np.zeros(j.shape, int)
            v[(j >= -9) & (j <= -4) & (i >= -10) & (i <= -4)] = 240      # a wide lake ...
            v[(j == -6) & (i >= -3) & (i <= 1)] = 200                     # ... and its arm
            v[(j == 0) & (i == -8)] = 220                                 # a pond
            v[j == 6] = 200                                               # a river
            return v
        with winter("real") as sc:
            open_, frozen = (self.country(sc, share, ice)[1] for ice in ((0, 0), (8, 8)))
            land = frozen(0, 6)
            self.assertGreater(land, 180)
            for name, q in (("lake", (-6, -7)), ("its corner", (-9, -10)), ("arm", (-6, -1)), ("its end", (-6, 1)),
                            ("pond", (0, -8))):
                self.assertLess(open_(*q), 45, name)
                self.assertAlmostEqual(frozen(*q), land, delta=30, msg=name)
            for i in (-8, 0, 8):
                self.assertLess(frozen(6, i), 45, "the river")
                self.assertEqual(frozen(6, i), open_(6, i))
            # the pond by the small lakes' share, the arm by the wide ones'
            mixed = self.country(sc, share, (8, 0))[1]
            self.assertAlmostEqual(mixed(0, -8), frozen(0, -8), delta=1)
            self.assertLess(mixed(-6, -1), 45)

    def test_thin_ice_is_darker_and_a_closed_lake_white(self):
        """The share is the ice's thickness (snow.rs lake_share: 2 to 15 cm): from 10 cm a lake is as white as the land
        beside it, thinner ice between."""
        share = lambda j, i: np.where((np.abs(j) <= 4) & (np.abs(i) <= 4), 240, 0)
        with winter("real") as sc:
            got = {k: self.country(sc, share, (k, k))[1] for k in (0, 2, 4, 6, 8)}
            lake = [got[k](0, 0) for k in (0, 2, 4, 6, 8)]
            land = got[8](0, 8)
        self.assertEqual(lake, sorted(lake))
        self.assertEqual(len(set(lake)), 5, "every share shows (each is in the key)")
        self.assertLess(lake[1], 90)
        self.assertTrue(land - 40 < lake[3] and land - 25 < lake[4] < land + 40, (lake, land))

    def test_the_pack_window_has_all_a_texture_reads(self):
        """A lake whose bay or arm comes in at the texture's east edge, a pond, a river, a long narrow lake, any number of cells away:
        the texture's own window of the water share pack draws what a far larger one does (else neighbours part at the
        edge: snowcover.WATER_PAD)."""
        size, px = 1500.0, 64
        sq = (self.frame, -size / 2, -size / 2, size)
        photo = np.full((px, px, 3), (40, 46, 52), np.uint8)
        c0 = (int((90.0 - PLAINS[0]) * 250), int((PLAINS[1] + 180.0) * 250))

        def world(j, i, off):                   # (off: the bay's first cell east of the texture's middle)
            v = np.zeros(j.shape, int)
            v[(np.abs(j) <= 3) & (i >= off + 13) & (i < off + 21)] = 245    # the lake ...
            v[(j == 0) & (i >= off + 8) & (i < off + 13)] = 200             # ... its arm ...
            v[(j == 0) & (i >= off) & (i < off + 8)] = 110                  # ... and that one's bay
            v[(j == 2) & (i >= off + 1) & (i < off + 9)] = 180              # a pond
            v[j == -2] = 90                                                 # a river
            return v

        def narrow(j, i, off):                  # (alone: a lake a cell wide and 62 long, its fullest cell the farthest)
            return np.where((j == 0) & (i >= off) & (i < off + 62), np.where(i == off + 61, 245, 215), 0)
        drawn, cut = set(), 0
        with winter("real") as sc:
            self.s1(sc, 8, 8)
            for made, off in [(world, off) for off in range(-14, 12)] + [(narrow, off) for off in range(-60, 3, 6)]:
                at = lambda la, lo: made(*np.broadcast_arrays(np.floor((90.0 - la) * 250).astype(int) - c0[0],
                                                               np.floor((lo + 180.0) * 250).astype(int) - c0[1]), off)
                pack = self.water_packs(at)
                sc.set_packs(pack)
                sp = sc.spec_for_square(*sq, water=False)
                far = pack.water_grid(PLAINS[0] - 0.5, PLAINS[1] - 0.5, PLAINS[0] + 0.5, PLAINS[1] + 0.5)
                whole = sp._replace(wsh=(far.values, far.north, far.west, far.res, 250.0, 255))
                self.assertGreater(far.values.size, 2 * sp.wsh[0].size)
                pics = [sc.look(s, *sq, np.full((33, 33), 300.0), -size / 2, -size / 2, size / 32).apply(photo)
                        for s in (sp, whole)]
                self.assertTrue((pics[0] == pics[1]).all(), (made.__name__, off))
                drawn.add(pics[0].tobytes())
                with mock.patch.object(sc, "WATER_PAD", 17):
                    less = sc.spec_for_square(*sq, water=False)
                less = sc.look(less, *sq, np.full((33, 33), 300.0), -size / 2, -size / 2, size / 32).apply(photo)
                cut += not (less == pics[1]).all()
            sc.set_packs(None)
        self.assertGreater(cut, 5, "a narrower window would show")
        self.assertGreater(len(drawn), 12, "the lake reaches the texture's edge from many cells away")
        self.assertEqual(snowcover.WATER_PAD, snowcover.fast._ef.SNOW_WATER_REACH, "what the kernel asks, no more and no less")

    def test_lake_selftest(self):
        """The lakes' drawing (snowlook/check.rs): the same bytes on every platform; its copy of PARAMS is this one."""
        ef = snowcover.fast._ef
        self.assertEqual(ef.snowlook_selftest(1, 8, 96), LOOK_SELFTEST)
        self.assertEqual(ef.snowlook_selftest(1, 8, 96, [float(v) for v in snowcover.PARAMS]), LOOK_SELFTEST)
        self.assertNotEqual(ef.snowlook_selftest(2, 8, 96), LOOK_SELFTEST)

    def test_a_teal_lake_takes_no_snow(self):
        """Seneca Lake, 2025-01-28 (tq728): a wide open lake, teal in the photo (G - R 0.094), beside ground half under snow.
        It had the land's white patches."""
        photo = np.clip(np.array((60, 84, 87)) + np.random.default_rng(5).integers(-3, 4, (256, 256, 1)), 0, 255).astype(np.uint8)
        with winter("real") as sc:
            self.addCleanup(sc.set_packs, None)
            for share in (200, 243):
                sc.set_packs(self.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, share)))
                self.s1(sc, 8, 0, cover=4)
                sq = (self.frame, -2000.0, -2000.0, 4000.0)
                out = sc.apply(sc.spec_for_square(*sq, water=False), photo, *sq, np.full((17, 17), 300.0), -2000.0, -2000.0, 250.0)
                self.assertTrue((out <= photo).all(), (share, float((out > photo).mean())))
                self.assertLess(int(out.max()), int(photo.max()), "darker, under a winter sky")

    def test_forest_in_a_pond_s_cell(self):
        """A pond's cell has land too. Green forest in it, and dark forest where little of the cell is water, keep their
        look. Dark grey forest in a cell with more water is drawn as that water, open or frozen (one decision: pack_water),
        so it turns white with its pond: the known limit of 445 m shares."""
        dark, green = (34, 44, 32), (38, 62, 34)

        def drawn(value, colour):
            share = lambda j, i: np.where((j == 0) & (i == 0), value, 0)
            rng = np.random.default_rng(3)
            photo = np.clip(np.array(colour) + rng.integers(-9, 10, (256, 256, 1)), 0, 255).astype(np.uint8)
            return [self.country(sc, share, ice, photo=photo) for ice in ((0, 0), (8, 8))]
        with winter("real") as sc:
            for value, colour in ((140, green), (100, green), (75, green), (75, dark), (30, dark)):
                bare, frozen = drawn(value, colour)
                self.assertTrue((frozen[0] == bare[0]).all(), (value, colour))
                self.assertAlmostEqual(frozen[1](0, 0), frozen[1](0, 8), delta=6, msg="as the forest further off")
            bare, frozen = drawn(140, dark)
            self.assertLess(bare[1](0, 0), 45, "drawn as water when open ...")
            self.assertGreater(frozen[1](0, 0), 170, "... so as ice when frozen")

    def test_s1_rows_without_ice_are_open_lakes(self):
        with winter("real") as sc:
            box = (40.0, -89.0, 40.02, -88.98)
            sigs = {}
            sc.set_packs(self.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, 250)))    # (a wide lake)
            for ice in ((None, None), (0, 0), (0, 8), (8, 0)):
                self.s1(sc, *ice)
                sp = sc.spec_for_box(*box)
                self.assertEqual(sp.field[4].shape, (1, 3, 8))
                self.assertEqual(sp.field[4][0, :, 6:].tolist(), [[v or 0 for v in ice]] * 3)
                sigs[ice] = sp.sig
            self.assertEqual(sigs[None, None], sigs[0, 0], "the snow pack's rows")
            self.assertEqual(len(set(sigs.values())), 3)
            for bad in ((9, 0), (0, 9), (-1, 0)):
                self.s1(sc, *bad)
                with self.assertRaises(ValueError):
                    sc.spec_for_box(*box)
            sc.set_packs(None)

    def test_ice_is_keyed_only_where_a_lake_can_be(self):
        """A coarse texture (no water mask) without a lake in the water share pack reads no lake ice: one key whatever
        the ice; with a lake, a hole in the pack, no pack or a mask, the ice counts. A change of the ice lists the same ones to be
        drawn again, by what each was drawn from (Spec.lakes); with that not known, all (look_changes)."""
        sq = (self.frame, -2000.0, -2000.0, 4000.0)
        near = lambda la, lo: (np.abs(la - PLAINS[0]) < 0.004) & (np.abs(lo - PLAINS[1]) < 0.004)
        packs = {"dry": lambda la, lo: np.full(np.broadcast(la, lo).shape, 40),
                 "lake": lambda la, lo: np.where(near(la, lo), 250, 0),
                 "hole": lambda la, lo: np.where(near(la, lo), 255, 0), "none": None}
        with winter("real") as sc:
            box = sc.box_of(*sq)
            fields = []
            for ice in (0, 8):
                self.s1(sc, ice, ice)
                fields.append(sc.field_for(*box))
            for name, at in packs.items():
                sc.set_packs(None if at is None else self.water_packs(at))
                self.assertTrue(sc.look_changes(*fields, box, False), name)
                sigs, lakes = {True: set(), False: set()}, {True: set(), False: set()}
                for f in fields:
                    sc.set_provider(lambda *_, f=f: f)
                    full = sc.spec_for_square(*sq)
                    for water in (True, False):
                        sp = sc.spec_for_square(*sq, water=water)
                        sigs[water].add(sp.sig)
                        lakes[water].add(sp.lakes)
                    self.assertEqual(sc.without_ice(full).lakes, sp.lakes, name)
                    self.assertEqual(sc.without_ice(full).sig, sc.spec_for_square(*sq, water=False).sig, name)
                self.assertEqual(len(sigs[True]), 2, name)
                self.assertEqual(len(sigs[False]), 1 if name == "dry" else 2, name)
                for water in (True, False):     # (the record is the same whatever the ice, and lists what has another key)
                    self.assertEqual(len(lakes[water]), 1, name)
                    self.assertEqual(sc.look_changes(*fields, box, False, *lakes[water]), len(sigs[water]) == 2, name)
                bare = sc.Field(0.25, uniform=sc.Table(((150, 0, 0, 0, 0, 0, 8, 8),), sc.NO_ROAD, 0))
                self.assertTrue(sc.look_changes(fields[0], bare, box, False), "the snow itself")
            sc.set_packs(None)

    def test_only_a_wide_lake_reads_the_wide_ice(self):
        """With a map mask too: without a wide lake in the pack the wide lakes' share is in no key, and changes no byte."""
        sq = (self.frame, -2000.0, -2000.0, 4000.0)
        img = np.full((256, 256, 3), (30, 40, 60), np.uint8)
        mask = np.full((256, 256), snowcover.WATER_STILL, np.uint8)
        U = np.full((65, 65), 300.0)
        with winter("real") as sc:
            box = sc.box_of(*sq)
            for name, share, wide in (("ponds", 190, False), ("a great lake", 250, True), ("no pack", None, False)):
                sc.set_packs(None if share is None else
                             self.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, share)))
                sigs, fields, pics = set(), [], []
                for ice in ((8, 0), (8, 8)):
                    self.s1(sc, *ice)
                    fields.append(sc.field_for(*box))
                    sp = sc.spec_for_square(*sq)
                    sigs.add(sp.sig)
                    pics.append(sc.look(sp, *sq, U, -2000.0, -2000.0, 4000.0 / 64, None, mask).apply(img).tobytes())
                self.assertEqual((len(sigs), len(set(pics))), (2, 2) if wide else (1, 1), name)
                self.assertEqual(sc.look_changes(*fields, box, True, sp.lakes), wide, name)
                self.assertTrue(sc.look_changes(*fields, box, True), name)      # (its record not known: all the ice)
            sc.set_packs(None)

    def test_ice_out_of_reach_is_not_keyed(self):
        """A town at 1,500 m under a cell's heights at 2,900 m: their lakes' ice is in none of its keys and makes no
        photo again, with a map mask too; a row it reaches does; the picture is the whole table's, byte for byte."""
        sq = (self.frame, -2000.0, -2000.0, 4000.0)
        img = np.full((256, 256, 3), (30, 40, 60), np.uint8)
        mask = np.full((256, 256), snowcover.WATER_STILL, np.uint8)
        zs = range(1350, 3001, 150)
        with winter("real") as sc:
            box = sc.box_of(*sq)
            cell = (int((PLAINS[1] + 180) / 0.25), int((90 - PLAINS[0]) / 0.25))
            near = np.array([1480, 1520, 1600], np.int32), *(np.array([int(v * 1e5)] * 3, np.int32) for v in PLAINS)
            far = np.array([2900], np.int32), np.array([int((PLAINS[0] + 0.1) * 1e5)], np.int32), \
                np.array([int(PLAINS[1] * 1e5)], np.int32)
            both = tuple(np.concatenate(v) for v in zip(near, far))
            low = lambda z: 2 if z < 1500 else 4 if z <= 1800 else 6 if z < 2000 else 7
            def state(ice, ground):
                rows = tuple((z, 8, 4, 8, 4, 0, ice(z), 0) for z in zs)
                cells = {(cell[0] + i, cell[1] + j): sc.Table(rows, sc.NO_ROAD, 0) for i in (-1, 0, 1) for j in (-1, 0, 1)}
                f = sc.Field(0.25, cells=cells, ground=None if ground is None else {k: ground for k in cells})
                sc.set_provider(lambda *_: f)
                return f, sc.spec_for_square(*sq)
            a, b = state(low, both), state(lambda z: 8 if z > 2000 else low(z), both)
            self.assertEqual(a[0].lake_heights(*box), (1180, 1900))
            self.assertEqual(a[1].sig, b[1].sig)
            self.assertFalse(sc.look_changes(a[0], b[0], box, False))
            c = state(lambda z: 8 if z == 1650 else low(z), both)
            self.assertNotEqual(a[1].sig, c[1].sig)
            self.assertTrue(sc.look_changes(a[0], c[0], box, False))
            # the ground not known (a cell not loaded, the south): every row counts; the sea has none
            whole = state(low, None)
            self.assertNotEqual(whole[1].sig, a[1].sig)
            self.assertTrue(sc.look_changes(whole[0], state(lambda z: 8 if z > 2000 else low(z), None)[0], box, False))
            self.assertIsNone(state(low, ())[0].lake_heights(*box))
            U = np.linspace(1480.0, 1600.0, 65)[None, :].repeat(65, 0)
            pic = lambda sp: sc.look(sp, *sq, U, -2000.0, -2000.0, 4000.0 / 64, None, mask).apply(img)
            self.assertTrue((pic(a[1]) == pic(whole[1])).all())
            self.assertFalse((pic(a[1]) == pic(c[1])).all())

    def test_a_dry_texture_is_the_same_with_any_ice(self):
        """... and its bytes are: blue water in the photo, all four specs."""
        sq = (self.frame, -2000.0, -2000.0, 4000.0)
        img = np.zeros((256, 256, 3), np.uint8)
        img[:128], img[128:] = (30, 40, 60), (110, 120, 80)
        U = np.full((65, 65), 300.0)
        with winter("real") as sc:
            sc.set_packs(self.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, 74)))  # (just no lake)
            pics = []
            for ice in (0, 8):
                self.s1(sc, ice, ice)
                for water in (True, False):
                    sp = sc.spec_for_square(*sq, water=water)
                    self.assertTrue(sp.dry)
                    pics.append(sc.look(sp, *sq, U, -2000.0, -2000.0, 4000.0 / 64).apply(img))
            sc.set_packs(None)
        self.assertTrue((pics[0] != img).any())
        for p in pics[1:]:
            self.assertTrue((p == pics[0]).all())

    def test_winter_packs(self):
        """The winter packs (winterpacks.py) in place of the fallbacks: the leaf type's evergreen share decides a crown
        (a taiga cell the pack calls deciduous: light bare crowns), JRC's water share keeps a narrow water body open
        whatever its photo colour; their versions are in the spec's key and their credits named."""
        import winterpacks
        crowns = np.zeros((256, 256, 3), np.uint8)
        crowns[...] = (24, 40, 30)
        muddy = np.zeros_like(crowns)
        muddy[...] = (92, 85, 82)       # (a muddy river in the USGS mosaic: grey-brown, not blue)
        taiga = geodesy.EnuFrame(62.0, 26.0)

        class Packs:
            def __init__(self, ever, water, version="v1-0000000000000001"):
                self.ever, self.water_v, self.version = ever, water, version

            def versions(self):
                return {"leaftype": self.version, "watershare": self.version}

            def leaf_grid(self):
                return winterpacks.LeafGrid(np.full((3600, 7200), self.ever, np.uint8),
                                            np.full((3600, 7200), 200, np.uint8), 0.05, -180.0, 90.0, 250)

            def water_grid(self, south, west, north, east):
                j0, i0, rows, cols = pack_cells(south, west, north, east)
                v = np.zeros((rows, cols), np.uint8)
                v[:, cols // 2] = self.water_v       # (a river one cell wide, ~210 m here, down the middle)
                return winterpacks.WaterGrid(v, 90.0 - j0 / 250, i0 / 250 - 180.0, 1 / 250, 250, 255)
        with winter("heavy") as sc:
            sp0 = sc.spec_for_square(taiga, -500, -500, 1000.0)
            look0 = sc.look(sp0, taiga, -500, -500, 1000.0, np.full((65, 65), 150.0), -500, -500, 1000 / 64)
            dark = float(look0.apply(crowns)[..., 0].mean())
            try:
                sc.set_packs(Packs(0, 250))
                sp = sc.spec_for_square(taiga, -500, -500, 1000.0)
                self.assertEqual(set(sp.credits), {"land:esa-cci-lc", "land:jrc-gsw"})
                self.assertNotEqual(sp.sig, sp0.sig, "the packs are in the key")
                sl = sc.look(sp, taiga, -500, -500, 1000.0, np.full((65, 65), 150.0), -500, -500, 1000 / 64)
                light = float(sl.apply(crowns)[..., 0].mean())
                self.assertGreater(light, dark + 40, f"the pack's deciduous taiga: {light:.0f} against {dark:.0f}")
                out = sl.apply(muddy).astype(int)
                col = int(np.argmin(out[:, :, 0].mean(axis=0)))
                self.assertLess(out[:, col, 0].mean(), 92, "the river stays open (darker under a winter sky)")
                self.assertTrue(80 < col < 176, col)
                self.assertGreater(out[:, :40, 0].mean(), 180, "the ground beside it white")
                sc.set_packs(Packs(0, 250, "v2-0000000000000002"))
                self.assertNotEqual(sc.spec_for_square(taiga, -500, -500, 1000.0).sig, sp.sig, "another version")
            finally:
                sc.set_packs(None)

    def test_no_seam(self):
        """A block photo and a far tile over the same ground: their snow agrees where they overlap (one function of
        the world point; planar heights, which both grids hold exactly)."""
        with winter("real") as sc:
            self.table(sc, ((100, 0, 0, 0), (400, 8, 3, 0)))

            def plane(x0, size, n):
                xs = x0 + np.arange(n) * (size / (n - 1))
                return 150.0 + 0.1 * xs[None, :] + 0.15 * xs[:, None] + 0.0 * xs[:, None]
            # block: [-500, 500]^2 at 65 nodes; far tile: [-500, 3500]^2 at 33 nodes, the block its south-west corner
            sp_b = sc.spec_for_square(self.frame, -500, -500, 1000)
            sp_f = sc.spec_for_square(self.frame, -500, -500, 4000)
            b = sc.look(sp_b, self.frame, -500, -500, 1000, plane(-500, 1000, 65), -500, -500, 1000 / 64)
            f = sc.look(sp_f, self.frame, -500, -500, 4000, plane(-500, 4000, 33), -500, -500, 4000 / 32)
            pts = np.linspace(-490, 490, 15)
            xs, ys = np.meshgrid(pts, pts)
            cb, _ = b.sample(xs.ravel(), ys.ravel())
            cf, _ = f.sample(xs.ravel(), ys.ravel())
            self.assertLessEqual(int(np.abs(cb.astype(int) - cf.astype(int)).max()), 2)
            # the same texels (the far tile's 4 m texel grid over the block's corner): the same colours
            g = np.zeros((1000, 1000, 3), np.uint8)
            g[...] = (90, 110, 70)
            ob = b.apply(g[::4, ::4].copy())
            of = f.apply(np.ascontiguousarray(np.tile(g[:1, :1], (1000, 1000, 1))))
            self.assertIsNotNone(ob)
            self.assertLessEqual(int(np.abs(ob.astype(int) - of[750:, :250].astype(int)).max()), 3)


class IslandTest(unittest.TestCase):
    """Woods in a frozen lake (snowlook.rs wood), through the spec, the DEM's sampler and the look: the made-up lake is
    flat at 100 m, 9 km wide, with a round wooded island 12 m high in it."""
    R = 350.0           # (the island's radius, m)

    def setUp(self):
        self.frame = geodesy.EnuFrame(*PLAINS)
        self.asked = []

    def out(self, la, lo):
        """Metres from the island's middle."""
        return np.hypot((np.asarray(la) - PLAINS[0]) * 111035.0, (np.asarray(lo) - PLAINS[1]) * 85394.0)

    def heights(self, la, lo, zoom):
        self.asked.append((np.shape(la), zoom))
        d = self.out(la, lo)
        return 100.0 + 12.0 * np.clip((self.R - d) / 60.0, 0.0, 1.0) * (1.0 - 0.4 * np.minimum(d / self.R, 1.0))

    def drawn(self, sc, x0, y0, size, px, heights, ice=8, mask=None, share=240, wide=None):
        """The texture over [x0, y0; size] of the frozen lake: its brightness, how far each texel is from the island. ice:
        the small lakes', and the wide ones' without `wide`; None: as the winter in force has it."""
        self.addCleanup(sc.set_packs, None)
        sc.set_packs(LookTest.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, share)))
        if ice is not None:
            LookTest.s1(self, sc, ice, ice if wide is None else wide)
        t = (np.arange(px) + 0.5) * size / px
        d = np.hypot(*np.meshgrid(x0 + t, y0 + size - t))
        photo = np.where((d < self.R)[..., None], (30, 41, 38), (36, 42, 52)).astype(np.uint8)
        sp = sc.spec_for_square(self.frame, x0, y0, size, water=mask is not None)
        got = sc.apply(sp, photo, self.frame, x0, y0, size, np.full((17, 17), 100.0), x0, y0, size / 16, None, mask, heights)
        return got.astype(int).sum(2) / 3.0, d

    def test_a_wooded_island_stays_wood(self):
        with winter("real") as sc:
            for size, px in ((3000.0, 256), (2000.0, 512), (8000.0, 512)):
                a, d = self.drawn(sc, -size / 2, -size / 2, size, px, self.heights)
                b, _ = self.drawn(sc, -size / 2, -size / 2, size, px, None)
                inside, ice = d < self.R - 70.0, (d > self.R + 40.0) & (d < size / 2)
                self.assertGreater(b[inside].min(), 150, "white with its lake when no heights tell it")
                self.assertLess(a[inside].max(), 130, (size, px))
                land, _ = self.drawn(sc, -size / 2, -size / 2, size, px, None, mask=np.zeros((px, px), np.uint8))
                self.assertLess(np.abs(a - land)[inside].max(), 3, "as any wood with this snow")
                self.assertGreater(a[ice].min(), 150, "the lake's own ice")
                self.assertTrue((a[ice] == b[ice]).all(), "the ice round it as it was")

    def test_the_ground_read_for_it(self):
        """Close enough together to tell a shore from the lake, past all its texels, no finer than its size asks; none for a
        tile too wide to show it. The DEM's zoom is the tile's own."""
        with winter("real") as sc:
            for x0, size, step, gutter in ((100.0, 1000.0, 31.25, 0.0), (100.0, 6000.0, 46.875, 180.0), (0.0, 20000.0, 78.125, 300.0)):
                self.asked.clear()
                h, x, y, d = sc.lake_ground(self.frame, (x0 - gutter, -900.0 - gutter, size + 2 * gutter), (x0, -900.0, size),
                                            self.heights)
                self.assertEqual((d, h.shape[0]), (step, h.shape[1]))
                self.assertEqual((h.shape[0] - 1) * step, size + 2.0 * (x0 - x))
                self.assertEqual(x0 - x, -900.0 - y)
                # (a texel in the gutter's corner has all its ground round it, and a node more for the blend)
                self.assertTrue(gutter + 235.0 + step <= x0 - x < gutter + 235.0 + 2 * step, (x0 - x, gutter, step))
                self.assertEqual(self.asked, [(h.shape, 13 if size == 1000.0 else 10)])
            self.assertIsNone(sc.lake_ground(self.frame, (0.0, 0.0, 26000.0), (0.0, 0.0, 26000.0), self.heights))
            # (the sizes of global tiles: their spacing is a DEM pixel's, and rounds to either side of it)
            for z in (10, 11, 12, 13, 14):
                self.asked.clear()
                for lat in np.arange(61.0, 63.0, 0.13):
                    size = 40075016.686 / 2 ** z * np.cos(np.radians(lat))
                    for off in (-1e-4, 0.0, 1e-4):
                        sq = (-size / 2, -size / 2, size)
                        sc.lake_ground(geodesy.EnuFrame(lat + off, 28.0), sq, sq, self.heights)
                self.assertEqual(len({zoom for _, zoom in self.asked}), 1, z)

    def test_the_padding_of_the_ground(self):
        """snowcover.ground_pad: the lowest ground of the outermost texel (snowlook.rs: whole nodes within 235 m of the node
        beside it) is inside, whatever the gutter and the step."""
        for step in (16.0, 31.25, 46.875, 60.0, 78.125, 99.0):
            for gutter in (0.0, 8.5, 60.0, 240.0, 1033.0):
                pad = snowcover.ground_pad(gutter, step)
                node = np.floor(-gutter / step)                 # (the blend's outer node of a texel in the corner)
                self.assertGreaterEqual(node - round(235.0 / step), -pad, (step, gutter))
                self.assertLess(pad * step, gutter + 235.0 + 2.0 * step + 1e-9)

    def test_neighbours_read_the_same_ground(self):
        """Round 6's review: a tile's heights and its neighbour's were half a node apart (halved from the guttered square). On
        the strip both textures cover, the nodes are the same floats, and so are their heights."""
        import imagery
        with winter("real") as sc:
            for size, px in ((256.0, 256), (256.0, 512), (512.0, 512), (1024.0, 1024), (4096.0, 512)):
                for i, j in ((-1, 3), (0, -2), (7, 0)):
                    got = []
                    for k in ((i, j), (i + 1, j), (i, j + 1)):
                        foot = (k[0] * size, k[1] * size, size)
                        h, x, y, d = sc.lake_ground(self.frame, imagery.gutter_square(*foot, px), foot, self.heights)
                        got.append({(x + a * d, y + b * d): v for (b, a), v in np.ndenumerate(h)})
                    for other in got[1:]:
                        both = set(got[0]) & set(other)
                        # (all of the strip each reads past its own square)
                        self.assertGreaterEqual(len(both), 2 * (235.0 // d) * (size // d), (size, px))
                        self.assertTrue(all(got[0][q] == other[q] for q in both))
                    self.assertEqual(len({zoom for _, zoom in self.asked}), 1)
                    self.asked.clear()

    def test_a_moved_block_reads_the_same_ground(self):
        """A terrain block's rock and snow are drawn with a height grid of 8 m that goes past its photo (rockface.block_axes,
        with the generated ground). The ground its lakes' woods are told by is on the nodes of the photo's own square, which moves
        by whole ones: halved from the wider grid the nodes were 32.25 m apart, and other ones in each photo."""
        import earthd
        import heightmap
        import rockface
        made, step = snowcover.lake_ground, heightmap.GRID_BY_M[1024.0]
        with winter("real") as sc:
            sc.set_packs(LookTest.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, 240)))
            self.addCleanup(sc.set_packs, None)
            LookTest.s1(self, sc, 8, 8)
            for generated in (True, False):
                got = []
                keep = lambda *a: got.append(made(*a)) or got[-1]
                for cx, cy in ((0.0, 0.0), (step, 0.0), (-step, step)):
                    x0, y0 = (c - 512.0 - earthd.BASE_SHIFT_M for c in (cx, cy))
                    xs, ys, d = rockface.block_axes(x0, y0, 1024.0, generated)
                    sp = sc.spec_for_square(self.frame, x0, y0, 1024.0)
                    with mock.patch.object(sc, "lake_ground", keep):
                        self.assertIsNotNone(sc.look(sp, self.frame, x0, y0, 1024.0, np.full((len(ys), len(xs)), 100.0),
                                                     xs[0], ys[0], d, heights=self.heights))
                nodes = [{(x + a * d, y + b * d): v for (b, a), v in np.ndenumerate(h)} for h, x, y, d in got]
                self.assertEqual([g[3] for g in got], [32.0] * 3, generated)
                for other in nodes[1:]:
                    both = set(nodes[0]) & set(other)
                    self.assertGreater(len(both), 0.6 * len(nodes[0]), generated)
                    self.assertTrue(all(nodes[0][q] == other[q] for q in both))

    def test_one_zoom_of_heights_a_frame(self):
        """... and from one zoom of the DEM: where the latitude at which it steps runs between two tiles of a frame, both have
        the frame's own."""
        import dem
        size = 4096.0
        zoom = lambda lat: dem.zoom_for(lat, 1.25 * size / 128, snowcover.WOOD_ZOOM_MAX)
        step = min((k * 0.01 for k in range(3000, 7500)), key=lambda lat: (zoom(lat + 0.01) == zoom(lat), lat))
        for lat0 in (step - 0.02, step + 0.03):
            frame = geodesy.EnuFrame(lat0, PLAINS[1])
            self.asked.clear()
            for j in (-3, -1, 0, 2):
                foot = (0.0, j * size, size)
                snowcover.lake_ground(frame, foot, foot, self.heights)
            self.assertEqual({z for _, z in self.asked}, {zoom(lat0)})
        self.assertNotEqual(zoom(step - 0.02), zoom(step + 0.03))

    def test_no_heights_for_a_dry_texture(self):
        """Round 6's review: a pond past the texture made it read heights, whose failure kept a dry texture from being kept."""
        def fails(*_):
            raise OSError("no tile")
        photo = np.full((64, 64, 3), (36, 42, 52), np.uint8)

        def drawn(sc, frame, half, share, ice):
            sc.set_packs(LookTest.water_packs(lambda la, lo: share(*np.broadcast_arrays(
                np.floor((90.0 - la) * 250 + 1e-6).astype(int), np.floor((lo + 180.0) * 250 + 1e-6).astype(int)))))
            self.addCleanup(sc.set_packs, None)
            if ice is not None:
                LookTest.s1(self, sc, *ice)
            sq = (frame, -half, -half, 2 * half)
            sp = sc.spec_for_square(*sq, water=False)
            with revisit.scope() as b:
                sc.apply(sp, photo, *sq, np.full((17, 17), 100.0), -half, -half, half / 8, heights=fails)
            return sp, b.complete
        with winter("heavy") as sc:
            # (a 256 m square, and one pond of 240 three columns east of its cell)
            frame = geodesy.EnuFrame(50.002, 0.002)
            cell = (int((90.0 - 50.002) * 250), int(180.002 * 250))
            sp, kept = drawn(sc, frame, 128.0, lambda j, i: np.where((j == cell[0]) & (i == cell[1] + 3), 240, 0), None)
            self.assertEqual((sp.dry, sp.woods, kept), (True, False, True))
            sp, kept = drawn(sc, frame, 128.0, lambda j, i: np.where((j == cell[0]) & (i == cell[1]), 240, 0), None)
            self.assertEqual((sp.dry, sp.woods, kept), (False, True, False), "the pond in it")
            sp, kept = drawn(sc, frame, 3000.0, lambda j, i: np.full(j.shape, 255), None)
            self.assertEqual((sp.woods, kept), (False, True), "the open sea")
        with winter("real") as sc:
            # (a great lake, frozen or open: its islands are told from it either way)
            for ice in ((8, 0), (0, 8), (0, 0)):
                sp, kept = drawn(sc, self.frame, 1500.0, lambda j, i: np.full(j.shape, 240), ice)
                self.assertEqual((sp.woods, kept), (True, False), ice)

    def test_an_open_lake_s_island(self):
        """The lake open: dark water, and the island's wood with the land's snow."""
        with winter("real") as sc:
            for share in (180, 243):
                a, d = self.drawn(sc, -1500.0, -1500.0, 3000.0, 256, self.heights, ice=0, share=share)
                land, _ = self.drawn(sc, -1500.0, -1500.0, 3000.0, 256, None, ice=0, share=share,
                                     mask=np.zeros((256, 256), np.uint8))
                inside, lake = d < self.R - 70.0, (d > self.R + 40.0) & (d < 1500.0)
                self.assertLess(np.abs(a - land)[inside].max(), 3, "as any wood with this snow")
                self.assertLess(a[lake].max(), 45)

    def test_read_only_for_a_lake(self):
        with winter("real") as sc:
            sq = (-1500.0, -1500.0, 3000.0, 128)
            self.drawn(sc, *sq, self.heights, ice=0)
            self.assertEqual(len(self.asked), 1, "an open lake has islands too")
            self.asked.clear()
            self.drawn(sc, *sq, self.heights, mask=np.full((128, 128), 2, np.uint8))
            self.assertEqual(self.asked, [])
            self.drawn(sc, *sq, self.heights)
            self.assertEqual(len(self.asked), 1)
            self.asked.clear()
            sc.set_packs(LookTest.water_packs(lambda la, lo: np.zeros(np.broadcast(la, lo).shape)))
            LookTest.s1(self, sc, 8, 8)
            sp = sc.spec_for_square(self.frame, *sq[:3], water=False)
            sc.apply(sp, np.zeros((128, 128, 3), np.uint8), self.frame, *sq[:3], np.zeros((17, 17)), *sq[:2], 187.5,
                     heights=self.heights)
            self.assertEqual(self.asked, [], "no lake")
            # (whatever the ice of a wide lake and of a small one: once)
            for share, small, wide in ((240, 8, 0), (240, 0, 8), (180, 8, 0), (180, 0, 8)):
                self.asked.clear()
                self.drawn(sc, *sq, self.heights, ice=small, wide=wide, share=share)
                self.assertEqual(len(self.asked), 1, (share, small, wide))
        with winter("heavy") as sc:
            self.asked.clear()
            self.drawn(sc, *sq, self.heights, ice=None, share=255)
            self.assertEqual(self.asked, [], "the open sea under a preset's ice")

    def test_a_preset_s_and_a_reported_ice_are_ice(self):
        """Tables without the S1 states' own lake columns (a preset's, W2's) say their ice in the counts."""
        sq = (-1500.0, -1500.0, 3000.0, 128)
        with winter("heavy") as sc:
            a, d = self.drawn(sc, *sq, self.heights, ice=None)
            self.assertEqual(len(self.asked), 1)
            self.assertLess(a[d < self.R - 70.0].max(), 130, "the island's wood")
            self.assertGreater(a[(d > self.R + 40.0) & (d < 1500.0)].min(), 150, "its lake is frozen")
        with winter("real") as sc:
            for ice in (0, 8):
                self.asked.clear()
                sc.set_provider(lambda *_: sc.Field(0.1, uniform=sc.Table(((0, 8, 4, 0),), sc.NO_ROAD, ice)))
                self.drawn(sc, *sq, self.heights, ice=None)
                self.assertEqual(len(self.asked), 1, ice)

    def test_the_ground_is_its_height_above_the_sea(self):
        """... not the frame's z, which falls away with the earth's curve: 15 m in 14 km, more than an island is high."""
        with winter("real") as sc:
            sq = (-10000.0, -10000.0, 20000.0)
            h = sc.lake_ground(self.frame, sq, sq, lambda la, lo, zoom: np.full(np.shape(la), 100.0))[0]
            self.assertLess(np.abs(h - 100.0).max(), 1e-6)

    def test_neighbours_agree_on_an_island(self):
        """An island on the edge of two textures, and in one across that edge."""
        with winter("real") as sc:
            west, _ = self.drawn(sc, -2000.0, -1000.0, 2000.0, 256, self.heights)
            east, d = self.drawn(sc, 0.0, -1000.0, 2000.0, 256, self.heights)
            both, _ = self.drawn(sc, -1000.0, -1000.0, 2000.0, 256, self.heights)
            two = np.hstack((west[:, 128:], east[:, :128]))
            wood = np.hypot(*np.meshgrid(*[np.abs(np.arange(256) - 127.5) * 7.8125] * 2)) < self.R - 70.0
            self.assertLess(two[wood].max(), 130)
            self.assertLess((np.abs(two - both) > 12).mean(), 0.01)
            self.assertLess(np.abs(west[:, -1] - east[:, 0]).max(), 40, "no step at the edge")

    def test_every_render_hands_its_dem_on(self):
        """Each texture's snow in the server and its workers is made with the DEM's sampler (without it the woods are white)."""
        import ast
        import blockworker
        import earthd
        asked = []
        for mod in (blockworker, earthd):
            for n in ast.walk(ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))):
                if isinstance(n, ast.Call) and getattr(n.func, "attr", "") in ("look_from_rock", "apply_kept"):
                    last = ast.unparse((n.args + [k.value for k in n.keywords])[-1])
                    self.assertTrue(last == "heights" or ".sampler(" in last, (mod.__name__, n.lineno, last))
                    asked.append(mod.__name__)
        self.assertEqual((asked.count("blockworker"), asked.count("earthd")), (4, 3))
        # (and the sheets it is judged by)
        sheet = Path(earthd.__file__).resolve().parents[1] / "tools" / "snowsheet.py"
        calls = [n for n in ast.walk(ast.parse(sheet.read_text(encoding="utf-8")))
                 if isinstance(n, ast.Call) and ast.unparse(n.func) == "snowcover.apply"]
        self.assertEqual([ast.unparse(n.args[-1]) for n in calls], ["dem.sample"])

    def test_unread_heights_are_asked_again(self):
        """Heights that cannot be had: the island white with the lake, and the texture is not kept."""
        def fails(*_):
            raise OSError("no tile")
        with winter("real") as sc:
            with mock.patch.object(revisit, "fault") as fault:
                a, _ = self.drawn(sc, -1500.0, -1500.0, 3000.0, 128, fails)
            fault.assert_called_once_with(here=True)
            b, _ = self.drawn(sc, -1500.0, -1500.0, 3000.0, 128, None)
            self.assertTrue((a == b).all())


class SlowDem:
    """A DEM whose heights (LakeWoods' island) are there at once from `there` on; before, only for who waits."""
    def __init__(self, heights, there=False, error=None):
        self.heights, self.there, self.error, self.asked = heights, there, error, []

    def sample(self, la, lo, zoom, cached_only=False):
        self.asked.append(cached_only)
        if not cached_only and self.error is not None:
            raise self.error
        h = self.heights(la, lo, zoom)
        return h if self.there or not cached_only else np.where(np.arange(h.size).reshape(h.shape) == h.size - 1, np.nan, h)


class GroundThereTest(unittest.TestCase):
    """The heights round a lake (snowcover.with_ground, Server.snow_ground): in the texture's key (Codex O2); never waited for,
    and a texture drawn without them is drawn again once they are there (Codex O3)."""
    SQ = (-1500.0, -1500.0, 3000.0)

    def setUp(self):
        import earthd
        self.S, self.earthd = earthd.Server, earthd
        self.frame = geodesy.EnuFrame(*PLAINS)
        self.heights = lambda la, lo, zoom: 100.0 + 12.0 * (np.hypot(
            (np.asarray(la) - PLAINS[0]) * 111035.0, (np.asarray(lo) - PLAINS[1]) * 85394.0) < 350.0)
        import snowcover as sc
        sc._held.clear()

    def lake(self, sc, share=240, ice=8):
        sc.set_provider(lambda *_: sc.Field(0.1, uniform=sc.Table(((0, 8, 4, 0),), sc.NO_ROAD, ice)))
        sc.set_packs(LookTest.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, share)))
        self.addCleanup(sc.set_packs, None)

    def test_the_key_names_the_dem_where_it_is_read(self):
        import mapdata
        with winter("real") as sc:
            def sig(size, share, dem):
                self.lake(sc, share)
                with mock.patch.object(mapdata, "dem_identity", lambda: [dem]):
                    sp = sc.spec_for_square(self.frame, -size / 2, -size / 2, size)
                    return sp.woods, sp.sig, sc.without_roads(sp).sig
            for size, share, read in ((3000.0, 240, True), (1024.0, 240, True), (3000.0, 0, False), (40000.0, 240, False)):
                with self.subTest(size=size, share=share):
                    a, b = sig(size, share, "a"), sig(size, share, "b")
                    self.assertEqual((a[0], a[1] != b[1], a[2] != b[2]), (read,) * 3)
                    self.assertEqual(sc.wood_step(size) is None, size > 25600)

    def test_a_global_tile_s_key_names_it(self):
        import farfield
        import mapdata
        x, y = int((PLAINS[1] + 180.0) / 360.0 * 8192), 3000
        tile = farfield.GTile(13, x, y, 0, (0.0,) * 12, 3500.0)
        srv = SimpleNamespace(tile_where=lambda a, t: self.S.tile_where(None, a, t))
        with winter("real") as sc, mock.patch.object(self.earthd, "snowcovermod", sc):
            self.lake(sc)
            got = []
            for dem in "aab":
                with mock.patch.object(mapdata, "dem_identity", lambda: [dem]):
                    got.append(self.S.far_snow(srv, None, tile, 256).sig)
        self.assertTrue(got[0] == got[1] != got[2])

    def test_never_waited_for(self):
        """Not there: at once a short spec, drawn by the photo's rule and not kept; there: the island's wood is land."""
        photo = np.full((128, 128, 3), (36, 60, 34), np.uint8)
        with winter("real") as sc:
            self.lake(sc)
            sp = sc.spec_for_square(self.frame, *self.SQ)

            def draw(dem):
                got = sc.with_ground(sp, self.frame, self.SQ, self.SQ, dem)
                with revisit.scope() as b:
                    look = sc.look(got, self.frame, *self.SQ, np.full((17, 17), 100.0), *self.SQ[:2], self.SQ[2] / 16,
                                   heights=sc.sampler(SimpleNamespace(dem=dem)))
                return got, look.apply(photo), b.complete
            slow, fast_ = SlowDem(self.heights, error=OSError("no tile")), SlowDem(self.heights, there=True)
            short, white, kept = draw(slow)
            self.assertEqual((short.short, short.ground, kept, sc.drawn(short).short), (True, None, False, True))
            self.assertEqual(set(slow.asked), {True}, "nothing waits for the heights")
            whole, wood, kept = draw(fast_)
            self.assertEqual((whole.short, kept, whole.sig, short.sig), (False, True, sp.sig, sp.sig))
            self.assertEqual(fast_.asked, [True], "read once: the spec carries them")
            self.assertTrue(np.isfinite(whole.ground[0]).all())
            self.assertLess(int(wood[60:68, 60:68].max()), int(white[60:68, 60:68].min()) - 60)
            # (a stand-in for a failed download is no ground)
            fault = SimpleNamespace(sample=lambda *a, **k: (revisit.fault(here=True), self.heights(*a))[1])
            self.assertTrue(sc.with_ground(sp, self.frame, self.SQ, self.SQ, fault).short)

    def test_drawn_again_once_they_are_there(self):
        """The server's probe: soon after, by who may wait; it lists the texture once, and not while they do not come."""
        S, now = self.S, [1000.0]
        tile = SimpleNamespace(key=(5, 0, 0), level=5, size=3000.0, bbox=(-1500.0, -1500.0, 1500.0, 1500.0))
        anchor, ck = SimpleNamespace(frame=self.frame, id=1), (1, "5_0_0")

        def at_once(_pool, fn, *a):
            from concurrent.futures import Future
            f = Future()
            f.set_result(fn(*a))
            return f
        dem = SlowDem(self.heights, error=OSError("no tile"))
        srv = SimpleNamespace(dem=dem, tiles={}, anchors={1: anchor}, photo_shown={}, layout=SimpleNamespace(block=1024),
                              loop=SimpleNamespace(is_closed=lambda: False, run_in_executor=at_once),
                              tile_where=lambda a, t: (a.frame, -1500.0, -1500.0, 3000.0), _retex_pump=lambda: None)
        listed = []
        with winter("real") as sc, mock.patch.object(self.earthd, "snowcovermod", sc), \
                mock.patch.object(self.earthd.time, "monotonic", lambda: now[0]), \
                mock.patch.object(S, "_snow_draws_roads", lambda *_: False), \
                mock.patch.object(S, "_snow_draws_water", lambda *_: False), \
                mock.patch.object(S, "far_stale", lambda s, ck, *a, **k: listed.append(ck)):
            self.lake(sc)

            def render():
                snow = S.far_snow(srv, anchor, tile, 128)
                snow = S.snow_ground(srv, snow, self.frame, self.SQ, 128)
                srv.tiles[ck] = SimpleNamespace(tile=tile, tex_px=128, snow_drawn=sc.drawn(snow))
                return snow
            self.assertTrue(render().short)
            looks = []
            for _ in range(400):            # (they never come: 400 s)
                n = len(dem.asked)
                S.snow_short_probe(srv)
                if len(dem.asked) > n:
                    looks.append(now[0] - 1000.0)
                now[0] += 1.0
            self.assertEqual((listed, looks[0]), ([], 5.0))
            gaps = np.diff(looks)
            self.assertTrue(gaps.min() >= 5.0 and gaps.max() <= 61.0 and len(looks) < 12, looks)
            dem.error = None
            for _ in range(70):
                S.snow_short_probe(srv)
                now[0] += 1.0
            self.assertEqual(listed, [ck], "listed once")
            # (and its render has them, also where the DEM forgot them meanwhile)
            self.assertFalse(render().short)
            for _ in range(700):
                S.snow_short_probe(srv)
                now[0] += 1.0
            self.assertEqual(listed, [ck])

    def test_every_render_in_the_server_reads_them_first(self):
        """Each texture's spec (its key's) is given its ground before it is drawn or handed to a worker."""
        import ast
        tree = ast.parse(Path(self.earthd.__file__).read_text(encoding="utf-8"))
        got = {}
        for f in ast.walk(tree):
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = {n.attr for n in ast.walk(f) if isinstance(n, ast.Attribute)}
                if names & {"base_ground", "snow_ground"} and f.name not in ("base_ground", "snow_short_probe"):
                    got[f.name] = sorted(names & {"base_ground", "snow_ground"})
        self.assertEqual(sorted(sum(got.values(), [])), ["base_ground", "base_ground", "snow_ground", "snow_ground"], got)


class GlobalTileTest(unittest.TestCase):
    """A global far tile's snow is one for every anchor, and the server's is its worker's."""

    def tiles(self):
        import farfield
        x = int((28.0 + 180.0) / 360.0 * 8192)
        for z, tx, ty in ((13, x, 2277), (12, x // 2, 1138), (10, x // 8, 284), (14, 3000, 5900), (9, 300, 200)):
            lat, lon = farfield.global_frame_ll(z, tx, ty)
            for off in (-1.5, 0.0, 0.7):    # (degrees of latitude from the tile to the anchor)
                sizes = np.linalg.norm(np.diff(np.vstack([q := self.quad(lat + off, lon, tx, ty, z), q[:1]]), axis=0), axis=1)
                yield farfield.GTile(z, tx, ty, 0, tuple(q.ravel()), float(sizes.mean())), geodesy.EnuFrame(lat + off, lon)

    @staticmethod
    def quad(lat, lon, x, y, z):
        import geotiles
        return np.asarray(geotiles.quad(geodesy.EnuFrame(lat, lon), x, y, z), np.float64)

    def test_its_size_is_its_own(self):
        import earthd
        seen, moved = {}, 0
        for tile, frame in self.tiles():
            _, x0, y0, size = earthd.Server.tile_where(None, SimpleNamespace(frame=frame), tile)
            self.assertEqual((x0, y0), (-size / 2, -size / 2))
            self.assertEqual(seen.setdefault(tile.key, size), size, "the same from every anchor")
            moved += tile.size != size
            n = 8
            mesh = snowcover.fast._ef.far_global_mesh(tile.z, tile.x, tile.y, np.zeros((n + 1, n + 1)),
                                                      np.zeros((2 * n + 1, 2 * n + 1)), 0.0)
            self.assertEqual(mesh[9], size, "its worker's: the size its mesh is built with")
        self.assertGreater(moved, 8, "the anchor's measure of it is another")

    def test_one_snow_for_every_anchor(self):
        """Server.far_snow of the same global tile from two anchors, and what its look is made of: the same."""
        import earthd
        import farfield
        import imagery
        import rockface
        packs = LookTest.water_packs(lambda la, lo: np.where(np.sin(la * 900.0) * np.sin(lo * 700.0) > 0.2, 230, 0))
        with winter("heavy") as sc:
            sc.set_packs(packs)
            self.addCleanup(sc.set_packs, None)
            for z, x, y in ((8, 128, 75), (10, 591, 284), (13, 4733, 2277)):
                lat, lon = farfield.global_frame_ll(z, x, y)
                got = []
                for off in (0.0, 0.7):
                    quad = self.quad(lat + off, lon, x, y, z)
                    side = float(np.linalg.norm(np.diff(np.vstack([quad, quad[:1]]), axis=0), axis=1).mean())
                    tile = farfield.GTile(z, x, y, 0, tuple(quad.ravel()), side)
                    anchor = SimpleNamespace(frame=geodesy.EnuFrame(lat + off, lon))
                    server = SimpleNamespace(tile_where=lambda a, t: earthd.Server.tile_where(None, a, t))
                    with mock.patch.object(earthd, "snowcovermod", sc):
                        spec = earthd.Server.far_snow(server, anchor, tile, 256)
                    rock = rockface.tile_inputs(*server.tile_where(anchor, tile), 256, np.zeros((33, 33)))
                    got.append((tile.size, spec, rock[1]))
                (a, sa, ra), (b, sb, rb) = got
                self.assertNotEqual(a, b)
                self.assertEqual((sa.sig, sa.woods, ra), (sb.sig, sb.woods, rb), z)
                self.assertTrue(np.array_equal(sa.wsh[0], sb.wsh[0]) and sa.wsh[1:] == sb.wsh[1:])
                self.assertAlmostEqual(sa.wsh[3], 0.004 * (2 if z == 8 else 1))

    def test_a_plain_photo_s_snow_is_a_far_photo_s(self):
        """finish_tile_texture's two ways, a FarPhoto's look (look_from_rock) and an RGB picture's (apply_kept): the same spec,
        square, heights and ground, the same bytes. Of a frame's tile, and of a global one (its own size, whatever the anchor)."""
        import earthd
        import farfield
        import imagery
        rgb = np.random.default_rng(4).integers(20, 90, (256, 256, 3)).astype(np.uint8)
        node = SimpleNamespace(size=4096.0, bbox=(4096.0, -4096.0, 8192.0, 0.0), key=(5, 1, -1), level=5)
        x, y = int((PLAINS[1] + 180.0) / 360.0 * 8192), 3000
        lat, lon = farfield.global_frame_ll(13, x, y)
        far = geodesy.EnuFrame(lat + 0.7, lon)
        quad = self.quad(lat + 0.7, lon, x, y, 13)
        side = float(np.linalg.norm(np.diff(np.vstack([quad, quad[:1]]), axis=0), axis=1).mean())
        world = farfield.GTile(13, x, y, 0, tuple(quad.ravel()), side)
        self.assertNotEqual(earthd.global_edge(13, x, y), side)
        for tile, frame in ((node, geodesy.EnuFrame(*PLAINS)), (world, far)):
            with self.subTest(tile=type(tile).__name__):
                self.both_ways(tile, frame, rgb)

    def both_ways(self, node, frame, rgb):
        import earthd
        import farfield
        import imagery
        dem = SimpleNamespace(sample=lambda la, lo, zoom, cached_only=False: 300.0 + 12.0 * np.sin(np.asarray(la) * 4000.0) * np.sin(np.asarray(lo) * 3000.0))
        grid = 300.0 + np.add.outer(np.arange(33.0), np.arange(33.0))
        with winter("heavy") as sc, mock.patch.object(earthd, "snowcovermod", sc):
            sc.set_packs(LookTest.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, 230)))
            self.addCleanup(sc.set_packs, None)
            server = SimpleNamespace(out_dir="", dem=dem, _pad_rings=lambda p: [], snow_masks=lambda *_: (None, None), surface=None,
                                     rock_faces=lambda a, t, p, photo, g: photo, road_faces=lambda a, n, p, x, q: x,
                                     write_road_mask=lambda *_: None, road_widths=None, far_pool=None)
            server.tile_where = (lambda a, t: earthd.Server.tile_where(None, a, t)) if isinstance(node, farfield.GTile) else \
                lambda a, t: (frame, t.bbox[0], t.bbox[1], t.size)
            spec = earthd.Server.far_snow(server, SimpleNamespace(frame=frame), node, 256)
            self.assertTrue(spec.woods)
            looks, made = [], sc.look
            keep = lambda *a: looks.append((made(*a), a)) or looks[-1][0]
            with mock.patch.object(sc, "look", side_effect=keep), mock.patch.object(earthd.genground, "write_far_dds"):
                for photo in (mock.create_autospec(imagery.FarPhoto, instance=True), rgb):
                    earthd.Server.finish_tile_texture(server, SimpleNamespace(frame=frame), node, 256, photo, grid, "t.dds", snow=spec)
        self.assertEqual(len(looks), 2)
        (a, given), (b, other) = looks
        self.assertEqual([given[k] for k in (2, 3, 4, 6, 7, 8)], [other[k] for k in (2, 3, 4, 6, 7, 8)])
        self.assertTrue(np.array_equal(given[5], other[5]))
        for a_ in (given, other):       # (the DEM's sampler, of what is there at once)
            self.assertEqual((a_[11].func, a_[11].keywords), (dem.sample, {"cached_only": True}))
        _, x0, y0, size = server.tile_where(SimpleNamespace(frame=frame), node)
        self.assertEqual(given[2:5], imagery.gutter_square(x0, y0, size, 256))
        x, y = (np.random.default_rng(1).uniform(lo, lo + size, 500) for lo in (x0, y0))
        self.assertTrue(np.array_equal(a.lake_at(x, y), b.lake_at(x, y)) and np.isfinite(a.lake_at(x, y)).all())
        self.assertTrue(np.array_equal(a.apply(rgb), b.apply(rgb)))

    def test_the_server_draws_it_by_that(self):
        import earthd
        import imagery
        import rockface
        asked = []
        for tile, frame in list(self.tiles())[:3]:
            server = SimpleNamespace(out_dir="", dem=None, _pad_rings=lambda p: [], snow_masks=lambda *_: (None, None))
            server.tile_where = lambda a, t: earthd.Server.tile_where(None, a, t)
            photo = mock.create_autospec(imagery.FarPhoto, instance=True)
            grid = np.zeros((9, 9))
            with mock.patch.object(earthd.snowcovermod, "look_from_rock", side_effect=lambda sp, f, rock, *_: asked.append(rock[1])):
                earthd.Server.finish_tile_texture(server, SimpleNamespace(frame=frame), tile, 512, photo, grid, "t.dds", snow=object())
            own = earthd.global_edge(tile.z, tile.x, tile.y)
            want = rockface.tile_inputs(earthd.Server.tile_where(None, None, tile)[0], -own / 2, -own / 2, own, 512, grid)[1]
            self.assertEqual(asked[-1], want)
        self.assertEqual(len(set(asked)), 1)


class DateLineTest(unittest.TestCase):
    """A texture across, or beside, longitude 180 is one like any other."""

    def test_a_square_across_it_is_a_narrow_box(self):
        """box_of gives the westmost and the eastmost longitude: across the date line the west one is the greater. A square
        that does not cross it keeps the very floats it had (they cut its packs' windows)."""
        for lat, lon, size, crosses in ((68.9, 179.99, 6000.0, True), (68.9, -179.99, 6000.0, True), (-16.85, 180.0, 1500.0, True),
                                        (66.3, 179.2, 78000.0, True), (68.9, 179.87, 6000.0, False), (68.9, 0.01, 6000.0, False),
                                        (45.0, -93.0, 128.0, False), (-16.85, -179.7, 24000.0, False)):
            frame = geodesy.EnuFrame(lat, lon)
            s, w, n, e = snowcover.box_of(frame, -size / 2, -size / 2, size)
            t = np.array((0.0, 0.5, 1.0)) * size - size / 2
            la, lo, _ = frame.enu_to_geodetic(*(a.ravel() for a in np.meshgrid(t, t)), 0.0)
            self.assertEqual((s, n), (float(np.min(la)), float(np.max(la))))
            self.assertEqual(w > e, crosses, (lat, lon, w, e))
            wide = size / 111320.0 / np.cos(np.radians(lat))
            self.assertLess((e - w) % 360.0, 1.2 * wide)
            self.assertTrue(all((o - w) % 360.0 <= (e - w) % 360.0 for o in np.asarray(lo, np.float64)))
            if not crosses:
                self.assertEqual((w, e), (float(np.min(lo)), float(np.max(lo))))

    def test_the_water_window_is_bounded(self):
        """What a texture across the date line asks of the water share pack is what one elsewhere does (its box was once the
        whole parallel, padded by 12 % of that: 1.5 GB and 6,000 shards)."""
        asked = []

        class Packs:
            def versions(self):
                return {"leaftype": None, "watershare": "v1-0000000000000001"}

            def leaf_grid(self):
                return None

            def water_grid(self, south, west, north, east):
                j0, i0, rows, cols = pack_cells(south, west, north, east)
                j1, i1 = j0 + rows - 1, i0 + cols - 1
                asked.append(((rows, cols), (j1 // 500 - j0 // 500 + 1) * (i1 // 500 - i0 // 500 + 1)))
                if asked[-1][0][0] * asked[-1][0][1] > 4e6:
                    return None
                import winterpacks
                return winterpacks.WaterGrid(np.zeros(asked[-1][0], np.uint8), 90.0 - j0 / 250, i0 / 250 - 180.0, 1 / 250, 250, 255)

        with winter("heavy") as sc:
            sc.set_packs(Packs())
            for lat, size in ((68.9, 6000.0), (16.85, 1500.0), (16.85, 24000.0), (66.3, 78000.0)):
                got = []
                for lon in (170.0, 179.99, -179.99, 180.0, 179.87, 179.2, -179.2):
                    asked.clear()
                    sp = sc.spec_for_square(geodesy.EnuFrame(lat, lon), -size / 2, -size / 2, size, water=False)
                    self.assertLessEqual(len(asked), 2, (lat, lon, asked))
                    self.assertLessEqual(sum(n for _, n in asked), 9, (lat, lon, asked))
                    self.assertEqual(len({a[0][0] for a in asked}), 1)
                    got.append((asked[0][0][0], sum(a[0][1] for a in asked)))
                    self.assertLessEqual(sp.wsh[0].shape[0], sc.WATER_SIDE_MAX)
                    self.assertLessEqual(sp.wsh[0].shape[1], sc.WATER_WIDE_MAX)
                self.assertLessEqual(max(np.abs(np.subtract(g, got[0])).max() for g in got), 2, (lat, size, got))
            sc.set_packs(None)

    def test_a_window_ending_a_column_past_it(self):
        """Round 7's check: a window whose last column is the first one past the date line asked the pack for a west end greater
        than its east one, by a float's last digit: refused, so its texture had no lakes and was never kept. Every window
        about the date line, and one whose last row is the pack's last, is read by winterpacks' own reader."""
        import tempfile
        import winterpacks
        with tempfile.TemporaryDirectory() as cache, winter("heavy") as sc:
            packs = winterpacks.Packs(cache, None)
            packs.water.manifest = lambda: {"uniform": {f"{x}/{y}": 10 + x for x in range(180) for y in range(45)}, "shards": {}}
            packs.versions = lambda: {"leaftype": None, "watershare": "v1-0000000000000001"}
            packs.leaf_grid = lambda: None
            sc.set_packs(packs)
            self.addCleanup(sc.set_packs, None)
            past = set()
            for lat in (52.0, 67.056, 70.0):
                for k in range(-90, 91):        # (squares of 512 m, a third of a column apart or so)
                    frame = geodesy.EnuFrame(lat, (k * 0.0041 + 360.0) % 360.0 - 180.0)
                    sp = sc.spec_for_square(frame, -256.0, -256.0, 512.0)
                    self.assertFalse(sp.short, (lat, k))
                    v, _, west, res, _, _ = sp.wsh
                    first = round((west + 180.0) / res)
                    want = 10 + (first + np.arange(v.shape[1])) % 90000 // 500
                    self.assertTrue((v == want).all(), (lat, k))
                    past.add(first + v.shape[1] - 90000)
            self.assertTrue(set(range(-20, 21)) <= past, sorted(past))
            seen = set()
            for k in range(40):                 # (the pack's last row: the equator's; nothing of it is read past half a cell)
                north = -0.03 + k * 0.0013
                got, short = sc._water_window(north - 0.01, 20.0, north, 20.01, 1000.0)
                self.assertFalse(short)
                self.assertEqual(got is None, north + 0.12 * 0.01 < -0.002, north)
                if got is not None:
                    seen.add(got[0].shape[0])
                    self.assertAlmostEqual(got[1] - got[0].shape[0] * got[3], 0.0 if north < 0.25 else 1.0, places=9)
            self.assertTrue({sc.WATER_PAD, sc.WATER_PAD + 1} <= seen, sorted(seen))

    def test_the_window_of_every_level(self):
        """How many cells one of a window stands for follows from the texture's level alone, whatever its place, and blocks of
        them go round the earth without a rest; the window is about WATER_SIDE_MAX north to south at most."""
        import farfield
        import geotiles
        asked = []

        class Packs:
            versions = staticmethod(lambda: {"leaftype": None, "watershare": "v1-0000000000000001"})
            leaf_grid = staticmethod(lambda: None)

            def water_grid(self, south, west, north, east):
                import winterpacks
                j0, i0, rows, cols = pack_cells(south, west, north, east)
                asked.append(rows * cols)
                return winterpacks.WaterGrid(np.zeros((rows, cols), np.uint8), 90.0 - j0 / 250, i0 / 250 - 180.0, 1 / 250, 250, 255)
        with winter("heavy") as sc:
            sc.set_packs(Packs())
            self.addCleanup(sc.set_packs, None)
            for level in range(-1, 11):                         # (a frame's squares: 128 m to 262 km)
                size = 256.0 * 2 ** level
                want = {9: 2, 10: 4}.get(level, 1)
                for lat in (12.0, 45.0, 68.0, 74.5, 78.0 if level < 10 else 77.0):
                    asked.clear()
                    sp = sc.spec_for_square(geodesy.EnuFrame(lat, 20.0), -size / 2, -size / 2, size, water=False)
                    self.assertIsNotNone(sp.wsh, (level, lat))
                    self.assertEqual(round(sp.wsh[3] * 250), want, (level, lat))
                    self.assertLessEqual(sp.wsh[0].shape[0], sc.WATER_SIDE_MAX)
                    self.assertLessEqual(sp.wsh[0].shape[1], sc.WATER_WIDE_MAX)
                    self.assertLessEqual(max(asked), sc.WATER_PART * sc.WATER_SIDE_MAX * want)
            for z in range(4, 15):
                want = {4: 16, 5: 16, 6: 8, 7: 4, 8: 2}.get(z, 1)
                self.assertEqual((sc._water_level(sc.EQUATOR_M / 2 ** z), 90000 % want), (want, 0), z)
                for y in (int(0.12 * 2 ** z), int(0.28 * 2 ** z), int(0.45 * 2 ** z)):
                    frame, own = geotiles.frame(3, y, z), farfield.fast._ef.far_global_size(z, 3, y)
                    sp = sc.spec_for_square(frame, -own / 2, -own / 2, own, water=False, level_m=sc.EQUATOR_M / 2 ** z)
                    self.assertEqual(round(sp.wsh[3] * 250), want, (z, y))
                    self.assertLessEqual(sp.wsh[0].shape[0], sc.WATER_SIDE_MAX if z > 4 else 510)

    def test_no_texture_is_without_its_window(self):
        """Round 7's review: of two tiles of 262 km side by side at 78 north the one asked for more columns than a window may
        have, and was without lakes to the seam. No texture there is asks for so many: a frame's squares of every level, turned
        and moved over all that take anything from the pack, and the global tiles of every zoom; and those two have theirs."""
        import farfield
        import geotiles
        sc, t = snowcover, np.array((-0.5, 0.0, 0.5))
        x, y = (a.ravel() for a in np.meshgrid(t, t))
        most = {}

        def note(name, south, west, north, east, level_m):
            cells = sc._water_cells(south, west, north, east, sc._water_level(level_m))
            if cells is not None:
                n = (cells[1] - cells[0] + 1, cells[3] - cells[2] + 1)
                most[name] = tuple(np.maximum(most.get(name, (0, 0, 0)), (*n, n[0] * n[1])).tolist())
        for level in range(farfield.HORIZON_MAX_LEVEL, -3, -1):
            # (the widest has its south corner just in the pack: small steps there. None that has anything of it reaches the pole)
            size = 256.0 * 2 ** level
            tall = size * 1.5 / 111000.0        # (a square's diagonal in degrees)
            self.assertLess(1.24 * tall, 90 - sc.WATER_NORTH)
            for lat in (*np.arange(0.0, 80.0, 5.0), *np.linspace(80.0 - tall, 80.0 + tall, 81)):
                frame = geodesy.EnuFrame(float(lat), 0.0)
                for turn in np.radians((0.0, 20.0, 45.0)):
                    la, lo, _ = frame.enu_to_geodetic(size * (x * np.cos(turn) - y * np.sin(turn)),
                                                      size * (x * np.sin(turn) + y * np.cos(turn)), 0.0)
                    note(level, np.min(la), np.min(lo), np.max(la), np.max(lo), size)
        for z in range(4, 15):
            for row in np.unique(np.linspace(0, 2 ** (z - 1), 60).astype(int)).tolist():
                frame, own = geotiles.frame(3, row, z), farfield.fast._ef.far_global_size(z, 3, row)
                note(f"z{z}", *sc.box_of(frame, -own / 2, -own / 2, own), sc.EQUATOR_M / 2 ** z)
        self.assertEqual(len(most), 13 + 11)
        rows, cols, cells = np.max(list(most.values()), axis=0)
        self.assertTrue(1900 <= cols <= 2000 and 380 <= rows <= 520 and cells < 600000, most)
        self.assertLess(cols, sc.WATER_WIDE_MAX)
        with winter("heavy") as sc:
            sc.set_packs(LookTest.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, 240)))
            self.addCleanup(sc.set_packs, None)
            frame, size, got = geodesy.EnuFrame(78.5, 0.0), 262144.0, []
            for a, b in ((3, 0), (3, -1), (2, 0)):
                sp = sc.spec_for_square(frame, a * size, b * size, size, water=False)
                self.assertIsNotNone(sp.wsh, (a, b))
                got.append((round(sp.wsh[3] * 250), sp.dry, sp.short))
            self.assertEqual(got, [(4, False, False)] * 3)

    def test_a_zoom_of_blocks_across_the_date_line(self):
        """The widest global tiles (zoom 4) either side of the date line have the same blocks of the pack's cells."""
        import geotiles
        import farfield
        with winter("heavy") as sc:
            sc.set_packs(LookTest.water_packs(lambda la, lo: np.floor(np.abs(np.sin(la * 5000.0 + lo * 3000.0)) * 250.9)))
            self.addCleanup(sc.set_packs, None)
            got = {}
            for x in (15, 0):
                frame, own = geotiles.frame(x, 2, 4), farfield.fast._ef.far_global_size(4, x, 2)
                v, north, west, res, _, _ = sc.spec_for_square(frame, -own / 2, -own / 2, own, water=False, level_m=sc.EQUATOR_M / 16).wsh
                first = round((west + 180.0) / res)
                self.assertAlmostEqual((west + 180.0) / res, first, places=6)
                got[x] = {(first + i) % 5625: v[:, i] for i in range(v.shape[1])}
            both = set(got[15]) & set(got[0])
            self.assertGreater(len(both), 100)
            self.assertTrue(all(np.array_equal(got[15][i], got[0][i]) for i in both))

    def test_neighbours_read_the_same_cells(self):
        """Round 6's review: two global tiles side by side read every second column of the pack, the one the even, the other the
        odd: a lake of three columns was in the one and not in the other. A wide texture's cells are the world's blocks."""
        import earthd
        import farfield
        import geotiles
        import winterpacks
        lakes = lambda i: (i >= 45350) & (i <= 45352)
        frames = {x: geotiles.frame(x, 75, 8) for x in (128, 129)}
        row = int((90.0 - frames[128].lat0) * 250)

        class Packs:
            versions = staticmethod(lambda: {"leaftype": None, "watershare": "v1-0000000000000001"})
            leaf_grid = staticmethod(lambda: None)

            def water_grid(self, south, west, north, east):
                j0, i0, rows, cols = pack_cells(south, west, north, east)
                j, i = np.meshgrid(j0 + np.arange(rows), i0 + np.arange(cols), indexing="ij")
                v = np.where(lakes(i) & (abs(j - row) < 20), 245, np.where((j < row - 90) & ((i + 3 * j) % 97 == 0), 255, (i * 7 + j * 13) % 5))
                return winterpacks.WaterGrid(v.astype(np.uint8), 90.0 - j0 / 250, i0 / 250 - 180.0, 1 / 250, 250, 255)
        with winter("heavy") as sc:
            sc.set_packs(Packs())
            self.addCleanup(sc.set_packs, None)
            got = {}
            for x, frame in frames.items():
                tile = farfield.GTile(8, x, 75, 0, tuple(np.zeros(8)), 0.0)
                server = SimpleNamespace(tile_where=lambda a, t: earthd.Server.tile_where(None, a, t))
                with mock.patch.object(earthd, "snowcovermod", sc):
                    v, north, west, res, scale, nodata = earthd.Server.far_snow(server, None, tile, 256).wsh
                self.assertEqual(round(res * 250), 2)
                body = sc.fast._ef.snow_water_grids((v, north, west, res, scale, nodata))[1]
                j0, i0 = round((90.0 - north) / res), round((west + 180.0) / res)
                got[x] = {(j0 + j, i0 + i): (int(v[j, i]), int(body[j, i])) for j, i in np.ndindex(v.shape)
                          if min(j, i, v.shape[0] - 1 - j, v.shape[1] - 1 - i) >= sc.WATER_PAD - 1}
            both = set(got[128]) & set(got[129])
            self.assertGreater(len(both), 5000)
            self.assertTrue(all(got[128][q] == got[129][q] for q in both))
            self.assertGreaterEqual(max(got[128][q][1] for q in both), 240, "the lake is one, and whole")

    def test_the_blocks_of_a_wide_texture(self):
        """_water_blocks: the rounded mean of k x k cells, no data as the sea it is, and no data where it is half or more; the
        whole window is the same however it was read in parts."""
        rng = np.random.default_rng(6)
        v = rng.integers(0, 251, (64, 96)).astype(np.uint8)
        v[rng.random(v.shape) < 0.4] = 255
        for k in (1, 2, 4, 16):
            got = snowcover._water_blocks(v, k, 255, 250.0)
            for j, i in np.ndindex(got.shape):
                b = v[j * k:j * k + k, i * k:i * k + k].astype(int)
                want = 255 if k > 1 and 2 * (b == 255).sum() >= k * k else int(np.floor(np.where(b == 255, 250 if k > 1 else 255, b).mean() + 0.5))
                self.assertEqual(got[j, i], want, (k, j, i))
        packs = LookTest.water_packs(lambda la, lo: np.floor(np.abs(np.sin(la * 5000.0 + lo * 3000.0)) * 255.9))
        with winter("heavy") as sc:
            sc.set_packs(packs)
            self.addCleanup(sc.set_packs, None)
            box = (60.0, 179.3, 60.9, -178.9)
            whole = sc._water_window(*box, 131072.0)[0]
            for part in (16, 48, 400):
                with mock.patch.object(sc, "WATER_PART", part):
                    got = sc._water_window(*box, 131072.0)[0]
                self.assertTrue(np.array_equal(got[0], whole[0]) and got[1:] == whole[1:], part)

    def test_near_a_pole(self):
        """2 km a side at 89.99 N spans 170 degrees, and one round the pole all of them: no window, and nothing is read (there is
        no lake: JRC's northernmost lies at 78)."""
        class Packs:
            versions = staticmethod(lambda: {"leaftype": None, "watershare": "v1-0000000000000001"})
            leaf_grid = staticmethod(lambda: None)

            def water_grid(self, *_):
                raise AssertionError("read")
        with winter("heavy") as sc:
            sc.set_packs(Packs())
            self.addCleanup(sc.set_packs, None)
            for lat, lon in ((89.99, 180.0), (89.99, 0.0), (89.9999, 20.0)):
                box = sc.box_of(geodesy.EnuFrame(lat, lon), -1024.0, -1024.0, 2048.0)
                self.assertGreater((box[3] - box[1]) % 360.0, 150.0)
                self.assertEqual(sc._water_window(*box, 2048.0), (None, False))
                self.assertIsNone(sc.spec_for_square(geodesy.EnuFrame(lat, lon), -1024.0, -1024.0, 2048.0).wsh)

    def test_south_of_the_pack(self):
        """The water share pack ends at the equator: a texture south of its last row has none (never that row in its place),
        one across it the rows there are; and asks for no shard the pack does not have there (round 6's review: two or six of the
        equator's for every southern texture; round 7's: one wholly south of it whose padding alone was not)."""
        import tempfile
        import winterpacks
        with tempfile.TemporaryDirectory() as cache, winter("heavy") as sc:
            packs = winterpacks.Packs(cache, None)
            packs.water.manifest = lambda: {"uniform": {f"{x}/44": 200 for x in range(180)}, "shards": {}}
            packs.versions = lambda: {"leaftype": None, "watershare": "v1-0000000000000001"}
            packs.leaf_grid = lambda: None
            asked, shard = [], packs._shard
            packs._shard = lambda x, y: asked.append((x, y)) or shard(x, y)
            sc.set_packs(packs)
            for lat, rows in ((-89.99, 0), (-43.65, 0), (-0.5, 0), (-0.2, 0), (-0.04, 0), (0.0, None), (0.2, None), (1.0, None)):
                asked.clear()
                got, short = sc._water_window(*sc.box_of(geodesy.EnuFrame(lat, 171.9), -3000.0, -3000.0, 6000.0), 6000.0)
                self.assertTrue(all(y == 44 for _, y in asked) and bool(asked) == (rows is None), (lat, asked))
                self.assertFalse(short)
                if rows == 0:
                    self.assertIsNone(got, lat)
                    continue
                v, north, _, res, _, _ = got
                self.assertAlmostEqual(north - v.shape[0] * res, max(0.0, lat - 0.027 - 0.27), delta=0.02, msg=str(lat))
                self.assertGreater(north, lat)
                self.assertTrue((v == 200).all())
            sc.set_packs(None)

    def test_a_part_that_could_not_be_read(self):
        """The half of a lake east of the date line not had now: it is drawn as the sea, and that is not kept (the texture has
        the key of one made from the whole)."""
        whole = LookTest.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, 240))
        half = LookTest.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, 240))
        read = half.water_grid

        def missing(south, west, north, east):
            g = read(south, west, north, east)
            return g._replace(values=np.full_like(g.values, 255), short=True) if west < 0.0 else g
        half.water_grid = missing
        with winter("heavy") as sc:
            got = []
            for packs in (whole, half):
                sc.set_packs(packs)
                sq = (geodesy.EnuFrame(68.9, 180.0), -3000.0, -3000.0, 6000.0)
                sp = sc.spec_for_square(*sq, water=False)
                with revisit.scope() as b:
                    sc.look(sp, *sq, np.full((17, 17), 100.0), -3000.0, -3000.0, 375.0)
                got.append((sp.short, b.complete))
            self.assertEqual(got, [(False, True), (True, False)])
            sc.set_packs(None)

    def test_what_was_not_read_is_not_known(self):
        """Round 7's review: a window whose shards failed said "no wide lake here", for the box's last whole window too, and the
        next frost repainted nothing. With a part that failed the box's lakes are not known: any change of the ice counts."""
        P = lambda ice, wide=0: tuple((h, 8, 3, 8, 3, 0, ice, wide) for h in (0, 150, 300))
        cells = lambda sc, ice, wide=0: {(i, j): sc.Table(P(ice, wide), sc.NO_ROAD, wide) for i in range(795, 806) for j in range(115, 126)}
        sq = (geodesy.EnuFrame(60.0, 20.0), -3000.0, -3000.0, 6000.0)
        fails = {"sea": lambda g: g._replace(values=np.full_like(g.values, 255), short=True),
                 "land": lambda g: g._replace(values=np.zeros_like(g.values), short=True), "raises": None}
        for ponds in (True, False):             # (ponds of 2 x 2 cells all over, or one wide lake)
            for name, fail in fails.items():
                for before in (True, False):    # (a whole window of the box before it, or none)
                    with self.subTest(ponds=ponds, fail=name, before=before), winter("real") as sc:
                        cell = lambda a: np.floor((np.asarray(a) + 180.0) * 250.0 + 1e-6)
                        share = lambda la, lo: np.where(~np.bool_(ponds) | (cell(la) % 8 < 2) & (cell(lo) % 8 < 2), 240, 0)
                        packs, failed = LookTest.water_packs(share), []
                        read = packs.water_grid

                        def grid(*box):
                            if not failed:
                                return read(*box)
                            if fail is None:
                                raise OSError("no shard")
                            return fail(read(*box))
                        packs.water_grid = grid
                        sc.set_packs(packs)
                        self.addCleanup(sc.set_packs, None)
                        now, frost = (sc.Field(0.25, cells=cells(sc, *((n, 0) if ponds else (0, n)))) for n in (0, 8))
                        sc.set_provider(lambda *_: now)
                        box = sc.box_of(*sq)
                        if before:
                            sc.spec_for_square(*sq, water=False)
                        failed.append(1)
                        sp = sc.spec_for_square(*sq, water=False)
                        self.assertTrue(sp.short)
                        self.assertTrue(sc.look_changes(now, frost, box, False, sp.lakes))

    def test_a_failed_part_beside_a_lake_thaws_nothing(self):
        """Its review again: with a shard next to the texture's failed, the water in the texture counts as wide by the missing
        part; the box's last whole spec knew no wide lake, and the lake was drawn open. Its thaw must repaint it as well."""
        ice = lambda sc, n: {(i, j): sc.Table(tuple((h, 8, 3, 8, 3, 0, n, n) for h in (0, 150, 300)), sc.NO_ROAD, n)
                             for i in range(714, 727) for j in range(118, 131)}
        sq = (geodesy.EnuFrame(59.0, -0.004), -128.0, -128.0, 256.0)
        for before in (True, False):
            with self.subTest(before=before), winter("real") as sc:
                packs, failed = LookTest.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, 180)), []
                read = packs.water_grid

                def grid(*box):
                    g = read(*box)
                    if not failed:
                        return g
                    v = g.values.copy()
                    lon = g.west + (np.arange(v.shape[1]) + 0.5) * g.res
                    v[:, lon > 0.0] = 255
                    return g._replace(values=v, short=True)
                packs.water_grid = grid
                sc.set_packs(packs)
                self.addCleanup(sc.set_packs, None)
                now, frost = sc.Field(0.25, cells=ice(sc, 0)), sc.Field(0.25, cells=ice(sc, 8))
                sc.set_provider(lambda *_: now)
                if before:
                    sc.spec_for_square(*sq)
                sc.set_provider(lambda *_: frost)

                def centre():
                    sp = sc.spec_for_square(*sq)
                    rgb = np.full((64, 64, 3), (36, 42, 52), np.uint8)
                    out = sc.apply(sp, rgb, *sq, np.full((17, 17), 300.0), -128.0, -128.0, 16.0)
                    return sp, int((rgb if out is None else np.asarray(out))[32, 32].min())
                whole, white = centre()
                failed.append(1)
                sp, red = centre()
                self.assertTrue(sp.short and not whole.short)
                self.assertGreater(white, 200)
                self.assertGreater(red, 200)
                for roads in (True, False):
                    self.assertTrue(sc.look_changes(frost, now, sc.box_of(*sq), roads, sp.lakes))

    def test_no_heights_south_of_the_pack(self):
        """Round 7's review: a frozen field and a texture just south of the equator, or one with nothing but the sea: no frozen
        lake can be drawn, so its wood's heights are not asked for. One with a lake asks once."""
        ice = tuple((h, 8, 3, 8, 3, 0, 8, 8) for h in (0, 150, 300))
        for lat, sea, asks in ((-0.2, 0, 0), (-0.02, 0, 0), (0.0, 1, 0), (0.1, 1, 0), (30.0, 1, 0), (0.1, 0, 1), (30.0, 0, 1)):
            with self.subTest(lat=lat, sea=sea), winter("real") as sc:
                sc.set_packs(LookTest.water_packs(lambda la, lo: np.full(np.broadcast(la, lo).shape, 255 if sea else 240)))
                self.addCleanup(sc.set_packs, None)
                field = sc.Field(0.25, cells={(i, j): sc.Table(ice, sc.NO_ROAD, 8) for i in range(836, 845) for j in range(230, 370)})
                sc.set_provider(lambda *_: field)
                sq, asked = (geodesy.EnuFrame(lat, 30.0), -1024.0, -1024.0, 2048.0), []

                def heights(la, lo, z):
                    asked.append(z)
                    return np.full(np.shape(la), 300.0)
                sp = sc.spec_for_square(*sq, water=False)
                sc.apply(sp, np.full((64, 64, 3), (36, 42, 52), np.uint8), *sq, np.full((17, 17), 300.0), -1024.0, -1024.0, 128.0,
                         heights=heights)
                self.assertEqual((len(asked), sp.woods), (asks, bool(asks)))

    def test_a_world_moved_there_looks_the_same(self):
        """One made-up world of snow cells, lakes, woods, climates and heights, and the same one turned by 180 degrees: a
        texture anywhere about longitude 0 of the one has the pixels of its twin at the date line of the other."""
        import climate
        import winterpacks
        size, px, lat = 6000.0, 128, 60.4       # (47 m a texel: too coarse for the patches, whose noise is the place's own)
        near = lambda lo: (np.asarray(lo) + 180.0) % 360.0 - 180.0         # (degrees from the world's middle)

        def shares(la, lo):
            j, i = np.floor((lat - la) * 250).astype(int), np.floor(near(lo) * 250 + 1e-6).astype(int)
            j, i = np.broadcast_arrays(j, i)
            v = np.where((np.abs(j) < 9) & (i >= -11) & (i < 7), 240, 0)
            v[(j == 0) & (i >= 7) & (i < 14)] = 130                         # (an arm)
            v[(j % 11 == 5) & (i % 9 == 4)] = 200                           # (ponds)
            return v
        rng = np.random.default_rng(5)
        cover = rng.integers(0, 9, (720, 1440))
        ice = rng.integers(0, 9, (720, 1440))
        kop = np.tile(np.repeat(rng.integers(1, 31, (1, 200)), 1800, 0), (1, 18)).astype(np.uint8)
        trees = rng.integers(0, 251, (3600, 7200)).astype(np.uint8)

        def drawn(turn, lon):
            """The textures about longitude lon of the world turned by `turn` degrees."""
            half = lambda a: np.roll(a, a.shape[1] // 2, axis=1) if turn else a
            c, w = half(cover), half(ice)
            cells = {}
            for cj in range(int((90 - lat) * 4) - 3, int((90 - lat) * 4) + 4):
                for ci in [int((turn + 180) * 4 + k) % 1440 for k in range(-6, 6)]:
                    k = int(c[cj, ci])
                    cells[ci, cj] = snowcover.Table(tuple((z, k, 3, k, 3, 0, int(w[cj, ci]), int(w[cj, ci])) for z in (0, 300)),
                                                    snowcover.NO_ROAD, 1)
            packs = LookTest.water_packs(lambda la, lo: shares(la, lo - turn))
            packs.leaf_grid = lambda: winterpacks.LeafGrid(half(trees), half(trees[::-1]), 0.05, -180.0, 90.0, 250)
            ground = {k: (np.array([150], np.int32), np.array([int(9e6 - (k[1] + 0.5) * 25000)], np.int32),
                          np.array([int((k[0] + 0.5) * 25000 - 18e6)], np.int32)) for k in cells}
            sc.set_provider(lambda *_: sc.Field(0.25, cells=cells, ground=ground, loaded=frozenset(cells)))
            sc.set_packs(packs)
            load, climate._load = climate._load, lambda: half(kop)
            try:
                lon = near(turn + lon) if turn + lon != 180.0 else 180.0
                sq = (geodesy.EnuFrame(lat, float(lon)), -size / 2, -size / 2, size)
                sp = sc.spec_for_square(*sq, water=False)
                U = np.linspace(100.0, 220.0, 65)[None, :] + np.zeros((65, 1))
                # (and with the gutter of a far texture, past the box of its spec)
                return [sc.look(sp, sq[0], x, x, s, U, -size / 2, -size / 2, size / 64).apply(photo)
                        for x, s in ((-size / 2, size), (-0.53 * size, 1.06 * size))], sp
            finally:
                climate._load = load
                sc.set_packs(None)
        photo = np.random.default_rng(1).integers(30, 90, (px // 8, px // 8, 3)).repeat(8, 0).repeat(8, 1).astype(np.uint8)
        seen = set()
        with winter("real") as sc:
            for lon in (0.0, 0.0013, -0.0213, 0.0531, -0.0547, 0.0577, -0.0561, 0.081, -0.12, 0.31):
                (a, sa), (b, sb) = drawn(0.0, lon), drawn(180.0, lon)
                for k in ("wsh", "leaf", "trees"):
                    self.assertTrue(np.array_equal(getattr(sa, k)[0], getattr(sb, k)[0]), (lon, k))
                self.assertTrue(np.array_equal(sa.field[3], sb.field[3]) and np.array_equal(sa.field[4], sb.field[4]), lon)
                for x, y in zip(a, b):
                    self.assertTrue(np.array_equal(x, y), (lon, int((x != y).sum())))
                    seen.add(x.tobytes())
        self.assertEqual(len(seen), 20)

    def test_the_ground_and_the_climate_of_both_sides_count(self):
        """A square across the date line, its cells' ground 100 m in the west and 2,000 m in the east, polar climate in the
        first cell east of it alone: both sides' lakes can stand in it, permanent snow can lie there."""
        import climate
        cj = int((90.0 - 68.9) * 4)
        pixel = lambda z, lon: (np.array([z], np.int32), np.array([6890000], np.int32), np.array([int(lon * 1e5)], np.int32))
        field = snowcover.Field(0.25, cells={}, ground={(1439, cj): pixel(100, 179.97), (0, cj): pixel(2000, -179.97)})
        kop = np.ones((1800, 3600), np.uint8)
        kop[:, 1] = 30
        load, climate._load = climate._load, lambda: kop
        try:
            for lon in (179.99, -179.99):
                box = snowcover.box_of(geodesy.EnuFrame(68.9, lon), -1000.0, -1000.0, 2000.0)
                self.assertGreater(box[1], box[3])
                self.assertEqual(field.lake_heights(*box), (100 - snowcover.LAKE_RELIEF_M, 2000 + snowcover.LAKE_RELIEF_M))
                self.assertTrue(snowcover.perm_possible(*box))
            box = snowcover.box_of(geodesy.EnuFrame(68.9, 179.5), -1000.0, -1000.0, 2000.0)
            self.assertFalse(snowcover.perm_possible(*box))
        finally:
            climate._load = load

    def test_a_change_of_snow_reaches_the_textures_there(self):
        """Server.snow_changed by cells: a texture across the date line is near the cells of both sides, and only they are."""
        import earthd
        import snowfield
        frame = geodesy.EnuFrame(68.9, 179.99)
        where = {}
        for name, (x, y) in {"across": (0.0, 0.0), "west": (-60000.0, 0.0), "east": (60000.0, 0.0)}.items():
            where[name] = (frame, x - 1000.0, y - 1000.0, 2000.0)
        rows = ((0, 8, 3, 8, 3, 0), (1500, 8, 3, 8, 3, 0))
        west, east = snowfield.cell_of(68.9, 179.99), snowfield.cell_of(68.9, -179.99)
        self.assertEqual((west[0], east[0]), (1439, 0))
        for cell, want in ((west, {"across"}), (east, {"across"}), ((1300, west[1]), set())):
            tiles = {(1, k): SimpleNamespace(material="m", texture="t", stale=False, tile=k) for k in where}
            srv = SimpleNamespace(tiles=tiles, near_visual="off", anchors={1: None}, hm={}, base_stale=set(),
                                  tile_where=lambda anchor, tile: where[tile], retex_request=lambda ck, pump=True: None,
                                  _retex_pump=lambda: None)
            new = snowcover.Field(0.25, cells={cell: snowcover.Table(rows, snowcover.NO_ROAD, 0)})
            earthd.Server.snow_changed(srv, fields=(None, new), cells=[cell])
            self.assertEqual({k[1] for k, t in tiles.items() if t.stale}, want, cell)


class LiveTest(unittest.TestCase):
    def test_state_change_textures_what_is_shown_again(self):
        """snow_mode: another mode live (winter on only), every far tile with a texture marked stale and queued for the
        live retexture, every block's photo for its refresh; the message's object is the protocol table's."""
        import json
        import earthd
        with winter(on=False) as sc:
            self.assertFalse(sc.set_mode("heavy"), "winter off: no snow mode")
        with winter("none") as sc:
            self.assertFalse(sc.set_mode("blizzard"))
            self.assertTrue(sc.set_mode("heavy"))
            self.assertEqual(sc.MODE, "heavy")
            self.assertFalse(sc.set_mode("heavy"), "no change")
            shown = SimpleNamespace(material="m", texture="t.dds", stale=False)
            bare = SimpleNamespace(material=None, texture=None, stale=False)
            queued = []
            srv = SimpleNamespace(tiles={(1, "a"): shown, (1, "b"): bare}, near_visual="detail",
                                  photo_shown={k: earthd.Shown("a.jpg", None) for k in ((1, 0, 0), (2, 0, 0))},
                                  anchors={1: object()}, base_stale=set())
            srv.retex_request = lambda ck, pump=True: queued.append(ck)
            srv._retex_pump = lambda: None
            self.assertEqual(earthd.Server.snow_changed(srv), 1)
            self.assertEqual((queued, shown.stale, bare.stale), ([(1, "a")], True, False))
            self.assertEqual(srv.base_stale, {(1, 0, 0)})
            table = json.loads((Path(__file__).resolve().parents[1] / "protocol_table.json").read_text())
            self.assertLessEqual(set(sc.hello()), set(table["nested"]["snow.snow"]))
            self.assertLessEqual(set(sc.hello()), set(table["nested"]["hello.snow"]))


class W1ProviderTest(unittest.TestCase):
    def test_w1_service_drives_the_photos(self):
        """W1's snow.Service as snowcover's real provider (BNE_SNOW=real): no state, no spec (today's keys); its state
        committed, a spec whose key holds its table, white ground; Server.snow_changed and the 'snow' message on a
        change of table."""
        import snow
        from test_snow import FakeHourly

        class Srv:
            def __init__(self):
                self.changes, self.connections = 0, []

            def snow_changed(self, fields=None):
                self.changes += 1

        class Conn:
            def __init__(self, s):
                self.s, self.sent = s, []

            def send(self, m):
                self.sent.append(m)
        with winter("real") as sc:
            svc = snow.Service(fetch=FakeHourly(), mode="light", cover=sc)
            srv = Srv()
            conn = Conn(srv)
            srv.connections.append(conn)
            frame = geodesy.EnuFrame(45.0, -93.0)
            self.assertIsNone(sc.spec_for_square(frame, -500, -500, 1000.0), "no state yet: today's keys")
            raw = {}
            svc.get(45.0, -93.0, 200, -1, raw)
            self.assertTrue(svc.commit(conn, raw))
            self.assertEqual(srv.changes, 1)
            self.assertTrue(any(m.get("type") == "snow" for m in conn.sent))
            sp = sc.spec_for_square(frame, -500, -500, 1000.0)
            self.assertIsNotNone(sp, "W1's state: snow on the photos")
            sl = sc.look(sp, frame, -500, -500, 1000.0, np.full((65, 65), 200.0), -500, -500, 1000 / 64)
            grass = np.zeros((256, 256, 3), np.uint8)
            grass[...] = (95, 120, 60)
            out = sl.apply(grass)
            self.assertIsNotNone(out)
            self.assertGreater(float(out[..., 0].mean()), 150.0, "W1's light snow whitens the grass")


class LayersTest(unittest.TestCase):
    def test_deep_snow_to_the_snow_layer(self):
        """A block's .ter lists the snow layer while winter is on; snow_layers moves its land samples under deep snow
        there and leaves the roads; off, the listing is today's."""
        import tempfile
        import surface as sf
        from PIL import Image
        n = 64
        idx = np.full((n, n), sf.GRASS, np.uint8)
        idx[:, 20:24] = sf.ASPHALT
        idx[40:, :10] = sf.FOREST
        idx[40:, 50:] = sf.WET                      # (a marsh: a layer past the first 20, its mask rewritten too)
        q = np.zeros((n, n), np.uint16)
        frame = geodesy.EnuFrame(*PLAINS)
        with tempfile.TemporaryDirectory() as d:
            with winter(on=False):
                _, used = sf.write_ter(d, "a.ter", q, idx)
                self.assertNotIn(sf.SNOW, used)
            for preset, want in (("heavy", True), ("light", False)):
                with winter(preset) as sc:
                    name, used = sf.write_ter(d, "b.ter", q, idx)
                    self.assertIn(sf.SNOW, used)
                    self.assertEqual(used[-1], sf.DIRT if sf.DIRT in used else used[-1])
                    masks = sf.write_masks(idx[::-1], d, "b")
                    sp = sc.spec_for_square(frame, 0.0, 0.0, float(n))
                    look = sc.look(sp, frame, 0.0, 0.0, float(n), np.full((5, 5), 200.0), 0.5, 0.5, 16.0)
                    _, _, _, was, _ = sf._read_ter(f"{d}/{name}")      # (its border ring: holes)
                    k = sf.snow_layers(d, name, masks, look, 0.0, 0.0, 1.0)
                    _, _, _, lay, _ = sf._read_ter(f"{d}/{name}")
                    if want:
                        land = np.isin(was, (sf.GRASS, sf.FOREST, sf.WET))
                        self.assertEqual(k, int(land.sum()))
                        self.assertTrue((lay[was == sf.ASPHALT] == sf.ASPHALT).all(), "the roads stay theirs")
                        self.assertTrue((lay[land] == sf.SNOW).all())
                        with Image.open(f"{d}/{masks[sf.WET]}") as im:
                            self.assertFalse(np.asarray(im).any(), "no marsh left in its mask")
                    else:
                        self.assertEqual(k, 0, "D2: not deep, the land layers stay")


if __name__ == "__main__":
    unittest.main()
