"""Merged source lane changes must agree in paint, physical width and navigation."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from test_roads import FRAME, flat, rules  # noqa: E402,F401  (first: it puts the server on the path)
import lanesections  # noqa: E402
import markings  # noqa: E402
import navgraph  # noqa: E402
import osmtags  # noqa: E402
import railtags  # noqa: E402
import roads  # noqa: E402
from test_roadlanes import highway  # noqa: E402
from test_lane_moves import painted  # noqa: E402
from test_roads import driving_side  # noqa: E402


def merged(reverse=False, left=False, bridge=False):
    f = highway([[(0, 0), (1000, 0)]], direction=-1 if reverse else 1,
                flags=[(0, "is_bridge")] if bridge else [])
    osmtags.join(f, {1: {"lanes": 3}})
    turn = "slight_left|none|none|none" if left else "none|none|none|slight_right"
    # Mirrored travel and geometry: source placement counts from travel-left.
    place = "middle_of:3" if left else "middle_of:2"
    a = np.empty(1, object)
    a[0] = [(0., .7, "1", {"lanes": "3"}), (.7, 1., "2", {
        "lanes": "4", "turn:lanes": turn, "placement": place})]
    f.attrs[railtags.LANE_PARTS] = a
    f.rules["connectors"] = rules([(0, "start", 0, 0), (0, "end", 1, 1)])
    f.rules["max_speed_kmh"] = rules([(0, 100, 0, .8), (0, 80, .8, 1)], "float")
    return f


def lane_offsets(f, i, spec, pts):
    """The mean lateral offsets of section i's lane separators (paint: extras with its lane tags)."""
    ex = roads.extras(spec, pts, -76., country="DE", osm=roads.lane_tags(f, i))
    return [(float(p[:, 1].mean()), float(np.ptp(p[:, 1])), look, w, p) for look, w, p in ex if look.get("kind") == "lane"]


def enu(f, i):
    ll = f.parts(i)[0][0]
    e, n, _ = FRAME.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.)
    return ll, np.c_[e, n, np.zeros(len(e))]


class LaneSections(unittest.TestCase):
    def test_graph_does_not_repeat_unsplit_copy_from_neighbour_cell(self):
        sections = lanesections.split(merged(), FRAME)
        original = merged()
        expected = navgraph.build(FRAME, [sections], flat, (500., 0.), window=1500.)
        for cells in ([original, sections], [sections, original]):
            with self.subTest(original_first=cells[0] is original):
                actual = navgraph.build(FRAME, cells, flat, (500., 0.), window=1500.)
                self.assertEqual(actual["edges"], expected["edges"])
                self.assertEqual(actual["nodes"], expected["nodes"])

    def test_tile_does_not_repeat_unsplit_copy_from_neighbour_cell(self):
        # (a road whole in one cell and split in its neighbours: as both copies, each one's lines were cut where the
        # other ran and the tile drew nothing of it; I-576, 2026-11-17)
        sections = lanesections.split(merged(), FRAME)
        expected = roads.build_tile(FRAME, 1, -1, [sections], flat)
        self.assertTrue(expected)
        for cells in ([merged(), sections], [sections, merged()]):
            with self.subTest(original_first=cells[1] is sections):
                actual = roads.build_tile(FRAME, 1, -1, cells, flat)
                self.assertEqual(len(actual), len(expected))
                for a, e in zip(actual, expected):
                    self.assertEqual(a["m"], e["m"])
                    np.testing.assert_allclose(np.asarray(a["n"], float), np.asarray(e["n"], float))

    def test_graph_keeps_original_when_section_coverage_is_incomplete(self):
        for case in ("missing", "gap", "clipped"):
            with self.subTest(case=case):
                sections = lanesections.split(merged(), FRAME)
                if case == "missing":
                    sections.attrs[lanesections.PROFILE][1] = None
                elif case == "gap":
                    sections.ids[1] = str(sections.ids[1]).replace("700000000-", "700000001-")
                else:
                    sections.clipped = np.array([False, True])
                original = merged()
                expected = navgraph.build(FRAME, [original], flat, (500., 0.), window=1500.)
                actual = navgraph.build(FRAME, [original, sections], flat, (500., 0.), window=1500.)
                original_nodes = {n for n in expected["nodes"] if n.startswith("sid000_")}
                self.assertTrue(original_nodes)
                self.assertTrue(original_nodes <= actual["nodes"].keys())

    def test_through_lines_stay_fixed_as_fourth_lane_opens(self):
        """The 3-lane section's through lanes and its edge on the side adding none go on straight past the joint; the
        fourth lane opens at the other edge over its taper, from nothing at the joint (roads.road_layout: GitHub fork
        #331; the 4-lane section where its placement=* says, on the map's line in the layer)."""
        for rev in (False, True):
            for left in (False, True):
                with self.subTest(reverse=rev, left_exit=left):
                    f = lanesections.split(merged(rev, left), FRAME)
                    self.assertEqual(len(f), 2)
                    sp = roads.road_specs(f)
                    self.assertEqual([s.lanes for s in sp], [3, 4])
                    _ll, pts = enu(f, 1)
                    raw = enu(merged(rev, left), 0)[1]      # (the road before the split: its line, the frame's curve)
                    self.assertLess(float(np.abs(pts[:, 1] - np.interp(pts[:, 0], raw[:, 0], raw[:, 1])).max()), .05,
                                    "the section on the map's line")
                    self.assertEqual(len(roads.road_tapers(f)[1]), 1)
                    # (the side its fourth lane is on, + left of the line: its turn:lanes, its travel)
                    aux = (1 if left else -1) * (-1 if rev else 1)
                    keep = slice(0, 3) if aux < 0 else slice(-3, None)      # (the kept edge and two separators)
                    base = painted(f, 0, 600.0)[keep]
                    for x in (700.0, 720.0, 760.0, 820.0, 950.0):
                        np.testing.assert_allclose(painted(f, 1, x)[keep], base, atol=.02, err_msg=str(x))
                    lane = roads.LANE_W["motorway"]
                    for x, near in ((700.0, True), (990.0, False)):
                        b = painted(f, 1, x)
                        gap = abs(b[-1] - b[-2]) if aux < 0 else abs(b[0] - b[1])
                        if near:
                            self.assertLess(gap, .02, "the new lane opens from nothing at the joint")
                        else:
                            self.assertGreater(gap, .8 * lane, "a whole lane past its taper")

    def test_rules_and_connector_ids_survive_split(self):
        f = lanesections.split(merged(), FRAME)
        con = f.rules["connectors"]
        self.assertIn("start", con.value[con.feature == 0])
        self.assertIn("end", con.value[con.feature == 1])
        names = [set(con.value[con.feature == i]) for i in (0, 1)]
        self.assertEqual(len(names[0] & names[1]), 1)
        speed = f.rules["max_speed_kmh"]
        self.assertAlmostEqual(float(speed.start[speed.feature == 1][-1]), 1 / 3)
        graph = navgraph.build(FRAME, [f], flat, (500., 0.), window=1500.)
        self.assertTrue(graph["edges"])
        self.assertEqual({e[3] for e in graph["edges"]}, {3, 4})
        self.assertIs(lanesections.split(f, FRAME), f)

    def test_bridge_sections_have_same_counts_widths_and_tapers(self):
        f = lanesections.split(merged(bridge=True), FRAME)
        specs = roads.bridge_specs(f)
        self.assertEqual([s.lanes for s in specs], [3, 4])
        self.assertEqual(len(roads.deck_tapers(f)[1]), 1)

    def test_missing_tags_use_primary_without_inventing_lanes(self):
        f = merged()
        f.attrs[railtags.LANE_PARTS][0][0][3].clear()
        g = lanesections.split(f, FRAME)
        self.assertEqual([sp.lanes for sp in roads.road_specs(g)], [3, 4])
        for bad in ("2;3", "3.5", None):
            f = merged()
            f.attrs[railtags.LANE_PARTS][0][1][3]["lanes"] = bad
            self.assertIs(lanesections.split(f), f)

    def test_two_way_links_and_incomplete_source_references_rejected(self):
        for variant in ("two_way", "link", "gap", "overlap"):
            f = merged()
            if variant == "two_way":
                f.rules.pop("oneway")
            elif variant == "link":
                f.rules["subclass"] = rules([(0, "link")])
            else:
                row = f.attrs[railtags.LANE_PARTS][0][1]
                f.attrs[railtags.LANE_PARTS][0][1] = (.72 if variant == "gap" else .68, *row[1:])
            self.assertIs(lanesections.split(f), f)


def fork():
    f = highway([[(-400, 0), (0, 0)], [(0, 0), (400, 0)], [(0, 0), (60, -8), (180, -60)]])
    osmtags.join(f, {1: {"lanes": 3}, 2: {"lanes": 3}, 3: {"lanes": 1}})
    f.rules["subclass"] = rules([(2, "link")])
    a = np.empty(3, object)
    a[:] = None
    a[0] = [(0., .5, "1", {"lanes": "3"}), (.5, 1., "2", {
        "lanes": "4", "turn:lanes": "none|none|none|slight_right", "placement": "middle_of:2"})]
    f.attrs[railtags.LANE_PARTS] = a
    return f


class RampMouths(unittest.TestCase):
    def test_slip_lane_starts_beside_through_lanes(self):
        """The ramp leaves from the auxiliary lane's centre: one lane outside the through lanes' grid."""
        f = lanesections.split(fork(), FRAME)
        i = f.index("id002")
        p = f.parts(i)[0][0]
        e, n, _ = FRAME.geodetic_to_enu(p[:, 1], p[:, 0], 0.)
        lane = roads.LANE_W["motorway"]
        # (a motorway's travel lanes stand left of its pavement's centre by half its wider shoulder: 4 lanes)
        grid = (roads.SHOULDER_WIDE_M if 4 >= roads.SHOULDER_WIDE_LANES else roads.SHOULDER_M) / 2.
        self.assertAlmostEqual(n[0], grid - 1.5 * lane - lane / 2, delta=.08)
        self.assertLess(abs(n[-1] + 60.), .3)
        self.assertGreater(np.diff(e).min(), 0.)

    def test_copies_use_mouth_owner_even_when_mainline_absent(self):
        owner = fork()
        ramp = highway([[(0, 0), (60, -8), (180, -60)]], link=True)
        osmtags.join(ramp, {1: {"lanes": 1}})
        only = lanesections.split(ramp, FRAME, lambda _la, _lo: owner)
        full = lanesections.split(owner, FRAME)
        np.testing.assert_allclose(only.parts(0)[0][0], full.parts(full.index("id002"))[0][0], atol=1e-10)

    def test_unrelated_two_way_or_opposite_flow_link_is_not_moved(self):
        for case in ("two_way", "opposite", "other_class"):
            f = fork()
            if case == "two_way":
                f.rules["oneway"] = rules([(0, 1), (1, 1)], "float")
            elif case == "opposite":
                f.rules["oneway"] = rules([(0, 1), (1, 1), (2, -1)], "float")
            else:
                f.attrs["class"][2] = "primary"
            raw = f.parts(2)[0][0].copy()
            out = lanesections.split(f, FRAME)
            np.testing.assert_allclose(out.parts(out.index("id002"))[0][0], raw, atol=1e-10)


class PlacementContinuity(unittest.TestCase):
    def test_shifted_mainline_does_not_cut_a_hole_in_its_continuation(self):
        f = lanesections.split(fork(), FRAME)
        sp = roads.road_specs(f)
        rows, seen = [], {}
        for i, s in enumerate(sp):
            ll = f.parts(i)[0][0]
            e, n, _ = FRAME.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.)
            fid = str(f.ids[i])
            rows.append((fid, s, np.c_[e, n, np.zeros(len(e))], -76.))
            seen[fid] = (f, i, s)
        # Add mapped shared junction identities, including the shifted ramp.
        rows_con = []
        for i, fid in enumerate(f.ids):
            if fid == 'id001':
                rows_con.append((i, 'junction', 0, 0))
            elif fid == 'id002':
                rows_con.append((i, 'junction', 0, 0))
            elif '~lanes500000000-' in fid:
                rows_con.append((i, 'junction', 1, 1))
        table = f.rules['connectors']
        f.rules['connectors'] = rules(rows_con + [
            (int(i), v, a, b) for i, v, a, b in zip(table.feature, table.value, table.start, table.end)])
        pairs, stems, _whole = roads.section_continuations(rows, seen)
        aux = next(str(fid) for fid in f.ids if '~lanes500000000-' in fid)
        self.assertIn((aux, 'id001'), pairs)
        self.assertIn(('id001', aux), pairs)
        self.assertIn(('id001', 'id002'), stems)
        self.assertNotIn((aux, 'id002'), pairs)


class LaneConsumers(unittest.TestCase):
    def test_visual_traffic_stays_on_through_lane(self):
        import distanttraffic
        f = lanesections.split(merged(), FRAME)
        paths = distanttraffic.build(FRAME, [f], flat, (-50, -80, 1100, 80))
        self.assertTrue(paths)
        for path in paths:
            self.assertLess(max(abs(p[1]) for p in path["points"]), .15)

    def test_auxiliary_separator_is_wide_and_has_short_dashes(self):
        f = lanesections.split(merged(), FRAME)
        sp = roads.road_specs(f)[1]
        ll, pts = enu(f, 1)
        got = lane_offsets(f, 1, sp, pts)
        outer = min(y for y, *_ in got)
        aux = [(look, w, p) for y, _r, look, w, p in got if abs(y - outer) < .1]
        self.assertTrue(aux)
        self.assertTrue(all(abs(w - 2 * roads.CENTRE["w"] * 1.25) < .1 or w > .2 for _look, w, _p in aux))
        through = [(look, w) for y, _r, look, w, p in got if abs(y - outer) > .1]
        self.assertTrue(all(w < min(w2 for _l, w2, _p in aux) for _l, w in through))
        self.assertTrue(all(look["dash"][0] <= 3. for look, _w, _p in aux if isinstance(look.get("dash"), tuple)))

    def test_gore_stays_outside_through_lanes_after_placement(self):
        f = lanesections.split(fork(), FRAME)
        rows = []
        for i, sp in enumerate(roads.road_specs(f)):
            ll = f.parts(i)[0][0]
            e, n, _ = FRAME.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.)
            rows.append((str(f.ids[i]), sp, np.c_[e, n, np.zeros(len(e))], -76.))
        gore = markings.gores(rows)
        stripe = [p for k, _w, p in gore if k == "stripe"]
        self.assertTrue(stripe)
        self.assertTrue(all(np.max(p[:, 1]) <= -5.4 + .1 for p in stripe))

    def test_placement_only_source_way_is_left_to_placement(self):
        """One lane count along the whole segment: no sections; roads.Placement moves it as any placed road."""
        f = highway()
        osmtags.join(f, {1: {"lanes": 4}})
        f.attrs[railtags.lane_attr("placement")] = np.array(["middle_of:2"], object)
        self.assertIs(lanesections.split(f, FRAME), f)
        sp = roads.road_specs(f)[0]
        ll = f.parts(0)[0][0]
        sh = roads.placement_shift(f, 0, ll[:, 0], ll[:, 1], sp)
        np.testing.assert_allclose(sh, -.5 * roads.LANE_W["motorway"], atol=.05)

class MissingPlacement(unittest.TestCase):
    def test_turn_tags_say_the_added_lanes_side(self):
        """Without placement=* the 4-lane section stands beside the 3-lane one it goes on from, widened toward its exit
        lane (its turn:lanes' slight_right): its median edge and through lanes where they were, its line moved half the
        widths' difference to the right. The user on GitHub fork #274 (2026-12-03): "a real road keeps its centre line
        and opens the new lane on its own side" (GitHub fork #331, which replaces the port's rule that only placement=*
        moves a section: PR #880's test_turn_tags_do_not_invent_a_reference_offset)."""
        f = merged()
        f.attrs[railtags.LANE_PARTS][0][1][3].pop('placement')
        out = lanesections.split(f, FRAME)
        p = out.parts(1)[0][0]
        _e, n, _z = FRAME.geodetic_to_enu(p[:, 1], p[:, 0], 0.)
        self.assertLess(float(np.abs(n).max()), .1, "on the map's line in the layer")
        s3, s4 = roads.road_specs(out)
        lay = roads.road_layout(out)[1]
        self.assertAlmostEqual(lay[2], -(s4.width - s3.width) / 2, delta=1e-9)
        self.assertAlmostEqual(lay[3], lay[2], delta=1e-9)
        base = painted(out, 0, 600.0)[:3]
        for x in (700.0, 800.0, 990.0):
            np.testing.assert_allclose(painted(out, 1, x)[:3], base, atol=.02, err_msg=str(x))


class LaneCountVariants(unittest.TestCase):
    def test_two_three_and_four_through_lanes(self):
        for base, left_hand in [(b, lh) for b in (2, 3, 4) for lh in (False, True)]:
            f = merged()
            osmtags.join(f, {1: {"lanes": base}})
            parts = f.attrs[railtags.LANE_PARTS][0]
            parts[0][3]['lanes'] = str(base)
            tags = parts[1][3]
            tags['lanes'] = str(base + 1)
            tags['turn:lanes'] = '|'.join(['none'] * base + ['slight_right'])
            tags['placement'] = (f'middle_of:{(base + 1) // 2}' if base % 2 else f'right_of:{base // 2}')
            out = lanesections.split(f, FRAME)
            with driving_side(left_hand):
                roads.left_hand_of(out)     # (the layer's side: each its own, made under the hook)
            through = painted(out, 0, 600.0, left_hand)[:base]
            for x in (720.0, 900.0):
                np.testing.assert_allclose(painted(out, 1, x, left_hand)[:base], through, atol=.02,
                                           err_msg=f"{base} {left_hand} {x}")

    def test_chevron_orientation_survives_reversed_geometry(self):
        main = roads.Spec(16.8, 'paved', False, 'motorway', True, 2.5, 1, lanes=3)
        ramp = roads.Spec(6., 'paved', False, 'motorway', True, 2.5, 1, lanes=1, link=True)
        p = np.c_[np.arange(100., 401., 10.), -np.arange(0., 31., 1.), np.zeros(31)]
        main_pts = np.array([[0., 0., 0.], [400., 0., 0.]])
        forward = markings.gores([('m', main, main_pts, 0.), ('r', ramp, p, 0.)])
        backward = markings.gores([('m', main, main_pts, 0.), ('r', ramp._replace(dir=-1), p[::-1], 0.)])
        a = [q for k, _w, q in forward if k == 'stripe']
        b = [q for k, _w, q in backward if k == 'stripe']
        self.assertTrue(a)
        self.assertEqual(len(a), len(b))
        for x, y in zip(a, b):
            np.testing.assert_allclose(x, y)


class ConsecutiveWidening(unittest.TestCase):
    def test_sections_keep_one_grid_across_three_four_five_four_three(self):
        for side in (-1, 1):
            # Fractions are rounded on disk, so the cut at x=400 is less than
            # a centimetre from the matching source vertex.
            f = highway([[(0, 0), (200, 0), (400, 0), (600, 0), (800, 0), (1000, 0)]])
            osmtags.join(f, {1: {"lanes": 3}})
            bounds = [0., *map(float, np.array([.2, .4, .6, .8], np.float32)), 1.]
            cols = np.empty(1, object)
            cols[0] = []
            for j, n in enumerate((3, 4, 5, 4, 3)):
                turns = ['none'] * 3
                exits = ['slight_right' if side < 0 else 'slight_left'] * (n - 3)
                tags = {'lanes': str(n), 'placement': f'middle_of:{2 if side < 0 else n - 1}',
                        'turn:lanes': '|'.join(turns + exits if side < 0 else exits + turns)}
                cols[0].append((bounds[j], bounds[j + 1], str(j + 1), tags))
            f.attrs[railtags.LANE_PARTS] = cols
            out = lanesections.split(f, FRAME)
            specs = roads.road_specs(out)
            self.assertEqual([s.lanes for s in specs], [3, 4, 5, 4, 3])
            rows, edges = [], []
            pl = roads.placement_context([out])
            for i, spec in enumerate(specs):
                ll, pts = enu(out, i)
                self.assertGreater(np.min(np.diff(pts[:, 0])), .009)
                # (every 2 m along it, as the build samples a road something moves: roads.Placement.dense)
                t = np.linspace(0., 1., int(round((pts[-1, 0] - pts[0, 0]) / 2.)) + 1)
                ll = np.c_[np.interp(t, [0., 1.], ll[[0, -1], 0]), np.interp(t, [0., 1.], ll[[0, -1], 1])]
                e, n, _ = FRAME.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.)
                widths = roads.taper_widths(spec.width, roads.road_tapers(out)[i], ll[:, 0], ll[:, 1])
                widths = np.full(len(ll), spec.width) if widths is None else widths
                sh = pl.shift(out, i, ll[:, 0], ll[:, 1], spec)
                y = n + (0. if sh is None else sh)                  # (where its pavement's middle stands)
                rows.append((np.c_[e, y], widths))
                edges.append(y - side * widths / 2)      # (the through lanes' side: it runs straight)
            for (a, aw), (b, bw) in zip(rows, rows[1:]):
                np.testing.assert_allclose(a[-1, :2], b[0, :2], atol=.035)
                self.assertAlmostEqual(aw[-1], bw[0], delta=.02)
            five, widths = rows[2]
            self.assertAlmostEqual(widths[0], specs[1].width, delta=.02)
            self.assertAlmostEqual(max(widths), specs[2].width, delta=.02)
            self.assertLess(np.ptp(np.concatenate(edges)), .07)

    def test_two_lane_widening_opens_both_lanes_at_the_edge(self):
        """Two exit lanes more: no separator stands out in the open before its lane is there. Both added ones start on
        the edge at the joint and stand a lane apart past the taper; the through lanes go on (GitHub fork #331: the
        lanes' moves, lane_moves, in place of the sections' own separator runs)."""
        f = merged()
        tags = f.attrs[railtags.LANE_PARTS][0][1][3]
        tags.update(lanes='5', **{'turn:lanes': 'none|none|none|slight_right|slight_right'})
        out = lanesections.split(f, FRAME)
        lane = roads.LANE_W["motorway"]
        b = painted(out, 1, 700.0)
        np.testing.assert_allclose(b[-3:], b[-1], atol=.02, err_msg="both new lanes from nothing at the joint")
        np.testing.assert_allclose(b[:3], painted(out, 0, 600.0)[:3], atol=.02)
        b = painted(out, 1, 990.0)
        self.assertGreater(float(min(-np.diff(b[-3:]))), .8 * lane)

if __name__ == "__main__":
    unittest.main()


def divided(beside=True):
    """A one-way motorway's carriageway (id000, east along y = 0) of 2 lanes with a 3-lane merge section on its first
    150 m (merge_to_left), and, beside that section only, 8.5 m north, the other carriageway of the same name running
    west (id001): the layer of the cell holding both (the A25 at the Bussi-Popoli exit, #275), beside=False the layer of
    a cell the other carriageway does not reach."""
    lines = [[(0, 0), (1000, 0)]] + ([[(200, 8.5), (-50, 8.5)]] if beside else [])
    f = highway(lines)
    f.attrs["name"] = np.array(["A1"] * len(lines), dtype=object)
    osmtags.join(f, {1: {"lanes": 2}, 2: {"lanes": 2}})
    a = np.empty(len(lines), object)
    a[0] = [(0., .15, "1", {"lanes": "3", "turn:lanes": "through|through|merge_to_left"}), (.15, 1., "3", {"lanes": "2"})]
    f.attrs[railtags.LANE_PARTS] = a
    return f


class SectionsAcrossCells(unittest.TestCase):
    def test_a_section_is_as_wide_in_every_cell(self):
        """Two cells' copies of one road split into its lane sections: the home cell's (the cell of the section's first
        point) holds the other carriageway beside the merge section, the other cell's does not. Each copy of the
        section pairs as its home copy does (roads._home_pairing): one width, one median."""
        home, other = lanesections.split(divided(True), FRAME), lanesections.split(divided(False), FRAME)
        key = str(roads._home_cells(home)[0])
        home.__dict__.update(_bnge_cell=(key, "roads", "{}"), _bnge_neighbours=lambda o=other: [o])
        other.__dict__.update(_bnge_cell=("14/0/0", "roads", "{}"), _bnge_neighbours=lambda h=home: [h])
        sec = "id000~lanes000000000-150000000"
        a, b = roads.road_specs(home)[home.index(sec)], roads.road_specs(other)[other.index(sec)]
        self.assertEqual(a.lanes, 3)
        self.assertAlmostEqual(a.median, 8.5, delta=.1, msg="paired with the carriageway beside it")
        self.assertEqual((b.width, b.median, b.oneway, b.dir), (a.width, a.median, a.oneway, a.dir))
        # (alone, the other cell's copy knows no carriageway beside it)
        alone = lanesections.split(divided(False), FRAME)
        self.assertIsNone(roads.road_specs(alone)[alone.index(sec)].median)

    def test_a_section_is_as_wide_as_its_lanes(self):
        """GitHub fork #352 (#275 b): the A25's 3-lane merge section beside its other carriageway 8.5 m off was capped
        to the median gap, two lanes' width. The cap bounds the lanes its road keeps (its profile's base, 2); its added
        lane comes on top, at the class's lane width, and opens on its own side: its median edge where the 2-lane
        road's is (roads.road_layout), in every cell alike."""
        f = lanesections.split(divided(True), FRAME)
        sec, rest = f.index("id000~lanes000000000-150000000"), f.index("id000~lanes150000000-1000000000")
        self.assertEqual(lanesections.profile(f, sec)["base"], 2)
        specs = roads.road_specs(f)
        a, b = specs[sec], specs[rest]
        self.assertEqual((a.lanes, b.lanes), (3, 2))
        bound = roads.dual_cap(a.median, 1e9)          # (the most the gap leaves a carriageway's kept lanes)
        self.assertAlmostEqual(a.width, bound + roads.LANE_W["motorway"], places=6,
                               msg="its kept lanes capped, its added lane on top")
        laid, side, off0, off1 = roads.road_layout(f)[sec]
        self.assertTrue(laid)
        # (the median is on its left, north: the added lane opens on the right, its left edge the 2-lane road's)
        self.assertAlmostEqual(off1 + a.width / 2.0, roads.road_layout(f)[rest][2] + b.width / 2.0, places=6)


def deck_fork(ramp_bridge=True):
    """The A7's southbound junction with the B 286 at Schweinfurt (2026-11-16): a motorway whose last section carries
    an exit lane (placed right of the through lanes) up to the joint at (0, 0), where the motorway goes on as a deck
    (id001) and the one-lane exit ramp leaves as a deck of its own (id002); a primary road (id003) runs under both
    80 m on."""
    from test_roads import features
    lines = [[(-400, 0), (0, 0)], [(0, 0), (400, 0)], [(0, 0), (60, -8), (180, -60)], [(80, -200), (80, 200)]]
    flags = [(1, "is_bridge", 0., .5)] + ([(2, "is_bridge", 0., .6)] if ramp_bridge else [])
    f = features(lines, ["motorway", "motorway", "motorway", "primary"], flags=flags)
    f.attrs["src_record"] = np.array([f"w{i + 1}@1" for i in range(len(lines))])
    f.rules["oneway"] = rules([(0, 1), (1, 1), (2, 1)], "float")
    f.rules["subclass"] = rules([(2, "link")])
    osmtags.join(f, {1: {"lanes": 3}, 2: {"lanes": 3}, 3: {"lanes": 1}})
    a = np.empty(len(lines), object)
    a[:] = None
    a[0] = [(0., .5, "1", {"lanes": "3"}), (.5, 1., "2", {
        "lanes": "4", "turn:lanes": "none|none|none|slight_right", "placement": "middle_of:2"})]
    f.attrs[railtags.LANE_PARTS] = a
    return f


class DeckJoints(unittest.TestCase):
    """The bridge chain solver joins decks and the ground roads going on from them by their ends (roads.PIN_M,
    END_JOIN_*); a section's placement and a ramp's moved mouth must not take those ends off the joint."""

    def test_a_placed_section_ends_on_the_joint(self):
        """The placed exit-lane section's line is the map's in the layer, its end on the joint the chain solver joins
        the decks at (roads.BridgeProfiles reads it as it is); its placement=* is its own, roads.Placement's to apply
        (GitHub fork #331)."""
        f = lanesections.split(deck_fork(), FRAME)
        i = f.index("id000~lanes500000000-1000000000")
        e, n, _ = FRAME.geodetic_to_enu(f.parts(i)[0][0][:, 1], f.parts(i)[0][0][:, 0], 0.)
        self.assertLess(np.abs(n).max(), .05, "on the map's line all along")
        self.assertLess(abs(e[-1]), .05)
        self.assertEqual(roads.lane_tags(f, i).get("placement"), "middle_of:2")
        self.assertTrue(roads.is_placed(f, i, roads.road_specs(f)[i]))

    def test_a_ramp_mouth_on_its_deck_stays_on_the_joint(self):
        for bridge in (True, False):
            with self.subTest(ramp_bridge=bridge):
                f = deck_fork(bridge)
                raw = f.parts(2)[0][0].copy()
                out = lanesections.split(f, FRAME)
                got = out.parts(out.index("id002"))[0][0]
                moved = float(np.abs(got[0] - raw[0]).max()) * 111320.
                if bridge:
                    self.assertLess(moved, 1e-6, "the deck's mouth on the joint")
                    np.testing.assert_array_equal(got, raw)
                else:
                    self.assertGreater(moved, 1.0, "a mouth on the ground goes out to its lane (RampMouths)")

    def test_the_joint_is_an_abutment_at_the_ground(self):
        """Solved, the decks start at the motorway's height where it goes on from the joint (flat ground: 10 m), over
        the primary road under them: a carriageway split (two motorway decks) and an exit ramp's deck. The section's end
        2 m off the joint left a split's joint free, and its decks stood 6.7 m over the road they go on from."""
        from test_approaches import flat_elev, FLAT
        for link in (False, True):
            with self.subTest(link=link):
                f = deck_fork()
                if not link:
                    f.rules["subclass"] = rules([])
                f = lanesections.split(f, FRAME)
                bp = roads.BridgeProfiles(FRAME, lambda key: f, flat_elev)
                got = {fid: (np.asarray(xy)[:, :2], np.asarray(z)) for fid, _s, xy, z, _lon in
                       bp.parts([f], (-500, -500, 500, 500))}
                self.assertEqual(sorted(got), ["id001", "id002"])
                for fid, (xy, z) in got.items():
                    k = int(np.argmin(np.hypot(*xy.T)))
                    self.assertLess(float(np.hypot(*xy[k])), .5, fid)
                    self.assertAlmostEqual(float(z[k]), FLAT, delta=.1, msg=fid)
                    self.assertLess(float(np.abs(np.diff(z[:6])).max()), .3, "no step off the abutment")
                    self.assertGreater(float(z.max()), FLAT + 2.5, "over the primary road under it")
