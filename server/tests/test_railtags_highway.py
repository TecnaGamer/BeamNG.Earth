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


def _join(pre):
    f = features([[(0.0, 100.0), (250.0, 100.0)], [(0.0, 0.0), (5.0, 5.0)], [(0.0, 10.0), (5.0, 15.0)],
                  [(0.0, 20.0), (5.0, 25.0)]],
                 ["standard_gauge", "residential", "residential", "residential"],
                 subtypes=["rail", "road", "road", "road"])
    f.attrs["src_record"] = np.array(["w11@3", "w1@1", "w2@1", "w3@1"])
    if pre is not None:
        f.attrs["osm_highway"] = np.array(pre, object)
    lo, la = f.lonlat[0]
    key = mapcells.cell_of(float(la), float(lo))
    sx, sy = key.x >> (key.z - 7), key.y >> (key.z - 7)
    shard = {"ways": {"11": {"railway": "rail", "highway": "path"}}, "nodes": []}
    fetch = _Fetcher({"manifest.json": json.dumps({"built": "2026-10-30T03:00:00Z"}).encode(),
                      f"/{sx}/{sy}.json.gz": gzip.compress(json.dumps(shard).encode())})
    with tempfile.TemporaryDirectory() as d:
        railtags.RailTags(d, fetch).join(f, key)
    return list(f.attrs["osm_highway"])


class RailHighwayTest(unittest.TestCase):
    def test_roads_keep_their_osm_highway(self):
        got = _join(["", "construction", "proposed", ""])
        self.assertEqual(got[0], "path", "the rail row gets its rail value")
        self.assertEqual(got[1:], ["construction", "proposed", ""], "the road rows keep their values")

    def test_without_a_column_roads_get_none(self):
        self.assertEqual(_join(None), ["path", None, None, None])


if __name__ == "__main__":
    unittest.main()
