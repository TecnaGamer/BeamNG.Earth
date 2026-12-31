"""Country isolation, bounded fetching, and native sign decoding."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fast
import geodesy
import mapcells
import cache as servercache
import nvdb_signs
import revisit


def stand_in(**names):
    """The native module with these names in place of its own (the map cells' geometry needs the real one)."""
    real = fast._ef

    class Native:
        def __getattr__(self, name):
            return getattr(real, name)
    module = Native()
    vars(module).update(names)
    return module


class AdapterTests(unittest.TestCase):
    def test_disabled_and_foreign_tiles_keep_their_cache_key(self):
        box = (-128.0, -128.0, 128.0, 128.0)
        with patch.object(nvdb_signs, "ON", False), patch.object(nvdb_signs.countrybounds, "bundled") as borders:
            self.assertEqual(nvdb_signs.cache_parts(geodesy.EnuFrame(60.0, 5.0), box), ())
            borders.assert_not_called()
        with patch.object(nvdb_signs, "ON", True), patch.object(nvdb_signs.countrybounds, "bundled") as borders:
            borders.return_value.codes_at.return_value = ["SE"] * 5
            self.assertEqual(nvdb_signs.cache_parts(geodesy.EnuFrame(60.0, 15.0), box), ())
            with patch.object(fast, "require_abi") as require:
                self.assertEqual(nvdb_signs.build_tile(None, geodesy.EnuFrame(60.0, 15.0), box,
                                                       None, None, None, None), (None, {}))
                require.assert_not_called()

    def test_cache_publishes_a_complete_cell(self):
        name = (1, [60.0, 5.0, 60.0, 5.0001], 3, "blue", "Test", "")
        native = stand_in(nvdb_sign_page=Mock(side_effect=[("p2", []), (None, [name])]))
        fetcher = Mock()
        fetcher.get.return_value = SimpleNamespace(body=b"page")
        key = mapcells.CellKey(15, 16839, 9515)
        with tempfile.TemporaryDirectory() as cache, patch.object(fast, "_ef", native):
            md = SimpleNamespace(cache_dir=cache, fetcher=fetcher)
            self.assertEqual(nvdb_signs._cell(md, key), [name])
            expected = [list(name)]
            self.assertEqual(nvdb_signs._cell(md, key), expected)
            self.assertEqual(fetcher.get.call_count, 2)
            first, second = [urlsplit(call.args[0]) for call in fetcher.get.call_args_list]
            self.assertEqual(first.netloc, second.netloc)
            self.assertEqual(parse_qs(first.query)["egenskap"], [nvdb_signs.SIGN_FILTER])
            self.assertEqual(parse_qs(second.query)["start"], ["p2"])

    def test_incomplete_cell_is_fetched_again(self):
        native = stand_in(nvdb_sign_page=Mock(return_value=("repeated", [])))
        fetcher = Mock()
        fetcher.get.return_value = SimpleNamespace(body=b"page")
        key = mapcells.CellKey(15, 16839, 9515)
        with tempfile.TemporaryDirectory() as cache, patch.object(fast, "_ef", native):
            with self.assertRaisesRegex(ValueError, "repeated"):
                nvdb_signs._cell(SimpleNamespace(cache_dir=cache, fetcher=fetcher), key)
            self.assertFalse(list(Path(cache).rglob("*.json")))

    def test_a_cell_serves_only_the_fortnight_of_the_tiles_key(self):
        """A 13 day old cell in a new fortnight's tile would live 27 days."""
        fetcher = Mock()
        fetcher.get.return_value = SimpleNamespace(body=b"page")
        key = mapcells.CellKey(15, 16839, 9515)
        native = stand_in(nvdb_sign_page=Mock(return_value=(None, [])))
        start = 1000 * nvdb_signs.CACHE_AGE
        with tempfile.TemporaryDirectory() as cache, patch.object(fast, "_ef", native):
            md = SimpleNamespace(cache_dir=cache, fetcher=fetcher)
            nvdb_signs._cell(md, key)
            path, = Path(cache).rglob("*.json")
            os.utime(path, (start - 86400, start - 86400))
            with patch.object(nvdb_signs, "time", SimpleNamespace(time=lambda: start - 60)):
                nvdb_signs._cell(md, key)
            self.assertEqual(fetcher.get.call_count, 1)
            with patch.object(nvdb_signs, "time", SimpleNamespace(time=lambda: start + 60)):
                nvdb_signs._cell(md, key)
            self.assertEqual(fetcher.get.call_count, 2)

    def test_a_failed_fetch_gives_the_last_fortnights_cell(self):
        fetcher = Mock()
        fetcher.get.return_value = SimpleNamespace(body=b"page")
        key = mapcells.CellKey(15, 16839, 9515)
        name = [1, [60.0, 5.0, 60.0, 5.0001], 3, "blue", "Test", ""]
        native = stand_in(nvdb_sign_page=Mock(return_value=(None, [name])))
        with tempfile.TemporaryDirectory() as cache, patch.object(fast, "_ef", native):
            md = SimpleNamespace(cache_dir=cache, fetcher=fetcher)
            nvdb_signs._cell(md, key)
            path, = Path(cache).rglob("*.json")
            os.utime(path, (0, 0))
            fetcher.get.side_effect = OSError("offline")
            with patch.object(nvdb_signs.revisit, "fault") as fault:
                self.assertEqual(nvdb_signs._cell(md, key), [name])
                fault.assert_called_once_with(here=True)
            self.assertEqual(path.stat().st_mtime, 0)       # (still old: asked for again next time)
            path.unlink()
            with self.assertRaises(OSError):
                nvdb_signs._cell(md, key)

    def test_the_cells_are_in_the_managed_cache(self):
        self.assertIn("nvdb-signs-v1", servercache.MANAGED)

    def test_a_cached_and_a_fetched_cell_together(self):
        """Rows of the disk cache are lists, fetched ones tuples: both on the tile, in the order of their ids."""
        lat, lon = 60.39, 5.32
        cells = [[[7, [lat, lon, lat, lon + 1e-4], 3, "white", "Second", ""]],
                 [(3, [lat, lon, lat, lon + 1e-4], 3, "white", "First", "")]]
        placed = []
        native = stand_in(
            NVDB_SIGNS_ABI=nvdb_signs.ABI, nvdb_sign_facing=lambda *a: [1.0, 0.0],
            dirsign_mesh=lambda signs, origin: (np.zeros((3, 3)), np.zeros((1, 3), int), np.zeros((3, 2)), [0]))
        borders = SimpleNamespace(codes_at=lambda pts: ["NO"] * len(pts))
        box = (-128.0, -128.0, 128.0, 128.0)
        with patch.object(nvdb_signs, "ON", True), patch.object(fast, "_ef", native), \
                patch.object(nvdb_signs.countrybounds, "bundled", return_value=borders), \
                patch.object(nvdb_signs.mapcells, "cells_for_bbox", return_value=[0, 1]), \
                patch.object(nvdb_signs, "_cell", side_effect=lambda md, key: cells[key]), \
                patch.object(nvdb_signs.dirsigns, "_set_fonts"), \
                patch.object(nvdb_signs, "_face", side_effect=lambda o, v, colour, name, sub: (
                    placed.append(name) or (name, name + ".dds", 1.0, 0.5))):
            mesh, faces = nvdb_signs.build_tile(None, geodesy.EnuFrame(lat, lon), box,
                                                lambda la, lo: np.zeros(len(la)), [], "", "")
            self.assertIsNotNone(mesh)
            self.assertEqual(placed, ["First", "Second"])
            native.NVDB_SIGNS_ABI = None        # (another branch's module: refused by name, whatever its number)
            with self.assertRaisesRegex(fast.NativeMissing, "NVDB_SIGNS_ABI"):
                nvdb_signs.build_tile(None, geodesy.EnuFrame(lat, lon), box, None, [], "", "")

    def test_the_sign_tiles_key(self):
        """blockworker.signs_tile: the fortnight and the borders are in a Norwegian tile's key with the switch on; without
        border data the tile is built and not kept."""
        import blockworker
        keys, parts = [], Mock(return_value=(("nvdb-signs-v1", "b", 1),))
        md = SimpleNamespace(highway_signs=SimpleNamespace(version=lambda snap: 1))
        args = (1, 60.39, 5.32, 14, 0, 0, "", "", False, False, "NO", True, False, False, False)
        with patch.object(blockworker, "_s", SimpleNamespace(md=md, cache_dir="x")), \
                patch.object(revisit, "ON", True), patch.object(nvdb_signs, "cache_parts", parts), \
                patch("signstream.uses_us_guides", return_value=False), \
                patch.object(blockworker, "_md_versions", return_value=()), \
                patch.object(blockworker, "_ground_rules", return_value=()), \
                patch.object(blockworker, "_radar_key", return_value=()), \
                patch.object(blockworker, "_signs_tile", return_value="built"), \
                patch.object(revisit, "key", side_effect=lambda *p: keys.append(p)), \
                patch.object(blockworker, "_revisit_tile", return_value="kept"):
            with patch.dict(os.environ, BNE_NVDB_SIGNS="on"):
                self.assertEqual(blockworker.signs_tile(*args), "kept")
                self.assertIn(("nvdb-signs-v1", "b", 1), keys[0])
                parts.side_effect = OSError("no borders")
                self.assertEqual(blockworker.signs_tile(*args), "built")
            parts.reset_mock()
            with patch.dict(os.environ, BNE_NVDB_SIGNS="off"):
                self.assertEqual(blockworker.signs_tile(*args), "kept")
            parts.assert_not_called()


@unittest.skipUnless(hasattr(fast._ef, "nvdb_sign_page"), "build earthfast with the NVDB sign kernel")
class NativeTests(unittest.TestCase):
    def test_empty_page_ends_pagination_even_with_a_cursor(self):
        page = {"objekter": [], "metadata": {"neste": {"start": "previous-cursor"}}}
        self.assertEqual(fast._ef.nvdb_sign_page(json.dumps(page).encode()), (None, []))

    def test_tunnel_name_uses_metered_side_and_length(self):
        sign = {
            "id": 42, "metadata": {"type": {"id": 96}},
            "geometri": {"egengeometri": True, "srid": 4326, "wkt": "POINT (60.0 5.0001)"},
            "lokasjon": {
                "geometri": {"srid": 4326, "wkt": "POINT (60.0 5.0)"},
                "vegsystemreferanser": [{"metrertLokasjon": {"sideposisjon": "H"}}],
            },
            "egenskaper": [
                {"id": 5530, "verdi": "727.4 - Tunnelnavnskilt"},
                {"id": 1894, "verdi": "Trafikk i metreringsretning"},
                {"id": 1910, "verdi": "@Øvingstunnelen@Lengden 1,1 km@"},
            ],
        }
        page = {"objekter": [sign], "metadata": {"sidestørrelse": 125, "neste": {"start": "page2"}}}
        cursor, rows = fast._ef.nvdb_sign_page(json.dumps(page).encode())
        self.assertEqual(cursor, "page2")
        self.assertEqual(rows, [(42, [60.0, 5.0001, 60.0, 5.0], 6, "blue", "Øvingstunnelen", "Lengden 1,1 km")])
        self.assertEqual(fast._ef.nvdb_sign_facing([3.0, 0.0], [0.0, 0.0], 6), [0.0, 1.0])


if __name__ == "__main__":
    unittest.main()
