"""NVDB type 99 routing, coverage and fallback with synthetic survey records."""
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast
import nvdb_markings
import revisit


def record(identity, side="M", lat=60.4, end=7.2004):
    name = "Varsellinje (1002–V)" if side == "M" else "Kantlinje, heltrukket (1012.1)"
    return {
        "id": identity,
        "geometri": {"srid": 4326, "wkt": f"LINESTRING ({lat} 7.2,{lat} {end})"},
        "lokasjon": {"stedfestinger": [{"sideposisjon": side}]},
        "egenskaper": [
            {"navn": "Type", "verdi": name},
            {"navn": "Farge", "verdi": "Gul" if side == "M" else "Hvit"},
            {"navn": "Bredde, enkeltlinje", "verdi": 0.12},
        ],
    }


def page(*rows, cursor=None):
    metadata = {"neste": {"start": cursor}} if cursor else {}
    return json.dumps({"metadata": metadata, "objekter": rows}).encode()


class RoutingTest(unittest.TestCase):
    def test_opt_in_changes_cache_parts_only_in_norway(self):
        with mock.patch.object(nvdb_markings, "ON", False):
            self.assertEqual(nvdb_markings.cache_parts("NO"), ())
        with mock.patch.object(nvdb_markings, "ON", True):
            self.assertTrue(nvdb_markings.cache_parts("NO"))
            self.assertEqual(nvdb_markings.cache_parts("SE"), ())
            self.assertEqual(nvdb_markings.cache_parts(None), ())
        self.assertFalse(revisit.keyed_env("BNE_NVDB_MARKINGS"))

    def test_no_match_preserves_the_original_paint_descriptions(self):
        original = [(dict(kind="centre", m="line_yellow"), 0.12, [[0, 0, 0], [1, 0, 0]])]
        self.assertIs(nvdb_markings.overlay(original, []), original)

    def test_border_crossing_rejects_before_fetch(self):
        frame = mock.Mock()
        frame.enu_to_geodetic.return_value = np.array([60.4, 60.4]), np.array([7.2, 7.21]), None
        with mock.patch.object(fast, "require"), mock.patch.object(nvdb_markings, "_cell") as fetch:
            source = nvdb_markings.Source(mock.Mock())
            with mock.patch.object(nvdb_markings.countrybounds, "bundled") as border:
                border.return_value.codes_at.return_value = ["NO", "SE"]
                self.assertEqual(source.lines(frame, np.zeros((2, 3)), 7.0, 0.2, 0.2), ())
        fetch.assert_not_called()

    @unittest.skipUnless(hasattr(fast._ef, "road_swap_snapshot"), "build earthfast for road tile tests")
    def test_default_two_lane_road_and_tunnel_render_measured_paint(self):
        import geodesy
        import roads
        import test_roads

        lat, lon = 60.4, 7.2
        frame = geodesy.EnuFrame(lat, lon)
        with mock.patch.multiple(test_roads, LAT=lat, LON=lon, M_LON=111320 * math.cos(math.radians(lat))):
            surface = test_roads.features([[(-35, 80), (170, 80), (280, 80)]], ["primary"])
        source = mock.Mock()
        source.lines.side_effect = lambda _frame, points, *_: [(0, .17, 9., 3., 0., points)]
        ground = roads.build_tile(frame, 0, 0, [surface], test_roads.flat, country="NO", survey_markings=source)
        self.assertTrue(any(c["m"] == "line_yellow" and c["w"] == .17 for c in ground))

        spec = roads.Spec(7., "paved", False, "primary", False)
        xy = np.array([(20., 40.), (80., 40.), (120., 40.)])
        tunnels = SimpleNamespace(frame=frame, height=lambda _: 5.5,
                                  parts=lambda *_: [("t", spec, xy, np.full(3, 10.), lon)])
        covered = roads._tunnel_chunks(tunnels, [], (0, 0, 256, 256), survey_markings=source)
        self.assertTrue(any(c["m"] == "line_yellow" and c["w"] == .17 and c.get("fixed") for c in covered))


@unittest.skipUnless(hasattr(fast._ef, "nvdb99_match"), "build earthfast with NVDB markings")
class NativeTest(unittest.TestCase):
    def test_cursor_and_measured_centre_and_edge(self):
        self.assertEqual(fast._ef.nvdb99_next(page(record(10), cursor="page2")), "page2")
        self.assertIsNone(fast._ef.nvdb99_next(page(cursor="page2")))
        self.assertIsNone(fast._ef.nvdb99_next(page()))
        lines = self.match(record(10), record(11, "V", lat=60.40002964))
        centre, edge = lines
        self.assertEqual(centre[:5], (0, 0.12, 9.0, 3.0, 0.0))
        self.assertEqual(edge[:5], (1, 0.12, 0.0, 0.0, 0.0))
        np.testing.assert_allclose(edge[5][:, 1], 3.3)

    def test_ambiguity_and_short_coverage_preserve_fallback(self):
        self.assertEqual(self.match(record(1), record(2)), [])
        self.assertEqual(self.match(record(3, end=7.2002)), [])

    def test_fetch_keeps_records_when_empty_page_repeats_cursor(self):
        first = page(record(10), cursor="next")
        last = page(cursor="next")
        net = mock.Mock()
        net.get.side_effect = [mock.Mock(body=first), mock.Mock(body=last)]
        key = nvdb_markings.mapcells.CellKey(14, 8433, 4722)
        self.assertEqual(nvdb_markings._fetch_pages(key, net), (first, last))
        self.assertEqual(net.get.call_count, 2)

    def test_reversed_road_preserves_pattern_and_switches_edge(self):
        edge, centre = self.match(record(1), record(2, "V", lat=60.40002964), reverse=True)
        self.assertEqual(edge[:4], (-1, 0.12, 0.0, 0.0))
        self.assertEqual(centre[:4], (0, 0.12, 9.0, 3.0))
        np.testing.assert_allclose(edge[5][:, 1], 3.3)

    @staticmethod
    def match(*records, reverse=False):
        xyz = np.array([[0.0, 0.0, 4.0], [11.0, 0.0, 4.3], [22.0, 0.0, 5.0]])
        ll = np.array([[7.2, 60.4], [7.2002, 60.4], [7.2004, 60.4]])
        if reverse:
            xyz, ll = xyz[::-1], ll[::-1]
        return fast._ef.nvdb99_match(fast._ef.nvdb99_index([page(*records)]), xyz, ll,
                                    np.array([7.0]), 0.2, 0.2)


if __name__ == "__main__":
    unittest.main()
