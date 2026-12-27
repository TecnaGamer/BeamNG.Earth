"""Build Polish Forest models from the untouched Commons originals."""
import hashlib
import io
from itertools import groupby
import json
import struct
from pathlib import Path

import npyfirst  # noqa: F401
import numpy as np
from PIL import Image, ImageDraw
import resvg_py

from build_rail_crossing_props import Mesh, write_dae

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "tools/sign_art/pl"
VFS = "levels/beamng_earth/art/shapes/beamngEarth/pl_signs"
OUT = ROOT / "mod/beamng_earth" / VFS
METAL = "bne_cable_steel"
TOP = 2.75
PIXELS = 512
PLATE_REVISION = 3

# Reference faces in millimetres. See docs/POLISH_ROAD_SIGNS.md for the drawings,
# default size groups and the distinction between nominal and visible width.
# Zero means that the lettering, symbol or lane layout determines that dimension.
_PANELS = {
    (900, 1300): "B-39",
    (900, 900): "B-40 B-43-5 B-43-10 B-43-20 B-43-30 B-43-40 B-44-5 B-44-10 B-44-20 B-44-30 B-44-40 D-54 D-55",
    (900, 1200): "C-17-2 D-48 D-48a",
    (400, 400): "C-13 C-13a C-16 C-16a C-13-16 C-13-16a C-13-16b C-13a-16a C-13a-16aa C-13a-16ab",
    # D-1 and D-2 have a 600 mm side and 30 mm radii, measured on the diagonal.
    (823.6753, 823.6753): "D-1 D-2",
    (600, 600): "D-3 D-4a D-4b D-4c D-5 D-6 D-6a D-6b D-18 D-21 D-21a D-35 D-35a D-36 D-36a "
                "F-7 F-20 W-1 W-2 W-3 W-4 W-5 T-6a T-6b T-6c T-6d T-7",
    (600, 750): "D-15 D-16 D-17 D-18a D-18b D-22 D-23 D-23a D-23b D-23c D-24 D-25 D-26 D-26a D-26b "
                "D-26c D-26d D-27 D-28 D-29 D-30 D-31 D-32 D-33 D-34 D-37 D-38 D-50 D-51 D-51aa D-51ab "
                "D-51b F-12a T-13 T-14 T-14a T-14b T-14c T-14d T-16 T-16a",
    (900, 1125): "D-7 D-8 D-11 D-12 D-13 D-14 D-44 D-45",
    (1200, 1500): "D-9 D-10",
    (900, 750): "D-13a D-13b",
    (620, 300): "D-19 D-20",
    (620, 400): "D-19a D-20a",
    (600, 900): "D-34a T-12 T-15",
    (600, 0): "D-34b T-22 T-29",
    (3160, 2870): "D-39a",
    (900, 600): "D-40 D-41",
    (1200, 700): "D-42 D-43",
    (900, 420): "D-46 D-47 D-52 D-53",
    (1200, 1800): "D-49",
    (1000, 760): "F-1 F-2 F-2a",
    (0, 1400): "F-3 F-3a",
    (0, 960): "F-3b",
    (0, 520): "F-3c",
    (0, 500): "F-4 F-9",
    (1000, 1200): "F-5",
    (1200, 900): "F-6 F-6a",
    (1400, 1700): "F-8",
    (1785, 720): "F-10",
    (1000, 720): "F-11d",
    (850, 400): "F-13a",
    (750, 1500): "F-14a F-14b F-14c F-14d F-14e F-14f",
    (1260, 720): "F-15a",
    (1460, 720): "F-16 F-18 F-19",
    (1430, 720): "F-17",
    (1550, 1960): "F-21",
    (1400, 1960): "F-22",
    (0, 1960): "F-22a",
    (1450, 720): "F-23",
    (1450, 1950): "F-24",
    (300, 1000): "G-1a G-1b G-1c G-1d G-1e G-1f",
    (440, 600): "G-2",
    (1332, 0): "G-3 G-4",  # Projection of a 1400 × 150 mm crossbuck arm.
    (0, 250): "T-1 T-1a T-1b T-2 T-3 T-3a T-4 T-9 T-20 T-21",
    (900, 500): "T-5 T-17",
    (600, 1000): "T-8",
    (600, 456): "T-10 T-31a T-31b T-31c T-31d T-31e",
    (850, 300): "T-11",
    (400, 870): "T-18 T-18a",
    (400, 600): "T-18b T-18c",
    (1050, 600): "T-19",
    # T-23/24 use a grid of 0.8 times the parent disc's grid. T-25 and
    # T-26 use the full grid of an 800 mm reference sign.
    (640, 0): "T-23a T-23b T-23c T-23d T-23e T-23f T-23g T-23h T-23i T-23j T-24",
    (320, 800): "T-25b T-25c",
    (800, 320): "T-26",
    (450, 450): "T-27",
    (900, 350): "T-28 T-28a",
    (600, 300): "T-30a T-30b T-30c T-30d T-30e T-30f T-30g T-30h T-30i",
    (0, 350): "T-32 T-33",
    (400, 300): "T-34",
    (0, 60): "U-1f",
    (900, 300): "W-6",
    (300, 900): "W-7",
}
PANEL_MM = {code: dims for dims, codes in _PANELS.items() for code in codes.split()}


def plate_mm(code, aspect):
    """Bounds of the physical face, excluding transparent SVG margins."""
    if code.startswith("A-"):
        # Nominal 900 mm side, with the three corners rounded off.
        return 821.1, 725.42
    if code not in PANEL_MM and code.startswith(("B-", "C-")):
        return 800, 800
    width, height = PANEL_MM[code]
    return width or height * aspect, height or width / aspect


def outline_of(mask):
    """Convex hull of occupied pixel centres, plus a flag for shapes needing exact spans."""
    ys = np.flatnonzero(mask.any(axis=1))
    if not len(ys):
        raise ValueError("Empty sign")
    left = mask[ys].argmax(axis=1)
    right = mask.shape[1] - 1 - mask[ys, ::-1].argmax(axis=1)
    pts = sorted(set(zip(left.tolist(), ys.tolist())) | set(zip(right.tolist(), ys.tolist())))
    def chain(points):
        result = []
        for x, y in points:
            while len(result) >= 2:
                ax, ay = result[-2]
                bx, by = result[-1]
                if (bx - ax) * (y - ay) > (by - ay) * (x - ax):
                    break
                result.pop()
            result.append((x, y))
        return result
    hull = chain(pts)[:-1] + chain(reversed(pts))[:-1]
    if len(hull) < 3:
        raise ValueError("Degenerate sign")
    filled = Image.new("1", (mask.shape[1], mask.shape[0]))
    ImageDraw.Draw(filled).polygon(hull, fill=1)
    missing = np.asarray(filled) & ~mask.astype(bool)
    return np.asarray(hull, dtype=float) + 0.5, missing.sum() > 0.006 * mask.sum()


def write_face_dds(path, image):
    """Write a full mip chain using BC1 for opaque faces and BC3 for alpha."""
    fmt = "DXT1" if image.getchannel("A").getextrema()[0] == 255 else "DXT5"
    levels = []
    while True:
        buf = io.BytesIO()
        image.save(buf, format="DDS", pixel_format=fmt)
        data = buf.getvalue()
        if not levels:
            header = bytearray(data[:128])
        levels.append(data[128:])
        if image.size == (1, 1):
            break
        image = image.resize(tuple(max(1, n // 2) for n in image.size), Image.Resampling.BOX)
    struct.pack_into("<I", header, 8, struct.unpack_from("<I", header, 8)[0] | 0x20000)  # DDSD_MIPMAPCOUNT
    struct.pack_into("<I", header, 20, len(levels[0]))
    struct.pack_into("<I", header, 28, len(levels))
    struct.pack_into("<I", header, 108, 0x401008)  # TEXTURE | COMPLEX | MIPMAP
    path.write_bytes(header + b"".join(levels))


def _distant_faces(positions, triangles):
    """Keep the original front vertices and UVs, including the extrema of each plate."""
    first = triangles[0][0]
    if all(t[0] == first for t in triangles):
        # A convex fan. Sample the rim in sixteen directions in its original winding.
        rim = [first, triangles[0][1], *(t[2] for t in triangles)]
        x, z = positions[rim, 0], positions[rim, 2]
        keep = set()
        for dx, dz in ((1, 0), (2, 1), (1, 1), (1, 2)):
            for _ in range(4):
                keep.add(int(np.argmax(dx*x + dz*z)))
                dx, dz = -dz, dx
        yield [rim[i] for i in sorted(keep)]
        return

    # Each nonconvex face consists of horizontal strips. Join short runs into
    # trapezoids, always splitting where separated arms meet or divide.
    quads = [(a, b, c, d) for (a, b, c), (_, _, d) in zip(triangles[::2], triangles[1::2])]
    def levels(q):
        return positions[q[0], 2], positions[q[2], 2]
    left = min(positions[q[0], 0] for q in quads)
    right = max(positions[q[1], 0] for q in quads)
    start = end = []
    for (low, high), row in groupby(sorted(quads, key=levels), key=levels):
        spans = sorted(row, key=lambda q: positions[q[0], 0])
        edges = [(positions[a, 0] == left, positions[b, 0] == right) for a, b, _, _ in spans]
        if not start or low != last or high - base > .025 or edges != previous:
            for bottom, top in zip(start, end):
                yield [*bottom[:2], *top[2:]]
            start, base = spans, low
        end, last, previous = spans, high, edges
    for bottom, top in zip(start, end):
        yield [*bottom[:2], *top[2:]]


def write_model(path, name, mesh, col):
    """The far Forest detail shares materials with the close mesh and leaves collision alone."""
    far = Mesh(4)
    posts = np.asarray(col.p)
    left, right = posts[:, 0].min() + .032, posts[:, 0].max() - .032
    for x in ((0.,) if right - left < .001 else (left, right)):
        far.cylinder(METAL, x, 0, posts[:, 2].min(), posts[:, 2].max(), .032, caps=False)
    positions = np.asarray(mesh.p)
    for group, triangles in mesh.tri.items():
        if group == METAL:
            continue
        for indices in _distant_faces(positions, triangles):
            far.face(group, positions[indices], [mesh.uv[i] for i in indices])
            far.face(METAL, [(positions[i, 0], -.032, positions[i, 2]) for i in reversed(indices)])
    write_dae(path, name, [(32, mesh), (2, far)], col, position_digits=7)


def make_model(code, source, art=ART, out=OUT, *, assembly=None, plate_lift=0., mesh_only=False):
    path = art / (code + ".svg")
    if hashlib.sha256(path.read_bytes()).hexdigest() != source["sha256"]:
        raise ValueError(f"Source checksum changed: {path}")
    # resvg-py defaults to zero DPI, invalidating SVGs sized in mm (e.g. D-51).
    # Set just one dimension so the full viewport keeps its aspect ratio.
    face = Image.open(io.BytesIO(resvg_py.svg_to_bytes(svg_path=str(path), dpi=96, width=PIXELS))).convert("RGBA")
    if face.height > PIXELS:
        face = Image.open(io.BytesIO(resvg_py.svg_to_bytes(svg_path=str(path), dpi=96, height=PIXELS))).convert("RGBA")
    canvas = Image.new("RGBA", (PIXELS, PIXELS))
    left, top = (PIXELS - face.width) // 2, (PIXELS - face.height) // 2
    canvas.paste(face, (left, top))
    group = "pl_" + code.lower().replace("-", "_").replace(".", "_")
    # Downsample the whole viewport. Keep the original mesh and UV coordinate grid.
    if assembly is None and not mesh_only:
        write_face_dds(out / (group + "_face_256.dds"), canvas.resize((256, 256), Image.Resampling.BOX))

    mask = np.uint8(np.asarray(face.getchannel("A")) > 127)
    ring, rectangular_strips = outline_of(mask)
    # Exact strips end at pixel edges, the convex hull uses pixel centres.
    dx, dy = np.ptp(ring, axis=0) + int(rectangular_strips)
    width, height = plate_mm(code, dx / dy)
    sx, sy = width / (1000 * dx), height / (1000 * dy)
    xmid = (ring[:, 0].min() + ring[:, 0].max()) / 2
    ztop = ring[:, 1].min() - (0.5 if rectangular_strips else 0.)
    # Keep the same clearance for a single C-12 and the lower panel of the pair.
    top_m = max(TOP + plate_lift, 2. + height / 1000)
    if code.startswith("G-1"):
        top_m = 1.5
    elif code == "U-1f":
        top_m = 1.
    def xyz(x, y, depth):
        return ((x - xmid) * sx, depth, top_m - (y - ztop) * sy)

    front, back = -0.046, -0.032
    mesh = assembly if assembly is not None else Mesh(12)
    if assembly is None:
        col = Mesh(6)
        supports = (-width / 4000, width / 4000) if width >= 1400 else (0.,)
        for part in (mesh, col):
            for x in supports:
                part.cylinder(METAL, x, 0, -0.12, top_m - min(0.14, height / 2000), 0.032)
    if rectangular_strips:
        # Nonconvex arrows and multipart silhouettes: merge equal horizontal spans.
        # This preserves holes instead of filling the sign's convex hull.
        spans = {}
        for y in range(mask.shape[0] + 1):
            row = mask[y] if y < mask.shape[0] else np.zeros(mask.shape[1], dtype=np.uint8)
            ends = np.flatnonzero(np.diff(np.pad(row, 1)))
            current = set(zip(ends[::2], ends[1::2]))
            for (x0, x1), y0 in list(spans.items()):
                if (x0, x1) in current:
                    continue
                corners = [(x0, y), (x1, y), (x1, y0), (x0, y0)]
                mesh.face(group, [xyz(x, yy, front) for x, yy in corners],
                          [((left + x) / PIXELS, 1 - (top + yy) / PIXELS) for x, yy in corners])
                mesh.face(METAL, [xyz(x, yy, back) for x, yy in reversed(corners)])
                for a, b in zip(corners, corners[1:] + corners[:1]):
                    mesh.face(METAL, [xyz(*b, front), xyz(*a, front), xyz(*a, back), xyz(*b, back)])
                del spans[x0, x1]
            for span in sorted(current):
                spans.setdefault(span, y)
        if assembly is not None:
            return group
        write_model(out / (group + "_plate.dae"), group, mesh, col)
        return group
    # Positive signed area in image coordinates gives the rear face's outward normal (+Y).
    centre = ring.mean(axis=0)
    for a, b in zip(ring, np.roll(ring, -1, axis=0)):
        mesh.face(METAL, [xyz(*centre, back), xyz(*a, back), xyz(*b, back)])
        mesh.face(METAL, [xyz(*b, back), xyz(*a, back), xyz(*a, front), xyz(*b, front)])
    # Share the rim with the metal plate. Forest can draw the diffuse layer opaque.
    outline = ring[::-1]
    mesh.face(group, [xyz(x, y, front) for x, y in outline],
              [((left + x) / PIXELS, 1 - (top + y) / PIXELS) for x, y in outline])
    if assembly is not None:
        return group
    write_model(out / (group + "_plate.dae"), group, mesh, col)
    return group


def material(group, vfs=VFS):
    return {"name": group, "mapTo": group, "class": "Material", "version": 1.5,
            "alphaTest": True, "alphaRef": 1,
            "Stages": [{"baseColorMap": f"/{vfs}/{group}_face_256.dds",
                        "baseColorFactor": [1, 1, 1, 1], "roughnessFactor": 0.6,
                        "metallicFactor": 0, "retroreflectivity": 0.35}, {}, {}, {}]}


def main(*, mesh_only=False):
    OUT.mkdir(parents=True, exist_ok=True)
    materials = {}
    sources = json.loads((ART / "sources.json").read_text(encoding="utf8"))
    for code, source in sources.items():
        folder = Path("cc-by-sa-2.5") if code == "C-9" else Path()
        (OUT / folder).mkdir(exist_ok=True)
        group = make_model(code, source, out=OUT / folder, mesh_only=mesh_only)
        materials[group] = material(group, (Path(VFS) / folder).as_posix())
    if not mesh_only:
        (OUT / "pl_signs.materials.json").write_text(json.dumps(materials, indent=2) + "\n", encoding="utf8")
    build_roundabout_post(sources)


def build_roundabout_post(sources):
    mesh, collision = Mesh(12), Mesh(6)
    for part in (mesh, collision):
        part.cylinder(METAL, 0, 0, -0.12, TOP + 0.85 - 0.14, 0.032)
    for code, lift in (("C-12", 0.), ("A-7", 0.85)):
        make_model(code, sources[code], assembly=mesh, plate_lift=lift)
    name = "pl_a_7_c_12"
    write_model(OUT / (name + "_plate.dae"), name, mesh, collision)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mesh-only", action="store_true", help="Update the DAE geometry and reuse existing DDS files")
    main(mesh_only=parser.parse_args().mesh_only)
