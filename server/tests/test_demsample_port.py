"""The elevation sampler after PR #2426 (Rust hands its tile and polar requests to the host and is resumed with the
answers) against the kernel it replaced, bit for bit: the heights, every request in its order, and the refusals.

GOLDEN, MOVED and REFUSED hold the answers of the old code: the native module committed at 1967ddd51 (739:
earthfast.dem_sample, which called fetch and polar from Rust). To make them again, unpack that commit's server folder
somewhere and give it to this file:
    python3 -B server/tests/test_demsample_port.py --golden OLD/server
It imports only that folder's modules and prints the three tables.
The coordinates are integers over powers of two and the tiles' heights an integer hash (no random generator, no libm:
the projection is the kernel's own), so they are the same on every machine; a NaN's sign and payload are the CPU's
choice, so every NaN is hashed as the same one."""
import functools
import hashlib
import sys
import threading
import types
import unittest
from pathlib import Path

import numpy as np

OLD = sys.argv[2] if sys.argv[1:2] == ["--golden"] else None      # (the old code's server folder)
sys.path.insert(0, OLD or str(Path(__file__).resolve().parents[1]))
import dem  # noqa: E402
import fast  # noqa: E402

Z, T = 9, 16                                        # 512 tiles round the world: 0.703 degrees of longitude each
FROM_LAT = 84.875                                   # the polar DEM's from here on
MANY = 5000                                         # (over the kernel's 4096 points for work without the GIL)
LIMITS = dict(zoom=Z, tile=T, from_lat=FROM_LAT, max_tiles=1024, sparse_min=16, sparse_ratio=4, sparse_group=2)


def noise(n, salt):
    """n integers 0 .. 65535 without a pattern: an integer hash of the index."""
    v = (np.arange(n, dtype=np.uint64) * np.uint64(374761393) + np.uint64(salt * 1274126177)) & np.uint64(0xffffffff)
    v = ((v ^ (v >> np.uint64(13))) * np.uint64(1103515245)) & np.uint64(0xffffffff)
    return ((v ^ (v >> np.uint64(16))) & np.uint64(65535)).astype(np.int64)


def spread(n, lat, lon, height, width, salt=1):
    """n points without a pattern in a box from (lat, lon), height x width degrees (64ths at the finest)."""
    return (lat + noise(n, salt) * (height / 65536.0), lon + noise(n, salt + 1) * (width / 65536.0))


def joined(*parts):
    return tuple(np.concatenate(p) for p in zip(*parts))


def heights(key, t=T):
    """A tile's heights (32nds of a metre)."""
    _z, x, y = key
    return (noise(t * t, 7919 * x + y).reshape(t, t) - 9000).astype(np.float32) / np.float32(32)


def with_holes(key):
    a = heights(key)
    a[3:5, 2:9], a[9, 9], a[12, 1] = np.nan, np.inf, -np.inf
    return a


def unaligned(key):
    buf = np.zeros(T * T * 4 + 1, np.uint8)
    a = np.frombuffer(buf.data, np.float32, T * T, 1).reshape(T, T)
    a[:] = heights(key)
    return a


def polar_heights(la, lo):
    return np.where(np.isnan(la), -5.0, la * 4.0 - lo / 8.0)


class Host:
    """The tile store and the polar DEM of one sample, and what it asked them in its order."""

    def __init__(self, tile=heights, polar=polar_heights, tiles=list):
        self.tile, self.answer, self.kind = tile, polar, tiles
        self.asked, self.tiles_asked, self.polar_calls = [], 0, 0

    def fetch(self, keys):
        self.asked.append(repr(keys))
        self.tiles_asked += len(keys)
        return self.kind(self.tile(k) for k in keys)

    def polar(self, la, lo):
        self.asked.append(digest(la, lo))
        self.polar_calls += 1
        return self.answer(la, lo)


def digest(*arrays):
    h = hashlib.sha256()
    for a in arrays:
        a = np.array(a)
        a = a.astype(a.dtype.newbyteorder("<"))
        a[np.isnan(a)] = np.nan
        h.update(f"{a.dtype.str}{a.shape}".encode())
        h.update(a.tobytes())
    return h.hexdigest()[:32]


def sample(points, host, **limits):
    return fast._ef.dem_sample(*points, *{**LIMITS, **limits}.values(), host.fetch, host.polar)


_CAPS = joined(spread(40, 80.0, 10.0, 4.0, 4.0), spread(30, 85.0, 10.0, 4.0, 8.0, 3),
               spread(40, 81.0, 11.0, 3.0, 3.0, 5), spread(9, -89.0, -20.0, 4.0, 8.0, 7))
_WORLD = spread(300, -80.0, -180.0, 160.0, 360.0)
_ROAD = (40.0 + np.arange(400) / 64.0, -100.0 + np.arange(400) / 32.0)
_FAR_PAIR = joined(spread(20, 40.0, 10.0, 0.5, 0.5), spread(20, 46.0, 18.0, 0.5, 0.5, 3),
                   spread(20, 40.0, 10.0, 0.5, 0.5, 5))
_EAST = (np.arange(64) / 32.0 + 359.0) % 360.0 - 180.0      # from 179 degrees east over the antimeridian
# name: (the points' lat and lon, the limits other than LIMITS', the host's arguments)
CASES = {
    "no point": ((np.zeros(0), np.zeros(0)), {}, {}),
    "one point": ((np.array([40.71875]), np.array([-73.984375])), {}, {}),
    "the corner of a tile": ((np.array([0.0]), np.array([0.0])), {}, {}),
    "a few tiles": (spread(200, 40.0, -74.0, 1.0, 2.0), {}, {}),
    "many points, a few tiles": (spread(MANY, 40.25, -73.75, 0.25, 0.5), {}, {}),
    "many points and tiles": (spread(MANY, 40.0, -76.0, 4.0, 8.0), {}, {}),
    "over the antimeridian": ((np.arange(64) / 64.0 - 17.0, _EAST), {}, {}),
    "back over the antimeridian": ((np.arange(64) / 64.0 - 17.0, -_EAST), {}, {}),
    "turns round the world": ((np.full(5, 12.5), np.array([30.5, 390.5, -329.5, 750.75, 30.25])), {}, {}),
    "the last rows": (joined(spread(50, 84.0, 5.0, 0.75, 1.0), spread(50, 84.0, 5.0, 0.75, 1.0, 3)), {}, {}),
    "past the last rows": (joined(spread(50, 84.0, 5.0, 4.0, 1.0), spread(50, 84.0, 5.0, 4.0, 1.0, 3)),
                           dict(from_lat=90.0), {}),
    "the last rows of the south": (spread(50, -88.0, 5.0, 4.0, 1.0), dict(from_lat=90.0), {}),
    "groups, the box too large": (_WORLD, dict(max_tiles=16), {}),
    "groups of a tile each": (_WORLD, dict(max_tiles=4), {}),
    "groups, few points": (_FAR_PAIR, {}, {}),
    "groups along a road": (_ROAD, {}, {}),
    "groups in groups": (_WORLD, dict(max_tiles=1024), {}),
    "groups in groups, others": (joined(_ROAD, _WORLD, _FAR_PAIR), dict(max_tiles=100, sparse_group=3), {}),
    "a small group before a large one": (joined(spread(3, 40.0, 10.0, 0.25, 0.25),
                                                spread(MANY, 40.0, 40.0, 0.5, 0.5, 3),
                                                spread(4, 40.0, 70.0, 0.25, 0.25, 5)), {}, {}),
    "groups over the antimeridian": (spread(60, -10.0, 150.0, 20.0, 60.0), {}, {}),
    "caps": (_CAPS, {}, {}),
    "caps, no polar DEM": (_CAPS, {}, dict(polar=lambda la, lo: None)),
    "caps alone": (spread(30, 85.0, 10.0, 4.0, 8.0), {}, {}),
    "caps and groups": (joined(_WORLD, _CAPS), dict(max_tiles=64), {}),
    "caps, many points": (joined(spread(MANY, 84.0, 10.0, 0.5, 0.5), spread(MANY, 85.0, 10.0, 1.0, 1.0, 3)), {}, {}),
    "a NaN latitude": ((np.array([40.0, np.nan, 40.25]), np.array([10.0, 10.0, 10.25])), {}, {}),
    "an infinite latitude": ((np.array([40.0, np.inf, -np.inf]), np.array([10.0, 10.0, 10.25])), {}, {}),
    "holes in the tiles": (spread(300, 40.0, -74.0, 1.0, 2.0), {}, dict(tile=with_holes)),
    "tiles from a generator": (spread(200, 40.0, -74.0, 1.0, 2.0), {}, dict(tiles=iter)),
    "tiles in a tuple": (spread(200, 40.0, -74.0, 1.0, 2.0), {}, dict(tiles=tuple)),
    "tiles not aligned": (spread(200, 40.0, -74.0, 1.0, 2.0), {}, dict(tile=unaligned)),
    "tiles as views": (spread(200, 40.0, -74.0, 1.0, 2.0), {}, dict(tile=lambda k: heights(k, 2 * T)[::-2, ::2].T)),
    "a tile of one number": (spread(200, 40.0, -74.0, 1.0, 2.0), {},
                             dict(tile=lambda k: np.broadcast_to(np.float32(k[1]), (T, T)))),
    "views of the points": (tuple(a[::-3] for a in spread(600, 40.0, -74.0, 1.0, 2.0)), {}, {}),
}


def answer(case):
    points, limits, host = CASES[case]
    host = Host(**host)
    out = sample(points, host, **limits)
    asked = hashlib.sha256("\n".join(host.asked).encode()).hexdigest()[:16]
    return digest(out), len(host.asked) - host.polar_calls, host.tiles_asked, host.polar_calls, asked


def moved(case_points, lat):
    """A polar DEM that moves the caller's points while it is asked: the first call sets their latitudes to lat."""
    points = tuple(a.copy() for a in case_points)
    todo = [lat]

    def polar(la, lo):
        if todo:
            points[0][:] = todo.pop()
        return polar_heights(la, lo)
    return points, polar


def moved_points():
    """The points inside the caps are read again after the polar DEM, by the first mask: one of them now past the caps
    is sampled as the others in a box, and asked of the polar DEM in a group."""
    out = {}
    for what, limits in dict(box=dict(max_tiles=1 << 16, sparse_min=1 << 16), groups={},
                             others=dict(max_tiles=16)).items():
        lat = _CAPS[0].copy()
        lat[[3, 50, 75]] = 86.0, 20.0, 85.5
        points, polar = moved(_CAPS, lat)
        host = Host(polar=polar)
        got = sample(points, host, **limits)
        out[what] = (digest(got), len(host.asked) - host.polar_calls, host.polar_calls,
                     hashlib.sha256("\n".join(host.asked).encode()).hexdigest()[:16])
    return out


def resized():
    points = tuple(a.copy() for a in _CAPS)

    def polar(la, lo):
        points[0].resize(len(points[0]) - 1, refcheck=False)
        return polar_heights(la, lo)
    return sample(points, Host(polar=polar))


def fails(key):
    raise KeyError(key)


_P = spread(200, 40.0, -74.0, 1.0, 2.0)
REFUSALS = {
    "lengths": lambda: sample((_P[0], _P[1][1:]), Host()),
    "zoom": lambda: sample(_P, Host(), zoom=31),
    "tile": lambda: sample(_P, Host(), tile=1),
    "max_tiles": lambda: sample(_P, Host(), max_tiles=0),
    "sparse_group": lambda: sample(_FAR_PAIR, Host(), sparse_group=0),
    "groups without end": lambda: sample(_P, Host(), max_tiles=1),
    "NaN longitude": lambda: sample((_P[0], np.where(np.arange(200) == 7, np.nan, _P[1])), Host()),
    "infinite longitude": lambda: sample((_P[0], np.where(np.arange(200) == 7, np.inf, _P[1])), Host()),
    "longitude far out": lambda: sample((_P[0], _P[1] + 2.0 ** 52), Host()),
    "all past the last rows": lambda: sample((np.full(3, 89.0), np.arange(3.0)), Host(), from_lat=90.0),
    "a tile less": lambda: sample(_P, Host(tiles=lambda a: list(a)[1:])),
    "a tile more": lambda: sample(_P, Host(tiles=lambda a: [*a, heights((Z, 1, 1))])),
    "another tile size": lambda: sample(_P, Host(tile=lambda k: heights(k, T + 1))),
    "polar heights less": lambda: sample(_CAPS, Host(polar=lambda la, lo: polar_heights(la, lo)[1:])),
    "points resized": resized,
    "float64 tiles": lambda: sample(_P, Host(tile=lambda k: heights(k).astype(np.float64))),
    "flat tiles": lambda: sample(_P, Host(tile=lambda k: heights(k).ravel())),
    "no tiles": lambda: sample(_P, Host(tiles=lambda a: None)),
    "float32 points": lambda: sample((_P[0].astype(np.float32), _P[1]), Host()),
    "points in rows": lambda: sample((_P[0].reshape(2, -1), _P[1].reshape(2, -1)), Host()),
    "polar float32": lambda: sample(_CAPS, Host(polar=lambda la, lo: polar_heights(la, lo).astype(np.float32))),
    "fetch fails": lambda: sample(_P, Host(tile=fails)),
    "polar fails": lambda: sample(_CAPS, Host(polar=lambda la, lo: fails("polar"))),
}


def refusal(case):
    """The error's type, and its words where they are the kernel's own."""
    try:
        REFUSALS[case]()
    except Exception as e:
        return type(e).__name__, str(e) if isinstance(e, (ValueError, RecursionError)) else ""
    return "none", ""


# case: (digest of the heights, tile requests, tiles asked, polar requests, digest of the requests)
GOLDEN = {
    "no point": ("64578373a8a80ad1966c3cce7de4dc48", 0, 0, 0, "e3b0c44298fc1c14"),
    "one point": ("efbea22903c19a941c4f931b167a4c23", 1, 1, 0, "49d2ca7cd77bb7d7"),
    "the corner of a tile": ("5acd9391f330f5bf9443b4e7d1a25d20", 1, 4, 0, "d638b6d5ee290ecb"),
    "a few tiles": ("c479f0b55f5d7924a244883498d830b7", 1, 10, 0, "aa3725274c33a221"),
    "many points, a few tiles": ("e8f70ae5e1b5bfb0a547458957a82891", 1, 2, 0, "b598f5b883e06af3"),
    "many points and tiles": ("7099985cb59a1907a4628b3d0137cac6", 1, 104, 0, "c3ef4d3023e8676d"),
    "over the antimeridian": ("4941f67d39c659876afc4f3a326673ca", 1, 5, 0, "ee060dfd1d9fe799"),
    "back over the antimeridian": ("edbeb292506e96be92effd3652e2dee0", 1, 5, 0, "696bb784181e0710"),
    "turns round the world": ("69548db6b5671a10e0a4dda62e49aadb", 1, 2, 0, "da6664eaf871245a"),
    "the last rows": ("fa06d7c41e16b68ab83ca7bf0ede279d", 1, 23, 0, "752028f8e0fd35fa"),
    "past the last rows": ("23843f772c2ae673526b46daff5f03ed", 1, 21, 0, "894b0de541a75daf"),
    "the last rows of the south": ("5839de303e4553ad4a47ac96e5609bb5", 1, 12, 0, "bd088c02cf2e97c8"),
    "groups, the box too large": ("3717134e6d81649d4e8a2612d134cff2", 299, 328, 0, "7e4ec8509ec80563"),
    "groups of a tile each": ("3717134e6d81649d4e8a2612d134cff2", 300, 328, 0, "75ec44914d17368d"),
    "groups, few points": ("d9b26db4546f42412498fd2223eed366", 4, 8, 0, "9869bf0df32e7448"),
    "groups along a road": ("4a81168147ec878455b2183881b27a4e", 16, 51, 0, "44ea195e3e59da23"),
    "groups in groups": ("3717134e6d81649d4e8a2612d134cff2", 294, 328, 0, "d59c31093f7905db"),
    "groups in groups, others": ("3db772f2bb459f0b476cb0fd24f94dda", 297, 374, 0, "9d1e57ca684efc2b"),
    "a small group before a large one": ("b9ed5a7c2867d5538f5d4e0fe6015088", 3, 6, 0, "9e30ac1f99a7b06b"),
    "groups over the antimeridian": ("13494a000f06e5ff3a27c35150b961a2", 57, 70, 0, "3343e9b5e2ba1c67"),
    "caps": ("f007563475aded4cc82e4d484fbca38e", 1, 72, 1, "b11c02988198dfba"),
    "caps, no polar DEM": ("0ab1ac5e7ae677ee6a29888c117e8c34", 1, 72, 1, "b11c02988198dfba"),
    "caps alone": ("ec20f66b10397cb432da31f03fbd7c71", 0, 0, 1, "9ace59fe916e5375"),
    "caps and groups": ("5adaffd31a70bf92aef18a9e895f6ae1", 309, 400, 1, "c3ae6d00e5a398d6"),
    "caps, many points": ("189c6f1520ef81f1caec89eb8512a312", 1, 8, 1, "96fd6c9bec10827e"),
    "a NaN latitude": ("906ca1dc374707f440cf3d798b60eac9", 1, 1, 1, "062050c90bdaed37"),
    "an infinite latitude": ("0f389b34560d376f626addfd84ec00f1", 1, 1, 1, "d03dc9b5ef8a94ae"),
    "holes in the tiles": ("0107530a420590a21998f4c0e452e6d5", 1, 11, 0, "9fca5c71bbd963a7"),
    "tiles from a generator": ("c479f0b55f5d7924a244883498d830b7", 1, 10, 0, "aa3725274c33a221"),
    "tiles in a tuple": ("c479f0b55f5d7924a244883498d830b7", 1, 10, 0, "aa3725274c33a221"),
    "tiles not aligned": ("c479f0b55f5d7924a244883498d830b7", 1, 10, 0, "aa3725274c33a221"),
    "tiles as views": ("79768229857007f1f85d7c2c7fc8dae2", 1, 10, 0, "aa3725274c33a221"),
    "a tile of one number": ("51d1e18e86552c4bb3315ba8e96df618", 1, 10, 0, "aa3725274c33a221"),
    "views of the points": ("5cf577ece5d7974fa4f846a016d2765e", 1, 12, 0, "b59cf5f8e47d4a11"),
}
# moved_points()
MOVED = {
    "box": ("d4592e29f59ffddc28cce73c0615ac1b", 1, 1, "f029a797b72d6e46"),
    "groups": ("d173fb014981a77f46f3252e1b98238e", 44, 3, "288c6259f0155f17"),
    "others": ("d173fb014981a77f46f3252e1b98238e", 27, 3, "57a6cacf6c60b765"),
}
REFUSED = {
    "lengths": ("ValueError", "dem_sample: lat and lon differ in length"),
    "zoom": ("ValueError", "dem_sample: zoom up to 30, tiles of 2 to 2^20 pixels, up to 2^20 a box"),
    "tile": ("ValueError", "dem_sample: zoom up to 30, tiles of 2 to 2^20 pixels, up to 2^20 a box"),
    "max_tiles": ("ValueError", "dem_sample: zoom up to 30, tiles of 2 to 2^20 pixels, up to 2^20 a box"),
    "sparse_group": ("ValueError", "dem_sample: sparse_group must be positive"),
    "groups without end": ("RecursionError", "dem.sample: maximum recursion depth exceeded"),
    "NaN longitude": ("ValueError", "cannot convert float NaN to integer"),
    "infinite longitude": ("ValueError", "cannot convert float NaN to integer"),
    "longitude far out": ("ValueError", "dem.sample: a longitude too far out for the tile arithmetic"),
    "all past the last rows": ("ValueError", "bilinear_tiles: tiles must fill ny x nx"),
    "a tile less": ("ValueError", "dem_sample: fetch returned another number of tiles than asked"),
    "a tile more": ("ValueError", "dem_sample: fetch returned another number of tiles than asked"),
    "another tile size": ("ValueError", "bilinear_tiles: every tile must be tile x tile"),
    "polar heights less": ("ValueError", "dem_sample: polar returned another number of heights"),
    "points resized": ("ValueError", "dem_sample: lat / lon changed length"),
    "float64 tiles": ("TypeError", ""),
    "flat tiles": ("TypeError", ""),
    "no tiles": ("TypeError", ""),
    "float32 points": ("TypeError", ""),
    "points in rows": ("TypeError", ""),
    "polar float32": ("TypeError", ""),
    "fetch fails": ("KeyError", ""),
    "polar fails": ("KeyError", ""),
}


def native_threads():
    """How many threads have native frames under them, asked from a thread of its own (which does not count itself)."""
    got = []
    t = threading.Thread(target=lambda: got.append(fast._ef.exit_guard_counts()))
    t.start()
    t.join()
    return got[0][0] - 1


class DemsamplePortTest(unittest.TestCase):
    maxDiff = None

    def test_the_old_heights_and_requests_bit_for_bit(self):
        self.assertEqual(sorted(CASES), sorted(GOLDEN))
        for case, want in GOLDEN.items():
            with self.subTest(case=case):
                self.assertEqual(answer(case), want)

    def test_points_moved_by_the_polar_dem(self):
        self.assertEqual(moved_points(), MOVED)

    def test_the_old_refusals(self):
        self.assertEqual(sorted(REFUSALS), sorted(REFUSED))
        for case, want in REFUSED.items():
            with self.subTest(case=case):
                self.assertEqual(refusal(case), want)

    def test_a_sample_inside_a_fetch(self):
        """A fetch that samples itself (a stand-in made from a coarser zoom) has a state of its own."""
        points, limits, _host = CASES["groups in groups, others"]
        inner = []

        def tile(key):
            inner.append(answer("groups, few points"))
            return heights(key)
        host = Host(tile=tile)
        few = tuple(a[::25] for a in points)
        self.assertEqual(digest(sample(few, host, **limits)), digest(sample(few, Host(), **limits)))
        self.assertGreater(len(inner), 9)
        self.assertEqual(set(inner), {GOLDEN["groups, few points"]})

    def test_the_reads_are_counted_as_the_askers(self):
        """dem._caller, from a fetch of dem.py: the module that asked for the sample, not the code between them."""
        who = functools.partial(dem.Dem._caller, types.SimpleNamespace(_local=threading.local()))
        said, host = [], Host()
        ask = eval("lambda keys: [said.append(who()), fetch(keys)][1]",
                   dict(__name__="dem", said=said, who=who, fetch=host.fetch))
        fast._ef.dem_sample(*_P, *LIMITS.values(), ask, None)
        self.assertEqual(said, [__name__.rsplit(".", 1)[-1][:20]])

    @unittest.skipUnless(getattr(fast._ef, "DEM_SAMPLE_ABI", None) == 1, "needs DEM_SAMPLE_ABI 1 (earthfast 742)")
    def test_no_native_frame_under_the_host(self):
        """What the port is for: a thread waiting in a fetch or the polar DEM has no Rust frame under it."""
        inside, base = [], native_threads()

        def tile(key):
            inside.append(native_threads())
            return heights(key)

        def polar(la, lo):
            inside.append(native_threads())
            return polar_heights(la, lo)
        sample(_CAPS, Host(tile=tile, polar=polar))
        self.assertGreater(len(inside), 1)
        self.assertEqual(set(inside), {base})

    @unittest.skipUnless(getattr(fast._ef, "DEM_SAMPLE_ABI", None) == 1, "needs DEM_SAMPLE_ABI 1 (earthfast 742)")
    def test_answers_out_of_turn(self):
        """The answer of the other kind, a second answer and one after the end are refused."""
        def begin(points):
            return fast._ef.dem_begin(*points, *LIMITS.values())
        state, (kind, keys) = begin(_P)
        self.assertEqual(kind, "tiles")
        with self.assertRaises(ValueError):
            state.polar(None, *_P)
        state, (kind, keys) = begin(_P)
        kind, got = state.tiles([heights(k) for k in keys])
        self.assertEqual((kind, digest(got)), ("done", digest(sample(_P, Host()))))
        with self.assertRaises(ValueError):
            state.tiles([heights(k) for k in keys])
        state, (kind, _asked) = begin(_CAPS)
        self.assertEqual(kind, "polar")
        with self.assertRaises(ValueError):
            state.tiles([])


if __name__ == "__main__":
    if OLD:
        assert Path(fast._ef.__file__).parent == Path(fast.__file__).parent == Path(OLD)
        for name, table in (("GOLDEN", {c: answer(c) for c in CASES}), ("MOVED", moved_points()),
                            ("REFUSED", {c: refusal(c) for c in REFUSALS})):
            print(name + " = {")
            for key, want in table.items():
                print(f"    {key!r}: {want!r},".replace("'", '"'))     # (no name here has an apostrophe)
            print("}")
    else:
        unittest.main()
