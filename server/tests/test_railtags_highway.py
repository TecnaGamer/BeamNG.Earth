"""railtags.py: RailTags.join keeps osmtags' osm_highway (construction / proposed) of the road rows."""
import gzip
import json
import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mapcells  # noqa: E402
import railtags  # noqa: E402
from test_railtags import _Fetcher  # noqa: E402
from test_roads import features  # noqa: E402


def _join(pre, whole=False, subtypes=None):
    f = features([[(0.0, 100.0), (250.0, 100.0)], [(0.0, 0.0), (5.0, 5.0)], [(0.0, 10.0), (5.0, 15.0)],
                  [(0.0, 20.0), (5.0, 25.0)]],
                 ["standard_gauge", "residential", "residential", "residential"],
                 subtypes=subtypes or ["rail", "road", "road", "road"])
    f.attrs["src_record"] = np.array(["w11@3", "w1@1", "w2@1", "w3@1"])
    if pre is not None:
        f.attrs["osm_highway"] = pre if isinstance(pre, np.ndarray) else np.array(pre, object)
    lo, la = f.lonlat[0]
    key = mapcells.cell_of(float(la), float(lo))
    sx, sy = key.x >> (key.z - 7), key.y >> (key.z - 7)
    shard = {"ways": {"11": {"railway": "rail", "highway": "path"}}, "nodes": []}
    fetch = _Fetcher({"manifest.json": json.dumps({"built": "2026-10-30T03:00:00Z"}).encode(),
                      f"/{sx}/{sy}.json.gz": gzip.compress(json.dumps(shard).encode())})
    with tempfile.TemporaryDirectory() as d:
        railtags.RailTags(d, fetch).join(f, key)
    return f if whole else list(f.attrs["osm_highway"])


class RailHighwayTest(unittest.TestCase):
    def test_roads_keep_their_osm_highway(self):
        got = _join(["", "construction", "proposed", ""])
        self.assertEqual(got[0], "path", "the rail row gets its rail value")
        self.assertEqual(got[1:], ["construction", "proposed", ""], "the road rows keep their values")

    def test_without_a_column_roads_get_none(self):
        self.assertEqual(_join(None), ["path", None, None, None])

    def test_unicode_column_round_trips_the_road_layer_cache(self):
        import roadlayercache
        pre = np.array(["", "construction", "proposed", ""], "<U12")
        f = _join(pre, whole=True)
        col = f.attrs["osm_highway"]
        self.assertEqual(col.dtype, object)
        self.assertEqual(list(col), ["path", "construction", "proposed", ""])
        self.assertTrue(all(type(v) is str for v in col), "plain str, not np.str_")
        arrays, meta = roadlayercache.encode(f)
        back = roadlayercache.decode(arrays, meta)
        self.assertEqual(list(back.attrs["osm_highway"]), ["path", "construction", "proposed", ""])

    def test_object_column_with_none_row(self):
        self.assertEqual(_join(["", None, "proposed", None]), ["path", None, "proposed", None])

    def test_length_mismatch_falls_back_to_none(self):
        self.assertEqual(_join(["", "construction"]), ["path", None, None, None])
        self.assertEqual(_join(np.array(["", "construction"], "<U12")), ["path", None, None, None])

    def test_rail_only_layer(self):
        self.assertEqual(_join(["", "", "", ""], subtypes=["rail"] * 4), ["path", None, None, None])

    def test_no_rail_layer_is_untouched(self):
        pre = np.array(["a", "", "construction", "x"], "<U12")
        f = _join(pre, whole=True, subtypes=["road"] * 4)
        self.assertIs(f.attrs["osm_highway"], pre)

    def test_empty_layer(self):
        f = features([], [], subtypes=[])
        railtags.RailTags(tempfile.gettempdir(), None).join(f, None)
        self.assertNotIn("osm_highway", f.attrs)


if __name__ == "__main__":
    unittest.main()
