"""Footbridges on the walkways' bridge pieces (footbridges.py, GitHub #905)."""
import os
import sys
import unittest
import unittest.mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import footbridges  # noqa: E402
import railways  # noqa: E402
from test_roads import FRAME, features  # noqa: E402


def valley(xy):
    """Banks at 10 m, a river 6 m down between x = 110 and 150."""
    x = np.asarray(xy, np.float64).reshape(-1, 2)[:, 0]
    return 10.0 - 6.0 * np.clip(1.0 - np.abs(x - 130.0) / 20.0, 0.0, 1.0) ** 0.5


def flat(xy):
    return np.full(len(np.asarray(xy).reshape(-1, 2)), 10.0)


def bridge(cls="footway", line=((100.0, 128.0), (160.0, 128.0)), extra=()):
    lines = [list(line)] + [list(e[0]) for e in extra]
    classes = [cls] + [e[1] for e in extra]
    return features(lines, classes, ids=[f"id{i:03d}" for i in range(len(lines))],
                    subtypes=["road"] * len(lines), flags=[(0, "is_bridge")])


# Codex r3 on #1605 (P2): the witness at the seam of g17_37649_49959 and g17_37650_49959 (lon, lat): a 2 m footway
# bridge starting 8 cm west of the seam, a 6 m residential road's end 0.99 m east of its abutment and 4.4963 m north of
# its line. With the PR's own landing the west tile landed the deck on the bank's crossfall and the east kept it level,
# 6 cm apart at the shared abutment: an end this near to a seam stays level in both.
R3_SPAN = ((-76.5911875, 39.2842037), (-76.5909375, 39.2842037))
R3_ROAD = ((-76.5911759, 39.2842442), (-76.5911759, 39.2846037))
R3_GEOTILES = ((37649, 49959), (37650, 49959))


def r3_cell(road=R3_ROAD, width=6.0):
    import mapgeom
    from test_roads import rules
    return mapgeom.Features(
        layer="roads", ids=np.array(["w1", "w2"]), kind=np.full(2, mapgeom.LINE, np.uint8),
        part_off=np.array([0, 1, 2]), ring_off=np.array([0, 1, 2]), coord_off=np.array([0, 2, 4]),
        lonlat=np.array(R3_SPAN + tuple(road), np.float64),
        attrs={"class": np.array(["footway", "residential"]), "subtype": np.array(["road", "road"])},
        rules={"surface": rules([]), "width": rules([(1, width)], "float"), "level": rules([], "float"),
               "flags": rules([(0, "is_bridge")]), "subclass": rules([])})


def r3_ground(frame):
    """ground(xy) in frame: by lon / lat, so the same place has the same height in every tile: banks at 10 m, a valley
    6 m deep under the span's middle, a 6 % crossfall (up to the north)."""
    lon0, lat0 = R3_SPAN[0]
    m_lon, m_lat = 111320.0 * np.cos(np.radians(lat0)), 111320.0

    def ground(xy):
        q = np.asarray(xy, np.float64).reshape(-1, 2)
        la, lo, _ = frame.enu_to_geodetic(np.ascontiguousarray(q[:, 0]), np.ascontiguousarray(q[:, 1]), 0.0)
        x, y = (np.asarray(lo) - lon0) * m_lon, (np.asarray(la) - lat0) * m_lat
        return 10. - 6. * np.clip(1. - np.abs(x - 10.8) / 8., 0., 1.) ** .5 + .06 * y
    return ground


def bank(xy):
    """The r1 / r2 witnesses' ground: banks at 10 m, a valley 6 m deep at x = 284, a 6 % crossfall (up to the north)."""
    q = np.asarray(xy, np.float64).reshape(-1, 2)
    return 10. - 6. * np.clip(1. - np.abs(q[:, 0] - 284.) / 20., 0., 1.) ** .5 + .06 * (q[:, 1] - 128.)


def seam_tops(cells_by_tile):
    """[{(x, y) rounded: sorted set of every rounded z drawn there}] of each tile's railway mesh vertices near the
    span's start at x = 254 (y 124..132), in the frame of tile 0: tile_mesh(FRAME, tx, 0, cells, bank) per (tx, cells).
    Every height at a point is kept (no overwriting): a walking strip raised in one tile only shows as a different set."""
    tops = []
    for tx, cells in cells_by_tile:
        P = np.asarray(railways.tile_mesh(FRAME, tx, 0, cells, bank)[0]) + [256. * tx, 0., 0.]
        near = P[(np.abs(P[:, 1] - 128.) < 4.) & (P[:, 0] > 252.) & (P[:, 0] < 262.)]
        zs = {}
        for p in near:
            zs.setdefault((round(float(p[0]), 4), round(float(p[1]), 4)), set()).add(round(float(p[2]), 6))
        tops.append({k: sorted(v) for k, v in zs.items()})
    return tops


class FootbridgeTest(unittest.TestCase):
    def mats(self, mesh):
        P, T, UV, mats, M = mesh
        return {mats[k] for k in np.unique(M)}

    def test_a_footbridge_over_a_river_has_a_deck(self):
        mesh = railways.tile_mesh(FRAME, 0, 0, [bridge()], valley)
        self.assertIsNotNone(mesh)
        P, T, UV, mats, M = mesh
        self.assertEqual(self.mats(mesh), {railways.CONCRETE})
        top = P[:, 2].max()
        self.assertAlmostEqual(float(top), 10.0 + footbridges.PARAPET_H, delta=0.05, msg="level between its banks")
        col = railways.collision_mesh(mesh)
        self.assertIsNotNone(col, "it collides (railcol)")
        y = P[:, 1]
        self.assertAlmostEqual(float(y.max() - y.min()), footbridges.WIDTH_DEFAULT_M + 2 * footbridges.PARAPET_T,
                               delta=0.1, msg="the path's width between its parapets")

    def test_narrow_asphalt_footbridge_uses_its_width_and_has_an_open_collidable_railing(self):
        f = bridge(line=((115., 128.), (145., 128.)))
        f.attrs['osm_width'] = np.array([1.])
        f.attrs['osm_surface'] = np.array(['asphalt'])
        _, _, width, style = footbridges.parts(FRAME, [f], (0., 0., 256., 256.))[0]
        self.assertEqual(width, 1.)
        self.assertTrue(style.light)
        mesh = railways.collision_mesh(railways.tile_mesh(FRAME, 0, 0, [f], valley))
        vertices, tris, _, materials, mids = mesh
        tread = vertices[np.unique(tris[mids == materials.index('bne_bridge_asphalt')])]
        self.assertAlmostEqual(np.ptp(tread[:, 1]), 1., delta=.02)
        rails = vertices[np.unique(tris[mids == materials.index(footbridges.RAIL_MATERIAL)])]
        self.assertGreater(rails[:, 2].max() - tread[:, 2].max(), 1.)
        self.assertNotIn('bne_barrier_metal', railways.RENDER_ONLY_LEAN)
        # open: below the lower rail only the posts cross the gap (no triangle of rail material that spans the gap is
        # longer than a post is wide), and the posts stand every RAIL_POST_M on both sides
        (_, xy, _, _), = footbridges.parts(FRAME, [f], (0., 0., 256., 256.))
        mid = tread[:, 2].max() + footbridges.PARAPET_H / 4
        tri = vertices[tris[mids == materials.index(footbridges.RAIL_MATERIAL)]]
        across = tri[(tri[:, :, 2].min(1) < mid) & (tri[:, :, 2].max(1) > mid)]
        self.assertGreater(len(across), 0, "posts")
        self.assertLess(np.ptp(across[:, :, 0], axis=1).max(), 3 * footbridges.RAIL_WIDTH_M, "a wall, not posts")
        for side in (across.mean(1)[:, 1] > 128., across.mean(1)[:, 1] < 128.):
            xs = np.sort(across.mean(1)[side][:, 0])
            columns = 1 + int((np.diff(xs) > .5).sum())
            self.assertEqual(columns, 1 + int(np.ceil(railways._arc(xy)[-1] / footbridges.RAIL_POST_M)))
            self.assertLess(np.diff(xs)[np.diff(xs) > .5].max(), footbridges.RAIL_POST_M + .05)

    # The grounded landing of #1605 is parked (handoffs/tq1605-reduced.md). The tests below show what is kept does not
    # depend on it: the deck's edges are at deck()'s heights (no landing), and the three seam witnesses Codex found
    # against the landing (r1, r2, r3) draw the same deck, style, rails and posts in both tiles.
    def test_ends_land_on_the_bank(self):
        """Both edges of a deck's ends lie on a bank's 6 % crossfall, and its middle is deck()'s (PR #1605)."""
        def sloped(xy):
            return valley(xy) + .06 * (np.asarray(xy, np.float64).reshape(-1, 2)[:, 1] - 128.)
        f = bridge(line=((115., 128.), (145., 128.)))
        f.attrs["osm_surface"] = np.array(["asphalt"])
        (_, xy, w, style), = footbridges.parts(FRAME, [f], (0., 0., 256., 256.))
        self.assertTrue(style.light)
        z = footbridges.deck(xy, sloped(xy), [])
        self.assertIsNotNone(z)
        P, T, _UV, mats, M = railways.tile_mesh(FRAME, 0, 0, [f], sloped)
        P = np.asarray(P, np.float64)
        tread = P[np.unique(np.asarray(T)[np.asarray(M) == mats.index("bne_bridge_asphalt")])]
        self.assertGreater(len(tread), 4)
        k = np.abs(tread[:, :1] - xy[None, :, 0]).argmin(1)             # (each tread vertex's section)
        np.testing.assert_allclose(tread[:, 0], xy[k, 0], rtol=0, atol=1e-4)
        side = np.sign(tread[:, 1] - 128.)
        self.assertEqual(set(side), {-1., 1.}, "both edges")
        end = (k == 0) | (k == len(xy) - 1)
        np.testing.assert_allclose(tread[end, 2], (z[k] + side * .06 * w / 2)[end], rtol=0, atol=1e-5,
                                   err_msg="the ends' edges on the bank")
        s = railways._arc(xy)
        mid = (s[k] >= footbridges.END_M) & (s[k] <= s[-1] - footbridges.END_M)
        np.testing.assert_allclose(tread[mid, 2], z[k[mid]], rtol=0, atol=1e-5, err_msg="the middle at deck()'s height")

    def test_a_landed_end_is_drawn_by_one_tile_alone(self):
        """However a span's end lies to a tile seam, both tiles draw every shared point at the same heights; an end
        landed by one of them is nowhere in the other's mesh (PR #1605: the two could land it differently)."""
        landed = shared = 0
        for x0 in np.arange(236., 268., 1.3):
            f = bridge(line=((x0, 128.), (x0 + 44., 128.)))
            (_, xy, w, _style), = footbridges.parts(FRAME, [f], (0., 0., 512., 256.))
            ex, ey = xy[0]                  # (the end in the mesh's frame)

            def ground(xy):
                q = np.asarray(xy, np.float64).reshape(-1, 2)
                return 10. - 6. * np.clip(1. - np.abs(q[:, 0] - x0 - 22.) / 18., 0., 1.) ** .5 + .06 * (q[:, 1] - 128.)
            west, east = [
                {} if m is None else self.heights(np.asarray(m[0], np.float64) + [256. * tx, 0., 0.])
                for tx, m in ((tx, railways.tile_mesh(FRAME, tx, 0, [f],
                                                      lambda xy, tx=tx: ground(xy))) for tx in (0, 1))]
            shared += len(west.keys() & east.keys())
            for at in west.keys() & east.keys():
                self.assertEqual(west[at], east[at], f"span from {x0:.1f}: the point {at}")
            for drawn, other in ((west, east), (east, west)):
                start = [z for (x, y), z in drawn.items() if abs(x - ex) < .01 and abs(abs(y - ey) - w / 2) < .01]
                tops = {max(v for v in zs if v < 10.5) for zs in start}
                if len(tops) > 1:           # (one edge up, the other down)
                    landed += 1
                    self.assertFalse([x for x, _ in other if x < ex + 4.5], "the other tile draws none of it")
        self.assertGreater(landed, 5)
        self.assertGreater(shared, 100)

    @staticmethod
    def heights(P):
        out = {}
        for x, y, z in P:
            out.setdefault((round(float(x), 3), round(float(y), 3)), set()).add(round(float(z), 5))
        return {k: sorted(v) for k, v in out.items()}

    def test_both_tiles_draw_the_r1_witness_alike(self):
        # (Codex r1 on #1605 P2: a span from x = 254, a service road across its approach at x = 251, a railway in the
        # west tile only: with the landing, the west tile's crossers left the road out and landed the deck on the
        # bank's crossfall, the east tile kept it level)
        f = features([[(254., 128.), (314., 128.)], [(251., 100.), (251., 156.)], [(0., 200.), (150., 200.)]],
                     ["footway", "service", "standard_gauge"], ids=["id000", "id001", "id002"],
                     subtypes=["road", "road", "rail"], flags=[(0, "is_bridge")])
        tops = seam_tops([(0, [f]), (1, [f])])
        common = sorted(set(tops[0]) & set(tops[1]))
        self.assertGreater(len(common), 4, "the two tiles' overlap")
        self.assertEqual([tops[0][k] for k in common], [tops[1][k] for k in common])

    def test_another_bridge_does_not_change_a_span_at_the_r2_witness(self):
        # (Codex r2 on #1605 P2: a 14 m motorway's centreline 7.5 m off a span's line; with the landing, another
        # footbridge in the west tile only changed which roads the landing saw: 9.979614 vs 10.039614 m)
        def cell(other):
            lines = [[(254., 128.), (314., 128.)], [(236., 135.5), (320., 135.5)]]
            classes = ["footway", "motorway"]
            flags = [(0, "is_bridge")]
            if other:
                lines.append([(140., 180.), (170., 180.)])
                classes.append("footway")
                flags.append((2, "is_bridge"))
            return features(lines, classes, ids=[f"id{i:03d}" for i in range(len(lines))],
                            subtypes=["road"] * len(lines), flags=flags, widths=[(1, 14.0)])
        tops = seam_tops([(0, [cell(True)]), (1, [cell(True)]), (0, [cell(False)])])
        common = sorted(set(tops[0]) & set(tops[1]) & set(tops[2]))
        self.assertGreater(len(common), 4, "the two tiles' overlap")
        self.assertEqual([tops[0][k] for k in common], [tops[1][k] for k in common], "west vs east")
        self.assertEqual([tops[0][k] for k in common], [tops[2][k] for k in common], "with or without the other one")

    def test_adjacent_geotiles_draw_the_r3_witness_alike(self):
        # (Codex r3 on #1605 P2: with the landing, its guard's sample count flipped between the two geotiles' frames
        # and the left edge at the shared abutment was 10.06 m in the west tile, 10.00 m in the east. The way is given
        # in the same order in both tiles and its 21.6 m are far from the 35 m light cutoff, so each tile's own
        # resample (dev's, in its own frame) gives the same style and sections; see the known limit below for a way
        # given the other way round)
        import geotiles
        cell = r3_cell()
        got, styles, sections = [], [], []
        for gx, gy in R3_GEOTILES:
            gb = geotiles.GeoBox(gx, gy)
            mesh = railways.tile_mesh(gb.frame, gb, None, [cell], r3_ground(gb.frame))
            self.assertIsNotNone(mesh, gb.key)
            b = gb.box
            P = np.asarray(mesh[0], np.float64) + [b[0], b[1], 0.]
            spans = footbridges.parts(gb.frame, [cell], b)
            self.assertEqual(len(spans), 1)
            _, xy, w, style = spans[0]
            styles.append(style)
            sections.append(len(xy))
            u = railways._left(xy)[0]
            heights = []
            for corner in (xy[0] + u * (w / 2.0), xy[0] - u * (w / 2.0)):     # (the abutment's left and right ends)
                at = P[np.hypot(P[:, 0] - corner[0], P[:, 1] - corner[1]) < 1e-4]
                self.assertGreater(len(at), 0, f"{gb.key} draws the abutment")
                heights.append(float(at[:, 2].max()))                       # (its walking surface)
            got.append(heights)
        self.assertTrue(styles[0].light, "21.6 m x 2 m: the light style")
        self.assertEqual(styles[1], styles[0], "the same style in both tiles")
        self.assertEqual(sections[1], sections[0], "the same sections")
        np.testing.assert_allclose(got[1], got[0], rtol=0, atol=1e-6,
                                   err_msg="the left and right deck heights at the shared abutment, east vs west")
        self.assertEqual(got[0][0], got[0][1], "level across: no landing on the crossfall")

    def test_known_limit_a_reversed_way_is_resampled_from_its_other_end(self):
        # KNOWN LIMIT, dev's behaviour kept (#1605 lite): parts() resamples each way from the first vertex the tile is
        # given, in the tile's own frame, and decides the light style (LIGHT_SPAN_M) by that resample's length. A bent
        # span handed over in the other vertex order (another cell's copy) is resampled from its other end: other
        # sections, and its length can differ (Codex r1 on #1605: 34.7 m one way, 35.0 m the other, across the 35 m
        # cutoff), so two tiles can draw open rails and parapets on one span. The tile-independent direction (span
        # frame, canonical end by lon/lat) is parked (branch tq507-pr1605-sym; handoffs/tq1605-lite.md). This test
        # pins only what dev does; it does NOT assert the two orders give the same footbridge.
        line = [(110., 128.), (143.4, 128.), (141.4, 129.)]
        got, pts = [], []
        for ln in (line, line[::-1]):
            spans = footbridges.parts(FRAME, [bridge(line=ln)], (0., 0., 256., 256.))
            self.assertEqual(len(spans), 1)
            _, xy, w, style = spans[0]
            # (the helper builds lon/lat from metres with a flat M_LON / M_LAT scale and the frame projects them back
            # geodetically, so a vertex lands ~0.4 m off (0.15 east, 0.34 south here, the same for both orders): a
            # tolerance of 0.6 m is "at that vertex"; the other end is 30 m away)
            np.testing.assert_allclose(xy[0], ln[0], rtol=0, atol=0.6, err_msg="resampled from its own first vertex")
            np.testing.assert_allclose(xy[-1], ln[-1], rtol=0, atol=0.6, err_msg="to its own last vertex")
            pts.append(xy)
            L = float(railways._arc(xy)[-1])
            self.assertEqual(style.light, w <= footbridges.LIGHT_WIDTH_M and L <= footbridges.LIGHT_SPAN_M,
                             "the style by this order's own resampled length")
            got.append(L)
        # each order starts from its own end: the first sample of one is the last of the other, and the sample sets
        # differ (the bend is sampled at other places)
        np.testing.assert_allclose(pts[0][0], pts[1][-1], rtol=0, atol=1e-6)
        np.testing.assert_allclose(pts[0][-1], pts[1][0], rtol=0, atol=1e-6)
        self.assertFalse(len(pts[0]) == len(pts[1]) and np.allclose(pts[0], pts[1][::-1], rtol=0, atol=1e-6),
                         "the two orders sample other places along the bend")
        # (no assertion that got[0] == got[1] or that the styles match: they may not; see above)

    def test_a_covered_bridge_keeps_its_solid_deck_through_the_tag_join(self):
        # (Codex r1 on #1605 P2: the light style's bridge=* test read osm_bridge, which the OSM road-tag join never
        # filled, so a short narrow bridge=covered footway got the shallow slab and open rails)
        import osmtags
        vals = {"osm_bridge": ["covered", "yes"], "osm_surface": ["wood", "wood"]}
        t = {"id": np.array([5, 6], np.int64), "race": np.zeros(2, bool), "bus": np.zeros(2, bool),
             "frn": np.array([0, 1], np.int64)}
        for c in osmtags.COLUMNS:          # (a decoded row group: OsmTags._decode's layout)
            if c in osmtags.TEXT_COLUMNS:
                v = vals.get(c, [None, None])
                enc = [b"" if x is None else x.encode() for x in v]
                t[c + "_ok"] = np.array([x is not None for x in v])
                t[c + "_off"] = np.concatenate([[0], np.cumsum([len(b) for b in enc])]).astype(np.int32)
                t[c] = np.frombuffer(b"".join(enc), np.uint8)
            else:
                t[c] = np.full(2, np.nan, np.float32 if c in osmtags.EXACT32 else np.float64)
        tags = osmtags._tags_of(osmtags._rows(t, [0, 1]))
        styles = []
        for way in (5, 6):
            f = bridge(line=((115., 128.), (140., 128.)))
            f.attrs["src_record"] = np.array([f"w{way}@1"])
            osmtags.join(f, tags)
            styles.append(footbridges.parts(FRAME, [f], (0., 0., 256., 256.))[0][3])
        self.assertFalse(styles[0].light, "bridge=covered: the solid deck")
        self.assertTrue(styles[1].light, "bridge=yes, 25 m x 2 m: the light one")
        self.assertEqual(styles[0].material, "bne_bld_siding", "the joined surface")

    def test_width_by_class_and_piers_under_a_long_one(self):
        parts = footbridges.parts(FRAME, [bridge("cycleway")], (0.0, 0.0, 256.0, 256.0))
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0][2], footbridges.WIDTH_M["cycleway"])
        small = []
        mesh = railways._Mesh((0.0, 0.0, 0.0))
        footbridges.add(mesh, parts, valley, [], (-10.0, -10.0, 266.0, 266.0), mesh.mat(railways.CONCRETE), small)
        self.assertTrue(small, "a pier where the deck stands high over the river")

    def test_an_overpass_over_a_street_at_grade_is_left_out(self):
        # a footbridge across a street with both its ends at the street's level: a slab there would block it
        street = (((130.0, 0.0), (130.0, 256.0)), "residential")
        self.assertIsNone(railways.tile_mesh(FRAME, 0, 0, [bridge(extra=[street])], flat))

    def test_a_railway_nearby_does_not_hide_the_street(self):
        """The road revamp's R1 (BNE_FOOT_CLEAR): with a ground railway in the tile the rail's crossers were cut to the
        roads crossing it at grade, so the footbridge saw no street under it and its slab lay across the lanes
        (Brisbane's Ipswich Motorway). With the switch it is tested against every carriageway: left out."""
        # (a street on the valley's side, 3 m down: 2.5 m under the deck; the deck clears the river)
        f = features([[(100.0, 128.0), (160.0, 128.0)], [(145.0, 0.0), (145.0, 200.0)], [(0.0, 230.0), (256.0, 230.0)]],
                     ["footway", "residential", "standard_gauge"], ids=["id000", "id001", "id002"],
                     subtypes=["road", "road", "rail"], flags=[(0, "is_bridge")])

        def slab(mesh):
            if mesh is None:
                return False
            P = mesh[0]
            return bool(((P[:, 0] > 105) & (P[:, 0] < 155) & (np.abs(P[:, 1] - 128.0) < 3.0)).any())
        self.assertFalse(railways.foot_clear(), "off by default until looked at in the game")
        with unittest.mock.patch.object(railways, "FOOT_CLEAR", False):
            self.assertTrue(slab(railways.tile_mesh(FRAME, 0, 0, [f], valley)), "as before: the slab over the street")
        with unittest.mock.patch.object(railways, "FOOT_CLEAR", True):
            self.assertFalse(slab(railways.tile_mesh(FRAME, 0, 0, [f], valley)), "left out")
        g = features([[(100.0, 128.0), (160.0, 128.0)], [(145.0, 0.0), (145.0, 200.0)]], ["footway", "residential"],
                     ids=["id000", "id001"], subtypes=["road", "road"], flags=[(0, "is_bridge")])
        self.assertFalse(slab(railways.tile_mesh(FRAME, 0, 0, [g], valley)), "no railway: left out, as before")

    def test_under_a_model_bridge_left_out(self):
        """GitHub #1071: Perth's Elizabeth Quay footbridge is a 3dmr model; the walkway's own deck stood in it."""
        everywhere = lambda xy: np.ones(len(xy), bool)          # noqa: E731
        nowhere = lambda xy: np.zeros(len(xy), bool)            # noqa: E731
        self.assertIsNone(railways.tile_mesh(FRAME, 0, 0, [bridge()], valley, under=everywhere))
        self.assertIsNotNone(railways.tile_mesh(FRAME, 0, 0, [bridge()], valley, under=nowhere))

    def test_on_the_ground_or_switched_off_nothing(self):
        ground_path = features([[(100.0, 128.0), (160.0, 128.0)]], ["footway"], subtypes=["road"])
        self.assertIsNone(railways.tile_mesh(FRAME, 0, 0, [ground_path], valley))
        with unittest.mock.patch.object(railways, "FOOTBRIDGES_ON", False):
            self.assertIsNone(railways.tile_mesh(FRAME, 0, 0, [bridge()], valley))

    def test_deck_rule(self):
        xy = np.c_[np.arange(0.0, 41.0, 2.0), np.zeros(21)]
        self.assertIsNotNone(footbridges.deck(xy, valley(xy + [110.0, 0.0]), []))
        self.assertIsNone(footbridges.deck(xy, flat(xy), []), "no room under it")

    def test_parallel_footbridge_on_road_bridge_deck_is_skipped(self):
        from test_roads import rules
        # Road width 8 m, walk 0 -> deck edge at 4.0 m, hw = 4.5 m; footway at y=131.5 (dist 3.5 m) sits on deck.
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 131.5), (158.0, 131.5)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        cell.rules["level"] = rules([(0, 1.0), (1, 1.0)], "float")
        self.assertEqual(footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0)), [])

    def test_perpendicular_footbridge_over_road_bridge_is_kept(self):
        from test_roads import rules
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(130.0, 100.0), (130.0, 156.0)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        cell.rules["level"] = rules([(0, 1.0), (1, 1.0)], "float")
        got = footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "f0")

    def test_elevated_parallel_footbridge_is_kept(self):
        from test_roads import rules
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 131.5), (158.0, 131.5)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        cell.rules["level"] = rules([(0, 1.0), (1, 2.0)], "float")
        got = footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "f0")

    def test_lower_parallel_footbridge_under_road_bridge_is_kept(self):
        # P1 witness: footbridge at level 1 under road bridge at level 2 must not be removed.
        from test_roads import rules
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 131.5), (158.0, 131.5)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        cell.rules["level"] = rules([(0, 2.0), (1, 1.0)], "float")
        got = footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "f0")

    def test_separate_parallel_footbridge_outside_deck_is_kept(self):
        # P1 witness: road width 8 m, walk 0 -> hw = 4.5 m; footbridge at y=136.4 (dist 8.4 m) must stay.
        from test_roads import rules
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 136.4), (158.0, 136.4)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        cell.rules["level"] = rules([(0, 1.0), (1, 1.0)], "float")
        got = footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "f0")

    def test_separate_parallel_footbridge_beside_a_deck_without_sidewalks_is_kept(self):
        # The 8 m deck draws no sidewalk (Spec.walk is 2.5 m all the same): a footbridge 2.5 m past its edge is its own.
        from test_roads import rules
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 134.5), (158.0, 134.5)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        cell.rules["level"] = rules([(0, 1.0), (1, 1.0)], "float")
        got = footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0))
        self.assertEqual([g[0] for g in got], ["f0"])

    def test_partially_overlapping_footbridge_is_kept(self):
        # P2 witness: footbridge x=102..200 overlaps road x=100..160 by ~59% (< 85% cutoff) -> kept.
        from test_roads import rules
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 131.5), (200.0, 131.5)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        cell.rules["level"] = rules([(0, 1.0), (1, 1.0)], "float")
        got = footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "f0")

    def test_unset_road_level_does_not_drop_elevated_footbridge(self):
        # P2 witness: unset road level defaults to 1.0, so footbridge at level 2.0 is kept.
        from test_roads import rules
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 131.5), (158.0, 131.5)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        cell.rules["level"] = rules([(1, 2.0)], "float")
        got = footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "f0")

    def test_footbridge_parallel_to_ground_road_is_not_skipped(self):
        from test_roads import rules
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 131.5), (158.0, 131.5)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        got = footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], "f0")

    def test_parallel_footbridge_with_unset_level_on_road_bridge_is_skipped(self):
        from test_roads import rules
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 131.5), (158.0, 131.5)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        self.assertEqual(footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0)), [])

    def test_tile_mesh_drops_duplicate_sidewalk_bridge_and_keeps_standalone(self):
        from test_roads import rules
        dup = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 131.5), (158.0, 131.5)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        dup.rules["width"] = rules([(0, 8.0)], "float")
        self.assertIsNone(railways.tile_mesh(FRAME, 0, 0, [dup], valley))

        standalone = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 136.4), (158.0, 136.4)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        standalone.rules["width"] = rules([(0, 8.0)], "float")
        self.assertIsNotNone(railways.tile_mesh(FRAME, 0, 0, [standalone], valley))

    def test_walkway_bridge_spec_cannot_suppress_footbridge(self):
        # P2 #1: even if roads.bridge_specs() returns a spec for a non-road walkway class, it must never
        # suppress a footbridge (or itself).
        from types import SimpleNamespace
        from unittest import mock
        import roads
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 129.0), (158.0, 129.0)]],
            ["path", "footway"],
            ids=["p0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        fake_spec = SimpleNamespace(width=4.0, walk=0.0, cls="path")
        with mock.patch.object(roads, "bridge_specs", return_value=[fake_spec, None]):
            got = footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0))
        self.assertEqual([g[0] for g in got], ["f0", "p0"])

    def test_skewed_45_deg_crossing_is_kept(self):
        # P2 #3: a short ~14 m footbridge crossing an 8 m road bridge at 45 degrees is a crossing, not a duplicate.
        from test_roads import rules
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(125.0, 123.0), (135.0, 133.0)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        got = footbridges.parts(FRAME, [cell], (0.0, 0.0, 256.0, 256.0))
        self.assertEqual([g[0] for g in got], ["f0"])

    def test_parts_accepts_one_shot_cell_iterator(self):
        from test_roads import rules
        cell = features(
            [[(100.0, 128.0), (160.0, 128.0)], [(102.0, 131.5), (158.0, 131.5)]],
            ["primary", "footway"],
            ids=["r0", "f0"],
            subtypes=["road", "road"],
            flags=[(0, "is_bridge"), (1, "is_bridge")],
        )
        cell.rules["width"] = rules([(0, 8.0)], "float")
        self.assertEqual(footbridges.parts(FRAME, iter([cell]), (0.0, 0.0, 256.0, 256.0)), [])


if __name__ == "__main__":
    unittest.main()
