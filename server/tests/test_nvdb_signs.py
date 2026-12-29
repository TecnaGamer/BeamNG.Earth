"""Country isolation, bounded fetching, and native sign decoding."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fast
import geodesy
import mapcells
import nvdb_signs


class AdapterTests(unittest.TestCase):
    def test_disabled_and_foreign_tiles_keep_their_cache_key(self):
        box = (-128.0, -128.0, 128.0, 128.0)
        with patch.object(nvdb_signs, "ON", False), patch.object(nvdb_signs.countrybounds, "bundled") as borders:
            self.assertEqual(nvdb_signs.cache_parts(geodesy.EnuFrame(60.0, 5.0), box), ())
            borders.assert_not_called()
        with patch.object(nvdb_signs, "ON", True), patch.object(nvdb_signs.countrybounds, "bundled") as borders:
            borders.return_value.codes_at.return_value = ["SE"] * 5
            self.assertEqual(nvdb_signs.cache_parts(geodesy.EnuFrame(60.0, 15.0), box), ())
            with patch.object(fast, "require") as require:
                self.assertEqual(nvdb_signs.build_tile(None, geodesy.EnuFrame(60.0, 15.0), box,
                                                       None, None, None, None), (None, {}))
                self.assertNotIn(call(nvdb_signs.KERNEL, "Norwegian NVDB signs"), require.call_args_list)

    def test_cache_publishes_a_complete_cell(self):
        name = (1, [60.0, 5.0, 60.0, 5.0001], 3, "blue", "Test", "")
        native = SimpleNamespace(nvdb_sign_page=Mock(side_effect=[("p2", []), (None, [name])]))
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
        native = SimpleNamespace(nvdb_sign_page=Mock(return_value=("repeated", [])))
        fetcher = Mock()
        fetcher.get.return_value = SimpleNamespace(body=b"page")
        key = mapcells.CellKey(15, 16839, 9515)
        with tempfile.TemporaryDirectory() as cache, patch.object(fast, "_ef", native):
            with self.assertRaisesRegex(ValueError, "repeated"):
                nvdb_signs._cell(SimpleNamespace(cache_dir=cache, fetcher=fetcher), key)
            self.assertFalse(list(Path(cache).rglob("*.json")))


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
