"""The decision archives' digests (decisions.canonical / slice_digest / dep_digest / ring, tq567) against FIXED vectors:
the same bytes on Linux and Windows, on any CPU, before and after the Rust port (decslice.rs). The values were made by the
Python of da48d6fe3 (tq567's base); never regenerate them to clear a difference."""
import hashlib
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import decisions  # noqa: E402
import fast  # noqa: E402
import mapcells  # noqa: E402
import railtags  # noqa: E402

NEED = getattr(decisions, "SLICE_NATIVE", 0)
HAVE = fast._ef is not None and getattr(fast._ef, "VERSION", 0) >= max(NEED, 264)
CELL = (14, 4706, 6245)

# the 1.11.4 archives' version key: its manifest's own doc (d2/981b95b5dc851af80bcc21b5b4fdb8d1/manifest.bngm)
DOC_1114 = {"dec": 2, "facts": 35, "frames": "r10", "plans": "114.35", "rings": [2, 1],
            "slices": ["rails", "lanes", "osmtags"], "switches": "1bb78961956c1680",
            "versions": {"canopy": "v2-ml3", "dem": [2, 5, 3, "mt:0.0.13", "f858b3afb604ec39"],
                         "gradesep": [2, "tunnels"], "lanesections": 3, "levelways": 1, "mapsrc": "pmtiles2",
                         "osmfuel": 2, "overture": "2026-11-18.0", "pipeline": 2, "roadsmooth": 5,
                         "worldcover": "v200-2021"}}
VKEY_1114 = "981b95b5dc851af80bcc21b5b4fdb8d1"
# lidarz.lkey_doc() at da48d6fe3 (floats in its params)
LDOC = {"lz": 2, "roadz": 3, "native": [102, 107],
        "params": {"LIDAR_DENSITY": 0.5, "LIDAR_MAX_DEPTH": 14, "LIDAR_NODES_MAX": 160, "LIDAR_STEP_M": 4.0,
                   "LIDAR_PAD_M": 2.0, "LIDAR_MAX_GRADE": 0.1, "LIDAR_DATASETS": 2, "BOX_STEP_M": 40.0, "MASK_M": 8.0,
                   "DATUM_MIN_PTS": 50, "DATUM_MAX_MAD_M": 2.0, "CLIP_PAD_M": 60.0, "DEM_ZOOM": 15,
                   "LIDAR_GAP_RISE_M": 3.0, "LIDAR_GAP_END_TOL_M": 1.5, "LIDAR_GAP_MISS": 1, "LIDAR_GAP_MIN_M": 8.0,
                   "APPROACH_END_TOL_M": 1.0, "APPROACH_REJOIN_M": 0.3, "APPROACH_MIN_DEV_M": 0.5},
        "gaps": True, "dem": [5, 15, "mt:0.0.13", "3e33e9db32df24e0"], "cell": 2}
LKEY = "a2898385ccf2792ab709c9bb093fad80"

CANON_IN = {"b": [1, 2.5, -0.0, 1e16, 1e-05, 0.1 + 0.2, True, None, 10 ** 30],
            "a": "é\u007f\n\"\\\U0001F600\ud800", "c": {"z": (1, 2), "y": {}}}
CANON_OUT = ('{"a":"\\u00e9\\u007f\\n\\"\\\\\\ud83d\\ude00\\ud800","b":[1,2.5,-0.0,1e+16,1e-05,0.30000000000000004,'
             'true,null,1000000000000000000000000000000],"c":{"y":{},"z":[1,2]}}')

GOLD = {"both": "a95ffe0fe9de82b1e4f7126514abc495", "noids": "489c0f4d304057186a9e769de74ae7ee",
        "off": "3a952c2bea0f5cd2146aa3d8496c187f", "osm": "ec43cc8acd408be1f703b9673a3b28b1",
        "osm_off": "f0a9c2b5f38919af7c3178f579f3eaf5", "dedecks": "b5c4a7a8c7a86e062f927526bccfb93d",
        "lifecycle_on": "f9088655bffd51efe44d204ed0eceede", "dep": "f27d04f7314a54e8"}


class FakeShards:
    def __init__(self, shard, built="b1"):
        self.sh, self.built = shard, built
        self.lock = threading.Lock()
        self.shards = {}

    def known(self):
        return self.built

    def of_cell(self, key):
        self.shards[(key.x >> (key.z - 7), key.y >> (key.z - 7))] = self.sh
        return self.sh


class FakeOsm:
    def __init__(self, d):
        self.d = d

    def cell_slice(self, key, fetch=True):
        return self.d


def shards(few_extra=(), many_extra=()):
    """A rail shard (Ways, a lifecycle tag, < 64 nodes: no index) and a lane shard (rules, >= 64 nodes: the index,
    with malformed nodes it skips)."""
    w, s, e, n = mapcells.CellKey(*CELL).bounds()
    cx, cy = (w + e) / 2, (s + n) / 2
    few = [[7, cx, cy, {"traffic_sign": "DE:306", "h": 1.5e-05}], [8, e + 0.0019, cy], [9, e + 0.0021, cy],
           [10, w - 0.002, s - 0.002, None], [11, 1e16, cy], [12, cx, n + 0.5]] + list(few_extra)
    many = [[1000 + i, w - 0.01 + i * (e - w + 0.02) / 79, cy + (i % 5 - 2) * 0.004, {"k": i * 0.1}] for i in range(80)]
    many += [[5], [6, "x", 1.0], [7, cx], [3, cx, cy, "é\u007f \U0001F600"]] + list(many_extra)
    rails = {"ways": railtags.Ways.of({"101": {"railway": "rail", "railway:preserved": "yes"},
                                       "102": {"railway": "tram", "gauge": "1435"}, "5": {"railway": "x"}}),
             "nodes": few}
    lanes = {"ways": {"101": {"lanes": "2", "turn:lanes": "left|through"}, "102": {"lanes": "1"}},
             "rules": {"priority_road": {"designated": [101]}, "zone:maxspeed": {"DE:30": [5, 97]}},
             "nodes": many}
    return rails, lanes


def both(**kw):
    rails, lanes = shards(**kw)
    return {"rails": FakeShards(rails), "lanes": FakeShards(lanes)}


@unittest.skipUnless(HAVE, "earthfast too old for the decision digests")
class CanonicalTest(unittest.TestCase):
    def test_fixed_bytes(self):
        self.assertEqual(decisions.canonical(CANON_IN), CANON_OUT.encode("ascii"))

    def test_the_1114_version_key(self):
        self.assertEqual(hashlib.sha256(decisions.canonical(DOC_1114)).hexdigest()[:32], VKEY_1114)

    def test_the_lidarz_key_doc(self):
        self.assertEqual(hashlib.sha256(decisions.canonical(LDOC)).hexdigest()[:32], LKEY)

    def test_nan_refused(self):
        for v in (float("nan"), float("inf"), [{"a": -float("inf")}]):
            with self.assertRaises(ValueError):
                decisions.canonical(v)

    def test_not_json_refused(self):
        with self.assertRaises(TypeError):
            decisions.canonical({"a": {1, 2}})

    @unittest.skipUnless(NEED, "the Rust port's narrowing (Python wrote such keys as text)")
    def test_non_str_keys_refused(self):
        """Documented narrowing (decslice_core.rs): every input is JSON data, whose keys are str."""
        for v in ({1: 2}, {"a": {None: 1}}, {(1,): 2}):
            with self.assertRaises(TypeError):
                decisions.canonical(v)


@unittest.skipUnless(HAVE, "earthfast too old for the decision slices")
class SliceDigestTest(unittest.TestCase):
    def test_fixed_digests(self):
        b = both()
        self.assertEqual(decisions.slice_digest(b, CELL, ["101", "102"]), GOLD["both"])
        self.assertEqual(decisions.slice_digest(b, CELL, ["101", "102"], fetch=False), GOLD["both"])
        self.assertEqual(decisions.slice_digest(b, CELL, []), GOLD["noids"])
        self.assertEqual(decisions.slice_digest({"rails": None, "lanes": None}, CELL, ["101"]), GOLD["off"])
        self.assertEqual(decisions.slice_digest(dict(b, osmtags=FakeOsm("4a8b40aa")), CELL, ["101", "102"]), GOLD["osm"])
        self.assertEqual(decisions.slice_digest(dict(b, osmtags=None), CELL, ["101", "102"]), GOLD["osm_off"])

    def test_none_when_a_part_is_missing(self):
        self.assertIsNone(decisions.slice_digest(dict(both(), osmtags=FakeOsm(None)), CELL, ["101"]))
        self.assertIsNone(decisions.slice_digest({"rails": FakeShards(None), "lanes": None}, CELL, ["101"]))

    def test_german_cell_holds_the_dedecks_build(self):
        with mock.patch("roadz.de_cell", return_value=True), mock.patch("dedom.identity", return_value="b-2026"):
            self.assertEqual(decisions.slice_digest(both(), CELL, ["101"]), GOLD["dedecks"])

    def test_lifecycle_tags_with_the_switch(self):
        with mock.patch.object(railtags, "LIFECYCLE_ON", True):
            self.assertEqual(decisions.slice_digest(both(), CELL, ["101", "102"]), GOLD["lifecycle_on"])

    def test_python_errors_kept(self):
        """The errors of malformed shard data, as the Python raised them (the order of the checks included)."""
        w, s, e, n = mapcells.CellKey(*CELL).bounds()
        cx, cy = (w + e) / 2, (s + n) / 2
        with self.assertRaises(IndexError):         # (no index under 64 nodes: a short node in the cell's columns)
            decisions.slice_digest(both(few_extra=[[1, cx]]), CELL, ["101"])
        self.assertEqual(decisions.slice_digest(both(few_extra=[[1, e + 1.0]]), CELL, ["101", "102"]) is None, False)
        with self.assertRaises(TypeError):
            decisions.slice_digest(both(few_extra=[[1, "a", cy]]), CELL, ["101"])
        with self.assertRaises(OverflowError):      # (the index: int(inf) outside its try)
            decisions.slice_digest(both(many_extra=[[1, float("inf"), cy]]), CELL, ["101"])
        with self.assertRaises(ValueError):         # (int(nan))
            decisions.slice_digest(both(many_extra=[[1, float("nan"), cy]]), CELL, ["101"])
        with self.assertRaises(ValueError):         # (canonical: NaN in a node in the cell)
            decisions.slice_digest(both(few_extra=[[1, cx, cy, float("nan")]]), CELL, ["101"])


@unittest.skipUnless(HAVE, "earthfast too old for the decision slices")
class RingDigestTest(unittest.TestCase):
    def test_fixed_dep_digest(self):
        ring = decisions.ring(CELL, 2)
        self.assertEqual(len(ring), 25)
        self.assertEqual(decisions.dep_digest([(c, "%032x" % (i * 7919)) for i, c in enumerate(ring)][::-1]),
                         GOLD["dep"])

    def test_ring_wraps_and_stops_at_the_pole(self):
        self.assertEqual([tuple(c) for c in decisions.ring((14, (1 << 14) - 1, 0), 1)],
                         [(14, 16382, 0), (14, 16383, 0), (14, 0, 0), (14, 16382, 1), (14, 16383, 1), (14, 0, 1)])


if __name__ == "__main__":
    unittest.main()
