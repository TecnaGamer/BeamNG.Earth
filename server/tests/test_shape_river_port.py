"""The .cdae shapes and the river lines in Rust (PR #2129 on wave 5) against the Python they replaced
(cdae_reference.py, riverlines_reference.py: server/cdae.py and riverlines.py of 8566ea14e): the same bytes, dtypes,
keys and errors, as every player's world is built from them. The inputs are made here from a fixed seed, with the
values where ports differ: -0.0, ties of a rounding, equal keys, empty and one-node arrays.
The reference's normals and tangents call the module's face_normal_sum and tangents, whose bodies the port moved
(cdaeshade): test_the_shading_is_numpys compares those with numpy."""
import copy
import struct
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cdae  # noqa: E402
import cdae_reference  # noqa: E402
import riverlines  # noqa: E402
import riverlines_reference  # noqa: E402


def bits(v):
    """v as something whose == is bit equality: the types, the dtypes, -0.0 and NaN count."""
    if isinstance(v, np.ndarray):
        return ("array", v.dtype.str, v.shape, v.tobytes())
    if isinstance(v, dict):
        return ("dict", [(bits(k), bits(x)) for k, x in v.items()])
    if isinstance(v, (list, tuple)):
        return (type(v).__name__, [bits(x) for x in v])
    if isinstance(v, float):
        return (type(v).__name__, struct.pack("<d", v))
    if hasattr(v, "nodes"):
        return ("river", bits((v.key, v.kind, v.flow, v.nodes)))
    return (type(v).__name__, v)


def answer(fn, *args, **kw):
    """fn's answer as bits, or the kind of error it raised."""
    try:
        return bits(fn(*args, **kw))
    except (ValueError, TypeError, IndexError, KeyError, OverflowError) as e:
        return ("raised", "CdaeError" if type(e).__name__ == "CdaeError" else type(e).__name__)


def ground(rng, n, step=1.0):
    """An n x n grid of vertices and its triangles, some heights equal, some -0.0."""
    j, i = np.mgrid[0:n, 0:n]
    z = np.round(rng.normal(0.0, 1.0, (n, n)), 1)
    z[z == 0] = -0.0
    pos = np.stack([i * step, j * step, z], -1).reshape(-1, 3).astype(np.float64)
    a = (j * n + i)[:-1, :-1].ravel()
    tris = np.concatenate([np.stack([a, a + 1, a + n + 1], -1), np.stack([a, a + n + 1, a + n], -1)])
    return pos, tris.astype(np.int64)


def shapes():
    """(name, encode's arguments) of meshes with every option the server uses."""
    rng = np.random.default_rng(2129)
    pos, tris = ground(rng, 9)
    uv = pos[:, :2] * 0.137
    uv2 = np.round(rng.uniform(-1, 1, (len(pos), 2)), 2)
    col = rng.integers(0, 256, (len(pos), 4)).astype(np.uint8)
    mats = ["a", "b", "c", "d"]
    tm = rng.integers(0, 3, len(tris)) * 1            # ("d" unused: not listed)
    nrm = rng.normal(size=(len(pos), 3))
    nrm /= np.linalg.norm(nrm, axis=1)[:, None]
    p2, t2 = ground(rng, 4, 2.5)
    lite = {"positions": p2, "tris": t2, "uvs": p2[:, :2] * 0.137, "tri_materials": np.arange(len(t2)) % 2}
    flat = np.array([[0.0, 0, 0], [1, 0, 0], [2, 0, 0], [0, 1, -0.0]])      # (a triangle without an area)
    yield "plain", dict(positions=pos, tris=tris)
    yield "uv", dict(positions=pos, tris=tris, uvs=uv, material="m")
    yield "normals", dict(positions=pos, tris=tris, normals=nrm, uvs=uv, tangent_uvs=uv2)
    yield "all", dict(positions=pos, tris=tris, normals=nrm, uvs=uv, uvs2=uv2, tangent_uvs=uv, colors=col,
                      material=mats, tri_materials=tm, object_name="road")
    yield "float32", dict(positions=pos.astype(np.float32), tris=tris.astype(np.int32), uvs=uv.astype(np.float32))
    yield "lists", dict(positions=p2.tolist(), tris=t2.tolist(), uvs=(p2[:, :2] * 0.1).tolist())
    yield "no area", dict(positions=flat, tris=np.array([[0, 1, 2], [0, 1, 3]]), uvs=flat[:, :2])
    yield "one uv", dict(positions=pos, tris=tris, uvs=np.zeros((len(pos), 2)))
    yield "lods", dict(positions=pos, tris=tris, uvs=uv, material=mats, tri_materials=tm,
                       lods=[(300.0, lite), (80, dict(lite, colors=col[:len(p2)]))])
    yield "collision only", dict(positions=pos, tris=tris, collision_only=True)
    yield "collisions", dict(positions=pos, tris=tris, uvs=uv, material=mats, tri_materials=tm,
                             collisions=[(p2, t2, np.zeros(len(t2), int)), (p2 + 3.0, t2, np.arange(len(t2)) % 3)])
    yield "one material's collisions", dict(positions=pos, tris=tris, collisions=[(p2, t2, None), (p2 - 4.0, t2, None)])
    yield "parts", dict(positions=pos, tris=tris, uvs=uv, uvs2=uv2, material=mats, tri_materials=tm,
                        parts=[lite, dict(lite, uvs2=p2[:, 1:])])
    yield "split", dict(positions=pos, tris=tris, uvs=uv, split_drawn=True)
    yield "unaligned", dict(positions=pos, tris=tris, unaligned=True)
    yield "refused", dict(positions=pos, tris=tris, collision_only=True, collisions=[(p2, t2, None)], parts=[lite])


class ShapePortTest(unittest.TestCase):
    def test_encode(self):
        for name, kw in shapes():
            for packed in (False, True):
                with self.subTest(name, packed=packed):
                    a = answer(cdae_reference.encode, **copy.deepcopy(kw), packed=packed)
                    self.assertEqual(answer(cdae.encode, **copy.deepcopy(kw), packed=packed), a)
                    self.assertEqual(a[0] == "raised", name == "refused")

    def test_encode_leaves_its_arguments(self):
        for name, kw in shapes():
            with self.subTest(name):
                was = bits(copy.deepcopy(kw))
                answer(cdae.encode, **kw)
                self.assertEqual(bits(kw), was)

    def test_the_second_uv_offsets(self):
        for name, kw in shapes():
            with self.subTest(name):
                old, new = [], []
                a = answer(cdae_reference.encode, **copy.deepcopy(kw), packed=False, uv2_spans=old)
                self.assertEqual(answer(cdae.encode, **copy.deepcopy(kw), packed=False, uv2_spans=new), a)
                self.assertEqual([tuple(map(int, s)) for s in new], [tuple(map(int, s)) for s in old])
                self.assertEqual(len(old), {"all": 1, "parts": 2}.get(name, 0))

    def test_a_mesh_past_the_index_limit(self):
        pos, tris = ground(np.random.default_rng(7), 270, 0.5)      # (72,900 vertices: split into meshes)
        for kw in ({}, {"split_drawn": True}, {"collision_only": True}):
            with self.subTest(kw):
                a = answer(cdae_reference.encode, pos, tris, uvs=pos[:, :2], packed=False, **kw)
                self.assertTrue(answer(cdae.encode, pos, tris, uvs=pos[:, :2], packed=False, **kw) == a)

    def test_decode(self):
        for name, kw in shapes():
            if name == "refused":
                continue
            for packed in (False, True):
                b = cdae_reference.encode(**copy.deepcopy(kw), packed=packed)
                with self.subTest(name, packed=packed):
                    self.assertEqual(answer(cdae.decode, b), answer(cdae_reference.decode, b))

    def test_damaged_files(self):
        """A file cut short or changed is refused by both, or read the same."""
        b = cdae_reference.encode(**dict(shapes())["all"], packed=False)
        for cut in (0, 3, 7, 8, 20, len(b) // 2, len(b) - 1):
            with self.subTest(cut=cut):
                self.assertEqual(answer(cdae.decode, b[:cut])[0], "raised")
                self.assertEqual(answer(cdae_reference.decode, b[:cut])[0], "raised")
        self.assertEqual(answer(cdae.decode, b + b"\0"), answer(cdae_reference.decode, b + b"\0"))

    def test_msgpack_values(self):
        for v in (0, 127, 128, 255, 256, 65535, 65536, 2 ** 32 - 1, -1, -32, -33, -128, -129, -32769, 1.5, -0.0, True,
                  False, "", "a" * 31, "a" * 32, "e\u0301" * 200, [], [1, "x", 2.5], list(range(20)), {},
                  {"a": 1, "b": [2, 3]}):
            with self.subTest(repr(v)[:40]):
                b = cdae_reference.packb(v) + b"\x01"
                self.assertEqual(answer(cdae.unpack_one, b, 0), answer(cdae_reference.unpack_one, b, 0))

    def test_patch_verts(self):
        def lift(k, v):
            return None if k == 2 else v * np.float32(0.5) - np.float32(0.25)
        for name, kw in shapes():
            if name == "refused":
                continue
            for packed in (False, True):
                b = cdae_reference.encode(**copy.deepcopy(kw), packed=packed)
                with self.subTest(name, packed=packed):
                    a = answer(cdae_reference.patch_verts, b, lift)
                    self.assertNotEqual(a, bits(b))
                    self.assertEqual(answer(cdae.patch_verts, b, lift), a)
                    self.assertEqual(answer(cdae.patch_verts, b, lambda k, v: None), bits(b))

    def test_the_shading_is_numpys(self):
        """face_normal_sum as numpy sums it: every triangle's first corner, then the second, then the third."""
        for n in (2, 9, 40):
            pos, tris = ground(np.random.default_rng(n), n, 0.3)
            f = np.cross(pos[tris[:, 1]] - pos[tris[:, 0]], pos[tris[:, 2]] - pos[tris[:, 0]])
            length = np.sqrt(f[:, 0] * f[:, 0] + f[:, 1] * f[:, 1] + f[:, 2] * f[:, 2])
            f = f / np.where(length > 0, length, 1.0)[:, None]
            acc = np.zeros_like(pos)
            for k in range(3):
                np.add.at(acc, tris[:, k], f)
            length = np.sqrt(acc[:, 0] * acc[:, 0] + acc[:, 1] * acc[:, 1] + acc[:, 2] * acc[:, 2])
            want = acc / np.where(length > 0, length, 1.0)[:, None]
            self.assertEqual(bits(np.asarray(cdae.face_normal_sum(pos, tris))), bits(want), n)


def river(rng, n, kind="river", wide=30.0, at=(0.0, 0.0), ids=("w1",)):
    """One river as riverlines keeps it between _widths and _pieces."""
    pts = np.cumsum(rng.uniform(-10.0, 60.0, (n, 2)), axis=0) + at
    width = np.round(np.abs(rng.normal(wide, 5.0, n)) + 1.0, 2)
    return {"ids": tuple(ids), "kind": kind, "pts": pts, "centre": pts + rng.normal(0, 2.0, (n, 2)),
            "z": np.round(rng.normal(5.0, 3.0, n), 2), "width": width, "depth": width * 0.05,
            "wet": rng.random(n) < 0.1, "into": np.zeros(n, bool)}


class RiverPortTest(unittest.TestCase):
    def test_chains(self):
        def way(i, kind, *pts):
            return (i, kind, np.array(pts, np.float64))
        p = [(k * 0.01, 50.0 + k * 0.003) for k in range(9)]
        near = (p[2][0] + 4e-8, p[2][1] - 4e-8)       # (the same key: rounded to 7 places)
        tie = (0.00000005, 0.00000015)
        cases = {
            "none": [],
            "alone": [way("b", "river", p[0], p[1])],
            "chain, listed backwards": [way("c", "river", p[4], p[5]), way("b", "river", p[2], p[3], p[4]),
                                        way("a", "river", p[0], p[1], p[2])],
            "rounded ends": [way("a", "stream", p[0], p[2]), way("b", "stream", near, p[3])],
            "kinds differ": [way("a", "river", p[0], p[1]), way("b", "stream", p[1], p[2])],
            "a fork": [way("a", "river", p[0], p[1]), way("b", "river", p[1], p[2]), way("c", "river", p[1], p[3])],
            "a join": [way("a", "river", p[0], p[2]), way("b", "river", p[1], p[2]), way("c", "river", p[2], p[3])],
            "a loop": [way("b", "canal", p[0], p[1]), way("a", "canal", p[1], p[0])],
            "a ring": [way("a", "canal", p[0], p[1], p[2], p[0])],
            "a tail on a loop": [way("a", "river", p[0], p[1]), way("b", "river", p[1], p[2]),
                                 way("c", "river", p[2], p[1])],
            "the same id twice": [way("a", "river", p[0], p[1]), way("a", "river", p[1], p[2])],
            "ties and signs": [way("a", "river", (-0.0, 0.0), tie), way("b", "river", tie, (0.0, -0.0))],
        }
        for name, ways in cases.items():
            with self.subTest(name):
                self.assertEqual(answer(riverlines.chains, ways), answer(riverlines_reference.chains, ways))

    def test_chains_of_many_ways(self):
        rng = np.random.default_rng(5)
        for turn in range(40):
            nodes = np.round(rng.uniform(-1, 1, (12, 2)), 7)
            ways = [(f"w{rng.integers(0, 99):02d}_{k}", str(rng.choice(["river", "stream"])),
                     nodes[rng.integers(0, 12, rng.integers(2, 5))]) for k in range(14)]
            self.assertEqual(answer(riverlines.chains, ways), answer(riverlines_reference.chains, ways), turn)

    def test_resample(self):
        rng = np.random.default_rng(6)
        lines = [np.zeros((1, 2)), np.zeros((3, 2)), np.array([[0.0, 0.0], [32.0, 0.0]]),
                 np.array([[0.0, 0.0], [5.0, 0.0], [5.0, 0.0], [64.0, -0.0]])]
        lines += [np.cumsum(rng.normal(0, 20, (n, 2)), axis=0) for n in (2, 3, 7, 8, 9, 130, 1000)]
        for k, xy in enumerate(lines):
            for step in (16.0, 7.3, 1e6):
                self.assertEqual(answer(riverlines._resample, xy, step),
                                 answer(riverlines_reference._resample, xy, step), (k, step))

    def test_smooth_and_median(self):
        rng = np.random.default_rng(8)
        for n in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 40, 1001):
            for v in (rng.normal(0, 9, n), np.round(rng.normal(0, 2, n)), np.full(n, -0.0)):
                self.assertEqual(answer(riverlines._smooth, v), answer(riverlines_reference._smooth, v), n)
                self.assertEqual(answer(riverlines._running_median, v, 5),
                                 answer(riverlines_reference._running_median, v, 5), n)

    def test_confluences(self):
        rng = np.random.default_rng(9)
        for turn in range(20):
            rivers = [river(rng, int(rng.integers(1, 40)), str(rng.choice(["river", "canal", "stream"])),
                            float(rng.choice([8.0, 30.0, 90.0])), rng.uniform(-300, 300, 2), (f"w{k}",))
                      for k in range(6)]
            rivers[1]["width"] = rivers[0]["width"][:1].repeat(len(rivers[1]["width"]))
            other = copy.deepcopy(rivers)
            riverlines_reference._confluences(rivers)
            riverlines._confluences(other)
            self.assertEqual(bits(other), bits(rivers), turn)

    def test_pieces_and_their_message(self):
        rng = np.random.default_rng(10)
        seen = 0
        for turn in range(40):
            rv = river(rng, int(rng.integers(2, 150)), str(rng.choice(["river", "canal", "stream"])), 30.0,
                       rng.uniform(-3000, 3000, 2), ("w1", "\u00e4w2")[:1 + turn % 2])
            rv["into"] = rng.random(len(rv["pts"])) < 0.1
            for r in (400.0, 1500.0, 9000.0):
                old = riverlines_reference._pieces(copy.deepcopy(rv), 0.0, 0.0, r)
                new = riverlines._pieces(rv, 0.0, 0.0, r)
                self.assertEqual(bits(list(new)), bits(old), (turn, r))
                self.assertEqual(bits([p.to_msg() for p in new]), bits([p.to_msg() for p in old]), (turn, r))
                seen += len(old)
        self.assertGreater(seen, 50)

    def test_message_rounding(self):
        nodes = ((0.125, -0.005, 2.675, 0.25, 0.05), (-0.001, 1e6 + 0.005, -0.0, 0.35, 12.05))
        args = ("Rk", "river", 2.0, nodes)
        self.assertEqual(bits(riverlines.River(*args).to_msg()), bits(riverlines_reference.River(*args).to_msg()))

    def test_road_clearance(self):
        rng = np.random.default_rng(11)
        a = rng.uniform(-500, 500, (200, 2))
        segs = np.c_[a, a + rng.normal(0, 60, (200, 2)), rng.choice([3.0, 4.5, 7.0], 200)]
        segs[3, 2:4] = segs[3, :2]                      # (no length)
        segs[4] = (64.0, -64.0, 128.0, -64.0, 0.0)      # (on the lattice)
        pts = np.r_[rng.uniform(-700, 700, (300, 2)), segs[:5, :2], [[64.0, -64.0], [5000.0, 0.0], [-0.0, 0.0]]]
        for name, s in (("roads", segs), ("none", []), ("one", segs[:1])):
            with self.subTest(name):
                old, new = riverlines_reference.RoadClearance(s), riverlines.RoadClearance(s)
                self.assertEqual({k: list(v) for k, v in dict(new.grid).items()}, old.grid)
                self.assertEqual(bits(new.segs), bits(old.segs))
                for search in (0.0, 60.0, 64.0, 200.0):
                    self.assertEqual(bits(new(pts, search)), bits(old(pts, search)), search)
        for bad in (np.nan, np.inf):
            s = segs.copy()
            s[7, 1] = bad
            self.assertEqual(answer(riverlines.RoadClearance, s), ("raised", "ValueError"))


if __name__ == "__main__":
    unittest.main()
