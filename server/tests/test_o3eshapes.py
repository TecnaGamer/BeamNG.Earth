"""A local building pack of lidar-measured shapes (server/o3eshapes.py): off by default, the shard's checks, the join
to the map's footprints, the parts drawn as measured (each roof plane's own slope), the map's parts winning, and the
pack in the keys of the tiles that read it, only those."""
import hashlib
import io
import json
import math
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import blockworker  # noqa: E402
import buildings as bld  # noqa: E402
import fast  # noqa: E402
import geodesy  # noqa: E402
import mapcells  # noqa: E402
import mapgeom  # noqa: E402
import nycmassing  # noqa: E402
import o3eshapes as o3  # noqa: E402

NATIVE = fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= nycmassing.NATIVE
LAT, LON = 45.0, 10.0                   # (nowhere in particular: the pack says where it is)
KEY = mapcells.cell_of(LAT, LON)
CELL = geodesy.EnuFrame(*KEY.center(), 0.0)
BOX = (-256, -256, 256, 256)


def rect(x, y, w, d):
    return np.array([(x, y), (x + w, y), (x + w, y + d), (x, y + d)], np.float64)


def turned(ring, deg):
    a, c = math.radians(deg), ring.mean(0)
    r = ring - c
    return np.stack([r[:, 0] * math.cos(a) - r[:, 1] * math.sin(a),
                     r[:, 0] * math.sin(a) + r[:, 1] * math.cos(a)], 1) + c


def lonlat(r):
    la, lo, _ = CELL.enu_to_geodetic(r[:, 0], r[:, 1], 0.0)
    return np.stack([lo, la], 1)


def q(r):
    return np.rint(lonlat(np.asarray(r, np.float64))[:, ::-1] / o3.DEG).astype(np.int64)


def arrays(recs):
    """The shard's arrays (as open3dEarth's bne_pack.encode) of [(point, area, [(ring, bot, top, rise, dir)])]."""
    ps = [(p, q([r[0]])[0]) for r in recs for p in r[2]]
    return {"pt": np.concatenate([q([r[0]]) for r in recs]).astype(np.int32),
            "area": np.array([r[1] for r in recs], np.float32), "nparts": np.array([len(r[2]) for r in recs], np.uint16),
            "bot": np.array([round(p[1] * 100) for p, _ in ps], np.int32),
            "top": np.array([round(p[2] * 100) for p, _ in ps], np.int32),
            "rise": np.array([round(p[3] * 100) for p, _ in ps], np.int32),
            "dir": np.array([round(p[4] * 100) for p, _ in ps], np.uint16),
            "pnv": np.array([len(p[0]) for p, _ in ps], np.uint16),
            "xy": np.concatenate([q(p[0]) - c for p, c in ps]).astype(np.int32)}


def shard(recs, **change):
    b = io.BytesIO()
    np.savez_compressed(b, **dict(arrays(recs), **change))
    return b.getvalue()


OUT = rect(10, 10, 20, 12)
GABLE = ((20.0, 16.0), 240.0, [(rect(10, 10, 20, 6), 0.0, 11.0, 4.0, 180.0), (rect(10, 16, 20, 6), 0.0, 11.0, 4.0, 0.0)])
STEPS = ((20.0, 16.0), 240.0, [(OUT, 0.0, 9.0, 0.0, 0.0), (rect(12, 12, 6, 6), 9.0, 12.5, 0.0, 0.0)])


def layer(rings, **attrs):
    ids = np.array([f"B{i}" for i in range(len(rings))])
    f = mapgeom.build("buildings", ids, [(mapgeom.POLYGON, [[lonlat(np.vstack([r, r[:1]]))]]) for r in rings])
    n = len(rings)
    for k, v in {"class": ["house"] * n, "height": [6.0] * n, "min_height": [np.nan] * n, **attrs}.items():
        f.attrs[k] = np.array(v, object if isinstance(v[0], str) or v[0] is None else np.float64)
    return f


class PackCase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name
        p = mock.patch.dict(o3._PACKS, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def write(self, body, listed=None, **doc):
        d = os.path.join(self.dir, str(KEY.z), str(KEY.x))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{KEY.y}.npz"), "wb") as fh:
            fh.write(body)
        m = {"kind": o3.KIND, "format": o3.FORMAT, "built": "x", "credit": "test",
             "cells": {str(KEY): {"buildings": 1, "sha256": hashlib.sha256(listed or body).hexdigest()}}, **doc}
        with open(os.path.join(self.dir, "manifest.json"), "w") as fh:
            json.dump(m, fh)

    def on(self):
        o3._PACKS.clear()                   # (a new process)
        return mock.patch.dict(os.environ, {"BNE_O3E_SHAPES_DIR": self.dir})


class PackTest(PackCase):
    def test_off_reads_nothing(self):
        self.write(shard([GABLE]))
        with mock.patch.dict(os.environ), mock.patch.object(o3, "Pack", side_effect=AssertionError("read")):
            os.environ.pop("BNE_O3E_SHAPES_DIR", None)
            self.assertIsNone(o3.records(CELL, *BOX))
            self.assertIsNone(o3.key_part(CELL, BOX))

    def test_round_trip(self):
        self.write(shard([STEPS]))
        with self.on():
            r = o3.records(CELL, *BOX)
        self.assertEqual(len(r), 1)
        self.assertEqual(r.top(0), 12.5)
        self.assertEqual([p[1] for p in r.parts(0)], [(9.0, 0.0), (3.5, 9.0)])
        np.testing.assert_allclose(r.parts(0)[0][0], np.vstack([OUT, OUT[:1]]), atol=0.02)

    def test_a_shard_the_manifest_does_not_list_is_not_used(self):
        import revisit
        self.write(shard([GABLE]), listed=b"another build")
        before = revisit.faults()
        with self.on():
            self.assertIsNone(o3.records(CELL, *BOX))
        self.assertGreater(revisit.faults(), before, "the tile is not kept as if there were none")
        os.remove(os.path.join(self.dir, f"{KEY}.npz"))
        before = revisit.faults()
        with self.on():
            self.assertIsNone(o3.records(CELL, *BOX))
        self.assertGreater(revisit.faults(), before, "nor when the listed shard is gone")

    def test_other_manifests_are_no_pack(self):
        for doc in ({"kind": "other"}, {"format": 2}, {"cells": {"14/../x": {"sha256": ""}}}, {"cells": {str(KEY): {}}},
                    {"cells": {f"14/0{KEY.x}/{KEY.y}": {"sha256": "0"}}}, {"cells": []}):
            self.write(shard([GABLE]), **doc)
            with self.on():
                self.assertIsNone(o3.records(CELL, *BOX), doc)
                self.assertIsNone(o3.key_part(CELL, BOX), doc)

    def test_bad_shards(self):
        self.assertEqual(o3.decode(b"not a zip"), {})
        a = arrays([GABLE])
        for bad in ({"pnv": a["pnv"] + 1}, {"rise": a["rise"] + 5000}, {"top": a["top"] * 0}, {"bot": a["bot"] - 1},
                    {"area": a["area"] * np.nan}, {"area": a["area"] * 0}, {"xy": a["xy"].astype(np.float64)},
                    {"nparts": a["nparts"] * 0}, {"dir": a["dir"][:1]}, {"top": a["top"] + 200000}):
            self.assertEqual(o3.decode(shard([GABLE], **bad)), {}, bad)
        with mock.patch.object(o3, "MAX_SHARD_BYTES", 100):
            self.assertEqual(o3.decode(shard([GABLE])), {})


class KeyTest(PackCase):
    def test_only_tiles_that_read_the_pack_are_keyed_on_it(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("BNE_O3E_SHAPES_DIR", None)
            off = blockworker._nyc_key(CELL, BOX, self.dir)
        self.assertIsNone(off, "the key as before")
        self.write(shard([GABLE]))
        far = geodesy.EnuFrame(LAT + 1.0, LON, 0.0)
        with self.on():
            one = blockworker._nyc_key(CELL, BOX, self.dir)
            self.assertIsNone(blockworker._nyc_key(far, BOX, self.dir))
            self.assertIsNone(o3.records(far, *BOX))
        self.assertIsNotNone(one)
        self.write(shard([STEPS]))              # (another pack in its place: another key)
        with self.on():
            self.assertNotEqual(blockworker._nyc_key(CELL, BOX, self.dir), one)

    def test_every_tile_with_records_is_keyed(self):
        """A tile whose padded box only just reaches a cell reads and names it alike."""
        self.write(shard([GABLE]))
        w = KEY.size_m()[0] / 2
        with self.on(), mock.patch.object(o3, "Records", side_effect=lambda *a: "read"):
            got = []
            for d in range(-20, 21, 4):
                x0 = w + o3.PAD_M + d
                box = (x0, -50.0, x0 + 256, 200.0)
                got.append(o3.key_part(CELL, box) is not None)
                self.assertEqual(o3.records(CELL, *box) == "read", got[-1], d)
        self.assertEqual((got[0], got[-1]), (True, False))


@unittest.skipUnless(NATIVE, "earthfast with nyc_massing_match")
class TileTest(PackCase):
    def items(self, f, recs=None, part_layers=()):
        got = None
        if recs is not None:
            self.write(shard(recs))
            with self.on():
                got = o3.records(CELL, *BOX)
        return bld.tile_buildings(CELL, *BOX, [f], lambda la, lo: np.zeros(np.shape(la)), part_layers=part_layers,
                                  shapes=got)

    def roof_z(self, items, pts):
        """The drawn roofs' height at pts (CELL's frame): the meshes' up-facing triangles, the highest at each."""
        z = np.full(len(pts), -np.inf)
        p = np.asarray(pts, np.float64) - [BOX[0], BOX[1]]
        for spec, gmin, gmax in items:
            m = bld.Mesh()
            mats = {}

            class Mats(dict):
                def __missing__(self, k):
                    return mats.setdefault(k, (len(mats), (255, 255, 255, 255)))
            bld._roof(m, spec, spec.ring, spec.height + (spec.min_h or 0.0), Mats())
            for a, b, c in np.asarray(m.P).reshape(-1, 3)[np.asarray(m.T, np.int64).reshape(-1, 3)]:
                det = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])
                if det <= 1e-9:
                    continue
                u = ((p[:, 0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (p[:, 1] - a[1])) / det
                v = ((b[0] - a[0]) * (p[:, 1] - a[1]) - (p[:, 0] - a[0]) * (b[1] - a[1])) / det
                on = (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9)
                z[on] = np.maximum(z[on], a[2] + u[on] * (b[2] - a[2]) + v[on] * (c[2] - a[2]))
        return z

    def test_a_measured_gable_is_drawn_as_measured(self):
        items = self.items(layer([OUT]), [GABLE])
        self.assertEqual(len(items), 2)
        x, y = np.meshgrid(np.linspace(11, 29, 7), np.linspace(10.5, 21.5, 9))
        pts = np.c_[x.ravel(), y.ravel()]
        want = 11.0 - 4.0 * np.abs(pts[:, 1] - 16.0) / 6.0
        np.testing.assert_allclose(self.roof_z(items, pts), want, atol=0.03)

    def test_a_slope_across_the_corner_keeps_its_direction(self):
        """A plane falling diagonally over a square footprint is drawn that way, not along the footprint's sides."""
        ring = rect(10, 10, 12, 12)
        d = math.radians(45.0)                  # (down to the north-east)
        rec = ((16.0, 16.0), 144.0, [(ring, 0.0, 9.0, 3.0, 45.0)])
        pts = np.array([[11, 11], [16, 16], [21, 21], [21, 11], [11, 21]], np.float64)
        t = pts[:, 0] * math.sin(d) + pts[:, 1] * math.cos(d)
        c = ring[:, 0] * math.sin(d) + ring[:, 1] * math.cos(d)
        want = 9.0 - 3.0 * (t - c.min()) / (c.max() - c.min())
        np.testing.assert_allclose(self.roof_z(self.items(layer([ring]), [rec]), pts), want, atol=0.03)

    def test_a_turned_building(self):
        ring = turned(OUT, 30.0)
        c = OUT.mean(0)

        def t30(r):
            return turned(np.vstack([r, 2 * c - r]), 30.0)[:len(r)]
        a = t30(rect(10, 10, 20, 6))
        b = t30(rect(10, 16, 20, 6))
        # (30 degrees counter-clockwise: south, 180, becomes 150; north, 0, becomes 330)
        rec = (tuple(c + 0.01), 240.0, [(a, 0.0, 11.0, 4.0, 150.0), (b, 0.0, 11.0, 4.0, 330.0)])
        pts = t30(np.array([[12.0, 11.0], [20.0, 13.0], [28.0, 15.5], [12.0, 21.0], [25.0, 17.0]]))
        want = 11.0 - 4.0 * np.array([5.0, 3.0, 0.5, 5.0, 1.0]) / 6.0
        np.testing.assert_allclose(self.roof_z(self.items(layer([ring]), [rec]), pts), want, atol=0.04)

    def test_flat_levels(self):
        items = self.items(layer([OUT]), [STEPS])
        self.assertEqual(sorted((round(s.min_h or 0.0, 2), round((s.min_h or 0.0) + s.height, 2)) for s, _, _ in items),
                         [(0.0, 9.0), (9.0, 12.5)])

    def test_whole_meshes(self):
        """Walls, roofs and the coarse detail of buildings from a pack, near and far."""
        items = self.items(layer([OUT]), [GABLE]) + self.items(layer([OUT]), [STEPS])
        self.assertEqual(len(items), 4)
        for lite in (False, True):
            for m in bld.build_parts(items, lite=lite, with_lod=not lite):
                self.assertGreater(len(m[2]), 0)
                self.assertTrue(np.isfinite(np.asarray(m[0])).all())

    def test_the_rest_stays_the_maps(self):
        def tops(items):
            return sorted((s.roof, round(s.height, 2), len(s.ring)) for s, _, _ in items)
        for f in (layer([rect(60, 60, 20, 12)]),                            # (no record there)
                  layer([rect(10, 10, 60, 60)]),                            # (another size)
                  layer([OUT], min_height=[4.0], height=[9.0]),             # (raised)
                  layer([OUT], roof_shape=["dome"])):                       # (a mapped dome)
            self.assertEqual(tops(self.items(f, [GABLE])), tops(self.items(f)))

    def test_map_parts_win(self):
        f = layer([OUT])
        f.attrs["has_parts"] = np.array([1.0])
        r = np.vstack([OUT, OUT[:1]])
        parts = mapgeom.build("building_parts", np.array(["p1"]), [(mapgeom.POLYGON, [[lonlat(r)]])])
        for k, v in {"building_id": np.array(["B0"], object), "height": np.array([33.0]),
                     "min_height": np.array([np.nan]), "num_floors": np.array([np.nan]),
                     "min_floor": np.array([np.nan])}.items():
            parts.attrs[k] = v
        items = self.items(f, [GABLE], part_layers=[parts])
        self.assertEqual([round(s.height) for s, _, _ in items], [33])


if __name__ == "__main__":
    unittest.main()
