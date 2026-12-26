"""bridgerailings (BNE_BRIDGE_RAILINGS): which decks take the railing, and the railing's mesh."""
import os
import sys
import unittest
import unittest.mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bridgerailings as br  # noqa: E402
import roadmesh  # noqa: E402


def _run(deck, x0=0.0, x1=40.0, y=5.0):
    edge = np.column_stack((np.linspace(x0, x1, 9), np.full(9, y)))
    return {"deck": deck, "edge": edge, "out": np.tile([0.0, 1.0], (9, 1)), "z": np.full(9, 12.0),
            "v": np.linspace(0, 4, 9), "mid": edge, "ends": []}


def _frame_at(lat, lon):
    class Frame:
        def enu_to_geodetic(self, e, n, u=0.0):
            return lat + np.asarray(n) / 111e3, lon + np.asarray(e) / 75e3, 0.0
    return Frame()


def _de(_frame, p):
    return "DE" if p[0] < 3000 else "FR"


class Decks(unittest.TestCase):
    def test_off_by_default(self):
        with unittest.mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BNE_BRIDGE_RAILINGS", None)
            self.assertEqual(br.railing_decks(None, [_run(0)], country_fn=_de), {})
            self.assertEqual(br.key(None, None), ())

    def test_country_and_mapped_rails(self):
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            runs = [_run(0), _run(1, 2000.0, 2040.0), _run(-1, 4000.0, 4040.0)]
            # deck 1 has a mapped guard rail (the map's rail wins); deck -1 (a road-system face) lies in France
            self.assertEqual(br.railing_decks(None, runs, mapped={1}, country_fn=_de), {0: False})

    def test_country_at_each_runs_own_middle(self):
        """Two bridges 200 m apart on either side of a border: each its own country's edge, in either order (the answer
        was kept per 500 m square and the first run's served both: the automated review of PR #1587, 2026-12-22)."""
        de, fr = _run(0, 2880.0, 2920.0), _run(1, 3080.0, 3120.0)
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            self.assertEqual(br.railing_decks(None, [de, fr], country_fn=_de), {0: False})
            self.assertEqual(br.railing_decks(None, [fr, de], country_fn=_de), {0: False})

    def test_towns_asked_for_this_edges_bridges_only(self):
        """The whole-bridge walk reads map cells, and one not at hand faults the tile: only the decks that take the edge
        are walked, none abroad or with a mapped rail (the automated review of PR #1587, 2026-12-22)."""
        asked = []

        def towns(runs):
            asked.append([r["fid"] for r in runs])
            return {"a": True}
        runs = [dict(_run(0), fid="a"), dict(_run(1), fid="railed"), dict(_run(2, 5000.0, 5040.0), fid="abroad")]
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            self.assertEqual(br.railing_decks(None, runs, mapped={1}, country_fn=_de, towns=towns), {0: True})
            self.assertEqual(asked, [["a"]])
            self.assertEqual(br.railing_decks(None, runs[2:], country_fn=_de, towns=towns), {})
            self.assertEqual(asked, [["a"]], "none abroad")

    def test_key_names_the_border_data(self):
        """The maintainer's review of PR #1587 (2026-12-01): the mesh depends on the border index, so its identity is
        in the key while the railings are on, for a tile that meets Germany (designs.near) and for no other."""
        import germany
        box = (-500.0, -500.0, 500.0, 500.0)
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            with unittest.mock.patch.object(germany, "signature", return_value="bands-v1:abc"):
                self.assertEqual(br.key(_frame_at(47.858, 7.690), box), (br.VERSION, "bands-v1:abc"))
            absent = "bands-v1:abc" + germany.ABSENT
            with unittest.mock.patch.object(germany, "signature", return_value=absent):
                self.assertEqual(br.key(_frame_at(47.858, 7.690), box), (br.VERSION, absent), "no border data: keyed apart")

    def test_applies_where_the_key_names_the_edge(self):
        box = (0.0, 0.0, 100.0, 100.0)
        for on, lat, lon, want in (("on", 47.85, 7.70, True), ("on", 39.29, -76.61, False), ("off", 47.85, 7.70, False)):
            with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": on}):
                self.assertEqual(br.applies(_frame_at(lat, lon), box), want)
                if not want:
                    self.assertEqual(br.key(_frame_at(lat, lon), box), ())

    def test_key_away_from_germany_asks_no_border_data(self):
        """Baltimore downloads no borders (germany.py): a tile away from germany.BOX keeps its key as before."""
        import germany
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}),                 unittest.mock.patch.object(germany, "signature") as sig:
            self.assertEqual(br.key(_frame_at(39.29, -76.61), (-500.0, -500.0, 500.0, 500.0)), ())
        sig.assert_not_called()

    def test_failed_border_lookup_faults(self):
        """A border lookup that fails leaves the stock parapet and the build is not kept (revisit.fault)."""
        import germany
        import revisit

        class Frame:            # (St. Ilgen, Sulzburg-Laufen, round the origin)
            def enu_to_geodetic(self, e, n, u=0.0):
                return 47.858 + np.asarray(n) / 111e3, 7.690 + np.asarray(e) / 75e3, 0.0
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            with unittest.mock.patch.object(germany, "_index", return_value=None), revisit.scope() as short:
                self.assertEqual(br.railing_decks(Frame(), [_run(0)]), {})
            self.assertGreater(short.n, 0, "the default lookup failed: faulted")

            def broken(_frame, _p):
                raise OSError("band file gone")
            with revisit.scope() as short:
                self.assertEqual(br.railing_decks(None, [_run(0)], country_fn=broken), {})
            self.assertGreater(short.n, 0, "a lookup that raised: faulted")
            with unittest.mock.patch.object(germany, "_index", return_value=_Bands("DE")), revisit.scope() as short:
                self.assertEqual(br.railing_decks(Frame(), [_run(0)]), {0: False})
            self.assertEqual(short.n, 0, "a lookup that answers: kept")


class _Bands:
    def __init__(self, code):
        self.code = code

    def codes_at(self, pts):
        return [self.code] * len(pts)


class _Spec:
    def __init__(self, urban=False, cls="secondary", kmh=100.0):
        self.urban, self.cls, self.kmh, self.width = urban, cls, kmh, 6.0


class Town(unittest.TestCase):
    def test_in_town(self):
        self.assertTrue(br.in_town(_Spec(cls="residential", kmh=30.0)), "St. Ilgen's Meiergasse")
        self.assertTrue(br.in_town(_Spec(cls="tertiary", kmh=50.0)))
        self.assertTrue(br.in_town(_Spec(urban=True)))
        self.assertFalse(br.in_town(_Spec(cls="secondary", kmh=100.0)), "the L 125")
        self.assertFalse(br.in_town(_Spec(cls="tertiary", kmh=None)))

    def test_approach_not_the_street_under(self):
        approach = (_Spec(cls="residential", kmh=30.0), np.array([[-60.0, 0.0], [-2.0, 0.0]]))   # in town
        under = (_Spec(), np.array([[0.0, -30.0], [0.0, 30.0]]))          # a rural road crossing under the end
        p, d = np.array([0.0, 0.0]), np.array([-1.0, 0.0])
        self.assertTrue(br.in_town(br._approach(p, d, [approach, under])[1]))
        self.assertIsNone(br._approach(p, d, [under]), "a crossing road is not the bridge's own")
        self.assertIsNone(br._approach(p, d, []), "none near: rural, the guard rail stays")
        far = (_Spec(urban=True), np.array([[-200.0, 0.0], [-150.0, 0.0]]))
        self.assertIsNone(br._approach(p, d, [far]))

    def test_railing_decks_carry_town(self):
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            run = dict(_run(0), fid="b1")
            self.assertEqual(br.railing_decks(None, [run], country_fn=_de, towns={"b1": True}), {0: True})
            self.assertEqual(br.railing_decks(None, [run], country_fn=_de), {0: False}, "not classified: rural")


def _line(x0, x1, y=0.0):
    return np.column_stack((np.linspace(x0, x1, 7), np.full(7, y)))


class _Map:
    """chain_town's near(p) over a made-up map: every line with a point within TOWN_REACH_M + JOIN_M of p (a tile's
    cells round the point; a long way's copies in two cells as two lines)."""

    def __init__(self, bridges, ground):
        self.bridges, self.ground = bridges, ground

    def __call__(self, p):
        r = br.TOWN_REACH_M + br.JOIN_M

        def close(line):
            line = np.asarray(line, np.float64)
            dense = np.concatenate([np.linspace(a, b, 50) for a, b in zip(line[:-1], line[1:])])
            return bool((np.hypot(*(dense - p).T) <= r).any())
        return ([(f, ln) for f, ln in self.bridges if close(ln)], [(s, ln) for s, ln in self.ground if close(ln)])


class WholeBridge(unittest.TestCase):
    """The maintainer's review of PR #1587 (2026-12-01): one long bridge, one edge in every tile it crosses."""

    VILLAGE = (_Spec(cls="residential", kmh=30.0), np.array([[-60.0, 0.0], [0.0, 0.0]]))
    COUNTRY_ROAD = (_Spec(cls="secondary", kmh=100.0), np.array([[900.0, 0.0], [960.0, 0.0]]))
    VILLAGE_FAR = (_Spec(cls="residential", kmh=30.0), np.array([[900.0, 0.0], [960.0, 0.0]]))
    UNDER = (_Spec(cls="residential", kmh=30.0), np.array([[450.0, -40.0], [450.0, 40.0]]))   # a street under it

    def _map(self, ground):
        # a 900 m bridge of three ways, the middle one in two cells (copies overlapping by 50 m)
        return _Map([("a", _line(0.0, 300.0)), ("b", _line(300.0, 475.0)), ("b", _line(425.0, 600.0)),
                     ("c", _line(600.0, 900.0))], ground)

    def test_two_tiles_one_edge(self):
        """The approaches are in the end tiles only: the tile in the bridge's middle takes the same town edge."""
        near = self._map([self.VILLAGE, self.VILLAGE_FAR, self.UNDER])
        end_tile = [dict(_run(0, 10.0, 290.0, 5.0), fid="a")]          # with the village street at x < 0
        mid_tile = [dict(_run(0, 310.0, 590.0, 5.0), fid="b")]         # no approach within 300 m of it
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            t_end, t_mid = br.bridge_towns(end_tile, near), br.bridge_towns(mid_tile, near)
            self.assertEqual(t_end, {"a": True, "b": True, "c": True})
            self.assertEqual(t_mid, t_end)
            d_end = br.railing_decks(None, end_tile, country_fn=_de, towns=t_end)
            d_mid = br.railing_decks(None, mid_tile, country_fn=_de, towns=t_mid)
        self.assertEqual(d_end, {0: True})
        self.assertEqual(d_mid, d_end)
        # the cap as wide in both tiles (rural in the middle tile was CAP_W_M - TOWN_CAP_W_M = 0.70 m wider)
        widths = []
        for run in (end_tile[0], mid_tile[0]):
            (cp, _ct, _cu), _steel = br.mesh(run["edge"], run["out"], run["z"], d_end[0])
            widths.append(float(cp[:, 1].max() - cp[:, 1].min()))
        self.assertAlmostEqual(widths[0], widths[1], places=9)
        self.assertAlmostEqual(widths[0], br.TOWN_CAP_W_M, places=6)

    def test_one_rural_end_is_rural(self):
        """The user's ruling (2026-12-02): a bridge from a village street onto a 100 km/h road is rural in every tile
        (the guard rail follows the faster road); one with no approach at any end keeps the default (rural)."""
        near = self._map([self.VILLAGE, self.COUNTRY_ROAD, self.UNDER])
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            for x0, f in ((10.0, "a"), (310.0, "b"), (610.0, "c")):
                got = br.bridge_towns([dict(_run(0, x0, x0 + 280.0, 5.0), fid=f)], near)
                self.assertEqual(got, {"a": False, "b": False, "c": False})
        self.assertEqual(br.chain_town([("a", _line(0.0, 300.0))], self._map([])), (False, {"a", "b", "c"}))

    def test_rural_bridge_rural_in_every_tile(self):
        near = self._map([(_Spec(), self.VILLAGE[1]), self.COUNTRY_ROAD, self.UNDER])
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            for x0 in (10.0, 310.0, 610.0):
                got = br.bridge_towns([dict(_run(0, x0, x0 + 280.0, 5.0), fid="abc"[int(x0 // 300)])], near)
                self.assertEqual(got, {"a": False, "b": False, "c": False}, "the street under it is no approach")

    def test_chain_town_ends(self):
        town, fids = br.chain_town([("b", _line(300.0, 475.0))], self._map([self.COUNTRY_ROAD]))
        self.assertEqual((town, fids), (False, {"a", "b", "c"}))
        town, _f = br.chain_town([("b", _line(300.0, 475.0))], self._map([self.VILLAGE]))
        self.assertTrue(town, "an end with no approach found counts for nothing")
        town, _f = br.chain_town([("c", _line(600.0, 900.0))],
                                 self._map([(_Spec(cls="tertiary", kmh=50.0), self.COUNTRY_ROAD[1])]))
        self.assertTrue(town, "50 km/h at the far end")

    def test_ramp_from_a_bridges_middle(self):
        """A ramp bridge that leaves another's middle for a 100 km/h road (the automated review, 2026-12-22): each its
        own edge, the same whichever of the two a tile holds, and first or second."""
        ramp = np.array([[450.0, 0.0], [600.0, -40.0], [750.0, -80.0]])
        out = (_Spec(cls="secondary", kmh=100.0), np.array([[750.0, -80.0], [825.0, -100.0]]))
        near = _Map([("main", _line(0.0, 900.0)), ("ramp", ramp)], [self.VILLAGE, self.VILLAGE_FAR, out])
        main = dict(_run(0, 310.0, 590.0, 5.0), fid="main")
        side = dict(_run(1), edge=ramp + [0.0, 5.0], fid="ramp")
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            self.assertEqual(br.bridge_towns([main], near), {"main": True})
            self.assertEqual(br.bridge_towns([side], near), {"ramp": False})
            self.assertEqual(br.bridge_towns([side, main], near), {"main": True, "ramp": False})
            self.assertEqual(br.bridge_towns([main, side], near), {"main": True, "ramp": False})

    def test_ramp_without_an_approach(self):
        """A short piece between the middles of other bridges, or ending with no road near: the edge of the bridge it
        ends on, through another such piece too (Freiburg, OSM service ramps at 47.991, 7.856)."""
        ramp = np.array([[450.0, 0.0], [500.0, -15.0], [550.0, -30.0]])
        spur = np.array([[500.0, -15.0], [540.0, -20.0], [580.0, -25.0]])
        for far, want in ((self.VILLAGE_FAR, True), (self.COUNTRY_ROAD, False)):
            near = _Map([("main", _line(0.0, 900.0)), ("ramp", ramp), ("spur", spur)], [self.VILLAGE, far])
            for f, ln in (("ramp", ramp), ("spur", spur), ("main", _line(0.0, 900.0))):
                self.assertEqual(br.chain_town([(f, ln)], near), (want, {f}), f)

    def test_ramp_from_a_shared_end(self):
        """The main bridge mapped as two ways that meet where the ramp leaves: one bridge, from every part of it."""
        ramp = np.array([[450.0, 0.0], [600.0, -40.0], [750.0, -80.0]])
        out = (_Spec(cls="secondary", kmh=100.0), np.array([[750.0, -80.0], [825.0, -100.0]]))
        lines = {"m1": _line(0.0, 450.0), "m2": _line(450.0, 900.0), "ramp": ramp}
        near = _Map(list(lines.items()), [self.VILLAGE, out])
        self.assertEqual({f: br.chain_town([(f, ln)], near) for f, ln in lines.items()},
                         {f: (False, set(lines)) for f in lines})

    def test_lane_section_fid(self):
        near = self._map([self.VILLAGE])
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            got = br.bridge_towns([dict(_run(0, 310.0, 590.0, 5.0), fid="b~lanes0-1")], near)
        self.assertTrue(got["b~lanes0-1"])

    def test_off(self):
        with unittest.mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BNE_BRIDGE_RAILINGS", None)
            self.assertEqual(br.bridge_towns([dict(_run(0), fid="a")], self._map([self.VILLAGE])), {})
            self.assertEqual(br.tile_towns(None, [dict(_run(0), fid="a")], None, None), {})

    def test_parapet_runs_carry_fid(self):
        runs = roadmesh.parapet_runs(Deck.CHUNKS)
        self.assertEqual({r["fid"] for r in runs}, {"railed", "plain"})

    def test_face_runs_keep_their_own_fid(self):
        """The road system's runs (BNE_ROADSYS=surface) ride on one chunk without a fid and name their bridge
        themselves: that name reaches the town answer (St. Ilgen's Meiergasse, 2026-12-22)."""
        def face(y, fid):
            r = _run(0, 310.0, 590.0, y)
            return dict(r, inner=r["edge"], line=r["edge"], nose=False, fid=fid)
        chunks = [{"tri": True, "deck_runs": [face(5.0, "b"), face(-5.0, "b"), face(60.0, None)]}]
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "off"}):
            self.assertEqual([r["deck"] for r in roadmesh.parapet_runs(chunks)], [-1, -1, -1], "off: as before")
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}):
            self.assertEqual([r["deck"] for r in roadmesh.parapet_runs(chunks)], [-1, -1, -1], "away from Germany")
            runs = roadmesh.parapet_runs(chunks, per_bridge=True)
            self.assertEqual([r["fid"] for r in runs], ["b", "b", None])
            self.assertEqual([r["deck"] for r in runs], [-1, -1, -2], "a deck per bridge")
            towns = br.bridge_towns(runs, self._map([self.VILLAGE, self.VILLAGE_FAR]))
            got = br.railing_decks(None, runs, country_fn=_de, towns=towns)
        self.assertEqual(got, {-1: True, -2: False})

    def test_nearest_part_names_a_run(self):
        """roadsurf3_decks' runs: the part the run lies along, by height too (a bridge over a bridge)."""
        import roadsurf3_decks
        x = np.linspace(0.0, 100.0, 11)
        parts = [("low", None, np.c_[x, np.full(11, 0.0), np.full(11, 10.0)], 0.0),
                 ("high", None, np.c_[x, np.full(11, 2.0), np.full(11, 20.0)], 0.0)]
        run = np.c_[x, np.full(11, 4.0), np.full(11, 10.0), np.zeros(11), np.ones(11)]
        self.assertEqual(roadsurf3_decks.run_fid(parts, run), "low")

    def test_cell_not_at_hand_faults(self):
        import revisit

        class Frame:
            def enu_to_geodetic(self, e, n, u=0.0):
                return 47.85 + np.asarray(n) / 111e3, 7.70 + np.asarray(e) / 75e3, 0.0
        near = br._MapNear(Frame(), lambda key: None, lambda f: [])
        with revisit.scope() as short:
            self.assertEqual(near(np.array([0.0, 0.0])), ([], []))
        self.assertGreater(short.n, 0)

    def test_tile_towns_failure_is_not_the_tiles(self):
        """A cell that raises while the town is classified: no exception into the deck build, every bridge rural, the
        build faulted (not kept)."""
        import revisit

        def broken(_key):
            raise OSError("cell gone")
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}), revisit.scope() as short:
            got = br.tile_towns(_frame_at(47.85, 7.70), [dict(_run(0), fid="a")], broken, lambda f: [])
        self.assertEqual(got, {})
        self.assertGreater(short.n, 0)

    def test_map_near_reads_the_cells(self):
        """tile_towns through _MapNear: the bridge and its village approach come from (fake) cells' features, the same
        answer for the end tile and a tile in the middle."""
        import mapcells
        import mapgeom
        import roads
        frame = _frame_at(47.85, 7.70)
        village = _Spec(cls="residential", kmh=30.0)
        lines = {"b1": _line(0.0, 300.0), "b2": _line(300.0, 600.0), "g1": np.array([[-60.0, 0.0], [0.0, 0.0]]),
                 "g2": np.array([[600.0, 0.0], [660.0, 0.0]])}

        class Feats:
            ids = list(lines)

            def __len__(self):
                return len(self.ids)

            def boxes(self, _frame):
                return np.array([[*ln.min(axis=0), *ln.max(axis=0)] for ln in lines.values()])
        feats = Feats()
        with unittest.mock.patch.dict(os.environ, {"BNE_BRIDGE_RAILINGS": "on"}),                 unittest.mock.patch.object(mapcells, "cells_for_bbox", return_value=["c"]),                 unittest.mock.patch.object(roads, "bridge_specs", lambda f: [village if str(i).startswith("b") else None
                                                                              for i in f.ids]),                 unittest.mock.patch.object(roads, "bridge_parts", lambda f, i: [str(f.ids[i])]),                 unittest.mock.patch.object(roads, "ground_parts", lambda f, i: [str(f.ids[i])]),                 unittest.mock.patch.object(mapgeom, "enu_xy", lambda f, fr, ring: (lines[ring][:, 0], lines[ring][:, 1])):
            specs = lambda f: [None if str(i).startswith("b") else village for i in f.ids]     # noqa: E731
            for fid, x0 in (("b1", 10.0), ("b2", 310.0)):
                got = br.tile_towns(frame, [dict(_run(0, x0, x0 + 280.0, 0.0), fid=fid)], lambda k: feats, specs)
                self.assertEqual(got, {"b1": True, "b2": True}, fid)

    def test_town_edge_has_no_guard_rail(self):
        run = _run(0)
        (cp, _ct, _), (sp, _st, _) = br.mesh(run["edge"], run["out"], run["z"], town=True)
        road_y = 5.0 - br.SLAB_W_M
        self.assertAlmostEqual(cp[:, 1].max(), road_y + br.TOWN_CAP_W_M, places=6)
        self.assertAlmostEqual(sp[:, 1].min(), road_y + br.TOWN_RAILING_AT_M - br.HANDRAIL_W_M / 2, places=6)
        _cap, (rural, _rt, _ru) = br.mesh(run["edge"], run["out"], run["z"])
        self.assertLess(len(sp), len(rural))


class Mesh(unittest.TestCase):
    def _normals(self, P, T):
        n = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
        return n / np.maximum(np.linalg.norm(n, axis=1), 1e-12)[:, None]

    def test_sweep_box_is_closed_and_looks_out(self):
        line = np.array([[0.0, 0.0], [5.0, 0.0], [10.0, 1.0]])
        P, T, _uv = br.sweep(line, np.tile([0.0, 1.0], (3, 1)), np.zeros(3), *br._box(0.0, 1.0, 0.0, 2.0))
        # closed: every edge shared by exactly two triangles (positions welded)
        key = {tuple(np.round(p, 9)): n for n, p in reversed(list(enumerate(P)))}
        W = np.array([[key[tuple(np.round(P[v], 9))] for v in t] for t in T])
        edges = np.sort(np.concatenate([W[:, [0, 1]], W[:, [1, 2]], W[:, [2, 0]]]), axis=1)
        _u, counts = np.unique(edges, axis=0, return_counts=True)
        self.assertTrue((counts == 2).all())
        # every face looks away from the box's middle
        n = self._normals(P, T)
        cen = P[T].mean(axis=1)
        axis_pt = np.column_stack((cen[:, 0], np.interp(cen[:, 0], line[:, 0], line[:, 1]) + 0.5, np.full(len(cen), 1.0)))
        side = np.abs(n[:, 0]) < 0.9            # (not the end caps)
        self.assertTrue(((n[side] * (cen[side] - axis_pt[side]))[:, 1:].sum(axis=1) > 0).all())

    def test_edge_shape(self):
        run = _run(0)
        (cp, ct, _cu), (sp, st, _su) = br.mesh(run["edge"], run["out"], run["z"])
        road_y = 5.0 - br.SLAB_W_M
        # the cap: from the road's edge CAP_W_M out, CAP_H_M high, its outer face CORNICE_D_M down
        self.assertAlmostEqual(cp[:, 1].min(), road_y, places=6)
        self.assertAlmostEqual(cp[:, 1].max(), road_y + br.CAP_W_M, places=6)
        self.assertAlmostEqual(cp[:, 2].max(), 12.0 + br.CAP_H_M, places=6)
        self.assertAlmostEqual(cp[:, 2].min(), 12.0 - br.CORNICE_D_M, places=6)
        # the steel stands on the cap, wholly within it and within the run's length
        self.assertTrue(np.isfinite(sp).all() and st.max() < len(sp))
        self.assertAlmostEqual(sp[:, 2].min(), 12.0 + br.CAP_H_M, places=6)
        self.assertAlmostEqual(sp[:, 2].max(), 12.0 + br.CAP_H_M + br.RAILING_H_M, places=6)
        self.assertGreaterEqual(sp[:, 1].min(), road_y + br.RAIL_FACE_M - 1e-6)
        self.assertLessEqual(sp[:, 1].max(), road_y + br.CAP_W_M)
        self.assertGreaterEqual(sp[:, 0].min(), -1e-6)
        self.assertLessEqual(sp[:, 0].max(), 40.0 + 1e-6)
        # the guard rail's face toward the road, at the beam's height
        face = sp[np.isclose(sp[:, 1], road_y + br.RAIL_FACE_M)]
        self.assertTrue(len(face))
        self.assertAlmostEqual(face[:, 2].min(), 12.0 + br.CAP_H_M + (br.RAIL_LOW_M + br.RAIL_HIGH_M) / 2
                               - (br.RAIL_HIGH_M - br.RAIL_LOW_M) / 4, places=6)
        # the railing: posts every 2.5 m or less (17 over 40 m) and a handrail at its height
        posts = sp[np.isclose(sp[:, 1], road_y + br.RAILING_AT_M - br.POST_M / 2) & np.isclose(sp[:, 2], 12.0 + br.CAP_H_M)]
        self.assertEqual(len(np.unique(np.round(posts[:, 0], 3))), 2 * 17)

    def test_faces_look_out(self):
        run = _run(0)
        (cp, ct, _), (sp, st, _) = br.mesh(run["edge"], run["out"], run["z"])
        for P, T in ((cp, ct), (sp, st)):
            n = self._normals(P, T)
            top = np.isclose(P[T][:, :, 2], P[:, 2].max()).all(axis=1)
            self.assertTrue(top.any())
            self.assertTrue((n[top][:, 2] > 0.99).all(), "the highest faces look up")
        n = self._normals(cp, ct)
        inner = np.isclose(cp[ct][:, :, 1], 5.0 - br.SLAB_W_M).all(axis=1)     # the cap's curb looks at the road
        self.assertTrue(inner.any())
        self.assertTrue((n[inner][:, 1] < -0.99).all())


class Deck(unittest.TestCase):
    CHUNKS = [
        {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 20, "deck": True, "fixed": True, "fid": "railed",
         "n": [[0.0, 0.0, 20.0], [50.0, 0.0, 20.0]]},
        {"m": "road_asphalt_2lane", "w": 8.0, "tl": 11.0, "p": 30, "deck": True, "fixed": True, "fid": "plain",
         "n": [[100.0, 0.0, 30.0], [150.0, 0.0, 30.0]]},
    ]

    def test_curb_and_railing_in_the_deck_mesh(self):
        """Deck 0 in railing_decks: the cap instead of its parapet, the rail and railing on it; deck 1 unchanged."""
        P, T, UV, mats, M = roadmesh.deck(self.CHUNKS, (0.0, 0.0, 0.0), railing_decks={0: False})
        self.assertIn(br.STEEL, mats)
        side = mats.index(roadmesh.DECK_SIDE)
        concrete = P[np.unique(T[M == side])]
        railed = concrete[(concrete[:, 0] >= 0.0) & (concrete[:, 0] <= 50.0)]
        plain = concrete[(concrete[:, 0] >= 100.0) & (concrete[:, 0] <= 150.0)]
        self.assertAlmostEqual(float(railed[:, 2].max() - 20.0), br.CAP_H_M, places=6)
        self.assertAlmostEqual(float(plain[:, 2].max() - 30.0), roadmesh.PARAPET_H, places=6)
        steel = P[np.unique(T[M == mats.index(br.STEEL)])]
        self.assertTrue((steel[:, 0] <= 50.0 + 1e-6).all(), "no railing on the deck that is not listed")
        self.assertAlmostEqual(float(steel[:, 2].max() - 20.0), br.CAP_H_M + br.RAILING_H_M, places=6)
        # the cap, rail and railing on both free edges
        ys = np.sort(np.unique(np.round(steel[:, 1], 2)))
        self.assertTrue(ys.min() < 0 < ys.max())

    def test_nothing_listed_nothing_changed(self):
        a = roadmesh.deck(self.CHUNKS, (0.0, 0.0, 0.0))
        b = roadmesh.deck(self.CHUNKS, (0.0, 0.0, 0.0), railing_decks=())
        for x, y in zip(a, b):
            if isinstance(x, np.ndarray):
                self.assertTrue(np.array_equal(x, y))
            else:
                self.assertEqual(x, y)


if __name__ == "__main__":
    unittest.main()
