"""Norway gating and shared conservative NVDB width measurements."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast
import nvdb_widths
import roads


class Features(SimpleNamespace):
    def __len__(self):
        return len(self.part_off) - 1


def feature(source):
    return Features(lonlat=np.array([[7.2, 60.4], [7.201, 60.4]]), part_off=np.arange(2),
                    ring_off=np.arange(2), coord_off=np.array([0, 2]), _nvdb_width_source=source,
                    _bnge_cell=("14/8519/4719", "roads", ""))


class RoutingTest(unittest.TestCase):
    def test_opt_out_and_foreign_road_use_the_exact_base_specs(self):
        source = Mock()
        feats = feature(source)
        specs = [roads.Spec(8.0, "paved", False, "primary", lanes=2)]
        with patch.object(nvdb_widths, "ON", False):
            self.assertIs(nvdb_widths.adjust_specs(feats, specs), specs)
        with (patch.object(nvdb_widths, "ON", True), patch.object(roads, "is_ring", return_value=False),
              patch.object(roads, "mapped_rule_width", return_value=None),
              patch.object(roads, "mapped_osm_width", return_value=None),
              patch.object(nvdb_widths.countrybounds, "bundled") as border):
            border.return_value.codes_at.return_value = ["NO", "SE"]
            self.assertIs(nvdb_widths.adjust_specs(feats, specs), specs)
            source.widths.assert_not_called()
            border.return_value.codes_at.return_value = ["NO", "NO"]
            source.widths.return_value = [6.5]
            updated = nvdb_widths.adjust_specs(feats, specs)
        self.assertEqual(updated, [specs[0]._replace(width=6.5)])


def page(paved, lat=60.4, lon0=7.2, lon1=7.201, cursor=None):
    return json.dumps({"metadata": {"neste": {"start": cursor}} if cursor else {}, "objekter": [{
        "geometri": {"srid": 4326, "wkt": f"LINESTRING Z ({lat} {lon0} 2, {lat} {lon1} 3)"},
        "egenskaper": [{"navn": "Vegbredde, totalt", "verdi": 12.0}, {"navn": "Dekkebredde", "verdi": paved}],
    }]}).encode()


@unittest.skipUnless(hasattr(fast._ef, "NvdbWidthIndex"), "build earthfast with NVDB widths")
class KernelTest(unittest.TestCase):
    line = [[(7.2, 60.4), (7.201, 60.4)]]

    def test_calculated_paved_width_takes_precedence(self):
        index = fast._ef.NvdbWidthIndex(7.2, 60.4)
        self.assertEqual(index.add_page(page(7.5, cursor="next"), True), "next")
        self.assertEqual(index.widths(self.line), [7.5])
        self.assertIsNone(index.add_page(page(6.5), False))
        self.assertEqual(index.widths(self.line), [6.5])
        self.assertEqual(fast._ef.nvdb_geometry_page_start(page(6.5, cursor="next")), "next")

    def test_incomplete_or_ambiguous_survey_leaves_existing_width(self):
        index = fast._ef.NvdbWidthIndex(7.2, 60.4)
        index.add_page(page(6.5, lon1=7.2005), False)
        self.assertEqual(index.widths(self.line), [None])
        index.add_page(page(6.5), False)
        self.assertEqual(index.widths(self.line), [6.5])
        index.add_page(page(8.0, lat=60.400003), False)
        self.assertEqual(index.widths(self.line), [None])

    def test_empty_page_ends_pagination_even_when_nvdb_sends_a_cursor(self):
        terminal = b'{"objekter":[],"metadata":{"returnert":0,"neste":{"start":"same"}}}'
        index = fast._ef.NvdbWidthIndex(7.2, 60.4)
        self.assertIsNone(fast._ef.nvdb_geometry_page_start(terminal))
        self.assertIsNone(index.add_page(terminal, False))


if __name__ == "__main__":
    unittest.main()
