"""BeamNG binary shape (.cdae, TSShape v31) reader and writer.

BeamNG compiles every Collada file it loads into a .cdae cache; a TSStatic also accepts a
.cdae shapeName directly (probe P5, docs/V1_2_DESIGN.md §12), which loads ~5x faster than
the DAE because there is no XML to parse. This module writes our far tiles in that format.

File layout (decoded from engine-written files, see tests/fixtures/):
  u32 version word   0x007C001F: exporter version 0x7C (124) << 16 | shape version 31
  u32 header size
  header             msgpack map {info: str, compression: false, bodysize: int, objectNames: [str]}
  body               a flat sequence of msgpack values (no enclosing array), uncompressed

Body, in order (Torque3D TSShape::write, BeamNG's msgpack variant):
  smallestVisibleSize, smallestVisibleDL, radius, tubeRadius, center [3], bounds [6]
  19 vectors (each = count, element size, bin): nodes, objects, subShapeFirstNode,
    subShapeFirstObject, subShapeNumNodes, subShapeNumObjects, defaultRotations,
    defaultTranslations, nodeRotations, nodeTranslations, nodeUniformScales, nodeAlignedScales,
    nodeArbitraryScaleFactors, nodeArbitraryScaleRots, groundTranslations, groundRotations,
    objectStates, triggers, details
  names: count, then each name as a str
  meshes: count, then per mesh: type, numFrames, numMatFrames, parentMesh, bounds [6],
    center [3], radius, 10 vectors (verts, tverts, tverts2, colors, norms, encodedNorms,
    primitives, indices, tangents), vertsPerFrame, flags
  sequences: count (0 here)
  materials: count, then per material: name, flags, reflectanceMap, bumpMap, detailMap,
    detailScale, reflectionAmount

msgpack details that the engine's own files show: floats are float32 (0xca) unless they are
integral, in which case they are packed as the smallest int; ints use the smallest encoding;
binary blobs are little-endian arrays.

Geometry conventions of the engine's Collada import (verified against golden pairs):
  - triangle winding is reversed (the engine stores clockwise-from-outside triangles);
  - texture v is flipped (v_cdae = 1 - v_dae);
  - one primitive per material, indexed triangle list (matIndex | 0x20000000);
  - tangents are xyz + w (handedness), 16 bytes per vertex.
"""
from runtimeprofiler import step as profile_step
import os
import struct

import numpy as np

import fast
import staging

SHAPE_VERSION = 31
EXPORTER_VERSION = 0x7C
VERSION_WORD = (EXPORTER_VERSION << 16) | SHAPE_VERSION        # 0x007C001F
INFO = ("\r\n\r\n\r\nWelcome! This is a binary file :D\r\nPlease read the docs at "
        "https://go.beamng.com/shapeMessagepackFileformat\r\n\r\n\r\n")

# Primitive matIndex bits (TSDrawPrimitive).
PRIM_TRIANGLES = 0x00000000
PRIM_INDEXED = 0x20000000
PRIM_NO_MATERIAL = 0x10000000
PRIM_MATERIAL_MASK = 0x0FFFFFFF
# TSMaterialList flags.
MAT_S_WRAP, MAT_T_WRAP = 0x1, 0x2

SHAPE_VECTORS = ("nodes", "objects", "subShapeFirstNode", "subShapeFirstObject", "subShapeNumNodes",
                 "subShapeNumObjects", "defaultRotations", "defaultTranslations", "nodeRotations",
                 "nodeTranslations", "nodeUniformScales", "nodeAlignedScales", "nodeArbitraryScaleFactors",
                 "nodeArbitraryScaleRots", "groundTranslations", "groundRotations", "objectStates",
                 "triggers", "details")
# Element sizes of the shape vectors (an empty vector still states its element size).
MESH_VECTORS = ("verts", "tverts", "tverts2", "colors", "norms", "encodedNorms", "primitives",
                "indices", "tangents")


class CdaeError(ValueError):
    pass


# --- msgpack (the subset the shape format uses) ---------------------------------------
def _pack_int(out, v):
    if 0 <= v <= 0x7F:
        out.append(v)
    elif -32 <= v < 0:
        out.append(v & 0xFF)
    elif 0 <= v <= 0xFF:
        out += b"\xcc" + struct.pack(">B", v)
    elif 0 <= v <= 0xFFFF:
        out += b"\xcd" + struct.pack(">H", v)
    elif 0 <= v <= 0xFFFFFFFF:
        out += b"\xce" + struct.pack(">I", v)
    elif v > 0:
        out += b"\xcf" + struct.pack(">Q", v)
    elif v >= -0x80:
        out += b"\xd0" + struct.pack(">b", v)
    elif v >= -0x8000:
        out += b"\xd1" + struct.pack(">h", v)
    elif v >= -0x80000000:
        out += b"\xd2" + struct.pack(">i", v)
    else:
        out += b"\xd3" + struct.pack(">q", v)


def _pack(out, v):
    if v is None:
        out.append(0xC0)
    elif v is True or v is False:
        out.append(0xC3 if v else 0xC2)
    elif isinstance(v, (int, np.integer)):
        _pack_int(out, int(v))
    elif isinstance(v, (float, np.floating)):
        f = float(np.float32(v))
        if f == int(f) and abs(f) < 2 ** 31:
            _pack_int(out, int(f))          # the engine packs integral floats as ints
        else:
            out += b"\xca" + struct.pack(">f", f)
    elif isinstance(v, str):
        b = v.encode("utf-8")
        n = len(b)
        if n < 32:
            out.append(0xA0 | n)
        elif n <= 0xFF:
            out += b"\xd9" + struct.pack(">B", n)
        elif n <= 0xFFFF:
            out += b"\xda" + struct.pack(">H", n)
        else:
            out += b"\xdb" + struct.pack(">I", n)
        out += b
    elif isinstance(v, (bytes, bytearray, memoryview)):
        n = len(v)
        if n <= 0xFF:
            out += b"\xc4" + struct.pack(">B", n)
        elif n <= 0xFFFF:
            out += b"\xc5" + struct.pack(">H", n)
        else:
            out += b"\xc6" + struct.pack(">I", n)
        out += v
    elif isinstance(v, (list, tuple)):
        n = len(v)
        if n < 16:
            out.append(0x90 | n)
        elif n <= 0xFFFF:
            out += b"\xdc" + struct.pack(">H", n)
        else:
            out += b"\xdd" + struct.pack(">I", n)
        for x in v:
            _pack(out, x)
    elif isinstance(v, dict):
        n = len(v)
        if n < 16:
            out.append(0x80 | n)
        else:
            out += b"\xde" + struct.pack(">H", n)
        for k, x in v.items():
            _pack(out, k)
            _pack(out, x)
    else:
        raise TypeError(f"cannot pack {type(v).__name__}")


def packb(*values):
    out = bytearray()
    for v in values:
        _pack(out, v)
    return bytes(out)


def _reader():
    fast.require(703, "shape reader")
    if getattr(fast._ef, "CDAE_READER_ABI", None) != 1:
        raise fast.NativeMissing(f"shape reader needs CDAE_READER_ABI 1: {fast.REBUILD}")
    return fast._ef


def unpack_one(b, i):
    """Decode one MessagePack value and return it with the next byte offset."""
    reader = _reader()
    try:
        return reader.cdae_read_one(bytes(b), i)
    except reader.CdaeReadError as exc:
        raise CdaeError(str(exc)) from None


# --- reader ---------------------------------------------------------------------------
class _Stream:
    def __init__(self, b, i):
        self.b, self.i = b, i

    def next(self):
        if self.i >= len(self.b):
            raise CdaeError("truncated body")
        v, self.i = unpack_one(self.b, self.i)
        return v

    def int(self):
        v = self.next()
        if isinstance(v, float) and v == int(v):
            v = int(v)
        if not isinstance(v, int) or isinstance(v, bool):
            raise CdaeError(f"expected int, got {v!r}")
        return v

    def float(self):
        v = self.next()
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            raise CdaeError(f"expected number, got {v!r}")
        return float(v)

    def floats(self, n):
        v = self.next()
        if not isinstance(v, list) or len(v) != n:
            raise CdaeError(f"expected {n} numbers, got {v!r}")
        return [float(x) for x in v]

    def vector(self):
        n, size, data = self.int(), self.int(), self.next()
        if not isinstance(data, bytes) or len(data) != n * size:
            raise CdaeError(f"bad vector ({n} x {size}, {type(data).__name__})")
        return n, size, data


def read_version(path):
    """The version word of a shape file (0x007C001F for the format written here)."""
    with open(path, "rb") as f:
        head = f.read(4)
    if len(head) < 4:
        raise CdaeError("file too short")
    return struct.unpack("<I", head)[0]


def read(path):
    """Decode a v31 shape into a dict of plain values (vectors as (count, elemSize, bytes))."""
    with open(path, "rb") as f:
        b = f.read()
    return decode(b)


def decode(b):
    reader = _reader()
    try:
        return reader.cdae_decode(bytes(b), SHAPE_VECTORS, MESH_VECTORS)
    except reader.CdaeReadError as exc:
        raise CdaeError(str(exc)) from None


def patch_verts(b, fn):
    """A shape file's bytes with every standard mesh's vertices replaced by fn(k, verts (n, 3) float32 copy) -> (n, 3)
    (the k-th mesh; None: as it was), in place: every other byte as it was (its bounds too), compressed again when it
    was (blockworker._skin_follow). b's own bytes when fn changes nothing."""
    reader = _reader()
    try:
        updated = reader.cdae_patch(bytes(b), fn, len(SHAPE_VECTORS), len(MESH_VECTORS))
    except reader.CdaeReadError as exc:
        raise CdaeError(str(exc)) from None
    return b if updated is None else updated


def mesh_arrays(m):
    """numpy views of a decoded standard mesh: verts (n,3), tverts (n,2), norms (n,3),
    tangents (n,4), indices (k,), primitives (p,3)."""
    def arr(name, dtype, cols):
        n, size, data = m[name]
        a = np.frombuffer(data, dtype=dtype)
        return a.reshape(n, cols) if cols else a
    return {"verts": arr("verts", "<f4", 3), "tverts": arr("tverts", "<f4", 2),
            "tverts2": arr("tverts2", "<f4", 2), "norms": arr("norms", "<f4", 3),
            "tangents": arr("tangents", "<f4", 4), "indices": arr("indices", "<u4", None),
            "primitives": arr("primitives", "<i4", 3)}


def drawn_triangles(meshes):
    """Standard deck meshes in writer order (CCW), with UVs and one material index per triangle, or None without geometry/UVs."""
    P, UV, T, M = [], [], [], []
    nv = 0
    for m in meshes:
        a = mesh_arrays(m)
        v = np.asarray(a["verts"], np.float64)
        tv = np.asarray(a["tverts"], np.float64)
        if len(tv) != len(v):
            return None
        idx = np.asarray(a["indices"], np.int64)
        for start, count, flags in np.asarray(a["primitives"]).reshape(-1, 3):
            tri = idx[start:start + count].reshape(-1, 3)[:, ::-1]      # (stored clockwise: cdae's convention)
            T.append(tri + nv)
            M.append(np.full(len(tri), int(flags) & PRIM_MATERIAL_MASK, np.int64))
        P.append(v)
        UV.append(np.column_stack((tv[:, 0], 1.0 - tv[:, 1])))
        nv += len(v)
    if not T:
        return None
    return np.vstack(P), np.vstack(UV), np.vstack(T), np.concatenate(M)


# --- writer ---------------------------------------------------------------------------
def face_normal_sum(positions, tris):
    """Vertex normals the way the engine derives them for a DAE without normals: the
    normalised sum of the unit normals of the adjacent faces (tris counter-clockwise = up)."""
    fast.require(74, "face_normal_sum")         # (the Rust loop: numpy's order of sums, bit for bit)
    P = np.ascontiguousarray(np.asarray(positions, np.float64).reshape(-1, 3))
    T = np.ascontiguousarray(np.asarray(tris, np.int64).reshape(-1, 3))
    return np.asarray(fast._ef.face_normal_sum(P, T))


def tangents(V, UV, N, I):
    """Per-vertex tangents (xyz, w) by Lengyel's method, as the engine computes them (matches
    engine output to 1e-7 for regular UVs). V, UV, N, I in the stored (engine) convention."""
    fast.require(1, "tangents")
    f64 = lambda a: np.ascontiguousarray(a, np.float64)        # noqa: E731
    return fast._ef.tangents(f64(V), f64(UV), f64(N), np.ascontiguousarray(I, np.int64))

# The engine submits each draw with 16-bit indices relative to a base vertex. Keep every
# standard mesh in a single addressable window, including all its material primitives.
VERTS_MAX = 65535


def mesh_parts(tris, nverts, limit=VERTS_MAX):
    """(original vertex indices, local triangles) for each consecutive run of whole triangles."""
    fast.require(572, "mesh_parts")
    return fast._ef.mesh_parts(np.ascontiguousarray(tris, np.int64).reshape(-1, 3), nverts, limit)


def _mesh_data(P, T, TM, nmat, normals, uvs, uvs2, tangent_uvs, colors, split_drawn=False):
    """Compute shading on the whole surface, then marshal its bounded meshes. T is sorted by TM."""
    fast.require(703, "mesh shading")
    if getattr(fast._ef, "CDAE_SHADE_ABI", None) != 1:
        raise fast.NativeMissing(f"mesh shading needs CDAE_SHADE_ABI 1: {fast.REBUILD}")

    def channel(a, width, dtype=np.float64):
        return None if a is None else np.ascontiguousarray(a, dtype).reshape(-1, width)

    try:
        V, NN, TV, UV2, TG, C, idx = fast._ef.cdae_shade(
            np.ascontiguousarray(P, np.float64), np.ascontiguousarray(T, np.int64), channel(normals, 3),
            channel(uvs, 2), channel(uvs2, 2), channel(tangent_uvs, 2), channel(colors, 4, np.uint8))
    except ValueError as exc:
        raise CdaeError(str(exc)) from None
    if len(V) <= VERTS_MAX:
        return [_mesh_body(V, NN, TV, UV2, TG, C, idx, TM, nmat)]
    bodies = []
    start = 0
    # The junction writer numbers each split draw in source-winding first-use order.
    # Restore draw winding after renumbering to keep its existing serialized output.
    partition_tris = idx[:, ::-1] if split_drawn else idx
    for vertices, local in mesh_parts(partition_tris, len(V), VERTS_MAX):
        if split_drawn:
            local = local[:, ::-1]
        stop = start + len(local)
        bodies.append(_mesh_body(V[vertices], NN[vertices], TV[vertices], None if UV2 is None else UV2[vertices],
                                 TG[vertices], None if C is None else C[vertices], local, TM[start:stop], nmat))
        start = stop
    return bodies


def _mesh_body(V, NN, TV, UV2, TG, colors, idx, TM, nmat):
    """(bytes, low, high, triangles, (offset in bytes, count) of a nonempty second UV vector or None)."""
    fast.require(703, "standard mesh encoding")
    if getattr(fast._ef, "CDAE_BODY_ABI", None) != 1:
        raise fast.NativeMissing(f"standard mesh encoding needs CDAE_BODY_ABI 1: {fast.REBUILD}")
    try:
        return fast._ef.cdae_mesh_body(V, NN, TV, TG, np.ascontiguousarray(idx, np.int64),
                                      np.ascontiguousarray(TM, np.int64), nmat, VERTS_MAX, UV2, colors)
    except ValueError as exc:
        raise CdaeError(str(exc)) from None


def _materials_kernel():
    fast.require(703, "mesh materials")
    if getattr(fast._ef, "CDAE_MATERIALS_ABI", None) != 1:
        raise fast.NativeMissing(f"mesh materials need CDAE_MATERIALS_ABI 1: {fast.REBUILD}")
    return fast._ef


def _sorted_tris(tris, tri_materials, nmat):
    T = np.asarray(tris, np.int64).reshape(-1, 3)
    if len(T) == 0:
        raise CdaeError("no triangles")
    if tri_materials is None:
        if nmat != 1:
            raise CdaeError("several materials need tri_materials")
        return T, np.zeros(len(T), np.int64)
    try:
        return _materials_kernel().cdae_group(np.ascontiguousarray(T),
                                               np.ascontiguousarray(tri_materials, np.int64).reshape(-1), nmat)
    except ValueError as exc:
        raise CdaeError(str(exc)) from None


# Colliders off the axis-aligned lattice (native unalign.rs, 2026-11-22): BeamNG's Windows collision build degenerates on
# a regular axis-aligned grid of triangles (an 8k-triangle grid 145-171 ms a reloadCollision, 32k 1.1-1.4 s; the same
# grid jittered +-5 cm or turned: 4 ms), and several of our colliders are such grids (terrain patches, station walk
# zones, town paving, 3dmr bridge slabs along N-S / E-W). Every vertex of a collision mesh moves horizontally by a hash
# of its own position (at most this much each axis, z unchanged): coincident vertices move together (closed meshes and
# seams in one frame stay exact), the surface at a point moves by at most this times its slope. 0: off. Measured on the
# Windows test PC (0.40.5, 2026-11-22, a wavy 8k / 32k grid): 141-168 / 1195-1221 ms -> 5 / 11-12 ms at 0.5 mm, the same
# at 2 mm and 1 cm; a deck-like axis-aligned strip (5 columns, 2 m rows) 195-207 / 911-924 ms -> 5-9 / 10-12 ms at 2 mm.
COLLIDER_UNALIGN_M = float(os.environ.get("BNE_COLLIDER_UNALIGN_M", "") or 0.001)
UNALIGN_NATIVE = 595


def unalign(positions):
    """positions (n, 3) of a collider moved off the lattice (COLLIDER_UNALIGN_M), float32; as given when off."""
    if not COLLIDER_UNALIGN_M:
        return positions
    fast.require(UNALIGN_NATIVE, "collider_unalign")
    return fast._ef.collider_unalign(np.ascontiguousarray(np.asarray(positions, np.float64).reshape(-1, 3)),
                                     COLLIDER_UNALIGN_M)


LOD_TOP_SIZE = 2.0          # px: the size of the one (or the last, coarsest) detail level, as the engine's own files


@profile_step('Native shape encoding')
def encode(positions, tris, normals=None, uvs=None, material="bngEarthDae", uvs2=None,
           tangent_uvs=None, object_name="tile", tri_materials=None, colors=None, collision_only=False, lods=None,
           collisions=None, close=False, open_tris=None, packed=None, parts=None, split_drawn=False, unaligned=None,
           *, uv2_spans=None, min_detail_px=LOD_TOP_SIZE):
    """Shape bytes for one static mesh, laid out exactly as the engine writes a compiled
    Collada file with the same geometry.

    positions (n,3), tris (m,3) vertex indices counter-clockwise seen from outside (the
    Collada / dae.py convention), normals (n,3) (None: computed like the engine does),
    uvs (n,2) and optional uvs2 (n,2) in Collada convention (v up), tangent_uvs (n,2) the
    parametrisation the tangents follow (default: uvs).
    Several materials: material a list of names and tri_materials (m,) each triangle's index in
    it; the triangles are grouped into one primitive per material (in list order). colors (n, 4)
    uint8 RGBA per vertex (materials with vertColor multiply their base colour by it).
    collision_only: the one detail is a collision detail ("Collision-1", negative size): never drawn, used by a
    TSStatic with collisionType "Collision Mesh" (a hidden "Visible Mesh" object got no collision at all). Its object
    is named "Colmesh" whatever object_name says: the engine only collides with collision-detail objects whose name
    starts with "Col" (stock shapes' Colmesh-1); named "buildings" it had no collision at all (in-game test boxes,
    2026-10-16: cars drove through every building since 2026-10-15).
    lods: coarser detail levels of the same object, the engine's own camera LOD (TSShapeInstance picks the finest
    detail whose size is at most the shape's projected size in pixels): a list of (size_px, dict of positions, tris
    and optional uvs / tri_materials / colors, same material list), sizes falling, the last one drawn down to
    min_detail_px (default LOD_TOP_SIZE). The main mesh is drawn from lods[0]'s size up: lods=[(300, lite)] draws the full mesh while the
    shape spans 300 px or more, the lite one below.
    collisions: the shape's collision as separate meshes beside the drawn one, [(positions, tris, tri_materials or
    None)] (the same material list): objects "Colmesh<k>" in a "Collision-1" detail (each a null mesh in the drawn
    detail), for a TSStatic with collisionType "Collision Mesh". Windows builds each collision mesh in time ~quadratic
    in its triangles (collision-engine-facts: 51.2k tris 3.8 s, as 16 meshes 0.09 s): a big piece's collision in small
    meshes. Not with collision_only or lods.
    close: every mesh (drawn, lods, collisions) closed into a solid first (shells.close: skirts and sunk bottoms
    under its open bottoms, caps on its other openings); "under": its bottoms only (a tunnel's tubes: their mouths are
    the way in); False: as given. open_tris (m,) bool: overlay triangles (the road mesh's markings) left as they are,
    not closed themselves. packed: the body compressed (PACKED when None; False: the plain file, farrestore's kept
    shapes). With packed=False, uv2_spans can be a list to receive (file offset, vertex count)
    for each nonempty second UV vector in file order, after reordering and splitting.
    parts: further drawn meshes beside this one, [dict of positions, tris and optional uvs / tri_materials / colors,
    the same material list], each its own object ("<object_name>2", "<object_name>3", ...) in the one drawn detail:
    a shape whose vertices are past the engine's 16-bit indices (VERTS_MAX: each mesh's own index buffer) as several
    meshes under it. All meshes split after closing and shading. split_drawn preserves the junction road
    writer's first-use vertex order in an oversized primary mesh.
    Neither option supports collision_only, lods or collisions.
    unaligned: the mesh moved off the axis-aligned lattice (unalign: a collider); None = for collision_only and every
    collisions mesh (a drawn mesh used as its own collider, "Visible Mesh Final", passes True)."""
    if uv2_spans is not None and packed is not False:
        raise CdaeError("UV offsets require packed=False")
    if collision_only:
        object_name = "Colmesh"
        lods = None
    parts = list(parts or ())
    if (parts or split_drawn) and (collision_only or lods or collisions):
        raise CdaeError("parts: not with collision_only, lods or collisions")
    materials = [material] if isinstance(material, str) else list(material)
    if tri_materials is not None and len(materials) > 1:
        # Keep only material instances used by at least one draw or collider.
        def channel(ids):
            return np.ascontiguousarray(ids, np.int64).reshape(-1)

        pruned = _materials_kernel().cdae_prune(materials, tri_materials, lods or [], collisions or [], parts, channel)
        if pruned is not None:
            materials, tri_materials, lods, collisions, parts = pruned
    nmat = len(materials)
    if close:                   # every mesh a closed solid (shells.py; the user, 2026-11-07)
        positions, tris, tri_materials, normals, uvs, uvs2, tangent_uvs, colors = _closed(
            positions, tris, tri_materials, normals, uvs, uvs2, tangent_uvs, colors, close, open_tris)
        lods = [(size, _closed_lod(d, close)) for size, d in lods] if lods else lods
        collisions = [_closed(Pc, Tc, TMc, None, None, None, None, None, close)[:3]
                      for Pc, Tc, TMc in collisions] if collisions else collisions
        parts = [_closed_lod(d, close) for d in parts]
    if unaligned or (unaligned is None and collision_only):
        positions = unalign(positions)
    if collisions and unaligned is not False:
        collisions = [(unalign(Pc), Tc, TMc) for Pc, Tc, TMc in collisions]
    P = np.asarray(positions, np.float64).reshape(-1, 3)
    T, TM = _sorted_tris(tris, tri_materials, nmat)
    levels = [_mesh_data(P, T, TM, nmat, normals, uvs, uvs2, tangent_uvs, colors, split_drawn)]

    def detail(d):
        P = np.asarray(d["positions"], np.float64).reshape(-1, 3)
        T, TM = _sorted_tris(d["tris"], d.get("tri_materials"), nmat)
        return _mesh_data(P, T, TM, nmat, d.get("normals"), d.get("uvs"),
                          d.get("uvs2"), d.get("tangent_uvs"), d.get("colors"))

    for d in parts:
        levels[0].extend(detail(d))
    levels.extend(detail(d) for _, d in (lods or []))
    cols = []
    if collisions and (collision_only or lods):
        raise CdaeError("collisions: not with collision_only or lods")
    for Pc, Tc, TMc in (collisions or []):
        cols.extend(detail(dict(positions=Pc, tris=Tc, tri_materials=TMc)))

    fast.require(703, "shape encoding")
    if getattr(fast._ef, "CDAE_SHAPE_ABI", None) != 1:
        raise fast.NativeMissing(f"shape encoding needs CDAE_SHAPE_ABI 1: {fast.REBUILD}")
    sizes = [float(size) for size, _ in (lods or [])] + [float(min_detail_px)]
    try:
        data, spans = fast._ef.cdae_shape(levels, cols, sizes, object_name, bool(collision_only), materials,
                                          VERSION_WORD, INFO, PACKED if packed is None else bool(packed))
    except ValueError as exc:
        raise CdaeError(str(exc)) from None
    if uv2_spans is not None:
        uv2_spans.extend(spans)
    return data


# Shapes written with their body as one zstd frame (earthfast cdaez.rs: the game reads them as its own compressed
# vehicle shapes): a far tile's ~62 %, a road / building tile's ~25 % of the plain file; the session's shapes were
# ~1.5 GB of a warm 8 min drive at 150 mph (Discord 2026-11-04, "hard on the drive"). BNGE_CDAE_PLAIN=1: plain (A/B)
PACKED = os.environ.get("BNGE_CDAE_PLAIN") != "1"
PACK_NATIVE = 145


def pack(data):
    """A shape file's bytes as written (compressed with PACKED; one compressed already as it is)."""
    if not PACKED:
        return data
    fast.require(PACK_NATIVE, "compressed shapes (cdae_pack)")
    return fast._ef.cdae_pack(bytes(data))


def is_packed(data):
    """Is this shape file's body compressed? (False for anything that is not a shape file.)"""
    try:
        h, _ = unpack_one(data, 8)
    except Exception:
        return False
    return isinstance(h, dict) and bool(h.get("compression"))


def plain(data):
    """A shape file's bytes with a plain body (one compressed or not; anything else as it is)."""
    if not is_packed(data):
        return data
    fast.require(PACK_NATIVE, "compressed shapes (cdae_unpack)")
    return fast._ef.cdae_unpack(bytes(data))


def _closed(P, T, TM, normals, uvs, uvs2, tangent_uvs, colors, how, open_tris=None):
    import shells
    n0 = len(np.asarray(P).reshape(-1, 3))
    P2, T2, TM2, pv = shells.close(P, T, TM, (uvs, uvs2, tangent_uvs, colors), mouths=how != "under",
                                   open_tris=open_tris)
    uvs, uvs2, tangent_uvs, colors = pv
    if normals is not None and len(P2) > n0:    # the given normals kept, the new vertices' their faces'
        N = face_normal_sum(P2, T2)
        normals = np.vstack([np.asarray(normals, np.float64).reshape(-1, 3), N[n0:]])
    return P2, T2, TM2, normals, uvs, uvs2, tangent_uvs, colors


def _closed_lod(d, how):
    P, T, TM, _n, uv, _u2, _t, col = _closed(d["positions"], d["tris"], d.get("tri_materials"), None, d.get("uvs"),
                                             None, None, d.get("colors"), how)
    d = dict(d, positions=P, tris=T)
    if TM is not None:
        d["tri_materials"] = TM
    if uv is not None:
        d["uvs"] = uv
    if col is not None:
        d["colors"] = col
    return d


def write(path, positions, tris, close=True, open_tris=None, **kw):
    """Return encoded bytes for path=None, otherwise write atomically and return the size. Close each mesh into a solid
    (close: encode's; the user, 2026-11-07: every piece Earth builds a closed 3D object)."""
    import shells
    data = encode(positions, tris, close=close if shells.ON else False, open_tris=open_tris, **kw)
    if path is None:     # private road output, published after comparing the final bytes
        return data
    tmp = staging.tmp_for(path)
    with open(tmp, "wb") as f:
        f.write(data)
    staging.replace(tmp, path)
    return len(data)


def engine_version(user_dir, limit=20):
    """Version word of the .cdae files the engine itself wrote under <user_dir>/temp/temp
    (its Collada cache), or None if there are none. A different word than VERSION_WORD means
    the game's shape format moved on, and the DAE path is the safe choice."""
    root = os.path.join(user_dir, "temp", "temp")
    seen = {}
    for dirpath, _, files in os.walk(root):
        for f in files:
            if f.endswith(".cdae"):
                try:
                    v = read_version(os.path.join(dirpath, f))
                except (OSError, CdaeError):
                    continue
                seen[v] = seen.get(v, 0) + 1
                if sum(seen.values()) >= limit:
                    return max(seen, key=seen.get)
    return max(seen, key=seen.get) if seen else None
