"""server/roadsigns.py: the tables, the crossings it believes, the switch. The rules themselves: cargo test (roadsigns.rs)."""
import json
import os
import sys
import types
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import roadsigns  # noqa: E402
import signstream  # noqa: E402

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools")


class Tables(unittest.TestCase):
    def test_every_role_fits_the_sheet_once(self):
        roles, _, by_id = roadsigns.tables()
        self.assertEqual(len(by_id), len(roles["roles"]))
        self.assertLessEqual(len(by_id), roles["cols"] * roles["rows"])

    def test_every_role_has_a_cell_of_its_own(self):
        roles, _, by_id = roadsigns.tables()
        cells = [c for c, _ in by_id.values()] + [c for v in roles["variant_cells"].values() for c in v.values()]
        self.assertEqual(len(cells), len(set(cells)))
        self.assertTrue(all(0 <= c < roles["cols"] * roles["rows"] for c in cells))

    def test_every_shape_is_known(self):
        for role in roadsigns.tables()[0]["roles"]:
            self.assertIn(role["shape"], roadsigns.SHAPES)

    def test_every_rule_has_a_role(self):
        _, systems, by_id = roadsigns.tables()
        for rule in systems["rules"]:
            self.assertIn(rule, by_id)

    def test_every_country_has_the_sign_numbers(self):
        roles, systems, _ = roadsigns.tables()
        groups = {r["group"] for r in roles["roles"]}
        for code, row in systems["countries"].items():
            self.assertIn(row["atlas"], roles["systems"], code)
            self.assertEqual(len(row["lateral"]), 2, code)
            self.assertEqual(len(row["mount"]), 2, code)
            self.assertLessEqual(set(row["order"]), groups, code)

    def test_the_first_wave_and_nowhere_else(self):
        for code in ("UA", "cz", "PL", "DE", "SE", "bg", "sk"):
            self.assertIsNotNone(roadsigns.system(code), code)
        with patch.object(roadsigns, "NL_ON", False):
            self.assertIsNone(roadsigns.system("NL"))
        self.assertIsNone(roadsigns.system(None))

    def test_atlas_drawings_match_the_roles(self):
        sys.path.insert(0, TOOLS)
        import build_sign_atlas
        ids = {r["id"] for r in build_sign_atlas.roles()["roles"]}
        self.assertEqual(ids, set(build_sign_atlas.DRAW))


class Rules(unittest.TestCase):
    def test_the_rule_numbers_are_the_kernels(self):
        _, systems, by_id = roadsigns.tables()
        self.assertEqual(len(systems["rules"]), 27)
        self.assertEqual(len(set(systems["rules"])), 27)
        names = ["reg.no_entry", "info.dead_end", "info.crossing_right", "warn.curve_right", "warn.curve_left",
                 "warn.double_right", "warn.double_left", "warn.roundabout", "mand.roundabout", "warn.signals",
                 "info.motorway", "info.motorway_end", "info.living_street", "info.living_street_end", "info.oneway",
                 "warn.narrow_both", "warn.chevron_right", "warn.chevron_left", "warn.side_right", "warn.side_left",
                 "prio.give_way", "prio.stop", "info.tunnel", "info.pedestrian_zone", "mand.bicycle", "info.bus_stop",
                 "info.parking"]
        self.assertEqual(systems["rules"], names)

    def test_every_threshold_is_given_and_a_country_may_override(self):
        _, systems, _ = roadsigns.tables()
        self.assertEqual(set(systems["params"]), set(roadsigns.PARAM_KEYS))
        base = roadsigns.params({})
        self.assertEqual(len(base), 11)
        over = roadsigns.params({"params": {"warn_m": 200}})
        self.assertEqual(over[0], 200.0)
        self.assertEqual(over[1:], base[1:])

    def test_ukraine_has_no_living_street_signs(self):
        _, systems, by_id = roadsigns.tables()
        for code, row in systems["countries"].items():
            for role in row.get("off", ()):
                self.assertIn(role, by_id, code)
        self.assertEqual(roadsigns.system("UA")["off"], ["info.living_street", "info.living_street_end"])
        self.assertNotIn("off", roadsigns.system("CZ"))

    def row(self, pts, direction=0.0):
        pts = np.asarray(pts, np.float64)
        return (pts, pts, (4.0, direction, 3.0, 0.0, 0.0), [], [], [])

    def test_a_round_loop_is_a_ring_and_its_approach_is_not(self):
        t = np.radians(np.arange(0, 361, 10.0))
        circle = np.column_stack([30.0 * np.cos(t), 30.0 * np.sin(t)])
        quarter = lambda a, b: circle[(a // 10):(b // 10) + 1]       # noqa: E731
        rows = {"a": self.row(quarter(0, 90), 1.0), "b": self.row(quarter(90, 180), 1.0),
                "c": self.row(quarter(180, 270), 1.0), "d": self.row(quarter(270, 360), 1.0),
                "in": self.row([[-330.0, 0.0], [-30.0, 0.0]])}
        import islands
        ring = islands.ring_directions(
            [(fid, types.SimpleNamespace(oneway=bool(r[2][1]), dir=int(r[2][1])), r[1], 0.0) for fid, r in rows.items()], False)
        got = {id(r[0]): (m, f) for r, m, f in roadsigns.with_flags(rows, set(), ring)}
        flags = {fid: got[id(rows[fid][0])][1] for fid in rows}
        self.assertEqual({k for k, v in flags.items() if v & roadsigns.FLAG_RING}, {"a", "b", "c", "d"})
        self.assertEqual(flags["in"], 0)

    def test_a_living_street_ranks_as_a_street(self):
        rows = {"x": (np.zeros((2, 2)), np.array([[0.0, 0.0], [50.0, 0.0]]), (3.0, 0.0, 0.0, 1.0, 0.0), [], [], [])}
        (row, meta, flags), = roadsigns.with_flags(rows, {"x"}, {})
        self.assertEqual(flags, roadsigns.FLAG_LIVING)
        self.assertGreaterEqual(meta[2], 1.0)
        (row, meta, flags), = roadsigns.with_flags(rows, set(), {})
        self.assertEqual((flags, meta[2]), (0, 0.0))


class Poles(unittest.TestCase):
    def test_a_warning_stands_alone_in_germany_but_not_in_czechia(self):
        rules = roadsigns.tables()[1]["rules"]
        de, cz = roadsigns.pole_params(roadsigns.system("DE")), roadsigns.pole_params(roadsigns.system("CZ"))
        self.assertEqual(len(de), len(roadsigns.tables()[1]["rules"]) + 2)
        self.assertEqual(de[rules.index("warn.curve_left")], -1.0)
        self.assertGreaterEqual(cz[rules.index("warn.curve_left")], 0.0)
        self.assertEqual(cz[rules.index("warn.curve_left")], 0.0, "czech warnings on top")
        self.assertEqual(de[len(rules):], [3.0, 12.0])

    def test_the_country_order_ranks_the_groups_from_the_top(self):
        rules = roadsigns.tables()[1]["rules"]
        ua = roadsigns.pole_params(roadsigns.system("UA"))
        self.assertLess(ua[rules.index("warn.curve_left")], ua[rules.index("mand.roundabout")])
        self.assertLess(ua[rules.index("mand.roundabout")], ua[rules.index("reg.no_entry")])
        self.assertLess(ua[rules.index("reg.no_entry")], ua[rules.index("info.oneway")])

    def test_signs_on_a_pole_are_stacked_from_the_lowest_up(self):
        sys_row = roadsigns.system("CZ")
        rules = roadsigns.tables()[1]["rules"]
        rule = lambda name: float(rules.index(name))        # noqa: E731
        # [x, y, travel x, travel y, rule, size, road x, road y, urban, pole, slot]
        signs = np.array([[0, 0, 1, 0, rule("warn.signals"), 1, 0, 0, 0, 0, 0],
                          [0, 0, 1, 0, rule("info.crossing_right"), 1, 0, 0, 0, 0, 1],
                          [50, 0, 1, 0, rule("reg.no_entry"), 1, 50, 0, 0, 1, 0]], float)
        t = roadsigns.table(signs, np.zeros(3), np.zeros(3), sys_row)
        sizes = roadsigns.tables()[1]["sizes"]["default"]
        mount = sys_row["mount"][1]
        self.assertAlmostEqual(t[1, 9], mount)
        self.assertAlmostEqual(t[2, 9], mount)
        self.assertAlmostEqual(t[0, 9], mount + sizes["square"][1] + 0.1)

    def test_sweden_reviewed_roles_its_sizes_and_a_pole_each(self):
        """SE (2026-11-17): only the signs whose Swedish design the atlas draws and no Swedish module places (B1, B2,
        C1, E1, E2, B3, E9, E16, E22 are placed already); the yellow warning field; TSFS 2019:74's normal sizes (a
        triangle 0.90 m in town too); no order read, so no two signs share a pole."""
        sys_row = roadsigns.system("SE")
        self.assertEqual(sys_row["atlas"], "vienna_y")
        rules = roadsigns.tables()[1]["rules"]
        rule = lambda name: float(rules.index(name))        # noqa: E731
        names = ["warn.curve_right", "prio.give_way", "prio.stop", "reg.no_entry", "info.motorway", "info.crossing_right",
                 "info.oneway", "info.living_street", "info.bus_stop", "info.tunnel", "info.pedestrian_zone",
                 "warn.side_right", "warn.chevron_left", "info.parking", "mand.roundabout"]
        signs = np.array([[0, 0, 1, 0, rule(n), 0, 0, 0, 1, k, 0] for k, n in enumerate(names)], float)
        kept = [rules[int(r)] for r in roadsigns.supported(signs, sys_row)[:, 4]]
        self.assertEqual(kept, ["warn.curve_right", "info.parking", "mand.roundabout"])
        self.assertEqual(roadsigns.sizes_of(sys_row)["tri_up"][0], 0.9)
        self.assertEqual(roadsigns.sizes_of(sys_row)["octagon"], roadsigns.tables()[1]["sizes"]["default"]["octagon"])
        self.assertEqual(roadsigns.sizes_of(roadsigns.system("CZ")), roadsigns.tables()[1]["sizes"]["default"])
        t = roadsigns.table(signs[:1], np.zeros(1), np.zeros(1), sys_row)
        self.assertAlmostEqual(t[0, 8], 0.9)                # the town size
        self.assertAlmostEqual(t[0, 9], 2.1)                # over the footway
        self.assertTrue(all(r < 0 for r in roadsigns.pole_params(sys_row)[:len(rules)]))

    def test_bulgaria_white_field_its_order_and_two_on_a_pole(self):
        """BG (2026-11-17, Наредба № 18): the white warning field (чл. 18), Б above А above В/Г/Д above Е (чл. 12), two
        signs to a pole (чл. 11); its reviewed roles only, give way and stop left to furniture.py."""
        sys_row = roadsigns.system("BG")
        self.assertEqual(sys_row["atlas"], "vienna_w")
        self.assertEqual(sys_row["order"][:2], ["priority", "warning"])
        sizes = roadsigns.sizes_of(sys_row)
        self.assertEqual(sizes["tri_up"], [0.7, 0.9, 1.2])
        self.assertEqual(sizes["circle"], [0.6, 0.7, 0.9])
        self.assertEqual(sizes["square"], [0.6, 0.7, 0.9])
        rules = roadsigns.tables()[1]["rules"]
        rule = lambda name: float(rules.index(name))        # noqa: E731
        names = ["warn.side_left", "prio.give_way", "prio.stop", "warn.chevron_left", "info.pedestrian_zone",
                 "info.motorway", "info.tunnel", "info.dead_end", "info.living_street", "info.bus_stop", "reg.no_entry"]
        signs = np.array([[0, 0, 1, 0, rule(n), 0, 0, 0, 1, k, 0] for k, n in enumerate(names)], float)
        kept = [rules[int(r)] for r in roadsigns.supported(signs, sys_row)[:, 4]]
        self.assertEqual(kept, ["warn.side_left", "info.motorway", "info.tunnel", "info.dead_end",
                                "info.living_street", "info.bus_stop", "reg.no_entry"])
        self.assertEqual(roadsigns.pole_params(sys_row)[len(rules)], 2.0)
        t = roadsigns.table(signs[:1], np.zeros(1), np.zeros(1), sys_row)
        self.assertAlmostEqual(t[0, 8], 0.7)                # BDS 1517 типоразмер I town warning triangle
        self.assertAlmostEqual(t[0, 9], 2.25)               # over the pavement in a town
        expected_roles = {
            "info.crossing_right": "info.crossing_bg",
            "info.motorway": "info.motorway_bg",
            "info.motorway_end": "info.motorway_end_bg",
            "info.living_street": "info.living_street_bg",
            "info.living_street_end": "info.living_street_end_bg",
            "info.tunnel": "info.tunnel_bg",
            "warn.roundabout": "warn.roundabout_bg",
            "mand.roundabout": "mand.roundabout_bg",
        }
        for role, bg_role in expected_roles.items():
            self.assertEqual(sys_row["roles"][role], bg_role)
        _, _, by_id = roadsigns.tables()
        crossing = np.array([[0, 0, 1, 0, rule("info.crossing_right"), 0, 0, 0, 1, 0, 0]], float)
        tc = roadsigns.table(crossing, np.zeros(1), np.zeros(1), sys_row)
        self.assertEqual(by_id["info.crossing_bg"][0], 109)
        self.assertEqual(int(tc[0, 6]), by_id["info.crossing_bg"][0])
        self.assertAlmostEqual(tc[0, 8], 0.45)
        self.assertTrue(sys_row["zebra_both_sides"])
        tags = lambda **kw: json.dumps({"highway": "crossing", **kw})  # noqa: E731
        for kw in ({"crossing": "zebra"},
                   {"crossing": "marked"},
                   {"crossing_ref": "zebra"},
                   {"crossing": "zebra", "crossing:signals": "yes"},
                   {"crossing": "traffic_signals", "crossing:markings": "zebra"}):
            self.assertTrue(roadsigns.is_zebra_crossing(tags(**kw)), kw)
        for bad in (tags(crossing="zebra", foot="no"),
                    tags(crossing="unmarked"),
                    tags(crossing="marked", **{"crossing:markings": "no"}),
                    tags()):
            self.assertFalse(roadsigns.is_zebra_crossing(bad), bad)

    def test_slovakia_white_field_roles_and_order(self):
        """SK (Vyhláška MV SR č. 30/2020 Z. z.): white warning field on vienna_w, reviewed Vienna roles, 3 per pole."""
        sys_row = roadsigns.system("SK")
        self.assertEqual(sys_row["atlas"], "vienna_w")
        self.assertEqual(sys_row["order"], ["warning", "priority", "information", "prohibition", "mandatory"])
        self.assertEqual(sys_row["max_on_pole"], 3)
        for role in ("prio.give_way", "prio.stop", "reg.no_entry", "info.motorway", "info.motorway_end",
                     "info.living_street", "info.oneway", "info.dead_end", "info.crossing_right", "mand.roundabout"):
            self.assertIn(role, sys_row["only"], role)

    def test_a_yellow_field_takes_its_own_cells_of_the_one_atlas(self):
        """vienna_y (PL) and vienna_w share one atlas (2026-11-13): a warning triangle in PL takes its yellow cell
        (variant_cells), any other sign the shared cell; in CZ every sign its role's cell. The merged sheet's yellow
        cells are the old yellow sheet's drawings (mod/texture_sources, tools/build_sign_atlas.py --check)."""
        roles, systems, by_id = roadsigns.tables()
        rule = lambda name: float(systems["rules"].index(name))        # noqa: E731
        signs = np.array([[0, 0, 1, 0, rule("warn.signals"), 1, 0, 0, 0, 0, 0],
                          [50, 0, 1, 0, rule("reg.no_entry"), 1, 50, 0, 0, 1, 0]], float)
        yellow = roles["variant_cells"]["yellow"]
        pl = roadsigns.table(signs, np.zeros(2), np.zeros(2), roadsigns.system("PL"))
        cz = roadsigns.table(signs, np.zeros(2), np.zeros(2), roadsigns.system("CZ"))
        self.assertEqual(int(pl[0, 6]), yellow["warn.signals"])
        self.assertEqual(int(cz[0, 6]), by_id["warn.signals"][0])
        self.assertEqual(int(pl[1, 6]), int(cz[1, 6]))
        self.assertEqual(int(pl[1, 6]), by_id["reg.no_entry"][0])
        own = {c for c, _ in by_id.values()}
        self.assertTrue(all(c not in own and c < roles["cols"] * roles["rows"] for c in yellow.values()))
        self.assertEqual(len(set(yellow.values())), len(yellow))

    def test_a_tile_of_roads_gives_signs_with_pole_and_slot(self):
        import fast
        if not hasattr(fast._ef, "road_sign_place"):
            self.skipTest("kernel without road signs")
        pts = np.array([[0.0, 0.0], [800.0, 0.0]])
        meta = np.array([[4.0, 0.0, 4.0, 0.0, 0.0, 0.0]])
        z2 = np.zeros((0, 2))
        got = fast._ef.road_sign_place(pts, pts, np.array([0, 2], np.int64), meta, np.array([0.0, 1.0]), np.array([0, 1], np.int64),
                                       np.array([0, 2], np.int64), z2, np.zeros(2, np.int64), np.array([[360.0, 0.5]]),
                                       np.array([[500.0, 0.5]]), z2, z2, np.zeros(1, np.int64), [-1e4, -1e4, 1e4, 1e4], False,
                                       [0.5, 1.2], 0.9, roadsigns.params({}), np.zeros((0, 4)),
                                       roadsigns.pole_params(roadsigns.system("CZ")), np.zeros((0, 5)))
        self.assertEqual(got.shape[1], 11)
        on = {int(p) for p in got[:, 9]}
        self.assertTrue(any(((got[:, 9] == p).sum() > 1) for p in on), got)


class Interest(unittest.TestCase):
    def test_give_way_and_stop_take_the_way_the_map_states(self):
        tags = lambda **kw: json.dumps(kw)         # noqa: E731
        self.assertEqual(roadsigns.poi_of("give_way", tags(highway="give_way", direction="forward")), (roadsigns.POI_GIVE_WAY, 1.0))
        self.assertEqual(roadsigns.poi_of("stop", tags(highway="stop", direction="backward")), (roadsigns.POI_STOP, -1.0))
        self.assertEqual(roadsigns.poi_of("stop", tags(highway="stop")), (roadsigns.POI_STOP, 0.0))
        self.assertIsNone(roadsigns.poi_of("bench", tags(amenity="bench")))
        self.assertEqual(roadsigns.poi_of("give_way", None), (roadsigns.POI_GIVE_WAY, 0.0))

    def test_a_bus_stop_is_a_highway_bus_stop_and_a_car_park_is_not_private(self):
        tags = lambda **kw: json.dumps(kw)         # noqa: E731
        self.assertEqual(roadsigns.poi_of("bus_stop", tags(highway="bus_stop"))[0], roadsigns.POI_BUS_STOP)
        self.assertIsNone(roadsigns.poi_of("bus_stop", tags(public_transport="platform")), "a platform alone is not a stop sign")
        self.assertEqual(roadsigns.poi_of("parking_entrance", tags(amenity="parking_entrance"))[0], roadsigns.POI_PARKING)
        self.assertIsNone(roadsigns.poi_of("parking_entrance", tags(amenity="parking_entrance", access="private")))
        self.assertIsNone(roadsigns.poi_of("bus_stop", "not json"))

    def test_a_country_may_have_its_own_sign_for_a_role(self):
        rules = roadsigns.tables()[1]["rules"]
        bus = rules.index("info.bus_stop")
        roles, _, by_id = roadsigns.tables()
        self.assertEqual(roadsigns.system("CZ")["roles"]["info.bus_stop"], "info.bus_stop_cz")
        self.assertIn("info.bus_stop_cz", by_id)
        row = np.array([[0.0, 0.0, 0.0, 1.0, bus, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0]])
        cz = roadsigns.table(row, np.zeros(1), np.zeros(1), roadsigns.system("CZ"))
        ua = roadsigns.table(row, np.zeros(1), np.zeros(1), roadsigns.system("UA"))
        self.assertEqual(int(cz[0, 6]), by_id["info.bus_stop_cz"][0])
        self.assertEqual(int(ua[0, 6]), by_id["info.bus_stop"][0])
        local = roadsigns.pole_params(roadsigns.system("CZ"))
        self.assertEqual(local[bus], -1.0, "a local sign stands alone on its pole")

    def test_a_chevron_board_is_wide_and_stands_alone(self):
        rules = roadsigns.tables()[1]["rules"]
        _, _, by_id = roadsigns.tables()
        self.assertEqual(by_id["warn.chevron_right"][1]["shape"], "rect")
        for cc in ("UA", "CZ", "PL", "DE"):
            self.assertEqual(roadsigns.pole_params(roadsigns.system(cc))[rules.index("warn.chevron_left")], -1.0, cc)
        row = np.array([[0.0, 0.0, 0.0, 1.0, rules.index("warn.chevron_left"), 1.0, 0.0, 0.0, 0.0, 0.0, 0.0]])
        t = roadsigns.table(row, np.zeros(1), np.zeros(1), roadsigns.system("CZ"))
        self.assertEqual(int(t[0, 7]), roadsigns.SHAPES["rect"])
        self.assertEqual(t[0, 8], roadsigns.tables()[1]["sizes"]["default"]["rect"][1])


class Crossings(unittest.TestCase):
    def tags(self, **kw):
        return json.dumps({"highway": "crossing", **kw})

    def test_marked_without_signals(self):
        for kind in ("zebra", "marked", "uncontrolled"):
            self.assertTrue(roadsigns.is_marked_crossing(self.tags(crossing=kind)), kind)
        self.assertTrue(roadsigns.is_marked_crossing(self.tags(crossing_ref="zebra")))

    def test_doubt_is_no_sign(self):
        for tags in (self.tags(crossing="traffic_signals"), self.tags(crossing="unmarked"), self.tags(),
                     self.tags(crossing="marked", **{"crossing:markings": "no"}),
                     self.tags(crossing="marked", foot="no"), json.dumps({"crossing": "marked"}), "", "not json"):
            self.assertFalse(roadsigns.is_marked_crossing(tags), tags)


class Switch(unittest.TestCase):
    def test_netherlands_requires_its_own_opt_in(self):
        with patch.object(roadsigns, "NL_ON", False):
            self.assertIsNone(roadsigns.system("nl"))
            self.assertIsNotNone(roadsigns.system("DE"))
        with patch.object(roadsigns, "NL_ON", True):
            self.assertIsNotNone(roadsigns.system("nl"))
            self.assertIsNone(roadsigns.system(None))

    def test_netherlands_only_reviewed_roles(self):
        systems = roadsigns.tables()[1]
        rows = np.zeros((len(systems["rules"]), 11))
        rows[:, 4] = np.arange(len(rows))
        got = roadsigns.supported(rows, systems["countries"]["NL"])
        self.assertEqual({systems["rules"][int(i)] for i in got[:, 4]},
                         {"prio.give_way", "prio.stop", "reg.no_entry", "mand.roundabout"})
        self.assertEqual(roadsigns.supported(np.zeros((0, 11)), systems["countries"]["NL"]).shape, (0, 11))
        # Countries without an allowlist retain their existing behaviour.
        self.assertEqual(len(roadsigns.supported(rows, systems["countries"]["DE"])), len(rows))
        self.assertEqual(len(roadsigns.supported(rows, systems["countries"]["UA"])), len(rows) - 2)

    def test_off_without_the_flag(self):
        class S:
            rsigns_on = True
        on = roadsigns.ON
        try:
            roadsigns.ON = False
            self.assertFalse(roadsigns.enabled(S()))
            roadsigns.ON = True
            self.assertTrue(roadsigns.enabled(S()))
            S.rsigns_on = False
            self.assertFalse(roadsigns.enabled(S()))
        finally:
            roadsigns.ON = on

    def test_the_tile_has_the_field(self):
        self.assertIn('rsigns', signstream.KINDS)
        self.assertEqual(signstream.KINDS[:5], ('exits', 'mileposts', 'merges', 'speeds', 'dirs'))


class Mesh(unittest.TestCase):
    def test_dutch_pilot_batches_the_four_roles_in_one_tile_mesh(self):
        import fast
        if not hasattr(fast._ef, "road_sign_mesh"):
            self.skipTest("kernel without road signs")
        systems = roadsigns.tables()[1]
        rows = np.zeros((5, 11))
        for i, role in enumerate(("prio.give_way", "prio.stop", "reg.no_entry", "mand.roundabout", "info.bus_stop")):
            rows[i] = (10 + i * 5, 20, 1, 0, systems["rules"].index(role), 0, 10 + i * 5, 18, 1, i, 0)

        class Frame:
            def enu_to_geodetic(self, x, y, z):
                return np.asarray(y), np.asarray(x), z

            def geodetic_to_enu(self, lat, lon, h):
                return np.asarray(lon), np.asarray(lat), np.asarray(h)

        with patch.object(roadsigns, "NL_ON", True), patch.object(roadsigns, "place", return_value=rows):
            mesh = roadsigns.build_tile(None, Frame(), 0, 0, lambda lat, lon: np.zeros_like(lat), None, country="NL")
        p, t, uv, materials, mi = mesh
        self.assertTrue(np.isfinite(p).all())
        self.assertGreater(len(t), 0)
        self.assertEqual(materials, ["bne_signs_vienna_w", "bne_exit_metal"])
        self.assertEqual(set(mi.tolist()), {0, 1})
        # Every face vertex belongs to one of the four reviewed atlas cells.
        roles, _, by_id = roadsigns.tables()
        face_uv = uv[t[mi == 0].ravel()]
        allowed = np.zeros(len(face_uv), dtype=bool)
        for role in systems["countries"]["NL"]["only"]:
            cell = by_id[role][0]
            u, v = (cell % roles["cols"]) / roles["cols"], 1 - (cell // roles["cols"] + 1) / roles["rows"]
            allowed |= ((face_uv[:, 0] >= u - 1e-6) & (face_uv[:, 0] <= u + 1 / roles["cols"] + 1e-6)
                        & (face_uv[:, 1] >= v - 1e-6) & (face_uv[:, 1] <= v + 1 / roles["rows"] + 1e-6))
        self.assertTrue(allowed.all())

    def test_a_sign_is_mesh_on_two_materials(self):
        import fast
        if not hasattr(fast._ef, "road_sign_mesh"):
            self.skipTest("kernel without road signs")
        row = np.array([[10.0, 20.0, 0.0, 0.1, 1.0, 0.0, 6, 0, 0.75, 2.0]])
        p, t, uv, mi = fast._ef.road_sign_mesh(np.ascontiguousarray(row), 8, 8, [0.0, 0.0, 0.0])
        self.assertTrue(len(t) > 40)
        self.assertEqual(set(mi.tolist()), {0, 1})
        self.assertAlmostEqual(float(p[:, 2].max()), 2.1 + 0.75 / 2 * 2, delta=0.02)
        face = uv[t[mi == 0].ravel()]
        self.assertTrue(((face[:, 0] >= 6 / 8) & (face[:, 0] <= 7 / 8)).all())
        self.assertTrue(((face[:, 1] >= 7 / 8) & (face[:, 1] <= 1.0)).all())


class Poland(unittest.TestCase):
    """Poland's own signs (2026-11-19, Dz.U. 2019 poz. 2311 zał. 1): D-6 at the crossings, A-7 on yellow, its sizes."""
    rule = staticmethod(lambda name: float(roadsigns.tables()[1]["rules"].index(name)))

    def table(self, rule, size=0, urban=1, country="PL"):
        sign = np.array([[0, 0, 1, 0, self.rule(rule), size, 0, 0, urban, 0, 0]], float)
        return roadsigns.table(sign, np.zeros(1), np.zeros(1), roadsigns.system(country))[0]

    def test_d6_is_polands_crossing_sign(self):
        _, _, by_id = roadsigns.tables()
        pl, cz = self.table("info.crossing_right"), self.table("info.crossing_right", country="CZ")
        self.assertEqual(int(pl[6]), by_id["info.crossing_pl"][0])
        self.assertEqual(int(pl[6]), 92)
        self.assertEqual(int(cz[6]), by_id["info.crossing_right"][0])
        self.assertEqual(int(pl[7]), roadsigns.SHAPES["square"])

    def test_a7_is_yellow_in_poland_only(self):
        roles, _, by_id = roadsigns.tables()
        self.assertEqual(int(self.table("prio.give_way")[6]), roles["variant_cells"]["yellow"]["prio.give_way"])
        self.assertEqual(int(self.table("prio.give_way", country="CZ")[6]), by_id["prio.give_way"][0])

    def test_polish_sizes(self):
        """Tabela 1.1: A-7 never below S (0.9 m), D-6 M / S 0.6 m and D 0.9 m; other countries keep the shared ones."""
        self.assertAlmostEqual(self.table("prio.give_way", 0)[8], 0.9)
        self.assertAlmostEqual(self.table("prio.give_way", 2)[8], 1.05)
        self.assertAlmostEqual(self.table("info.crossing_right", 1)[8], 0.6)
        self.assertAlmostEqual(self.table("info.crossing_right", 2)[8], 0.9)
        self.assertAlmostEqual(self.table("prio.give_way", 0, country="CZ")[8], 0.75)
        self.assertAlmostEqual(self.table("info.crossing_right", 0)[9], 2.2, msg="2.2 m over a town's sidewalk")
        self.assertAlmostEqual(self.table("info.crossing_right", 0, urban=0)[9], 2.0)

    def test_d6_at_every_marked_crossing(self):
        tags = lambda **t: json.dumps(t)        # noqa: E731
        for t, want in ((tags(highway="crossing", crossing="uncontrolled"), True),
                        (tags(highway="crossing", crossing="traffic_signals"), True),
                        (tags(highway="crossing", **{"crossing:markings": "zebra", "crossing:signals": "yes"}), True),
                        (tags(highway="traffic_signals", crossing="traffic_signals"), True),
                        (tags(highway="traffic_signals"), False),
                        (tags(highway="crossing", crossing="unmarked"), False),
                        (tags(highway="crossing", **{"crossing:markings": "ladder:skewed"}), True),
                        (tags(highway="crossing", **{"crossing:markings": "lines"}), False),
                        (tags(highway="crossing", crossing="uncontrolled", foot="no"), False)):
            self.assertEqual(roadsigns.is_crossing_with_markings(t), want, t)
        self.assertFalse(roadsigns.is_marked_crossing(tags(highway="crossing", crossing="traffic_signals")),
                         "elsewhere a signalled crossing has no crossing sign")
        self.assertEqual(roadsigns.system("PL")["crossings"], "all_marked")
        self.assertNotIn("crossings", roadsigns.system("CZ"))

    def test_d6_repeated_left_of_a_one_way_road(self):
        cross, other = self.rule("info.crossing_right"), self.rule("prio.give_way")
        signs = np.array([[5.0, -4.0, 1, 0, cross, 0, 5.0, 0.0, 1, 0, 0],       # on the one-way road (y = 0)
                          [5.0, 46.0, 1, 0, cross, 0, 5.0, 50.0, 1, 1, 0],      # on the two-way one (y = 50)
                          [9.0, -4.0, 1, 0, other, 0, 9.0, 0.0, 1, 2, 0]])
        rows = {"1": (None, np.array([[0.0, 0.0], [20.0, 0.0]]), [3.0, 1, 1, 1, 0]),
                "2": (None, np.array([[0.0, 50.0], [20.0, 50.0]]), [3.0, 0, 1, 1, 0])}
        got = roadsigns.crossing_left(signs, rows)
        self.assertEqual(len(got), 4)
        np.testing.assert_allclose(got[3, :2], [5.0, 4.0])
        np.testing.assert_allclose(got[3, 2:9], signs[0, 2:9], err_msg="facing the same traffic, the same sign")
        self.assertEqual(got[3, 9], 3.0, "a pole of its own")
        self.assertEqual(got[3, 10], 0.0)
        two_way = signs[1:]
        self.assertIs(roadsigns.crossing_left(two_way, rows), two_way, "none on a two-way road")

    def test_d6_left_keeps_off_the_other_carriageway(self):
        """Review of 6588a0a: the mirrored sign kept the right one's offset even where a divided road's median is narrower
        than it, standing in the opposite carriageway."""
        cross = self.rule("info.crossing_right")
        signs = np.array([[5.0, -4.0, 1, 0, cross, 0, 5.0, 0.0, 1, 0, 0]])
        rows = {"1": (None, np.array([[0.0, 0.0], [20.0, 0.0]]), [3.0, 1, 1, 1, 0])}

        def outlines(*rings):
            pts = np.concatenate([np.array(r, np.float64) for r in rings])
            return pts, np.r_[0, np.cumsum([len(r) for r in rings])].astype(np.int64)
        own = [[-10, -2], [30, -2], [30, 2], [-10, 2]]
        poly, off = outlines(own, [[-10, 3.5], [30, 3.5], [30, 10], [-10, 10]])        # a 1.5 m median
        got = roadsigns.crossing_left(signs, rows, poly, off)
        self.assertEqual(len(got), 2)
        np.testing.assert_allclose(got[1, :2], [5.0, 3.0], err_msg="moved in onto the median, 0.3 m off both edges")
        poly, off = outlines(own, [[-10, 2.4], [30, 2.4], [30, 10], [-10, 10]])        # 0.4 m: no room
        self.assertEqual(len(roadsigns.crossing_left(signs, rows, poly, off)), 1, "no left sign where none fits")
        poly, off = outlines(own)                                                       # no other carriageway
        np.testing.assert_allclose(roadsigns.crossing_left(signs, rows, poly, off)[1, :2], [5.0, 4.0])

    def test_speed_signs_kept_clear_are_the_countrys(self):
        """Review of 6588a0a: the road signs kept off speed signs placed in the Vienna style, which Poland (and Sweden)
        never put up (a 30-to-35 change is no sign there)."""
        seen = []
        with patch.object(roadsigns.speedsigns, "place", lambda *a, **k: seen.append(a[6 - 1]) or np.zeros((0, 9))):
            roadsigns.speed_signs(None, (0.0, 0.0, 1.0, 1.0), None, False, False, roadsigns.speedsigns.STYLE_POLAND)
            roadsigns.speed_signs(None, (0.0, 0.0, 1.0, 1.0), None, False, False)
        self.assertEqual(seen, [roadsigns.speedsigns.STYLE_POLAND, roadsigns.speedsigns.STYLE_VIENNA])

    def test_speed_signs_kept_clear_are_belgiums_law(self):
        """The road signs keep off the speed signs that stand: Belgium's post its limits by law (speedsigns.law_of)."""
        seen = []
        with patch.object(roadsigns.speedsigns, "place", lambda *a, **k: seen.append(a[5:8]) or np.zeros((0, 9))):
            for country in ("BE", "FR"):
                roadsigns.speed_signs(None, (0.0, 0.0, 1.0, 1.0), None, False, False, "face",
                                      roadsigns.speedsigns.law_of(country))
        self.assertEqual(seen, [("face", "BE"), ("face", None)])

    def test_the_shipped_atlas_has_the_polish_cells(self):
        """tools/build_sign_atlas.py --paint drew them into the shipped source (mod/texture_sources)."""
        from PIL import Image
        roles, _, by_id = roadsigns.tables()
        path = os.path.join(TOOLS, "..", "mod", "texture_sources", "levels", "beamng_earth", "art", "shapes",
                            "beamngEarth", "bne_signs_vienna.color.webp")
        sheet = np.asarray(Image.open(path).convert("RGB")).astype(int)
        px, cols = roles["cell_px"], roles["cols"]
        cell = lambda k: sheet[(k // cols) * px:(k // cols + 1) * px, (k % cols) * px:(k % cols + 1) * px]  # noqa: E731
        share = lambda c, test: float(test(c[..., 0], c[..., 1], c[..., 2]).mean())                     # noqa: E731
        blue = lambda r, g, b: (b > 120) & (r < 60)                    # noqa: E731
        yellow = lambda r, g, b: (r > 220) & (g > 170) & (b < 60)      # noqa: E731
        red = lambda r, g, b: (r > 160) & (g < 60) & (b < 70)          # noqa: E731
        black = lambda r, g, b: (r < 60) & (g < 60) & (b < 60)         # noqa: E731
        d6 = cell(by_id["info.crossing_pl"][0])
        self.assertGreater(share(d6, blue), 0.3)
        self.assertGreater(share(d6, black), 0.03)
        self.assertGreater(share(cell(roles["variant_cells"]["yellow"]["prio.give_way"]), yellow), 0.08)
        faces = set()
        for v in range(20, 150, 10):
            c = cell(by_id["speed.pl_%d" % v][0])
            self.assertGreater(share(c, red), 0.2, v)
            self.assertGreater(share(c, black), 0.04, v)
            faces.add(c.tobytes())
        self.assertEqual(len(faces), 13)


if __name__ == "__main__":
    unittest.main()
