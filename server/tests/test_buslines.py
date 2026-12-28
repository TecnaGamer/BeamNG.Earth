"""buslines: OpenStreetMap's bus routes as lines with their stops in order (the user, 2026-11-17: "yes start the bus
lines")."""
import os
import json
import sys
import tempfile
import time
from pathlib import Path
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import buslines  # noqa: E402
import cache  # noqa: E402
import netfetch  # noqa: E402


def node(i, lat, lon, **tags):
    return {"type": "node", "id": i, "lat": lat, "lon": lon, "tags": tags}


def rel(i, members, **tags):
    tags = dict({"type": "route", "route": "bus"}, **tags)
    return {"type": "relation", "id": i, "tags": tags,
            "members": [{"type": t, "ref": r, "role": role} for t, r, role in members]}


class StopsTest(unittest.TestCase):
    def setUp(self):
        self.nodes = {1: node(1, 57.700, 11.970, name="Vasaplatsen", public_transport="stop_position"),
                      2: node(2, 57.7001, 11.9702, name="Vasaplatsen", public_transport="platform"),
                      3: node(3, 57.702, 11.970, name="Kapellplatsen"),
                      4: node(4, 57.704, 11.970, name="Chalmers", public_transport="platform"),
                      5: node(5, 57.706, 11.970, name="Wavrinskys Plats")}
        self.ways = {9: {"type": "way", "id": 9, "center": {"lat": 57.708, "lon": 11.971},
                         "tags": {"name": "Fyrktorget", "public_transport": "platform"}}}

    def test_a_stop_and_its_platform_are_one_stop_at_the_road(self):
        r = rel(10, [("node", 1, "stop"), ("node", 2, "platform"), ("way", 100, ""), ("node", 3, "stop_entry_only"),
                     ("node", 4, "platform"), ("node", 5, "stop"), ("way", 9, "platform_exit_only")])
        st = buslines.stops(r, self.nodes, self.ways)
        self.assertEqual([s["name"] for s in st], ["Vasaplatsen", "Kapellplatsen", "Chalmers", "Wavrinskys Plats",
                                                   "Fyrktorget"])
        self.assertTrue(st[0]["on_road"])
        self.assertEqual((st[0]["lat"], st[0]["lon"]), (57.700, 11.970))
        self.assertFalse(st[2]["on_road"])                          # a lone platform: the stop is there
        self.assertEqual(st[4]["lat"], 57.708)                      # a platform area: its centre

    def test_a_platform_mapped_before_its_stop_is_one_stop_at_the_road(self):
        # Barcelona's N1 (relation 7508561, 2026-11-19): platform, stop, platform, stop ... 13 m apart, each pair once
        nodes = {1: node(1, 41.3311389, 2.1155557, name="Mercabarna", highway="bus_stop", public_transport="platform"),
                 2: node(2, 41.33118, 2.115412, name="Mercabarna", public_transport="stop_position"),
                 3: node(3, 41.3339686, 2.1172479, name="Mercat del Peix", highway="bus_stop",
                         public_transport="platform"),
                 4: node(4, 41.3339986, 2.1171588, name="Mercat del Peix", public_transport="stop_position"),
                 5: node(5, 41.3343542, 2.1190148, name="Carrer 4", highway="bus_stop", public_transport="platform")}
        r = rel(10, [("node", 1, "platform"), ("node", 2, "stop"), ("node", 3, "platform"), ("node", 4, "stop"),
                     ("node", 5, "platform")])
        st = buslines.stops(r, nodes, {})
        self.assertEqual([s["name"] for s in st], ["Mercabarna", "Mercat del Peix", "Carrer 4"])
        self.assertEqual([s["on_road"] for s in st], [True, True, False])
        self.assertEqual((st[0]["lat"], st[0]["lon"]), (41.33118, 2.115412), "at the stop_position")

    def test_a_platform_far_before_a_stop_stays_its_own_stop(self):
        nodes = {1: node(1, 1, 2, name="Central", public_transport="platform"),
                 2: node(2, 1.01, 2, name="Central", public_transport="stop_position")}
        self.assertEqual(len(buslines.stops(rel(10, [("node", 1, "platform"), ("node", 2, "stop")]), nodes, {})), 2)

    def test_missing_members_and_repeats_are_skipped(self):
        r = rel(10, [("node", 1, "stop"), ("node", 77, "stop"), ("node", 1, "stop"), ("node", 3, "stop")])
        self.assertEqual([s["name"] for s in buslines.stops(r, self.nodes, self.ways)], ["Vasaplatsen", "Kapellplatsen"])

    def test_same_named_stops_at_different_places_are_kept(self):
        nodes = {i: node(i, 1 + i * .002, 2, name="Central") for i in (1, 2)}
        r = rel(10, [("node", 1, "stop"), ("node", 2, "stop"), ("node", 1, "stop")])
        self.assertEqual(len(buslines.stops(r, nodes, {})), 3, "a loop may revisit its first stop")

    def test_distant_platform_is_not_swallowed_by_matching_or_missing_names(self):
        for name in ("Central", "", "A"):
            with self.subTest(name=name):
                nodes = {1: node(1, 1, 2, name="Central"), 2: node(2, 1.01, 2, name=name)}
                st = buslines.stops(rel(10, [("node", 1, "stop"), ("node", 2, "platform")]), nodes, {})
                self.assertEqual(len(st), 2)

    def test_short_real_stop_names_are_not_platform_codes(self):
        nodes = {1: node(1, 1, 2, name="Go", public_transport="stop_position"),
                 2: node(2, 1.0001, 2, name="Long unrelated name", highway="bus_stop")}
        self.assertEqual(buslines.stops(rel(10, [("node", 1, "stop")]), nodes, {})[0]["name"], "Go")

    def test_blank_roles_accept_tagged_stops_but_not_road_nodes(self):
        nodes = {1: node(1, 1, 2, name="東京駅", highway="bus_stop"),
                 2: node(2, 1.01, 2, name="القاهرة", public_transport="platform"),
                 3: node(3, 1.02, 2, highway="traffic_signals")}
        r = rel(10, [("node", 1, ""), ("node", 3, ""), ("node", 2, "")])
        st = buslines.stops(r, nodes, {})
        self.assertEqual([s["name"] for s in st], ["東京駅", "القاهرة"])
        self.assertTrue(all(not s["on_road"] for s in st), "bus_stop signs do not imply road positions")

    def test_multipolygon_platform_center(self):
        platform = {"type": "relation", "id": 99, "tags": {"public_transport": "platform", "name": "Terminal"},
                    "center": {"lat": 57.71, "lon": 11.97}}
        st = buslines.stops(rel(10, [("relation", 99, "platform")]), {}, {}, {99: platform})
        self.assertEqual(st, [{"name": "Terminal", "lat": 57.71, "lon": 11.97, "on_road": False}])


class PlatformLetterTest(unittest.TestCase):
    """Västtrafik's platforms are named by their letter (name=A, ref=A beside "Fässbergsskolan"; line 25 near Mölndal,
    2026-11-17): they were stops of their own, A and A8 a few metres after the stop they belong to."""
    def test_a_lettered_platform_is_the_stop_before_it(self):
        nodes = {1: node(1, 57.6500, 12.0150, name="Fässbergsskolan", public_transport="stop_position", ref="A"),
                 2: node(2, 57.6600, 12.0150, name="Storgatan", public_transport="stop_position", ref="B"),
                 3: node(3, 57.6700, 12.0150, name="Mölndals Innerstad", public_transport="stop_position", ref="A8")}
        ways = {8: {"type": "way", "id": 8, "center": {"lat": 57.65003, "lon": 12.01505},
                    "tags": {"name": "A", "public_transport": "platform", "ref": "A"}},
                9: {"type": "way", "id": 9, "center": {"lat": 57.67004, "lon": 12.01506},
                    "tags": {"name": "A8", "public_transport": "platform", "ref": "A8"}}}
        r = rel(10, [("node", 1, "stop"), ("way", 8, "platform"), ("node", 2, "stop"), ("node", 3, "stop"),
                     ("way", 9, "platform")])
        st = buslines.stops(r, nodes, ways)
        self.assertEqual([s["name"] for s in st], ["Fässbergsskolan", "Storgatan", "Mölndals Innerstad"])
        self.assertTrue(all(s["on_road"] for s in st))

    def test_a_platform_beside_the_stop_joins_it_whatever_its_name(self):
        nodes = {1: node(1, 57.6500, 12.0150, name="Mölndals bro", public_transport="stop_position"),
                 2: node(2, 57.65020, 12.0151, name="Mölndals bro läge C", public_transport="platform")}
        st = buslines.stops(rel(10, [("node", 1, "stop"), ("node", 2, "platform")]), nodes, {})
        self.assertEqual([s["name"] for s in st], ["Mölndals bro"])

    def test_a_lone_lettered_platform_takes_the_name_of_the_stop_beside_it(self):
        nodes = {1: node(1, 57.6500, 12.0150, name="GoCo", highway="bus_stop"),
                 2: node(2, 57.65010, 12.0152, name="B", public_transport="platform", ref="B"),
                 3: node(3, 57.6600, 12.0150, name="Krokslätt", public_transport="platform")}
        st = buslines.stops(rel(10, [("node", 2, "platform"), ("node", 3, "platform")]), nodes, {})
        self.assertEqual([s["name"] for s in st], ["GoCo", "Krokslätt"])
        self.assertFalse(st[0]["on_road"])


class ParseTest(unittest.TestCase):
    def data(self):
        els = [node(1, 57.700, 11.970, name="A"), node(2, 57.705, 11.970, name="B"), node(3, 57.710, 11.970, name="C")]
        els += [rel(10, [("node", 1, "stop"), ("node", 2, "stop")], ref="158", colour="red", to="B"),
                rel(11, [("node", 2, "stop"), ("node", 3, "stop")], ref="16", colour="#0C81C5"),
                rel(12, [("node", 2, "stop"), ("node", 3, "stop")], ref="16", colour="#0C81C5"),    # mapped twice
                rel(13, [("node", 1, "stop")], ref="1"),                                            # one stop
                rel(14, [("node", 1, "stop"), ("node", 2, "stop")], ref="X1", colour="sparkly")]
        return {"elements": els}

    def test_lines(self):
        lines = buslines.parse(self.data(), 57.705, 11.970)
        self.assertEqual([l["ref"] for l in lines], ["16", "158", "X1"])
        l16 = lines[0]
        self.assertEqual((l16["colour"], l16["from"], l16["to"], l16["near_i"], l16["near_m"]),
                         ("#0c81c5", "B", "C", 0, 0.0))
        self.assertEqual(lines[1]["colour"], "#ff0000")
        self.assertEqual(lines[2]["colour"], buslines.DEFAULT_COLOUR)

    def test_a_dense_city_keeps_the_nearest_lines(self):
        # Four more than the limit at the player's own stop, numbered above 60 lines whose stop is about 550 m away.
        n = buslines.MAX_LINES
        els = [node(1, 51.5, -0.14, name="Here"), node(2, 51.505, -0.14, name="Far"), node(3, 51.52, -0.14, name="End")]
        far = [rel(i, [("node", 2, "stop"), ("node", 3, "stop")], ref=str(i)) for i in range(1, 61)]
        here = [rel(1000 + i, [("node", 1, "stop"), ("node", 3, "stop")], ref=ref)
                for i, ref in enumerate(["C1", "N44"] + [str(500 + k) for k in range(n - 5)])]
        few = buslines.parse({"elements": els + far + here}, 51.5, -0.14)
        self.assertEqual(len(few), n)
        self.assertEqual([l["ref"] for l in few],
                         ["1", "2", "3"] + [str(500 + k) for k in range(n - 5)] + ["C1", "N44"])
        # More at one stop than fit: the same ones whatever the answer's order.
        here += [rel(2000 + i, [("node", 1, "stop"), ("node", 3, "stop")], ref="C1", operator=str(i)) for i in range(9)]
        many = buslines.parse({"elements": els + far + here}, 51.5, -0.14)
        self.assertEqual(len(many), n)
        self.assertEqual({l["near_m"] for l in many}, {0.0})
        self.assertEqual(many, buslines.parse({"elements": (els + far + here)[::-1]}, 51.5, -0.14))

    def test_colours(self):
        self.assertEqual(buslines.colour("#abc"), "#aabbcc")
        self.assertEqual(buslines.colour("FFFF00"), "#ffff00")
        self.assertIsNone(buslines.colour(""))

    def test_the_request_is_bounded_and_snapped(self):
        a, b = buslines.overpass_url(57.7061, 11.9702), buslines.overpass_url(57.7062, 11.9703)
        self.assertEqual(a, b)
        q = urllib.parse.parse_qs(urllib.parse.urlparse(a).query)["data"][0]
        self.assertIn('["route"~"^(bus|trolleybus)$"]', q)
        self.assertNotIn("out geom", q)
        self.assertIn("[timeout:25]", q)
        self.assertIn("[maxsize:16777216]", q)
        self.assertIn("[highway=bus_stop]", q)
        self.assertIn("rel(bn.near)", q)
        self.assertIn("rel(bw.near)", q)
        self.assertNotRegex(q, r"rel\(-?\d")  # no scan of whole routes' road members in the bbox
        self.assertIn("rel(br.near)", q)
        self.assertEqual(q.count('["route"~"^(bus|trolleybus)$"]'), 3)
        self.assertIn('rel(br.r)[type=route_master]["route_master"~"^(bus|trolleybus)$"]', q)

    def test_world_coordinates_and_snapped_cell_edges(self):
        for lat, lon in ((0, 180), (0, -180), (89.999, 179.999), (-89.999, -179.999)):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(buslines.overpass_url(lat, lon)).query)["data"][0]
            self.assertIn("around:1094,", q)
        self.assertEqual(buslines.overpass_url(0, 180), buslines.overpass_url(0, -180))
        # At the east corner of the snapped cell, a stop 699 m east was outside the old 700 m bbox.
        player = .00249
        stop = player + 699 / 111_320
        self.assertLess(buslines._metres(0, 0, 0, stop), 1094)
        self.assertAlmostEqual(buslines._metres(0, 179.999, 0, -179.999), 222.64, places=2)
        for lat, lon in ((91, 0), (0, 181), (float("nan"), 0), (0, float("inf"))):
            with self.subTest(lat=lat, lon=lon), self.assertRaises(ValueError):
                buslines.overpass_url(lat, lon)

    def test_distinct_routes_with_same_names_or_different_operators_survive(self):
        data = self.data()
        data["elements"] += [node(4, 57.7101, 11.97, name="B"), node(5, 57.7201, 11.97, name="C"),
                             rel(20, [("node", 4, "stop"), ("node", 5, "stop")], ref="16"),
                             rel(21, [("node", 2, "stop"), ("node", 3, "stop")], ref="16", operator="Other")]
        self.assertEqual(len([l for l in buslines.parse(data, 57.710, 11.970) if l["ref"] == "16"]), 3)

    def test_no_stops_in_actual_radius_means_no_lines(self):
        self.assertEqual(buslines.parse(self.data(), 0, 0), [])

    def test_legacy_direction_and_numbered_stop_roles(self):
        els = [node(i, 41.88 + i * 0.001, -87.63, name=f"Stop {i}", highway="bus_stop") for i in range(1, 7)]
        route = rel(101, [("node", 3, "forward_stop_3"), ("node", 2, "forward:stop_2"),
                          ("node", 4, "forward_stop_1"), ("node", 6, "backward_stop_2"),
                          ("node", 2, "backward_stop_3"), ("node", 1, "backward_stop_1")],
                    ref="22", **{"from": "Uptown", "to": "Downtown"})
        lines = {l["id"]: l for l in buslines.parse({"elements": els + [route]}, 41.883, -87.63)}
        self.assertEqual(set(lines), {"101-forward", "101-backward"})
        fwd, back = lines["101-forward"], lines["101-backward"]
        self.assertEqual([s["name"] for s in fwd["stops"]], ["Stop 4", "Stop 2", "Stop 3"])
        self.assertEqual([s["name"] for s in back["stops"]], ["Stop 1", "Stop 6", "Stop 2"])
        self.assertEqual((fwd["from"], fwd["to"], back["from"], back["to"]),
                         ("Uptown", "Downtown", "Downtown", "Uptown"))
        self.assertTrue(all(not s["on_road"] for s in fwd["stops"]))

    def test_legacy_shared_stops_follow_the_named_termini_in_each_direction(self):
        els = [node(i, 41.88 + i * 0.001, -87.63, name=name, highway="bus_stop")
               for i, name in enumerate(("West", "Outbound", "Inbound", "East"), 1)]
        route = rel(101, [("node", 1, ""), ("node", 2, "forward"), ("node", 3, "backward_stop"), ("node", 4, "stop")],
                    **{"from": "West", "to": "East"})
        lines = {l["id"]: l for l in buslines.parse({"elements": els + [route]}, 41.883, -87.63)}
        self.assertEqual([s["name"] for s in lines["101-forward"]["stops"]], ["West", "Outbound", "East"])
        self.assertEqual([s["name"] for s in lines["101-backward"]["stops"]], ["East", "Inbound", "West"])

    def test_only_mapped_directions_are_returned(self):
        route = rel(101, [("node", 1, "stop_2"), ("node", 2, "backward_stop_1"), ("node", 3, "stop_3")])
        data = self.data()
        data["elements"] = data["elements"][:3] + [route]
        lines = buslines.parse(data, 57.705, 11.97)
        self.assertEqual([l["id"] for l in lines], ["101-backward"])
        self.assertEqual([s["name"] for s in lines[0]["stops"]], ["B", "A", "C"])

    def test_route_master_supplies_metadata_when_child_omits_it(self):
        data = self.data()
        route = rel(101, [("node", 1, "stop"), ("node", 2, "stop")], operator="Local operator")
        master = rel(201, [("relation", 101, ""), ("relation", 102, "")],
                     type="route_master", route_master="bus", ref="G", operator="Parent operator", colour="orange")
        data["elements"] = data["elements"][:3] + [route, master]
        line, = buslines.parse(data, 57.705, 11.97)
        self.assertEqual((line["id"], line["ref"], line["colour"], line["operator"]),
                         (101, "G", "#ffa500", "Local operator"))

    def test_trolleybus_and_bus_with_the_same_number_stay_separate(self):
        data = self.data()
        members = [("node", 1, "stop"), ("node", 2, "stop")]
        data["elements"] = data["elements"][:3] + [
            rel(101, members, ref="2"),
            rel(102, members, ref="2", route="trolleybus"),
            rel(103, members, ref="2", route="tram"),
        ]
        self.assertEqual([(l["id"], l["mode"]) for l in buslines.parse(data, 57.705, 11.97)],
                         [(101, "bus"), (102, "trolleybus")])

    def test_long_routes_are_found_near_stops_beyond_the_display_cap(self):
        num_stops = buslines.MAX_STOPS + 12
        nodes = [node(i, 0, i * 0.002, name=f"Stop {i}") for i in range(num_stops)]
        route = rel(101, [("node", i, "stop") for i in range(num_stops)], ref="100")
        line, = buslines.parse({"elements": nodes + [route]}, 0, nodes[-2]["lon"])
        self.assertEqual(len(line["stops"]), buslines.MAX_STOPS)
        self.assertEqual(line["stops"][line["near_i"]]["name"], nodes[-2]["tags"]["name"])
        self.assertEqual((line["from"], line["to"]), ("Stop 0", nodes[-1]["tags"]["name"]))

    def test_international_route_numbers_do_not_crash_sorting(self):
        refs = ["M²", "٢٥", "東京01", "16"]
        self.assertEqual(len(sorted(refs, key=buslines._ref_key)), 4)

    def test_names_are_clean_and_bounded(self):
        data = {"elements": [node(1, 57.7, 11.97, name="Stop\n\x00one"), node(2, 57.701, 11.97, name="x" * 500),
                             rel(1, [("node", 1, "stop"), ("node", 2, "stop")], ref="r" * 500, to="a\tb")]}
        line, = buslines.parse(data, 57.7, 11.97)
        self.assertEqual(line["stops"][0]["name"], "Stop one")
        self.assertEqual((len(line["stops"][1]["name"]), len(line["ref"]), line["to"]), (buslines.TEXT_MAX,) * 2 + ("a b",))


class LookupTest(unittest.TestCase):
    """buslines.near: exactly one Overpass request for a place not kept, none for a kept one, no second server."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    data = ParseTest.data

    def net(self, *answers):
        """A network that gives these answers in order: an exception raised, bytes as they are, anything else as JSON."""
        net = mock.Mock()
        net.get.side_effect = [a if isinstance(a, Exception) else mock.Mock(
            body=a if isinstance(a, bytes) else json.dumps(a).encode()) for a in answers]
        return net

    def files(self):
        return sorted(p.name for p in Path(self.dir).rglob("*") if p.is_file())

    def test_one_request_in_its_own_lane_then_the_disk(self):
        net = self.net(self.data())
        first = buslines.near(57.7, 11.97, net, self.dir)
        self.assertEqual(len(first), 3)
        self.assertEqual(net.get.call_args.kwargs, {"kind": "demand", "lane": "bus"})
        self.assertTrue(net.get.call_args.args[0].startswith(buslines.OVERPASS_URL + "?"))
        self.assertEqual(buslines.near(57.7001, 11.9701, self.net(), self.dir)[0]["ref"], "16")     # (the same cell)
        offline = self.net(netfetch.Offline("offline"))
        self.assertEqual(buslines.near(57.7, 11.97, offline, self.dir), first, "a kept place needs no network")
        self.assertEqual((net.get.call_count, offline.get.call_count), (1, 0))

    def test_an_empty_answer_is_kept_too(self):
        net = self.net({"elements": []})
        self.assertEqual(buslines.near(57.7, 11.97, net, self.dir), [])
        self.assertEqual(buslines.near(57.7, 11.97, net, self.dir), [])
        self.assertEqual(net.get.call_count, 1)

    def test_every_failure_is_one_request_with_its_reason_and_nothing_kept(self):
        url = buslines.overpass_url(57.7, 11.97)
        for reason, answer in (("offline", netfetch.Offline("offline")),
                               ("limited", netfetch.RateLimited("HTTP 429", status=429)),
                               ("limited", netfetch.BudgetExceeded("budget")),
                               ("busy", netfetch.HostUnavailable("circuit open")),
                               ("busy", netfetch.FetchFailed(f"{url}: connection timed out", url=url)),
                               ("busy", netfetch.FetchFailed("HTTP 504", status=504)),
                               ("busy", {"remark": "runtime error: Query timed out", **self.data()}),
                               ("failed", netfetch.FetchFailed("HTTP 400", status=400)),
                               ("failed", netfetch.PolicyDenied("denied")),
                               ("failed", b"[]"), ("failed", b"<html>"),
                               ("failed", {"elements": [{"type": "node"}]})):
            with self.subTest(reason=reason, answer=str(answer)[:40]):
                net = self.net(answer)
                with self.assertRaises(buslines.LookupFailed) as raised:
                    buslines.near(57.7, 11.97, net, self.dir)
                self.assertEqual(raised.exception.reason, reason)
                self.assertNotIn("?data=", str(raised.exception), "the reason, not the encoded query")
                self.assertEqual(net.get.call_count, 1, "no retry, no other server")
                self.assertEqual(self.files(), [])

    def test_a_failure_shows_an_earlier_lookup_nearby(self):
        """Overpass overloaded (2026-11-17) or the player offline: the lines of an earlier lookup with a stop near."""
        good = {"elements": [node(1, 57.7000, 11.970, name="Vasaplatsen"), node(2, 57.7040, 11.970, name="Kapellplatsen"),
                             node(3, 57.7300, 11.970, name="Far away"),
                             rel(10, [("node", 1, "stop"), ("node", 2, "stop")], ref="1", to="Kapellplatsen"),
                             rel(11, [("node", 3, "stop"), ("node", 2, "stop")], ref="2", to="Far")]}
        buslines.near(57.70, 11.97, self.net(good), self.dir)
        for error in (netfetch.FetchFailed("HTTP 504", status=504), netfetch.Offline("offline")):
            got = buslines.near(57.7012, 11.9745, self.net(error), self.dir)       # (another cell: not its key)
            self.assertEqual(sorted(l["ref"] for l in got), ["1", "2"])
            self.assertTrue(all(l["saved"] for l in got))
        with self.assertRaises(buslines.LookupFailed):
            buslines.near(57.80, 11.97, self.net(netfetch.Offline("offline")), self.dir)     # (none of its stops near)

    def test_expired_and_corrupt_files_are_asked_again(self):
        for content, expired in (("broken json", False), ('{"remark":"timeout","elements":[]}', False),
                                 (json.dumps(self.data()), True)):
            with self.subTest(content=content[:20], expired=expired):
                path = buslines._cache_path(self.dir, buslines.overpass_url(57.7, 11.97))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
                if expired:
                    old = time.time() - buslines.CACHE_TTL_S - 1
                    os.utime(path, (old, old))
                net = self.net(self.data())
                self.assertEqual(len(buslines.near(57.7, 11.97, net, self.dir)), 3)
                self.assertEqual(net.get.call_count, 1)

    def test_an_unwritable_cache_does_not_lose_the_lines(self):
        (Path(self.dir) / "buslines").write_text("a file where the folder should be")
        self.assertEqual(len(buslines.near(57.7, 11.97, self.net(self.data()), self.dir)), 3)

    def test_the_cache_folder_is_managed(self):
        """Counted, evicted and cleared with the rest; its files go after CACHE_TTL_S."""
        self.assertIn(buslines.CACHE_FOLDER, cache.MANAGED)
        self.assertEqual(cache.LIFETIMES[buslines.CACHE_FOLDER + "/"], buslines.CACHE_TTL_S)
        disk = mock.Mock()
        buslines.near(57.7, 11.97, self.net(self.data()), self.dir, disk)
        self.assertEqual(disk.wrote.call_count, 1)
        buslines.near(57.7, 11.97, self.net(), self.dir, disk)
        disk.used.assert_called_once_with(disk.wrote.call_args.args[0])


class PolicyTest(unittest.TestCase):
    def test_the_bus_lines_have_their_own_limits_and_the_map_search_keeps_its(self):
        search, bus = (netfetch.POLICIES["overpass-api.de" + lane] for lane in ("", "#" + buslines.LANE))
        self.assertEqual((search.timeout, search.connect_timeout, search.rate, search.daily_budget, search.daily_hard),
                         (4.0, None, 0.1, 50, 100))
        self.assertGreater(bus.timeout, 25, "longer than the query's own [timeout:25]")
        self.assertLess(bus.rate, search.rate)
        self.assertLess(bus.daily_hard, search.daily_hard)
        self.assertEqual((bus.max_attempts, bus.max_conc, bus.interactive_only, bus.allow_prefetch, bus.offline_ok),
                         (1, 1, True, False, False), "one request, only for the player, never ahead")
        self.assertIsNotNone(bus.max_bytes)
        self.assertNotIn("overpass.private.coffee", netfetch.POLICIES)

    def test_a_slow_bus_lookup_does_not_shut_the_map_search_out(self):
        tr = mock.Mock()
        tr.request.side_effect = TimeoutError("slow Overpass")
        with tempfile.TemporaryDirectory() as d:
            f = netfetch.Fetcher(transport=tr, stats_dir=d)
            url = buslines.overpass_url(57.7, 11.97)
            with self.assertRaises(netfetch.FetchFailed):
                f.get(url, lane=buslines.LANE)
            self.assertEqual(tr.request.call_args.args[2], (4.0, 30.0))
            with self.assertRaises(netfetch.HostUnavailable):
                f.get(url, lane=buslines.LANE)
            self.assertEqual(tr.request.call_count, 1)
            with self.assertRaises(netfetch.FetchFailed):       # (asked: its breaker is its own)
                f.get("https://overpass-api.de/api/interpreter?data=search")
            self.assertEqual(tr.request.call_args.args[2], 4.0)


class ProtocolTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_answer_and_the_reason(self):
        import earthd
        from concurrent.futures import ThreadPoolExecutor
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory, ThreadPoolExecutor(1) as pool:
            net = mock.Mock()
            net.get.return_value.body = json.dumps(ParseTest.data(None)).encode()
            sent = []
            connection = SimpleNamespace(s=SimpleNamespace(net=net, cache_dir=directory, search_pool=pool,
                                                           cache=cache.NONE), send=sent.append)
            await earthd.Connection.bus_lines(connection, {"id": 1, "lat": 57.7, "lon": 11.97})
            net.get.side_effect = netfetch.Offline("offline")
            await earthd.Connection.bus_lines(connection, {"id": 2, "lat": 57.7, "lon": 11.97})
            await earthd.Connection.bus_lines(connection, {"id": 3, "lat": 10.0, "lon": 10.0})
            self.assertEqual([(m["type"], m["id"], len(m["lines"]), m.get("reason")) for m in sent],
                             [("bus_lines_result", 1, 3, None), ("bus_lines_result", 2, 3, None),
                              ("bus_lines_result", 3, 0, "offline")])
            self.assertNotIn("error", sent[0])


if __name__ == "__main__":
    unittest.main()
