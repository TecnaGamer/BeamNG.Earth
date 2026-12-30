"""Norway gating and shared conservative NVDB width measurements."""
import json
import os
from pathlib import Path
import sys
import tempfile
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


class KeysTest(unittest.TestCase):
    def md(self, **more):
        import mapdata
        md = mapdata.MapData.__new__(mapdata.MapData)
        md.release, md.osm_tags_build = "r", lambda network=True: "b"
        md.__dict__.update(more)
        return md

    def test_off_keys_nothing_and_on_keys_the_fortnight_and_borders(self):
        import portals
        import revisit
        with patch.object(nvdb_widths.countrybounds, "signature", return_value="b1"):
            with patch.object(portals, "NORWAY_ROCK_ON", False):
                off = self.md(nvdb_widths=None).versions()
                on = self.md(nvdb_widths=Mock()).versions()
            with patch.object(portals, "NORWAY_ROCK_ON", True), patch.object(portals, "_rock_kernel", return_value=True):
                rock = self.md(nvdb_widths=None).versions()
            with patch.object(portals, "NORWAY_ROCK_ON", True), patch.object(portals, "_rock_kernel", return_value=False):
                self.assertEqual(self.md(nvdb_widths=None).versions(), off)
        self.assertFalse({"nvdb_widths", "norway_rock"} & set(off))
        self.assertEqual(on, {**off, "nvdb_widths": (nvdb_widths.VERSION, nvdb_widths.EPOCH, "b1")})
        self.assertEqual(rock, {**off, "norway_rock": (portals.NORWAY_ROCK_VERSION, "b1")})
        for name in ("BNE_NVDB_WIDTHS", "BNE_NORWAY_ROCK_PORTALS"):
            for value, keyed in (("on", True), ("1", True), ("off", False), ("", False)):
                with patch.dict(os.environ, {name: value}):
                    self.assertEqual(revisit.keyed_env(name), keyed)
        self.assertFalse(revisit.keyed_env(nvdb_widths.PERIOD_ENV))

    def test_a_worker_keeps_the_servers_fortnight(self):
        at = 1000 * nvdb_widths.TTL_S
        with patch.dict(os.environ), patch.object(nvdb_widths, "ON", True):
            os.environ.pop(nvdb_widths.PERIOD_ENV, None)
            with patch.object(nvdb_widths.time, "time", return_value=at - 1):
                self.assertEqual(nvdb_widths._period(), 999)
            with patch.object(nvdb_widths.time, "time", return_value=at + 1):
                self.assertEqual(nvdb_widths._period(), 999)        # (started after the fortnight's end)
            with patch.object(nvdb_widths.time, "time", return_value=at + 2 * nvdb_widths.TTL_S):
                self.assertEqual(nvdb_widths._period(), 1002)       # (a leftover of an older run)
        with patch.dict(os.environ), patch.object(nvdb_widths, "ON", False):
            os.environ.pop(nvdb_widths.PERIOD_ENV, None)
            nvdb_widths._period()
            self.assertNotIn(nvdb_widths.PERIOD_ENV, os.environ)


class SourceTest(unittest.TestCase):
    def test_off_or_an_older_module_leaves_the_option_off(self):
        with patch.object(nvdb_widths, "ON", False), patch.object(fast, "require_abi") as asked:
            self.assertIsNone(nvdb_widths.source(Mock(cache_dir=".")))
            asked.assert_not_called()
        with (patch.object(nvdb_widths, "ON", True), patch.object(fast, "_ef", SimpleNamespace(VERSION=729)),
              self.assertLogs("earthd.nvdb_widths", "ERROR")):
            self.assertIsNone(nvdb_widths.source(Mock(cache_dir=".")))

    def test_a_failed_read_is_a_fault_and_not_asked_again_at_once(self):
        import revisit
        with tempfile.TemporaryDirectory() as cache:
            fetcher = Mock()
            fetcher.get.side_effect = OSError("offline")
            src = nvdb_widths.Source(SimpleNamespace(cache_dir=cache, fetcher=fetcher))
            key = nvdb_widths.mapcells.CellKey(14, 8519, 4719)
            with patch.object(fast, "_ef", SimpleNamespace(NvdbWidthIndex=Mock())):
                for _ in range(2):
                    before = revisit.thread_faults()
                    self.assertEqual(src.widths(key, [[], []]), [None, None])
                    self.assertGreater(revisit.thread_faults(), before)
            self.assertEqual(fetcher.get.call_count, 1)
            self.assertFalse(list(Path(cache).rglob("*.zip")))

    def test_an_answer_is_read_back_under_its_own_fortnight_only(self):
        with tempfile.TemporaryDirectory() as cache:
            fetcher = Mock()
            fetcher.get.return_value = SimpleNamespace(body=b"{}")
            index = Mock()
            index.return_value.add_page.return_value = None
            key = nvdb_widths.mapcells.CellKey(14, 8519, 4719)
            with patch.object(fast, "_ef", SimpleNamespace(NvdbWidthIndex=index)):
                for epoch, calls in ((5, 2), (5, 2), (6, 4), (5, 4)):
                    with patch.object(nvdb_widths, "EPOCH", epoch):
                        nvdb_widths.Source(SimpleNamespace(cache_dir=cache, fetcher=fetcher)).index(key)
                    self.assertEqual(fetcher.get.call_count, calls)

    def test_the_cache_folder_is_managed(self):
        import cache
        self.assertIn("nvdb_widths", cache.MANAGED)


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
