"""Road surface v3 phase S2 (roadsurf3.py, earthfast.lane_surface / cut_lines): the ground surface's kernel on small
synthetic cases (strips tiling the road, tapers without a step, the weld onto a road's row, the markings' kinds, the
folds left out, the cut of the tile's own lines with their dash phase). The real-place seam case is test_seamprobe's
(fixtures/seamprobe_v3s2_*.npz, tools/probes/surfprobe.py --fixture)."""
import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

import fast  # noqa: E402
import roadsurf3  # noqa: E402

HAVE = fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= roadsurf3.SURF_VERSION


def quintic(u):
    u = np.clip(u, 0.0, 1.0)
    return u ** 3 * (10 - 15 * u + 6 * u * u)


def piece(n=51, x0=0.0, kinds=(1, 1, 4), widths=None, step=2.0):
    """One straight piece along +x from x0: rows every step m, boundaries from y = 5 down by each strip's width(s)."""
    s = x0 + np.arange(n) * step
    rows = np.c_[s, s, np.zeros(n)]
    nb = len(kinds) + 1
    t = np.zeros((n, nb))
    t[:, 0] = 5.0
    for k in range(len(kinds)):
        w = widths[k](s - x0) if widths is not None and widths[k] is not None else np.full(n, 3.5)
        t[:, k + 1] = t[:, k] - w
    return rows, t


def inputs(pieces, roads=(), structs=(), shoulders=(1.0, 1.0), country="US"):
    rows = [p[0] for p in pieces]
    ts = [p[1] for p in pieces]
    kinds = [list(p[2]) for p in pieces]
    rxy = [np.asarray(r[0], np.float64) for r in roads]
    sxy = [np.asarray(r[0], np.float64) for r in structs]
    offs = lambda parts: np.r_[0, np.cumsum([len(p) for p in parts])].astype(np.int64)  # noqa: E731
    return {"rows": np.concatenate(rows), "row_off": offs(rows),
            "t": np.concatenate([t.reshape(-1) for t in ts]),
            "t_off": np.r_[0, np.cumsum([t.size for t in ts])].astype(np.int64),
            "kinds": np.asarray(sum(kinds, []), np.int64), "k_off": np.r_[0, np.cumsum([len(k) for k in kinds])],
            "pmeta": np.array([[shoulders[0], shoulders[1], 3.5]] * len(pieces), np.float64),
            "rxy": np.concatenate(rxy) if rxy else np.zeros((0, 2)), "r_off": offs(rxy),
            "r_hw": np.array([r[1] for r in roads], np.float64), "r_oneway": np.array([True] * len(roads), bool),
            "sxy": np.concatenate(sxy) if sxy else np.zeros((0, 2)), "s_off": offs(sxy),
            "s_hw": np.array([r[1] for r in structs], np.float64),
            "box": np.array([-1e5, -1e5, 1e5, 1e5]), "params": roadsurf3.params(country)}


def areas(got):
    v, t = got["mesh"]["v"], got["mesh"]["tri"]
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    return ((b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])) / 2.0


@unittest.skipUnless(HAVE, "earthfast >= 550 needed")
class Kernel(unittest.TestCase):
    def test_strips_tile_the_road(self):
        # two lanes and an added lane tapering in over 100 m (quintic), shoulders 1 m: every triangle turned up, the
        # area the strips' (no overlap, no gap)
        rows, t = piece(kinds=(1, 1, 4), widths=(None, None, lambda s: 3.5 * quintic(s / 100.0)))
        got = roadsurf3.run_kernel(inputs([(rows, t, (1, 1, 4))]))
        self.assertEqual(got["kept"], [0])
        ar = areas(got)
        self.assertTrue((ar > 0).all())
        self.assertAlmostEqual(float(ar.sum()), 100.0 * (2 + 7.0) + 100.0 * 1.75, delta=1.0)
        kinds = {name for name, *_ in got["lines"]}
        self.assertTrue({"edge", "edge_left", "lane", "exit"} <= kinds, kinds)
        # the added lane's exit dashes start where it is LINE_W_MIN of a lane wide, never in the taper's thin start
        ex = [xy for name, xy, *_ in got["lines"] if name == "exit"]
        w_at = 3.5 * quintic(min(float(xy[0, 0]) for xy in ex) / 100.0)
        self.assertGreaterEqual(w_at, roadsurf3.LINE_W_MIN * 3.5 - 0.3)

    def test_grading_uses_both_welded_edges_of_an_asymmetric_taper(self):
        rows, bounds = piece(widths=(None, None, lambda s: 3.5 * quintic(s / 100.)))
        inp = inputs([(rows, bounds, (1, 1, 4))])
        full = roadsurf3.run_kernel(inp)
        edges = roadsurf3.run_kernel(inp, outlines_only=True)
        np.testing.assert_array_equal(edges["outlines"][0], full["outlines"][0])
        self.assertEqual(len(edges["mesh"]["tri"]), 0)
        for line in (rows[:, 1:], rows[::-1, 1:]):
            section = fast._ef.surface_grade_sections(line, edges["outlines"])
            index = np.argsort(section[:, 0])
            centre, half = section[index, 1], section[index, 2]
            np.testing.assert_allclose(centre + half, bounds[:, 0] + 1.)
            np.testing.assert_allclose(centre - half, bounds[:, -1] - 1.)

    def test_weld_onto_road_rows(self):
        # a road along y = 1.4 (half width 4.0) through a piece from x = 20 to 120: the road is cut at both end rows,
        # and the piece's end rows ARE the road's cut rows (the same points: a shared row, no gap or overlap)
        rows, t = piece(x0=20.0, kinds=(1, 1))
        road = (np.array([[-50.0, 1.4], [200.0, 1.4]]), 4.0)
        got = roadsurf3.run_kernel(inputs([(rows, t, (1, 1))], roads=[road]))
        st = got["status"][0]
        self.assertIn("weld_lo:road1", st["flags"])
        self.assertIn("weld_hi:road1", st["flags"])
        v, owner, tri = got["mesh"]["v"], got["mesh"]["owner"], got["mesh"]["tri"]
        for x in (20.0, 120.0):
            for y in (5.4, -2.6):
                hit = np.flatnonzero((np.abs(v[:, 0] - x) < 1e-9) & (np.abs(v[:, 1] - y) < 1e-9))
                users = {int(owner[k]) for k in range(len(tri)) if np.isin(tri[k], hit).any()}
                self.assertEqual(users, {0, -1}, (x, y, users))
        # the road strip has nothing between the cuts
        mid = v[tri[owner == -1]].mean(axis=1)
        self.assertFalse(((mid[:, 0] > 21.0) & (mid[:, 0] < 119.0)).any())
        # no width step: the welded ends ease over at least BLEND_MIN_M
        self.assertLessEqual(st["lane_rate"], 0.06)

    def test_short_taper_carries_the_weld_shift_through_the_lanes(self):
        # A 12 m remnant of a longer add-lane taper. Two 1.5 m welds used to return the entire
        # carriageway to the old axis at 6 m, even though neither road went there.
        rows, t = piece(n=7, widths=(None, None, lambda s: 3.5 * quintic((s + 40.) / 120.)))
        x = rows[:, 1]
        for lo, hi in ((1.5, 1.5), (1.5, .5), (-.5, -1.5), (1.5, None)):
            with self.subTest(lo=lo, hi=hi):
                roads = []
                for i, shift, ends in ((0, lo, (-20., 1.)), (-1, hi, (11., 32.))):
                    if shift is not None:
                        y = (t[i, 0] + t[i, -1]) / 2. + shift
                        roads.append((np.array([[v, y] for v in ends]), (t[i, 0] - t[i, -1]) / 2. + 1.))
                got = roadsurf3.run_kernel(inputs([(rows, t, (1, 1, 4))], roads))
                lines = {name: xy for name, xy, *_ in got["lines"]}
                shift = lines["edge_left"][:, 1] - t[:, 0]
                end = 0. if hi is None else hi
                np.testing.assert_allclose(shift[[0, -1]], [lo, end], atol=1e-9)
                self.assertLessEqual(np.ptp(shift), abs(end - lo) + 1e-9)
                self.assertLessEqual(np.abs(np.diff(shift) / np.diff(x)).max(), 2. * abs(end - lo) / 12. + 1e-9)
                # The taper itself has not changed. Both edge lines and the through divider still
                # lie on the corresponding lane boundaries of the emitted triangles.
                mesh = got["mesh"]
                vertices = mesh["v"][np.unique(mesh["tri"][mesh["owner"] == 0])]
                for name, k in (("edge_left", 0), ("lane", 1), ("edge", -1)):
                    xy = lines[name]
                    np.testing.assert_allclose(xy, np.c_[x, t[:, k] + shift], atol=1e-9)
                    for q in xy:
                        self.assertTrue((np.abs(vertices - q).max(axis=1) < .00051).any(), (name, q))
                self.assertTrue((areas(got) > 0).all())

    def test_tight_inside_shoulder_does_not_fold_between_welds(self):
        # The inside shoulder just fits around this corner. Carrying another 1.5 m through
        # the turn would put the next inside edge behind the previous one.
        rows, t = piece(n=13, kinds=(1, 1))
        direction = np.array([45., 28.]) / 53.
        normal = np.array([-direction[1], direction[0]])
        rows[7:, 1:] = rows[6, 1:] + (rows[7:, :1] - rows[6, 0]) * direction
        end = rows[-1, 1:] + 3. * normal
        roads = [(np.array([[-20., 3.], [1., 3.]]), 4.5),
                 (np.array([end - direction, end + 20. * direction]), 4.5)]
        got = roadsurf3.run_kernel(inputs([(rows, t, (1, 1))], roads))
        inside = got["outlines"][0][:len(rows)]
        np.testing.assert_allclose(inside[0], [0., 7.5], atol=1e-9)
        np.testing.assert_allclose(inside[-1], end + 4.5 * normal, atol=1e-9)
        forward = (np.diff(inside, axis=0) * np.diff(rows[:, 1:], axis=0)).sum(axis=1)
        self.assertTrue((forward > 0.).all(), forward)

    def test_long_welds_leave_the_mapped_middle_alone(self):
        rows, t = piece(n=151, kinds=(1, 1))
        road = (np.array([[-20., 3.], [320., 3.]]), 4.5)
        got = roadsurf3.run_kernel(inputs([(rows, t, (1, 1))], [road]))
        edge, = [xy for name, xy, *_ in got["lines"] if name == "edge_left"]
        np.testing.assert_array_equal(edge[:, 0], rows[:, 1])
        np.testing.assert_allclose(edge[[0, -1], 1], 6.5)
        np.testing.assert_array_equal(edge[50:101, 1], t[50:101, 0])

    def test_gore_lines_and_chevrons(self):
        # through, gore opening to 4 m, branch: channelizing lines where it is wide, chevrons in it (US), hatching
        # elsewhere
        g = lambda s: 4.0 * quintic(s / 100.0)  # noqa: E731
        rows, t = piece(kinds=(1, 2, 3), widths=(None, g, None))
        got = roadsurf3.run_kernel(inputs([(rows, t, (1, 2, 3))]))
        names = [name for name, *_ in got["lines"]]
        self.assertIn("channel", names)
        self.assertGreater(names.count("stripe"), 4)
        got_eu = roadsurf3.run_kernel(inputs([(rows, t, (1, 2, 3))], country="DE"))
        self.assertGreater([n for n, *_ in got_eu["lines"]].count("stripe"), 0)
        # before the gore opens the through / branch boundary is one exit line, not two channel lines
        ex = [xy for name, xy, *_ in got["lines"] if name == "exit"]
        self.assertTrue(ex and min(float(xy[0, 0]) for xy in ex) < 30.0)

    def test_earlier_piece_trims_and_welds(self):
        # two overlapping pieces on one road: the second keeps its rows outside the first and its end lies on the
        # first's end row
        r1, t1 = piece(n=51, x0=0.0, kinds=(1, 1))
        r2, t2 = piece(n=51, x0=60.0, kinds=(1, 1))
        got = roadsurf3.run_kernel(inputs([(r1, t1, (1, 1)), (r2, t2, (1, 1))]))
        st = {s["piece"]: s for s in got["status"]}
        self.assertTrue(st[1]["kept"])
        self.assertIn("weld_lo:piece", st[1]["flags"])
        self.assertAlmostEqual(float(sum(areas(got))), 160.0 * 9.0, delta=1.0)      # (0 .. 160 m once)

    def test_structure_trims(self):
        rows, t = piece(kinds=(1, 1))
        deck = (np.array([[60.0, 1.5], [200.0, 1.5]]), 6.0)
        got = roadsurf3.run_kernel(inputs([(rows, t, (1, 1))], structs=[deck]))
        st = got["status"][0]
        self.assertIn("trim_hi:structure", st["flags"])
        self.assertTrue(any(f.startswith("deck_hi:") for f in st["flags"]), st["flags"])
        self.assertLess(float(got["mesh"]["v"][:, 0].max()), 61.0)

    def test_folds_left_out(self):
        # a road bending back hard: no triangle turned over (roadmesh._keep_up's rule)
        th = np.linspace(0.0, np.pi * 0.9, 40)
        line = np.c_[6.0 * np.cos(th), 6.0 * np.sin(th)]
        got = roadsurf3.run_kernel(inputs([piece(n=3, x0=500.0, kinds=(1,))[0:2] + ((1,),)], roads=[(line, 7.0)]))
        self.assertTrue((areas(got) > 0).all())

    def test_deterministic(self):
        rows, t = piece(kinds=(1, 1, 4), widths=(None, None, lambda s: 3.5 * quintic(s / 100.0)))
        road = (np.array([[-50.0, 1.4], [300.0, 1.4]]), 6.0)
        a = roadsurf3.run_kernel(inputs([(rows, t, (1, 1, 4))], roads=[road]))
        b = roadsurf3.run_kernel(inputs([(rows, t, (1, 1, 4))], roads=[road]))
        self.assertEqual(a["mesh"]["v"].tobytes(), b["mesh"]["v"].tobytes())
        self.assertEqual(a["mesh"]["tri"].tobytes(), b["mesh"]["tri"].tobytes())


@unittest.skipUnless(HAVE, "earthfast >= 550 needed")
class Cuts(unittest.TestCase):
    def test_cut_lines_and_phase(self):
        poly = np.array([[10.0, -5.0], [20.0, -5.0], [20.0, 5.0], [10.0, 5.0]])
        line = {"m": "line_white", "w": 0.15, "n": [[0.0, 0.0, 0.0], [30.0, 0.0, 0.0]], "dash": (3.0, 9.0), "phase": 1.0}
        edge = {"m": "ECA_road_edge_dirt", "w": 1.6, "layer": "edge", "n": [[0.0, 6.0, 0.0], [30.0, 6.0, 0.0]]}
        deck = {"m": "line_white", "w": 0.15, "deck": True, "n": [[0.0, 0.0, 9.0], [30.0, 0.0, 9.0]]}
        wide = np.array([[10.0, -8.0], [20.0, -8.0], [20.0, 8.0], [10.0, 8.0]])
        out = roadsurf3.cut_chunks([line, edge, deck], [poly], [wide], roadsurf3._is_edge)
        lines = [c for c in out if c["m"] == "line_white" and not c.get("deck")]
        self.assertEqual(len(lines), 2)
        a, b = sorted(lines, key=lambda c: c["n"][0][0])
        self.assertAlmostEqual(a["n"][-1][0], 10.0)
        self.assertAlmostEqual(b["n"][0][0], 20.0)
        self.assertAlmostEqual(b["phase"], 1.0 + 20.0)          # (the dash cycle goes on from the line's start)
        self.assertEqual(len([c for c in out if c["m"] == "ECA_road_edge_dirt"]), 2)    # (the wide polygon cuts it)
        self.assertIn(deck, out)


class BuildFaults(unittest.TestCase):
    def test_terrain_pavement_only_replaces_urban_paved_bases(self):
        import roads
        city = roads.Spec(9., "paved", True, "trunk", False)
        signs = np.array([-1, -2])
        got = {"pieces": [], "roads": [(None, city), (None, city._replace(urban=False))],
               "lines": [], "kept": [], "outlines": [],
               "mesh": {"v": np.array([[0., 0.], [2., 0.], [0., 2.], [2., 2.]]),
                        "tri": np.array([[0, 1, 2], [1, 3, 2]]), "uv": np.zeros((4, 2)),
                        "owner": signs, "kind": np.ones(2)}}
        box = (-10, -10, 10, 10)
        def base(painted):
            return np.concatenate([c["xy"][c["T"]] for c in roadsurf3.surface_chunks(
                got, box, "CA", 0., terrain_pavement=painted) if c["layer"] == "base"])
        self.assertEqual(len(base(False)), 2)
        np.testing.assert_array_equal(base(True), base(False)[1:])

    def test_kerbed_street_beyond_urban_land_cover_uses_terrain(self):
        import roads
        divided = roads.Spec(10., "paved", False, "trunk", True)._replace(kmh=70., median=20.)
        slip = divided._replace(kmh=None, median=None, link=True, sides=(-1,))
        for spec in (divided, slip):
            self.assertTrue(roadsurf3._painted_street_surface(spec))
            self.assertTrue(roadsurf3.replaces_ground_paint(spec))
        for spec in (divided._replace(kmh=100.), divided._replace(median=80.), slip._replace(sides=()),
                     divided._replace(cls="motorway")):
            self.assertFalse(roadsurf3._painted_street_surface(spec))

    def test_mapped_signal_at_far_link_end_uses_painted_pavement(self):
        import geodesy
        import roads
        link = roads.Spec(10., "paved", False, "trunk", True)._replace(link=True, sides=())
        specs = [link, link, link._replace(cls="motorway")]
        lines = np.array([[0., 0.], [1000., 0.], [0., 60.], [1000., 60.], [0., 0.], [1000., 0.]])
        got = {"roads": list(enumerate(specs)), "mesh": {"owner": np.array([-1, -2, -3, 0])},
               "inputs": {"r_off": np.array([0, 2, 4, 6]), "rxy": lines}}
        frame = geodesy.EnuFrame(45., -90.)
        far_cells = roadsurf3._cells_of(frame, (970., -30., 1030., 30.))
        def mapped(keys):
            self.assertTrue(set(far_cells).issubset(keys))
            return np.array([[1000., 7.]])
        self.assertEqual(roadsurf3._signalled_link_owners(frame, got, mapped), {-1})
        self.assertFalse(roadsurf3._signalled_link_owners(frame, got, lambda _: None))

    def test_surface_cache_generation(self):
        import revisit
        self.assertEqual(revisit.keyed_value("BNE_ROADSURF_V3", "off"), "BNE_ROADSURF_V3=off")
        self.assertNotEqual(revisit.keyed_value("BNE_ROADSURF_V3", "surface"), "BNE_ROADSURF_V3=surface@v9")

    def test_old_generations_cannot_supply_closed_slabs(self):
        from unittest.mock import patch
        import lanegraph
        import shells
        from test_ground_rules import _keys

        with patch.object(shells, "ON", False), patch.object(lanegraph, "MODE", "off"):
            default = _keys()
        for closed, mode in [(True, "off"), (False, "surface")]:
            with patch.object(shells, "ON", closed), patch.object(lanegraph, "MODE", mode):
                content, skin, fixed_content_skin, rules = _keys()
                self.assertNotEqual(content, default[0])
                self.assertNotEqual(skin, default[1])
                self.assertEqual((fixed_content_skin, rules), default[2:])

    def test_equal_deck_bounds_with_different_geometry_replace_the_collider(self):
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch
        import blockworker
        import geotiles
        import lanegraph
        import shells

        tile = geotiles.geobox(*geotiles.tile_of(45.56515, -62.64587))
        vertices = np.array([[0., 0., 0.], [5., 0., 0.], [5., 2., 0.], [0., 2., 0.]])
        parts = SimpleNamespace(chunks=[], ctx=[], walks_raw=[], bld=None, props=[], wires=[], park=[],
                                tmesh=None, fuel=[], rmesh=None, guardrail_rows=[], garage_sound=[], wells=[])
        with tempfile.TemporaryDirectory() as directory, patch.object(blockworker, "_geo_inputs", {}):
            def write(indices):
                parts.dmesh = (vertices, np.array(indices), vertices[:, :2], ["asphalt"], np.zeros(2, np.int64))
                return blockworker._write_geo_content(directory, "/test", tile, parts)[2]["h"]

            for closed, surface in [(False, "surface"), (True, "off")]:
                with self.subTest(closed=closed, surface=surface), patch.object(shells, "ON", closed), \
                        patch.object(lanegraph, "MODE", surface):
                    first = write([[0, 1, 2], [0, 2, 3]])
                    second = write([[0, 1, 3], [1, 2, 3]])
                    self.assertNotEqual(first, second)
                    self.assertEqual(second, write([[0, 1, 3], [1, 2, 3]]))

    def test_fallback_marks_the_active_tile_short(self):
        from unittest.mock import patch
        import revisit
        for stage in ("tile_surface", "cut_chunks", "surface_chunks"):
            chunks = [{"m": "asphalt", "_v3_fallback": True}]
            with self.subTest(stage=stage), revisit.scope() as tile:
                with patch.object(roadsurf3, "tile_surface", return_value={"cut": [], "cut_wide": []}), \
                        patch.object(roadsurf3, stage, side_effect=RuntimeError("injected")):
                    self.assertIs(roadsurf3.apply(None, None, chunks, None), chunks)
                self.assertEqual(chunks, [{"m": "asphalt"}])
                self.assertFalse(tile.kept_until()[0])

    def test_geo_skin_retries_short_content_and_propagates_the_fault(self):
        import os
        import pickle
        import tempfile
        import blockworker
        import revisit
        key = "v3_skin_fault"
        self.addCleanup(blockworker._geo_inputs.pop, key, None)
        with tempfile.TemporaryDirectory() as out:
            path = os.path.join(out, blockworker.geo_names(key)["inputs"])
            def write(short):
                blockworker._write_bytes(path, pickle.dumps({"surface_short": short}))
            write(True)
            with revisit.scope() as skin:
                self.assertTrue(blockworker._skin_inputs(key, out, lambda: None)["surface_short"])
            self.assertFalse(skin.kept_until()[0])
            with revisit.scope() as retry:
                self.assertFalse(blockworker._skin_inputs(key, out, lambda: write(False))["surface_short"])
            self.assertTrue(retry.complete)

    def test_geo_skin_maps_the_mesh_to_the_anchor(self):
        import blockworker
        import geodesy
        import geotiles
        src, dst = geodesy.EnuFrame(39.25, -76.64), geodesy.EnuFrame(39.26, -76.63)
        xy = np.array([[0., 0.], [5., 0.], [0., 5.]])
        c = {"n": [], "tri": True, "xy": xy, "T": np.array([[0, 1, 2]]), "uv": xy / 5}
        mapped, = blockworker._map_chunks(src, dst, [c])
        np.testing.assert_array_equal(mapped["xy"], geotiles.world_xy_map(src, dst, xy))
        np.testing.assert_array_equal(mapped["uv"], c["uv"])
        np.testing.assert_array_equal(mapped["T"], c["T"])

    def test_lane_revision_changes_during_graph_build(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import mapcells
        import revisit
        home = mapcells.CellKey(14, 3000, 6001)
        feature = SimpleNamespace(_road_revision=0)
        def build(key, cell, memo, read_cells, events_only):
            read_cells.append(key)
            cell(key)._road_revision += 1
            return {}
        with patch.object(roadsurf3.lanegraph, "cell_lanes", side_effect=build) as graph:
            for _ in range(2):
                with revisit.scope() as tile:
                    roadsurf3._cell_lanes(home, lambda _: feature, {})
                self.assertFalse(tile.complete)
            self.assertEqual(graph.call_count, 2)

    def test_dependency_outside_the_home_rings(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import mapcells
        home, copy = mapcells.CellKey(14, 3000, 6000), mapcells.CellKey(14, 3004, 6000)
        f = SimpleNamespace(_road_revision=0)
        def read(key, cell, memo, read_cells, events_only):
            read_cells.extend((home, copy))
            return cell(copy)._road_revision
        with patch.object(roadsurf3.lanegraph, "cell_lanes", side_effect=read) as build:
            def get():
                return roadsurf3._cell_lanes(home, lambda k: f if k == copy else None, {})
            self.assertEqual(get(), 0)
            self.assertEqual(get(), 0)
            f._road_revision += 1
            self.assertEqual(get(), 1)
            self.assertEqual(build.call_count, 2)


@unittest.skipUnless(HAVE, "earthfast 550")
class SurfacePartition(unittest.TestCase):
    def test_overwidth_carriageways_share_a_boundary(self):
        rows, bounds = piece(n=3, x0=500.0, kinds=(1,))
        roads = [(np.array([[0., y], [20., y]]), hw) for y, hw in ((0., 6.), (8., 4.))]
        g = roadsurf3.run_kernel(inputs([(rows, bounds, (1,))], roads=roads))
        mesh = g["mesh"]
        for n, expected in enumerate((6. + 4.8, 4. + 3.2)):
            inside = mesh["owner"] == -1-n
            self.assertAlmostEqual(areas(g)[inside].sum(), 20.*expected, places=7)
        self.assertAlmostEqual(mesh["v"][mesh["tri"][mesh["owner"] == -1], 1].max(), 4.8)

    def test_parallel_carriageway_beside_an_event_keeps_its_lanes(self):
        # tq391 (I-270 local / express at study-express): a lane event on the express carriageway (outline y -3 .. 6,
        # x 0 .. 100), its main line through it; the local carriageway (half width 5) runs beside it, its line 3 m
        # outside the piece's edge (within ROAD_CLEAR x its half width) but never on the piece. Its lanes stay
        # (trimmed at the piece's edge: no double surface); a ramp that leaves the main line inside the piece and
        # runs beside it is still left out there (the piece's lanes are its own: no doubled band).
        rows, bounds = piece(kinds=(1, 1))
        base = [(np.array([[-100., 1.5], [200., 1.5]]), 4.5),                  # the express main line
                (np.array([[-100., -6.], [200., -6.]]), 5.0)]                   # the local carriageway
        on = (np.array([[40., 8.5], [200., 8.5]]), 3.0)                         # the ramp's part beside the piece
        cases = {
            "one way": base + [(np.array([[30., 3.], [40., 8.5], [200., 8.5]]), 3.0)],
            "two ways": base + [(np.array([[30., 3.], [40., 8.5]]), 3.0), on],
            # (a third way where the two meet: a fork; and a bend over 45 degrees there: Codex r2)
            "fork": base + [(np.array([[30., 3.], [40., 8.5]]), 3.0), on, (np.array([[40., 8.5], [40., 60.]]), 3.0)],
            "bend": base + [(np.array([[36., 1.], [40., 8.5]]), 3.0), on],
            # (a connector far past the piece joining the ramp's end to the local carriageway's: the local lanes
            # stay the local road's, in every tile, whether it holds the connector or not; Codex r2)
            "far connector": base + [(np.array([[30., 3.], [40., 8.5]]), 3.0), on,
                                     (np.array([[200., 8.5], [230., 8.5], [245., 1.], [230., -6.], [200., -6.]]), 3.0)],
        }
        for name, roads in cases.items():
            with self.subTest(name):
                self._parallel_case(rows, bounds, roads)

    def _parallel_case(self, rows, bounds, roads):
        g = roadsurf3.run_kernel(inputs([(rows, bounds, (1, 1))], roads=roads))
        self.assertEqual(g["kept"], [0])
        v, tri, owner = g["mesh"]["v"], g["mesh"]["tri"], g["mesh"]["owner"]
        a, b, c = v[tri[:, 0]], v[tri[:, 1]], v[tri[:, 2]]

        def cover(x, y):
            d = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
            u = ((b[:, 0] - x) * (c[:, 1] - y) - (b[:, 1] - y) * (c[:, 0] - x)) / d
            w = ((c[:, 0] - x) * (a[:, 1] - y) - (c[:, 1] - y) * (a[:, 0] - x)) / d
            return owner[(u >= 0) & (w >= 0) & (1 - u - w >= 0)]

        for x in np.arange(5.37, 95., 7.3):
            for y in np.arange(-10.83, 11., 0.71):
                who = cover(x, y)
                self.assertLessEqual(len(who), 1, (x, y, who))            # one surface
                if y < -3.:
                    self.assertEqual(list(who), [-2], (x, y))            # the local lanes are there
                elif y < 6.:
                    self.assertEqual(list(who), [0], (x, y))             # the event's own
                elif x > 45.:
                    self.assertEqual(len(who), 0, (x, y, who))           # the ramp's mapped line: left out

    def test_ramp_meeting_the_piece_at_an_angle_keeps_its_lanes_up_to_the_piece(self):
        # tq391 (study-express B / D): a ramp whose line enters the piece through its side at an angle (not through an
        # end row) was cut square where its line entered the outline widened by ROAD_CLEAR x its half width: the
        # wedge of its own lanes between that cut and the piece's edge was left bare. The ramp's strip now goes on
        # until the piece holds its whole width (the partition trims it at the piece: one surface). Codex r1 / r2:
        # the same with the ramp mapped as two ways (split anywhere: on the widened outline, at a gentle bend, parts in
        # either order) and with another piece's end row (one that does not carry the ramp, as a neighbouring tile
        # may hold) crossing the ramp in the wedge. (A side merge closing in slower than 1:20, e.g. 1:25, keeps its
        # wedge: a documented residual, the price of leaving offset bands out.)
        main = (np.array([[-100., 1.5], [300., 1.5]]), 4.5)
        merge = np.array([[10., 30.], [70., 1.5]])
        u = (merge[1] - merge[0]) / np.hypot(*(merge[1] - merge[0]))
        lf = np.array([-u[1], u[0]])
        # (a piece along the ramp 20 m off it, its end row's extension crossing the ramp at x 60)
        end = merge[0] + u * (50. / u[0]) + lf * 20.
        s = np.arange(31) * 2.
        far_rows = np.c_[s, (end - u * (60. - s[:, None]))]
        far = (far_rows, np.tile([5., 1.5, -2.], (31, 1)), (1, 1))
        two = [np.array([[10., 30.], [57., 7.675]]), np.array([[57., 7.675], [70., 1.5]])]
        on_outline = [np.array([[10., 25.15], [50., 9.15]]), np.array([[50., 9.15], [70., 1.15]])]
        bend = [np.array([[10., 30.], [55., 8.6]]), np.array([[55., 8.6], [70., 1.]])]
        cases = {"merge": ([merge], [], False),
                 "diverge": ([np.array([[35., 1.5], [95., 30.]])], [], False),
                 "two ways": (two, [], False),
                 "two ways, reversed order": (two[::-1], [], False),
                 "split on the widened outline": (on_outline, [], False),
                 "gentle bend at the split": (bend, [], False),
                 "far piece": ([merge], [far], False)}
        for name, (parts, extra, _) in cases.items():
            with self.subTest(name):
                rows, bounds = piece(n=51, kinds=(1, 1))                       # outline y -3 .. 6, x 0 .. 100
                g = roadsurf3.run_kernel(inputs([(rows, bounds, (1, 1))] + extra,
                                                roads=[main] + [(p, 3.5) for p in parts]))
                self.assertEqual(g["kept"], list(range(1 + len(extra))))
                v, tri, owner = g["mesh"]["v"], g["mesh"]["tri"], g["mesh"]["owner"]
                a, b, c = v[tri[:, 0]], v[tri[:, 1]], v[tri[:, 2]]
                d = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])

                def cover(x, y):
                    u_ = ((b[:, 0] - x) * (c[:, 1] - y) - (b[:, 1] - y) * (c[:, 0] - x)) / d
                    w = ((c[:, 0] - x) * (a[:, 1] - y) - (c[:, 1] - y) * (a[:, 0] - x)) / d
                    return owner[(u_ >= 0) & (w >= 0) & (1 - u_ - w >= 0)]

                bare = []
                for p0, p1 in [(p[k], p[k + 1]) for p in parts for k in range(len(p) - 1)]:
                    along = (p1 - p0) / np.hypot(*(p1 - p0))
                    nrm = np.array([-along[1], along[0]])
                    for st in np.arange(0.37, np.hypot(*(p1 - p0)) - 0.3, 0.83):
                        for o in np.arange(-3.3, 3.31, 0.41):
                            x, y = p0 + along * st + nrm * o
                            who = cover(x, y)
                            self.assertLessEqual(len(who), 1, (x, y, who))    # one surface
                            if y > 6.05 and len(who) == 0:
                                bare.append((round(x, 2), round(y, 2)))
                self.assertEqual(bare, [])                                # the ramp's lanes up to the piece

    def test_offset_ramp_band_split_into_ways_stays_out(self):
        # Codex r2: a ramp mapped offset beside the piece (its outer edge over 3 m off the piece, closing in at about
        # 0.02 m per m: a band, not an approach) and split into three ways is left out beside the piece, in either
        # input order, and takes no pavement from the parallel road beyond it.
        rows, bounds = piece(n=101, kinds=(1, 1))                              # outline y -3 .. 6, x 0 .. 200
        main = (np.array([[-100., 1.5], [300., 1.5]]), 4.5)
        side = (np.array([[-100., 14.5], [300., 14.5]]), 3.5)                 # the parallel road (11 .. 18)
        ramp = [np.array([[0., 9.8167], [40., 8.95]]), np.array([[40., 8.95], [160., 6.35]]),
                np.array([[160., 6.35], [190., 1.5]])]
        for name, parts in {"in order": ramp, "reversed": ramp[::-1]}.items():
            with self.subTest(name):
                roads = [main, side] + [(p, 3.5) for p in parts]
                g = roadsurf3.run_kernel(inputs([(rows, bounds, (1, 1))], roads=roads))
                m = g["mesh"]
                v, tri, owner = m["v"], m["tri"], m["owner"]
                ramp_tris = tri[owner <= -3]
                c = v[ramp_tris].mean(axis=1)
                beside = (c[:, 0] > 50.) & (c[:, 0] < 150.) & (c[:, 1] > 6.05)
                self.assertFalse(beside.any(), c[beside][:5])                 # the band: left out

    def test_ramp_taken_at_the_end_weld_stays_out_beside_the_piece(self):
        # a ramp that never enters the piece's outline but whose edges the branch run takes at the end weld is one
        # the piece carries: its mapped line beside the branch lane is left out (no doubled band)
        kinds = (1, 2, 3)
        rows, bounds = piece(kinds=kinds, widths=(None, lambda s: 4.*quintic(s/100.), None))
        roads = [(np.array([[80., 3.25], [250., 3.25]]), 2.75), (np.array([[80., -10.25], [250., -10.25]]), 2.75)]
        g = roadsurf3.run_kernel(inputs([(rows, bounds, kinds)], roads))
        m = g["mesh"]
        tri = m["tri"][m["owner"] == -2]
        a, b, c = (m["v"][tri[:, k]] for k in range(3))
        d = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])

        def on_ramp(x, y):
            u = ((b[:, 0] - x) * (c[:, 1] - y) - (b[:, 1] - y) * (c[:, 0] - x)) / d
            w = ((c[:, 0] - x) * (a[:, 1] - y) - (c[:, 1] - y) * (a[:, 0] - x)) / d
            return ((u >= 0) & (w >= 0) & (1 - u - w >= 0)).any()
        self.assertFalse(on_ramp(99.27, -10.17))        # beside the branch lane: the piece's
        self.assertTrue(on_ramp(200.13, -10.21))        # past the piece: the ramp is there

    def test_ramp_preserves_the_nose_and_rejoins_its_mapped_line(self):
        kinds = (1, 2, 3)
        rows, bounds = piece(kinds=kinds, widths=(None, lambda s: 4.*quintic(s/100.), None))
        roads = [(np.array([[80., y], [250., y]]), 2.75) for y in (3.25, -3.25)]
        g = roadsurf3.run_kernel(inputs([(rows, bounds, kinds)], roads))
        m = g["mesh"]
        def edges(owner, x):
            p = m["v"][np.unique(m["tri"][m["owner"] == owner])]
            return np.unique(p[p[:, 0] == x, 1])
        self.assertEqual(edges(-1, 100.)[0] - edges(-2, 100.)[-1], 4.)
        for x in (100., 130., 200., 250.):
            displacement = -3. * quintic(1. - (x - 100.) / 150.)
            np.testing.assert_allclose(edges(-2, x), np.array([-6., -.5]) + displacement, atol=.00051)

    def test_apron_and_terrain_coverage(self):
        rows, bounds = piece(n=3, x0=500.0, kinds=(1,))
        roads = [(np.array([end, [20., 20.]]), 3.) for end in ([0.,20.], [40.,20.], [20.,40.])]
        g = roadsurf3.run_kernel(inputs([(rows, bounds, (1,))], roads=roads))
        m = g["mesh"]
        self.assertTrue((m["kind"] == 5).any())
        geom = m["v"], m["tri"], np.zeros(len(m["tri"]), np.uint8)
        coverage = roadsurf3.paint_coverage(geom, geom[0], 41, 41, True)
        self.assertTrue((coverage[0, 20, :40] == 255).all())
        self.assertTrue((coverage[0, 20:40, 20] == 255).all())
        self.assertEqual(coverage[0, 5, 20], 0)

    def test_paint_uses_the_ground_mesh_built_from_cells(self):
        from types import SimpleNamespace
        from test_paintlist import FakeSurface
        from test_roads import FRAME, LAT, LON, features
        import mapcells
        road = features([[(-32., 0.), (32., 0.)]], ["motorway"])
        home = mapcells.cell_of(LAT, LON)
        def cell(key):
            return road if key == home else None
        surface = FakeSurface([road], [], [])
        surface.md = SimpleNamespace(has=lambda k, layer: True,
                                     cell=lambda k, **kw: SimpleNamespace(layers={"roads": cell(k)}))
        box = (-32., -32., 32., 32.)
        mesh = roadsurf3.tile_surface(FRAME, box, cell, surface.urban)["mesh"]
        xy, tris, concrete = roadsurf3.paint_geometry(surface, FRAME, box, None)
        self.assertGreater(len(tris), 0)
        self.assertEqual(xy.tobytes(), mesh["v"].tobytes())
        self.assertEqual(tris.tobytes(), mesh["tri"].tobytes())
        self.assertFalse(concrete.any())

    def test_terrain_painters_replace_the_previous_outline(self):
        from unittest.mock import patch
        from test_paintlist import FakeSurface
        from test_roads import FRAME, features
        import surface as sf

        # Move an event north of the mapped line. A motorway adopts its reconstructed
        # surface. A city trunk also keeps its ordinary, tapered carriageway underneath.
        xy = np.array([[-32., 12.], [32., 12.], [32., 20.], [-32., 20.]])
        geom = xy, np.array([[0, 1, 2], [0, 2, 3]], np.int64), np.zeros(2, np.uint8)
        photo = np.full((64, 64, 3), [20, 110, 30], np.uint8)
        north, east = np.mgrid[-32.:32., -32.:32.]
        lat, lon, _ = FRAME.enu_to_geodetic(east, north, 0.)
        idx = np.full((64, 64), sf.GRASS, np.uint8)
        for cls, retained in (("motorway", False), ("trunk", True)):
            with self.subTest(cls=cls):
                roads = features([[(-32., 0.), (32., 0.)]], [cls])
                surface = FakeSurface([roads], [], [])
                surface.md = object()
                surface.urban = lambda lat, lon: np.ones_like(lat, bool)
                with patch.object(roadsurf3, "ON", True), patch.object(roadsurf3, "paint_geometry", return_value=geom):
                    painted = sf.paint_square(photo, FRAME, -32, -32, 64, surface, simple=True)
                    mask = sf.road_mask(FRAME, -32, -32, 64, 64, surface, corners=False)
                    mat = sf.paint_roads(idx, lat, lon, [roads], 1., surface.urban, v3=(FRAME, surface))
                self.assertEqual(mask[16, 32], 255)
                self.assertEqual(mask[32, 32], 255 if retained else 0)
                self.assertFalse(np.array_equal(painted[16, 32], photo[16, 32]))
                self.assertEqual(np.array_equal(painted[32, 32], photo[32, 32]), not retained)
                self.assertEqual((mat[48, 32], mat[32, 32]), (sf.ASPHALT, sf.ASPHALT if retained else sf.GRASS))


if __name__ == "__main__":
    unittest.main()
