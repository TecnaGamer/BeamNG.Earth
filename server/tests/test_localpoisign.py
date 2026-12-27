"""Hiking guideposts, information boards and memorials of localpoi.py / localpoisign.py (stages D, E and F)."""
import json
import math
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fast
import geodesy
import localpoi
import localpoisign
import mapgeom
import picnic
import roads


def _post(fid, name="", x=0.0, y=0.0, hiking=True, bicycle=False, ele="", kind="guidepost", **more):
    g = {"fid": fid, "kind": kind, "x": x, "y": y, "name": name, "ele": ele, "ref": "", "hiking": hiking,
         "bicycle": bicycle, "board_type": "", "description": "", "direction": "", "operator": ""}
    g.update(more)
    return g


class TargetsTest(unittest.TestCase):
    def test_distance_text(self):
        self.assertEqual(localpoisign.distance_text(412.0), "400 m")
        self.assertEqual(localpoisign.distance_text(870.0), "850 m")
        self.assertEqual(localpoisign.distance_text(3480.0), "3,5 km")
        self.assertEqual(localpoisign.distance_text(3480.0, "GB"), "3.5 km")
        self.assertEqual(localpoisign.distance_text(960.0), "1,0 km")

    def test_nearest_named_posts_in_different_directions(self):
        me = _post("a", "Home")
        others = [me,
                  _post("b", "East", 500.0, 0.0), _post("c", "East2", 900.0, 30.0),       # same direction as East
                  _post("d", "North", 0.0, 800.0), _post("e", "West", -1200.0, 0.0),
                  _post("f", "FarSouth", 0.0, -3000.0), _post("g", "", 300.0, 300.0),     # too far, no name
                  _post("h", "Home", 700.0, 700.0)]                                         # the same name
        got = localpoisign.pick_targets(me, others)
        self.assertEqual([t[0] for t in got], ["East", "North", "West"])
        self.assertAlmostEqual(got[0][1], 500.0 * localpoisign.WIND)
        self.assertAlmostEqual(got[0][2][0], 1.0)
        self.assertEqual(len(localpoisign.pick_targets(me, others)), localpoisign.MAX_ARROWS)

    def test_a_cycling_post_points_at_cycling_posts_only_and_a_close_one_is_skipped(self):
        me = _post("a", "Home", hiking=False, bicycle=True)
        others = [me, _post("b", "Hike", 400.0, 0.0), _post("c", "Bike", 0.0, 500.0, hiking=False, bicycle=True),
                  _post("d", "Next door", 40.0, 0.0, hiking=False, bicycle=True),
                  _post("e", "A board", 0.0, -300.0, kind="board", hiking=False, bicycle=True)]
        self.assertEqual([t[0] for t in localpoisign.pick_targets(me, others)], ["Bike"])
        self.assertEqual(localpoisign.family(me), "bike")
        self.assertEqual(localpoisign.family(_post("z", hiking=False)), "hike")

    def test_board_title(self):
        g = _post("b", "Skalni mesto", kind="board", board_type="nature", description="Naucna stezka")
        self.assertEqual(localpoisign.board_title(g, "CZ"), ("Skalni mesto", "Naucna stezka"))
        self.assertEqual(localpoisign.board_title(_post("m", "", kind="map"), "CZ")[0], "Mapa")
        self.assertEqual(localpoisign.board_title(_post("m", "", kind="map"), "GB")[0], "Map")
        # (no English on a board abroad: the sign for information)
        self.assertEqual(localpoisign.board_title(_post("m", "", kind="map"), "ES")[0], "i")
        nature = _post("m", "", kind="board", board_type="nature")
        self.assertEqual([localpoisign.board_title(nature, c)[0] for c in ("US", "ES", None)], ["Nature", "i", "i"])
        self.assertEqual(localpoisign.board_title(_post("m", "", kind="board"), "ES")[0], "")
        long = _post("b", "T", kind="board", description="x" * 80)
        self.assertEqual(localpoisign.board_title(long, "CZ")[1], "")

    def test_ele_text(self):
        self.assertEqual(localpoisign._ele_text("550"), "550 m")
        self.assertEqual(localpoisign._ele_text("524.7"), "525 m")
        self.assertEqual(localpoisign._ele_text(""), "")
        self.assertEqual(localpoisign._ele_text("high"), "")
        for text in ("inf", "-inf", "nan", "1e300", "99999"):
            self.assertEqual(localpoisign._ele_text(text), "")


class HangTest(unittest.TestCase):
    """The guidepost boards (localpoisign.Boards): joined to the tube, the picture on both faces, an arrow's pointed end."""

    def board(self, bearing, arrow=True, w=0.4, h=0.12, z0=2.0):
        b = (math.cos(math.radians(bearing)), math.sin(math.radians(bearing)))
        f = (b[1], -b[0])                       # the picture faces the reader, who stands to the right of the bearing
        m = localpoisign.Boards((0.0, 0.0), 0)
        m.board((0.0, 0.0, 0.0), f, arrow, w, h, 5, z0)
        return b, f, m

    def triangles(self, m, mat):
        p = np.array(m.p)
        t = np.array(m.t)
        sel = [k for k in range(len(t)) if m.m[k] == mat]
        return p[t[sel]]

    def test_the_picture_is_on_both_faces_and_faces_out(self):
        for bearing in (0, 35, 90, 200, 300):
            b, f, m = self.board(bearing)
            tri = self.triangles(m, 5)
            n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
            n = n[:, :2] / np.maximum(np.linalg.norm(n[:, :2], axis=1), 1e-9)[:, None]
            along = n @ np.array(f)
            self.assertGreater(int((along > 0.99).sum()), 0, f"front at {bearing}")
            self.assertGreater(int((along < -0.99).sum()), 0, f"back at {bearing}")
            self.assertEqual(int((np.abs(along) < 0.99).sum()), 0)

    def test_an_arrow_points_along_its_bearing_and_a_plate_is_centred(self):
        for bearing in (0, 35, 90, 200, 300):
            b, f, m = self.board(bearing)
            p = np.array(m.p)[:, :2]
            reach = p @ np.array(b)
            self.assertGreater(reach.max(), 0.4 - localpoisign.ARROW_CUT_M, f"reaches along the bearing at {bearing}")
            self.assertGreater(reach.max(), -reach.min() + 0.2, f"the tail is short at {bearing}")
            _, _, plate = self.board(bearing, arrow=False)
            pr = np.array(plate.p)[:, :2] @ np.array(b)
            self.assertAlmostEqual(float(pr.max() + pr.min()), 0.0, delta=0.02)

    def test_the_arrow_tip_is_a_point_and_the_board_is_joined_to_the_tube(self):
        b, f, m = self.board(90)
        p = np.array(m.p)
        reach = p[:, :2] @ np.array(b)
        tip = p[np.argmax(reach)]
        self.assertAlmostEqual(float(tip[2]), 2.0 + 0.06, delta=0.001)       # the apex is at the board's middle height
        self.assertGreater(len(m.t), 20)
        # a bracket touches both the tube (radius 0.03 about the axis) and the board's back
        brackets = [k for k in range(len(m.t)) if m.m[k] == 0]
        near = np.array(m.p)[np.array(m.t)[brackets]].reshape(-1, 3)
        across = np.abs(near[:, :2] @ np.array(f))
        self.assertLess(float(across.min()), 0.03)
        self.assertGreater(float(across.max()), localpoisign.SLAB_OFF_M - localpoisign.SLAB_T_M)

    def test_nothing_floats_over_the_tube_height(self):
        _, _, m = self.board(10, z0=2.22)
        z = np.array(m.p)[:, 2]
        self.assertGreaterEqual(float(z.min()), 2.22 - 1e-9)
        self.assertLessEqual(float(z.max()), 2.22 + 0.12 + 1e-9)


class MemorialTest(unittest.TestCase):
    def test_the_model_by_the_description(self):
        mg = localpoi.memorial_group
        self.assertEqual(mg("w1", "memorial", "Socha svatého Jana Nepomuckého v Polici nad Metují"), localpoi.G_STATUE)
        self.assertEqual(mg("w1", "memorial", "Pomník padlým v první světové válce"), localpoi.G_STELE)
        self.assertEqual(mg("w1", "memorial", "Pamětní deska Jiřího Vostrého"), localpoi.G_BOULDER)
        self.assertEqual(mg("w1", "monument", "obelisk"), localpoi.G_OBELISK)
        self.assertEqual(mg("w1", "stone", "Smírčí kříž v Bezděkově"), localpoi.G_STONE_CROSS)
        self.assertEqual(mg("w1", "stone", ""), localpoi.G_BOULDER)
        self.assertEqual(mg("w1", "memorial", "Pomnik ofiar wojny"), localpoi.G_STELE)
        self.assertEqual(mg("w1", "memorial", "Пам'ятник загиблим воїнам"), localpoi.G_STELE)
        self.assertEqual(mg("w1", "stone", "S\u00fchnekreuz"), localpoi.G_STONE_CROSS)

    def test_every_word_of_the_lists_is_found(self):
        """Folded as the text is: the Cyrillic words with \u0439 and \u0457 never matched one."""
        for group, words in localpoi.MEMORIAL_WORDS:
            for word in words:
                self.assertTrue(localpoi._says(localpoi._fold("a " + word.strip("*")), (word,)), word)
        for word in ("война", "воїнам", "війни"):
            self.assertEqual(localpoi.memorial_group("w1", "memorial", word), localpoi.G_STELE)

    def test_a_word_inside_another_is_not_that_word(self):
        """"Stewart" has war in it, "Livingstone" stone: the id's own choice, as with no description."""
        fid = next(f"id{i}" for i in range(60) if localpoi.memorial_group(f"id{i}", "memorial") == localpoi.G_OBELISK)
        for text in ("Stewart Edwards, warden", "David Livingstone"):
            self.assertEqual(localpoi.memorial_group(fid, "memorial", text), localpoi.G_OBELISK)

    def test_no_description_is_stable_and_both_models_occur(self):
        got = {localpoi.memorial_group(f"id{i}", "memorial", "") for i in range(60)}
        self.assertEqual(got, {localpoi.G_STELE, localpoi.G_OBELISK})
        self.assertEqual(localpoi.memorial_group("x", "memorial", ""), localpoi.memorial_group("x", "memorial", ""))


def _infra(frame, items):
    """items: (id, name, tags, x, y): Overture-style infrastructure points (class information)."""
    n = len(items)
    lonlat = []
    for _fid, _name, _tags, x, y in items:
        la, lo, _ = frame.enu_to_geodetic(np.array([x]), np.array([y]), np.array([0.0]))
        lonlat.append([lo[0], la[0]])
    return mapgeom.Features(
        layer="infrastructure", ids=np.array([i[0] for i in items]), kind=np.full(n, mapgeom.POINT, np.uint8),
        part_off=np.arange(n + 1, dtype=np.int64), ring_off=np.arange(n + 1, dtype=np.int64),
        coord_off=np.arange(n + 1, dtype=np.int64), lonlat=np.array(lonlat, np.float64).reshape(-1, 2),
        attrs={"class": np.array(["information"] * n), "subtype": np.array(["pedestrian"] * n),
               "name": np.array([i[1] for i in items]), "tags": np.array([json.dumps(i[2]) for i in items])})


def _ways(frame, lines):
    """lines: [[(x, y), ...]]: road centre lines as a roads layer."""
    ids, lonlat, coord_off = [], [], [0]
    for k, line in enumerate(lines):
        ids.append(f"r{k}")
        xy = np.asarray(line, np.float64)
        la, lo, _ = frame.enu_to_geodetic(xy[:, 0], xy[:, 1], np.zeros(len(xy)))
        lonlat.append(np.column_stack((lo, la)))
        coord_off.append(coord_off[-1] + len(xy))
    n = len(lines)
    return mapgeom.Features(
        layer="roads", ids=np.array(ids), kind=np.full(n, mapgeom.LINE, np.uint8),
        part_off=np.arange(n + 1, dtype=np.int64), ring_off=np.arange(n + 1, dtype=np.int64),
        coord_off=np.array(coord_off, np.int64), lonlat=np.vstack(lonlat), attrs={"class": np.array(["path"] * n)})


class StubCell:
    def __init__(self, layers):
        self.layers = layers


class StubMd:
    def __init__(self, **layers):
        self.layers = layers

    def cell(self, key, layers=(), kind="demand"):
        return StubCell({name: self.layers.get(name) for name in layers})


@mock.patch.dict(os.environ, {"BNE_LOCALPOI": "on"})
class PlaceTest(unittest.TestCase):
    def setUp(self):
        self.frame = geodesy.EnuFrame(50.5267522, 16.2718353, 0.0)
        self.items = [("n1", "Barešův kříž", {"information": "guidepost", "ele": "550", "bicycle": "yes"}, 100.0, 100.0),
                      ("n2", "Slavný", {"information": "guidepost", "bicycle": "yes"}, 700.0, 100.0),
                      ("n3", "Suchý Důl", {"information": "guidepost", "bicycle": "yes"}, 100.0, 900.0),
                      ("b1", "Broumovské stěny", {"information": "board", "board_type": "nature", "direction": "90"},
                       150.0, 150.0),
                      ("m1", "", {"information": "map"}, 180.0, 100.0)]

    def infra(self):
        feats = _infra(self.frame, self.items)
        return lambda key: feats

    def test_guideposts_read_name_tags_and_box(self):
        got = localpoi.guideposts(self.frame, self.infra(), (0.0, 0.0, 256.0, 256.0))
        self.assertEqual([g["fid"] for g in got], ["b1", "m1", "n1"])
        post = [g for g in got if g["fid"] == "n1"][0]
        self.assertEqual((post["name"], post["ele"], post["bicycle"], post["hiking"]), ("Barešův kříž", "550", True, False))
        self.assertEqual([g["kind"] for g in got], ["board", "map", "guidepost"])
        wide = localpoi.guideposts(self.frame, self.infra(), (0.0, 0.0, 256.0, 256.0), pad_m=2000.0)
        self.assertEqual(len(wide), 5)

    def test_the_post_is_a_prop_and_not_inside_a_building(self):
        posts = localpoi.guideposts(self.frame, self.infra(), (0.0, 0.0, 256.0, 256.0))
        box = (0.0, 0.0, 256.0, 256.0)
        rows = localpoi.guidepost_rows(posts, localpoi.post_spots(posts, self.frame, box),
                                       lambda la, lo: np.full(np.shape(la), 300.0), self.frame)
        self.assertEqual([r[0] for r in rows], [localpoi.G_GP])
        self.assertEqual(rows[0][6], localpoi.HEIGHT[localpoi.G_GP])
        self.assertAlmostEqual(rows[0][1], 100.0, delta=0.05)
        ring = np.array([[0, 0], [250, 0], [250, 250], [0, 250], [0, 0.0]])
        with mock.patch.object(picnic, "_covers", return_value=[(0.0, 250.0, 0.0, 250.0, ring, [])]):
            self.assertEqual(localpoi.post_spots(posts, self.frame, box, bld_fn=lambda key: None), {})

    def tile(self, items, lines, cls="residential"):
        """(the tubes' (x, y) of road tile 0, 0, the sign tile's mesh) of these information points and roads."""
        ways = _ways(self.frame, lines)
        ways.attrs["class"] = np.array([cls] * len(lines))
        infra = _infra(self.frame, items)
        elev = lambda la, lo: np.full(np.shape(la), 300.0)
        rows = localpoi.rows(self.frame, lambda key: infra, None, roads.tile_bbox(0, 0), elev, roads_fn=lambda key: ways)
        with tempfile.TemporaryDirectory() as d:
            mesh, _ = localpoisign.sign_tile(StubMd(infrastructure=infra, roads=ways), self.frame, 0, 0, elev, d, "/v")
        return [(r[1], r[2]) for r in rows if r[0] == localpoi.G_GP], mesh

    def test_a_post_on_the_carriageway_moves_with_its_plate_or_goes_with_it(self):
        post = [("n1", "Hill", {"information": "guidepost", "ele": "550"}, 100.0, 100.0)]
        (free,), mesh = self.tile(post, [[(0.0, 40.0), (250.0, 40.0)]])
        self.assertAlmostEqual(free[1], 100.0, delta=0.05)
        # (2 m from the middle of a street: beside it)
        (moved,), mesh = self.tile(post, [[(0.0, 98.0), (250.0, 98.0)]])
        self.assertGreater(moved[1], 100.5)
        middle = np.asarray(mesh[0])[:, :2].min(0) / 2 + np.asarray(mesh[0])[:, :2].max(0) / 2
        self.assertLess(np.abs(middle - moved).max(), 0.3)          # the plate hangs on the moved tube
        # (streets on every side: neither the tube nor its plate)
        gone, mesh = self.tile(post, [[(0.0, y), (250.0, y)] for y in range(88, 113, 3)])
        self.assertEqual((gone, mesh), ([], None))

    def test_a_board_keeps_off_the_carriageway(self):
        board = [("b1", "Hill", {"information": "board", "direction": "180"}, 100.0, 100.0)]
        _, mesh = self.tile(board, [[(0.0, 98.0), (250.0, 98.0)]])
        self.assertGreater(float(np.asarray(mesh[0])[:, 1].min()), 100.5)

    def test_toward_way(self):
        road = localpoi.Ways(np.array([[0.0, 0.0, 0.0]]), np.array([[100.0, 0.0, 0.0]]))
        self.assertEqual(localpoi.toward_way(road, 50.0, 10.0), (0.0, -1.0))
        self.assertEqual(localpoi.toward_way(road, 50.0, -10.0), (0.0, 1.0))
        self.assertIsNone(localpoi.toward_way(road, 50.0, 80.0))
        self.assertIsNone(localpoi.toward_way(None, 0.0, 0.0))

    def test_ways_near_reads_the_roads_layer(self):
        lines = _ways(self.frame, [[(0.0, 120.0), (250.0, 120.0)]])
        ways = localpoi.ways_near(self.frame, lambda key: lines, (0.0, 0.0, 256.0, 256.0))
        self.assertGreaterEqual(len(ways.a), 1)       # (the stub gives the same layer for each map cell it spans)
        self.assertAlmostEqual(localpoi.toward_way(ways, 100.0, 100.0)[1], 1.0, places=3)

    def test_the_sign_tile_makes_plates_arrows_and_boards(self):
        md = StubMd(infrastructure=_infra(self.frame, self.items))
        with tempfile.TemporaryDirectory() as d:
            elev = lambda la, lo: np.full(np.shape(la), 300.0)
            mesh, faces = localpoisign.sign_tile(md, self.frame, 0, 0, elev, d, "/v", country="CZ")
            self.assertIsNotNone(mesh)
            p, t, uv, materials, mi = mesh
            self.assertEqual(materials[0], "bne_dir_metal")
            # the plate and two arrows of the one post here (n2 and n3 are the tile's neighbours, not in it), the board
            names = sorted(m.rsplit("_", 1)[0] for m in faces)
            self.assertEqual(names.count("bne_lpp"), 1)
            self.assertEqual(names.count("bne_lpa"), 2)
            self.assertEqual(names.count("bne_lpb"), 2)       # the board and the map
            for path in faces.values():
                self.assertTrue(os.path.exists(os.path.join(d, os.path.basename(path))))
            self.assertEqual(len(materials), 1 + len(faces))
            self.assertTrue(set(np.asarray(mi).tolist()) <= set(range(len(materials))))
            # the same tile again: the same pictures
            again = localpoisign.sign_tile(md, self.frame, 0, 0, elev, d, "/v", country="CZ")
            self.assertEqual(sorted(again[1]), sorted(faces))

    def test_a_tile_with_none_makes_nothing(self):
        md = StubMd(infrastructure=_infra(self.frame, self.items))
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(localpoisign.sign_tile(md, self.frame, 5, 5, lambda la, lo: np.zeros(np.shape(la)), d, "/v"),
                             (None, {}))

    def test_off_switch(self):
        md = StubMd(infrastructure=_infra(self.frame, self.items))
        with mock.patch.dict(os.environ, {"BNE_LOCALPOI": "off"}):
            with tempfile.TemporaryDirectory() as d:
                self.assertEqual(localpoisign.sign_tile(md, self.frame, 0, 0, lambda la, lo: np.zeros(np.shape(la)), d,
                                                        "/v"), (None, {}))
            self.assertEqual(localpoi.rows(self.frame, lambda key: _infra(self.frame, self.items), None,
                                           (0.0, 0.0, 256.0, 256.0), lambda la, lo: np.zeros(np.shape(la))), [])

    def test_signstream_and_catalog_know_them(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        with open(os.path.join(root, "server", "signstream.py"), encoding="utf-8") as f:
            self.assertIn("localpoisign.sign_tile", f.read())
        with open(os.path.join(root, "mod", "beamng_earth", "lua", "ge", "extensions", "beamngEarth", "trees.lua"),
                  encoding="utf-8") as f:
            lua = f.read()
        shapes = os.path.join(root, "mod", "beamng_earth", "levels", "beamng_earth", "art", "shapes", "beamngEarth",
                              "localpoi")
        for group, model in (("lp_gp", "bne_lp_gp_post"), ("lp_stele", "bne_lp_stele"), ("lp_obelisk", "bne_lp_obelisk"),
                             ("lp_boulder", "bne_lp_boulder"), ("lp_statue", "bne_lp_statue"),
                             ("lp_stone_cross", "bne_lp_stone_cross")):
            self.assertIn(f"M.CATALOG.{group} = {{ {{ LP .. '{model}', {localpoi.HEIGHT[group]} }} }}", lua)
            self.assertTrue(os.path.exists(os.path.join(shapes, model + ".dae")), model)


if __name__ == "__main__":
    unittest.main()
