"""make_rim_template.py: the terrain rim skirt's cut templates (tq566, rimskirt.lua).

The terrain block's outer ring of squares is a hole (the .ter writer forces material 255 on rows / columns 0 and N-1,
native terrainblock.rs). rimskirt.lua fills it per side with one TSStatic (collisionType None) whose shape is a copy of
this template with its vertices, colours, normals and bounds written in place: no mesh is built at runtime.

One template per block size N (512 / 1024 / 2048), shared by the four sides. N slots along the side; each slot has its
own vertices (nothing shared, so a slot collapses to one point without touching its neighbours) and its own vertex
colours (format 2: the side's ground colour per slot, rimskirt.lua; the material bngEarthRim2 multiplies by them):
  quad 'h' (kind 0)  the ring square, horizontal                 4 vertices
  quad 'c' (kind 1)  the curtain down from its outer edge         4 vertices
  quad 'r' (kind 2)  a return curtain, slots 0 and N-1 only       4 vertices
Quads in slot-major order: slot 0 h, c, r, slot 1 h, c, ..., slot N-1 h, c, r. Template quad q has corners 0..3 and the
triangles (0, 1, 2), (0, 2, 3), counter-clockwise from its front in cdae.encode's input convention (Collada: CCW from
outside); rimskirt.lua writes each quad's corners so that this order is CCW seen from above ('h') or from outside
('c', 'r').

The placeholder colours are (k % 251, (k // 251) % 251, 128, 255) for template vertex k (no two alike), so the
colours blob through vmap identifies itself like the verts blob. The placeholder positions are non-integral, so every
scalar rimskirt.lua patches (shape radius, tubeRadius, centre[3], bounds[6]; the mesh's bounds[6], centre[3], radius)
is packed as a 5-byte msgpack float32 (0xca): cdae._pack writes an integral float as an int, whose width would differ.
The sidecar rim_<N>.json lists the byte offset of each such tag, the verts, colors and norms blobs, and vmap: for
template vertex 4*q + corner, the vertex index the file stores it at (the encoder renumbers vertices by first use,
cdae._mesh_data).

  python3 tools/make_rim_template.py            write all three (+ sidecars) and check each
  python3 tools/make_rim_template.py --check    only check the committed files (decode, offsets, round trip)
  python3 tools/make_rim_template.py --verify PATCHED.cdae N
                                                decode a patched copy (e.g. one rimskirt.lua wrote) and check its
                                                bounds / centre / radius against its own vertices

Both the write and --check also cover the rim's colour tables fixture (mod/tests/fixtures/rim_colour_tables.json:
GROUND_RGB and its dirt fallback from server/l0roads.py, the ASPHALT_OLD names of server/surface.py MATERIALS), the
evaluated server tables that rimskirt.lua's mirrors are compared with (test_rimskirt_colour.lua; the fixture against
the imported tables: server/tests/test_l0roads.py RimColourFixtureTest).
"""
import argparse
import ast
import json
import math
import os
import struct
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "server"))
try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:
    pass

import numpy as np  # noqa: E402

import cdae  # noqa: E402

SIZES = (512, 1024, 2048)
MATERIAL = "bngEarthRim2"       # (format 2: a new name, so a format-1 flat material can never bind)
OBJECT = "rim"
FORMAT = 2                      # 2: vertex colours (tq566-rimcolour)
OUT_DIR = os.path.join(HERE, "mod", "beamng_earth", "levels", "beamng_earth", "art", "shapes", "beamngEarth", "rim")
KIND_H, KIND_C, KIND_R = 0, 1, 2
COLOUR_FIXTURE = os.path.join(HERE, "mod", "tests", "fixtures", "rim_colour_tables.json")


def _module_ast(name):
    with open(os.path.join(HERE, "server", name + ".py"), encoding="utf-8") as f:
        return ast.parse(f.read())


def _assigned(tree, name):
    """The literal value of the module-level assignment to name (ast.literal_eval: any formatting, a computed value
    raises instead of being skipped)."""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise SystemExit(f"{name} not assigned at module level")


def colour_tables():
    """The rim's colour tables from the server sources, evaluated (not pattern-matched): {"GROUND_RGB": {name: [r, g,
    b]}, "DIRT": the fallback name ground_palette reads (dirt = GROUND_RGB[...]), "ROAD": sorted ASPHALT_OLD names}."""
    l0 = _module_ast("l0roads")
    rgb = _assigned(l0, "GROUND_RGB")
    dirt = []
    for node in ast.walk(l0):
        if isinstance(node, ast.FunctionDef) and node.name == "ground_palette":
            for a in ast.walk(node):
                if isinstance(a, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "dirt" for t in a.targets) \
                        and isinstance(a.value, ast.Subscript) and isinstance(a.value.value, ast.Name) \
                        and a.value.value.id == "GROUND_RGB":
                    dirt.append(ast.literal_eval(a.value.slice))
    if len(dirt) != 1 or dirt[0] not in rgb:
        raise SystemExit(f"ground_palette's dirt fallback not found as one GROUND_RGB[...] lookup: {dirt}")
    mats = _assigned(_module_ast("surface"), "MATERIALS")
    road = sorted({nm for nm, model in mats if model == "ASPHALT_OLD"})
    return {"GROUND_RGB": {k: [int(c) for c in v] for k, v in sorted(rgb.items())}, "DIRT": dirt[0], "ROAD": road}


COLOUR_FIXTURE_COMMENT = ("Generated by tools/make_rim_template.py (do not edit; --check fails when it differs from the "
                          "server tables): server/l0roads.py GROUND_RGB and ground_palette's dirt fallback, the "
                          "ASPHALT_OLD names of server/surface.py MATERIALS. rimskirt.lua's GROUND_RGB / DIRT / ROAD "
                          "mirrors are checked against it (mod/tests/test_rimskirt_colour.lua), it against the imported "
                          "server tables (server/tests/test_l0roads.py RimColourFixtureTest).")


def colour_fixture_text():
    """The fixture's canonical text: one colour a line, keys sorted (so a diff shows the entry that changed)."""
    t = colour_tables()
    d = json.dumps
    rgb = ",\n".join(f"  {d(k)}: {d(v)}" for k, v in t["GROUND_RGB"].items())
    return (f'{{\n "comment": {d(COLOUR_FIXTURE_COMMENT)},\n "DIRT": {d(t["DIRT"])},\n "GROUND_RGB": {{\n{rgb}\n }},\n'
            f' "ROAD": {d(t["ROAD"])}\n}}\n')


def quads(n):
    """[(slot, kind)] in template order."""
    out = []
    for s in range(n):
        out.append((s, KIND_H))
        out.append((s, KIND_C))
        if s == 0 or s == n - 1:
            out.append((s, KIND_R))
    return out


def placeholder(n):
    """(positions (4q, 3), tris (2q, 3)): quad q a unit square at x = 2q + 0.375 .. +1, y 0.625 .. 1.625, z 0.125 +
    q / 4096 (no two vertices alike, nothing integral)."""
    qs = quads(n)
    P = np.zeros((4 * len(qs), 3))
    T = np.zeros((2 * len(qs), 3), np.int64)
    corner = ((0, 0), (1, 0), (1, 1), (0, 1))       # CCW from +z
    for q in range(len(qs)):
        for c, (dx, dy) in enumerate(corner):
            P[4 * q + c] = (2 * q + 0.375 + dx, 0.625 + dy, 0.125 + q / 4096.0)
        T[2 * q] = (4 * q, 4 * q + 1, 4 * q + 2)
        T[2 * q + 1] = (4 * q, 4 * q + 2, 4 * q + 3)
    return P, T


def placeholder_colors(n):
    """(4q, 4) uint8 RGBA in template order: vertex k -> (k % 251, (k // 251) % 251, 128, 255)."""
    k = np.arange(4 * len(quads(n)))
    return np.stack([k % 251, (k // 251) % 251, np.full_like(k, 128), np.full_like(k, 255)], 1).astype(np.uint8)


def _tag_at(b, i, what):
    if b[i] != 0xCA:
        raise cdae.CdaeError(f"{what} at {i} is not a float32 (0x{b[i]:02x})")
    return i


def _floats_at(b, i, n, what):
    """Offsets of the n float32 tags of a msgpack array at b[i]; (offsets, next index)."""
    if b[i] != 0x90 | n:
        raise cdae.CdaeError(f"{what} at {i} is not a {n}-array")
    offs = [_tag_at(b, i + 1 + 5 * k, f"{what}[{k}]") for k in range(n)]
    return offs, i + 1 + 5 * n


def offsets(b):
    """Byte offsets of the patched fields of a plain one-mesh shape (each scalar: its 0xca tag; blobs: first byte)."""
    if struct.unpack_from("<I", b)[0] != cdae.VERSION_WORD:
        raise cdae.CdaeError("version word")
    header, i = cdae.unpack_one(b, 8)
    if header.get("compression"):
        raise cdae.CdaeError("template must be plain")
    s = cdae._Stream(b, i)
    s.float(), s.int()                              # smallestVisibleSize / DL
    o = {"shapeRadius": _tag_at(b, s.i, "radius")}
    s.float()
    o["tubeRadius"] = _tag_at(b, s.i, "tubeRadius")
    s.float()
    o["shapeCenter"], s.i = _floats_at(b, s.i, 3, "center")
    o["shapeBounds"], s.i = _floats_at(b, s.i, 6, "bounds")
    for _name in cdae.SHAPE_VECTORS:
        s.vector()
    for _ in range(s.int()):
        s.next()
    if s.int() != 1:
        raise cdae.CdaeError("one mesh expected")
    if s.int() != 0:
        raise cdae.CdaeError("standard mesh expected")
    s.int(), s.int(), s.int()
    o["meshBounds"], s.i = _floats_at(b, s.i, 6, "mesh bounds")
    o["meshCenter"], s.i = _floats_at(b, s.i, 3, "mesh center")
    o["meshRadius"] = _tag_at(b, s.i, "mesh radius")
    s.float()
    for name in cdae.MESH_VECTORS:
        n, size, data = s.vector()
        if name in ("verts", "colors", "norms"):
            o[name] = s.i - len(data)
            o[name + "Count"] = n
    return o


def first_use_map(P, b):
    """vmap[k] = the stored index of template vertex k, found by its (unique) placeholder position."""
    d = cdae.decode(b)
    V = cdae.mesh_arrays(d["meshes"][0])["verts"]
    key = {tuple(v): k for k, v in enumerate(V.tolist())}
    if len(key) != len(V):
        raise cdae.CdaeError("placeholder positions not unique")
    P32 = P.astype(np.float32)
    vmap = [key[tuple(p)] for p in P32.tolist()]
    if sorted(vmap) != list(range(len(V))):
        raise cdae.CdaeError("vmap is not a permutation")
    return vmap


def f32(x):
    return float(np.float32(x))


def bounds_of(V):
    """(lo, hi, centre, shape radius, mesh radius) as cdae._mesh_body / encode compute them, float32."""
    V = np.asarray(V, np.float32)
    lo, hi = V.min(0), V.max(0)
    c = ((lo + hi) * np.float32(0.5)).astype(np.float32)
    half = ((hi - lo) * np.float32(0.5)).astype(np.float32)
    shape_r = float(np.sqrt(np.float32((half * half).sum(dtype=np.float32))))
    d = V - c
    mesh_r = float(np.sqrt((d * d).sum(1, dtype=np.float32).max()))
    return lo, hi, c, shape_r, mesh_r


def patch(b, side, V_template_order, N_template_order, C_template_order=None):
    """The template bytes with stored vertices / normals / bounds (and colours, (nv, 4) uint8 RGBA, when given)
    replaced (the reference for rimskirt.lua's patchTemplate): V, N, C in template order (4q + corner)."""
    vmap = side["vmap"]
    o = side["offsets"]
    nv = len(vmap)
    V = np.zeros((nv, 3), np.float32)
    NN = np.zeros((nv, 3), np.float32)
    V[vmap] = np.asarray(V_template_order, np.float32)
    NN[vmap] = np.asarray(N_template_order, np.float32)
    lo, hi, c, shape_r, mesh_r = bounds_of(V)
    out = bytearray(b)

    def put(at, x):
        assert out[at] == 0xCA
        out[at + 1:at + 5] = struct.pack(">f", f32(x))

    put(o["shapeRadius"], shape_r)
    put(o["tubeRadius"], shape_r)
    for k in range(3):
        put(o["shapeCenter"][k], c[k])
        put(o["meshCenter"][k], c[k])
    for k in range(3):
        put(o["shapeBounds"][k], lo[k])
        put(o["shapeBounds"][3 + k], hi[k])
        put(o["meshBounds"][k], lo[k])
        put(o["meshBounds"][3 + k], hi[k])
    put(o["meshRadius"], mesh_r)
    out[o["verts"]:o["verts"] + 12 * nv] = V.astype("<f4").tobytes()
    out[o["norms"]:o["norms"] + 12 * nv] = NN.astype("<f4").tobytes()
    if C_template_order is not None:
        CC = np.zeros((nv, 4), np.uint8)
        CC[vmap] = np.asarray(C_template_order, np.uint8)
        out[o["colors"]:o["colors"] + 4 * nv] = CC.tobytes()
    return bytes(out)


def verify(b, side=None):
    """Decode a (patched) shape and check its bounds / centre / radii against its own vertices; returns the decode."""
    d = cdae.decode(b)
    if len(d["meshes"]) != 1:
        raise cdae.CdaeError("one mesh expected")
    m = d["meshes"][0]
    V = cdae.mesh_arrays(m)["verts"]
    if m["colors"][0] != len(V) or m["colors"][1] != 4:
        raise cdae.CdaeError("one RGBA colour per vertex expected (format 2)")
    lo, hi, c, shape_r, mesh_r = bounds_of(V)
    want_b = [f32(x) for x in lo] + [f32(x) for x in hi]
    for name, got, want in (("shape bounds", d["bounds"], want_b), ("mesh bounds", m["bounds"], want_b),
                            ("shape center", d["center"], [f32(x) for x in c]),
                            ("mesh center", m["center"], [f32(x) for x in c])):
        if [f32(x) for x in got] != [f32(x) for x in want]:
            raise cdae.CdaeError(f"{name}: {got} != {want}")
    # radii: at least the vertices' own (rimskirt.lua pads them outward by a hair: x * 1.000001 + 1e-4)
    for name, got, want in (("radius", d["radius"], shape_r), ("tubeRadius", d["tubeRadius"], shape_r),
                            ("mesh radius", m["radius"], mesh_r)):
        if not want <= got <= want * 1.00001 + 0.01:
            raise cdae.CdaeError(f"{name}: {got} not in [{want}, {want * 1.00001 + 0.01}]")
    if side is not None:
        if len(b) != side["fileLength"]:
            raise cdae.CdaeError("file length changed")
        if [x for x in d["materials"]] and d["materials"][0]["name"] != MATERIAL:
            raise cdae.CdaeError("material")
    return d


def build(n):
    P, T = placeholder(n)
    b = cdae.encode(P, T, material=MATERIAL, object_name=OBJECT, close=False, packed=False,
                    colors=placeholder_colors(n))
    o = offsets(b)
    nv = len(P)
    if o["vertsCount"] != nv or o["normsCount"] != nv or o["colorsCount"] != nv or nv >= cdae.VERTS_MAX:
        raise cdae.CdaeError(f"vertex count {o['vertsCount']} / {o['normsCount']} != {nv} (or past one mesh)")
    vmap = first_use_map(P, b)
    side = {"format": FORMAT, "N": n, "versionWord": cdae.VERSION_WORD, "fileLength": len(b), "material": MATERIAL,
            "nv": nv, "nq": nv // 4, "layout": "slot-major: h, c, then r at slots 0 and N-1; corners 0..3",
            "offsets": {k: v for k, v in o.items() if not k.endswith("Count")}, "vmap": vmap}
    return b, side


def check(n, b, side, P=None):
    """The committed template: placeholders where the sidecar says, the placeholders' extrema computed independently
    from the placeholder positions, and a patch + decode round trip with a non-trivial geometry."""
    if P is None:
        P, _T = placeholder(n)
    o = side["offsets"]
    scalars = [o["shapeRadius"], o["tubeRadius"], o["meshRadius"]] + o["shapeCenter"] + o["shapeBounds"] \
        + o["meshCenter"] + o["meshBounds"]
    for at in scalars:
        if not 0 <= at < len(b) - 4 or b[at] != 0xCA:
            raise cdae.CdaeError(f"offset {at} is not a float32 tag")
    nv = side["nv"]
    for name, el in (("verts", 12), ("colors", 4), ("norms", 12)):
        if not 0 < o[name] <= len(b) - el * nv:
            raise cdae.CdaeError(f"{name} blob out of range")
    if not o["verts"] < o["colors"] < o["norms"]:
        raise cdae.CdaeError("blob order")
    if side["N"] != n or side["fileLength"] != len(b) or side["versionWord"] != struct.unpack_from("<I", b)[0]:
        raise cdae.CdaeError("sidecar header")
    if len(quads(n)) * 4 != nv or len(side["vmap"]) != nv:
        raise cdae.CdaeError("vertex count")
    # independent extrema of the placeholder positions (float32), and the stored blob through vmap
    P32 = P.astype(np.float32)
    lo, hi = P32.min(0), P32.max(0)
    rd = lambda at: struct.unpack_from(">f", b, at + 1)[0]  # noqa: E731
    got_b = [rd(at) for at in o["shapeBounds"]]
    if got_b != [f32(x) for x in lo] + [f32(x) for x in hi] or [rd(at) for at in o["meshBounds"]] != got_b:
        raise cdae.CdaeError(f"placeholder bounds {got_b} != {lo} {hi}")
    stored = np.frombuffer(b, "<f4", 3 * nv, o["verts"]).reshape(nv, 3)
    if not np.array_equal(stored[side["vmap"]], P32):
        raise cdae.CdaeError("verts blob / vmap do not give the placeholder positions back")
    storedC = np.frombuffer(b, np.uint8, 4 * nv, o["colors"]).reshape(nv, 4)
    if not np.array_equal(storedC[side["vmap"]], placeholder_colors(n)):
        raise cdae.CdaeError("colors blob / vmap do not give the placeholder colours back")
    verify(b, side)
    # round trip: a random rim (positions in a block's range, some quads collapsed), patched, decoded, compared
    rng = np.random.default_rng(n)
    V = rng.uniform(-5000, 5000, (nv, 3))
    V[:, 2] = rng.uniform(-400, 3000, nv)
    for q in rng.choice(nv // 4, size=max(1, nv // 40), replace=False):
        V[4 * q:4 * q + 4] = V[4 * q]
    NN = rng.normal(size=(nv, 3))
    NN /= np.linalg.norm(NN, axis=1)[:, None]
    CC = rng.integers(0, 256, (nv, 4)).astype(np.uint8)
    pb = patch(b, side, V, NN, CC)
    d = verify(pb, side)
    m = cdae.mesh_arrays(d["meshes"][0])
    if not np.array_equal(m["verts"][side["vmap"]], V.astype(np.float32)):
        raise cdae.CdaeError("round trip: verts")
    if not np.array_equal(m["norms"][side["vmap"]], NN.astype(np.float32)):
        raise cdae.CdaeError("round trip: norms")
    mc = np.frombuffer(d["meshes"][0]["colors"][2], np.uint8).reshape(-1, 4)
    if not np.array_equal(mc[side["vmap"]], CC):
        raise cdae.CdaeError("round trip: colors")
    # nothing else moved: the patched file differs from the template only inside the patched fields
    allowed = np.zeros(len(b), bool)
    for at in scalars:
        allowed[at + 1:at + 5] = True
    for name, el in (("verts", 12), ("colors", 4), ("norms", 12)):
        allowed[o[name]:o[name] + el * nv] = True
    diff = np.frombuffer(pb, np.uint8) != np.frombuffer(b, np.uint8)
    if (diff & ~allowed).any():
        raise cdae.CdaeError("round trip changed bytes outside the patched fields")


def paths(n):
    return os.path.join(OUT_DIR, f"rim_{n}.cdae"), os.path.join(OUT_DIR, f"rim_{n}.json")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="check the committed templates only")
    ap.add_argument("--verify", nargs=2, metavar=("PATCHED", "N"), help="check a patched copy's bounds")
    a = ap.parse_args()
    if a.verify:
        n = int(a.verify[1])
        with open(paths(n)[1]) as f:
            side = json.load(f)
        with open(a.verify[0], "rb") as f:
            verify(f.read(), side)
        print(f"{a.verify[0]}: ok")
        return
    fixture = colour_fixture_text()
    if a.check:
        try:
            with open(COLOUR_FIXTURE, encoding="utf-8") as f:
                committed = f.read()
        except FileNotFoundError:
            committed = None
        if committed != fixture:
            raise SystemExit(f"{os.path.relpath(COLOUR_FIXTURE, HERE)} differs from the server tables (rewrite: "
                             "python3 tools/make_rim_template.py)")
    else:
        with open(COLOUR_FIXTURE, "w", encoding="utf-8") as f:
            f.write(fixture)
    print(f"{os.path.relpath(COLOUR_FIXTURE, HERE)}: ok")
    for n in SIZES:
        cp, jp = paths(n)
        if a.check:
            with open(cp, "rb") as f:
                b = f.read()
            with open(jp) as f:
                side = json.load(f)
            fresh, fresh_side = build(n)
            if fresh != b or fresh_side != side:
                raise SystemExit(f"rim_{n}: committed template differs from a fresh build")
        else:
            b, side = build(n)
        check(n, b, side)
        if not a.check:
            os.makedirs(OUT_DIR, exist_ok=True)
            with open(cp, "wb") as f:
                f.write(b)
            with open(jp, "w") as f:
                json.dump(side, f, separators=(",", ":"))
                f.write("\n")
        print(f"rim_{n}: {len(b)} bytes, {side['nv']} vertices, {side['nq']} quads, ok")


if __name__ == "__main__":
    main()
