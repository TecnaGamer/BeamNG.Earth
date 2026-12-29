"""routing: the GPS's whole-route planning (OSRM response handling, simplification)."""
import sys
import copy
import gzip
import json
import threading
import unittest
import numpy as np
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import netfetch  # noqa: E402
import routing  # noqa: E402

OSRM_CAP = 16 * 1024 * 1024     # (C1a: the OSRM answer's cap, wire and decoded)
SMALL = {"code": "Ok", "routes": [{"distance": 1200.0, "duration": 90.0,
                                   "geometry": {"coordinates": [[-71.0589, 42.3601], [-71.0500, 42.3650]]}}]}


def osrm_body(size=None):
    """SMALL as OSRM's JSON, padded with an unknown field to exactly size bytes (a valid answer of that size)."""
    raw = json.dumps(SMALL).encode()
    if size is None:
        return raw
    head = raw[:-1] + b', "pad": "'
    return head + b"x" * (size - len(head) - 2) + b'"}'


class ScriptedNet:
    """A real netfetch.Fetcher (the real routing.openstreetmap.de policy: gzip, one attempt) on a scripted transport:
    (status, headers, body) per request, in order. Fake clock and sleep (the policy's 2 s between requests)."""

    def __init__(self, *answers):
        self.answers, self.urls, self.now = list(answers), [], 1791700000.0
        self.lock = threading.Lock()
        self.fetcher = netfetch.Fetcher(clock=self.clock, sleep=self.sleep, wall=self.clock, transport=self)

    def clock(self):
        with self.lock:
            return self.now

    def sleep(self, s):
        with self.lock:
            self.now += max(0.0, s)

    def request(self, url, headers, timeout):
        self.urls.append(url)
        return self.answers.pop(0)


def gz(body):
    return 200, {"content-encoding": "gzip"}, gzip.compress(body)


class OsrmCapTest(unittest.TestCase):
    """Codex r323 P1-1 / C1a: an OSRM answer is refused past OSRM_CAP bytes, on the wire or decoded, before any JSON
    decode (it had no limit plain and 256 MiB gzip); the route fails as for any fetch failure, with one GET."""
    A = (42.3601, -71.0589, 42.3650, -71.0500)

    def test_the_cap_is_16_mib(self):
        self.assertEqual(routing.OSRM_MAX_BYTES, OSRM_CAP)
        self.assertGreater(netfetch.GZIP_MAX_BYTES, OSRM_CAP, "smaller than the decode ceiling it replaces")

    def test_a_normal_answer_passes_and_the_url_is_unchanged(self):
        for bearing in (None, 90):
            net = ScriptedNet(gz(osrm_body()))
            r = routing.plan(*self.A, net=net.fetcher, bearing=bearing)
            self.assertEqual(r["dist"], 1200.0)
            self.assertEqual(net.urls, [routing.url(*self.A, bearing=bearing)])

    def test_an_answer_of_exactly_the_cap_passes(self):
        for answer in ((200, {}, osrm_body(OSRM_CAP)), gz(osrm_body(OSRM_CAP))):
            net = ScriptedNet(answer)
            self.assertEqual(routing.plan(*self.A, net=net.fetcher)["dist"], 1200.0)

    def test_an_oversized_answer_is_refused_and_not_asked_again(self):
        big = osrm_body(OSRM_CAP + 1)           # (valid JSON: only its size refuses it)
        for answer in ((200, {}, big), gz(big)):    # (past the cap on the wire; under it on the wire, past decoded)
            for bearing in (None, 90):
                net = ScriptedNet(answer, gz(osrm_body()))
                with self.assertRaises(netfetch.TooLarge) as cm:
                    routing.plan(*self.A, net=net.fetcher, bearing=bearing)
                self.assertIsInstance(cm.exception, netfetch.FetchError, "earthd.route's failure path")
                self.assertEqual(len(net.urls), 1, "one GET: the same answer would come without the heading")

    def test_a_real_sized_long_route_answer_passes_the_cap_and_parses(self):
        """NY->LA is ~35,000 vertices, ~2 MB as geojson (docs/research/2026-10-10-long-distance-gps.md: 71 steps and 1,747
        intersections); this answer uses 1,750 steps, more than the real route has, to be on the safe side."""
        n = 35000
        coords = [[-74.0 + i * 0.0007, 40.7 - i * 0.00009 + (i % 7) * 1e-5] for i in range(n)]
        steps = [{"distance": 2500.0, "duration": 120.0, "name": "Interstate 80 East", "ref": "I 80",
                  "maneuver": {"type": "turn", "modifier": "left", "location": coords[i * 20], "bearing_before": 90,
                               "bearing_after": 180},
                  "geometry": {"type": "LineString", "coordinates": coords[i * 20:i * 20 + 20]},
                  "intersections": [{"location": coords[i * 20], "bearings": [90, 270], "entry": [True, False],
                                     "out": 0}]} for i in range(1750)]
        body = json.dumps({"code": "Ok", "routes": [{"distance": 4497000.0, "duration": 160000.0,
                                                      "geometry": {"type": "LineString", "coordinates": coords},
                                                      "legs": [{"distance": 4497000.0, "duration": 160000.0,
                                                                "steps": steps}]}]}).encode()
        self.assertGreater(len(body), 1_900_000)
        self.assertLess(len(body), 3_500_000, "a few MB, far under the cap")
        for answer in ((200, {}, body), gz(body)):
            net = ScriptedNet(answer)
            r = routing.plan(*self.A, net=net.fetcher)
            self.assertEqual(r["dist"], 4497000.0)
            self.assertGreaterEqual(len(r["points"]), 2)
            self.assertEqual(len(r["steps"]), 1750)
            self.assertEqual(len(net.urls), 1)

    def test_an_oversized_http_400_answer_is_one_get_not_a_heading_retry(self):
        """TooLarge on a 400 (OSRM's NoSegment) is a normal route failure: the heading fallback is for a 400 answer
        that was read, not for one too large to read."""
        big = osrm_body(OSRM_CAP + 1)
        for answer in ((400, {}, big), (400, {"content-encoding": "gzip"}, gzip.compress(big))):
            net = ScriptedNet(answer, gz(osrm_body()))
            with self.assertRaises(netfetch.TooLarge):
                routing.plan(*self.A, net=net.fetcher, bearing=90)
            self.assertEqual(net.urls, [routing.url(*self.A, bearing=90)], "exactly one GET")

    def test_the_heading_fallback_is_capped_too(self):
        net = ScriptedNet((400, {}, b'{"code": "NoSegment"}'), (200, {}, osrm_body(OSRM_CAP + 1)))
        with self.assertRaises(netfetch.TooLarge):
            routing.plan(*self.A, net=net.fetcher, bearing=90)
        self.assertEqual(net.urls, [routing.url(*self.A, bearing=90), routing.url(*self.A)])
        net = ScriptedNet((400, {}, b'{"code": "NoSegment"}'), gz(osrm_body()))
        self.assertEqual(routing.plan(*self.A, net=net.fetcher, bearing=90)["dist"], 1200.0)
        self.assertEqual(net.urls, [routing.url(*self.A, bearing=90), routing.url(*self.A)])


class RoutingTest(unittest.TestCase):
    def test_simplify_keeps_corners(self):
        line = [(39.0, -76.0 + i * 1e-5) for i in range(50)] + [(39.0 + i * 1e-5, -76.0 + 49e-5) for i in range(1, 50)]
        s = routing.simplify(line)
        self.assertEqual(len(s), 3, "a straight run, a corner, a straight run")
        self.assertEqual(s[0], line[0])
        self.assertEqual(s[-1], line[-1])

    def test_parse(self):
        data = {"code": "Ok", "routes": [{"distance": 1234.5, "duration": 99.0,
                                         "geometry": {"coordinates": [[-76.59, 39.28], [-76.60, 39.28], [-76.60, 39.29]]}}]}
        r = routing.parse(data)
        self.assertEqual(r["points"][0], [39.28, -76.59])
        self.assertEqual((r["dist"], r["dur"]), (1234.5, 99.0))
        with self.assertRaises(ValueError):
            routing.parse({"code": "NoRoute", "routes": []})

    def test_a_coarser_line_says_how_far_off_its_road_it_may_be(self):
        # a zigzag of 10 m: more than MAX_POINTS vertices at the usual 4 m, none of them at 16 m
        zig = [[i * 0.0002, (i % 2) * 0.00009] for i in range(routing.MAX_POINTS + 2)]
        answer = lambda c: {"code": "Ok", "routes": [{"distance": 1.0, "duration": 1.0, "geometry": {"coordinates": c}}]}
        r = routing.parse(answer(zig))
        self.assertLessEqual(len(r["points"]), routing.MAX_POINTS)
        self.assertGreater(r["slack"], routing.SIMPLIFY_M)
        self.assertNotIn("slack", routing.parse(answer(zig[:100])), "an ordinary route: the answer as it was")
        asked, simplify = [], routing.simplify

        def spy(points, tol_m=routing.SIMPLIFY_M):
            asked.append((points, simplify(points, tol_m)))
            return asked[-1][1]
        longer = [[i * 0.0002, (i % 2) * 0.00009] for i in range(routing.MAX_POINTS * 2)]   # (several coarser tries)
        with mock.patch.object(routing, "simplify", spy):
            routing.parse(answer(longer))
        self.assertGreater(len(asked), 2)
        for points, _ in asked[1:]:
            self.assertEqual(points, asked[0][1], "each coarser line from the first: the tolerances do not add up")

    def test_resample_even_steps(self):
        line = [(39.0, -76.0), (39.0, -75.9)]              # ~8.6 km east, one straight segment
        r = routing.resample(line, max_points=20)
        self.assertEqual(r[0][2], 0.0)
        self.assertAlmostEqual(r[-1][0], line[-1][0], places=6)
        self.assertAlmostEqual(r[-1][1], line[-1][1], places=6)
        for a, b in zip(r, r[1:]):
            self.assertGreater(b[2], a[2])

    def test_thinning_keeps_point_objects_and_repeated_endpoints(self):
        points = [[0., 179.], [0., 179.], [0., -180.], [0., -179.]]
        first, last = routing.simplify(points)
        self.assertIs(first, points[0])
        self.assertIs(last, points[-1])
        samples = routing.resample(points, max_points=5)
        self.assertEqual([abs(lon) for _, lon, _ in samples], [179., 179.5, 180., 179.5, 179.])

    def test_resample_short_line_one_point(self):
        self.assertEqual(routing.resample([(39.0, -76.0)]), [(39.0, -76.0, 0.0)])
        self.assertEqual(routing.resample([]), [])

    def test_resample_crosses_dateline_near_the_route_in_both_directions(self):
        line = [(-16.5, 179.9), (-16.5, -179.9)]
        expected = 111320.0 * 0.2 * np.cos(np.deg2rad(16.5))
        for points in (line, line[::-1]):
            with self.subTest(points=points):
                got = routing.resample(points, max_points=5)
                self.assertAlmostEqual(got[-1][2], expected, places=5)
                self.assertEqual(got[0][:2], points[0])
                self.assertAlmostEqual(got[-1][1], points[-1][1], places=6)
                self.assertTrue(all(179.89 <= abs(lo) <= 180.0 for _, lo, _ in got))
                self.assertTrue(all(a[2] < b[2] for a, b in zip(got, got[1:])))

    def test_simplify_keeps_a_dateline_bend_and_drops_straight_vertices(self):
        # The middle of the straight eastbound run is not a corner at the longitude wrap.
        line = [(0.0, 179.9), (0.0, 180.0), (0.0, -179.9), (0.1, -179.9)]
        for points in (line, line[::-1]):
            with self.subTest(points=points):
                self.assertEqual(routing.simplify(points), [points[0], line[2], points[-1]])

    def test_resample_crosses_dateline_more_than_once(self):
        line = [(0.0, 179.9), (0.0, -179.9), (0.0, 179.9)]
        got = routing.resample(line, max_points=9)
        self.assertAlmostEqual(got[-1][2], 111320.0 * 0.4, places=5)
        self.assertTrue(all(abs(lo) >= 179.89 for _, lo, _ in got))

    def test_url_through_waypoints(self):
        # GitHub #935: the waypoints as OSRM's intermediate coordinates, in order; a bearing only for the start
        u = routing.url(39.28, -76.59, 38.9, -77.03, 370, via=[(39.1, -76.8), (39.0, -76.9)])
        self.assertIn("/driving/-76.590000,39.280000;-76.800000,39.100000;-76.900000,39.000000;-77.030000,38.900000?",
                      u)
        self.assertTrue(u.endswith("&bearings=10,60;;;"))
        too_many = [(39.0, -76.0)] * (routing.MAX_VIA + 5)
        self.assertEqual(routing.url(39.28, -76.59, 38.9, -77.03, via=too_many).count(";"), routing.MAX_VIA + 1)

    def test_via_points_keeps_the_valid_ones(self):
        self.assertEqual(routing.via_points([[1, 2], ["x", 3], [91, 0], [3.5, -4]]), [(1.0, 2.0), (3.5, -4.0)])
        self.assertEqual(routing.via_points(None), [])
        self.assertEqual(len(routing.via_points([[1, 1]] * 50)), routing.MAX_VIA)

    def test_parse_legs(self):
        data = {"code": "Ok", "routes": [{"distance": 3000, "duration": 200,
                                          "geometry": {"coordinates": [[-76.0, 39.0], [-76.01, 39.01], [-76.02, 39.0]]},
                                          "legs": [{"distance": 1000, "duration": 70}, {"distance": 2000, "duration": 130}]}]}
        self.assertEqual(routing.parse(data)["legs"], [[1000.0, 70.0], [2000.0, 130.0]])
        data["routes"][0]["legs"] = [{"distance": 3000, "duration": 200}]
        self.assertNotIn("legs", routing.parse(data))

    def test_url(self):
        u = routing.url(39.28, -76.59, 38.9, -77.03)
        self.assertIn("-76.590000,39.280000;-77.030000,38.900000", u)
        self.assertTrue(u.startswith("https://routing.openstreetmap.de/"))
        self.assertNotIn("bearings", u)
        self.assertIn("steps=true", u)
        self.assertTrue(routing.url(39.28, -76.59, 38.9, -77.03, 370).endswith("&bearings=10,60;"))

    def test_steps_keep_maneuvers_lanes_and_offsets_through_waypoints(self):
        def step(kind, distance, lon, **maneuver):
            return {"name": "Laugavegur", "distance": distance, "duration": distance / 10,
                    "maneuver": {"type": kind, "location": [lon, 64.1], **maneuver}}
        depart = step("depart", 900, -21.9, bearing_after=90)
        turn = step("roundabout", 100, -21.89, modifier="right", exit=3, bearing_before=90, bearing_after=180)
        turn.update(ref="1", driving_side="right", exits="12A;12B", mode="ferry", intersections=[
            {"lanes": [{"indications": ["straight", "right"], "valid": True},
                       {"indications": ["left"], "valid": False}]},
            {"lanes": [{"indications": ["left"], "valid": True}]}])
        data = {"code": "Ok", "routes": [{"distance": 1500, "duration": 150,
            "geometry": {"coordinates": [[-21.9, 64.1], [-21.88, 64.1]]}, "legs": [
                {"distance": 1000, "duration": 100, "steps": [depart, turn, step("arrive", 0, -21.885)]},
                {"distance": 500, "duration": 50, "steps": [step("depart", 500, -21.885),
                                                             step("arrive", 0, -21.88)]}]}]}
        original = copy.deepcopy(data)
        got = routing.parse(data)
        self.assertEqual(data, original, "parsing does not mutate the provider's response")
        self.assertEqual([s["type"] for s in got["steps"]], ["depart", "roundabout", "arrive", "depart", "arrive"])
        self.assertEqual([s["leg"] for s in got["steps"]], [1, 1, 1, 2, 2])
        self.assertEqual([s["offset"] for s in got["steps"]], [0, 900, 1000, 1000, 1500])
        s = got["steps"][1]
        self.assertEqual((s["name"], s["ref"], s["modifier"], s["exit"]), ("Laugavegur", "1", "right", 3))
        self.assertEqual((s["exits"], s["mode"]), ("12A;12B", "ferry"), "the exit's number; a ferry is said")
        self.assertNotIn("mode", got["steps"][0], "(driving is not)")
        self.assertEqual((s["distance"], s["duration"], s["bearingBefore"], s["bearingAfter"]), (100, 10, 90, 180))
        self.assertEqual(s["location"], {"lat": 64.1, "lon": -21.89})
        self.assertEqual(s["lanes"], turn["intersections"][0]["lanes"], "only the maneuver's lanes")
        self.assertEqual(got["legs"], [[1000.0, 100.0], [500.0, 50.0]])

    def test_missing_or_bad_steps_do_not_lose_a_route(self):
        data = {"code": "Ok", "routes": [{"distance": 1000, "duration": 60,
            "geometry": {"coordinates": [[7, 45], [7.01, 45]]}, "legs": [{"distance": 1000}]}]}
        self.assertNotIn("steps", routing.parse(data), "older/step-less responses stay usable")
        data["routes"][0]["legs"][0]["steps"] = [None, {},
            {"distance": 10, "maneuver": {"type": "turn", "location": [7]}},
            {"distance": 20, "maneuver": {"type": "turn", "location": [7, float('nan')]}},
            {"distance": 30, "duration": 2, "maneuver": {"type": "future maneuver", "location": [7, 45]}}]
        got = routing.parse(data)
        self.assertEqual(len(got["steps"]), 1)
        self.assertEqual(got["steps"][0]["type"], "future maneuver")
        self.assertEqual(got["steps"][0]["offset"], 30)
        self.assertEqual(len(got["points"]), 2)


class RouteInstructionTest(unittest.TestCase):
    def test_skipped_steps_still_count_and_leg_totals_override(self):
        turn = {"type": "turn", "exit": True, "location": ["-70", "42"], "bearing_after": 360}
        valid = {"maneuver": turn, "distance": 4, "intersections": [{}, {"lanes": []}]}
        steps = routing._steps([None, {"steps": [{"distance": 1.25}, valid], "distance": 6.75},
                                {"steps": [valid]}])
        self.assertEqual([(s["leg"], s["offset"]) for s in steps], [(2, 1.2), (3, 6.8)])
        self.assertEqual(steps[0]["location"], {"lat": 42.0, "lon": -70.0})
        for key in ("exit", "lanes", "bearingAfter"):
            self.assertNotIn(key, steps[0])

    def test_valhalla_skipped_index_and_exit(self):
        steps = routing.valhalla_steps([{"begin_shape_index": True, "length": 0.002},
                                       {"begin_shape_index": 0, "type": 26, "roundabout_exit_count": 3}],
                                      [(12.0, 34.0)])
        self.assertEqual([(s["type"], s["offset"], s["exit"]) for s in steps], [("roundabout", 2.0, 3)])


if __name__ == "__main__":
    unittest.main()


class RouteProfileSmoothTest(unittest.TestCase):
    def test_spikes_of_a_sample_or_two_go_the_climb_stays(self):
        # (the ground under a bridge, an embankment's bump: the map's chart drew them as peaks, the user 2026-10-27)
        import earthd
        climb = np.linspace(10.0, 40.0, 40)
        z = climb.copy()
        z[10] += 15.0           # a bump one sample long
        z[25:27] -= 12.0        # a valley under a bridge, two samples
        got = earthd.route_profile_smooth(z)
        self.assertLess(float(np.abs(got - climb)[2:-2].max()), 2.0)     # (of 12-15 m spikes)
        self.assertEqual(len(got), len(z))
        self.assertTrue(np.allclose(earthd.route_profile_smooth([5.0, 6.0]), [5.0, 6.0]))
