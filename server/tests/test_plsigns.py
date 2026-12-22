"""Polish sign import, Forest placement and the shipped sign catalogue."""
import hashlib
import json
from pathlib import Path
import re
import sys
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tools"))
import experimental
import geodesy
import guardrails
import import_pl_signs as importer
import plsigns


class PolishSigns(unittest.TestCase):
    def test_date_line_queries_skip_sign_data_and_road_cells(self):
        import plstock
        box = (-256., -256., 256., 256.)
        with mock.patch.object(plsigns, "ON", True), \
                mock.patch.object(plsigns.plmapillary, "token", return_value="test"), \
                mock.patch.object(plsigns, "index", side_effect=AssertionError("foreign sign lookup")), \
                mock.patch("mapcells.cells_for_bbox", side_effect=AssertionError("foreign road lookup")):
            for lon in (-180., -179.999, 179.999, 180.):
                frame = geodesy.EnuFrame(52., lon)
                self.assertFalse(plsigns.covers(frame, box))
                self.assertEqual(plsigns.tile_rows(frame, box, [], None), [])
                self.assertEqual(plstock.post_layout(None, frame, box, None, object(), False, False).rows, [])

    def test_originals_and_models_agree(self):
        art = ROOT / "tools/sign_art/pl"
        assets = ROOT / "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/pl_signs"
        sources = json.loads((art / "sources.json").read_text(encoding="utf8"))
        materials = json.loads((assets / "pl_signs.materials.json").read_text(encoding="utf8"))
        codes = json.loads((plsigns.DATA / "catalog.json").read_text())
        self.assertEqual(set(codes), set(sources))
        lua = (ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/trees.lua").read_text(encoding="utf8")
        groups = re.search(r"local PL_SIGNS = \{(.*?)\}", lua, re.S)[1]
        self.assertEqual(set(re.findall(r"'(pl_\w+)'", groups)), set(plsigns.catalog()))
        for code in codes:
            with self.subTest(code=code):
                raw = (art / (code + ".svg")).read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), sources[code]["sha256"])
                g = plsigns.group(code)
                self.assertEqual(materials[g]["Stages"][0]["retroreflectivity"], 0.35)
                face_dir = assets / "cc-by-sa-2.5" if code == "C-9" else assets
                model = ET.parse(face_dir / (g + "_plate.dae"))
                triangles = model.findall(".//{*}triangles")
                self.assertEqual({t.get("material") for t in triangles}, {g+"-mat", "bne_cable_steel-mat"})
                texture = ROOT / "mod/beamng_earth" / materials[g]["Stages"][0]["baseColorMap"].lstrip("/")
                with Image.open(texture) as face:
                    self.assertEqual(face.format, "DDS")
                    self.assertEqual(int.from_bytes(texture.read_bytes()[28:32], "little"), 9)
                    self.assertEqual(face.mode, "RGBA")
                    self.assertEqual(face.size, (256, 256))
                    self.assertEqual(face.getchannel("A").getextrema(), (0, 255))
                    mesh = model.find(".//{*}mesh")
                    outline = mesh.find(f"{{*}}triangles[@material='{g}-mat']")
                    indices = np.fromstring(outline.find("{*}p").text, sep=" ", dtype=int).reshape(-1, 3)
                    uv_id = outline.find("{*}input[@semantic='TEXCOORD']").get("source")[1:]
                    uv = np.fromstring(mesh.find(f"{{*}}source[@id='{uv_id}']/{{*}}float_array").text, sep=" ").reshape(-1, 2)
                    pixels = uv * [face.width, -face.height] + [0, face.height]
                    mask = Image.new("L", face.size)
                    draw = ImageDraw.Draw(mask)
                    for tri in indices:
                        draw.polygon([tuple(p) for p in pixels[tri]], fill=255)
                    filled = np.asarray(mask) > 0
                    opaque = np.asarray(face.getchannel("A")) > 127
                    self.assertGreater((filled & opaque).sum() / (filled | opaque).sum(), 0.987)

    def test_forest_details_share_materials_face_bounds_and_texture_coordinates(self):
        from build_pl_signs import OUT, METAL
        from build_rail_crossing_props import lod_name
        paths = sorted(OUT.rglob("*_plate.dae"))
        self.assertEqual(len(paths), 54)  # 53 individual designs and one shared post
        for path in paths:
            with self.subTest(path=path.name):
                group = path.name.removesuffix("_plate.dae")
                model = ET.parse(path)
                close, far, collision = model.findall(".//{*}geometry")
                for size, geo in ((32, close), (2, far)):
                    node = model.find(f".//{{*}}node[@name='{lod_name(group, size)}']")
                    self.assertEqual(node.find("{*}instance_geometry").get("url"), "#" + geo.get("id"))
                self.assertEqual(collision.get("id"), group + "-col-g")

                def panels(geo):
                    xyz, _, uv = geo.findall(".//{*}float_array")
                    points = np.column_stack((np.fromstring(xyz.text, sep=" ").reshape(-1, 3),
                                              np.fromstring(uv.text, sep=" ").reshape(-1, 2)))
                    return {t.get("material"): points[np.fromstring(t.find("{*}p").text, dtype=int, sep=" ")]
                            for t in geo.findall(".//{*}triangles")}
                full, distant = panels(close), panels(far)
                self.assertEqual(full.keys(), distant.keys())
                self.assertLess(sum(map(len, distant.values())), sum(map(len, full.values())))
                for name, face in distant.items():
                    if name == METAL + "-mat":
                        continue
                    self.assertTrue(set(map(tuple, face)).issubset(set(map(tuple, full[name]))))
                    np.testing.assert_array_equal(face.min(0), full[name].min(0))
                    np.testing.assert_array_equal(face.max(0), full[name].max(0))

    def test_nominal_and_rounded_plate_dimensions_in_the_shipped_meshes(self):
        import plstock
        for code, width, height in (("B-20", 800, 800), ("B-33-50", 800, 800), ("C-12", 800, 800),
                                    ("A-7", 821.1, 725.42), ("D-1", 823.6753, 823.6753),
                                    ("D-6", 600, 600), ("D-15", 600, 750), ("D-40", 900, 600),
                                    ("D-42", 1200, 700), ("D-43", 1200, 700)):
            with self.subTest(code=code):
                pos, tri, _, mats, ids, _ = plstock.template(code)
                face = pos[tri[ids == mats.index(plsigns.group(code))].ravel()]
                np.testing.assert_allclose(np.ptp(face[:, [0, 2]], axis=0) * 1000, [width, height], atol=.02)
                self.assertGreaterEqual(face[:, 2].min(), 2. - 1e-5)

    def test_dds_format_and_complete_mip_chain(self):
        from build_pl_signs import write_face_dds
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "face.dds"
            for alpha, fourcc, block in [(255, b"DXT1", 8), (100, b"DXT5", 16)]:
                write_face_dds(path, Image.new("RGBA", (256, 256), (20, 60, 180, alpha)))
                data = path.read_bytes()
                self.assertEqual(data[84:88], fourcc)
                self.assertEqual(int.from_bytes(data[28:32], "little"), 9)
                self.assertEqual(len(data), 128 + block * sum(max(1, (256 >> n) // 4)**2 for n in range(9)))

    def test_importer_stops_at_http_redirect(self):
        import netfetch
        from test_netfetch import FakeTransport
        transport = FakeTransport(script={"map_features": [(302, {"Location": "https://other.invalid/"}, b"", 0.)]})
        fetcher = netfetch.Fetcher(transport=transport)
        with mock.patch.object(netfetch, "default_fetcher", return_value=fetcher), self.assertRaises(netfetch.FetchError):
            list(importer.graph_features((17., 52., 17.01, 52.01), "test-only"))
        self.assertEqual(len(transport.calls), 1)
        self.assertTrue(transport.calls[0][1].startswith("https://graph.mapillary.com/"))
        self.assertEqual(transport.calls[0][2]["Authorization"], "OAuth test-only")

    def test_exact_variants(self):
        self.assertEqual(importer.osm_code({"traffic_sign": "stop"}), "B-20")
        self.assertEqual(importer.osm_code({"traffic_sign": "give_way"}), "A-7")
        self.assertEqual(importer.osm_code({"traffic_sign": "PL:B-33[20]"}), "B-33-20")
        self.assertEqual(importer.osm_code({"traffic_sign": "PL:B-18[3.5]"}), "B-18-3.5t")
        self.assertNotIn(importer.osm_code({"traffic_sign": "PL:B-33[25]"}), ("B-33-20", "B-33-30"))
        self.assertIsNone(importer.mapillary_code("regulatory--maximum-speed-limit-20-mph--g1"))
        self.assertEqual(importer.mapillary_code("regulatory--maximum-speed-limit-20--g1"), "B-33-20")
        self.assertEqual(importer.bearing("WNW"), 292.5)
        self.assertIsNone(importer.bearing("backward"))

    def test_osm_limit_variants_require_exact_units_and_values(self):
        examples = {"B-5[12t]": "B-5-12t", "B-7[5 t]": "B-7-5t", "B-15[2]": "B-15-2.0m",
                    "B-16[3,10 m]": "B-16-3.1m", "B-17[6m]": "B-17-6m", "B-18[7]": "B-18-7t",
                    "B-19[10t]": "B-19-10t", "B-33[140 km/h]": "B-33-140", "B-34[40]": "B-34-40",
                    "B-43[5]": "B-43-5", "B-44[30]": "B-44-30", "C-14[30]": "C-14-30", "C-15[30]": "C-15-30"}
        for value, code in examples.items():
            with self.subTest(value=value):
                self.assertEqual(importer.osm_code({"traffic_sign": "PL:" + value}), code)
        for value in ("maxspeed", "PL:B-33", "PL:B-43"):
            code = "B-43-40" if value == "PL:B-43" else "B-33-40"
            self.assertEqual(importer.osm_code({"traffic_sign": value, "maxspeed": "40"}), code)
        self.assertEqual(importer.osm_code({"traffic_sign": "PL:B-33[40]", "maxspeed": "40 km/h"}), "B-33-40")
        for value in ("PL:B-33[30]", "PL:B-43-30"):
            self.assertIsNone(importer.osm_code({"traffic_sign": value, "maxspeed": "40"}))
        for value in ("PL:B-16[3.5t]", "PL:B-18[7m]", "PL:B-16[3.5000000000000001]", "PL:B-33[25]",
                      "PL:B-33[50 mph]", "PL:B-34", "PL:B-3[4]", "PL:C-17[2]", "PL:A-7;B-20",
                      "PL:B-20,T-6a", "PL:B-20[except]", "DE:B-20", "PL:D-99", "maxspeed"):
            with self.subTest(value=value):
                self.assertIsNone(importer.osm_code({"traffic_sign": value}))

    def test_osm_import_exports_every_manifest_design(self):
        from tempfile import TemporaryDirectory
        codes = sorted(json.loads((plsigns.DATA / "commons.json").read_bytes()))
        self.assertEqual(len(codes), 364)
        signs = ["PL:" + code for code in codes] + ["PL:B-33[25]", "PL:A-7;B-20"]
        nodes = [{"type": "node", "id": i, "lon": 20., "lat": 52., "tags": {"traffic_sign": sign}}
                 for i, sign in enumerate(signs)]
        # Isolate the source-build-only geometry dependency. Exercise the CLI,
        # node reader, artwork filter and actual sorted export on every install.
        geometry = mock.Mock()
        geometry.shape.return_value.geom_type = "Polygon"
        shapely = mock.Mock()
        shapely.contains_xy.return_value = True
        with TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, {"shapely": shapely, "shapely.geometry": geometry}):
            root = Path(tmp)
            border, source = root / "border.json", root / "nodes.json"
            border.write_text(json.dumps({"features": [{"geometry": {}}]}), encoding="utf8")
            source.write_text(json.dumps({"elements": nodes}), encoding="utf8")
            argv = ["import_pl_signs", "--boundary", str(border), "--osm", str(source), "--out", tmp]
            with mock.patch.object(sys, "argv", argv), mock.patch("builtins.print"):
                importer.main()
            rows = json.loads((root / "osm.json").read_bytes())
            self.assertEqual(rows, sorted([str(i), 20., 52., code, None] for i, code in enumerate(codes)))
            # A partial model installation must only expose its available designs.
            with (mock.patch.object(plsigns, "DATA", root),
                  mock.patch.object(plsigns, "supported_codes", return_value=("A-7", "C-15-30"))):
                plsigns.index.cache_clear()
                self.addCleanup(plsigns.index.cache_clear)
                self.assertCountEqual(plsigns.index()[plsigns.cell(20., 52.)],
                                      [(20., 52., "A-7", None), (20., 52., "C-15-30", None)])

    def test_mapillary_sample_limits_and_packaging_destination(self):
        import plmapillary
        sample = json.loads((plsigns.DATA / "mapillary.json").read_bytes())
        self.assertLessEqual(len(sample), importer.MAPILLARY_SAMPLE_LIMIT)
        read = mock.Mock(return_value={"data": [{"object_type": "trafficsign"}] * 20,
                                       "paging": {"next": "another page"}})
        self.assertEqual(len(list(plmapillary.read_pages((17, 53, 17.01, 53.01), read, sample_size=10))), 10)
        read.assert_called_once()
        argv = ["import_pl_signs", "--boundary", "unused", "--bbox", "17", "53", "17.01", "53.01"]
        with mock.patch.object(sys, "argv", argv), mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            importer.main()

    def test_oversized_contributor_sample_leaves_bundle_intact(self):
        from tempfile import TemporaryDirectory
        try:
            from shapely import box
        except ImportError:
            self.skipTest("The position importer requires Shapely 2")
        with TemporaryDirectory() as tmp, mock.patch.object(importer, "STORE", Path(tmp)):
            path = Path(tmp) / "mapillary.json"
            path.write_bytes(b"[]")
            rows = [(i, 1., 1., "A-7", None) for i in range(importer.MAPILLARY_SAMPLE_LIMIT + 1)]
            with self.assertRaisesRegex(ValueError, "bundled Mapillary sample"):
                importer.write_layer("mapillary", rows, box(0, 0, 2, 2), {"A-7"}, Path(tmp))
            self.assertEqual(path.read_bytes(), b"[]")

    def test_switch_and_tile_ownership(self):
        self.assertEqual(experimental.env_for({}).get("BNE_ROADSIGNS"), "on")
        self.assertNotIn("BNE_ROADSIGNS", experimental.env_for({"version": 5, "roadSigns": False}))
        self.assertEqual(guardrails.groups_for([[0]]), guardrails.STOCK_GROUPS)
        self.assertEqual(guardrails.groups_for([[len(guardrails.STOCK_GROUPS)]]), guardrails.ALL_GROUPS)
        frame = geodesy.EnuFrame(52., 20.)
        la, lo, _ = frame.enu_to_geodetic(2., 5., 0.)
        records = {plsigns.cell(lo, la): [(lo, la, "B-20", 180.)]}
        road = mock.Mock(width=6., oneway=False)
        roads = [("way", road, [[0., -50.], [0., 50.]])]
        ground = lambda lat, lon: np.full_like(lat, 112.)
        with mock.patch.object(plsigns.plmapillary, "token", return_value="test"), \
                mock.patch.object(plsigns, "index", return_value=records), mock.patch.object(plsigns, "ON", True):
            tiles = [plsigns.tile_rows(frame, box, roads, ground)
                     for box in ((-20., -20., 3., 20.), (3., -20., 20., 20.))]
            self.assertEqual([len(t) for t in tiles], [0, 1])
            row = tiles[1][0]
            self.assertEqual(guardrails.groups_for([row])[row[0]], "pl_b_20")
            self.assertAlmostEqual(row[1], 3.45, places=2)
            self.assertAlmostEqual(row[3], 112., places=2)
            np.testing.assert_allclose(row[8:14], [1., 0., 0., 0., 1., 0.], atol=1e-5)
        with mock.patch.object(plsigns, "ON", False), mock.patch.object(plsigns, "index", side_effect=AssertionError):
            self.assertEqual(plsigns.tile_rows(frame, (0., 0., 10., 10.), roads, ground), [])

    def test_survey_projection_preserves_order_at_rounding_boundaries(self):
        frame = geodesy.EnuFrame(52., 20.)
        x = np.array([4.00049, 4.0005, 4.00051, 4.00049, 4.00048])
        lat, lon, _ = frame.enu_to_geodetic(x, np.full(len(x), 2.), 0.)
        layer = [(lo, la, "B-20", 180.) for lo, la in zip(lon, lat)]
        expected = [round(float(frame.geodetic_to_enu(la, lo, 0.)[0]), 3) for lo, la in zip(lon, lat)]
        roads = [("way", mock.Mock(width=6., oneway=False), [[0., -50.], [0., 50.]])]
        with (mock.patch.object(plsigns, "ON", True), mock.patch.object(plsigns, "_surveys", return_value=[layer]),
              mock.patch.object(frame, "geodetic_to_enu", wraps=frame.geodetic_to_enu) as project):
            rows = plsigns.tile_rows(frame, (-20., -20., 20., 20.), roads, None)
            project.assert_called_once()
            self.assertEqual([r[1] for r in rows], expected)

    def test_source_priority_is_per_approach_across_cell_and_tile_edges(self):
        frame = geodesy.EnuFrame(52., 20.)  # y=0 also separates two survey cells
        roads = [("way", mock.Mock(width=6., oneway=False), [[0., -50.], [0., 50.]])]
        boxes = [(-20., -20., 20., 0.), (-20., 0., 20., 20.)]
        groups = guardrails.polish_groups()

        def point(y):
            lat, lon, _ = frame.enu_to_geodetic(4., y, 0.)
            return lon, lat

        for y in (-2., 2.):
            # Reverse which cell is visited first. The shoulder and approach stay the same.
            a, b = point(y), point(-y)
            self.assertNotEqual(plsigns.cell(*a), plsigns.cell(*b))
            local = {
                plsigns.cell(*a): [(*a, "B-33-30", 180.), (*a, "A-7", 180.)],
                plsigns.cell(*b): [(*b, "D-6", 0.)],
            }
            live = (("limit", *b, "regulatory--maximum-speed-limit-50--g1"),
                    ("stop", *b, "regulatory--stop--g1"),
                    ("crossing", *b, "information--pedestrians-crossing--g1"))
            with (self.subTest(y=y), mock.patch.object(plsigns, "ON", True),
                  mock.patch.object(plsigns, "index", return_value=local),
                  mock.patch.object(plsigns, "live_cells", return_value=[(14, 1, 2)]),
                  mock.patch.object(plsigns.plmapillary, "token", return_value="test"),
                  mock.patch.object(plsigns.plmapillary, "snapshot", return_value=live)):
                def render(box):
                    return plsigns.tile_rows(frame, box, roads, None, "cache", object())

                split = render(boxes[0]) + render(boxes[1])
                self.assertCountEqual(split, render((-20., -20., 20., 20.)))
                self.assertCountEqual([(groups[r[0]], r[2], abs(r[4])) for r in split],
                                      [("pl_b_33_30", y, 0.), ("pl_a_7", y, 0.),
                                       ("pl_d_6", -y, 180.), ("pl_d_6", -y, 0.)])

    def test_mapillary_requires_a_nearby_road_and_a_resolved_direction(self):
        frame = geodesy.EnuFrame(52., 20.)
        box = (-20., -20., 20., 20.)
        live = (("sign", frame.lon0, frame.lat0, "regulatory--priority-road--g1"),)
        with (mock.patch.object(plsigns, "ON", True), mock.patch.object(plsigns, "index", return_value={}),
              mock.patch.object(plsigns, "live_cells", return_value=[(14, 1, 2)]),
              mock.patch.object(plsigns.plmapillary, "token", return_value="test"),
              mock.patch.object(plsigns.plmapillary, "snapshot", return_value=live)):
            for x in (None, 30., 0., -4.):
                roads = [] if x is None else [("way", mock.Mock(width=6., oneway=False), [[x, -50.], [x, 50.]])]
                with self.subTest(road=x):
                    rows = plsigns.tile_rows(frame, box, roads, None, "cache", object())
                    self.assertEqual(len(rows), int(x == -4.))

    def test_export_is_wgs84_and_has_supported_faces(self):
        confirmed = set(json.loads((plsigns.DATA / "commons.json").read_bytes()))
        available = set(plsigns.supported_codes())
        groups = set(plsigns.catalog())
        self.assertEqual(plsigns.SOURCES, ("osm",))
        for source in (*plsigns.SOURCES, "mapillary"):
            records = json.loads((plsigns.DATA / (source + ".json")).read_text())
            self.assertEqual(len(records), len({r[0] for r in records}))
            for _, lon, lat, code, direction in records:
                self.assertTrue(14. < lon < 25. and 48.9 < lat < 55.1)
                self.assertIn(code, confirmed)
                if code in available:
                    self.assertIn(plsigns.group(code), groups)
                self.assertTrue(direction is None or 0 <= direction < 360)

    def test_road_shoulder_across_the_nysa_is_rejected(self):
        frame = geodesy.EnuFrame(51.1498896540787, 15.00094137)
        la, lo, _ = frame.enu_to_geodetic(2., 0., 0.)
        self.assertTrue(plsigns.inside_poland(lo, la))
        de, dx, _ = frame.enu_to_geodetic(-4., 0., 0.)
        self.assertFalse(plsigns.inside_poland(dx, de))
        records = {plsigns.cell(lo, la): [(lo, la, "D-1", 180.)]}
        road = mock.Mock(width=18., oneway=False)
        with mock.patch.object(plsigns.plmapillary, "token", return_value="test"), \
                mock.patch.object(plsigns, "ON", True), mock.patch.object(plsigns, "index", return_value=records):
            rows = plsigns.tile_rows(frame, (-25., -25., 25., 25.), [("way", road, [[5., -20.], [5., 20.]])],
                                     lambda *_: self.fail("A foreign shoulder must never sample terrain"))
            self.assertEqual(rows, [])
