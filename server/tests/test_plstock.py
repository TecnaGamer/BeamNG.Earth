"""Default signs on the three arms of a roundabout, with and without surveyed designs."""
import hashlib
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import geodesy
import guardrails
import plsigns
import plstock
import roadsigns
import speedsigns


class PolishDefaults(unittest.TestCase):
    def setUp(self):
        self.frame = geodesy.EnuFrame(53.69, 17.56)
        self.ground = lambda la, lo: np.zeros_like(la)
        self.empty = plstock.Nearby([])
        # Going north: yaw 0 designates a sign facing drivers arriving from the south.
        self.survey = plstock.Nearby([[guardrails.polish_groups().index("pl_c_12"), 3., 5., 0., 0.]])
        self.rules = roadsigns.tables()[1]["rules"]

    def test_merge_signs_matches_stock_mesh_order(self):
        import dezones
        row = np.array([2., 4., 1., 1., 0., 1.])
        parts = [plstock.replacement(code, row, (0., 0.)) for code in ("C-12", "A-7", "C-12")]
        self.assertIsNone(plstock._merge_signs([]))
        self.assertIs(plstock._merge_signs(parts[:1]), parts[0])
        expected = dezones._merged(dezones._merged(parts[0], parts[1]), parts[2])
        for actual, stock in zip(plstock._merge_signs(parts), expected):
            np.testing.assert_array_equal(actual, stock)

    def test_sign_cache_pins_resolved_dae_and_retries_stock_fallback(self):
        import blockworker
        import plsignart
        import revisit
        code = "A-7"
        original = plstock.template_bytes(code)
        signs = np.array([[0., 0., 0., 1.]])
        table = np.array([[0., 0., 2., 2., 0., 1.]])
        md = SimpleNamespace(highway_signs=SimpleNamespace(version=lambda: "v1"), versions=lambda: {})
        with tempfile.TemporaryDirectory() as tmp:
            path = plsignart.folder(tmp) / "pl_a_7_plate.dae"
            path.parent.mkdir(parents=True)
            builds = []

            def build(*args, route_snapshot=None):
                near = plstock.Nearby([], templates=args[-1])
                stock, mesh = plstock.split(signs, table, [code], near, (0., 0.))
                builds.append("stock" if len(stock) else mesh[3][0])
                (Path(tmp) / "signs_1_0_0.json").write_text("{}")
                return "/tile/signs_1_0_0.json", 1

            def visit():
                blockworker.signs_tile(1, self.frame.lat0, self.frame.lon0, 15, 0, 0, tmp, "/tile", rsigns=True)

            with (mock.patch.object(plstock, "BUNDLED", Path(tmp)),
                  mock.patch.dict(plstock.os.environ, BNGE_USER_DIR=tmp),
                  mock.patch.object(plsigns, "supported_codes", return_value=(code,)),
                  mock.patch.object(plsigns, "covers", return_value=True),
                  mock.patch.object(blockworker, "_s", SimpleNamespace(cache_dir=tmp, md=md)),
                  mock.patch.object(blockworker, "_ground_rules", return_value="rules"),
                  mock.patch.object(blockworker, "_signs_tile", side_effect=build),
                  mock.patch.object(revisit, "ON", True), mock.patch.object(revisit, "SKIP", set())):
                for content in (None, b"<broken", original, original + b"\n"):
                    if content is not None:
                        path.write_bytes(content)
                    visit()
                    visit()
            self.assertEqual(builds[:4], ["stock"] * 4)
            self.assertEqual(len(builds), 6)  # both valid versions hit on their second visit
            self.assertNotIn("stock", builds[4:])

    def test_pinned_templates_follow_replacement_and_location_without_rehashing(self):
        import plsignart
        code = "A-7"
        with (tempfile.TemporaryDirectory() as tmp, mock.patch.object(plstock, "BUNDLED", Path(tmp)),
              mock.patch.dict(os.environ, BNGE_USER_DIR=tmp), mock.patch.object(plstock, "_plates", {}),
              mock.patch.object(plsigns, "supported_codes", return_value=(code,))):
            optional = plsignart.folder(tmp) / "pl_a_7_plate.dae"
            optional.parent.mkdir(parents=True)
            optional.write_bytes(b"first")
            first = plstock.template_inputs()
            with mock.patch.object(plstock.hashlib, "sha256", side_effect=AssertionError("rehashed")):
                self.assertEqual(plstock.template_inputs(), first)
            replacement = optional.with_suffix(".tmp")
            replacement.write_bytes(b"other")
            st = optional.stat()
            os.utime(replacement, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.replace(replacement, optional)
            other = plstock.template_inputs()
            self.assertEqual(other, ({code: b"other"}, [(code, hashlib.sha256(b"other").hexdigest())]))
            self.assertEqual(first[0][code], b"first")
            bundled = Path(tmp) / optional.name
            bundled.write_bytes(b"stock")
            self.assertEqual(plstock.template_bytes(code), b"stock")
            bundled.unlink()
            self.assertEqual(plstock.template_inputs(), other)
            optional.unlink()
            self.assertEqual(plstock.template_inputs(), ({code: None}, [(code, None)]))

    def test_terrain_positions_determine_both_stack_and_localization_once(self):
        rows = np.array([[x, 5., 0., 1., self.rules.index("prio.give_way"), 1, x - 3., 5., 1., i, 0.]
                         for i, x in enumerate((3., 7., 11.))])
        lat, lon, _ = self.frame.enu_to_geodetic(rows[:, 0], rows[:, 1], 0.)
        for row, la, lo in zip(rows, lat, lon):
            self.assertEqual((la, lo), self.frame.enu_to_geodetic(*row[:2], 0.)[:2])
        with (mock.patch.object(roadsigns, "place", return_value=rows),
              mock.patch.object(plsigns, "inside_poland", side_effect=(True, False, True)) as inside,
              mock.patch.object(self.frame, "enu_to_geodetic", wraps=self.frame.enu_to_geodetic) as project):
            mesh = roadsigns.build_tile(None, self.frame, 0, 0, self.ground, None, country="PL", pl=self.empty)
            project.assert_called_once()
            self.assertEqual(inside.call_args_list, [mock.call(x, y) for x, y in zip(lon, lat)])
            self.assertIn("pl_a_7", mesh[3])
            self.assertIn("bne_signs_vienna_y", mesh[3])

    def test_roundabout_posts_clear_the_full_pavement_before_suppressing_signs(self):
        code = guardrails.polish_groups().index("pl_c_12")
        # A second road crosses the detected location. The surveyed post must use the safe arm.
        roads = [("crossing", SimpleNamespace(width=6.), np.array([[-10., 0., 0.], [10., 0., 0.]]), 0.)]
        observations = [[code, 0., 0., 0., 0.]]
        for y, expected in ((-5., [(-5., plstock.POST)]), (-3.4, [])):
            with (mock.patch.object(plstock, "ring_entries", return_value=[[None, 0., y, None, 0.]]),
                  mock.patch.object(plsigns, "tile_rows", return_value=observations),
                  mock.patch("islands.ring_fids", return_value=set())):
                layout = plstock.post_layout(None, self.frame, (-20., -20., 20., 20.), self.ground,
                                             None, False, False, roads)
            self.assertEqual([(r[2], guardrails.polish_groups()[r[0]]) for r in layout.rows], expected)
            self.assertEqual(layout.matched("A-7", 0., y, 0.), bool(expected))

    def test_direction_and_role_at_roundabout(self):
        self.assertTrue(self.survey.matched("C-12", 3., 0., 0.))
        self.assertFalse(self.survey.matched("C-12", 3., 0., 180.))
        self.assertFalse(self.survey.matched("C-12", 8., 5., 0.))
        self.assertFalse(self.survey.matched("A-8", 3., 5., 0.))
        self.assertFalse(self.survey.matched("A-7", 3., 5., 0.))
        rows = np.array([[3, 0, 0, 1, self.rules.index(role), 0, 0, 0, 1, i, 0]
                         for i, role in enumerate(("mand.roundabout","warn.roundabout","prio.give_way"))], dtype=float)
        def render(frame, near):
            with mock.patch.object(roadsigns, "place", return_value=rows):
                return roadsigns.build_tile(None, frame, 0, 0, self.ground, None, country="PL", pl=near)
        self.assertEqual(set(render(self.frame, self.empty)[3]), {"pl_a_7","pl_a_8","pl_c_12","bne_cable_steel"})
        self.assertEqual(set(render(self.frame, self.survey)[3]), {"pl_a_7","pl_a_8","bne_cable_steel"})
        for frame, near in ((self.frame,None),(geodesy.EnuFrame(52.52,13.4),self.survey)):
            self.assertIn("bne_signs_vienna_y", render(frame, near)[3])

    def test_junction_furniture_and_speed(self):
        def prop(g, yaw=0):
            return [g, 3., 5., 2., yaw, 1., 3., 0.]
        observed = plstock.Nearby([[guardrails.polish_groups().index("pl_b_20"), 3., 5., 2., 0.],
                                   [guardrails.polish_groups().index("pl_b_33_20"), 3., 5., 2., 0.]])
        rows = plstock.furniture([prop("giveway"), prop("stop",180.), prop("signal")], self.frame, observed)
        self.assertEqual([r[0] for r in rows], ["pl_b_20", "signal"])
        self.assertEqual(rows[1], prop("signal"))
        self.assertEqual(plstock.furniture([prop("giveway")],self.frame,self.empty)[0][0], "pl_a_7")
        s = np.array([[3.,0.,0.,1.,30.,0.,3.,0.,1.],[3.,0.,0.,-1.,50.,0.,3.,0.,1.]])
        mesh = speedsigns._speed_mesh(self.frame,(0.,0.,50.,50.),self.ground,s,[],speedsigns.STYLE_VIENNA,observed)
        self.assertEqual(set(mesh[3]), {"pl_b_33_50","bne_cable_steel"})

    def test_polish_speed_tile_keeps_local_and_atlas_faces_with_their_road_ranks(self):
        signs = np.array([[3., 5., 0., 1., 50., 0., 0., 5., 1., 0., 0., speedsigns.RANK["residential"]],
                          [7., 5., 0., 1., 90., 0., 4., 5., 0., 0., 0., speedsigns.RANK["motorway"]]])
        # Only the first sign has a local model. The second keeps its motorway-sized atlas face.
        with mock.patch.object(plsigns, "supported_codes", return_value=("B-33-50",)):
            pos, tri, _, materials, ids = speedsigns._speed_mesh(
                self.frame, (0., 0., 20., 20.), self.ground, signs, [], speedsigns.STYLE_POLAND, self.empty)
        for material, x, diameter in (("pl_b_33_50", 3., .6), ("bne_signs_vienna_y", 7., 1.)):
            with self.subTest(material=material):
                self.assertIn(material, materials)
                face = pos[tri[ids == materials.index(material)].ravel(), 0]
                self.assertAlmostEqual((face.min() + face.max()) / 2, x, delta=.01)
                self.assertAlmostEqual(np.ptp(face), diameter, delta=.01)

    def test_one_speed_texture_at_four_sizes_keeps_the_steel_post(self):
        sizes = (.60, .80, .90, 1.)
        signs = np.array([[x, 5., 0., 1., 50., size, x - 3., 5., 1., 0., 0., 0.]
                          for size, x in enumerate((3., 7., 11., 15.))])
        pos, tri, uv, materials, ids = speedsigns._speed_mesh(
            self.frame, (0., 0., 20., 20.), self.ground, signs, [], speedsigns.STYLE_VIENNA, self.empty)
        self.assertCountEqual(materials, ["pl_b_33_50", "bne_cable_steel"])
        faces = tri[ids == materials.index("pl_b_33_50")].ravel()
        steel = pos[tri[ids == materials.index("bne_cable_steel")].ravel()]
        feet = steel[steel[:, 2] < 0.]
        for size, diameter in enumerate(sizes):
            with self.subTest(size=size):
                x = signs[size, 0]
                face = faces[np.abs(pos[faces, 0] - x) < 1.]
                np.testing.assert_allclose(np.ptp(pos[face][:, [0, 2]], axis=0), diameter, atol=1e-4)
                post = feet[np.abs(feet[:, 0] - x) < 1.]
                np.testing.assert_allclose(np.ptp(post[:, :2], axis=0), .064, atol=1e-6)
                if size == 0:
                    first_uv = uv[face]
                np.testing.assert_array_equal(uv[face], first_uv)

    def test_priority_minimum_sizes_and_gap_above_a_roundabout_plate(self):
        gap = roadsigns.tables()[1]["pole"]["gap_m"]
        for size, nominal, stop in ((0, .90, .80), (1, .90, .80), (2, 1.05, .90)):
            # Slots zero and one are two signs on one post. STOP has its own post.
            rows = np.array([[x, 5., 0., 1., self.rules.index(role), size, x - 3., 5., 1., pole, slot]
                             for role, x, pole, slot in (("prio.give_way", 3., 0, 0), ("mand.roundabout", 3., 0, 1),
                                                         ("prio.stop", 7., 1, 0))])
            with self.subTest(size=size), mock.patch.object(roadsigns, "place", return_value=rows):
                pos, tri, _, materials, ids = roadsigns.build_tile(
                    None, self.frame, 0, 0, self.ground, None, country="PL", pl=self.empty)

                def face(name):
                    return pos[tri[ids == materials.index(name)].ravel()]

                top, bottom = face("pl_a_7"), face("pl_c_12")
                # The rounded triangle's printed outline is narrower than its nominal side.
                self.assertAlmostEqual(np.ptp(top[:, 0]), .8211 * nominal / .90, delta=.001)
                self.assertAlmostEqual(np.ptp(face("pl_b_20")[:, 0]), stop, delta=.001)
                self.assertAlmostEqual(top[:, 2].min() - bottom[:, 2].max(), gap, delta=.001)

    def test_roundabout_is_one_instance_across_both_tile_layers(self):
        groups = guardrails.polish_groups()
        def survey(code, x, y, yaw=0.):
            return [groups.index(plsigns.group(code)), x, y, 0., yaw]
        yield_sign = survey("A-7", 3., -2.)
        circle = survey("C-12", 3., 1.)
        anchor = [None, 3., -5., None, 0.]
        for observations in ([], [yield_sign], [circle], [yield_sign, circle], [yield_sign, circle, circle]):
            with self.subTest(observations=observations), \
                    mock.patch.object(plstock, "ring_entries", return_value=[anchor]), \
                    mock.patch.object(plsigns, "tile_rows", return_value=observations), \
                    mock.patch.object(plsigns, "ON", True):
                placed = []
                props = [["giveway", 3., -4., 0., 0., 1., 3., 0.]]
                for box in ((-10., -20., 20., 0.), (-10., 0., 20., 20.)):
                    self.assertFalse(plsigns.road_layer(self.frame, box, [], self.ground, None, props, placed))
                self.assertEqual([groups[r[0]] for r in placed], [plstock.POST])
                near = plstock.Nearby(placed)
                signs = np.array([[3, -4, 0, 1, self.rules.index(role), 0, 0, 0, 1, i, 0]
                                  for i, role in enumerate(("mand.roundabout", "prio.give_way", "warn.roundabout"))],
                                 dtype=float)
                with mock.patch.object(roadsigns, "place", return_value=signs):
                    mesh = roadsigns.build_tile(None, self.frame, 0, 0, self.ground, None, country="PL", pl=near)
                self.assertEqual(set(mesh[3]), {"pl_a_8", "bne_cable_steel"})

    def test_circle_snapped_to_ring_matches_its_arm_and_keeps_other_directions(self):
        groups = guardrails.polish_groups()
        entries = [[None, -2.7, -7., None, 17.], [None, -13., 26., None, 174.]]
        def row(code, x, y, yaw):
            return [groups.index(plsigns.group(code)), x, y, 0., yaw]
        observed = [row("C-12", 0., 0., -28.), row("A-7", 0.3, 0., -28.), row("A-7", 0., 0., 150.)]
        layout = plstock.roundabout_layout(entries, observed, self.frame, self.ground)
        self.assertCountEqual([groups[r[0]] for r in layout.rows], [plstock.POST, plstock.POST, "pl_a_7"])
        self.assertIn((-2.7, -7.), [tuple(r[1:3]) for r in layout.rows])
        stop = row("B-20", -2.7, -7., 17.)
        layout = plstock.roundabout_layout(entries[:1], [stop], self.frame, self.ground)
        self.assertCountEqual([groups[r[0]] for r in layout.rows], ["pl_c_12", "pl_b_20"])

    def test_serialized_post_basis(self):
        import json
        layout = plstock.roundabout_layout([[None, 0., 0., 2., 17.]], [], self.frame, None)
        self.assertEqual(json.dumps(layout.rows, separators=(",", ":")).encode(),
                         b"[[144,0.0,0.0,2.0,17.0,0.0,3.6,0.0,0.956305,0.292372,0.0,"
                         b"-0.292372,0.956305,0.0,0.0,0.0,1.0]]")

    def test_combined_model_contains_one_post_and_separated_fronts(self):
        directory = Path(__file__).resolve().parents[2] / "mod/beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/pl_signs"
        def geometry(name):
            mesh = ET.parse(directory / (name + "_plate.dae")).find(".//{*}mesh")
            source = mesh.find("{*}vertices/{*}input").get("source")[1:]
            positions = np.fromstring(mesh.find(f"{{*}}source[@id='{source}']/{{*}}float_array").text, sep=" ").reshape(-1, 3)
            return {t.get("material"): positions[np.fromstring(t.find("{*}p").text, dtype=int, sep=" ")]
                    for t in mesh.findall("{*}triangles")}
        parts = geometry(plstock.POST)
        self.assertGreater(parts["pl_a_7-mat"][:, 2].min(), parts["pl_c_12-mat"][:, 2].max())
        steel = "bne_cable_steel-mat"
        for group in ("pl_a_7", "pl_c_12"):
            single = geometry(group)
            np.testing.assert_allclose(parts[group+"-mat"], single[group+"-mat"] + [0, 0, .85 if group=="pl_a_7" else 0],
                                       atol=1e-5)
            self.assertEqual(sum(parts[steel][:, 2] < 0), sum(single[steel][:, 2] < 0))

    def test_cell_bounds_keep_crossing_roads_and_refresh_after_lane_updates(self):
        feats = SimpleNamespace()
        def segment(x, y):
            return (None, np.array([[x-100, y], [x+100, y]]), [3., 0], [], [], [], None)
        raw = {"crossing": segment(0, 0), "distant": segment(0, 500)}
        window = (-5., -5., 5., 5.)
        self.assertEqual([r[0] for r in plstock.roads_in_window(feats, raw, window)], ["crossing"])
        cached = feats._pl_road_bounds
        self.assertEqual([r[0] for r in plstock.roads_in_window(feats, raw, window)], ["crossing"])
        self.assertIs(feats._pl_road_bounds, cached)
        changed = {"new road": segment(0, 10)}
        self.assertEqual([r[0] for r in plstock.roads_in_window(feats, changed, window)], ["new road"])

    def test_elevation_sampled_once_for_visible_posts_and_skipped_for_matching(self):
        entries = [[None, 0., 0., None, 0.], [None, 45., 30., None, 90.]]
        ground = mock.Mock(side_effect=lambda lat, lon: np.full_like(lat, 150.))
        layout = plstock.roundabout_layout(entries, [], self.frame, ground)
        self.assertEqual(len(layout.rows), 2)
        ground.assert_called_once()
        self.assertEqual(len(ground.call_args.args[0]), 2)
        with mock.patch.object(plstock, "ring_entries", return_value=entries), \
                mock.patch.object(plsigns, "tile_rows", return_value=[]):
            index = plstock.post_layout(None, self.frame, (-20., -20., 60., 60.), None, None, False, False)
        ground.assert_called_once()
        self.assertTrue(index.matched("C-12", 0., 0., 0.))

    def test_empty_or_failed_survey_keeps_generated_junction_sign(self):
        box = (-10., -10., 10., 10.)
        stock = [["giveway", 3., 5., 2., 0., 1., 3., 0.]]
        for effect in (lambda *a: [], OSError("offline")):
            with mock.patch.object(plsigns, "ON", True), mock.patch.object(plsigns, "tile_rows", side_effect=effect):
                measured = []
                rendered = plsigns.road_layer(self.frame, box, [], self.ground, None, stock, measured)
                self.assertEqual([r[0] for r in rendered], ["pl_a_7"])
                self.assertFalse(measured)
        with mock.patch.object(plsigns, "ON", True), mock.patch.object(plsigns, "signature", side_effect=AssertionError):
            self.assertEqual(plsigns.cache_parts(self.frame, box, rsigns=False), ())

    def test_variants_of_one_limit_do_not_override_the_osm_value(self):
        for first, other, separate in (("B-16-3.1m", "B-16-3.5m", "B-18-3.5t"),
                                       ("B-5-12t", "B-5", "B-7-5t"),
                                       ("B-34-40", "B-34-50", "B-33-40"),
                                       ("B-43-30", "B-43-40", "B-44-30")):
            near = plstock.Nearby([[plsigns.group(first), 3., 5., 0., 0.]])
            self.assertTrue(near.matched(other, 3., 6., 0.))
            self.assertFalse(near.matched(other, 3., 6., 180.))
            self.assertFalse(near.matched(separate, 3., 6., 0.))

    def test_no_token_places_local_signs_and_fills_only_missing_approaches(self):
        box = (-20., -20., 20., 20.)
        props = [["giveway", 4., 5., 2., yaw, 1., 3., 0.] for yaw in (0., 180.)]
        road = ("way", SimpleNamespace(width=6., oneway=False), np.array([[0., -50.], [0., 50.]]), 0.)
        lat, lon, _ = self.frame.enu_to_geodetic(4., 5., 0.)
        local = {plsigns.cell(lon, lat): [(lon, lat, "B-20", 180.), (lon, lat, "B-16-3.5m", None)]}
        md = SimpleNamespace(highway_signs=None, cache_dir="cache", fetcher=object())
        with (mock.patch.object(plsigns, "ON", True), mock.patch.object(plsigns.plmapillary, "token", return_value=""),
              mock.patch.object(plsigns, "index", return_value=local),
              mock.patch.object(plsigns.plmapillary, "snapshot", side_effect=AssertionError("Mapillary disabled"))):
            measured = []
            rows = plsigns.road_layer(self.frame, box, [road], self.ground, md, props, measured)
            self.assertCountEqual([guardrails.polish_groups()[r[0]] for r in measured], ["pl_b_20", "pl_b_16_3_5m"])
            self.assertEqual([(r[0], r[4]) for r in rows], [("pl_a_7", 180.)])
            self.assertEqual(plsigns.cache_parts(self.frame, box, md=md)[0][-1], "local")
