"""o3i.py: the buildings of open3dEarth's instruction files, over a stand-in of the native library (o3i_fake.py) and,
where it is built, over the library itself with the invented site in tests/data/o3i (NativeTest: the same tests).

    BNE_O3I_TEST_SITE   another site's folder for NativeTest"""
import copy
import glob
import hashlib
import json
import logging
import math
import os
import pickle
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, ".."), HERE]
import buildings as bld  # noqa: E402
import geotiles  # noqa: E402
import landmarks  # noqa: E402
import mapgeom  # noqa: E402
import o3i  # noqa: E402
import o3i_fake  # noqa: E402
import revisit  # noqa: E402
import shells  # noqa: E402

LOG = logging.getLogger("earthd.o3i")


def native_site():
    """The invented site's folder for the library itself, or None."""
    got = os.environ.get("BNE_O3I_TEST_SITE")
    if got:
        return got
    for path in sorted(glob.glob(os.path.join(HERE, "data", "o3i", "**", "latest.json"), recursive=True)):
        d = os.path.dirname(path)
        while os.path.basename(d) != "tiles" and os.path.dirname(d) != d:
            d = os.path.dirname(d)
        if os.path.basename(d) == "tiles":
            return os.path.dirname(d)
    return None


def native_why():
    try:
        o3i._load()
    except o3i.Refused as e:
        return str(e)
    return "" if native_site() else "no site in tests/data/o3i"


NATIVE_WHY = native_why()


def loops(foot):
    """The closed rings (k + 1, 2) of a foot's edges (n, 4), its corners matched within 10 mm."""
    left, out = [tuple(e) for e in np.asarray(foot).tolist()], []
    while left:
        x0, y0, x1, y1 = left.pop(0)
        ring = [(x0, y0), (x1, y1)]
        while left and math.dist(ring[-1], ring[0]) > 0.01:
            k = min(range(len(left)), key=lambda j: math.dist(left[j][:2], ring[-1]))
            if math.dist(left[k][:2], ring[-1]) > 0.01:
                break
            ring.append(left.pop(k)[2:])
        ring[-1] = ring[0]
        out.append(np.array(ring))
    return out


def layer(s, rings, recs, **attrs):
    """A buildings layer of rings (level metres) with OpenStreetMap records."""
    geoms = []
    for r in rings:
        la, lo, _ = s.level.enu_to_geodetic(r[:, 0], r[:, 1], 0.0)
        geoms.append((mapgeom.POLYGON, [[np.stack([lo, la], 1)]]))
    f = mapgeom.build("buildings", [f"b{i:03d}" for i in range(len(rings))], geoms)
    n = len(rings)
    f.attrs = {"class": np.array([""] * n), "height": np.full(n, 7.0), "num_floors": np.full(n, 2.0),
               "min_height": np.full(n, np.nan), "roof_shape": np.array([""] * n), "roof_height": np.full(n, np.nan),
               "src_record": np.array(recs), **attrs}
    return f


def record(key):
    kind, num = key.split("/")
    return f"{kind[0]}{num}@7"


class Cases:
    """The tests both libraries run. folder: the site; self.s: it opened."""

    real = False

    def open(self, **kw):
        ctx = o3i_fake.installed(self.folder, real=self.real, **kw)
        lib = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        return lib

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="o3i-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = self.make_folder()
        self.lib = self.open()
        self.cache = os.path.join(self.tmp, "cache")
        p = mock.patch.object(revisit, "CACHE_DIR", self.cache)
        p.start()
        self.addCleanup(p.stop)
        self.s = o3i.site()
        self.assertIsNotNone(self.s)
        listed = o3i._listed(self.s, self.s.box)
        self.all = {k: v[0] for k, v in sorted(listed.items())
                    if len(v) == 1 and not v[0]["reason"] and len(loops(v[0]["foot"])) == 1}
        self.assertGreater(len(self.all), 3)

    def rec_of(self, k):
        return record(("way/" if k[0] == "w" else "relation/") + k[1:])

    def map_of(self, keys, shift=(0.0, 0.0), **attrs):
        return layer(self.s, [loops(self.all[k]["foot"])[0] + shift for k in keys], [self.rec_of(k) for k in keys], **attrs)

    def tile(self, k, step=0):
        """(frame, box) of the zoom 17 tile building k stands in, or of the one `step` east."""
        c = loops(self.all[k]["foot"])[0].mean(0)
        la, lo, _ = self.s.level.enu_to_geodetic(np.array([c[0]]), np.array([c[1]]), 0.0)
        x, y = geotiles.tile_of(float(la[0]), float(lo[0]))
        g = geotiles.GeoBox(x + step, y)
        return g.frame, g.box

    def ground(self, k, off=0.0):
        return lambda la, lo: np.full(np.shape(la), self.all[k]["z0"] + off)

    def match(self, k, f=None, step=0, off=0.0, roads=None, rows=(0,), elev=None):
        frame, box = self.tile(k, step)
        f = self.map_of([k]) if f is None else f
        return o3i.match_layer(f, frame, list(rows), x0=box[0], y0=box[1], elev=elev or self.ground(k, off),
                               carriageways=roads)

    def refused(self, why, *a, **kw):
        before = o3i.stats().get(why, 0)
        self.assertEqual(self.match(*a, **kw), {}, why)
        self.assertEqual(o3i.stats().get(why, 0), before + 1, f"counted as {why}: {o3i.stats()}")

    def drawn(self, k, step=0, **attrs):
        """(rec, spec, gmax, near mesh's arrays) of building k in its tile (step: from the one beside it)."""
        rec = self.match(k, self.map_of([k], **attrs), step)[0]
        ring = bld.clean_ring(loops(self.all[k]["foot"])[0])
        at = o3i.attrs({"class": "", "seed_id": k, "roof_shape": ""}, rec)
        spec = bld.plan(ring, at)
        o3i.finish(spec, rec)
        m = bld.Mesh()
        self.assertIsNone(o3i.draw(m, spec))
        return rec, spec, rec.top - rec.height, m.arrays()

    def raw(self, k):
        """The library's own mesh of building k."""
        tints, cells = self.s.colours.get()
        return self.s.call("mesh", {"items": [list(self.all[k]["item"])], "verts": 10 ** 6, "tints": tints, "cells": cells})

    # ---- place

    def test_same_place_from_two_tiles(self):
        """A building's corners are at one latitude, longitude and height whichever tile draws it: the files' own, to
        0.02 mm (the level frame's metres in single precision are 0.06 mm off at 2 km)."""
        far = max(self.all, key=lambda k: float(np.abs(self.all[k]["foot"]).max()))
        for k in {far, min(self.all)}:
            _head, a = self.raw(k)
            truth = np.stack(geotiles.world_to_geodetic(self.s.level, a["P"]), 1)
            truth *= (111320.0, 111320.0 * math.cos(math.radians(self.s.level.lat0)), 1.0)
            for step in (0, 1):
                frame, box = self.tile(k, step)
                P = np.asarray(self.drawn(k, step)[3][0], np.float64) + (box[0], box[1], 0.0)
                self.assertGreater(np.abs(P[:, :2]).max(), 30.0)
                got = np.stack(geotiles.world_to_geodetic(frame, P), 1)
                got *= (111320.0, 111320.0 * math.cos(math.radians(self.s.level.lat0)), 1.0)
                with self.subTest(k=k, step=step):
                    off = max(float(np.abs(truth - p).max(1).min()) for p in got[::max(1, len(got) // 400)])
                    self.assertLess(off, 2e-5)

    def test_mesh_is_the_librarys(self):
        """draw's quads and triangles are the library's triangles, each once, with their texture places, materials and
        colours; most of them in quads."""
        for k in sorted(self.all)[:3]:
            head, a = self.raw(k)
            frame, box = self.tile(k)
            P, UV, T, M, C = self.drawn(k)[3]
            at = geotiles.world_map(self.s.level, frame, a["P"]) - (box[0], box[1], 0.0)
            scale = dict(bld._OWN_UV_SCALE)

            def bag(p, uv, t, mat, c):
                out = []
                for tri, m in zip(np.asarray(t).reshape(-1, 3).tolist(), mat):
                    rows = [tuple(round(float(v), 3) + 0.0 for v in (*p[i], *uv[i])) for i in tri]
                    j = rows.index(min(rows))
                    out.append((m, tuple(int(v) for v in c[tri[0]]), *rows[j:], *rows[:j]))
                return sorted(out)

            mats = [bld.MATERIALS.index(head["materials"][m]) for m in a["M"].tolist()]
            uv = a["UV"].astype(np.float64)
            for t, m in zip(a["T"].tolist(), mats):         # (each corner belongs to one material)
                self.assertGreater(len(t), 0)
            want_uv = uv.copy()
            for t, m in zip(a["T"].tolist(), mats):
                want_uv[t] = uv[t] * scale.get(m, 1.0)
            want = bag(at, want_uv, a["T"], mats, a["C"])
            got = bag(np.asarray(P).reshape(-1, 3), np.asarray(UV).reshape(-1, 2), T, np.asarray(M).tolist(),
                      np.asarray(C).reshape(-1, 4))
            self.assertEqual(len(got), len(want))
            for g, w in zip(got, want):
                self.assertEqual(g[:2], w[:2])
                np.testing.assert_allclose(np.array(g[2:]), np.array(w[2:]), atol=2.1e-3)
            self.assertLess(len(np.asarray(P).reshape(-1, 3)), 2.6 * len(want), "quads")

    # ---- which buildings

    def test_accepted_and_refused(self):
        """Each of the rules has its own reason, counted; the same building with nothing wrong is taken."""
        k = min(self.all)
        got = self.match(k)
        self.assertEqual(list(got), [0])
        self.assertEqual(got[0].item, self.all[k]["item"])
        self.assertEqual(o3i.stats()["taken"], 1)
        ring = loops(self.all[k]["foot"])[0]
        self.assertEqual(list(self.match(k, self.map_of([k], shift=(0.3, 0.0)))), [0], "0.3 m off is the same outline")
        with self.subTest("outline moved 2 m"):
            self.refused("outline", k, self.map_of([k], shift=(2.0, 0.0)))
        with self.subTest("another id, none, another kind"):
            num = self.rec_of(k)[1:]
            for rec in ("w12345@1", "", "n" + num, ("r" if k[0] == "w" else "w") + num):
                f = self.map_of([k])
                f.attrs["src_record"] = np.array([rec])
                if o3i.OSM_RE.fullmatch(rec):
                    self.refused("id", k, f)
                else:
                    self.assertEqual(self.match(k, f), {})
        with self.subTest("twice in the map"):
            f = layer(self.s, [ring, ring + 500.0], [self.rec_of(k), self.rec_of(k)[:-1] + "9"])
            self.refused("id", k, f)
        with self.subTest("ground"):
            self.assertEqual(list(self.match(k, off=0.7)), [0])
            for off in (1.5, -1.5):
                self.refused("seat", k, off=off)
            for at in (3, -1):          # (under a side, at a corner)
                self.refused("seat", k, elev=lambda la, lo, at=at: np.where(np.arange(len(la)) == at % len(la), np.nan,
                                                                            self.all[k]["z0"]))
        with self.subTest("road"):
            frame, box = self.tile(k)
            c, d = ring.mean(0), (ring[1] - ring[0]) / math.dist(ring[1], ring[0])

            def road(p):
                p = geotiles.world_xy_map(self.s.level, frame, np.array([p - 90 * d, p + 90 * d])) - (box[0], box[1])
                return np.array([[*p[0], *p[1]]]), np.array([3.0])
            self.refused("road", k, roads=road(c))
            n = np.array([-d[1], d[0]])         # (into the building: the ring runs counter-clockwise)
            self.assertEqual(list(self.match(k, roads=road(ring[0] + 0.8 * n))), [0], "0.8 m inside its edge")
            self.assertEqual(list(self.match(k, roads=road(ring[0] - 2.0 * n))), [0], "along it")
            self.assertEqual(list(self.match(k, roads=(np.zeros((0, 4)), np.zeros(0)))), [0])

    def test_landmark_first(self):
        k = min(self.all)
        with mock.patch.dict(landmarks.WAYS, {(k[0], int(k[1:])): "eiffel"}):
            self.refused("landmark", k, self.map_of([k], shift=(2.0, 0.0)))

    def test_same_answer_from_every_tile(self):
        """A tile's edge, corner and other buildings do not matter: every tile near gives the same buildings."""
        keys = sorted(self.all)
        f = self.map_of(keys)
        for k in keys[:3]:
            want = set(self.match(k, f, rows=range(len(keys)), elev=self.ground(k)))
            self.assertIn(keys.index(k), want)
            for step in (-1, 1):
                self.assertEqual(set(self.match(k, f, step, rows=range(len(keys)), elev=self.ground(k))), want)
            self.assertEqual(list(self.match(k, f, rows=[keys.index(k)])), [keys.index(k)])

    def test_one_ground_call(self):
        keys, calls = sorted(self.all), []

        def elev(la, lo):
            calls.append(len(la))
            return np.full(len(la), self.all[keys[0]]["z0"])
        self.assertTrue(self.match(keys[0], self.map_of(keys), rows=range(len(keys)), elev=elev))
        self.assertEqual(len(calls), 1)

    # ---- colours

    def test_colours_do_not_depend_on_the_cache(self):
        """The textures' colours are the same with no cache file, a good one, a cut one, one with other numbers, and one
        of other materials under this one's name; a good one is read instead of the textures."""
        want = self.s.colours.get()
        self.assertGreater(len(want[0]), 2)
        self.assertGreater(len(want[1]), 2)
        self.assertGreater(len({tuple(v) for v in want[0].values()}), 2)
        path, = glob.glob(os.path.join(self.cache, "o3i", "*"))
        with open(path, "rb") as f:
            good = f.read()

        def again():
            with mock.patch.object(o3i.Colours, "_image", autospec=True, side_effect=o3i.Colours._image) as im:
                return o3i.Colours(self.s).get(), im.call_count
        self.assertEqual(again(), (want, 0), "the cache file")
        d = json.loads(good)
        other = copy.deepcopy(d)
        name = sorted(other["tints"])[0]
        other["tints"][name] = [0.123, 0.5, 0.9]
        old = mock.Mock(wraps=self.s, materials=self.s.materials, cells=self.s.cells, folder=self.s.folder,
                        ident=(*self.s.ident[:3], "sha256:" + "0" * 64))
        stale = o3i.Colours(old)
        stale._got = ({k: [0.5, 0.5, 0.5] for k in want[0]}, want[1])
        cases = {"none": None, "empty": b"", "cut": good[:-9], "not JSON": b"\xff" * 80, "a list": b"[]",
                 "other numbers": json.dumps(other).encode(),
                 "of other materials": json.dumps({"tints": stale._got[0], "cells": want[1],
                                                   "sum": stale._sum(stale._got[0], want[1])}).encode()}
        for what, data in cases.items():
            with self.subTest(what):
                os.remove(path)
                if data is not None:
                    with open(path, "wb") as f:
                        f.write(data)
                got, read = again()
                self.assertEqual(got, want)
                self.assertGreater(read, 0)
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), good, "written again")
                self.assertEqual(os.listdir(os.path.dirname(path)), [os.path.basename(path)], "nothing left beside it")

    # ---- BNE's own mesh of it

    def test_far_mesh_as_high_as_the_files(self):
        """BNE's own (far) mesh of a building tops out where the files' roof does, whatever roof the map gives it, and
        has nothing beside walls and roof."""
        shapes = {}
        for k in self.all:
            shapes.setdefault(self.match(k)[0].flat, k)
        for flat, k in sorted(shapes.items()):
            for shape in ("", "gabled", "hipped", "pyramidal", "skillion"):
                with self.subTest(flat=flat, shape=shape):
                    rec = self.match(k)[0]
                    at = {"class": "house", "roof_shape": shape, "seed_id": k, "min_height": 3.0, "height": 99.0}
                    was = dict(at)
                    got = o3i.attrs(at, rec)
                    self.assertEqual(at, was, "a new dict")
                    self.assertIs(got["_o3i"], rec)
                    spec = bld.plan(bld.clean_ring(loops(self.all[k]["foot"])[0]), got, lat=39.0, lon=-77.0)
                    spec.tank = True
                    o3i.finish(spec, rec)
                    self.assertIs(spec.o3i, rec)
                    for name in ("tank", "holes", "sign", "stoop", "porch", "steeple", "door"):
                        self.assertFalse(getattr(spec, name), name)
                    gmax = rec.top - rec.height
                    P = bld.build([(spec, gmax - 0.5, gmax)], lite=True)[0]
                    self.assertAlmostEqual(float(np.asarray(P)[:, 2].max()), rec.top, delta=0.002)
                    self.assertEqual(spec.roof == "flat", flat or shape == "" and spec.roof == "flat")

    # ---- the key

    def test_key(self):
        """The key names the cells a tile may read by their digests, never the folder; None away from the site, the
        other side of the Earth too."""
        k = min(self.all)
        frame, box = self.tile(k)
        key = o3i.key_part(frame, box)
        self.assertEqual(key[:4], ("o3i", o3i.RULES, self.s.ident[0], o3i.VERTS))
        self.assertIn(self.all[k]["item"][:2], [c[:2] for c in key[-1]])
        self.assertEqual(list(key[-1]), sorted(key[-1]))
        text = repr(key)
        for no in (self.folder, os.path.basename(self.folder), self.s.pin.split(":")[1]):
            self.assertNotIn(no, text)
        # (the place on the other side whose point falls on the site in its frame's plane)
        faults, under = revisit.faults(), -self.s.level.lat0
        for _ in range(4):
            under -= geotiles.world_xy_map(geotiles.WorldFrame(under, self.s.level.lon0 + 180.0), self.s.level,
                                           np.zeros((1, 2)))[0, 1] / 111000.0
        for what, la, lo in (("5 km", self.s.level.lat0 + 0.05, self.s.level.lon0),
                             ("a quarter round", self.s.level.lat0 / 3, self.s.level.lon0 + 90.0),
                             ("antipode", under, self.s.level.lon0 + 180.0)):
            g = geotiles.GeoBox(*geotiles.tile_of(la, (lo + 180.0) % 360.0 - 180.0))
            with self.subTest(what):
                self.assertIsNone(o3i.key_part(g.frame, g.box))
                self.assertEqual(o3i.match_layer(self.map_of([k]), g.frame, [0], x0=g.box[0], y0=g.box[1],
                                                 elev=self.ground(k)) if what == "antipode" else {}, {})
        self.assertEqual(revisit.faults(), faults, "an answer, not a failure")

    def test_key_covers_what_is_read(self):
        """Every cell whose building a tile takes is in its key, a long building's reaching in from the next tile too."""
        for k in self.all:
            for step in (0, 1, -1):
                got = self.match(k, step=step)
                frame, box = self.tile(k, step)
                ring = loops(self.all[k]["foot"])[0]
                xy = geotiles.world_xy_map(self.s.level, frame, ring)
                if not (xy[:, 0].max() >= box[0] and xy[:, 0].min() <= box[2]):
                    continue
                self.assertEqual(list(got), [0])
                self.assertIn(got[0].item[:2], [c[:2] for c in o3i.key_part(frame, box)[-1]])

    # ---- same bytes

    def test_two_processes_shuffled(self):
        """The same bytes from another process that sees the map's buildings in another order."""
        def run(seed):
            env = dict(os.environ, PYTHONHASHSEED=str(seed), O3I_TEST_REAL="1" if self.real else "",
                       BNE_O3I_VERTS="300")
            r = subprocess.run([sys.executable, os.path.join(HERE, "test_o3i.py"), "--digest", self.folder, str(seed)],
                               env=env, capture_output=True, text=True, timeout=100)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            return r.stdout.strip().splitlines()[-1]
        a, b = run(1), run(2)
        self.assertGreater(json.loads(a)["n"], 3)
        self.assertEqual(a, b)


def digest_of(case, seed):
    """test_two_processes_shuffled's child: everything a tile gets of the files, as one line."""
    keys = sorted(case.all)
    order = list(range(len(keys)))
    random.Random(seed).shuffle(order)
    f = case.map_of(keys)
    k = keys[-1]
    frame, box = case.tile(k)
    asked = []
    call = o3i.Site.call
    with mock.patch.object(o3i.Site, "call", lambda s, op, req: asked.append([op, req]) or call(s, op, req)):
        got = o3i.match_layer(f, frame, order, x0=box[0], y0=box[1], elev=case.ground(k))
        specs = {}
        for i in got:
            ring = bld.clean_ring(np.stack(mapgeom.enu_xy(f, frame, f.parts(i)[0][0]), 1) - (box[0], box[1]))
            specs[i] = bld.plan(ring, o3i.attrs({"class": "", "seed_id": keys[i]}, got[i]))
            o3i.finish(specs[i], got[i])
        h = hashlib.sha256()
        for i in sorted(specs):
            gmax = got[i].top - got[i].height
            for lite in (False, True):
                for a in bld.build([(specs[i], gmax, gmax)], lite)[:4]:
                    h.update(np.asarray(a).tobytes())
    return json.dumps({"n": len(specs), "mesh": h.hexdigest(), "asked": hashlib.sha256(repr(asked).encode()).hexdigest(),
                       "key": hashlib.sha256(repr(o3i.key_part(frame, box)).encode()).hexdigest(), "stats": o3i.stats()})


class FakeTest(Cases, unittest.TestCase):
    """Over the stand-in; and what needs a library that can be told to fail."""

    def make_folder(self):
        return o3i_fake.write_site(os.path.join(self.tmp, "site"))

    def tearDown(self):
        self.assertEqual(self.lib.open_buffers, {}, "an answer not given back")

    def rebuild(self, built):
        """The site of `built`, frozen, in place of setUp's."""
        self.folder = o3i_fake.write_site(os.path.join(self.tmp, f"site{len(os.listdir(self.tmp))}"), built)
        self.lib = self.open()
        self.s = o3i.site()
        self.all = {k: v[0] for k, v in o3i._listed(self.s, self.s.box).items()}

    def test_nothing_without_the_setting(self):
        with mock.patch.dict(os.environ, {"BNE_O3I_PIN": self.s.pin}), \
                mock.patch.object(o3i, "_load", side_effect=AssertionError("loaded")):
            del os.environ["BNE_O3I_DIR"]
            faults = revisit.faults()
            o3i.freeze(LOG)
            self.assertIsNone(o3i.site())
            self.assertIsNone(o3i.key_part(self.s.level, (0, 0, 9, 9)))
            self.assertEqual(self.match("w900000001"), {})
            self.assertEqual(revisit.faults(), faults)

    def test_freeze(self):
        self.assertEqual(os.environ["BNE_O3I_PIN"], self.s.pin)
        self.assertRegex(self.s.pin, r"^testarea:[0-9a-f]{64}$")
        with self.subTest("a new build is for the next run"):
            o3i_fake.write_site(self.folder, o3i_fake.buildings()[:2])
            with mock.patch.object(o3i, "_site", None), mock.patch.object(o3i, "_site_for", None):
                self.assertEqual(o3i.site().pin, self.s.pin)
            o3i.freeze(LOG)
            self.assertNotEqual(os.environ["BNE_O3I_PIN"], self.s.pin, "(an inherited pin is not trusted)")
        for what, folder, lib in (("no site", self.tmp, o3i_fake.Library()), ("ABI", self.folder, o3i_fake.Library(abi=2))):
            with self.subTest(what), o3i_fake.installed(folder, lib, freeze=False):
                with self.assertLogs(LOG, "WARNING") as got:
                    o3i.freeze(LOG)
                self.assertEqual(len(got.output), 1)
                self.assertNotIn(folder, got.output[0])
                self.assertEqual(os.environ["BNE_O3I_PIN"], "off")
                faults = revisit.faults()
                self.assertIsNone(o3i.site())
                self.assertEqual(revisit.faults(), faults, "off is an answer: kept")
        with self.subTest("no library"), o3i_fake.installed(self.folder, freeze=False):
            with mock.patch.object(o3i, "_load", side_effect=o3i.Refused("not built")), self.assertLogs(LOG, "WARNING"):
                o3i.freeze(LOG)
            self.assertEqual(os.environ["BNE_O3I_PIN"], "off")
        with self.subTest("closed solids"), o3i_fake.installed(self.folder, freeze=False):
            tile = self.tile("w900000001")
            with mock.patch.object(shells, "ON", True):     # (closing a wall's openings hides its windows)
                with self.assertLogs(LOG, "WARNING"):
                    o3i.freeze(LOG)
                faults = revisit.faults()
                self.assertIsNone(o3i.site())
                self.assertIsNone(o3i.key_part(*tile))
                self.assertEqual(revisit.faults(), faults, "off is an answer: kept")
            self.assertIsNotNone(o3i.key_part(*tile))

    def test_site_gone_while_running(self):
        """A worker that cannot open the frozen build builds BNE's, not to be kept, and tries again later."""
        frame, box = self.tile("w900000001")
        for f in glob.glob(os.path.join(self.folder, "testarea", "*")):
            os.rename(f, f + ".away")
        faults = revisit.faults()
        with mock.patch.object(o3i, "_site", None), mock.patch.object(o3i, "_site_for", None), \
                self.assertLogs(LOG, "WARNING"):
            self.assertIsNone(o3i.key_part(frame, box))
            self.assertGreater(revisit.faults(), faults)
            for f in glob.glob(os.path.join(self.folder, "testarea", "*.away")):
                os.rename(f, f[:-5])
            self.assertIsNone(o3i.key_part(frame, box), "not asked at every tile")
            with mock.patch.object(o3i, "RETRY_S", 0.0):
                self.assertIsNotNone(o3i.key_part(frame, box))

    def test_key_covers_a_long_ones_neighbours(self):
        """A long building reaching into a tile from the next one, whose roof may be in a cell further still: whether the
        files have it decides what this tile draws, so that cell is in the key."""
        g = geotiles.GeoBox(*geotiles.tile_of(self.s.level.lat0, self.s.level.lon0))
        for dx in range(-4, 5):
            g = geotiles.GeoBox(g.gx + 1 if dx > -4 else g.gx - 4, g.gy)
            west = geotiles.world_xy_map(g.frame, self.s.level, np.array([[g.box[0], 0.0]]))[0]
            x = float(west[0]) - 95.0
            if math.floor(x / 128.0) < math.floor(west[0] / 128.0):
                break
        else:
            self.fail("no such tile")
        built = [o3i_fake.building("way/1", x, float(west[1]), 197.0, 10.0)]
        cx, cy = (math.floor(v / 128.0) for v in built[0]["at"])
        built += [o3i_fake.building(f"way/{10 + 5 * i + j}", (cx + i + 0.5) * 128.0, (cy + j + 0.5) * 128.0 + 25.0)
                  for i in (-1, 0, 1) for j in (-1, 0, 1)]
        self.rebuild(built)
        got = o3i.match_layer(self.map_of(["w1"]), g.frame, [0], x0=g.box[0], y0=g.box[1], elev=self.ground("w1"))
        self.assertEqual(got[0].item[:2], (cx, cy))
        cells = {c[:2] for c in o3i.key_part(g.frame, g.box)[-1]}
        self.assertLessEqual({(cx + i, cy + j) for i in (-1, 0, 1) for j in (-1, 0, 1)}, cells)

    def test_twice_in_the_files(self):
        twin = o3i._listed(self.s, self.s.box)["w900000005"]
        self.assertEqual(len(twin), 2)
        self.all["w900000005"] = twin[0]
        self.refused("id", "w900000005")

    def test_roof_and_caps(self):
        b = lambda n, **kw: o3i_fake.building(f"way/{n}", 40.0 * n, 0.0, **kw)      # noqa: E731
        bad = [("roof", dict(closure=0.02)), ("roof", dict(cover=0.90)), ("roof", dict(cover=1.2)),
               ("roof", dict(area=3.0)), ("roof", dict(reason="ring")), ("caps", dict(reason="caps")),
               ("caps", dict(n_full=140001)), ("caps", dict(top_z=230.0)), ("caps", dict(eave_z=30.0)), (None, {})]
        self.rebuild([b(n, **kw) for n, (_why, kw) in enumerate(bad, 1)])
        for n, (why, kw) in enumerate(bad, 1):
            with self.subTest(kw):
                if why is None:
                    self.assertEqual(list(self.match(f"w{n}")), [0])
                else:
                    self.refused(why, f"w{n}")

    def test_too_long(self):
        self.rebuild([o3i_fake.building("way/1", 0.0, 0.0, 199.0, 10.0), o3i_fake.building("way/2", 0.0, 300.0, 201.0, 10.0)])
        self.assertEqual(list(self.match("w1")), [0])
        self.refused("caps", "w2")

    def test_order_of_reasons(self):
        """The first rule that fails is the one counted."""
        self.rebuild([o3i_fake.building("way/1", 30.0, 40.0, cover=0.5, n_full=999999)])
        frame, box = self.tile("w1")
        p = geotiles.world_xy_map(self.s.level, frame, np.array([[-50.0, 40.0], [90.0, 40.0]])) - (box[0], box[1])
        road = np.array([[*p[0], *p[1]]]), np.array([3.0])
        self.refused("outline", "w1", self.map_of(["w1"], shift=(2.0, 0.0)), roads=road, off=1.5)
        self.refused("road", "w1", roads=road, off=1.5)
        self.refused("roof", "w1", off=1.5)

    def test_unreadable_object(self):
        """A cell's object that is gone or cut: BNE's building, not to be kept; back again: the files' one."""
        k = "w900000001"
        x, y, _row = self.all[k]["item"]
        path = o3i_fake.object_path(self.folder, x, y, next(c[2] for c in o3i.key_part(*self.tile(k))[-1] if c[:2] == (x, y)))
        rec, spec, _g, arrays = self.drawn(k)
        good = open(path, "rb").read()
        for what in ("gone", "cut"):
            with self.subTest(what):
                o3i._site._memo.clear()
                fresh = self.match(k)[0]
                new = copy.copy(spec)
                o3i.finish(new, fresh)
                os.remove(path)
                if what == "cut":
                    with open(path, "wb") as f:
                        f.write(good[:50])
                m, faults = bld.Mesh(), revisit.faults()
                self.assertIs(o3i.draw(m, new), False)
                self.assertEqual(m.n, 0)
                self.assertGreater(revisit.faults(), faults)
                o3i._site._memo.clear()
                faults = revisit.faults()
                self.assertEqual(self.match(k), {})
                self.assertGreater(revisit.faults(), faults)
                with open(path, "wb") as f:
                    f.write(good)
                self.assertEqual(self.drawn(k)[3][0].tobytes(), arrays[0].tobytes())

    def test_refused_is_kept(self):
        """An answer the same files always give (code 1): BNE's building, no fault. A panic (4): a fault."""
        k = "w900000001"
        for op in ("list", "mesh"):
            for code, fault in ((1, False), (2, True), (4, True)):
                with self.subTest(op=op, code=code):
                    o3i._site._memo.clear()
                    self.lib.fail = {op: (code, "why")}
                    faults = revisit.faults()
                    got = self.match(k)
                    if op == "list":
                        self.assertEqual(got, {})
                    else:
                        spec = bld.plan(bld.clean_ring(loops(self.all[k]["foot"])[0]), o3i.attrs({}, got[0]))
                        o3i.finish(spec, got[0])
                        self.assertIs(o3i.draw(bld.Mesh(), spec), False)
                    self.assertEqual(revisit.faults() > faults, fault)
                    self.lib.fail = {}

    def test_bad_replies(self):
        for blob in (b"", b"O3IB", b"XXXX\0\0\0\0", b"O3IB\xff\xff\xff\x7f{}", b"O3IB\x02\0\0\0{}"[:9],
                     o3i_fake.reply({}, {"P": np.zeros((9, 3))})[:-8]):
            with self.subTest(blob[:12]), self.assertRaises(o3i.Refused):
                o3i._parse(blob)

    def test_one_mesh_call(self):
        """Every building a tile takes comes in one call, whichever is drawn first; what a mesh holds is checked."""
        keys = [f"w{900000006 + k}" for k in range(7)]
        got = self.match(keys[0], self.map_of(keys), rows=range(7))
        self.assertEqual(sorted(got), list(range(7)))
        specs = []
        for i in reversed(range(7)):
            specs.append(bld.plan(bld.clean_ring(loops(self.all[keys[i]]["foot"])[0]), o3i.attrs({"seed_id": i}, got[i])))
            o3i.finish(specs[-1], got[i])
        self.lib.calls.clear()
        for spec in specs + [pickle.loads(pickle.dumps(specs[0]))]:
            self.assertIsNone(o3i.draw(bld.Mesh(), spec))
        self.assertEqual([len(d["items"]) for op, d in self.lib.calls if op == "mesh"], [7, 7], "(the pickled one's own)")
        self.assertEqual(o3i.stats()["form_full"], 14)

    def test_mesh_out_of_its_place(self):
        k = "w900000001"
        rec = self.match(k)[0]
        spec = bld.plan(bld.clean_ring(loops(self.all[k]["foot"])[0]), o3i.attrs({}, rec))
        o3i.finish(spec, rec)
        rec.box = tuple(v - 40.0 for v in rec.box)
        m, faults = bld.Mesh(), revisit.faults()
        self.assertIs(o3i.draw(m, spec), False)
        self.assertEqual((m.n, revisit.faults(), o3i.stats()["caps_mesh"]), (0, faults, 1))

    def test_texture_gone(self):
        """A texture that is not there or not its digest: the files' plain colour, a fault, nothing kept."""
        path = os.path.join(self.folder, self.s.materials["o3e_v_lib_wall_brick_a"][0])
        want = self.s.colours.get()
        shutil.rmtree(self.cache)
        with open(path, "r+b") as f:
            f.seek(-1, 2)
            f.write(b"\x01")
        faults = revisit.faults()
        c = o3i.Colours(self.s)
        got = c.get()
        self.assertEqual(set(want[0]) - set(got[0]), {"o3e_v_lib_wall_brick_a"})
        self.assertGreater(revisit.faults(), faults)
        self.assertFalse(os.path.exists(self.cache))
        self.assertEqual(o3i.stats()["texture_unread"], 1)
        # (linear 0.9 / 0.8 as shown)
        np.testing.assert_allclose(c.shown("o3e_v_lib_wall_brick_a"), (0.9547, 0.9063, 0.9063), atol=1e-3)

    def test_one_object_changed(self):
        """Another build: only the keys of the tiles near a changed cell change; the folder's place never matters."""
        tiles = [self.tile("w900000001", k) for k in range(-9, 10)]
        was = [o3i.key_part(*t) for t in tiles]
        self.assertIn(None, was)
        built = o3i_fake.buildings()
        self.rebuild(built)
        self.assertEqual([o3i.key_part(*t) for t in tiles], was, "moved")
        built[0]["windows"] += 1
        self.rebuild(built)
        now = [o3i.key_part(*t) for t in tiles]
        changed = [k - 9 for k, (a, b) in enumerate(zip(was, now)) if a != b]
        self.assertIn(0, changed)
        self.assertLessEqual(max(map(abs, changed)), 2, "tiles 237 m wide, the read cells 431 m round one at most")

    def test_far_colours_are_the_files(self):
        """BNE's own mesh shows the wall's and the roof's colour of the files: material mean x vertex colour."""
        rec, spec, gmax, _a = self.drawn("w900000001")
        _P, _UV, _T, M, mats, C = bld.build([(spec, gmax, gmax)], lite=True)
        shown = {mats[m]: np.asarray(C).reshape(-1, 4)[t, :3] / 255.0 * bld.MAT_MEAN.get(mats[m], (1, 1, 1))
                 for m, t in zip(np.asarray(M).tolist(), np.asarray(_T).reshape(-1, 3)[:, 0].tolist())}
        wall = self.s.colours.shown("o3e_v_lib_wall_brick_a")
        np.testing.assert_allclose(shown["bne_bld_brick"], wall, atol=0.08)        # (its brightness jitter)
        roof = self.s.colours.shown(rec.roof)
        self.assertGreater(max(roof), max(bld.MAT_MEAN["bne_bld_roof_flat"]), "lighter than that texture can show")
        np.testing.assert_allclose(shown[o3i.LIGHTER["bne_bld_roof_flat"]], roof, atol=0.08)

    def test_a_colour_out_of_reach_keeps_its_hue(self):
        """A roof too light and red for any roof texture: dimmed, not turned grey."""
        light = (0.95, 0.60, 0.45)
        with mock.patch.object(o3i.Colours, "shown", return_value=light):
            spec = self.drawn("w900000001")[1]
        for look in (spec.wall, spec.roof_mat):
            mat, tint = bld.LOOKS[look]
            got = np.array(tint) * bld.MAT_MEAN[mat]
            np.testing.assert_allclose(got / got.max(), np.array(light) / max(light), atol=0.005)
            self.assertAlmostEqual(max(tint), 1.0, places=3)

    def test_stats_hold_no_ids(self):
        self.drawn("w900000001")
        self.refused("seat", "w900000001", off=1.5)
        got = o3i.stats()
        self.assertEqual(got["seat_m"][1], round(sorted((0.0, 1.5))[0] + 0.75, 2))
        self.assertNotIn("900000001", json.dumps(got))

    def test_in_a_tile(self):
        """tile_buildings and build_parts over the files: the tile a building's centre is in draws it, whole and once,
        a long one across two tiles too; near and far tops agree."""
        keys = ["w900000001", "w900000002", "r900000004"]
        f = self.map_of(keys)
        x, y = geotiles.tile_of(self.s.level.lat0, self.s.level.lon0)
        drawn = []
        for dx in range(-1, 3):
            for dy in range(-2, 2):
                g = geotiles.GeoBox(x + dx, y + dy)
                items = bld.tile_buildings(g.frame, *g.box, [f], lambda la, lo: np.full(np.shape(la), 12.0), own=g)
                for item in items:
                    self.assertIsNotNone(item[0].o3i)
                    drawn.append(item[0].o3i.item)
                    near, far = (np.asarray(m[0])[:, 2] for m in (bld.build([item]), bld.build([item], lite=True)))
                    self.assertAlmostEqual(float(far.max()), item[0].o3i.top, delta=0.002)
                    self.assertAlmostEqual(float(near.max()), item[0].o3i.top + 1.5, delta=0.002)    # (the fake's gable)
                if items:
                    parts = bld.build_parts(items, with_lod=True, slots=4)
                    self.assertEqual(sum(len(p[0]) for p in parts), sum(len(bld.build([i])[0]) for i in items))
        self.assertEqual(sorted(drawn), sorted(self.all[k]["item"] for k in keys))


@unittest.skipIf(NATIVE_WHY, f"instruction files: {NATIVE_WHY}")
class NativeTest(Cases, unittest.TestCase):
    """The same tests over the library itself."""

    real = True

    def make_folder(self):
        return native_site()


class ShapesTest(unittest.TestCase):
    def test_pairs(self):
        """Quads of two triangles with a common edge: every triangle once, turned the way it was, the most in quads."""
        turned = lambda t: {tuple(int(t[(k + i) % 3]) for i in range(3)) for k in range(3)}      # noqa: E731
        rng = np.random.default_rng(3)
        fan = np.array([(0, k, k + 1) for k in range(1, 8)])
        for t, mats, quads in ((fan, np.zeros(7), 3), (fan, np.array([0, 0, 1, 1, 1, 1, 0]), 3), (fan[:1], np.zeros(1), 0),
                               (fan[::2], np.zeros(4), 0), (fan[:, ::-1], np.zeros(7), 3),
                               (np.array([(0, 1, 2), (0, 1, 3)]), np.zeros(2), 0),
                               (np.array([(5, 3, 4), (4, 6, 5)]), np.zeros(2), 1),
                               *((np.array([rng.permutation(6)[:3] for _ in range(300)]), rng.integers(0, 2, 300), None)
                                 for _ in range(5))):
            q, first, alone = o3i._pairs(np.asarray(t, np.int64), mats)
            got = [None] * len(t)
            for (a, b, c, d), k in zip(q.tolist(), first.tolist()):
                self.assertEqual(mats[k], mats[k + 1])
                for j, tri in ((k, (a, b, c)), (k + 1, (a, c, d))):
                    self.assertIsNone(got[j])
                    self.assertIn(tri, turned(t[j]))
                    got[j] = tri
            self.assertEqual([k for k, v in enumerate(got) if v is None], alone.tolist())
            if quads is not None:
                self.assertEqual(len(q), quads)

    def test_shape_verts(self):
        """The least limit that packs the buildings, in order, into the shapes there are (build_parts' own packing)."""
        def shapes(counts, limit):
            used, n = 0, None
            for c in counts:
                if n is None or n + c > limit:
                    used, n = used + 1, 0
                n += c
            return used
        rng = random.Random(4)
        cases = [([], 4), ([5000] * 8, 4), ([60000] * 9, 4), ([100000, 10, 10], 4), ([70000, 1, 70000, 1, 1], 2)]
        cases += [([rng.randrange(1, 90000) for _ in range(rng.randrange(1, 40))], rng.randrange(1, 6)) for _ in range(40)]
        for counts, slots in cases:
            with self.subTest(counts=counts[:6], slots=slots), mock.patch.object(o3i.log, "warning"):
                got = o3i.shape_verts(counts, slots)
                self.assertGreaterEqual(got, o3i.SHAPE_MIN_VERTS)
                self.assertLessEqual(shapes(counts, got), slots)
                if got > o3i.SHAPE_MIN_VERTS:
                    self.assertGreater(shapes(counts, got - 1), slots, "the least")
        with self.assertLogs(LOG, "WARNING"):
            self.assertEqual(o3i.shape_verts([60000] * 9, 4), 180000)
        self.assertEqual(o3i.shape_verts([5000] * 8, 4), 60000)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--digest"]:
        case = (NativeTest if os.environ.get("O3I_TEST_REAL") else FakeTest)()
        case.make_folder = lambda: sys.argv[2]
        case.setUp()
        print(digest_of(case, int(sys.argv[3])))
        case.doCleanups()
    else:
        unittest.main()
