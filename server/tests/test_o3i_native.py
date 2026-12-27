"""The reader of open3dEarth's instruction files (native/o3i) through its C interface, as tools/build_o3i.py builds it,
over the invented site in data/o3i/site; and its vendored sources (tools/vendor_o3e.py). Skipped, and said so, where the
library is not built. The site: open3dEarth's compiler/tests/synthetic_site.py without the viewer's files and the maps
nothing here reads; its tiles/*/*/o is a second name of objects/ and left out too. data/o3i/cells: its cell 2_0_0 (six
buildings) made again by open3dEarth's own writers, with something wrong (CELLS).

    BNE_O3I_LIBRARY   another build of the library to test"""
import collections
import ctypes
import glob
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, ".."), os.path.join(HERE, "..", "..", "tools")]
import buildings as bld  # noqa: E402
import francehouse_mesh  # noqa: E402
import o3i  # noqa: E402
import vendor_o3e  # noqa: E402

SITE = os.path.join(HERE, "data", "o3i", "site")
LIBRARY = os.environ.get("BNE_O3I_LIBRARY") or os.path.join(HERE, "..", "..", "native", "o3i", "o3i_native" + (
    ".dll" if sys.platform == "win32" else ".so"))
INFO, NEAR, LIST, MESH = (o3i.OPS[k] for k in ("info", "near", "list", "mesh"))
EVERYWHERE = [-1000.0, -1000.0, 1000.0, 1000.0]
DONE, REFUSED, UNREAD, BAD = range(4)
SKIRT_M = 3.0
# file: (its bytes unpacked, its root)
CELLS = {"bad_record": (65142, "f3f29b9ffaea4f92279ee2ce20b1655b348e11bc345fd9a42aa6d9c90402f3d2"),      # one: no storeys
         "one_mb": (1113792, "b42a83345025980fb716f43d1338e3a1b5b2b260dbc01c6c73ce50d1358bcfb0"),         # and 1 MB of zeros
         "four_mb": (4259520, "3b2f8e10dfb7655c2c871033973cf7553de951962533c92a3842b293cd4ec106")}        # ... 4 MB
LIGHT_ROOF = o3i.LIGHTER["bne_bld_roof_flat"]      # (drawn on no wall)


class Native:
    """The five functions, with the answers as bytes."""

    def __init__(self):
        self.lib = ctypes.CDLL(os.path.abspath(LIBRARY))
        for name, result, args in o3i.C_CALLS:
            fn = getattr(self.lib, name)
            fn.restype, fn.argtypes = result, list(args)

    def answer(self, code, buf):
        got = ctypes.string_at(buf.ptr, buf.len) if buf.len else b""
        self.lib.o3i_free(ctypes.byref(buf))
        assert not buf.ptr and not buf.len
        return code, got

    def open(self, folder, area=None, pin=None, req=None):
        """(code, handle or the reason)"""
        req = json.dumps({"dir": folder, "area": area, "pin": pin}).encode() if req is None else req
        handle, buf = ctypes.c_uint64(77), o3i.Buf()
        code, got = self.answer(self.lib.o3i_open(req, len(req), ctypes.byref(handle), ctypes.byref(buf)), buf)
        if code:
            assert not handle.value
        return code, got if code else handle.value

    def call(self, handle, op, req):
        req, buf = req if isinstance(req, bytes) else json.dumps(req).encode(), o3i.Buf()
        return self.answer(self.lib.o3i_call(handle, op, req, len(req), ctypes.byref(buf)), buf)


def mesh_request(items, verts=10 ** 6, tints=None, cells=None):
    return {"items": items, "verts": verts, "tints": tints or {}, "cells": cells or {}}


def index_of(folder):
    """(the area's folder, the folder of its latest build, its index)"""
    area = os.path.dirname(glob.glob(os.path.join(folder, "tiles", "*", "latest.json"))[0])
    with open(os.path.join(area, "latest.json"), "rb") as f:
        base = os.path.join(area, json.load(f)["build"])
    with open(os.path.join(base, "index.json"), "rb") as f:
        return area, base, json.load(f)


def object_path(folder, sha):
    return os.path.join(folder, "objects", sha[:2], sha + ".o3i.br")


def reseal(folder, change):
    """Publishes the site of folder again after change(index): every digest right, so only what a file says is wrong."""
    area, base, index = index_of(folder)
    change(index)
    whole = lambda v: ({k: whole(x) for k, x in v.items()} if isinstance(v, dict) else        # noqa: E731
                       [whole(x) for x in v] if isinstance(v, list) else
                       int(v) if isinstance(v, float) and v.is_integer() else v)
    pinned = {k: v for k, v in whole(index).items() if k != "build"}
    sha = hashlib.sha256(json.dumps(pinned, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    index["build"] = sha[:16]
    new = os.path.join(area, sha[:16])
    shutil.copytree(base, new, dirs_exist_ok=True)
    pointer = json.dumps({"build": sha[:16], "manifest_sha256": sha})
    for path, text in ((os.path.join(new, "index.json"), json.dumps(index)), (os.path.join(new, "pin.json"), pointer),
                       (os.path.join(area, "latest.json"), pointer)):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)


def replace(folder, name):
    """Cell 2_0_0 of the site in folder becomes CELLS' `name`."""
    with open(os.path.join(HERE, "data", "o3i", "cells", name + ".o3i.br"), "rb") as f:
        data = f.read()
    sha, (raw, root) = hashlib.sha256(data).hexdigest(), CELLS[name]
    path = object_path(folder, sha)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    reseal(folder, lambda index: next(n["obj"] for n in index["nodes"] if n["id"] == "2_0_0")
           .update(sha256=sha, bytes=len(data), raw=raw, root=root))


def srgb(v):
    return v * 12.92 if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def linear(v):
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


class VendorTest(unittest.TestCase):
    def test_copies_are_as_recorded(self):
        self.assertEqual(vendor_o3e.differences(), [])
        with open(os.path.join(vendor_o3e.VENDOR, vendor_o3e.RECORD), encoding="utf-8") as f:
            source = json.load(f)
        self.assertRegex(source["commit"], r"^[0-9a-f]{40}(\+worktree)?$")
        self.assertIn("LICENSE", source["files"])
        for crate in vendor_o3e.CRATES:
            self.assertIn(f"{crate}/src/lib.rs", source["files"])

    def test_an_edit_is_found(self):
        with tempfile.TemporaryDirectory() as d:
            copy = os.path.join(d, "vendor")
            shutil.copytree(vendor_o3e.VENDOR, copy)
            name = "o3e-reader/src/geo2.rs"
            path = os.path.join(copy, *name.split("/"))
            with open(path, "ab") as f:
                f.write(b"\n")
            self.assertEqual(vendor_o3e.differences(vendor=copy), [name])
            os.remove(path)
            with open(os.path.join(copy, "o3e-reader", "src", "more.rs"), "wb"):
                pass
            self.assertEqual(vendor_o3e.differences(vendor=copy), [name, "o3e-reader/src/more.rs"])


@unittest.skipUnless(os.path.isfile(LIBRARY), "NOT TESTED: native/o3i/o3i_native is not built (tools/build_o3i.py)")
class NativeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.n = Native()

    def open(self, folder=SITE, **kw):
        code, handle = self.n.open(folder, **kw)
        self.assertEqual(code, DONE, handle)
        self.addCleanup(self.n.lib.o3i_close, handle)
        return handle

    def done(self, handle, op, req):
        code, got = self.n.call(handle, op, req)
        self.assertEqual(code, DONE, got[:200])
        return o3i._parse(got)

    def copy(self):
        d = tempfile.mkdtemp(prefix="o3i-native-")
        self.addCleanup(shutil.rmtree, d, True)
        return shutil.copytree(SITE, os.path.join(d, "a site"))

    def buildings(self, handle):
        """[{every column of LIST}], its foot cut out"""
        head, a = self.done(handle, LIST, {"box": EVERYWHERE})
        off = a["foot_off"]
        out = []
        for i in range(len(off) - 1):
            b = {k: v[i] for k, v in a.items() if k not in ("foot", "foot_off")}
            b.update({k: v[i] for k, v in head.items() if k != "arrays"}, foot=a["foot"][off[i]:off[i + 1]])
            b["item"] = [int(b["cell"][0]), int(b["cell"][1]), int(b["row"])]
            out.append(b)
        return out

    # ---- calls

    def test_calls_that_are_not_proper(self):
        n, lib = self.n, self.n.lib
        h = self.open()
        self.assertEqual(lib.o3i_abi(), o3i.ABI)
        with self.subTest("null pointers"):
            handle, buf = ctypes.c_uint64(), o3i.Buf()
            good = json.dumps({"dir": SITE}).encode()
            self.assertEqual(lib.o3i_open(good, len(good), ctypes.byref(handle), None), BAD)
            self.assertEqual(lib.o3i_open(good, len(good), None, ctypes.byref(buf)), BAD)
            self.assertEqual(n.answer(BAD, buf), (BAD, b"handle"))
            for size in (5, 2 ** 63):
                self.assertEqual(lib.o3i_open(None, size, ctypes.byref(handle), ctypes.byref(buf)), BAD)
                self.assertEqual(n.answer(BAD, buf), (BAD, b"request"))
            self.assertEqual(lib.o3i_call(h, INFO, b"{}", 2, None), BAD)
            self.assertEqual(n.answer(lib.o3i_call(h, INFO, None, 0, ctypes.byref(buf)), buf)[0], BAD)
            lib.o3i_free(None)
        with self.subTest("handles and operations"):
            closed = self.open()
            lib.o3i_close(closed)
            for handle in (0, closed, h + 1000, 2 ** 64 - 1):
                lib.o3i_close(handle + 5000 & 2 ** 64 - 1)
                self.assertEqual(n.call(handle, INFO, {}), (BAD, b"handle"))
            for op in (0, 5, 2 ** 32 - 1):
                self.assertEqual(n.call(h, op, {})[0], BAD)
        with self.subTest("requests"):
            box = lambda *v: b'{"box":[%s]}' % b",".join(v)         # noqa: E731
            for op, req in ((INFO, b""), (INFO, b"[]"), (INFO, b"{"), (INFO, b"\xff"), (INFO, b"[" * 100000),
                            (INFO, b'{"a":' * 5000), (NEAR, b"{}"), (NEAR, box(b"0", b"0", b"1")), (NEAR, b'{"box":7}'),
                            (NEAR, box(b"NaN", b"0", b"1", b"1")), (LIST, box(b"-1e308", b"0", b"1e308", b"1")),
                            (LIST, box(b"0", b"0", b"1e999", b"1")), (LIST, box(b"null", b"0", b"1", b"1"))):
                with self.subTest(op=op, req=req[:20]):
                    self.assertEqual(n.call(h, op, req)[0], BAD)
            good = mesh_request([[0, 0, 0]])
            for key, values in (("items", (7, [7], [[0, 0]], [[0, 0, -1]], [[0, 0, 0.5]], [[0, 0, 1e30]], [[0, 0, "0"]],
                                           [[0, 0, 0], [0, 0, 0]], [[0, 0, k] for k in range(o3i.MESH_ITEMS + 1)],
                                           [[k, 0, 0] for k in range(1000)])),
                                ("verts", (-1, "1", None)), ("tints", ([], {"a": 1}, {"a": [1, 1]}, {"a": ["", 1, 1]})),
                                ("cells", (None, {"a": [1, 1, 1, 1]}))):
                for v in values:
                    with self.subTest(key=key, v=str(v)[:40]):
                        self.assertEqual(n.call(h, MESH, {**good, key: v})[0], BAD)
            self.assertEqual(n.call(h, INFO, b'{"a":"' + b"x" * (5 << 20) + b'"}')[0], BAD)
            for item in ([0, 0, 1000], [90, 90, 0]):
                self.assertEqual(n.call(h, MESH, mesh_request([item]))[0], REFUSED)
            for req in (b"", b"{}", b'{"dir":7}', b'{"dir":"%s","area":7}' % SITE.encode()):
                self.assertEqual(n.open(None, req=req)[0], BAD)
            self.assertEqual(n.open(SITE, area="../synthetic")[0], BAD)
            self.assertEqual(n.open(SITE, pin="0")[0], REFUSED)
        self.assertEqual(n.call(h, INFO, {})[0], DONE)

    def test_no_box_and_no_mesh_is_an_empty_answer(self):
        h = self.open()
        for box in ([5000, 5000, 5001, 5001], [10, 10, -500, -500]):
            self.assertEqual(self.done(h, NEAR, {"box": box})[0]["cells"], [])
            head, a = self.done(h, LIST, {"box": box})
            self.assertEqual((head["key"], a["foot"].shape, a["foot_off"].tolist()), ([], (0, 4), [0]))
        _head, a = self.done(h, MESH, mesh_request([]))
        self.assertEqual((a["P"].shape, a["ranges"].shape), ((0, 3), (0, 4)))

    def test_threads_share_a_site(self):
        """Eight threads get the bytes one gets, the site closed under them or not."""
        code, h = self.n.open(SITE)
        self.assertEqual(code, DONE)
        req = mesh_request([b["item"] for b in self.buildings(h)], 20000)
        want, got = self.n.call(h, MESH, req), []

        def run():
            for _ in range(3):
                got.append(self.n.call(h, MESH, req))
        threads = [threading.Thread(target=run) for _ in range(8)]
        for t in threads:
            t.start()
        while not got:
            time.sleep(0.001)
        self.n.lib.o3i_close(h)
        for t in threads:
            t.join()
        self.assertEqual(len(got), 24)
        self.assertLessEqual(set(got), {want, (BAD, b"handle")})
        self.assertIn(want, got)

    # ---- what the answers say

    def test_info(self):
        head, _ = self.done(self.open(), INFO, {})
        _area, base, index = index_of(SITE)
        with open(os.path.join(base, "materials.json"), "rb") as f:
            data = f.read()
        self.assertEqual(head["area"], index["area"])
        self.assertEqual(head["pin"][:16], index["build"])
        self.assertEqual(head["frame"], index["manifest"]["frame"])
        self.assertEqual(head["materials_sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual({n: (m, c) for n, m, c in head["materials"]},
                         {n: (m["maps"].get("map"), m["color"]) for n, m in json.loads(data).items()})
        with open(os.path.join(SITE, "instr", "facade_tables.json"), "rb") as f:
            data = f.read()
        self.assertEqual(head["tables"], hashlib.sha256(data).hexdigest())
        self.assertEqual(head["cells"], json.loads(data)["cells"])
        self.assertIsInstance(head["rules"], int)
        with open(os.path.join(base, "frame.json"), "rb") as f:
            up = [float.fromhex(v) for v in json.load(f)["basis_hex"][6:]]
        la, lo = math.radians(head["lat0"]), math.radians(head["lon0"])
        np.testing.assert_allclose((math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la)), up, atol=1e-9)
        boxes = np.array([n["bbox"] for n in index["nodes"] if n["lvl"] == 2])      # (east, up, -north)
        np.testing.assert_allclose(head["box"], (boxes[:, 0].min(), -boxes[:, 5].max(), boxes[:, 3].max(),
                                                 -boxes[:, 2].min()))

    def test_near_names_what_is_read(self):
        """An answer about a box reads objects of the cells `near` names, and no other: a tile's key holds them all."""
        d = self.copy()
        h = self.open(d)
        _area, _base, index = index_of(d)
        objects = {tuple(int(v) for v in n["id"].split("_")[1:]): object_path(d, n["obj"]["sha256"])
                   for n in index["nodes"] if n["lvl"] == 2}
        roots = {n["id"]: n["obj"]["root"] for n in index["nodes"]}
        outside = 0
        for box in ([130, 10, 140, 20], [-250, -50, -130, -10], [1, 1, 2, 2]):
            near = {(x, y): r for x, y, r in self.done(h, NEAR, {"box": box})[0]["cells"]}
            self.assertEqual(list(near), sorted(near))
            self.assertEqual(near, {(x, y): roots[f"2_{x}_{y}"] for x, y in near})
            read = set()
            for cell, path in objects.items():
                os.rename(path, path + ".away")
                code, why = self.n.call(h, LIST, {"box": box})
                self.assertIn(code, (DONE, UNREAD), why)
                if code == UNREAD:
                    read.add(cell)
                    self.assertEqual(why, b"TRANSIENT: NotFound")
                os.rename(path + ".away", path)
            with self.subTest(box=box):
                self.assertLessEqual(read, set(near))
                self.assertGreater(len(read), 1)
            outside += len(set(objects) - set(near))
        self.assertGreater(outside, 0)

    def test_near_names_where_the_walls_stand(self):
        """A cell's walls are placed by a frame in the index: another one moves them, so it is another name."""
        places = []
        for east in (None, 0.0, 0.3):
            d = self.copy()

            def change(index, east=east):
                for node in index["nodes"]:
                    if "fac" in node:
                        node["fac"]["frame"] = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, east, 0, 0, 1]
                index["requires"].append("o3e-facade-frame@1")
            if east is not None:
                reseal(d, change)
            h = self.open(d)
            got = {tuple(b["item"]): b["foot"] for b in self.buildings(h)}
            places.append((self.done(h, NEAR, {"box": [1, 1, 2, 2]})[0]["cells"], got))
        roots = {n["id"]: n["obj"]["root"] for n in index_of(SITE)[2]["nodes"]}
        (plain, _), (still, at), (moved, there) = places
        self.assertEqual({c[2] for c in plain}, {roots[f"2_{x}_{y}"] for x, y, _r in plain})
        self.assertTrue(at)
        for k in at:
            np.testing.assert_allclose(there[k] - at[k], np.tile((0.3, 0.0), (len(at[k]), 2)), atol=1e-9)
        walls = {k[:2] for k in at}
        for a, b, c in zip(plain, still, moved):
            with self.subTest(a[:2]):
                self.assertEqual(len({a[2], b[2], c[2]}), 3 if tuple(a[:2]) in walls else 1)

    def test_buildings(self):
        got = self.buildings(self.open())
        self.assertEqual(len(got), 25)
        self.assertEqual([b["item"] for b in got], sorted(b["item"] for b in got))
        self.assertEqual({b["key"] for b in got}, {f"way/{900000000 + k}" for k in range(1, 26) if k != 12}
                         | {"relation/900000012"})
        for b in got:
            with self.subTest(b["key"]):
                self.assertEqual((b["source"], b["reason"]), (o3i.SOURCE, ""))
                x0, y0, x1, y1 = (b["foot"] - b["foot"][0, [0, 1, 0, 1]]).T
                self.assertAlmostEqual(float((x0 * y1 - x1 * y0).sum()) / 2, b["area"], places=6)
                self.assertAlmostEqual(b["cover"], 1.0, delta=0.001)
                self.assertTrue(b["base_z"] <= b["eave_z"] <= b["top_z"])
                self.assertLess(b["n_plain"], b["n_full"])

    def test_meshes(self):
        """Each building's part of the arrays is whole, as big as listed, and stands on its outline from 3 m under its
        base; its roof covers the outline; walls and the ones in the ground look outwards."""
        h = self.open()
        got = self.buildings(h)
        for verts, form in ((10 ** 6, 0), (0, 1)):
            head, a = self.done(h, MESH, mesh_request([b["item"] for b in got], verts))
            self.assertEqual(a["form"].tolist(), [form] * len(got))
            self.assertEqual(head["unknown"], [])
            v, t = 0, 0
            for b, (v0, nv, t0, nt) in zip(got, a["ranges"].tolist()):
                with self.subTest(b["key"], form=form):
                    self.assertEqual((v0, t0, nv), (v, t, b["n_plain" if form else "n_full"]))
                    v, t = v0 + nv, t0 + nt
                    T = a["T"][t0:t]
                    self.assertTrue((T >= v0).all() and (T < v).all())
                    self.assertEqual(len(np.unique(T)), nv, "no vertex too many")
                    p = a["P"][T]
                    n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]) / 2
                    self.assertAlmostEqual(p[..., 2].min(), b["base_z"] - SKIRT_M, places=6)
                    names = np.array(head["materials"])[a["M"][t0:t]]
                    roof = np.char.startswith(names, "bne_bld_roof") | (names == LIGHT_ROOF)
                    self.assertAlmostEqual(float(n[roof, 2].sum()), b["area"], delta=0.001 * b["area"])
                    self.assertAlmostEqual(p[roof][..., 2].max(), b["top_z"], places=6)
                    low = p[..., 2].min(1) < b["base_z"] - 1
                    self.assertEqual(int(low.sum()), 2 * len(b["foot"]))
                    # (Gauss: the outward sides of a ring hold its area)
                    foot = p[low] - (*b["foot"][0, :2], 0.0)
                    self.assertAlmostEqual(float((foot.mean(1)[:, :2] * n[low, :2]).sum()) / 2, SKIRT_M * b["area"],
                                           delta=0.01 * b["area"])
            self.assertEqual((v, t), (len(a["P"]), len(a["T"])))
            self.assertEqual((len(a["UV"]), len(a["C"]), len(a["M"])), (v, v, t))

    def test_materials(self):
        """BNE's own names only; panes that glow at night and others; every colour is the file's over BNE's texture, in
        its hue where that is too dark, and the dark roof textures only where they can show the colour."""
        h = self.open()
        info, _ = self.done(h, INFO, {})
        rng = random.Random(5)
        tints, cells = ({k: [round(rng.uniform(0.05, 0.6), 3) for _ in range(3)] for k in sorted(names)}
                        for names in ([m[0] for m in info["materials"]], info["cells"]))
        tints.update({"o3e_v_facade_generic_roof": [0.6, 0.5, 0.4], "o3e_v_rc_806860": [0.3, 0.2, 0.1],
                      "o3e_v_lib_roof_slate": [0.2, 0.2, 0.3]})
        for verts in (10 ** 6, 0):
            head, a = self.done(h, MESH, mesh_request([b["item"] for b in self.buildings(h)], verts, tints, cells))
            self.assertLessEqual(set(head["materials"]), set(bld.MATERIALS))
            names = np.array(head["materials"])[a["M"]]
            seen = collections.Counter(names.tolist())
            for name in ("bne_bld_brick", "bne_bld_stucco", "bne_bld_stone", "bne_bld_roof_flat", "bne_bld_roof_slate",
                         LIGHT_ROOF, "bne_fr_house_glass", "bne_fr_house_glass_lit", "bne_lm_stone"):
                self.assertGreater(seen[name], 0, name)
            colour = a["C"][a["T"]]
            self.assertTrue((colour == colour[:, :1]).all(), "one colour a triangle")
            own = {m[0]: m[2] for m in info["materials"]}
            want = {}
            for sheet, means in (("", tints), ("o3e_v_gen_detail", cells)):
                for name, mean in means.items():
                    for mat in head["materials"]:
                        over = bld.MAT_MEAN.get(mat, (1.0, 1.0, 1.0))
                        c = [srgb(linear(m) * o) / b for m, o, b in zip(mean, own[sheet or name], over)]
                        if mat in o3i.LIGHTER and max(c) > 1.0:
                            continue
                        want.setdefault((mat, tuple(round(255 * v / max(1.0, *c)) for v in c)), set()).add(name)
            shown = {(m, tuple(c)) for m, c in zip(names.tolist(), colour[:, 0, :3].tolist())}
            source = {k: want[k] for k in shown}        # (a KeyError: a colour that is none of them)
            of = lambda mat: set().union(*(v for (m, _c), v in source.items() if m == mat))     # noqa: E731
            self.assertEqual(of("bne_fr_house_glass_lit"), {"bare_lit"})
            self.assertGreater(len(of("bne_fr_house_glass")), 2)
            self.assertTrue(all(n.startswith("bare_") for n in of("bne_fr_house_glass")))
            self.assertFalse(any(n.startswith("bare_") for n in of("bne_lm_stone")))
            self.assertTrue(all("brick" in n and "painted" not in n for n in of("bne_bld_brick")))
            self.assertEqual(of("bne_bld_roof_flat"), {"o3e_v_rc_806860"})
            self.assertIn("o3e_v_facade_generic_roof", of(LIGHT_ROOF))
            u = np.unique(a["UV"][a["T"][names == "bne_fr_house_glass_lit"]].reshape(-1, 2), axis=0)
            k = francehouse_mesh.LIT_GLASS_CELLS
            self.assertGreater(len(u), 2, "not all lit alike")
            self.assertLessEqual({tuple(v) for v in u.tolist()}, {((i + 0.5) / k, 0.5) for i in range(k)})

    def test_the_wall_and_its_kind(self):
        """LIST's kind of wall, which the far mesh has, is the material the near mesh's walls are drawn with, a brick wall
        that is painted among them; MESH names every material it used, and no other."""
        h = self.open()
        kinds = collections.Counter()
        for b in self.buildings(h):
            head, a = self.done(h, MESH, mesh_request([b["item"]]))
            t = a["T"]
            skirt = a["P"][t][..., 2].min(1) < b["base_z"] - 1
            self.assertEqual({head["materials"][m] for m in a["M"][skirt]}, {"bne_bld_" + b["wall_kind"]}, b["wall_name"])
            kinds[b["wall_kind"], "painted" in b["wall_name"]] += 1
            self.assertIn(b["wall_name"], head["painted"])
            tint = lambda names: {k: [0.31, 0.32, 0.33] for k in names}       # noqa: E731
            same = lambda names: self.done(h, MESH, mesh_request([b["item"]], tints=tint(names)))[1]["C"].tobytes()  # noqa: E731
            names = [m[0] for m in self.done(h, INFO, {})[0]["materials"]]
            self.assertLessEqual(set(head["painted"]), set(names))
            self.assertEqual(same(head["painted"]), same(names), "no other's texture is seen")
        self.assertGreater(kinds["stucco", True], 0)
        self.assertGreater(kinds["brick", False], 0)
        self.assertEqual(set(kinds), {("stucco", True), ("brick", False)})

    def test_roof_forms(self):
        """Two flat decks at two heights are flat; of a gable the way a slope falls, of a lean-to its one way."""
        got = {b["key"]: b for b in self.buildings(self.open())}
        step, gable, lean = (got[f"way/9000000{n}"] for n in (14, 11, 24))
        self.assertGreater(step["top_z"], step["eave_z"] + 5.0)
        self.assertEqual([b["flat"] for b in (step, gable, lean)], [1, 0, 0])
        self.assertEqual([b["one_way"] for b in (step, gable, lean)], [0, 0, 1])
        self.assertTrue(math.isnan(step["down"]))
        for b in (gable, lean):             # (the whole invented place is turned by 2.9 degrees)
            self.assertAlmostEqual(b["down"], 177.1, delta=0.05)

    def test_shingles_only_on_slopes(self):
        """A flat roof on two levels, or beside a slope, is no shingle roof: each face by its own slope."""
        h = self.open()
        for tint in (0.05, 0.6):        # (the dark textures, the light ones)
            names = [m[0] for m in self.done(h, INFO, {})[0]["materials"]]
            tints = {k: [tint] * 3 for k in names if "roof" in k or k.startswith("o3e_v_rc_")}
            head, a = self.done(h, MESH, mesh_request([b["item"] for b in self.buildings(h)], tints=tints))
            p = a["P"][a["T"]]
            n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
            up = np.abs(n[:, 2]) / np.sqrt((n * n).sum(1))
            names = np.array(head["materials"])[a["M"]]
            on = lambda mat: up[names == mat]       # noqa: E731
            flat, slope = "bne_bld_roof_flat", "bne_bld_roof_slate"
            if tint > 0.5:
                flat, slope = o3i.LIGHTER[flat], o3i.LIGHTER[slope]
            self.assertGreater(len(on(flat)), 0)
            self.assertGreater(on(flat).min(), 0.98)
            self.assertGreater(len(on(slope)), 0)
            self.assertLess(on(slope).max(), 0.99)

    def test_textures_are_to_scale(self):
        """A texture repeats every 3 m of a wall and 6 m of a roof, runs level and is not mirrored."""
        h = self.open()
        head, a = self.done(h, MESH, mesh_request([b["item"] for b in self.buildings(h)]))
        names = np.array(head["materials"])[a["M"]]
        for prefix, repeat in (("bne_bld_brick", bld.SIDING_UV_M), ("bne_bld_stucco", bld.SIDING_UV_M),
                               ("bne_bld_stone", bld.SIDING_UV_M), ("bne_bld_roof", bld.ROOF_UV_M),
                               (LIGHT_ROOF, bld.ROOF_UV_M)):
            t = a["T"][np.char.startswith(names, prefix)]
            p, uv = a["P"][t], a["UV"][t].astype(np.float64) * repeat
            n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
            q = uv[:, 1:] - uv[:, :1]
            area = q[:, 0, 0] * q[:, 1, 1] - q[:, 0, 1] * q[:, 1, 0]
            size = np.sqrt((n * n).sum(1))
            up = n[:, 2] > -0.5 * size          # (a face seen from below is mirrored in its plan)
            np.testing.assert_allclose(area[up], size[up], atol=2e-3, rtol=0.02, err_msg=prefix)
            wall = np.abs(n[:, 2]) < 1e-6 * size
            np.testing.assert_allclose(np.ptp(p[wall][..., 2], axis=1), np.ptp(uv[wall][..., 1], axis=1), atol=1e-3)

    def test_budget(self):
        """Within the vertices asked for where the plain forms allow it, none left out, the same in any order."""
        h = self.open()
        got = self.buildings(h)
        full, plain = ({tuple(b["item"]): int(b[k]) for b in got} for k in ("n_full", "n_plain"))
        lowest, most = sum(plain.values()), sum(full.values())
        self.assertLess(lowest * 5, most)
        for verts in (0, lowest - 1, lowest, 20000, most - 1, most):
            runs = []
            for seed in range(3):
                items = [b["item"] for b in got]
                random.Random(seed).shuffle(items)
                _head, a = self.done(h, MESH, mesh_request(items, verts))
                self.assertEqual(len(a["ranges"]), len(items))
                self.assertTrue((a["ranges"][:, 3] > 0).all())
                n = [(plain if f else full)[tuple(i)] for i, f in zip(items, a["form"])]
                self.assertEqual(n, a["ranges"][:, 1].tolist())
                self.assertLessEqual(sum(n), max(verts, lowest))
                runs.append({tuple(i): (int(f), a["P"][v:v + k].tobytes(), a["C"][v:v + k].tobytes())
                             for i, f, (v, k, _t, _n) in zip(items, a["form"], a["ranges"].tolist())})
            self.assertEqual(runs[0], runs[1])
            self.assertEqual(runs[0], runs[2])
            forms = [r[0] for r in runs[0].values()]
            self.assertEqual(sum(forms) == 0, verts >= most)
            self.assertEqual(sum(forms) == len(got), verts <= lowest)

    def test_same_bytes_from_another_process(self):
        h = self.open()
        items = [b["item"] for b in self.buildings(h)]
        asks = [(INFO, {}), (NEAR, {"box": EVERYWHERE}), (LIST, {"box": EVERYWHERE}), (MESH, mesh_request(items, 20000))]
        want = [hashlib.sha256(self.n.call(h, op, req)[1]).hexdigest() for op, req in asks]
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "--digests", json.dumps(asks)], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(json.loads(r.stdout or "0"), want, r.stderr[-2000:])

    # ---- files that are not as they should be

    def test_files_missing_cut_or_changed(self):
        """Every file of the site away, a byte short or a bit changed: a reason that names no path, and done again when it
        is back. Objects not to be read are said to be so (2), not refused."""
        d = self.copy()
        _area, _base, index = index_of(d)
        used = {n["obj"]["sha256"] for n in index["nodes"] if n["lvl"] == 2}
        paths = [p for p in glob.glob(os.path.join(d, "**", "*"), recursive=True)
                 if p.endswith(".json") or os.path.basename(p).split(".")[0] in used]
        self.assertEqual(len(paths), 6 + 8)
        for path in paths:
            with open(path, "rb") as f:
                good = f.read()
            k = len(good) // 2
            for what, data in (("away", None), ("cut", good[:-1]), ("empty", b""),
                               ("changed", good[:k] + bytes([good[k] ^ 1]) + good[k + 1:])):
                os.remove(path)
                if data is not None:
                    with open(path, "wb") as f:
                        f.write(data)
                code, got = self.n.open(d)
                if code == DONE:
                    self.assertNotIn(".json", path)
                    code, got = self.n.call(got, LIST, {"box": EVERYWHERE})
                    self.assertEqual(code, UNREAD)
                with self.subTest(os.path.basename(path), what=what):
                    self.assertIn(code, (REFUSED, UNREAD))
                    self.assertRegex(got.decode(), r"^[A-Z]+: [\w .-]+$")
                    for no in ("a site", "o3i-native", "tiles", os.path.basename(path)):
                        self.assertNotIn(no, got.decode().replace("no frame.json", ""))
                with open(path, "wb") as f:
                    f.write(good)
        self.assertEqual(len(self.buildings(self.open(d))), 25)

    def test_an_object_that_is_no_object(self):
        """Bytes as pinned that cannot be decoded: that cell has no buildings, the others all theirs, and it stays so."""
        d = self.copy()
        data = b"\x0b\x01\x80abc\x03"           # (three bytes, well packed)

        def change(index):
            obj = next(n["obj"] for n in index["nodes"] if n["id"] == "2_0_0")
            obj.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), raw=3)
            os.makedirs(os.path.dirname(object_path(d, obj["sha256"])), exist_ok=True)
            with open(object_path(d, obj["sha256"]), "wb") as f:
                f.write(data)
        reseal(d, change)
        h = self.open(d)
        got = self.buildings(h)
        self.assertEqual({tuple(b["cell"].tolist()) for b in got}, {(-1, -1), (-1, 0), (0, -1)})
        self.assertEqual(len(got), 19)
        self.assertEqual(self.n.call(h, MESH, mesh_request([[0, 0, 0]])), (REFUSED, b"no such building"))

    def test_sizes_are_limited(self):
        """A cell announced larger than any can be has no buildings; the others have all theirs."""
        for key in ("raw", "bytes"):
            d = self.copy()
            reseal(d, lambda index, key=key: next(n["obj"] for n in index["nodes"] if n["id"] == "2_0_0")
                   .update({key: 60 << 20}))
            got = self.buildings(self.open(d))
            self.assertEqual(len(got), 19, key)

    def test_what_unpacks_too_large(self):
        """A cell of 9 kB that unpacks to more than any may: not unpacked, no buildings. With a piece of 1 MB that no
        reader knows it has all of them."""
        for name, n in (("one_mb", 25), ("four_mb", 19)):
            d = self.copy()
            replace(d, name)
            self.assertEqual(len(self.buildings(self.open(d))), n, name)

    def test_one_bad_record(self):
        """A building whose record cannot be read is refused alone: the others, also of its cell, are as they were."""
        d = self.copy()
        replace(d, "bad_record")
        want, got = ({tuple(b["item"]): b for b in self.buildings(self.open(f))} for f in (SITE, d))
        self.assertEqual(set(got), set(want))
        bad = [k for k, b in got.items() if b["reason"]]
        self.assertEqual([(k, got[k]["reason"]) for k in bad], [((0, 0, 0), "rules")])
        for k in set(got) - set(bad):
            self.assertEqual((got[k]["key"], got[k]["n_full"]), (want[k]["key"], want[k]["n_full"]))

    def test_a_wrong_length_is_no_missing_file(self):
        """An object that is its digest and not as long as the index says never will be: no buildings, not `not now`."""
        d = self.copy()
        reseal(d, lambda index: next(n["obj"] for n in index["nodes"] if n["id"] == "2_0_0").__setitem__("bytes", 9379))
        h = self.open(d)
        for _ in range(2):
            self.assertEqual(len(self.buildings(h)), 19)

    def test_random_calls(self):
        """2000 calls nobody would make, in a process of its own: answers with a code, no panic and no end of it."""
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "--fuzz", "2000", self.copy()], capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        codes = {int(k): v for k, v in json.loads(r.stdout).items()}
        self.assertEqual(sum(codes.values()), 2000)
        self.assertEqual(set(codes), {DONE, REFUSED, UNREAD, BAD}, codes)
        self.assertGreater(min(codes.values()), 10, codes)


def fuzz(calls, folder):
    """Prints {code: calls}. Requests with one piece replaced, any handle, objects cut or changed meanwhile."""
    n, rng, codes = Native(), random.Random(11), collections.Counter()
    pieces = [b"0", b"-1", b"1e308", b"-1e6", b"4294967296", b"0.5", b"null", b"true", b'""', b'"\\ud800"', b"[]", b"{}",
              b"[[[]]]", b"NaN", b"", b",", b"]", b"}", b"\x00", b"\xff\xfe", b'{"box":[0,0,1,1]}', b"9" * 400]
    h = n.open(folder)[1]
    good = [(INFO, b"{}"), *((op, json.dumps({"box": b}).encode()) for op in (NEAR, LIST)
                             for b in (EVERYWHERE, [0, 0, 9, 9], [-200, 5, -150, 9])),
            (MESH, json.dumps(mesh_request([[0, 0, 0], [0, 0, 5], [-1, 0, 3]], 9000, {"o3e_v_gen_detail": [1, 0, 1]},
                                           {"bare_lit": [0.5, 0.25, 0]})).encode()),
            (MESH, json.dumps(mesh_request([[0, 0, 6]])).encode())]
    objects = sorted(glob.glob(os.path.join(folder, "objects", "**", "*.br"), recursive=True))
    for _ in range(calls):
        op, req = rng.choice(good)
        for _ in range(rng.randrange(4)):
            token = rng.choice([m.span() for m in re.finditer(rb'-?[0-9][0-9.e+-]*|"[^"]*"|[][{}:,]|$', req)])
            req = req[:token[0]] + rng.choice(pieces) + req[token[1]:]
        if rng.random() < 0.1:
            req = req[:rng.randrange(len(req) + 1)]
        path = data = None
        if rng.random() < 0.3:
            path = rng.choice(objects)
            with open(path, "rb") as f:
                data = f.read()
            bad = bytearray(data[:rng.randrange(len(data) + 1)])
            if bad and rng.random() < 0.5:
                bad[rng.randrange(len(bad))] ^= 1 << rng.randrange(8)
            with open(path, "wb") as f:
                f.write(bad)
        if rng.random() < 0.05:
            code, got = n.open(folder, req=req)
        else:
            handle = h if rng.random() < 0.95 else rng.choice((0, h + 1, 2 ** 64 - 1))
            code, got = n.call(handle, op if rng.random() < 0.95 else rng.randrange(2 ** 32), req)
        codes[code] += 1
        if path:
            with open(path, "wb") as f:
                f.write(data)
        if rng.random() < 0.02:
            code, again = n.open(folder)
            assert code == DONE and n.call(again, INFO, b"{}")[0] == DONE, again
            n.lib.o3i_close(h)
            h = again
    print(json.dumps(codes))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fuzz"]:
        fuzz(int(sys.argv[2]), sys.argv[3])
    elif sys.argv[1:2] == ["--digests"]:
        native = Native()
        site = native.open(SITE)[1]
        print(json.dumps([hashlib.sha256(native.call(site, op, req)[1]).hexdigest()
                          for op, req in json.loads(sys.argv[2])]))
    else:
        unittest.main()
