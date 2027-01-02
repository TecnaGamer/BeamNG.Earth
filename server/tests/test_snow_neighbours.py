"""The lakes' ice at the edge of two textures (snowcover, snowlook.rs): what is decided at a point follows from the point, the
world's data and the texture's level alone, never from the texture's corner, its gutter or its window. One made-up world (lakes,
arms, rivers, the sea past the mapped coast, islands with woods) seen by pairs of neighbours of every size a far tile has, through
the calls the server and its workers make: far_snow's spec, rockface.tile_inputs, look_from_rock and the look itself."""
import itertools
import os
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import geodesy  # noqa: E402
import test_snowcover  # noqa: E402  (not its tests by name: they would run here again)
from test_snowcover import winter  # noqa: E402

LAT, LON = 60.4, 24.6
WOOD, WATER = (30, 41, 38), (33, 36, 41)    # (one brightness: the land look's texture-wide statistics are both textures' own)


class World:
    """Cells of the water share pack about (LAT, LON), islands on a ground of 100 m, and the photo."""
    SIDE = 5200

    def __init__(self, seed):
        r = np.random.default_rng(seed)
        n = self.SIDE
        self.j0, self.i0 = int((90 - LAT) * 250) - n // 2, int((LON + 180) * 250) - n // 2
        # (lakes and dry land by smooth noise of two sizes, fuller away from the shore; shares as JRC's, 0.98 on open water)
        def noise(step):
            k = np.arange(n) / step
            a, f = r.random((n // step + 2, n // step + 2)), k - np.floor(k)
            j = np.floor(k).astype(int)
            row = a[:, j] * (1 - f) + a[:, j + 1] * f
            return row[j] * (1 - f[:, None]) + row[j + 1] * f[:, None]
        v = np.clip((0.6 * noise(23) + 0.4 * noise(5) - 0.56) * 2500.0, 0, 245)
        for _ in range(900):                    # (rivers and brooks, a cell or two wide)
            j, i = r.integers(0, n, 2)
            dj, di = r.integers(-1, 2, 2)
            long = int(r.integers(10, 200))
            jj = j + dj * np.arange(long) + np.cumsum(r.integers(-1, 2, long)) // 2
            ii = i + di * np.arange(long)
            ok = (jj >= 0) & (jj < n - 1) & (ii >= 0) & (ii < n)
            v[jj[ok], ii[ok]] = np.maximum(v[jj[ok], ii[ok]], r.integers(40, 230))
        v = v.astype(np.uint8)
        v[noise(260) > 0.8] = 255               # (the sea past the mapped coast)
        self.v = v
        self.shores = np.argwhere((v > 60) & (v < 200))

    def packs(self):
        def at(la, lo):
            j, i = np.floor((90.0 - la) * 250 + 1e-6).astype(int) - self.j0, np.floor((lo + 180.0) * 250 + 1e-6).astype(int) - self.i0
            return self.v[np.clip(j, 0, self.SIDE - 1), np.clip(i, 0, self.SIDE - 1)]
        return test_snowcover.LookTest.water_packs(at)

    @staticmethod
    def ground(la, lo, relief=True):
        """Islands of 3 to 25 m, 200 to 900 m across, on level ground."""
        y, x = np.asarray(la) * 111320.0, np.asarray(lo) * 111320.0 * np.cos(np.radians(LAT))
        bump = np.sin(x / 210.0 + 2.0 * np.sin(y / 900.0)) * np.sin(y / 170.0 + 2.0 * np.sin(x / 700.0))
        return 100.0 + (25.0 * np.maximum(bump - 0.3, 0.0) if relief else 0.0 * bump)

    @staticmethod
    def photo(x, y, t):
        """Woods and water by the texel (its frame point, its size)."""
        k = np.sin(np.floor(x / t) * 0.31) * np.sin(np.floor(y / t) * 0.23) > 0.1      # (a texel's centre is at a half)
        return np.where(k[..., None], WOOD, WATER).astype(np.uint8)


def texture(sc, world, frame, square, px, nodes, relief, level_m=None):
    """(the look of the far texture over a tile's square (x0, y0, size) of frame, its guttered square, its picture)."""
    import heightmap
    import imagery
    import rockface
    x0, y0, size = square
    heights = lambda la, lo, zoom=None: world.ground(la, lo, relief)
    grid = heightmap.surface_u(frame, heights, x0 + np.linspace(0, size, nodes), y0 + np.linspace(0, size, nodes))
    spec = sc.spec_for_square(frame, x0, y0, size, roads=False, water=False, level_m=level_m)
    look = sc.look_from_rock(spec, frame, rockface.tile_inputs(frame, x0, y0, size, px, grid), heights=heights)
    gx, gy, side = imagery.gutter_square(x0, y0, size, px)
    t = side / px
    x, y = np.meshgrid(gx + (np.arange(px) + 0.5) * t, gy + side - (np.arange(px) + 0.5) * t)
    return look, (gx, gy, side), look.apply(world.photo(x, y, t))


CUT = 4     # texels at a texture's edge whose photo is told from fewer texels round them (the local contrast; the gutter has 8)


def strips(a, b, px, north):
    """The parts of two pictures both show (b east of a, or north of it), but their outermost texels (CUT)."""
    import imagery
    g = 2 * imagery.gutter(px)
    a, b = (a[:g], b[px - g:]) if north else (a[:, px - g:], b[:, :g])
    return a[CUT:-CUT, CUT:-CUT].astype(int), b[CUT:-CUT, CUT:-CUT].astype(int)


def points(sq, north, rng, n=400):
    """Frame points of the strip a guttered square shares with its neighbour past its tile's edge."""
    x0, y0, size, gutter = sq
    along, across = rng.uniform(0, size, n), rng.uniform(size - 2 * gutter, size, n)
    return (x0 + along, y0 + across) if north else (x0 + across, y0 + along)


def differ(a, b):
    """The greatest difference of two looks' answers (SnowLook.lake_at): (the place in cells of the pack, the shares, the rise m)."""
    d = np.abs(a - b)
    rise = d[:, 5][np.isfinite(d[:, 5])]
    # (snowlook.rs PACK_LAKE: still water of less is drawn as no lake; a share of 1 is the sea past the mapped coast)
    ice = (np.minimum(a[:, 4], b[:, 4]) > 0.3) & (np.maximum(a[:, 2], b[:, 2]) < 0.999)
    both = (np.isnan(a[:, 5]) == np.isnan(b[:, 5])) | ~ice
    assert both.all(), "only one of two neighbours knows the ground"
    return float(d[:, :2].max() * 250), float(d[:, 2:5].max()), float(rise.max()) if rise.size else 0.0


SIZES = [(256.0 * 2 ** k, px, nodes) for k in range(9) for px, nodes in ((256, 33), (512, 65), (1024, 65))]


def frame_pairs(sc, world, size, px, nodes, relief, rng, n=1):
    """A frame's tile and its east and north neighbour, on a shore of the world: [(place, shares, rise, strips)]."""
    import imagery
    frame = geodesy.EnuFrame(LAT, LON)
    out = []
    for _ in range(n):
        j, i = world.shores[rng.integers(len(world.shores))]
        far = max(4.0 * size, 40000.0)
        e, nn, _ = frame.geodetic_to_enu(90.0 - (world.j0 + j + 0.5) / 250, (world.i0 + i + 0.5) / 250 - 180.0, 0.0)
        ti, tj = (int(np.floor(np.clip(v, -far, far) / size)) for v in (float(e), float(nn)))
        one = texture(sc, world, frame, (ti * size, tj * size, size), px, nodes, relief)
        for north in (False, True):
            two = texture(sc, world, frame, ((ti + (not north)) * size, (tj + north) * size, size), px, nodes, relief)
            x, y = points((*one[1], imagery.gutter(px) * one[1][2] / px), north, rng)
            out.append((*differ(one[0].lake_at(x, y), two[0].lake_at(x, y)), strips(one[2], two[2], px, north)))
    return out


def global_pairs(sc, world, z, px, nodes, relief, rng, n=1):
    """... a global tile's: [(place, shares, rise)]. Each is in its own frame, so the points are the same places on the earth,
    and its texels, whose places are not the neighbour's, nor their photo's, are not compared."""
    import farfield
    import geotiles
    import imagery
    out = []
    for _ in range(n):
        j, i = world.shores[rng.integers(len(world.shores))]
        lat = np.clip(90.0 - (world.j0 + j + 0.5) / 250, LAT - 3, LAT + 3)
        lon = np.clip((world.i0 + i + 0.5) / 250 - 180.0, LON - 5, LON + 5)
        tx = int((lon + 180.0) / 360.0 * 2 ** z)
        ty = int((1.0 - np.arcsinh(np.tan(np.radians(lat))) / np.pi) / 2.0 * 2 ** z)

        def tile(x, y):
            frame, own = geotiles.frame(x, y, z), farfield.fast._ef.far_global_size(z, x, y)
            return frame, texture(sc, world, frame, (-own / 2, -own / 2, own), px, nodes, relief, sc.EQUATOR_M / 2 ** z)
        frame, one = tile(tx, ty)
        half = one[1][2] * (0.5 - imagery.gutter(px) / px)
        for north in (False, True):
            other, two = tile(tx + (not north), ty - north)
            x, y = points((-half, -half, 2 * half, one[1][2] / 2 - half), north, rng)
            la, lo, _ = frame.enu_to_geodetic(x, y, 0.0)
            e, nn, _ = other.geodetic_to_enu(la, lo, 0.0)
            # (at the ground of the other's plane, as its texture asks: the plane's point over that place)
            for _ in range(3):
                la2, lo2, _ = other.enu_to_geodetic(e, nn, 0.0)
                e = e + (np.asarray(lo) - np.asarray(lo2)) * 111320.0 * np.cos(np.radians(la))
                nn = nn + (np.asarray(la) - np.asarray(la2)) * 111320.0
            gx, gy, side = two[1]
            ok = (e > gx) & (e < gx + side) & (nn > gy) & (nn < gy + side)
            assert ok.sum() > 50, "the neighbours share no strip"
            out.append(differ(one[0].lake_at(x[ok], y[ok]), two[0].lake_at(e[ok], nn[ok])))
    return out


def block_pairs(sc, world, block, px, generated, relief, rng, n=1):
    """A terrain block's photo and the ones it moves to (a step of the terrain's grid east, north, or both), on a shore of the
    world, where the ground and the photo stay as they are: [(shown before, shown after)] of the texels both show. generated:
    with the generated ground's height grid (rockface.block_axes), which goes past the photo."""
    import heightmap
    import rockface
    frame, by, t = geodesy.EnuFrame(LAT, LON), heightmap.GRID_BY_M[block], block / px
    half = 0.5 * block / heightmap.SIZE             # (earthd.BASE_SHIFT_M of such a block: half a square of its ground)
    heights = lambda la, lo, zoom=None: world.ground(la, lo, relief)

    def photo(cx, cy):
        x0, y0 = cx - 0.5 * block - half, cy - 0.5 * block - half
        xs, ys, step = rockface.block_axes(x0, y0, block, generated)
        spec = sc.spec_for_square(frame, x0, y0, block, water=False)
        x, y = np.meshgrid(x0 + (np.arange(px) + 0.5) * t, y0 + block - (np.arange(px) + 0.5) * t)
        # (the photo's own texels follow from their places, which a move by whole texels keeps to a hair)
        img = world.photo(np.round(x / t - 0.5) * t, np.round(y / t - 0.5) * t, 3.0 * t)
        # (and a wood by where a photo ends, with a strip of water a few texels wide in it: a block of texels that is partly wood)
        for v in (x, y):
            img[(v + 16.0) % 128.0 < 16.0] = WOOD
        for v in (x, y):
            img[(v + 8.0) % 128.0 < 4.0] = WATER
        return sc.apply(spec, img, frame, x0, y0, block, heightmap.surface_u(frame, heights, xs, ys), xs[0], ys[0], step,
                        heights=heights)
    out = []
    near = world.shores[np.abs(world.shores - world.SIDE // 2).max(1) < 40]     # (a block lies near its anchor)
    for _ in range(n):
        j, i = near[rng.integers(len(near))]
        e, nn, _ = frame.geodetic_to_enu(90.0 - (world.j0 + j + 0.5) / 250, (world.i0 + i + 0.5) / 250 - 180.0, 0.0)
        cx, cy = (float(np.round(float(v) / by) * by) for v in (e, nn))
        a = photo(cx, cy)
        for ex, ey in ((1, 0), (0, 1), (-1, 1)):
            b = photo(cx + ex * by, cy + ey * by)
            di, dj = int(ex * by / t), int(ey * by / t)     # (its first texel's place in the other)
            one = a[max(-dj, 0):px - max(dj, 0), max(di, 0):px + min(di, 0)]
            two = b[max(dj, 0):px + min(dj, 0), max(-di, 0):px - max(di, 0)]
            out.append(((one.astype(int), two.astype(int)),))
    return out


def texels(rows, land):
    """Of the texels two neighbours of a frame both show: (% over 2 levels apart, % over 20, the greatest). land: the same pairs
    with no lake in the pack: where these are over 2 apart it is the land look's own edge, not the ice."""
    d = np.concatenate([np.abs(a - b).max(2)[np.abs(c - e).max(2) <= 2] for (*_, (a, b)), (*_, (c, e)) in zip(rows, land)])
    return 100.0 * (d > 2).mean(), 100.0 * (d > 20).mean(), int(d.max())


def most(rows):
    return tuple(max(r[k] for r in rows) for k in range(3))


# The lakes' ice (narrow, wide; eighths): wide ones partly open, then all frozen. A lake's woods are told apart only as it
# freezes: in cells that are all water a wood as dark as the lake is drawn as the open lake (snowlook.rs open_more), so the
# checks that there are woods to see look at full ice; the seams are checked at both.
ICES = ((8, 3), (8, 8))


def run(sc, world, relief, fn, *args, seed, n, ice=ICES[0]):
    """fn's pairs in the world, or (land) in one without a lake."""
    out = []
    for land in range(1 + (fn is not global_pairs)):
        sc.set_packs(test_snowcover.LookTest.water_packs(lambda la, lo: np.zeros(np.broadcast(la, lo).shape, np.uint8)) if land else world.packs())
        test_snowcover.LookTest.s1(None, sc, *ice)
        out.append(fn(sc, world, *args, relief, np.random.default_rng(seed), n))
    return out


# The limits, set from the first built run (three worlds, 27 sizes of a frame's tile, 20 of a global one's, both grounds): a place
# at most 0.0056 cells apart for a frame's tile and 0.10 of a texel for a global one's; the texels of a frame's tile up to 0.32 %
# over 2 levels apart and none over 20, on level ground and islands alike; at 65 km (a frame has such only near a pole) 0.62 %
# and 0.09 %.
PLACE, PLACE_TEXEL = 0.01, 0.12     # cells of the pack, or of a texel where that is more
OVER_2, OVER_20 = 0.5, 0.0          # % of the texels both show
WIDE_M, WIDE_2, WIDE_20 = 65536.0, 1.0, 0.15
RISE = 3.0                          # m: two global tiles' heights are the nodes of two frames


class NeighbourTest(unittest.TestCase):
    def test_a_frame_s_tiles(self):
        """Two tiles of one frame: the same lake, the same woods and the same snow in the strip both show."""
        woods = 0.0
        with winter("real") as sc:
            world = World(2)
            for size, px, nodes in ((256.0, 256, 33), (1024.0, 256, 33), (1024.0, 512, 65), (4096.0, 512, 65), (16384.0, 256, 33),
                                    (32768.0, 512, 65), (WIDE_M, 256, 33)):
                got = {}
                for state, relief in itertools.product(ICES, (False, True)):
                    with self.subTest(size=size, px=px, relief=relief, state=state):
                        ice, land = run(sc, world, relief, frame_pairs, size, px, nodes, seed=int(size) + px + 2, n=2, ice=state)
                        got[state, relief] = np.concatenate([r[3][0].ravel() for r in ice])
                        place, shares, rise = most(ice)
                        self.assertLessEqual(place, PLACE)
                        self.assertLessEqual(shares, PLACE)
                        self.assertLessEqual(rise, 1e-6)
                        two, twenty, _ = texels(ice, land)
                        self.assertLessEqual(two, WIDE_2 if size >= WIDE_M else OVER_2)
                        self.assertLessEqual(twenty, WIDE_20 if size >= WIDE_M else OVER_20)
                woods = max(woods, float((np.abs(got[ICES[1], True] - got[ICES[1], False]) > 20).mean()))
        self.assertGreater(woods, 0.02, "no wood on an island in any strip: the test sees nothing of them")

    def test_a_terrain_block_s_photo_moves(self):
        """Round 7's review: a terrain block's photo has no gutter and moves by 128 m: its woods were told from another last block
        of texels, and one at its edge was frozen over until the photo moved on. All that the photos of a block before and after
        a move both show, to their edges, for both sizes of a block."""
        import earthd
        import heightmap
        self.assertTrue(all(by % 128 == 0 for by in heightmap.GRID_BY_M.values()), "snowlook.rs WOOD_MOVE_M")
        with winter("real") as sc:
            world, got = World(2), {}
            for state, (block, px, relief, generated) in itertools.product(ICES, (
                    (1024.0, 1024, False, True), (1024.0, 1024, True, False), *(
                        (b, p, True, True) for b in sorted(heightmap.GRID_BY_M) for p in earthd.BASE_SIZES[:2]))):
                with self.subTest(block=block, px=px, relief=relief, generated=generated, state=state):
                    ice, land = run(sc, world, relief, block_pairs, block, px, generated, seed=5, n=1, ice=state)
                    got[state, block, px, relief] = np.concatenate([a.ravel() for ((a, _),) in ice])
                    two, twenty, most_ = texels(ice, land)
                    # (0.009 % at most over 2 levels apart, on level ground too: the land look's, by the photo's edge)
                    self.assertLessEqual(two, 0.02)
                    self.assertEqual(twenty, 0.0, most_)
        woods = float((np.abs(got[ICES[1], 1024.0, 1024, True] - got[ICES[1], 1024.0, 1024, False]) > 20).mean())
        self.assertGreater(woods, 0.01, "no wood on an island in any photo: the test sees nothing of them")

    def test_global_tiles(self):
        """Two global tiles, each in its own frame: the same lake and the same shore at one place on the earth."""
        import imagery
        with winter("real") as sc:
            world = World(2)
            for z in (5, 7, 9, 11, 13, 14):
                for px, nodes in ((256, 33), (512, 65)):
                    with self.subTest(z=z, px=px):
                        rows, = run(sc, world, True, global_pairs, z, px, nodes, seed=z * 1000 + px, n=1)
                        place, _, rise = most(rows)
                        texel = sc.EQUATOR_M / 2 ** z / (px - 2 * imagery.gutter(px)) / sc.WATER_CELL_M
                        self.assertLessEqual(place, max(PLACE, PLACE_TEXEL * texel))
                        self.assertLessEqual(rise, RISE)

    def test_the_shares_are_the_place_s(self):
        """Two global tiles' shares differ by no more than the place they were asked at does: no step of a window or a level."""
        with winter("real") as sc:
            world = World(3)
            for z in (8, 10, 12):
                with self.subTest(z=z):
                    rows, = run(sc, world, False, global_pairs, z, 256, 33, seed=z, n=2)
                    place, shares, _ = most(rows)
                    self.assertLessEqual(shares, 2.0 * place + 1e-9)    # (a blend's: at most one share a cell each way)


if __name__ == "__main__" and "N" in os.environ:    # (N=3 python tests/test_snow_neighbours.py: the numbers the limits were set from)
    n = int(os.environ.get("N", "3"))
    with winter("real") as sc:
        w = World(int(os.environ.get("SEED", "1")))
        for relief in (False, True):
            word = ("level", "relief")[relief]
            for size, px, nodes in SIZES:
                r = run(sc, w, relief, frame_pairs, size, px, nodes, seed=int(size) + px, n=n)
                print("%-6s frame %6.0f m %4d px: place %.5f cells, shares %.5f, rise %.4f m; over 2 %.2f %%, over 20 %.3f %%, "
                      "greatest %d" % (word, size, px, *most(r[0]), *texels(*r)), flush=True)
            for z in range(5, 15):
                for px, nodes in ((256, 33), (512, 65)):
                    r = run(sc, w, relief, global_pairs, z, px, nodes, seed=z * 1000 + px, n=n)
                    print("%-6s global z%-2d %4d px: place %.5f cells, shares %.5f, rise %.4f m" % (word, z, px, *most(r[0])), flush=True)
