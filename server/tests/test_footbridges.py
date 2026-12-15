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


if __name__ == "__main__":
    unittest.main()
