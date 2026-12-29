"""earthd.Connection.route asks again after the routing host's 429 while the destination is still the latest one
(GitHub #1027: a destination changed twice in 2 s got no route until it was set again), and a failed re-plan of the
saved route keeps its points (a rate-limited off-route re-plan wiped them while the map kept drawing the route, so
"Pre-cache route" said "no route: plan one with the GPS first")."""
import asyncio
import concurrent.futures
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import earthd  # noqa: E402
import netfetch  # noqa: E402


def connection():
    sent = []
    c = types.SimpleNamespace(route_dl_version=0, route_points=[], route_dest=None, route_points_ver=0, s=types.SimpleNamespace(
        ui_pool=concurrent.futures.ThreadPoolExecutor(1), net=None, dem=None), sent=sent, downloads=[])
    c.send = sent.append
    c.route_download = lambda version, points, mode: c.downloads.append(points)
    return c, sent


class RouteRetryTest(unittest.TestCase):
    def setUp(self):
        self.plan, self.wait = earthd.routingmod.plan, earthd.ROUTE_429_WAIT_S
        earthd.ROUTE_429_WAIT_S = 0.01

    def tearDown(self):
        earthd.routingmod.plan, earthd.ROUTE_429_WAIT_S = self.plan, self.wait

    def answers(self, *got):
        calls = []

        def plan(*a):
            calls.append(a)
            r = got[min(len(calls), len(got)) - 1]
            if isinstance(r, Exception):
                raise r
            return r
        earthd.routingmod.plan = plan
        return calls

    MSG = {"id": 2, "lat0": 63.77, "lon0": -18.09, "lat1": 64.05, "lon1": -16.18}

    def test_a_429_is_asked_again(self):
        calls = self.answers(netfetch.RateLimited("HTTP 429"), {"points": [[63.77, -18.09], [64.05, -16.18]],
                                                                  "dist": 130100.0, "dur": 5000.0})
        c, sent = connection()
        asyncio.run(earthd.Connection.route(c, dict(self.MSG)))
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(sent), 1)
        self.assertEqual(len(sent[0]["points"]), 2)
        self.assertNotIn("error", sent[0])

    def test_other_errors_are_not(self):
        calls = self.answers(netfetch.FetchFailed("HTTP 500"))
        c, sent = connection()
        asyncio.run(earthd.Connection.route(c, dict(self.MSG)))
        self.assertEqual(len(calls), 1)
        self.assertIn("error", sent[0])

    def test_maneuvers_reach_the_client_unchanged(self):
        steps = [{"type": "roundabout", "exit": 3, "name": "Main Road", "leg": 1, "offset": 400,
                  "location": {"lat": 64.05, "lon": -16.18}}]
        self.answers({"points": [[63.77, -18.09], [64.05, -16.18]], "dist": 130100, "dur": 5000, "steps": steps})
        c, sent = connection()
        asyncio.run(earthd.Connection.route(c, dict(self.MSG)))
        self.assertEqual(sent[0]["steps"], steps)

    def test_it_gives_up_after_its_tries(self):
        calls = self.answers(netfetch.RateLimited("HTTP 429"))
        c, sent = connection()
        asyncio.run(earthd.Connection.route(c, dict(self.MSG)))
        self.assertEqual(len(calls), earthd.ROUTE_429_TRIES)
        self.assertEqual(sent[0]["points"], [])
        self.assertIn("RateLimited", sent[0]["error"])

    PLANNED = {"points": [[63.77, -18.09], [63.9, -17.1], [64.05, -16.18]], "dist": 130100.0, "dur": 5000.0}

    def test_a_failed_replan_of_the_same_route_keeps_its_points(self):
        self.answers(self.PLANNED, netfetch.RateLimited("HTTP 429"))
        c, sent = connection()
        asyncio.run(earthd.Connection.route(c, dict(self.MSG)))
        ver = c.route_points_ver
        again = dict(self.MSG, id=3, lat0=63.81, lon0=-17.95, lat1=self.MSG["lat1"] + 1e-7)  # off route, re-planned
        asyncio.run(earthd.Connection.route(c, again))
        self.assertIn("error", sent[1])
        self.assertEqual(c.route_points, self.PLANNED["points"], "the route the map still draws")
        self.assertEqual(c.route_points_ver, ver, "the same points: pre-cache's estimate of them still confirms")
        lats, lons = earthd.Connection._area_route(c, {"route": "current"})
        self.assertEqual(len(lats), 3, "pre-cache still sees it")
        self.assertEqual(c.downloads[1], self.PLANNED["points"], "its corridor prefetch goes on")

    def test_a_failed_plan_of_a_new_destination_drops_the_route(self):
        self.answers(self.PLANNED, netfetch.FetchFailed("HTTP 500"))
        c, sent = connection()
        asyncio.run(earthd.Connection.route(c, dict(self.MSG)))
        asyncio.run(earthd.Connection.route(c, dict(self.MSG, id=3, lat1=63.3, lon1=-19.0)))
        self.assertIn("error", sent[1])
        self.assertEqual(c.route_points, [], "the mod draws no route to the new destination")
        self.assertEqual(c.route_dest, None)
        self.assertEqual(c.downloads[1], [])

    def test_a_used_up_daily_budget_names_its_reset_and_asks_nobody(self):
        """#1480: the refusal (netfetch's own, before the network) carries the end of the day that refused, also when
        it is read past midnight; not asked again; a new destination drops the saved route and its prefetch."""
        day = 20000 * 86400
        clock = [day + 86000.0]
        calls = []

        class Transport:
            def request(self, url, headers, timeout):
                calls.append(url)
                return 200, {}, b"{}"
        host = netfetch.host_of(earthd.routingmod.url(63.77, -18.09, 64.05, -16.18))
        pol = netfetch.with_policy(netfetch.POLICIES, host, daily_hard=0)
        self.answers(self.PLANNED)
        c, sent = connection()
        asyncio.run(earthd.Connection.route(c, dict(self.MSG)))
        c.s.net = netfetch.Fetcher(transport=Transport(), policies=pol, wall=lambda: clock[0])
        tries = []

        def plan(*a):
            tries.append(a)
            try:
                return self.plan(*a)
            finally:
                clock[0] = day + 86400 + 5.0        # (midnight passes before the handler reads the refusal)
        earthd.routingmod.plan = plan
        asyncio.run(earthd.Connection.route(c, dict(self.MSG, id=3, lat1=63.3, lon1=-19.0, bearing=90)))
        self.assertEqual((len(tries), calls), (1, []))
        self.assertEqual(sent[1]["retryAt"], day + 86400)
        self.assertEqual((c.route_points, c.downloads[1]), ([], []))

    def test_an_oversized_osrm_answer_fails_the_route_without_a_retry(self):
        """C1a (Codex r323 P1-1): routing's real plan on a real Fetcher: an answer past routing.OSRM_MAX_BYTES is a
        route_result with an error (TooLarge is not a 429: not asked again), the saved route of a re-plan kept."""
        self.answers(self.PLANNED)
        c, sent = connection()
        asyncio.run(earthd.Connection.route(c, dict(self.MSG)))
        earthd.routingmod.plan = self.plan              # (the real one from here)
        big = (b'{"code": "Ok", "routes": [{"distance": 9000.0, "duration": 600.0, "geometry": {"coordinates": '
               b'[[-17.95, 63.81], [-16.18, 64.05]]}}], "pad": "' + b"x" * earthd.routingmod.OSRM_MAX_BYTES + b'"}')  # (valid)
        calls = []

        class Transport:
            def request(self, url, headers, timeout):
                calls.append(url)
                return 200, {}, big
        c.s.net = netfetch.Fetcher(transport=Transport())
        again = dict(self.MSG, id=3, lat0=63.81, lon0=-17.95, bearing=90)       # (off route, re-planned)
        asyncio.run(earthd.Connection.route(c, again))
        self.assertEqual(len(calls), 1)
        self.assertEqual(sent[1]["points"], [])
        self.assertIn("TooLarge", sent[1]["error"])
        self.assertEqual(c.route_points, self.PLANNED["points"], "the route the map still draws")

    def test_a_newer_destination_answers_instead(self):
        c, sent = connection()

        def plan(*a):
            c.route_dl_version += 1             # (another route() came while this one waited)
            raise netfetch.RateLimited("HTTP 429")
        earthd.routingmod.plan = plan
        asyncio.run(earthd.Connection.route(c, dict(self.MSG)))
        self.assertEqual(sent, [])

    def test_a_late_answer_does_not_replace_a_newer_route(self):
        c, sent = connection()

        def plan(*a):
            c.route_dl_version += 1             # (the next leg's route() came while this one was planned)
            return self.PLANNED
        earthd.routingmod.plan = plan
        asyncio.run(earthd.Connection.route(c, dict(self.MSG)))
        self.assertEqual(len(sent), 1, "the mod still gets its answer (it drops it by id)")
        self.assertEqual((c.route_points, c.downloads), ([], []), "no route_points or download from a late answer")

    def test_pre_cache_confirms_the_route_it_estimated(self):
        self.answers(self.PLANNED)
        c, sent = connection()
        asyncio.run(earthd.Connection.route(c, dict(self.MSG)))
        ver = c.route_points_ver
        c.s.areas = types.SimpleNamespace(add_route=lambda *a: (True, {"id": "r1"}))
        c.s.areas_message = lambda res: {"type": "areas", "result": res}
        c._area_route = lambda msg: earthd.Connection._area_route(c, msg)
        asyncio.run(earthd.Connection.route(c, dict(self.MSG, id=3, lat1=63.3, lon1=-19.0)))   # (the next stop's leg)
        asyncio.run(earthd.Connection.area_add(c, {"id": 9, "route": "current", "half": 500, "routeVer": ver}))
        self.assertEqual(sent[-1]["result"]["stale"], True, "estimated on the old leg: refused, estimate again")
        asyncio.run(earthd.Connection.area_add(c, {"id": 10, "route": "current", "half": 500,
                                                    "routeVer": c.route_points_ver}))
        self.assertEqual(sent[-1]["result"]["ok"], True, "the current route's estimate: saved")

    def test_a_confirmation_from_before_a_reconnect_is_refused(self):
        self.answers(self.PLANNED)

        def ready(c):
            c.s.areas = types.SimpleNamespace(add_route=lambda *a: (True, {"id": "r1"}),
                                              plan_route=lambda *a: {"ok": True, "km2": 1.0})
            c.s.areas_message = lambda res: {"type": "areas", "result": res}
            c._area_route = lambda msg: earthd.Connection._area_route(c, msg)
            return c
        a, sent_a = connection()
        ready(a)
        asyncio.run(earthd.Connection.route(a, dict(self.MSG)))                 # (the first route on the connection)
        asyncio.run(earthd.Connection.area_plan(a, {"id": 4, "route": "current", "half": 500}))
        token = sent_a[-1]["routeVer"]
        b, sent_b = connection()                                               # (the mod reconnected)
        ready(b)
        asyncio.run(earthd.Connection.route(b, dict(self.MSG, id=1, lat1=63.3, lon1=-19.0)))   # (its first route)
        asyncio.run(earthd.Connection.area_plan(b, {"id": 5, "route": "current", "half": 500}))
        self.assertNotEqual(sent_b[-1]["routeVer"], token, "each connection's first route: another version")
        asyncio.run(earthd.Connection.area_add(b, {"id": 9, "route": "current", "half": 500, "routeVer": token}))
        self.assertEqual(sent_b[-1]["result"]["stale"], True, "the old connection's estimate: refused")
        asyncio.run(earthd.Connection.area_add(b, {"id": 10, "route": "current", "half": 500,
                                                    "routeVer": sent_b[-2]["routeVer"]}))
        self.assertEqual(sent_b[-1]["result"]["ok"], True, "the new connection's estimate: saved")


if __name__ == "__main__":
    unittest.main()
