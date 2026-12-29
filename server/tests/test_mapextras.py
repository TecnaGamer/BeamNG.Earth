"""mapextras.py: the 2D map's places and the border of the city at its middle (GitHub #2236)."""
import asyncio
import json
import sys
import threading
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mapdata  # noqa: E402
import netfetch  # noqa: E402
import revisit  # noqa: E402
import mapextras  # noqa: E402
import maplabels  # noqa: E402


def square(lon, lat, half, n=1):
    """A closed square ring with n points a side."""
    t = np.linspace(-half, half, n + 1)[:-1]
    e = np.full(n, half)
    pts = np.concatenate([np.stack(p, 1) for p in ((t, -e), (e, t), (-t, e), (-e, -t))])
    return np.concatenate([pts, pts[:1]]) + [lon, lat]


class Areas:
    """A town_areas cell: rows (subtype, name, parts)."""

    def __init__(self, *rows):
        self.rows = rows
        self.ids = np.array([str(i) for i in range(len(rows))])
        self.attrs = {"subtype": np.array([r[0] for r in rows]), "name": np.array([r[1] for r in rows])}

    def __len__(self):
        return len(self.rows)

    def parts(self, i):
        return self.rows[i][2]


def places_cell(*rows):
    n = len(rows)
    return types.SimpleNamespace(ids=np.array([str(i) for i in range(n)]), attrs={
        "name": np.array([r[0] for r in rows]), "basic_category": np.array([r[1] for r in rows]),
        "confidence": np.array([r[2] for r in rows]), "cx": np.array([11.5] * n), "cy": np.array([48.1] * n),
        "brand_name": np.array([""] * n), "operating_status": np.array(["open"] * n)})


class Md:
    """mapdata's cell(): layers by name, or the error to raise."""

    def __init__(self, **layers):
        self.layers, self.asked = layers, []

    def has(self, key, layer):
        return False

    def cell(self, key, layers, kind):
        self.asked.append((layers, kind))
        got = self.layers[layers[0]]
        if isinstance(got, Exception):
            raise got
        return types.SimpleNamespace(layers={layers[0]: got})


class Names:
    def __init__(self, *towns, error=None):
        self.towns, self.error = towns, error

    def labels(self, lat, lon, radius_m, fetch=False):
        if self.error:
            raise self.error
        return [(t, lat, lon, "city", 1e6) for t in self.towns]


class BorderTest(unittest.TestCase):
    def test_a_city_that_is_a_county_goes_ahead_of_its_district(self):
        f = Areas(("locality", "Maxvorstadt", [[square(11.5, 48.1, 0.01)]]),
                  ("county", "München", [[square(11.5, 48.1, 0.1)]]),
                  ("county", "Landkreis München", [[square(11.5, 48.1, 0.3)]]))
        self.assertEqual(mapextras.pick_border(f, ["München", "Dachau"], 48.1, 11.5)[0], "München")

    def test_a_county_without_a_town_of_its_name_is_no_city(self):
        f = Areas(("county", "Baltimore County", [[square(-76.6, 39.4, 0.3)]]))
        self.assertIsNone(mapextras.pick_border(f, ["Baltimore", "Towson"], 39.4, -76.6))

    def test_the_locality_ahead_of_the_coarser_area_of_its_name_and_the_smallest_without_a_name(self):
        f = Areas(("localadmin", "Lyon", [[square(4.8, 45.7, 0.05)]]), ("locality", "Lyon", [[square(4.8, 45.7, 0.06)]]))
        self.assertEqual(len(mapextras.pick_border(f, ["LYON"], 45.7, 4.8)[1][0][0]), 5)
        self.assertAlmostEqual(mapextras.pick_border(f, ["LYON"], 45.7, 4.8)[1][0][0][:, 0].max(), 4.86)
        f = Areas(("locality", "Big", [[square(0, 50, 0.2)]]), ("locality", "Small", [[square(0, 50, 0.1)]]))
        self.assertEqual(mapextras.pick_border(f, [], 50, 0)[0], "Small")

    def test_outside_in_a_hole_and_without_areas(self):
        f = Areas(("locality", "Ring", [[square(0, 50, 0.2), square(0, 50, 0.1)]]))
        self.assertIsNone(mapextras.pick_border(f, [], 50, 0))
        self.assertEqual(mapextras.pick_border(f, [], 50.15, 0)[0], "Ring")
        self.assertIsNone(mapextras.pick_border(f, [], 51, 0))
        self.assertIsNone(mapextras.pick_border(None, [], 50, 0))

    def test_long_rings_are_thinned_and_stay_closed(self):
        ring = square(0, 50, 0.2, 5000)
        out = mapextras.rings_out([[ring]] + [[square(1, 50, 0.01)]] * 80)
        self.assertEqual(len(out), mapextras.RINGS_MAX)
        self.assertLessEqual(len(out[0]), 2 * mapextras.RING_POINTS_MAX)
        self.assertEqual(out[0][:2], out[0][-2:])
        json.dumps(out)
        out = mapextras.rings_out([[square(i, 50, 0.2, 5000)] for i in range(40)])      # (many long ones: all in all bounded)
        self.assertLessEqual(sum(len(r) for r in out), 2 * mapextras.POINTS_MAX)
        self.assertGreater(len(out), 1)


class QueryTest(unittest.TestCase):
    def test_places_without_the_stations_which_have_their_own_layer(self):
        md = Md(places=places_cell(("Cafe Uno", "cafe", 0.9), ("Shell", "gas_station", 0.99), ("Klinikum", "hospital", 0.95),
                                   ("Office", "accountant", 0.99), ("Maybe", "cafe", 0.3)))
        got = mapextras.query(md, Names(), "places", 48.1, 11.5, 16, 1.0)
        self.assertEqual(sorted(r[0] for r in got["rows"]), ["Cafe Uno", "Klinikum"])
        self.assertEqual({r[5] for r in got["rows"]}, {"food", "health"})
        self.assertFalse(got["partial"])
        self.assertTrue(all(a == (("places",), "background") for a in md.asked))
        json.dumps(got)

    def test_no_map_cells_are_read_for_a_view_too_far_out(self):
        md = Md(places=places_cell())
        self.assertEqual(mapextras.query(md, Names(), "places", 48.1, 11.5, 12, 25.0), {"rows": [], "partial": False})
        self.assertEqual(md.asked, [])

    def test_data_on_its_way_says_partial(self):
        late = mapdata.DEFERRED[0]("later")
        self.assertTrue(mapextras.query(Md(places=late), Names(), "places", 48.1, 11.5, 16, 1.0)["partial"])
        self.assertTrue(mapextras.query(Md(town_areas=late), Names(), "border", 48.1, 11.5, 12, 1.0)["partial"])
        areas = Areas(("locality", "Ort", [[square(11.5, 48.1, 0.1)]]))
        self.assertTrue(mapextras.query(Md(town_areas=areas), Names(error=late), "border", 48.1, 11.5, 12, 1)["partial"])

    def test_the_border_and_a_bad_ask(self):
        areas = Areas(("locality", "Ort", [[square(11.5, 48.1, 0.1)]]))
        got = mapextras.query(Md(town_areas=areas), Names("Ort"), "border", 48.1, 11.5, 12, 1.0)
        self.assertEqual((got["name"], len(got["rings"]), got["partial"]), ("Ort", 1, False))
        self.assertEqual(mapextras.query(Md(town_areas=None), Names(), "border", 0, 0, 12, 1.0)["rings"], [])
        for bad in (("nothing", 1, 1), ("places", float("nan"), 1), ("places", 91, 1)):
            with self.assertRaises(ValueError):
                mapextras.query(Md(), Names(), bad[0], bad[1], bad[2], 16, 1.0)


class FailureTest(unittest.TestCase):
    def test_one_failed_cell_does_not_take_the_others_away(self):
        class Flaky(Md):
            def cell(self, key, layers, kind):
                if len(self.asked) == 0:
                    self.asked.append(key)
                    raise netfetch.FetchFailed("timeout")
                return super().cell(key, layers, kind)
        got = mapextras.query(Flaky(places=places_cell(("Cafe Uno", "cafe", 0.9))), None, "places", 48.1, 11.5, 16, 1.8)
        many = len(maplabels.near_cells(48.1, 11.5, 1800.0)) > 1
        self.assertEqual((len(got["rows"]), got["partial"]), (1 if many else 0, True))

    def test_what_is_missing_here_is_no_gap_in_a_world_build(self):
        class Missing(Md):
            def cell(self, key, layers, kind):
                revisit.fault()
                raise mapdata.DEFERRED[0]("later")
        with revisit.scope() as build:
            t = threading.Thread(target=mapextras.query, args=(Missing(), None, "places", 48.1, 11.5, 16, 1.0))
            t.start()
            t.join()
        self.assertTrue(build.complete)

    def test_a_small_town_the_list_of_the_largest_leaves_out(self):
        class Dense(Names):
            def labels(self, lat, lon, radius_m, fetch=False):
                return [("Bigtown", lat, lon, "city", 1e6)] + ([("Smallville", lat, lon, "town", 9.0)]
                                                              if radius_m < 10000 else [])
        md = Md(town_areas=Areas(("county", "Bigtown", [[square(11.5, 48.1, 0.3)]]),
                                 ("locality", "Smallville", [[square(11.5, 48.1, 0.02)]])))
        got = mapextras.query(md, Dense(), "border", 48.1, 11.5, 12, 1)
        self.assertEqual((got["name"], got["kind"]), ("Smallville", "locality"))


class StreetsTest(unittest.TestCase):
    """The minimap's street names (minimapview.lua)."""

    @unittest.skipUnless(maplabels.fast._ef is not None, "earthfast")
    def test_the_streets_of_the_road_cells(self):
        roads = types.SimpleNamespace(
            ids=np.array(["a", "b"]), part_off=np.array([0, 1, 2]), ring_off=np.array([0, 1, 2]),
            coord_off=np.array([0, 2, 4]),
            lonlat=np.array([[-76.60, 39.29], [-76.59, 39.29], [-76.60, 39.291], [-76.59, 39.291]]),
            attrs={"name": np.array(["East Fayette Street", ""]), "class": np.array(["secondary", "residential"])})
        got = mapextras.query(Md(roads=roads), None, "streets", 39.29, -76.595, 16, 0.9)
        self.assertFalse(got["partial"])
        self.assertTrue(got["rows"])
        for name, lat, lon, rank, bearing in got["rows"]:
            self.assertEqual((name, round(lat, 3), rank), ("E FAYETTE ST", 39.29, 53))
            self.assertTrue(-76.61 < lon < -76.58)
            self.assertAlmostEqual(bearing % 180, 90, delta=0.5)
        self.assertTrue(mapextras.query(Md(roads=mapdata.DEFERRED[0]("later")), None, "streets", 39.29, -76.595, 16, 0.9)["partial"])


class MessageTest(unittest.TestCase):
    def ask(self, md, *msgs, asked=None, answered=None):
        """The answers to msgs, asked on one connection a moment apart; asked() after the last ask, answered() after
        the last answer."""
        import earthd
        from test_protocol_agreement import SERVER_TO_MOD
        sent = []
        pools = {k: ThreadPoolExecutor(1) for k in mapextras.LAYERS}
        me = types.SimpleNamespace(s=types.SimpleNamespace(extras_pools=pools, mapdata=md,
                                                           place_names=lambda: Names("Ort")), send=sent.append)

        async def run():
            asks = []
            for m in msgs:
                asks.append(asyncio.create_task(earthd.Connection.map_extras(me, m)))
                await asyncio.sleep(0.05)
            if asked:
                asked()
            await asyncio.gather(*asks)
            if answered:
                answered()
        try:
            asyncio.run(run())
        finally:
            for p in pools.values():
                p.shutdown()
        for m in sent:
            self.assertLessEqual(set(m) - {"type"}, set(SERVER_TO_MOD["map_extras_result"]))
            json.dumps(m, allow_nan=False)
        return sent

    def answer(self, msg, md):
        got, = self.ask(md, msg)
        return got

    def test_a_long_download_is_answered_partial_and_a_newer_ask_ends_the_older(self):
        go, loads = threading.Event(), []

        class Slow(Md):
            def cell(self, key, layers, kind):
                loads.append(key)
                go.wait(10)
                return super().cell(key, layers, kind)
        md = Slow(places=places_cell(("Cafe Uno", "cafe", 0.9)))
        ask = {"type": "map_extras", "what": "places", "lat": 48.1, "lon": 11.5, "zoom": 16, "r_km": 1.8}
        with mock.patch.object(mapextras, "ANSWER_S", 0.2):
            got = self.ask(md, {**ask, "id": 1}, answered=go.set)
        self.assertEqual([(m["id"], m["partial"]) for m in got], [(1, True)])
        # the cells that are here already are shown meanwhile
        go.clear()
        near = maplabels.near_cells(48.1, 11.5, 1800.0)
        self.assertGreater(len(near), 1)

        class Partly(Slow):
            def has(self, key, layer):
                return key == near[-1]

            def cell(self, key, layers, kind):
                return Md.cell(self, key, layers, kind) if self.has(key, "") else super().cell(key, layers, kind)
        with mock.patch.object(mapextras, "ANSWER_S", 0.5):
            got, = self.ask(Partly(places=md.layers["places"]), {**ask, "id": 1}, answered=go.set)
        self.assertEqual((len(got["rows"]), got["partial"]), (1, True))
        go.clear()
        del loads[:]
        got = self.ask(md, {**ask, "id": 2}, {**ask, "id": 3}, {**ask, "id": 4}, asked=go.set)
        self.assertEqual([(m["id"], len(m["rows"])) for m in got], [(4, 1)])       # (2 and 3: nobody waits for them)
        self.assertEqual(len(loads), 1 + len(near))

    def test_every_ask_gets_one_answer(self):
        md = Md(places=places_cell(("Cafe Uno", "cafe", 0.9)),
                town_areas=Areas(("locality", "Ort", [[square(11.5, 48.1, 0.1)]])))
        ask = {"type": "map_extras", "id": 7, "lat": 48.1, "lon": 11.5, "zoom": 16, "r_km": 1.0}
        got = self.answer({**ask, "what": "places"}, md)
        self.assertEqual((got["id"], got["rows"][0][0], got["partial"]), (7, "Cafe Uno", False))
        self.assertEqual(self.answer({**ask, "what": "border"}, md)["name"], "Ort")
        self.assertEqual(self.answer({**ask, "what": "streets"}, None)["rows"], [])
        for bad in ({**ask, "what": ["border"]}, {**ask, "what": "places", "lat": "x"}, {"id": 7, "what": "places"}):
            got = self.answer(bad, md)
            self.assertTrue(got["error"])
            self.assertFalse(got["partial"])


if __name__ == "__main__":
    unittest.main()
