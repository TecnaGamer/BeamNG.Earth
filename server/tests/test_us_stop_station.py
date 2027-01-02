"""One shared MUTCD stop station per US stop-controlled approach (sign, existing stop line and AI stop point).

Pure station rules and the three consumers: furniture.junction_props (the stop sign), roads.build_tile's US
post-pass (the existing stop lines, furniture.us_align_stop_lines) and navgraph._signals (the AI stop point).
Non-US countries keep their old fixed stations."""
import inspect
import math
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import furniture  # noqa: E402
import geodesy  # noqa: E402
import navgraph  # noqa: E402
import roads  # noqa: E402

FRAME = geodesy.EnuFrame(33.8740, -117.7660, 0.0)
NO_SIG = np.zeros((0, 2))


def _roads(urban=True):
    """A three-arm T at the frame origin: primary west/east (major), residential south stem (minor, stops by class)."""
    specs = [((-100.0, 0.0), (0.0, 0.0), 8.6, "primary", "w"),
             ((0.0, 0.0), (100.0, 0.0), 8.6, "primary", "e"),
             ((0.0, -100.0), (0.0, 0.0), 7.2, "residential", "s")]
    out = []
    for a, b, width, cls, fid in specs:
        pts = np.array([[a[0], a[1], 0.0], [b[0], b[1], 0.0]])
        la, lo, _ = FRAME.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
        spec = roads.Spec(width, "paved", urban, cls, False, 2.5, 0)
        out.append((fid, spec, pts, float(np.mean(lo))))
    return out


def _t_roads(tw=8.6, tw_cls="primary", sw=7.2, sw_cls="residential"):
    """A three-arm T at the frame origin with the given through/stem widths and classes."""
    specs = [((-100.0, 0.0), (0.0, 0.0), tw, tw_cls, "w"),
             ((0.0, 0.0), (100.0, 0.0), tw, tw_cls, "e"),
             ((0.0, -100.0), (0.0, 0.0), sw, sw_cls, "s")]
    out = []
    for a, b, width, cls, fid in specs:
        pts = np.array([[a[0], a[1], 0.0], [b[0], b[1], 0.0]])
        la, lo, _ = FRAME.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
        out.append((fid, roads.Spec(width, "paved", True, cls, False, 2.5, 0), pts, float(np.mean(lo))))
    return out


def _graph_from_t(roads_list):
    """navgraph.build over the same T geometry (same ENU points) with the roads' class/width."""
    import test_navgraph
    spec_rows = []
    for fid, spec, pts, lon in roads_list:
        spec_rows.append(dict(pts=list(zip(pts[:, 0].tolist(), pts[:, 1].tolist())),
                              cls=spec.cls, width=spec.width, fid=fid))
    cons = [[("W", "start"), ("J", "end")], [("J", "start"), ("E", "end")],
            [("SFAR", "start"), ("J", "end")]]
    for r, c in zip(spec_rows, cons):
        r["cons"] = c
    return test_navgraph._fixture_graph(spec_rows, country="US")


def _priority(stop_s=None):
    """The map's stop point on the south arm at stop_s metres from the junction (furniture._mapped_along's metres)."""
    if stop_s is None:
        return None
    return np.array([[0.0, -float(stop_s), 1.0, 0.0, 0.0]], np.float64)


def _scene(stop_s=None, country="US", crosswalks=None):
    roads_list = _roads()
    arms = furniture._arms(roads_list)
    arms = next(v for v in arms.values() if len(v) == 3)
    wide = max(a[1].width for a in arms) / 2
    pri = _priority(stop_s)
    fn = getattr(furniture, "us_stop_stations", None)
    stations = fn(roads_list, NO_SIG, country, pri, crosswalks) if fn is not None else {}
    return roads_list, arms, wide, pri, stations


def _stop_arm(arms):
    return next(a for a in arms if a[0] == "s")


def _sign_along(roads_list, pri, stations=None, country="US"):
    kw = {}
    if "stop_stations" in inspect.signature(furniture.junction_props).parameters:
        kw["stop_stations"] = stations
    rows = furniture.junction_props(roads_list, (-300.0, -300.0, 300.0, 300.0), signals=NO_SIG, country=country,
                                    priority=pri, **kw)
    stop = [r for r in rows if r[0] == furniture.G_STOP]
    if not stop:
        return None
    arm = _stop_arm(next(v for v in furniture._arms(roads_list).values() if len(v) == 3))
    p = np.asarray(arm[3], float)[:2]
    u = np.asarray(arm[2], float)[:2]
    return float((np.asarray(stop[0][1:3], float) - p) @ u)


def _ai_along(roads_list, pri, country="US", extra_nb_dist=40.0, crosswalks=None):
    arms = next(v for v in furniture._arms(roads_list).values() if len(v) == 3)
    nav = [(a[0], a[1], a[2], a[3], not a[4], a[5]) for a in arms]
    names = {a[0]: "n_" + a[0] for a in nav}
    nodes = {"cJ": [0.0, 0.0, 0.0, 4.0]}
    approaches = {}
    for a in nav:
        nb = names[a[0]]
        d = extra_nb_dist if a[0] == "s" else 40.0
        nodes[nb] = [float(a[2][0] * d), float(a[2][1] * d), 0.0, 2.0]
        approaches[("cJ", a[0], bool(a[4]))] = (nb, True)
    out = navgraph._signals({"cJ": nav}, approaches, nodes, signals=NO_SIG, country=country, priority=pri,
                            crosswalks=crosswalks)
    sig = [s for s in out if s["kind"] == "stop"]
    if not sig:
        return None, out
    for ap in sig[0]["app"]:
        if ap[0] == names["s"]:
            arm = _stop_arm(arms)
            p = np.asarray(arm[3], float)[:2]
            u = np.asarray(arm[2], float)[:2]
            return float((np.asarray(ap[1:3], float) - p) @ u), sig[0]
    return None, out


class UsStopStationRuleTest(unittest.TestCase):
    def test_mapped_node_inside_4ft_is_clamped_back(self):
        """A mapped node closer than 2.5 m to the edge uses the 4.5 m default (never nearer the corner than today)."""
        roads_list, arms, wide, pri, stations = _scene(stop_s=2.0)
        edge = wide
        S = edge + 4.5
        self.assertAlmostEqual(_sign_along(roads_list, pri, stations), S + 0.5, delta=0.02,
                               msg="sign behind the 4.5 m default line station")
        ai, sig = _ai_along(roads_list, pri)
        self.assertAlmostEqual(ai, S + 2.7, delta=0.02, msg="AI stop point at S + 2.7 m")
        self.assertTrue(sig.get("calibrated"), "US stop entry marked calibrated for Traffic Driver Styles")
        fn = getattr(furniture, "us_stop_station", None)
        self.assertIsNotNone(fn, "the pure US station rule exists")
        self.assertAlmostEqual(fn(wide, mapped_s=2.0), S, delta=1e-6)
        self.assertAlmostEqual(fn(wide, mapped_s=edge + 2.4), S, delta=1e-6)
        self.assertAlmostEqual(fn(wide, mapped_s=edge + 2.6), edge + 2.6, delta=1e-6)

    def test_mapped_node_beyond_30ft_clamps_line_to_30ft_and_sign_to_50ft(self):
        """No crosswalk: line at most 30 ft from the edge; with a crosswalk the 50 ft sign cap still holds."""
        roads_list, arms, wide, pri, stations = _scene(stop_s=20.0)
        edge = wide
        line30 = edge + 9.1
        self.assertAlmostEqual(_sign_along(roads_list, pri, stations), line30 + 0.5, delta=0.02,
                               msg="sign 0.5 m behind the 30 ft line station")
        ai, sig = _ai_along(roads_list, pri)
        self.assertAlmostEqual(ai, line30 + 2.7, delta=0.02)
        self.assertLessEqual(_sign_along(roads_list, pri, stations), edge + 15.2, "sign within 50 ft of the edge")
        fn = getattr(furniture, "us_stop_station", None)
        self.assertIsNotNone(fn, "the pure US station rule exists")
        # a mapped node far back with a crosswalk: line may pass 30 ft but the sign stays within 50 ft (S + 0.5)
        S = fn(wide, mapped_s=40.0, crosswalk_edge=10.0)
        self.assertAlmostEqual(S + 0.5, edge + 15.2, delta=0.02, msg="the 50 ft sign cap")
        self.assertGreater(S, edge + 9.1, "the 30 ft line cap does not apply with a crosswalk")

    def test_line_at_least_4ft_before_crosswalk_without_mapped_stop(self):
        """No mapped stop, a marked crosswalk across the approach: line 1.2 m before its driver-side edge."""
        roads_list, arms, wide, pri, stations0 = _scene(stop_s=None)
        arm = _stop_arm(arms)
        # crosswalk across the south arm, centre 8 m from the junction, 3 m thick along the arm: edge at 9.5 m
        a = np.array([-arm[1].width / 2, -8.0, 0.0])
        b = np.array([arm[1].width / 2, -8.0, 0.0])
        cw = [{"a": a, "b": b, "w": 3.0}]
        fn_st = getattr(furniture, "us_stop_station", None)
        self.assertIsNotNone(fn_st, "the pure US crosswalk station rule exists")
        self.assertAlmostEqual(furniture.us_crosswalk_edge(arm, cw), 9.5, delta=1e-6)
        S = fn_st(wide, None, 9.5)
        self.assertAlmostEqual(S, 10.7, delta=1e-6)
        self.assertGreaterEqual(S - 9.5, 1.2 - 1e-9, "line at least 4 ft before the driver-side edge")
        stations = furniture.us_stop_stations(roads_list, NO_SIG, "US", pri, cw)
        self.assertAlmostEqual(stations[furniture.us_stop_arm_key(arm)], S, delta=1e-6)
        self.assertAlmostEqual(_sign_along(roads_list, pri, stations), S + 0.5, delta=0.02)
        ai, _sig = _ai_along(roads_list, pri)
        # navgraph has no crosswalk layer in this synthetic direct call: its no-crosswalk default is edge + 4.5
        self.assertAlmostEqual(ai, wide + 4.5 + 2.7, delta=0.02)
        # mapped stop inside the crosswalk 4 ft buffer: the crosswalk's 4 ft minimum wins
        S2 = fn_st(wide, mapped_s=9.0, crosswalk_edge=9.5)
        self.assertAlmostEqual(S2, S, delta=1e-6, msg="crosswalk minimum wins over a mapped node inside its buffer")

    def test_no_mapped_no_crosswalk_keeps_default_station_and_moves_sign_behind_line(self):
        """Default line station edge + 4.5 m; sign 0.5 m behind it; AI stop S + 2.7 m."""
        roads_list, arms, wide, pri, stations = _scene(stop_s=None)
        self.assertAlmostEqual(_sign_along(roads_list, pri, stations), wide + 4.5 + 0.5, delta=0.02,
                               msg="sign behind the default 4.5 m line station")
        ai, sig = _ai_along(roads_list, pri)
        self.assertAlmostEqual(ai, wide + 4.5 + 2.7, delta=0.02, msg="AI stop point at S + 2.7 m")
        self.assertTrue(sig.get("calibrated"))

    def test_dense_short_block_stop_stays_on_approach_edge_and_under_20m(self):
        """Dense short-block case: a mapped node far back clamps to 30 ft; the AI point stays on its approach edge
        (the block is 24 m long) and under the stock signStop 20 m search."""
        roads_list, arms, wide, pri, stations = _scene(stop_s=20.0)
        arm = _stop_arm(arms)
        S = wide + 9.1
        ai, sig = _ai_along(roads_list, pri, extra_nb_dist=24.0)
        self.assertAlmostEqual(ai, S + 2.7, delta=0.02)
        self.assertLess(ai, 20.0, "stop point under 20 m from its junction (signStop 4-way search)")
        self.assertLess(ai, 24.0, "stop point on the approach edge of the short block")
        ap = next(a for a in sig["app"] if a[0] == "n_s")
        q = np.asarray(ap[1:3], float)
        j = np.asarray([0.0, 0.0])
        u = np.asarray(arm[2], float)[:2]
        along = float((q - j) @ u)
        lateral = abs(float((q - j)[0] * u[1] - (q - j)[1] * u[0]))
        self.assertAlmostEqual(along, ai, delta=1e-6)
        self.assertLess(lateral, arm[1].width / 2, "on the approach edge, not off it")

    def test_ai_stop_stays_under_20m_when_the_line_allows_and_keeps_behind_a_far_crosswalk(self):
        """The stock signStop search is 20 m from the junction (not from the road edge). A line station that lets
        the front stay behind the line caps the AI point at 19.5 m; a far painted crosswalk wins over the 20 m cap."""
        fn_ai = getattr(furniture, "us_stop_ai_station", None)
        self.assertIsNotNone(fn_ai, "the shared US AI-stop station rule exists")
        # S = 17.0 m: S + 2.7 = 19.7 > 19.5, but the front at 19.5 - 2.2 = 17.3 m is still behind the line
        self.assertAlmostEqual(fn_ai(17.0), 19.5, delta=1e-6)
        # S = 18.7 m (16 m road with a painted crosswalk): cannot be under 20 m and behind the line
        self.assertAlmostEqual(fn_ai(18.7), 21.4, delta=1e-6)
        self.assertGreater(fn_ai(18.7) - 2.2, 18.7, "front bumper stays behind the line/crosswalk")
        # a 22 m wide road (edge 11 m, default 4.5 m): line at edge + 4.5 = 15.5 m, AI point capped at 19.5 m
        fn = getattr(furniture, "us_stop_station", None)
        self.assertIsNotNone(fn, "the pure US station rule exists")
        wide = 11.0
        S = fn(wide)
        self.assertAlmostEqual(S, wide + 4.5, delta=1e-6)
        self.assertLess(fn_ai(S), 20.0)
        self.assertGreater(S, wide + 1.2, "still at least 4 ft from the edge")

    def test_legal_edge_minimum_wins_over_the_20m_ai_cap_on_wide_roads(self):
        """Very wide no-crosswalk junctions (wide=15..20 m, 30-40 m full width): the line is at least 1.2 m beyond the
        crossed-road edge and the sign never crosses it; the 20 m AI coordination cap yields (point stays behind the
        line/crosswalk and may be past 20 m from the junction). Also checks the default 4.5 m and mapped clamps."""
        fn = getattr(furniture, "us_stop_station", None)
        fn_ai = getattr(furniture, "us_stop_ai_station", None)
        self.assertIsNotNone(fn, "the pure US station rule exists")
        self.assertIsNotNone(fn_ai, "the shared US AI-stop station rule exists")
        for wide in (12.3, 14.9, 15.0, 15.1, 15.5, 16.0, 17.0, 20.0):
            with self.subTest(wide=wide):
                S = fn(wide)
                self.assertGreaterEqual(S, wide + 1.2 - 1e-9, "line at least 4 ft beyond the crossed-road edge")
                self.assertAlmostEqual(S, wide + 4.5, delta=1e-6, msg="default 4.5 m from the edge")
                self.assertGreater(S + 0.5, wide, "the sign (S + 0.5 m) stays outside the crossed road")
                self.assertGreaterEqual(S + 0.5 - wide, 2.5 - 1e-9, "sign never nearer the corner than the old edge+2.5")
                ai = fn_ai(S)
                self.assertGreater(ai, S, "AI stop point behind the line")
                if S + 2.2 <= furniture.US_STOP_AI_MAX_M:
                    self.assertLessEqual(ai, furniture.US_STOP_AI_MAX_M)
                else:
                    self.assertAlmostEqual(ai, S + 2.7, delta=1e-6, msg="kept behind the line, past the 20 m radius")
                # mapped stop near the 30 ft line cap and inside the 2.5 m close zone on the same wide road
                Smax = fn(wide, mapped_s=wide + 20.0)
                self.assertAlmostEqual(Smax, wide + 9.1, delta=1e-6)
                self.assertGreaterEqual(Smax, wide + 1.2)
                Sclose = fn(wide, mapped_s=wide + 1.0)
                self.assertAlmostEqual(Sclose, wide + 4.5, delta=1e-6)

    def test_painted_crosswalk_no_mapped_stop_agrees_for_line_sign_and_car(self):
        """A plain T junction with a painted crosswalk and no mapped crossing: one shared calculation places the
        existing line, the sign and the AI stop from the same crosswalk (not the old edge+2.5 default inside it)."""
        roads_list, arms, wide, pri, stations0 = _scene(stop_s=None)
        fn_pc = getattr(furniture, "painted_crosswalks", None)
        self.assertIsNotNone(fn_pc, "the shared painted-crosswalk calculation exists")
        cw = fn_pc(roads_list, "US", False)
        self.assertTrue(cw, "junctions.find paints a crosswalk at the urban T junction")
        stations = furniture.us_stop_stations(roads_list, NO_SIG, "US", None, cw)
        arm = _stop_arm(arms)
        S = stations[furniture.us_stop_arm_key(arm)]
        cw_edge = furniture.us_crosswalk_edge(arm, cw)
        self.assertIsNotNone(cw_edge)
        self.assertGreaterEqual(S - cw_edge, 1.2 - 1e-9, "line at least 4 ft before the crosswalk driver-side edge")
        # line: existing row moves to S
        u = np.asarray(arm[2], float)[:2]
        p = np.asarray(arm[3], float)[:2]
        side = np.array([-u[1], u[0]])
        mid = p + u * 7.0
        full = furniture.us_align_stop_lines(
            [{"a": np.r_[mid + side * 1.5, 0.0], "b": np.r_[mid - side * 1.5, 0.0], "w": 0.45, "stop": True}],
            roads_list, stations)
        moved = 0.5 * (np.asarray(full[0][0]["a"], float)[:2] + np.asarray(full[0][0]["b"], float)[:2])
        self.assertAlmostEqual(float((moved - p) @ u), S, delta=1e-6)
        # sign: S + 0.5
        self.assertAlmostEqual(_sign_along(roads_list, None, stations), S + 0.5, delta=0.02)
        # car: navgraph.build derives the same painted crosswalk geometry without roads.build_tile
        import test_navgraph
        spec_rows = []
        for fid, spec, pts, lon in roads_list:
            spec_rows.append(dict(pts=list(zip(pts[:, 0].tolist(), pts[:, 1].tolist())),
                                  cls=spec.cls, width=spec.width, fid=fid))
        cons = [[("W", "start"), ("J", "end")], [("J", "start"), ("E", "end")],
                [("SFAR", "start"), ("J", "end")]]
        for r, c in zip(spec_rows, cons):
            r["cons"] = c
        g = test_navgraph._fixture_graph(spec_rows, country="US")
        sg = next(s for s in g["signals"] if s["j"] == "cJ")
        self.assertEqual(len(sg["app"]), 1, "one US stop approach on this T")
        app = sg["app"][0]
        q = np.asarray(app[1:3], float)
        j = np.asarray(g["nodes"]["cJ"][:2], float)
        uu = np.asarray([0.0, -1.0])
        ai_along = float((q - j) @ uu)
        self.assertAlmostEqual(ai_along, furniture.us_stop_ai_station(S, cw_edge), delta=0.05,
                               msg="car stop point agrees with the line and sign station")
        self.assertGreater(ai_along, S, "AI stop point keeps the front behind the line")

    def test_plain_t_painted_crosswalk_9m_residential_7_7_and_16m_secondary_10_7_used_by_car(self):
        """Plan revision 3: on a plain T with a painted crosswalk and no mapped crossing, junctions.find paints the
        line 7.7 m from the edge of a 9 m residential road and 10.7 m from the edge of a 16 m secondary road; the car
        must use that painted station (not the old default or a mapped connector), and line/sign/car agree."""
        fn_st = getattr(furniture, "us_stop_station", None)
        fn_ai = getattr(furniture, "us_stop_ai_station", None)
        self.assertIsNotNone(fn_st, "the pure US station rule exists")
        self.assertIsNotNone(fn_ai, "the shared US AI-stop station rule exists")
        cases = ((9.0, "residential", 9.0, "residential", 7.7),
                 (16.0, "secondary", 9.0, "residential", 10.7))
        for tw, tcls, sw, scls, from_edge in cases:
            with self.subTest(through=f"{tw}m {tcls}", stem=f"{sw}m {scls}"):
                roads_list = _t_roads(tw, tcls, sw, scls)
                arms = next(v for v in furniture._arms(roads_list).values() if len(v) == 3)
                arm = _stop_arm(arms)
                wide = max(a[1].width for a in arms) / 2
                cw = furniture.painted_crosswalks(roads_list, "US", False)
                self.assertTrue(cw, "junctions.find paints a crosswalk on the plain T")
                cw_edge = furniture.us_crosswalk_edge(arm, cw)
                self.assertIsNotNone(cw_edge)
                stations = furniture.us_stop_stations(roads_list, NO_SIG, "US", None, cw)
                self.assertIn(furniture.us_stop_arm_key(arm), stations, "the stem stops by class")
                S = stations[furniture.us_stop_arm_key(arm)]
                self.assertAlmostEqual(S - wide, from_edge, delta=0.02,
                                       msg=f"line station is {from_edge} m from the crossed road's edge")
                self.assertGreaterEqual(S - cw_edge, 1.2 - 1e-9, "line at least 4 ft before the crosswalk")
                # sign = S + 0.5 on the same painted station
                self.assertAlmostEqual(_sign_along(roads_list, None, stations), S + 0.5, delta=0.02)
                # existing line moves to S
                p = np.asarray(arm[3], float)[:2]
                u = np.asarray(arm[2], float)[:2]
                side = np.array([-u[1], u[0]])
                mid = p + u * 6.0
                out, stats = furniture.us_align_stop_lines(
                    [{"a": np.r_[mid + side * 1.0, 0.0], "b": np.r_[mid - side * 1.0, 0.0], "w": 0.45,
                      "stop": True}], roads_list, stations)
                self.assertEqual(stats["moved"], 1)
                moved = 0.5 * (np.asarray(out[0]["a"], float)[:2] + np.asarray(out[0]["b"], float)[:2])
                self.assertAlmostEqual(float((moved - p) @ u), S, delta=1e-6)
                # car: navgraph.build derives the same painted crosswalk itself and uses S, not the default/connector
                g = _graph_from_t(roads_list)
                sg = next(s for s in g["signals"] if s["j"] == "cJ")
                self.assertEqual(len(sg["app"]), 1)
                ap = sg["app"][0]
                q = np.asarray(ap[1:3], float)
                j = np.asarray(g["nodes"]["cJ"][:2], float)
                along = float((q - j) @ np.asarray([0.0, -1.0]))
                wanted = fn_ai(S, cw_edge)
                self.assertAlmostEqual(along, wanted, delta=0.05,
                                       msg="car AI stop uses the painted line station S, not the old default/connector")
                if tw == 9.0:
                    self.assertAlmostEqual(along, S + 2.7, delta=0.05)       # 12.2 + 2.7 = 14.9 m
                else:
                    self.assertAlmostEqual(wanted, S + 2.7, delta=1e-6)      # 18.7 + 2.7 = 21.4 m, uncapped
                    self.assertAlmostEqual(along, 21.4, delta=0.05)


    def test_crosswalk_at_the_other_end_of_a_short_piece_is_not_this_junction_s(self):
        """A crosswalk past the middle of a short road piece belongs to the junction at its other end: it must not
        pull this junction's line, sign or car back (real tiles: edge 38.6 m on a 46.6 m piece)."""
        roads_list = _roads()
        stem = next(r for r in roads_list if r[0] == "s")
        pts = np.array([[0.0, -46.6, 0.0], [0.0, 0.0, 0.0]])
        la, lo, _ = FRAME.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
        roads_list = [(fid, spec, pts if fid == "s" else p, float(np.mean(lo)) if fid == "s" else lon)
                      for fid, spec, p, lon in roads_list]
        arms = next(v for v in furniture._arms(roads_list).values() if len(v) == 3)
        arm = _stop_arm(arms)
        wide = max(a[1].width for a in arms) / 2
        half = arm[1].width / 2
        far_cw = [{"a": np.array([-half, -37.1, 0.0]), "b": np.array([half, -37.1, 0.0]), "w": 3.0}]
        far_line = {"a": np.array([-half, -41.0, 0.0]), "b": np.array([half, -41.0, 0.0]), "w": 0.45,
                    "stop": True}
        self.assertAlmostEqual(far_cw[0]["a"][1], -37.1, delta=0.0)
        self.assertAlmostEqual(arm[5], 46.6, delta=0.05)
        self.assertIsNone(furniture.us_crosswalk_edge(arm, far_cw),
                          "the far junction's crosswalk (edge 38.6 m) is not across this junction's approach")
        stations = furniture.us_stop_stations(roads_list, NO_SIG, "US", None, far_cw)
        S = stations[furniture.us_stop_arm_key(arm)]
        self.assertAlmostEqual(S, wide + 4.5, delta=1e-6, msg="no crosswalk of this junction: 4.5 m default")
        self.assertAlmostEqual(_sign_along(roads_list, None, stations), S + 0.5, delta=0.02)
        ai, _sig = _ai_along(roads_list, None, crosswalks=far_cw)
        self.assertAlmostEqual(ai, S + 2.7, delta=0.05, msg="car uses the same default station as line and sign")
        out, stats = furniture.us_align_stop_lines([far_line], roads_list, stations)
        self.assertEqual(stats["moved"], 0, "the far junction's stop line is not moved by this junction")
        self.assertTrue(np.array_equal(out[0]["a"], far_line["a"]), "the far line stays where it was")
        # a crosswalk on this side of the piece (its own junction) still counts
        near_cw = [{"a": np.array([-half, -8.0, 0.0]), "b": np.array([half, -8.0, 0.0]), "w": 3.0}]
        self.assertAlmostEqual(furniture.us_crosswalk_edge(arm, near_cw), 9.5, delta=1e-6)

    def test_us_stop_stations_skips_partial_junctions_outside_the_tile_near_box(self):
        """A tile's roads list can hold one long road passing near and only some arms of a junction outside its near
        box; its station must not be computed there (real tiles gave a bogus 7.5 m default beside the true 9.6 m)."""
        roads_list, arms, wide, pri, stations = _scene(stop_s=None)
        kw = {"box": (10.0, 10.0, 300.0, 300.0)}
        try:
            outside = furniture.us_stop_stations(roads_list, NO_SIG, "US", pri, None, **kw)
        except TypeError as e:
            self.fail(f"us_stop_stations must accept the tile near box to skip partial edge junctions: {e}")
        self.assertEqual(outside, {}, "no station for a junction outside the tile's road-near box")
        inside = furniture.us_stop_stations(roads_list, NO_SIG, "US", pri, None, box=(-100.0, -100.0, 100.0, 100.0))
        self.assertEqual(inside, stations, "a junction inside the box keeps the same shared station")

    def test_no_path_puts_sign_closer_than_todays_edge_plus_2_5(self):
        """Every station path (mapped, close mapped, default, crosswalk close/far, mapped inside crosswalk buffer)
        keeps the sign at least edge + 2.5 m from the junction (today's sign station) and the line outside the road."""
        fn = getattr(furniture, "us_stop_station", None)
        self.assertIsNotNone(fn, "the pure US station rule exists")
        for wide in (3.0, 4.5, 8.0, 12.0, 16.0):
            for mapped in (None, -5.0, wide, wide + 1.0, wide + 2.4, wide + 2.5, wide + 3.0, wide + 8.0, wide + 30.0):
                for cw_edge in (None, -2.0, wide - 1.0, wide + 0.2, wide + 1.0, wide + 5.0, wide + 20.0):
                    with self.subTest(wide=wide, mapped=mapped, cw_edge=cw_edge):
                        S = fn(wide, mapped, cw_edge)
                        self.assertGreaterEqual(S, wide + 2.5 - 1e-9,
                                                "line station at least 2.5 m beyond the edge in every path")
                        self.assertGreaterEqual(S + 0.5 - wide, 3.0 - 1e-9,
                                                "sign (S+0.5) at least 3.0 m from the edge, never nearer than old 2.5 m")
                        if cw_edge is not None:
                            self.assertGreaterEqual(S - cw_edge, 1.2 - 1e-9,
                                                    "still at least 4 ft before the crosswalk driver-side edge")

    def test_non_us_countries_keep_their_stop_station(self):
        """GB/DE/FR keep today's fixed station (sign edge + 2.5 m, AI edge + 2.0 m): the US station is US-only."""
        for country in ("GB", "DE", "FR"):
            with self.subTest(country=country):
                roads_list, arms, wide, pri, stations = _scene(stop_s=12.0, country=country)
                self.assertEqual(stations, {}, "no US station computed outside the US")
                self.assertAlmostEqual(_sign_along(roads_list, pri, None, country=country), wide + 2.5, delta=0.02,
                                       msg="non-US sign station unchanged")
                ai, sig = _ai_along(roads_list, pri, country=country)
                self.assertAlmostEqual(ai, wide + 2.0, delta=0.02, msg="non-US AI stop point unchanged")
                self.assertFalse(sig.get("calibrated"), "non-US stops are not marked US-calibrated")


BEND_STEM = ((0.0, 0.0), (0.0, -2.0), (-0.5, -4.0), (-2.0, -6.0), (-4.5, -8.0), (-7.5, -10.0),
             (-11.0, -12.0), (-15.0, -14.0))


def _arc_pose(points, station):
    pts = np.asarray(points, float)[:, :2]
    seg = pts[1:] - pts[:-1]
    L = np.hypot(seg[:, 0], seg[:, 1])
    ss = np.concatenate([[0.0], np.cumsum(L)])
    k = int(np.clip(np.searchsorted(ss, station, side="right") - 1, 0, len(L) - 1))
    t = (station - ss[k]) / L[k]
    return pts[k] + seg[k] * t, seg[k] / L[k]


def _roads_rows():
    return [
        dict(fid="w", cls="primary", width=8.6, pts=[(-100.0, 0.0), (0.0, 0.0)], cons=[("W", "start"), ("J", "end")]),
        dict(fid="e", cls="primary", width=8.6, pts=[(0.0, 0.0), (100.0, 0.0)], cons=[("J", "start"), ("E", "end")]),
        dict(fid="s", cls="residential", width=7.2, pts=[(0.0, -100.0), (0.0, 0.0)],
             cons=[("SFAR", "start"), ("J", "end")]),
    ]


def _bend_fixture():
    """ENU road rows of a T whose residential stem bends away (west) just after the junction."""
    stem_enu = np.array([(x, y, 0.0) for x, y in BEND_STEM[::-1]], float)
    rows = [
        dict(fid="w", cls="primary", width=8.6, pts=[(-100.0, 0.0), (0.0, 0.0)], cons=[("W", "start"), ("J", "end")]),
        dict(fid="e", cls="primary", width=8.6, pts=[(0.0, 0.0), (100.0, 0.0)], cons=[("J", "start"), ("E", "end")]),
        dict(fid="s", cls="residential", width=7.2, pts=[(float(p[0]), float(p[1])) for p in stem_enu],
             cons=[("SFAR", "start"), ("J", "end")]),
    ]
    return rows


def _bend_roads():
    roads_list = []
    for r in _bend_fixture():
        pts = np.array([(x, y, 0.0) for x, y in r["pts"]], float)
        la, lo, _ = FRAME.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
        spec = roads.Spec(r["width"], "paved", True, r["cls"], False, 2.5, 0)
        roads_list.append((r["fid"], spec, pts, float(np.mean(lo))))
    return roads_list


def _bend_scene():
    roads_list = _bend_roads()
    arms = furniture._arms(roads_list)
    arms = next(v for v in arms.values() if len(v) == 3 and any(a[0] == "s" for a in v))
    arm = next(a for a in arms if a[0] == "s")
    crosswalks = furniture.painted_crosswalks(roads_list, "US", False)
    stations = furniture.us_stop_stations(roads_list, NO_SIG, "US", None, crosswalks)
    return roads_list, arm, crosswalks, stations


def _arc_coords(points, q):
    """(arc length from the first point, signed lateral offset right of travel) of q projected on points."""
    pts = np.asarray(points, float)[:, :2]
    seg = pts[1:] - pts[:-1]
    L = np.hypot(seg[:, 0], seg[:, 1])
    ss = np.concatenate([[0.0], np.cumsum(L)])
    v = np.asarray(q, float)[:2] - pts[:-1]
    t = np.clip((v * seg).sum(1) / np.maximum(L * L, 1e-12), 0.0, 1.0)
    proj = pts[:-1] + t[:, None] * seg
    d = np.hypot(*(proj - np.asarray(q, float)[:2]).T)
    k = int(d.argmin())
    u = seg[k] / L[k]
    right = np.array([-u[1], u[0]])
    off = np.asarray(q, float)[:2] - proj[k]
    return float(ss[k] + t[k] * L[k]), float(off @ right)


def _ai_stop_bend():
    g = _graph_from_rows(_bend_fixture())
    sig = next(s for s in g["signals"] if s["kind"] == "stop" and any(a[0].startswith("ss_") for a in s["app"]))
    app = next(a for a in sig["app"] if a[0].startswith("ss_"))
    return app


def _graph_from_rows(rows):
    import test_navgraph
    spec_rows = [dict(pts=[tuple(map(float, p)) for p in r["pts"]], cls=r["cls"], width=r["width"], fid=r["fid"],
                      cons=r["cons"]) for r in rows]
    return test_navgraph._fixture_graph(spec_rows, country="US")


class UsStopBendTest(unittest.TestCase):
    def test_bending_approach_sign_and_ai_stop_follow_the_street_centerline(self):
        """A stem that bends right after the junction: the sign and AI stop are at their station along the bent
        centreline, laterally offset from the local tangent (not the junction's straight ray)."""
        roads_list, arm, crosswalks, stations = _bend_scene()
        S = stations[furniture.us_stop_arm_key(arm)]
        ai_station = furniture.us_stop_ai_station(S, furniture.us_crosswalk_edge(arm, crosswalks))
        sign_station = S + furniture.US_STOP_SIGN_BACK_M
        width = arm[1].width
        rows = furniture.junction_props(roads_list, (-300.0, -300.0, 300.0, 300.0), signals=NO_SIG, country="US",
                                        priority=None, stop_stations=stations)
        sign = next(r for r in rows if r[0] == furniture.G_STOP)
        q_sign = np.asarray(sign[1:3], float)
        app = _ai_stop_bend()
        q_ai = np.asarray(app[1:3], float)
        arc_s, lat_s = _arc_coords(BEND_STEM, q_sign)
        arc_a, lat_a = _arc_coords(BEND_STEM, q_ai)
        old_sign = np.array([width / 2 + 2.0, -(sign_station)])
        old_ai = np.array([width / 4, -(ai_station)])
        self.assertGreater(_arc_coords(BEND_STEM, old_ai)[1] - width / 2, 1.0,
                           "fixture: the old straight-ray AI point is off the bent pavement")
        self.assertAlmostEqual(arc_s, sign_station, delta=0.15,
                               msg="sign station measured along the bent street centreline")
        self.assertAlmostEqual(arc_a, ai_station, delta=0.15,
                               msg="AI stop station measured along the bent street centreline")
        self.assertGreater(lat_s, width / 2 + 0.9, "sign stands clear of the pavement on the local kerb side")
        self.assertLess(lat_s - width / 2, 3.0, "sign beside the bent road, not metres out on the grass")
        self.assertAlmostEqual(lat_a, width / 4, delta=0.05, msg="AI stop at the kerb-side half lane from the local tangent")
        self.assertLessEqual(lat_a - width / 2, 0.01, "AI stop on the pavement (off-pavement distance 0)")
        self.assertGreater(np.hypot(*(q_ai - old_ai)), 1.0, "AI stop moved off the old junction-tangent ray")
        self.assertGreater(np.hypot(*(q_sign - old_sign)), 1.0, "sign moved off the old junction-tangent ray")

    def test_bending_approach_sign_with_obstacle_context_follows_the_centerline_too(self):
        """The building/obstacle sign path (signplacement.arm_line + _visible_sign_spot) follows the same bent
        centreline and takes the kerb side from the local tangent."""
        import signplacement
        roads_list, arm, crosswalks, stations = _bend_scene()
        S = stations[furniture.us_stop_arm_key(arm)]
        width = arm[1].width
        rows = furniture.junction_props(roads_list, (-300.0, -300.0, 300.0, 300.0), signals=NO_SIG, country="US",
                                        priority=None, stop_stations=stations, sign_obstacles=signplacement.Context())
        sign = next(r for r in rows if r[0] == furniture.G_STOP)
        q = np.asarray(sign[1:3], float)
        arc, lat = _arc_coords(BEND_STEM, q)
        self.assertAlmostEqual(arc, S + furniture.US_STOP_SIGN_BACK_M, delta=0.15)
        self.assertGreater(lat, width / 2 + 0.9)
        self.assertLess(lat - width / 2, 3.0)
        self.assertAlmostEqual(float(sign[4]), float(furniture.approach_pose(_arc_pose(BEND_STEM, S + 0.5)[1],
                                                                            furniture.G_STOP, False)[1]), delta=0.2)

    def test_bending_approach_line_follows_the_street(self):
        """The stop line moved on the bent stem: at its station along the street, square to it, on the side coming in
        and on the pavement, for a half line and for one across the whole road, drawn either way round."""
        roads_list, arm, _, _ = _bend_scene()
        half = arm[1].width / 2
        for S in (8.8, 13.4):                                   # (the default, and the 30 ft clamp)
            at, t = _arc_pose(BEND_STEM, S)
            for inner, outer in ((0.2, half - 0.3), (-(half - 0.3), half - 0.3)):
                for flip in (False, True):
                    with self.subTest(station=S, inner=inner, flip=flip):
                        a, b = np.array([inner, -6.4, 0.0]), np.array([outer, -6.4, 0.0])
                        row = {"a": b if flip else a, "b": a if flip else b, "w": 0.45, "stop": True}
                        out, stats = furniture.us_align_stop_lines([row], roads_list,
                                                                   {furniture.us_stop_arm_key(arm): S})
                        self.assertEqual(stats["moved"], 1)
                        ends = [np.asarray(out[0][k], float)[:2] for k in ("a", "b")]
                        right = np.array([-t[1], t[0]])          # of the traffic coming in, along -t
                        got = [float((e - at) @ right) for e in ends]
                        self.assertTrue(np.allclose([(e - at) @ t for e in ends], 0.0, atol=1e-6), "square, at S")
                        self.assertTrue(np.allclose(got[::-1] if flip else got, [inner, outer], atol=1e-6), got)

    def test_straight_approach_sign_and_ai_stop_keep_their_coordinates(self):
        """Straight T with its painted crosswalk: sign and AI stop coordinates are exactly the straight-ray ones."""
        roads_list, arms, wide, pri, _ = _scene(stop_s=None)
        crosswalks = furniture.painted_crosswalks(roads_list, "US", False)
        stations = furniture.us_stop_stations(roads_list, NO_SIG, "US", pri, crosswalks)
        rows = furniture.junction_props(roads_list, (-300.0, -300.0, 300.0, 300.0), signals=NO_SIG, country="US",
                                        priority=pri, stop_stations=stations)
        sign = next(r for r in rows if r[0] == furniture.G_STOP)
        self.assertEqual((sign[1], sign[2]), (5.6, -15.5), "straight approach sign unchanged")
        g = _graph_from_rows(_roads_rows())
        sig = next(s for s in g["signals"] if s["j"] == "cJ")
        ap = next(a for a in sig["app"] if a[0].startswith("ss_"))
        self.assertEqual((ap[1], ap[2]), (1.8, -17.7), "straight approach AI stop unchanged")


def _stem_roads(stem, width=7.2, tw=8.6, z=0.0):
    """The T at the frame origin with the stem's points given from the junction outward; z: its slope (m per m)."""
    out = [r for r in _t_roads(tw) if r[0] != "s"]
    p = np.array([(x, y) for x, y in stem[::-1]], float)
    pts = np.column_stack([p, z * np.hypot(p[:, 0], p[:, 1])])
    _la, lo, _ = FRAME.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
    return out + [("s", roads.Spec(width, "paved", True, "residential", False, 2.5, 0), pts, float(np.mean(lo)))]


def _stem_arm(roads_list):
    return next(a for v in furniture._arms(roads_list).values() if len(v) == 3 for a in v if a[0] == "s")


def _across(y, half=3.6, w=3.0, stop=False, inner=None):
    """A crosswalk (or stop line) row across a straight south stem at y."""
    row = {"a": np.array([-half if inner is None else inner, y, 0.0]), "b": np.array([half, y, 0.0]), "w": w}
    return dict(row, stop=True) if stop else row


class UsStopShortAndBentTest(unittest.TestCase):
    """The review of PR #2549: short pieces, and bends whose next vertex is far off."""

    def _signs(self, roads_list, stations, **kw):
        rows = furniture.junction_props(roads_list, (-300.0, -300.0, 300.0, 300.0), signals=NO_SIG, country="US",
                                        priority=None, stop_stations=stations, **kw)
        return [r for r in rows if r[0] == furniture.G_STOP]

    def test_a_short_approach_keeps_its_stop_sign(self):
        """A 9 m piece: the line's station and the sign behind it come nearer, on the piece; no lost sign."""
        import signplacement
        roads_list = _stem_roads([(0.0, 0.0), (0.0, -9.0)])
        stations = furniture.us_stop_stations(roads_list, NO_SIG, "US", None, [])
        signs = self._signs(roads_list, stations, sign_obstacles=signplacement.Context())
        self.assertEqual(len(signs), 1, "the sign of a short approach")
        self.assertGreaterEqual(-signs[0][2], 4.3 + 2.5 - 0.01)
        self.assertLessEqual(-signs[0][2], 9.0)

    def test_a_sign_with_no_room_behind_the_line_stands_where_it_did(self):
        """Only the search from the crossed road's edge finds a place: that one, not none."""
        line = np.array([[0.0, 0.0, 0.0], [0.0, -9.0, 0.0]])
        spec = roads.Spec(7.2, "paved", True, "residential", False, 2.5, 0)

        class Free:
            def visible(self, *_a):
                return True
        import signplacement
        q, _yaw, _z = furniture._visible_sign_spot(line, spec, 4.3, furniture.G_STOP, False, Free(),
                                                   signplacement.Context(), 0.15, start=9.3)
        self.assertIsNotNone(q)
        self.assertAlmostEqual(-float(q[1]), 6.8, delta=0.01)

    def test_a_bend_before_a_far_vertex_is_not_straight(self):
        """The stem turns after 2 m and its next vertex is 48 m on: the station lies on the road, not on the ray."""
        line = np.array([[0.0, 0.0], [0.0, -2.0], [-30.0, -40.0]])
        at, t = furniture.arm_station_pose(line, 9.3, (0.0, -1.0))
        want, wt = _arc_pose(line, 9.3)
        self.assertTrue(np.allclose(at, want, atol=1e-6), at)
        self.assertTrue(np.allclose(t, wt, atol=1e-9))
        # a bend past the station + 12 m leaves the straight answer as it is, bit for bit
        at, t = furniture.arm_station_pose(np.array([[0.0, 0.0], [0.0, -22.0], [-30.0, -60.0]]), 9.3, (0.0, -1.0))
        self.assertEqual((at.tolist(), t.tolist()), ([0.0, -9.3], [0.0, -1.0]))

    def test_the_line_clears_the_painted_crosswalk_on_a_bend(self):
        """junctions.find paints on the chord to 10 m out: the line keeps its 1.2 m from the crosswalk there."""
        for deg, turn in ((20.0, 2.0), (30.0, 2.0), (-30.0, 2.0), (10.0, 6.0)):
            with self.subTest(bend=deg, after=turn):
                r = math.radians(deg)
                stem = [(0.0, 0.0), (0.0, -turn), (40.0 * math.sin(r), -turn - 40.0 * math.cos(r))]
                roads_list = _stem_roads(stem)
                arm = _stem_arm(roads_list)
                cw = furniture.painted_crosswalks(roads_list, "US", False)
                stations = furniture.us_stop_stations(roads_list, NO_SIG, "US", None, cw)
                S = stations[furniture.us_stop_arm_key(arm)]
                zebras = [c for c in cw if not c.get("stop") and 0.5 * (c["a"] + c["b"])[1] < -4.0]
                self.assertEqual(len(zebras), 1, "fixture: one crosswalk across the stem")
                a, b = (np.asarray(zebras[0][k], float)[:2] for k in "ab")
                t = (b - a) / np.hypot(*(b - a))
                n = np.array([-t[1], t[0]])
                n = n if n[1] < 0 else -n
                out, _stats = furniture.us_align_stop_lines(cw, roads_list, stations)
                lines = [c for c in out if c.get("stop") and 0.5 * (c["a"] + c["b"])[1] < -4.0]
                self.assertEqual(len(lines), 1)
                far = min(float((np.asarray(lines[0][k], float)[:2] - a) @ n) for k in "ab")
                self.assertGreaterEqual(far - zebras[0]["w"] / 2, 1.1, "line at least 4 ft before the crosswalk")
                sign = self._signs(roads_list, stations)[0]
                self.assertAlmostEqual(_arc_coords(stem, sign[1:3])[0], S + 0.5, delta=0.1)

    def test_a_short_piece_s_own_crosswalk_counts_past_its_middle(self):
        """15 m piece, crosswalk 8 m out with its stop line behind it: both are this junction's."""
        roads_list = _stem_roads([(0.0, 0.0), (0.0, -15.0)])
        arm = _stem_arm(roads_list)
        rows = [_across(-8.0), _across(-10.725, half=3.3, w=0.45, stop=True, inner=0.2)]
        stations = furniture.us_stop_stations(roads_list, NO_SIG, "US", None, rows)
        S = stations[furniture.us_stop_arm_key(arm)]
        self.assertAlmostEqual(S, 10.7, delta=1e-6)
        out, _stats = furniture.us_align_stop_lines(rows, roads_list, stations)
        self.assertAlmostEqual(float(out[1]["a"][1]), -S, delta=1e-6)
        self.assertGreater(-self._signs(roads_list, stations)[0][2], 9.5, "the sign not beside the crosswalk")
        ai, _sig = _ai_along(roads_list, None, crosswalks=rows)
        self.assertGreater(ai, S)
        self.assertLessEqual(ai, 15.0 - furniture.US_STOP_AI_END_M + 1e-6)

    def test_the_other_junction_s_line_on_this_half_is_left_alone(self):
        """The junction at the far end of the 15 m piece painted the pair: its line stays where it is."""
        roads_list = _stem_roads([(0.0, 0.0), (0.0, -15.0)])
        rows = [_across(-7.0), _across(-4.275, half=-0.2, w=0.45, stop=True, inner=-3.3)]
        stations = furniture.us_stop_stations(roads_list, NO_SIG, "US", None, rows)
        self.assertEqual(len(stations), 1)
        out, stats = furniture.us_align_stop_lines(rows, roads_list, stations)
        self.assertEqual(stats["moved"], 0)
        self.assertIs(out[1], rows[1])

    def test_line_and_car_stay_on_a_short_block(self):
        """Wide crossed road, 15-16 m block: neither the line nor the AI stop point runs past the next junction."""
        for length in (9.0, 15.0, 16.0):
            for wide in (4.3, 8.0):
                with self.subTest(length=length, wide=wide):
                    S = furniture.us_stop_station(wide, length=length)
                    ai = furniture.us_stop_ai_station(S, length=length)
                    self.assertGreaterEqual(S, wide + 2.5)
                    self.assertLessEqual(S, max(wide + 2.5, length - 1.0))
                    self.assertGreaterEqual(ai, S)
                    self.assertLessEqual(ai, max(S, length - 3.0))
        self.assertEqual(furniture.us_stop_ai_station(furniture.us_stop_station(8.0, length=100.0), length=100.0), 15.2)

    def test_the_nearest_of_two_mapped_stops_in_any_order(self):
        roads_list = _roads()
        arms = next(v for v in furniture._arms(roads_list).values() if len(v) == 3)
        arm = _stop_arm(arms)
        two = np.array([[0.0, -12.0, 1.0, 0.0, 0.0], [0.0, -8.0, 1.0, 0.0, 0.0]])
        for rows in (two, two[::-1]):
            self.assertAlmostEqual(furniture.us_mapped_stop_s(arms, arm, rows), 8.0, delta=1e-9)

    def test_a_moved_line_takes_the_road_s_height(self):
        roads_list = _stem_roads([(0.0, 0.0), (0.0, -60.0)], z=0.1)
        row = _across(-6.0, half=3.3, w=0.45, stop=True, inner=0.2)
        row["a"][2] = row["b"][2] = 0.6
        out, _stats = furniture.us_align_stop_lines([row], roads_list,
                                                    {furniture.us_stop_arm_key(_stem_arm(roads_list)): 9.0})
        self.assertAlmostEqual(float(out[0]["a"][2]), 0.9, delta=1e-6)
        self.assertAlmostEqual(float(out[0]["b"][2]), 0.9, delta=1e-6)


class UsStopLinePassTest(unittest.TestCase):
    def test_existing_line_moves_to_the_shared_station_and_no_line_is_added(self):
        fn = getattr(furniture, "us_align_stop_lines", None)
        self.assertIsNotNone(fn, "the US stop-line pass exists")
        roads_list, arms, wide, pri, stations = _scene(stop_s=12.0)
        arm = _stop_arm(arms)
        u = np.asarray(arm[2], float)[:2]
        p = np.asarray(arm[3], float)[:2]
        mid = p + u * 6.8
        half = arm[1].width / 4
        side = np.array([-u[1], u[0]])
        stop_row = {"a": np.r_[mid + side * half, 0.0], "b": np.r_[mid - side * half, 0.0], "w": 0.45, "stop": True}
        cw = [{"a": np.r_[mid + side * 3.6, 0.0], "b": np.r_[mid - side * 3.6, 0.0], "w": 3.0}]
        out, stats = fn(cw, roads_list, stations)
        self.assertEqual(len([c for c in out if c.get("stop")]), 0, "no painted line added where there was none")
        out, stats = fn([cw[0], stop_row], roads_list, stations)
        lines = [c for c in out if c.get("stop")]
        self.assertEqual(len(lines), 1)
        moved = 0.5 * (np.asarray(lines[0]["a"], float)[:2] + np.asarray(lines[0]["b"], float)[:2])
        self.assertAlmostEqual(float((moved - p) @ u), stations[furniture.us_stop_arm_key(arm)], delta=1e-6,
                               msg="existing stop line at S")
        self.assertEqual(stats["moved"], 1)

    def test_duplicate_lines_on_one_arm_collapse_to_one(self):
        """BNE_NODE_MARKINGS' mapped line plus junctions.find's line on the same arm leave one line, at S."""
        fn = getattr(furniture, "us_align_stop_lines", None)
        self.assertIsNotNone(fn, "the US stop-line pass exists")
        roads_list, arms, wide, pri, stations = _scene(stop_s=12.0)
        arm = _stop_arm(arms)
        u = np.asarray(arm[2], float)[:2]
        p = np.asarray(arm[3], float)[:2]
        side = np.array([-u[1], u[0]])
        rows = []
        for along in (6.8, 12.0):
            mid = p + u * along
            rows.append({"a": np.r_[mid + side * 1.5, 0.0], "b": np.r_[mid - side * 1.5, 0.0], "w": 0.45,
                         "stop": True})
        out, stats = fn(rows, roads_list, stations)
        lines = [c for c in out if c.get("stop")]
        self.assertEqual(len(lines), 1, "one stop line per US stop arm, never a duplicate")
        self.assertEqual(stats["dropped"], 1)
        moved = 0.5 * (np.asarray(lines[0]["a"], float)[:2] + np.asarray(lines[0]["b"], float)[:2])
        self.assertAlmostEqual(float((moved - p) @ u), stations[furniture.us_stop_arm_key(arm)], delta=1e-6)

    def test_non_us_lines_are_untouched(self):
        roads_list, arms, wide, pri, stations = _scene(stop_s=12.0, country="GB")
        fn = getattr(furniture, "us_align_stop_lines", None)
        self.assertIsNotNone(fn, "the US stop-line pass exists")
        arm = _stop_arm(arms)
        u = np.asarray(arm[2], float)[:2]
        p = np.asarray(arm[3], float)[:2]
        mid = p + u * 6.8
        row = {"a": np.r_[mid + np.array([1.0, 0.0]), 0.0], "b": np.r_[mid - np.array([1.0, 0.0]), 0.0],
               "w": 0.45, "stop": True}
        out, stats = fn([row], roads_list, stations)
        self.assertEqual(stats["moved"], 0)
        self.assertIs(out[0], row, "non-US stop line left exactly as it was")


if __name__ == "__main__":
    unittest.main()
