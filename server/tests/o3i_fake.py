"""A stand-in for the instruction files' native library (native/o3i) and a small invented site for it.

The library's five C functions (o3i.C_CALLS) as ctypes callbacks, so that o3i.py passes the same pointers and buffers as
to the real one, over a format of the tests' own: write_site puts a pinned index, one object per 128 m cell and a few
textures into a folder, checked by digest like the real files. The site is in the middle of an ocean, its buildings
plain boxes; what it draws is only as true as the tests need.

    folder = write_site(tmp)            the site
    with installed(folder) as lib: ...  o3i.py on it: BNE_O3I_DIR set, the build frozen; lib.calls, lib.open_buffers
"""
import contextlib
import ctypes
import hashlib
import io
import json
import logging
import math
import os
import sys
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import o3i  # noqa: E402

AREA, LAT0, LON0 = "testarea", 47.0, -30.0
CELL = 128.0
ATLAS = {"bare_lit": [0.0, 0.5, 0.25, 1.0], "bare_dark": [0.25, 0.5, 0.5, 1.0], "solid_trim": [0.501, 0.2, 0.502, 0.201]}


def box_foot(x, y, w, d, turn=0.0):
    """The four edges (4, 4) of a w x d m rectangle centred on (x, y), turned `turn` radians, counter-clockwise."""
    c, s = math.cos(turn), math.sin(turn)
    p = np.array([(x + c * a - s * b, y + s * a + c * b)
                  for a, b in ((-w / 2, -d / 2), (w / 2, -d / 2), (w / 2, d / 2), (-w / 2, d / 2))])
    return np.concatenate([p, np.roll(p, -1, 0)], 1).tolist()


def building(key, x, y, w=10.0, d=20.0, turn=0.0, **kw):
    b = dict(source="org.osm.overpass", key=key, foot=box_foot(x, y, w, d, turn), at=[x, y], z0=12.0, base_z=12.0,
             eave_z=21.0, top_z=21.5, floors=3, area=w * d, closure=0.001, cover=1.0, flat=1, down=None, one_way=0,
             reason="", wall_name="o3e_v_lib_wall_brick_a", roof_name="o3e_v_facade_generic_roof", windows=24)
    b.update(kw)
    b.setdefault("wall_kind", "stucco" if "painted" in b["wall_name"] else "brick")
    return b


def buildings():
    """The site's buildings: way/900000001 plain; 2 with a pitched roof; 3 far from the site's origin; 4 a long one; 5
    twice in the files; 6 .. 12 a row of houses with as many windows each."""
    out = [building("way/900000001", 30.0, 40.0, turn=0.3),
           building("way/900000002", 60.0, 35.0, 8.0, 12.0, turn=-0.2, flat=0, top_z=24.5, down=101.0, reason="",
                    wall_name="o3e_v_lib_wall_painted_brick_b", roof_name="o3e_v_lib_roof_slate"),
           building("way/900000003", 1890.3, -1210.7, turn=0.7),
           building("relation/900000004", 200.0, 150.0, 150.0, 14.0, turn=0.1),
           building("way/900000005", -60.0, 30.0), building("way/900000005", -60.0, 52.0)]
    return out + [building(f"way/{900000006 + k}", -100.0 + 8.0 * k, -40.0, 8.0, 14.0) for k in range(7)]


def _texture(rgb, seed, size=16):
    from PIL import Image
    noise = np.random.default_rng(seed).integers(-20, 21, (size, size, 3))
    out = io.BytesIO()
    Image.fromarray(np.clip(np.asarray(rgb) + noise, 0, 255).astype(np.uint8)).save(out, "PNG")
    return out.getvalue()


def _put(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def write_site(folder, built=None):
    """The site of `built` (buildings()) in folder, its latest build. The folder's path."""
    folder = str(folder)
    materials = []
    for k, (name, rgb, colour) in enumerate((("o3e_v_facade_generic_roof", None, (0.40, 0.35, 0.30)),
                                             ("o3e_v_gen_detail", (90, 100, 120), (1.0, 1.0, 1.0)),
                                             ("o3e_v_lib_roof_slate", (60, 66, 72), (1.0, 1.0, 1.0)),
                                             ("o3e_v_lib_wall_brick_a", (150, 90, 70), (0.9, 0.8, 0.8)),
                                             ("o3e_v_lib_wall_painted_brick_b", (190, 200, 180), (1.0, 1.0, 1.0)))):
        path = None
        if rgb is not None:
            data = _texture(rgb, k)
            path = f"materials/{hashlib.sha256(data).hexdigest()[:32]}.png"
            _put(os.path.join(folder, path), data)
        materials.append([name, path, colour])
    cells = {}
    for b in buildings() if built is None else built:
        cells.setdefault(tuple(int(v // CELL) for v in b["at"]), []).append(b)
    roots = []
    for (x, y), rows in sorted(cells.items()):
        data = json.dumps(rows, sort_keys=True).encode()
        roots.append([x, y, hashlib.sha256(data).hexdigest()])
        _put(object_path(folder, x, y, roots[-1][2]), data)
    digest = lambda v: hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest()       # noqa: E731
    index = json.dumps({"area": AREA, "lat0": LAT0, "lon0": LON0, "cells": roots, "materials": materials, "atlas": ATLAS,
                        "frame": "sha256:" + digest([LAT0, LON0]), "tables": digest(ATLAS),
                        "materials_sha256": digest(materials)}, sort_keys=True).encode()
    pin = hashlib.sha256(index).hexdigest()
    _put(os.path.join(folder, AREA, pin + ".json"), index)
    _put(os.path.join(folder, "latest.json"), json.dumps({"area": AREA, "pin": pin}).encode())
    return folder


def object_path(folder, x, y, root):
    return os.path.join(folder, "objects", f"{x}_{y}_{root[:16]}.json")


class Fail(Exception):
    def __init__(self, code, why):
        super().__init__(why)
        self.code = code


def _read(path, digest):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        raise Fail(2, "object not readable") from None
    if hashlib.sha256(data).hexdigest() != digest:
        raise Fail(2, "object is not its digest")
    return data


def reply(head, arrays=None):
    """An O3IB blob."""
    body, table = b"", {}
    for name, a in (arrays or {}).items():
        body += b"\0" * (-len(body) % 8)
        table[name] = [a.dtype.str, list(a.shape), len(body)]
        body += a.tobytes()
    js = json.dumps({**head, "arrays": table}).encode()
    out = b"O3IB" + len(js).to_bytes(4, "little") + js
    return out + b"\0" * (-len(out) % 8) + body


class Library:
    """The five functions over write_site's folders. calls: (operation, request) of each o3i_call; open_buffers: the
    answers not given back; fail: {operation: (code, reason)} answers those with an error."""

    def __init__(self, abi=o3i.ABI):
        self.calls, self.fail, self.sites, self.open_buffers, self._next = [], {}, {}, {}, 1
        self._keep = []
        fns = {"o3i_abi": lambda: abi, "o3i_open": self._open, "o3i_call": self._call, "o3i_free": self._free,
               "o3i_close": lambda h: self.sites.pop(h, None) and None}
        for name, result, args in o3i.C_CALLS:
            # (c_char_p would stop at a zero byte: the raw pointer, as C sees it)
            args = [ctypes.c_void_p if a is ctypes.c_char_p else a for a in args]
            cb = ctypes.CFUNCTYPE(result, *args)(fns[name])
            self._keep.append(cb)
            fn = ctypes.cast(cb, ctypes.c_void_p).value
            typed = ctypes.CFUNCTYPE(result, *[a for _n, _r, a_ in o3i.C_CALLS if _n == name for a in a_])(fn)
            setattr(self, name, typed)

    def _give(self, out, code, data):
        raw = (ctypes.c_uint8 * max(len(data), 1)).from_buffer_copy(data or b"\0")
        at = ctypes.addressof(raw)
        self.open_buffers[at] = raw
        out[0].ptr, out[0].len, out[0].cap = ctypes.cast(raw, ctypes.POINTER(ctypes.c_uint8)), len(data), len(raw)
        return code

    def _free(self, buf):
        if buf[0].ptr:
            del self.open_buffers[ctypes.addressof(buf[0].ptr.contents)]        # (a KeyError: given back twice)
            buf[0].ptr, buf[0].len, buf[0].cap = None, 0, 0

    def _run(self, out, fn):
        try:
            return self._give(out, 0, fn())
        except Fail as e:
            return self._give(out, e.code, str(e).encode())
        except Exception as e:                                  # (as the real one: a panic is an answer)
            return self._give(out, 4, f"panic: {e!r}".encode())

    def _open(self, req, n, handle, out):
        def go():
            d = json.loads(ctypes.string_at(req, n))
            folder, area, pin = d["dir"], d["area"], d["pin"]
            try:
                if pin is None:
                    with open(os.path.join(folder, "latest.json"), "rb") as f:
                        got = json.load(f)
                    area, pin = got["area"], got["pin"]
                with open(os.path.join(folder, area, pin + ".json"), "rb") as f:
                    data = f.read()
            except OSError:
                raise Fail(2, "no index") from None
            if hashlib.sha256(data).hexdigest() != pin:
                raise Fail(1, "the index is not its pin")
            handle[0] = self._next
            self.sites[self._next] = dict(json.loads(data), folder=folder, pin=pin)
            self._next += 1
            return b""
        return self._run(out, go)

    def _call(self, h, op, req, n, out):
        def go():
            name = {v: k for k, v in o3i.OPS.items()}.get(op)
            if name is None or h not in self.sites:
                raise Fail(3, "bad call")
            d = json.loads(ctypes.string_at(req, n))
            self.calls.append((name, d))
            if name in self.fail:
                raise Fail(*self.fail[name])
            return getattr(self, "_" + name)(self.sites[h], d)
        return self._run(out, go)

    @staticmethod
    def _info(s, d):
        xs, ys = [c[0] for c in s["cells"]], [c[1] for c in s["cells"]]
        return reply({k: s[k] for k in ("area", "pin", "frame", "tables", "materials_sha256", "lat0", "lon0", "materials")}
                     | {"rules": 1, "cells": s["atlas"], "box": [min(xs) * CELL, min(ys) * CELL, (max(xs) + 1) * CELL,
                                                                 (max(ys) + 1) * CELL]})

    @staticmethod
    def _cells(s, box, ring):
        x0, y0, x1, y1 = (math.floor(v / CELL) for v in box)
        return [c for c in s["cells"] if x0 - ring <= c[0] <= x1 + ring and y0 - ring <= c[1] <= y1 + ring]

    def _near(self, s, d):
        return reply({"cells": self._cells(s, d["box"], 1)})

    @staticmethod
    def _rows(s, x, y):
        root = next(c[2] for c in s["cells"] if c[:2] == [x, y])
        return json.loads(_read(object_path(s["folder"], x, y, root), root))

    @staticmethod
    def _size(b, plain):
        return 8 * 4 + (0 if plain else 4 * b["windows"])

    def _list(self, s, d):
        rows = []
        for x, y, _root in self._cells(s, d["box"], 1):
            self._rows(s, x, y)
        for x, y, _root in self._cells(s, d["box"], 0):
            rows += [((x, y), k, b) for k, b in enumerate(self._rows(s, x, y))]
        bs = [b for _c, _k, b in rows]
        f8 = lambda k: np.array([b[k] for b in bs], "<f8")       # noqa: E731
        return reply({k: [b[k] for b in bs] for k in ("source", "key", "wall_name", "roof_name", "reason", "wall_kind")}, {
            "cell": np.array([c for c, _k, _b in rows], "<i4").reshape(-1, 2),
            "row": np.array([k for _c, k, _b in rows], "<u4"),
            "foot": np.array([e for b in bs for e in b["foot"]], "<f8").reshape(-1, 4),
            "foot_off": np.cumsum([0] + [len(b["foot"]) for b in bs]).astype("<u4"),
            **{k: f8(k) for k in ("z0", "base_z", "eave_z", "top_z", "closure", "area", "cover")},
            "down": np.array([math.nan if b["down"] is None else b["down"] for b in bs], "<f8"),
            "floors": np.array([b["floors"] for b in bs], "<u4"),
            **{k: np.array([b[k] for b in bs], "|u1") for k in ("flat", "one_way")},
            "n_full": np.array([b.get("n_full", self._size(b, False)) for b in bs], "<u4"),
            "n_plain": np.array([self._size(b, True) for b in bs], "<u4")})

    def _mesh(self, s, d):
        got = [self._rows(s, x, y)[row] for x, y, row in d["items"]]
        plain = [False] * len(got)
        # (the largest saving first; ties as asked for: the real one goes by id, this one shows an unsorted request)
        for k in sorted(range(len(got)), key=lambda k: -got[k]["windows"]):
            if sum(self._size(b, p) for b, p in zip(got, plain)) <= d["verts"]:
                break
            plain[k] = True
        names = ["bne_bld_brick", "bne_bld_stucco", "bne_bld_roof_flat", "bne_bld_roof_slate", "bne_fr_house_glass"]
        colour = {m[0]: m[2] for m in s["materials"]}
        P, UV, T, M, C, ranges, painted = [], [], [], [], [], [], set()

        def quad(p, uv, mat, name):
            painted.add(name)
            tint = d["tints"].get(name, [1.0, 1.0, 1.0])
            i = len(P)
            P.extend(p), UV.extend(uv), T.extend([(i, i + 1, i + 2), (i, i + 2, i + 3)]), M.extend([mat, mat])
            C.extend([[round(255 * min(t * c, 1.0)) for t, c in zip(tint, colour[name])] + [255]] * 4)

        for b, p_ in zip(got, plain):
            v0, t0 = len(P), len(T)
            wall = 1 if "painted" in b["wall_name"] else 0
            z0, z1 = b["z0"] - 3.0, b["top_z"]
            for x0, y0, x1, y1 in b["foot"]:
                ln = math.hypot(x1 - x0, y1 - y0)
                quad([(x0, y0, z0), (x1, y1, z0), (x1, y1, z1), (x0, y0, z1)],
                     [(0, z0 / 3), (ln / 3, z0 / 3), (ln / 3, z1 / 3), (0, z1 / 3)], wall, b["wall_name"])
            ring = [e[:2] for e in b["foot"]]
            quad([(x, y, z1) for x, y in ring], [(x / 6, y / 6) for x, y in ring], 2 if b["flat"] else 3, b["roof_name"])
            quad([(x, y, b["base_z"]) for x, y in ring], [(x / 6, y / 6) for x, y in ring], 2, "o3e_v_facade_generic_roof")
            x0, y0, x1, y1 = b["foot"][0]
            i = len(P)              # (a gable's lone triangle, twice: not every triangle has a partner)
            for k in (0, 1):
                P.extend([(x0, y0, z1), (x1, y1, z1), ((x0 + x1) / 2, (y0 + y1) / 2, z1 + 0.5 + k)])
                UV.extend([(0, 0), (1, 0), (0.5, 0.5)]), M.append(wall), C.extend([[200, 100, 50 + k, 255]] * 3)
                T.append((i + 3 * k, i + 3 * k + 1, i + 3 * k + 2))
            P.extend([(x0, y0, z1)] * 2), UV.extend([(0, 0)] * 2), C.extend([[1, 2, 3, 255]] * 2)     # (_size: 8 quads)
            for k in range(0 if p_ else b["windows"]):
                t, z = (k + 0.5) / b["windows"], b["base_z"] + 1.0
                ax, ay = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
                quad([(ax, ay, z), (ax + 0.1, ay, z), (ax + 0.1, ay, z + 1), (ax, ay, z + 1)],
                     [(0, 0), (1, 0), (1, 1), (0, 1)], 4, "o3e_v_gen_detail")
            ranges.append((v0, len(P) - v0, t0, len(T) - t0))
        return reply({"materials": names, "painted": sorted(painted)}, {
            "P": np.array(P, "<f8").reshape(-1, 3), "UV": np.array(UV, "<f4").reshape(-1, 2),
            "T": np.array(T, "<u4").reshape(-1, 3), "M": np.array(M, "<u2"), "C": np.array(C, "|u1").reshape(-1, 4),
            "ranges": np.array(ranges, "<u4").reshape(-1, 4), "form": np.array(plain, "|u1")})


@contextlib.contextmanager
def installed(folder, lib=None, freeze=True, real=False):
    """o3i.py on the site in folder, as a server's process that has just frozen it; its state put back afterwards.
    real: with the native library itself (lib is None then)."""
    lib = None if real else lib or Library()
    env = {"BNE_O3I_DIR": str(folder)}
    with contextlib.ExitStack() as st:
        st.enter_context(mock.patch.dict(os.environ, env))
        for name in ("BNE_O3I_PIN", "BNE_O3I_PLACE"):
            os.environ.pop(name, None)
        if not real:
            st.enter_context(mock.patch.object(o3i, "_load", lambda: lib))
        for name, value in (("_site", None), ("_site_for", None), ("_site_at", 0.0), ("_stats", {}), ("_seats", [])):
            st.enter_context(mock.patch.object(o3i, name, value))
        if freeze:
            o3i.freeze(logging.getLogger("earthd.o3i"))
        yield lib
