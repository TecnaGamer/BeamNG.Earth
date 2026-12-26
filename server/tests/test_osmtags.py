"""osmtags.py: OpenStreetMap's road tags (lanes, width, speed limit...) joined to Overture's road segments by way id,
and the roads using them (roads.road_specs / carriageway, navgraph lanes)."""
import os
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import navgraph  # noqa: E402
import osmtags  # noqa: E402
import roads  # noqa: E402
from test_roads import features  # noqa: E402


def tagged(lines, classes, records, tags):
    f = features(lines, classes)
    f.attrs["src_record"] = np.array(records)
    return osmtags.join(f, tags)


class JoinTest(unittest.TestCase):
    def test_decoded_row_group_rows(self):
        # a row group's table (OsmTags._decode's layout): texts as UTF-8 blobs, numbers NaN where missing
        names = list(osmtags.COLUMNS)
        t = {"id": np.array([7, 9], np.int64), "race": np.array([False, True]),
             "bus": np.array([False, False]), "frn": np.array([100, 101], np.int64)}
        for c in names:
            if c in osmtags.TEXT_COLUMNS:
                vals = ["Straße", None] if c == "name" else [None, None]
                enc = [b"" if v is None else v.encode("utf-8") for v in vals]
                t[c + "_ok"] = np.array([v is not None for v in vals])
                t[c + "_off"] = np.concatenate([[0], np.cumsum([len(b) for b in enc])])
                t[c] = np.frombuffer(b"".join(enc), np.uint8)
            else:
                t[c] = np.array([2.0 if c == "lanes" else np.nan, np.nan])
        rows = osmtags._rows(t, [0, 1])
        self.assertEqual(rows[0][:4], (7, False, False, 100))
        got = dict(zip(names, rows[0][4:]))
        self.assertEqual(got["name"], "Straße")
        self.assertEqual(got["lanes"], 2)
        self.assertIsInstance(got["lanes"], int)
        self.assertIsNone(got["width"])
        self.assertEqual(rows[1][:4], (9, True, False, 101))
        self.assertTrue(all(v is None for v in rows[1][4:]))

    def test_a_shard_build_from_before_osm_bridge_still_reads(self):
        # (#1605's osm_bridge: the published shards lack it until the next weekly build; their cells keep their tags)
        import osmtagshards
        t = {"id": np.array([7], np.int64), "race": np.array([False]), "bus": np.array([False]),
             "frn": np.array([0], np.int64)}
        for c in osmtags.COLUMNS:
            if c in osmtags.OPTIONAL_TEXT:
                continue
            if c in osmtags.TEXT_COLUMNS:
                b = b"both" if c == "sidewalk" else b""
                t[c + "_ok"], t[c + "_off"], t[c] = (np.array([bool(b)]), np.array([0, len(b)], np.int32),
                                                     np.frombuffer(b, np.uint8))
            else:
                t[c] = np.array([0.5 if c in ("bx0", "by0") else 1.5 if c in ("bx1", "by1") else np.nan])
        tags = osmtags._tags_of(osmtags.cell_rows(t, (0., 0., 2., 2.)))
        self.assertEqual(tags, {7: {"sidewalk": "both", "bx0": 0.5, "by0": 0.5, "bx1": 1.5, "by1": 1.5}})
        num = [[c, 4 if c in osmtags.EXACT32 else 8] for c in osmtags.COLUMNS
               if c not in osmtags.TEXT_COLUMNS and c not in ("bx0", "by0", "bx1", "by1")]
        text = [c for c in osmtags.COLUMNS if c in osmtags.TEXT_COLUMNS]
        lines = list(osmtags.RACEWAY_COLUMNS[1:])
        self.assertTrue(osmtagshards.schema_ok({"numeric": num, "text": text, "lines": lines}))
        old = [c for c in text if c not in osmtags.OPTIONAL_TEXT]
        self.assertTrue(osmtagshards.schema_ok({"numeric": num, "text": old, "lines": lines}), "an older build")
        self.assertFalse(osmtagshards.schema_ok({"numeric": num, "text": old[:-1], "lines": lines}))

    def test_way_id(self):
        self.assertEqual(osmtags.way_id("w1360453999@2"), 1360453999)
        self.assertIsNone(osmtags.way_id("n12@1"))
        self.assertIsNone(osmtags.way_id(""))
        self.assertIsNone(osmtags.way_id(None))

    def test_join_by_way_id(self):
        f = tagged([[(0, 0), (100, 0)], [(0, 20), (100, 20)], [(0, 40), (100, 40)]], ["primary"] * 3,
                   ["w5@3", "w6@1", "t-tomtom"], {5: {"lanes": 4, "width": 13.5, "sidewalk": "both"}, 6: {}})
        self.assertEqual(f.attrs["osm_lanes"][0], 4)
        self.assertTrue(np.isnan(f.attrs["osm_lanes"][1]) and np.isnan(f.attrs["osm_lanes"][2]))
        self.assertEqual(str(f.attrs["osm_sidewalk"][0]), "both")
        self.assertEqual(str(f.attrs["osm_sidewalk"][2]), "")

    def test_relation_segment_takes_the_same_named_way_around_it(self):
        """Samara's Novo-Sadovaya: Overture's segments from a relation ("r3851280@53") had no way id, so no lane count,
        and were drawn 10 m wide instead of 6 lanes. Such a segment takes the tags of the way of its name whose bbox
        (grown by NAME_MATCH_M) holds its middle, not that way's oneway (one carriageway of the road, maybe)."""
        from test_roads import LAT, LON, M_LAT, M_LON, features
        f = features([[(0, 0), (100, 0)], [(0, 500), (100, 500)], [(0, 10), (100, 10)]], ["primary"] * 3)
        f.attrs["src_record"] = np.array(["r7@1", "r7@1", "r8@1"])
        f.attrs["name"] = np.array(["Main", "Main", "Side"])
        bbox = {"bx0": float(LON - 10 / M_LON), "by0": float(LAT - 5 / M_LAT), "bx1": float(LON + 110 / M_LON),
                "by1": float(LAT + 5 / M_LAT)}       # (osm_tags' floats: the join's contract)
        osmtags.join(f, {9: dict(bbox, name="Main", lanes=6, osm_oneway="yes", sidewalk="separate")})
        self.assertEqual(f.attrs["osm_lanes"][0], 6)
        self.assertEqual(str(f.attrs["osm_sidewalk"][0]), "separate")
        self.assertEqual(str(f.attrs["osm_oneway"][0]), "", "oneway is not inherited")
        self.assertTrue(np.isnan(f.attrs["osm_lanes"][1]), "the same name 500 m away")
        self.assertTrue(np.isnan(f.attrs["osm_lanes"][2]), "another name inside the bbox")
        self.assertGreater(roads.road_specs(f)[0].width, roads.road_specs(f)[2].width)


class SpecTest(unittest.TestCase):
    def test_lanes_set_the_width_and_the_markings(self):
        f = tagged([[(0, 0), (200, 0)], [(0, 30), (200, 30)]], ["secondary", "secondary"], ["w1@1", "w2@1"],
                   {1: {"lanes": 4}})
        a, b = roads.road_specs(f)
        self.assertEqual(a.lanes, 4)
        self.assertIsNone(b.lanes)
        self.assertGreaterEqual(a.width, 4 * roads.LANE_W["secondary"], "four lanes wide")
        self.assertGreater(a.width, b.width, "wider than the class's guess")

    def test_a_road_not_built_yet_is_not_drawn(self):
        """GitHub #184: a trunk road under construction (OSM highway=construction, which Overture calls "unknown") was
        drawn as a finished road; highway=proposed likewise. Any other highway value is drawn as before."""
        f = tagged([[(0, 0), (200, 0)], [(0, 30), (200, 30)], [(0, 60), (200, 60)]], ["unknown"] * 3,
                   ["w1@1", "w2@1", "w3@1"],
                   {1: {"osm_highway": "construction"}, 2: {"osm_highway": "proposed"}, 3: {"lanes": 2}})
        specs = roads.road_specs(f)
        self.assertIsNone(specs[0])
        self.assertIsNone(specs[1])
        self.assertIsNotNone(specs[2])
        self.assertTrue(roads.unbuilt(f, 0) and not roads.unbuilt(f, 2))
        # a cell cached before the column existed: drawn as before
        g = features([[(0, 0), (200, 0)]], ["unknown"])
        self.assertIsNotNone(roads.road_specs(g)[0])

    def test_overture_s_under_construction_flag_over_most_of_it_is_not_built(self):
        """The Gotthard road tunnel's second bore (highway=construction until ~2029) came with the open tunnel's tags
        (Layercake has no construction ways) and Overture's is_under_construction flag: it was drawn beside the real
        bore, its portal in the A2's lanes. Flagged over a short stretch (roadworks): drawn."""
        f = features([[(0, 0), (200, 0)], [(0, 30), (200, 30)], [(0, 60), (200, 60)]], ["trunk"] * 3,
                     flags=[(0, "is_under_construction"), (1, "is_under_construction", 0.1, 0.2), (2, "is_tunnel")])
        self.assertTrue(roads.unbuilt(f, 0))
        self.assertFalse(roads.unbuilt(f, 1))
        self.assertFalse(roads.unbuilt(f, 2))
        specs = roads.road_specs(f)
        self.assertIsNone(specs[0])
        self.assertIsNotNone(specs[1])

    def test_osm_width_is_the_width(self):
        f = tagged([[(0, 0), (200, 0)]], ["residential"], ["w1@1"], {1: {"width": 9.0, "lanes": 2}})
        self.assertAlmostEqual(roads.road_specs(f)[0].width, 9.0)

    def test_nonsense_is_not_believed(self):
        f = tagged([[(0, 0), (200, 0)]], ["residential"], ["w1@1"], {1: {"width": 400.0, "lanes": 40}})
        sp = roads.road_specs(f)[0]
        self.assertIsNone(sp.lanes)
        self.assertLess(sp.width, 40.0)

    def test_maxspeed_fills_a_missing_limit(self):
        f = tagged([[(0, 0), (200, 0)]], ["residential"], ["w1@1"], {1: {"maxspeed": 40.2336}})
        self.assertAlmostEqual(roads.road_specs(f)[0].kmh, 40.2336)

    def test_navgraph_takes_the_lane_count(self):
        self.assertEqual(navgraph._lanes(7.0, False, 4), (2, 2))
        self.assertEqual(navgraph._lanes(7.0, True, 3), (3, 0))
        self.assertEqual(navgraph._lanes(7.0, False), navgraph._lanes(7.0, False, None))



class OsmAheadOfClassTest(unittest.TestCase):
    """Lane counts and widths follow OpenStreetMap ahead of the class's defaults (the user, 2026-10-27: "it leans on
    the road's class definition more than the road's actual metadata")."""

    def box(self, x0, x1, y=0.0):
        from test_roads import LAT, LON, M_LAT, M_LON
        return {"bx0": float(LON + x0 / M_LON), "by0": float(LAT + (y - 5) / M_LAT), "bx1": float(LON + x1 / M_LON),
                "by1": float(LAT + (y + 5) / M_LAT)}        # (osm_tags' floats: the join's contract)

    def test_a_lane_count_goes_on_along_its_own_road(self):
        """#951: from piece to piece where the road goes on, never to a road of its name elsewhere, nor to one of the
        other sense."""
        from test_roads import rules
        f = features([[(0, 0), (100, 0)], [(100, 0), (200, 0)], [(0, 300), (100, 300)], [(200, 0), (300, 0)],
                      [(200, 50), (100, 0)]], ["secondary"] * 5)
        f.rules["oneway"] = rules([(3, 1.0)], "float")
        f.attrs["src_record"] = np.array(["w1@1", "w2@1", "w3@1", "w4@1", "w5@1"])
        f.attrs["name"] = np.array(["Main"] * 4 + ["Side"])
        tags = {1: dict(self.box(0, 210), name="Main", lanes=4), 2: dict(self.box(100, 200), name="Main"),
                3: dict(self.box(0, 100, 300), name="Main"),
                4: dict(self.box(200, 300), name="Main", osm_oneway="yes")}
        osmtags.join(f, tags)
        self.assertTrue(np.isnan(f.attrs["osm_lanes"][1]), "the tag columns hold the way's own tags")
        sp = roads.road_specs(f)
        self.assertEqual(sp[1].lanes, 4, "the untagged way of the street takes its count")
        self.assertIsNone(sp[2].lanes, "the same name 300 m off: none")
        self.assertIsNone(sp[3].lanes, "a one-way does not take a two-way's count")
        self.assertIsNone(sp[4].lanes, "another street joining it")

    def test_a_named_road_with_no_count_on_it_has_none(self):
        """A count somewhere in the cell, none along this road: it got LANE_FLOW_MAX (Via Veglia, Milan: 8 lanes, 24.8 m)."""
        f = features([[(0, 0), (100, 0)], [(0, 300), (100, 300)], [(100, 300), (200, 300)]], ["tertiary"] * 3)
        f.attrs["src_record"] = np.array(["w1@1", "w2@1", "w3@1"])
        f.attrs["name"] = np.array(["Main", "Side", "Side"])
        osmtags.join(f, {1: dict(self.box(0, 100), name="Main", lanes=4), 2: dict(self.box(0, 100, 300), name="Side"),
                         3: dict(self.box(100, 200, 300), name="Side")})
        self.assertEqual([s.lanes for s in roads.road_specs(f)], [4, None, None])

    def test_a_carriageway_does_not_take_the_other_way_s_lanes(self):
        """Xujiahui Road, Shanghai (#951): the two ramps of an underpass, one-way each way 19.7 m apart, one mapped with 4
        lanes and one without: the second took the first's count, and both were stretched to 12 m over the street
        between them. Each keeps its own width; the count goes on along its own carriageway, two pieces on."""
        from test_roads import rules
        f = features([[(0, 0), (300, 0)], [(300, 19.7), (200, 19.7)], [(300, 0), (400, 0)], [(400, 0), (500, 0)],
                      [(200, 19.7), (0, 19.7)]], ["primary"] * 5)
        f.rules["oneway"] = rules([(i, 1.0) for i in range(5)], "float")
        f.attrs["src_record"] = np.array([f"w{i}@1" for i in range(1, 6)])
        f.attrs["name"] = np.array(["Xujiahui Road"] * 5)
        box = dict(self.box(0, 500, 10), name="Xujiahui Road", osm_oneway="yes")
        osmtags.join(f, {1: dict(box, lanes=4), 2: dict(box), 3: dict(box), 4: dict(box), 5: dict(box)})
        town = roads.road_specs(f, lambda la, lo: np.ones(np.shape(la), bool))
        self.assertEqual([s.lanes for s in town[2:4]], [4, 4])
        for s in (town[1], town[4]):
            self.assertIsNone(s.lanes)
            self.assertAlmostEqual(s.width, roads.carriageway("primary", "paved", True, None, True))
        self.assertAlmostEqual(town[0].width, 4 * roads.LANE_W["primary"], msg="its lanes, no wider for the gap")

    def test_a_two_way_with_lanes_is_not_made_a_divided_carriageway(self):
        """Portland's Rosa Parks Way: two two-way ways of one name 20 m apart, lanes=3 each (1 + 1 + a turn lane),
        were made one-way carriageways of 3 lanes each."""
        f = tagged([[(0, 0), (300, 0)], [(300, 20), (0, 20)]], ["primary"] * 2, ["w1@1", "w2@1"],
                   {1: {"lanes": 3}, 2: {"lanes": 3}})
        f.attrs["name"] = np.array(["Rosa Parks Way"] * 2)
        for sp in roads.road_specs(f):
            self.assertFalse(sp.oneway)
            self.assertEqual(navgraph._lanes(navgraph.driving_width(sp), False, sp.lanes), (1, 1))

    def test_bridge_without_lanes_takes_the_same_named_way_count(self):
        """GitHub #378: a bridge drawn at its class's 8 m instead of OSM's 4 lanes. Here the bridge's own way has no
        lane count; it takes the street's (4), and the deck is as wide as 4 lanes."""
        f = features([[(-300, 0), (-100, 0)], [(-100, 0), (100, 0)]], ["primary"] * 2,
                     levels=[(1, 1.0, 0.0, 1.0)])
        f.attrs["src_record"] = np.array(["w1@1", "w2@1"])
        f.attrs["name"] = np.array(["Kommunalny"] * 2)
        osmtags.join(f, {1: dict(self.box(-300, -90), name="Kommunalny", lanes=4),
                         2: dict(self.box(-100, 100), name="Kommunalny")})
        sp = roads.bridge_specs(f)[1]
        self.assertEqual(sp.lanes, 4)
        self.assertGreaterEqual(sp.width, 4 * roads.LANE_W.get("primary", roads.LANE_W_DEFAULT))

    def test_relation_segment_takes_the_two_way_count_not_split(self):
        """GitHub #175 (Kostiantynivka, vul. Konrada Hampera): a relation segment (no way id) beside the same street's
        two-way 4-lane way, a one-way 1-lane ramp and an untagged side piece was drawn as one 3.5 m one-way lane: the road narrowed
        sharply. It takes the two-way's 4 lanes and stays two-way."""
        f = features([[(0, 0), (100, 0), (200, 0)], [(200, 0), (400, 0)], [(0, 10), (200, 10)], [(50, 0), (150, 0)]],
                     ["secondary", "secondary", "secondary", "unclassified"])
        f.attrs["src_record"] = np.array(["r9@1", "w1@1", "w2@1", "w3@1"])
        f.attrs["name"] = np.array(["Hampera"] * 4)
        osmtags.join(f, {1: dict(self.box(0, 400), name="Hampera", lanes=4),
                         2: dict(self.box(0, 200, 10), name="Hampera", lanes=1, osm_oneway="yes"),
                         3: dict(self.box(50, 150), name="Hampera")})    # (the smallest around it: no count)
        sp = roads.road_specs(f)[0]
        self.assertEqual(sp.lanes, 4)
        self.assertFalse(sp.oneway)
        self.assertGreaterEqual(sp.width, 4 * roads.LANE_W.get("secondary", roads.LANE_W_DEFAULT))

    def test_driving_width_follows_the_lane_count(self):
        sp = tagged([[(0, 0), (200, 0)]], ["residential"], ["w1@1"], {1: {"lanes": 4}})
        sp = roads.road_specs(sp)[0]
        self.assertAlmostEqual(navgraph.driving_width(sp), 4 * roads.LANE_W_DEFAULT, "not the class's 2 lanes")

    def test_measured_width_does_not_override_the_lane_count(self):
        f = tagged([[(0, 0), (200, 0)]], ["secondary"], ["w1@1"], {1: {"lanes": 4}})
        sp = roads.road_specs(f, None, lambda fid, ll: (7.0, 2.0))[0]
        self.assertGreaterEqual(sp.width, 4 * roads.LANE_W["secondary"])


class OnewayJoinTest(unittest.TestCase):
    def test_one_way_end_moves_to_its_own_lane_of_the_two_way(self):
        """A one-way (north) ending on a two-way's centre line moves right of its travel by a quarter of the two-way's
        width, faded along it; its other end, on another one-way, stays."""
        import oneway_joins
        from test_roads import M_LON
        f = features([[(-100, 0), (0, 0), (100, 0)], [(0, -60), (0, -30), (0, 0)], [(0, -60), (40, -60)]],
                     ["secondary", "residential", "residential"])
        f.attrs["osm_oneway"] = np.array(["", "yes", "yes"])
        f.attrs["osm_lanes"] = np.array([4.0, np.nan, np.nan])
        x0 = f.lonlat[:, 0].copy()
        self.assertEqual(oneway_joins.apply(f), 1)
        dx = (f.lonlat[:, 0] - x0) * M_LON
        self.assertAlmostEqual(dx[5], min(4 * oneway_joins.LANE_M / 4, oneway_joins.MAX_SHIFT_M), places=3)
        self.assertEqual(dx[4], 0.0, "30 m along: past the fade")
        self.assertEqual(dx[3], 0.0, "the end on the other one-way stays")
        self.assertTrue(np.all(dx[:3] == 0.0), "the two-way stays")

class RacewayTest(unittest.TestCase):
    """GitHub #143: OpenStreetMap's raceways appended to Overture's roads (which have none), drawn as 12 m paved
    roads unless mapped wider, never graded flat (an oval's banking is the terrain's)."""

    def ways(self):
        return [{"id": 352070316, "name": "Speedway", "surface": "asphalt", "width": "18 m",
                 "coords": np.array([[-81.07, 29.18], [-81.06, 29.18], [-81.06, 29.19]])},
                {"id": 7, "coords": np.array([[-81.08, 29.18], [-81.075, 29.18]])},
                {"id": 8, "bridge": "yes", "coords": np.array([[-81.08, 29.185], [-81.075, 29.185]])}]

    def test_features_and_concat(self):
        import mapgeom
        rw = osmtags.raceway_features(self.ways())
        self.assertEqual(list(rw.ids), ["osm-raceway-000000000007", "osm-raceway-000000000008",
                                        "osm-raceway-000352070316"])
        base = features([[(0, 0), (100, 0)]], ["residential"])
        both = mapgeom.concat(base, rw)
        self.assertEqual(len(both), 4)
        self.assertEqual(list(both.ids), sorted(both.ids), "ids ascending")
        self.assertEqual(str(both.attrs["class"][3]), "raceway")
        self.assertEqual(str(both.attrs["subtype"][0]), "road", "the base keeps its columns")
        sp = roads.road_specs(both)
        self.assertEqual(sp[3].kind, "paved")
        self.assertAlmostEqual(sp[3].width, 18.0, msg="the mapped width")
        self.assertGreaterEqual(sp[1].width, roads.STYLE["raceway"][0])
        self.assertTrue(roads.bridge_specs(both)[2] is not None, "a raceway bridge")
        self.assertEqual(len(both.parts(3)[0][0]), 3)

    def test_a_facility_outline_round_its_track_is_not_a_track(self):
        """GitHub #1010: Tsukuba Circuit's site outline (leisure=sports_centre, also highway=raceway) round its track."""
        def ring(lon0, lat0, w, h, n=8):
            t = np.linspace(0, 2 * np.pi, n + 1)
            return np.c_[lon0 + w * np.cos(t), lat0 + h * np.sin(t)]
        site, track = ring(139.92, 36.15, 0.006, 0.004), ring(139.92, 36.15, 0.003, 0.002, 40)
        self.assertTrue(osmtags.is_outline(site, [track]))
        self.assertFalse(osmtags.is_outline(site, []), "nothing inside: a loop of its own")
        self.assertFalse(osmtags.is_outline(site[:-2], [track]), "open: a track")
        self.assertFalse(osmtags.is_outline(track, [site]), "the track is inside, not round")
        # an oval's infield course leaves the oval and comes back to it: the oval stays
        infield = np.r_[site[2:3], [[139.92, 36.15]], site[4:5]]
        self.assertFalse(osmtags.is_outline(site, [infield]))
        near = ring(139.92, 36.15, 0.006 - 0.00003, 0.004 - 0.00003)      # (~3 m inside the ring all round)
        self.assertFalse(osmtags.is_outline(site, [near]), "a pit lane along it")
        # a kart course's loop round its own links, one of them joined to nothing (Tsukuba's Course 1000): a track
        link = np.array([[139.9195, 36.1495], [139.9200, 36.1497]])
        self.assertTrue(osmtags.is_outline(site, [track, link]), "the site round its tracks")
        self.assertFalse(osmtags.is_outline(site, [link, infield]), "a loop with a joined link is a track")

    def test_only_an_untagged_raceway_may_be_an_outline(self):
        names = list(osmtags.COLUMNS)

        def row(**tags):
            return (1, True, False, 10, *[tags.get(c) for c in names])
        self.assertTrue(osmtags._maybe_outline(row(name="Tsukuba Circuit")))
        for tags in ({"osm_surface": "asphalt"}, {"width": 10.0}, {"lanes": 2}, {"osm_oneway": "yes"}):
            self.assertFalse(osmtags._maybe_outline(row(**tags)), tags)

    def test_busway_is_a_paved_carriageway_and_sorts_before_a_raceway(self):
        import mapgeom
        ways = [{"id": 1433304574, "highway": "busway", "name": "Zuidtangent", "surface": "asphalt",
                 "oneway": "yes", "coords": np.array([[4.667, 52.360], [4.666, 52.360]])},
                {"id": 7399350, "highway": "busway", "name": "Zuidtangent", "tunnel": "yes", "layer": "-1",
                 "coords": np.array([[4.671, 52.349], [4.671, 52.350]])}]
        bw = osmtags.busway_features(ways)
        self.assertEqual([str(v) for v in bw.ids], ["osm-busway-000007399350", "osm-busway-001433304574"])
        self.assertEqual(str(bw.attrs["class"][0]), "busway")
        sp = roads.road_specs(bw)
        self.assertEqual(sp[1].kind, "paved")
        self.assertAlmostEqual(sp[1].width, 7.0)
        self.assertTrue(sp[1].oneway)
        self.assertIsNone(sp[1].lanes, "no mapped count: the 7 m is not two lanes")
        line = np.array([[0.0, 0, 0], [80.0, 0, 0]])
        kinds = {lk.get("kind") for lk, _, _ in roads.extras(sp[1], line, 4.67, country="NL")}
        self.assertIn("edge", kinds)
        self.assertNotIn("centre", kinds, "one-way: no centre line")
        self.assertNotIn("lane", kinds, "no invented dash")
        mapped = osmtags.busway_features([{"id": 1, "lanes": "2", "oneway": "yes",
                                           "coords": np.array([[4.67, 52.36], [4.66, 52.36]])}])
        self.assertEqual(mapped.attrs["osm_lanes"][0], 2)
        self.assertEqual(roads.road_specs(mapped)[0].lanes, 2)
        self.assertTrue(roads.tunnel_specs(bw)[0] is not None, "the canal crossing is a tunnel")
        self.assertTrue(roads.road_specs(bw)[0] is None, "a tunnel its whole length is not also a ground road")
        base = features([[(0, 0), (100, 0)]], ["residential"])
        races = osmtags.raceway_features([{"id": 7, "coords": np.array([[0.0, 0.0], [0.01, 0.0]])}])
        both = mapgeom.concat(mapgeom.concat(base, bw), races)
        self.assertEqual(list(both.ids), sorted(both.ids))
        self.assertIn("busway", navgraph.DRIVE)

    def test_not_graded(self):
        import grading
        self.assertIn("raceway", grading.UNGRADED)

    def test_wkb_linestring(self):
        import struct
        wkb = struct.pack("<BII", 1, 2, 2) + struct.pack("<4d", 1.0, 2.0, 3.0, 4.0)
        np.testing.assert_allclose(osmtags._linestring(wkb), [[1, 2], [3, 4]])
        self.assertIsNone(osmtags._linestring(struct.pack("<BI", 1, 3) + b"x" * 20), "a polygon is not a line")


class TableSaveTest(unittest.TestCase):
    """GitHub #663: a decoded row group table is used even when its file cannot be saved (Windows: the file there is
    open in another process, PermissionError), and the temporary file goes."""

    def make(self, tmp):
        import threading
        import types
        ot = osmtags.OsmTags.__new__(osmtags.OsmTags)
        ot._lock, ot._tables = threading.Lock(), {}
        table = {"id": np.array([7], np.int64)}
        ot._decode = lambda *a: table
        remote = types.SimpleNamespace(cache_dir=tmp)
        return ot, remote, table

    def check(self, there):
        import tempfile
        from unittest import mock
        import staging
        with tempfile.TemporaryDirectory() as tmp:
            ot, remote, table = self.make(tmp)
            d = os.path.join(tmp, osmtags.TABLE_DIR)
            if there:                           # (a copy another process wrote and holds open)
                os.makedirs(d)
                with open(os.path.join(d, "3.npz"), "wb") as f:
                    f.write(b"held")

            real = os.replace

            def denied(a, b):                   # (Windows: the table's file is open in another process)
                if os.path.dirname(b) == d:
                    raise PermissionError(5, "Access is denied")
                return real(a, b)
            with mock.patch("os.replace", denied), mock.patch.object(staging, "REPLACE_WAITS", (0.0,)):
                got = ot._table(None, "uri", {}, 3, remote, "demand")
            self.assertIs(got, table)
            self.assertFalse([n for n in os.listdir(d) if "tmp" in n])

    def test_replace_denied_with_a_copy_there(self):
        self.check(True)

    def test_replace_denied_nothing_there(self):
        self.check(False)


class DeadHostTest(unittest.TestCase):
    """The tag host unreachable (2026-11-08, GitHub #435): one probe, the rest fail at once, nobody waits behind it."""

    def test_one_probe_then_the_marker_answers(self):
        import tempfile
        import threading
        import time
        import rangeread

        class Fetcher:
            calls = 0
            gate = threading.Event()

            def get(self, *a, **k):
                Fetcher.calls += 1
                Fetcher.gate.wait(5)
                raise OSError("connect timed out")

        with tempfile.TemporaryDirectory() as d:
            t = osmtags.OsmTags(d, Fetcher())
            first = []
            th = threading.Thread(target=lambda: first.append(self._ask(t)))
            th.start()
            while not Fetcher.calls:
                time.sleep(0.01)
            t0 = time.time()
            self.assertIn("another thread", self._ask(t))      # (while the first is still waiting on the host)
            self.assertLess(time.time() - t0, 1.0)
            self.assertTrue(os.path.exists(os.path.join(d, t.DIR, "unreachable")))   # (claimed before the answer)
            Fetcher.gate.set()
            th.join(5)
            self.assertEqual(Fetcher.calls, 1)
            self.assertIn("connect timed out", first[0])
            self.assertIn("unreachable at the last try", self._ask(t))
            self.assertEqual(Fetcher.calls, 1)                 # (the marker answered: no second request)

    @staticmethod
    def _ask(t):
        import rangeread
        try:
            t.version()
        except (OSError, rangeread.RangeError) as e:
            return str(e)
        return ""


if __name__ == "__main__":
    unittest.main()
