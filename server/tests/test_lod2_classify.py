"""tools/lod2_classify.py: a roof's shape from its faces, as the AdV roofType code the German states give; and the
builder's readers for models without a roofType (Estonia's untyped faces, northing-first coordinates)."""
import importlib.util
import math
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
spec = importlib.util.spec_from_file_location("lod2_classify", ROOT / "tools" / "lod2_classify.py")
C = importlib.util.module_from_spec(spec)
spec.loader.exec_module(C)


def gabled(w=10.0, d=8.0, h=3.0):
    r = d / 2
    return [[(0, 0, 0), (w, 0, 0), (w, r, h), (0, r, h)], [(0, r, h), (w, r, h), (w, d, 0), (0, d, 0)]]


def hipped(w=12.0, d=8.0, h=3.0):
    r = d / 2
    return [[(0, 0, 0), (w, 0, 0), (w - r, r, h), (r, r, h)], [(w, d, 0), (0, d, 0), (r, r, h), (w - r, r, h)],
            [(w, 0, 0), (w, d, 0), (w - r, r, h)], [(0, d, 0), (0, 0, 0), (r, r, h)]]


def pyramid(w=10.0, h=4.0):
    a = (w / 2, w / 2, h)
    return [[(0, 0, 0), (w, 0, 0), a], [(w, 0, 0), (w, w, 0), a], [(w, w, 0), (0, w, 0), a], [(0, w, 0), (0, 0, 0), a]]


def half_hipped(w=10.0, inset=1.5):
    k = 0.75                    # rise per metre of the main planes: eave 0 at y 0 / 8, ridge 3 at y 4
    y2, y3 = 2 / k, 8 - 2 / k   # where the gables stop (z 2) and the small hips start
    return [[(0, 0, 0), (w, 0, 0), (w, y2, 2), (w - inset, 4, 3), (inset, 4, 3), (0, y2, 2)],
            [(w, 8, 0), (0, 8, 0), (0, y3, 2), (inset, 4, 3), (w - inset, 4, 3), (w, y3, 2)],
            [(w, y2, 2), (w, y3, 2), (w - inset, 4, 3)], [(0, y3, 2), (0, y2, 2), (inset, 4, 3)]]


def gambrel(w=10.0):
    return [[(0, 0, 0), (w, 0, 0), (w, 1, 2.5), (0, 1, 2.5)], [(0, 1, 2.5), (w, 1, 2.5), (w, 4, 4), (0, 4, 4)],
            [(0, 4, 4), (w, 4, 4), (w, 7, 2.5), (0, 7, 2.5)], [(0, 7, 2.5), (w, 7, 2.5), (w, 8, 0), (0, 8, 0)]]


def barrel(w=20.0, r=6.0, n=10):
    pts = [(r - r * math.cos(math.pi * i / n), r * math.sin(math.pi * i / n)) for i in range(n + 1)]
    return [[(0, y0, z0), (w, y0, z0), (w, y1, z1), (0, y1, z1)] for (y0, z0), (y1, z1) in zip(pts, pts[1:])]


def triangulated(rings, clockwise=False):
    out = []
    for r in rings:
        for i in range(1, len(r) - 1):
            t = [r[0], r[i], r[i + 1]]
            out.append(t[::-1] if clockwise else t)
    return out


def box_faces(w=10.0, d=8.0, wall=6.0):
    """A gabled house as untyped faces (Estonia's lod2MultiSurface): ground, four walls, the roof."""
    g = [(0, 0, 0), (0, d, 0), (w, d, 0), (w, 0, 0)]
    walls = [[(0, 0, 0), (w, 0, 0), (w, 0, wall), (0, 0, wall)], [(w, d, 0), (0, d, 0), (0, d, wall), (w, d, wall)],
             [(w, 0, 0), (w, d, 0), (w, d, wall + 3), (w, d / 2, wall + 3), (w, 0, wall)],
             [(0, d, 0), (0, 0, 0), (0, 0, wall), (0, d / 2, wall + 3), (0, d, wall)]]
    roof = [[(x, y, z + wall) for x, y, z in r] for r in gabled(w, d)]
    return [g] + walls + roof


class ClassifyTest(unittest.TestCase):
    def test_the_basic_shapes(self):
        self.assertEqual(C.classify([[(0, 0, 5), (10, 0, 5), (10, 8, 5), (0, 8, 5)]]), C.FLAT)
        self.assertEqual(C.classify([[(0, 0, 0), (10, 0, 0), (10, 8, 1.5), (0, 8, 1.5)]]), C.SKILLION)
        self.assertEqual(C.classify(gabled()), C.GABLED)
        self.assertEqual(C.classify(hipped()), C.HIPPED)
        self.assertEqual(C.classify(pyramid()), C.PYRAMIDAL)
        self.assertEqual(C.classify(half_hipped()), C.HALF_HIPPED)
        self.assertEqual(C.classify(gambrel()), C.MANSARD)
        self.assertEqual(C.classify(barrel()), C.ROUND)

    def test_triangulated_and_written_clockwise(self):
        """swissBUILDINGS3D's roofs come as triangles, written clockwise (facing down)."""
        self.assertEqual(C.classify(triangulated(gabled(), clockwise=True)), C.GABLED)
        self.assertEqual(C.classify(triangulated(hipped(), clockwise=True)), C.HIPPED)

    def test_a_slab_with_soffits_and_edges_reads_as_its_top(self):
        top = triangulated(gabled())
        soffit = [[(x, y, z - 0.25) for x, y, z in t[::-1]] for t in top]      # (facing down)
        edge = [[(0, 0, 0), (0, 0, -0.25), (10, 0, -0.25), (10, 0, 0)]]     # (upright)
        self.assertEqual(C.classify(top + soffit + edge), C.GABLED)

    def test_orientation_and_place_do_not_matter(self):
        a = math.radians(33)
        rot = [[(x * math.cos(a) - y * math.sin(a) + 2.6e6, x * math.sin(a) + y * math.cos(a) + 1.2e6, z + 500)
                for x, y, z in r] for r in hipped()]
        self.assertEqual(C.classify(rot), C.HIPPED)

    def test_a_dormer_leaves_a_gabled_roof_gabled(self):
        dormer = [[(4, 1.5, 1.6), (6, 1.5, 1.6), (6, 2.5, 1.9), (4, 2.5, 1.9)]]
        self.assertEqual(C.classify(gabled() + dormer), C.GABLED)

    def test_the_rise_is_the_shapes_not_the_span_of_all_faces(self):
        """A gabled block (3 m rise, eaves at 12 m) over a low flat-roofed wing (4 m): the roof is 3 m, not 11."""
        block = [[(x, y, z + 12) for x, y, z in r] for r in gabled()]
        wing = [[(10, 0, 4), (16, 0, 4), (16, 2, 4), (10, 2, 4)]]
        code, rise = C.classify_rise(block + wing)
        self.assertEqual(code, C.GABLED)
        self.assertAlmostEqual(rise, 3.0, 2)
        self.assertEqual(C.classify_rise([[(0, 0, 5), (10, 0, 5), (10, 8, 5), (0, 8, 5)]]), (C.FLAT, 0.0))

    def test_nothing_usable(self):
        self.assertIsNone(C.classify([]))
        self.assertIsNone(C.classify([[(0, 0, 0), (1, 0, 0), (1, 0, 3)]]))           # (upright only)

    def test_every_code_is_one_the_runtime_knows(self):
        sys.path.insert(0, str(ROOT / "server"))
        import lod2roofs
        for code in (C.FLAT, C.SKILLION, C.GABLED, C.HIPPED, C.HALF_HIPPED, C.MANSARD, C.PYRAMIDAL, C.DOME, C.ROUND):
            self.assertIn(code, lod2roofs.SHAPES)
        self.assertNotIn(C.MIXED, lod2roofs.SHAPES)         # (mixed: the height only)


class UntypedTest(unittest.TestCase):
    def test_untyped_faces_sorted_into_ground_walls_and_roof(self):
        ground, walls, roofs = C.split_untyped(box_faces())
        self.assertEqual((len(ground), len(walls), len(roofs)), (1, 4, 2))
        self.assertEqual(C.classify(roofs), C.GABLED)


HAS_LXML = importlib.util.find_spec("lxml") is not None
HAS_PYPROJ = importlib.util.find_spec("pyproj") is not None


class SphericalTM:
    """A transverse Mercator grid on a sphere (Snyder, Map Projections - A Working Manual, USGS PP 1395, 1987, eqs.
    8-1, 8-3 and their inverse 8-6, 8-7), central meridian lon0, UTM's scale and false easting: the builder's grid in
    the tests without pyproj (CI, the server's venv). Its grid convergence is exactly atan(tan(lon - lon0) sin(lat))."""
    R, K0, FE = 6371000.0, 0.9996, 500000.0

    def __init__(self, lon0):
        self.lon0 = lon0

    def forward(self, lon, lat):
        """(x, y) of lon, lat."""
        phi, dl = math.radians(lat), math.radians(lon - self.lon0)
        b = math.cos(phi) * math.sin(dl)
        return (0.5 * self.R * self.K0 * math.log((1 + b) / (1 - b)) + self.FE,
                self.R * self.K0 * math.atan2(math.tan(phi), math.cos(dl)))

    def transform(self, x, y):
        """(lon, lat) of grid x, y (the builder's to_wgs84)."""
        xs = (np.asarray(x, np.float64) - self.FE) / (self.R * self.K0)
        d = np.asarray(y, np.float64) / (self.R * self.K0)
        return (self.lon0 + np.degrees(np.arctan2(np.sinh(xs), np.cos(d))),
                np.degrees(np.arcsin(np.sin(d) / np.cosh(xs))))


ZONE32 = SphericalTM(9.0)       # (EPSG:25832's central meridian)


def gamma(lat, lon, lon0=9.0):
    """The transverse Mercator grid convergence in degrees (Snyder 1987, ch. 8)."""
    return math.degrees(math.atan(math.tan(math.radians(lon - lon0)) * math.sin(math.radians(lat))))


class BuilderTest(unittest.TestCase):
    """The builder's own functions; only reading a model needs lxml and only a real grid pyproj (each test that does
    says so). The regressions of the reviews of PR #1577 run without either, in CI (2026-12-02)."""

    @classmethod
    def setUpClass(cls):
        s = importlib.util.spec_from_file_location("build_lod2_roofs", ROOT / "tools" / "build_lod2_roofs.py")
        cls.B = importlib.util.module_from_spec(s)
        s.loader.exec_module(cls.B)

    def gml(self, kind="10"):
        """An Estonian building: untyped faces, coordinates northing first (EPSG:3301), no roofType."""
        e0, n0 = 538000.0, 6584000.0
        polys = "".join(
            "<gml:surfaceMember><gml:Polygon><gml:exterior><gml:LinearRing><gml:posList>"
            + " ".join(f"{n0 + y} {e0 + x} {z + 30}" for x, y, z in r + [r[0]])
            + "</gml:posList></gml:LinearRing></gml:exterior></gml:Polygon></gml:surfaceMember>"
            for r in box_faces())
        return (f'<bldg:Building xmlns:bldg="http://www.opengis.net/citygml/building/2.0" '
                f'xmlns:gml="http://www.opengis.net/gml" xmlns:gen="http://www.opengis.net/citygml/generics/2.0">'
                f'<gen:intAttribute name="tyyp"><gen:value>{kind}</gen:value></gen:intAttribute>'
                f'<bldg:measuredHeight uom="m">9.0</bldg:measuredHeight>'
                f'<bldg:lod2MultiSurface><gml:MultiSurface>{polys}</gml:MultiSurface></bldg:lod2MultiSurface>'
                f'</bldg:Building>')

    @unittest.skipUnless(HAS_LXML, "reading a model needs lxml")
    def test_an_estonian_building_gets_its_shape_from_the_faces(self):
        from lxml import etree
        r = self.B.row(etree.fromstring(self.gml()), 3301, False)
        self.assertEqual(r["roof"], "3100")
        self.assertAlmostEqual(r["x"], 538005.0, 1)         # (easting first again)
        self.assertAlmostEqual(r["y"], 6584004.0, 1)
        self.assertEqual(r["height"], 9.0)
        self.assertAlmostEqual(r["zt"] - r["zr"], 3.0, 2)
        self.assertEqual(r["ridge"], 90)                    # (the ridge runs east-west: along the 10 m side)

    @unittest.skipUnless(HAS_LXML, "reading a model needs lxml")
    def test_foundations_and_ruins_are_left_out(self):
        from lxml import etree
        self.assertIsNone(self.B.row(etree.fromstring(self.gml("30")), 3301, False))

    def built(self, root, rows, dest, mark=True):
        """Shards built into dest from a state's rows [(x, y, roofType, height, ridge degrees or "")] in EPSG:25832
        (ZONE32 standing in for pyproj's), a complete import of this IMPORTER revision (mark False: one without its
        .complete mark)."""
        import csv, gzip, os
        os.makedirs(os.path.join(root, "out"), exist_ok=True)
        old, self.B.ROOT = self.B.ROOT, root
        grid, self.B.to_wgs84 = self.B.to_wgs84, lambda epsg: ZONE32
        try:
            with gzip.open(self.B.out_path("XX", "csv.gz"), "wt", newline="") as f:
                w = csv.writer(f)
                for x, y, code, h, az in rows:
                    w.writerow([x, y, 25832, 120.0, code, h, 300.0, 305.0, 308.0, az, 0])
            if mark:
                open(self.B.out_path("XX", "complete"), "w").close()
            self.B.build(dest, ["XX"])
        finally:
            self.B.ROOT, self.B.to_wgs84 = old, grid
        return [os.path.join(dp, n) for dp, _, ns in os.walk(dest) for n in ns if n.endswith(".npz")]

    def test_the_manifest_names_the_revision_of_its_folder(self):
        """A folder of one revision's content cannot be published as another's unnoticed: DIR is the revision's
        folder, and its manifest names it (the review of PR #1577, 2026-12-02)."""
        import json, os, tempfile
        rows = [(500000.0, 5300000.0, "3100", 9.0, 92.0)]
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(SystemExit):
                self.built(root, rows, os.path.join(root, "shards"))
            for other in (("lod2", "r7"), ("lod2-ch", "r3"), ("lod2", "r3", "x")):    # (another revision's, country's)
                with self.assertRaises(SystemExit):
                    self.built(root, rows, os.path.join(root, *other))
                self.assertFalse(os.path.exists(os.path.join(root, *other)))
            dest = os.path.join(root, "lod2", "r3")
            self.built(root, rows, dest)
            with open(os.path.join(dest, "manifest.json"), encoding="utf-8") as fh:
                m = json.load(fh)
            self.assertEqual((m["rev"], m["importer"]), (3, self.B.IMPORTER))

    def test_the_builder_and_the_server_name_the_same_folders(self):
        sys.path.insert(0, str(ROOT / "server"))
        import lod2roofs as lr
        self.assertEqual(self.B.REV, lr.BUILD_REV)
        self.assertEqual({c.folder for c in lr.SOURCES}, set(self.B.FOLDERS.values()) | {"lod2"})
        self.assertEqual(self.B.NO_RIDGE, lr.NO_RIDGE)

    def test_the_order_of_the_rows_changes_no_byte(self):
        """fetch writes the tiles' rows as their downloads finish, and a building on a border of two tiles comes twice
        (here with another height and roof): the shards are the same whatever came first (our review of PR #1578,
        2026-12-13)."""
        import os, random, tempfile
        rows = [(500000.0 + 40 * i, 5300000.0, "3100", 9.0, 10.0 * i) for i in range(9)]
        rows += [(500000.0, 5300000.0, "3200", 9.0, 90.0), (500040.0, 5300000.0, "1000", 12.0, ""),
                 (500080.0, 5300000.0, "3100", 9.0, 5.0)]
        got = set()
        for seed in range(6):
            random.Random(seed).shuffle(rows)
            with tempfile.TemporaryDirectory() as root:
                (p,) = self.built(root, rows, os.path.join(root, "lod2", "r3"))
                with open(p, "rb") as fh:
                    got.add(fh.read())
        self.assertEqual(len(got), 1)
        import io
        with np.load(io.BytesIO(got.pop())) as z:
            self.assertEqual(len(z["lat"]), 9)
            first = np.argsort(z["lon"])[:3]
            self.assertEqual(z["height"][first].tolist(), [90, 120, 90])        # (the taller one kept)
            self.assertEqual(z["code"][first].tolist(), [3100, 1000, 3100])     # (then the lower code)
            self.assertEqual(int(z["ridge"][first[2]]), 5)                      # (then the lower ridge)

    def test_an_empty_tile_list_is_no_complete_import(self):
        """A source's page that changed gives no tiles: that was marked complete, and an empty state published."""
        import os, tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as root, mock.patch.object(self.B, "ROOT", root), \
                mock.patch.object(self.B, "TMP", root), mock.patch.object(self.B, "jobs", lambda state: []):
            with self.assertRaises(SystemExit):
                self.B.fetch("XX")
            self.assertFalse(self.B.complete("XX"))
            self.assertFalse(os.path.exists(self.B.out_path("XX", "csv.gz")))

    def orders(self, rings, n=12):
        """The same faces as another file could have them: shuffled, each begun at another corner."""
        import random
        for seed in range(n):
            rnd = random.Random(seed)
            out = [r[k:] + r[:k] for r in rings for k in [rnd.randrange(len(r))]]
            rnd.shuffle(out)
            yield out

    def test_a_ridge_does_not_depend_on_the_faces_order(self):
        """A square top's four level edges are equally long: the first face's named the ridge."""
        c = [(0, 0, 0), (12, 0, 0), (12, 12, 0), (0, 12, 0)]
        t = [(4, 4, 3), (8, 4, 3), (8, 8, 3), (4, 8, 3)]
        sides = [[c[i], c[(i + 1) % 4], t[(i + 1) % 4], t[i]] for i in range(4)]
        turned = [[(x * 0.8 - y * 0.6, x * 0.6 + y * 0.8, z) for x, y, z in r] for r in sides]
        for faces, want in ((sides, {0.0}), (turned, {53.1})):
            self.assertEqual({self.B.ridge(o) for o in self.orders(faces)}, want)
            self.assertEqual({self.B.ridge([o[::-1] for o in f]) for f in self.orders(faces)}, want)
        self.assertEqual({self.B.ridge(o) for o in self.orders([[p for p in r] for r in gabled()])}, {90.0})

    def test_a_shape_does_not_depend_on_the_faces_order(self):
        """Every number the shape is decided from is the same, to the last bit, in any order of the faces."""
        e, n = 400000.13, 5297000.77            # (survey coordinates: sums of them round differently by their order)

        def turned(rings, deg):
            a = math.radians(deg)
            return [[(e + x * math.cos(a) - y * math.sin(a), n + x * math.sin(a) + y * math.cos(a), z + 311.37)
                     for x, y, z in r] for r in rings]
        for rings in (gabled(), hipped(), gabled() + [[(0, 0, 3), (3, 0, 3), (3, 3, 3)]]):
            for deg in (0, 17, 45):
                got = {repr(sorted(C.features(o).items())) for o in self.orders(turned(rings, deg))}
                self.assertEqual(len(got), 1)

    @unittest.skipUnless(HAS_LXML, "reading a model needs lxml")
    def test_a_row_does_not_depend_on_the_faces_order(self):
        from lxml import etree
        gable = [[(x * 0.8 - y * 0.6, x * 0.6 + y * 0.8, z + 6) for x, y, z in r] for r in gabled(10.0, 8.0, 3.3)]
        # (a ground of three pieces whose centre lies on half a centimetre: the sum's last bit rounds it up or down)
        ground = [[(x, 0.0, 0), (x + w, 0.0, 0), (x + w, 8.01, 0), (x, 8.01, 0)] for x, w in ((0.0, 3.3), (3.3, 2.1),
                                                                                            (5.4, 4.61))]
        rows = {repr(self.B.row(etree.fromstring(self.german("5000", o, g)), 25832, False))
                for o, g in zip(self.orders(gable), self.orders(ground))}
        self.assertEqual(len(rows), 1)

    def test_a_swiss_roof_over_two_outlines_does_not_go_to_the_files_first(self):
        import types
        from unittest import mock
        floor = [[(0.0, 0.0, 0.0), (20.0, 0.0, 0.0), (20.0, 10.0, 0.0), (0.0, 10.0, 0.0), (0.0, 0.0, 0.0)],
                 [(4.0, 0.0, 0.0), (24.0, 0.0, 0.0), (24.0, 10.0, 0.0), (4.0, 10.0, 0.0), (4.0, 0.0, 0.0)]]
        roof = [[(x + 6.0, y + 1.0, z + 6.0) for x, y, z in r + [r[0]]] for r in gabled()]
        got = set()
        for fl in (floor, floor[::-1]):
            class Dataset:
                def __init__(self, path):
                    pass

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def features(self, layer, fields):
                    if layer == "Floor":
                        return [({"GEBAEUDEEINHEIT": "u", "GELAENDEPUNKT": 0.0, "GESAMTHOEHE": 9.0}, [r]) for r in fl]
                    return [({"GEBAEUDEEINHEIT": "u"}, roof)]
            ogr = types.SimpleNamespace(Dataset=Dataset, rings=lambda wkb: wkb)
            with mock.patch.dict(sys.modules, {"lod2_ogr": ogr}):
                got.add(repr(sorted((r["x"], r["roof"], r["ridge"]) for r in self.B.swiss_rows("x.gdb"))))
        self.assertEqual(len(got), 1)
        self.assertIn("3100", got.pop())

    def test_shards_only_from_a_complete_import_of_this_revision(self):
        """fetch classifies while it turns a tile into rows and skips the tiles in its .done log: a resumed or repeated
        import kept the old classification, or mixed old and new rows (the maintainer's review of PR #1578,
        2026-12-01). The rows of another revision (HE.csv.gz, revision 1) and an import without its .complete mark
        build nothing."""
        import csv, gzip, os, tempfile
        row = [500000.0, 5300000.0, 25832, 120.0, "3100", 9.0, 300.0, 305.0, 308.0, 0, 0]
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "out"))
            with gzip.open(os.path.join(root, "out", "XX.csv.gz"), "wt", newline="") as f:
                csv.writer(f).writerow(row)                     # (revision 1's rows)
            old, self.B.ROOT = self.B.ROOT, root
            try:
                with self.assertRaises(SystemExit):
                    self.B.build(os.path.join(root, "lod2", "r3"), ["XX"])
            finally:
                self.B.ROOT = old
            with self.assertRaises(SystemExit):
                self.built(root, [(500000.0, 5300000.0, "3100", 9.0, 0)], os.path.join(root, "lod2", "r3"), mark=False)
            self.assertFalse(os.path.exists(os.path.join(root, "lod2", "r3")))
            self.assertEqual(len(self.built(root, [(500000.0, 5300000.0, "3100", 9.0, 0)],
                                            os.path.join(root, "lod2", "r3"))), 1)

    def test_fetch_resumes_only_its_own_revision_and_marks_it_complete(self):
        """A .done log of another revision is not this one's: every tile is fetched again into this revision's rows;
        a run with a failed tile leaves no .complete mark, the run that does the rest writes it."""
        import os, tempfile
        from types import SimpleNamespace
        from unittest import mock

        class Pool:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def imap_unordered(self, f, jobs):
                return map(f, jobs)

        fail = {"b"}

        def work(job):
            name = job[0]
            if name in fail:
                return name, None, 0, "http 500"
            import gzip
            return name, gzip.compress(f"{name},0\n".encode()), 1, 1
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "out"))
            with open(os.path.join(root, "out", "XX.done"), "w") as f:
                f.write("a\nb\n")                             # (revision 1's log)
            with mock.patch.object(self.B, "ROOT", root), mock.patch.object(self.B, "TMP", root), \
                    mock.patch.object(self.B, "mp", SimpleNamespace(Pool=Pool)), \
                    mock.patch.object(self.B, "jobs", lambda state: [("a", "u"), ("b", "u")]), \
                    mock.patch.object(self.B, "work", work):
                self.B.fetch("XX")
                self.assertFalse(self.B.complete("XX"))
                self.assertEqual([r[0] for r in self.B.rows("XX")], ["a"])
                fail.clear()
                self.B.fetch("XX")
                self.assertTrue(self.B.complete("XX"))
                self.assertEqual([r[0] for r in self.B.rows("XX")], ["a", "b"])   # (a not fetched again)

    def test_the_shards_keep_each_roofs_ridge(self):
        """The rows had the ridge from the start, the shards left it out: every roof's ridge then followed its
        footprint (2026-11-27). A row without one is NO_RIDGE, and so is a flat roof's longest level edge (the review
        of PR #1577, 2026-12-01); 179.6 degrees is 0."""
        import os, tempfile
        rows = [(500000.0, 5300000.0, "3100", 9.0, 92.0), (500100.0, 5300000.0, "1000", 6.0, ""),
                (500200.0, 5300000.0, "3100", 8.0, 179.6), (500300.0, 5300000.0, "1000", 6.0, 45.0),
                (500400.0, 5300000.0, "5000", 6.0, 30.0)]
        with tempfile.TemporaryDirectory() as root:
            shards = self.built(root, rows, os.path.join(root, "lod2", "r3"))
            self.assertEqual(len(shards), 1)
            with np.load(shards[0]) as z:
                order = np.argsort(z["lon"])
                N = self.B.NO_RIDGE
                self.assertEqual(z["ridge"][order].tolist(), [92, N, 0, N, N])
                self.assertEqual(z["code"][order].tolist(), [3100, 1000, 3100, 1000, 5000])

    def planned(self, rows, lat, lon, along_east=True):
        """(attributes, plan) of a 16 x 8 m house at lat, lon (its long side east-west, or north-south) from shards
        the builder made of rows: the producer's output read as the server reads it (lod2roofs, buildings.plan)."""
        import os, tempfile
        sys.path.insert(0, str(ROOT / "server"))
        import buildings as bld
        import geodesy
        import lod2roofs as lr
        hx, hy = (8.0, 4.0) if along_east else (4.0, 8.0)
        e, n = np.array([-hx, hx, hx, -hx]), np.array([-hy, -hy, hy, hy])
        with tempfile.TemporaryDirectory() as root:
            site = os.path.join(root, "site")
            self.built(root, rows, os.path.join(site, "lod2", "r3"))
            rec = lr.Source(None, None, local=site).tile(geodesy.EnuFrame(lat, lon), -200, -200, 200, 200)
            at = rec.fill({"class": "house", "roof_shape": None, "height": None, "seed_id": "a"}, e, n)
        return at, bld.plan(np.stack([e, n], 1), at)

    def test_a_flat_annex_does_not_veto_the_main_roofs_ridge(self):
        """A gabled house (ridge north-south across its east-west footprint) with a flat annex in the same outline
        whose row has the azimuth of its longest level edge (85 degrees): the annex said the ridges disagree and the
        roof turned back along the footprint (the review of PR #1577, 2026-12-01). On zone 32's central meridian (9 E)
        grid and true north are one."""
        lat, lon = 50.9, 9.0
        x, y = ZONE32.forward(lon, lat)
        at, spec = self.planned([(x, y, "3100", 9.0, 0.0), (x, y + 2.0, "1000", 4.0, 85.0)], lat, lon)
        self.assertEqual(at["roof_ridge"], 0.0)
        self.assertTrue(spec.across)

    def test_the_ridge_is_kept_from_true_north(self):
        """A row's ridge is a bearing in the source's grid; the server reads it as east / north. Near the 45 degree
        decision the grid convergence turns the roof (the review of PR #1577, 2026-12-01): at 48.6 N 13.0 E (Lower
        Bavaria, EPSG:25832, 4 degrees east of zone 32's meridian) gamma = atan(tan(4 deg) * sin(48.6 deg)) = 3.0
        degrees, so a grid bearing of 43 is 46 from true north: nearer east than north, across a north-south house.
        Taken as 43 it ran along it. West of the meridian (Aachen, 50.8 N 6.1 E) the convergence is -2.2 degrees.
        The grid is ZONE32 (a sphere's transverse Mercator, Snyder's formulas): no pyproj needed."""
        lat, lon = 48.6, 13.0
        x, y = ZONE32.forward(lon, lat)
        at, spec = self.planned([(x, y, "3100", 9.0, 43.0)], lat, lon, along_east=False)
        self.assertEqual(at["roof_ridge"], round(43.0 + gamma(lat, lon)))
        self.assertEqual(at["roof_ridge"], 46.0)
        self.assertTrue(spec.across)
        lat, lon = 50.8, 6.1
        x, y = ZONE32.forward(lon, lat)
        at, _ = self.planned([(x, y, "3100", 9.0, 48.0)], lat, lon)
        self.assertEqual(at["roof_ridge"], round(48.0 + gamma(lat, lon)))
        self.assertEqual(at["roof_ridge"], 46.0)

    @unittest.skipUnless(HAS_PYPROJ, "a real grid needs pyproj")
    def test_the_convergence_of_every_sources_grid(self):
        """true_ridge measures the convergence for any grid: zero on a meridian of the grid, and the transverse
        Mercator formula's value in UTM 33N (Berlin) too; LV95 (2056, Bern its origin) about zero at its origin."""
        from pyproj import Transformer
        for epsg, lat, lon, lon0 in ((25833, 52.52, 13.405, 15.0), (25832, 50.9, 9.0, 9.0), (2056, 46.95, 7.44, None)):
            x, y = Transformer.from_crs(4326, epsg, always_xy=True).transform(lon, lat)
            tr = Transformer.from_crs(epsg, 4326, always_xy=True)
            got = self.B.true_ridge(tr, np.array([x, x]), np.array([y, y]), np.array([lon, lon]), np.array([lat, lat]),
                                    np.array([90.0, np.nan]))
            want = 90.0 + (math.degrees(math.atan(math.tan(math.radians(lon - lon0)) * math.sin(math.radians(lat))))
                           if lon0 is not None else 0.0)
            self.assertEqual(got.tolist(), [round(want), self.B.NO_RIDGE], epsg)

    def german(self, code, roof_faces, ground=([(0, 0, 0), (0, 8, 0), (10, 8, 0), (10, 0, 0)],)):
        """An AdV building (a LoD2 tile of a German state): typed surfaces, easting first, its own roofType."""
        e0, n0 = 400000.0, 5297000.0

        def surface(kind, rings):
            return "".join(
                f"<bldg:boundedBy><bldg:{kind}><bldg:lod2MultiSurface><gml:MultiSurface><gml:surfaceMember>"
                "<gml:Polygon><gml:exterior><gml:LinearRing><gml:posList>"
                + " ".join(f"{e0 + x} {n0 + y} {z + 300}" for x, y, z in r + [r[0]])
                + "</gml:posList></gml:LinearRing></gml:exterior></gml:Polygon></gml:surfaceMember></gml:MultiSurface>"
                f"</bldg:lod2MultiSurface></bldg:{kind}></bldg:boundedBy>" for r in rings)
        return (f'<bldg:Building xmlns:bldg="http://www.opengis.net/citygml/building/2.0" '
                f'xmlns:gml="http://www.opengis.net/gml"><bldg:roofType>{code}</bldg:roofType>'
                f'<bldg:measuredHeight uom="m">9.0</bldg:measuredHeight>'
                + surface("GroundSurface", ground)
                + surface("RoofSurface", roof_faces) + "</bldg:Building>")

    @unittest.skipUnless(HAS_LXML, "reading a model needs lxml")
    def test_a_mixed_or_other_roof_type_gets_its_shape_from_the_faces(self):
        """roofType 5000 (mixed) and 9999 (other) name no shape: the game drew a predicted roof (flat on a large
        building) where the faces show a plain gable (2026-11-27: 640 of 826 "mixed" roofs on four LGL tiles)."""
        from lxml import etree
        gable = [[(x, y, z + 6) for x, y, z in r] for r in gabled()]
        for code in ("5000", "9999"):
            r = self.B.row(etree.fromstring(self.german(code, gable)), 25832, False)
            self.assertEqual(r["roof"], str(C.GABLED), code)
            self.assertAlmostEqual(r["zt"] - r["zr"], 3.0, 2)
        r = self.B.row(etree.fromstring(self.german("3200", gable)), 25832, False)
        self.assertEqual(r["roof"], "3200")                 # (a shape the model names stays the model's)

    @unittest.skipUnless(HAS_LXML, "reading a model needs lxml")
    def test_a_mixed_roof_the_faces_say_nothing_clear_about_stays_mixed(self):
        from lxml import etree
        upright = [[(0, 0, 6), (10, 0, 6), (10, 0, 9)]]     # (upright only: no shape)
        r = self.B.row(etree.fromstring(self.german("5000", upright)), 25832, False)
        self.assertEqual(r["roof"], "5000")
        self.assertAlmostEqual(r["zt"] - r["zr"], 3.0, 2)  # (its roof height as before: the faces' span)

    @unittest.skipUnless(HAS_LXML, "reading a model needs lxml")
    def test_a_shapeless_roof_with_one_level_face_stays_shapeless(self):
        """A 9999 block with one level roof face is not a measured flat roof (2026-11-27: 95 % of them have a
        whole-metre height; a house drawn with its predicted gable turned flat): it keeps its code."""
        from lxml import etree
        level = [[(0, 0, 9), (0, 8, 9), (10, 8, 9), (10, 0, 9)]]
        for code in ("5000", "9999"):
            r = self.B.row(etree.fromstring(self.german(code, level)), 25832, False)
            self.assertEqual(r["roof"], code)
            self.assertAlmostEqual(r["zt"] - r["zr"], 0.0, 2)
        r = self.B.row(etree.fromstring(self.german("", level)), 25832, False)
        self.assertEqual(r["roof"], str(C.FLAT))            # (no roofType at all: the faces still say flat)

    @unittest.skipUnless(HAS_LXML, "reading a model needs lxml")
    def test_validate_leaves_the_models_shapeless_codes_be(self):
        from lxml import etree
        gable = [[(x, y, z + 6) for x, y, z in r] for r in gabled()]
        self.B.BLIND = True
        try:
            r = self.B.row(etree.fromstring(self.german("5000", gable)), 25832, False)
        finally:
            self.B.BLIND = False
        self.assertEqual(r["roof"], "5000")
        self.assertEqual(r["blind"], C.GABLED)

    def test_a_point_inside_a_u_shaped_footprint(self):
        u = np.array([(0, 0), (30, 0), (30, 20), (20, 20), (20, 5), (10, 5), (10, 20), (0, 20)], float)
        x, y, _ = self.B._point_in(u)
        self.assertTrue(self.B._inside(x, y, u))
        self.assertFalse(self.B._inside(15, 12, u))


if __name__ == "__main__":
    unittest.main()
