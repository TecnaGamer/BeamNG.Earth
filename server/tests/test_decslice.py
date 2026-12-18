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

    def cip_pin(self, network=True):
        return None, None               # (no CIP: tq557's route pinning reads the shard)

    def cip_read(self, key):
        return False

    def join_record(self, key):
        return 0, None                  # (no join seen here: R11's ledger empty)

    def of_cell_route(self, key, route=None):
        return self.of_cell(key), "weekly"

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


# --- boundary vectors (tq567 4/4: Codex's diff-review hints) ----------------------------------------------------------
# Every expected value below was made ONCE by the BASE Python (da48d6fe3: json.dumps, the Python shard slice and node
# index, lidarz) and pasted; the Rust never made any. How (scripts in ~/bnge-tests/tq567/scratch/vectors, not shipped):
#   git archive da48d6fe3 server | tar -x -C <dir>/base
#   python3 gen_vectors.py <dir>/base/server > base_out.py    (runs the base canonical / slice_digest / ring /
#                                                               dep_digest / lidarz.lkey on vec_inputs.py's inputs)
#   python3 emit.py base_out.py                                 (pprint + ASCII escapes: these literals)
# BOUNDARY_NODES: the base mapcells bounds of each cell -/+ the joins' pad 0.002: ids 1-6 exactly on it (in), 11-14
# one ulp outside (math.nextafter: out), 21-24 one ulp inside (in). Digests: a rail shard of only these nodes, then
# padded with far fillers to 63 (no node index) and 64 nodes (the index). An outcome is a digest or the base's
# exception type. Never regenerate these to clear a difference.
NAN, INF = float("nan"), float("inf")


def fillers(k):
    """k nodes outside every test cell but z0's (exact binary values)."""
    return [[1000 + i, 100.0 + i * 0.5, 10.0 + i * 0.25] for i in range(k)]


class OneShard(FakeShards):
    def of_cell(self, key):         # (any zoom: z0 / z3 cells too)
        return self.sh


def rails_only(cell, nodes):
    return decisions.slice_digest({"rails": OneShard({"nodes": nodes}), "lanes": None}, cell, [])


def outcome(cell, nodes):
    try:
        return rails_only(cell, nodes)
    except Exception as e:      # noqa: BLE001 (the type is the vector)
        return type(e).__name__


SLICE_CELLS = {"mid": CELL, "west": (14, 0, 6245), "east": (14, 16383, 6245), "north": (14, 4706, 0),
               "south": (14, 4706, 16383), "zero": (14, 8192, 8192), "z3corner": (3, 7, 0)}
CANON_GOLD = [
    (-0.0, '-0.0'),
    ([-0.0, 0.0, 0], '[-0.0,0.0,0]'),
    ({'a': -0.0}, '{"a":-0.0}'),
    (0, '0'),
    (1e+16, '1e+16'),
    (1e-07, '1e-07'),
    (5e-324, '5e-324'),
    (1.7976931348623157e+308, '1.7976931348623157e+308'),
    (-1.7976931348623157e+308, '-1.7976931348623157e+308'),
    (0.30000000000000004, '0.30000000000000004'),
    (2.0, '2.0'),
    (-2.0, '-2.0'),
    (1000000000000000.0, '1000000000000000.0'),
    (9999999999999998.0, '9999999999999998.0'),
    (0.0001, '0.0001'),
    (1e-05, '1e-05'),
    (1e+22, '1e+22'),
    (1e+21, '1e+21'),
    (123456789.125, '123456789.125'),
    (2.2250738585072014e-308, '2.2250738585072014e-308'),
    (0.5, '0.5'),
    (100.0, '100.0'),
    (1.5e+300, '1.5e+300'),
    (-1e-07, '-1e-07'),
    (4.35, '4.35'),
    (9007199254740992.0, '9007199254740992.0'),
    (0, '0'),
    (1, '1'),
    (-1, '-1'),
    (9223372036854775807, '9223372036854775807'),
    (9223372036854775808, '9223372036854775808'),
    (18446744073709551616, '18446744073709551616'),
    (-9223372036854775808, '-9223372036854775808'),
    (-9223372036854775809, '-9223372036854775809'),
    (1000000000000000000000000000000, '1000000000000000000000000000000'),
    (-10000000000000000000000000000000000000000, '-10000000000000000000000000000000000000000'),
    (True, 'true'),
    (False, 'false'),
    (None, 'null'),
    ([True, 1, 1.0, False, 0, 0.0, None], '[true,1,1.0,false,0,0.0,null]'),
    ({'t': True, 'o': 1, 'f': False, 'z': 0}, '{"f":false,"o":1,"t":true,"z":0}'),
    ({}, '{}'),
    ([], '[]'),
    ((), '[]'),
    ('', '""'),
    ([[], {}, (), ''], '[[],{},[],""]'),
    ({'a': [], 'b': {}, 'c': (), 'd': ''}, '{"a":[],"b":{},"c":[],"d":""}'),
    ((1, 2), '[1,2]'),
    ([1, 2], '[1,2]'),
    (((1,), [2], ()), '[[1],[2],[]]'),
    ({'k': (1, (2, [3, ()]))}, '{"k":[1,[2,[3,[]]]]}'),
    ('\xe9', '"\\u00e9"'),
    ('\U0001f600', '"\\ud83d\\ude00"'),
    ('\U0010ffff', '"\\udbff\\udfff"'),
    ('\U00010000', '"\\ud800\\udc00"'),
    ('\ud800', '"\\ud800"'),
    ('\udfff', '"\\udfff"'),
    ('\udc00\ud800', '"\\udc00\\ud800"'),
    ('\U0001f600', '"\\ud83d\\ude00"'),
    ('\ud83d', '"\\ud83d"'),
    ('a\ud800b', '"a\\ud800b"'),
    ('\x00', '"\\u0000"'),
    ('\x01', '"\\u0001"'),
    ('\x1f', '"\\u001f"'),
    ('\x7f', '"\\u007f"'),
    ('\x80', '"\\u0080"'),
    ('\x9f', '"\\u009f"'),
    ('\u2028', '"\\u2028"'),
    ('\u2029', '"\\u2029"'),
    ('\ufeff', '"\\ufeff"'),
    ('\uffff', '"\\uffff"'),
    ('\ue000', '"\\ue000"'),
    ('\x08\x0c\n\r\t', '"\\b\\f\\n\\r\\t"'),
    ('"\\/', '"\\"\\\\/"'),
    (' ~', '" ~"'),
    ('\x00\U0001f600\ud800\xff', '"\\u0000\\ud83d\\ude00\\ud800\\u00ff"'),
    ({'b': 1, 'B': 2, 'a': 3, 'A': 4, '_': 5, '': 6, 'aa': 7, 'a ': 8, 'Z': 9, 'z': 10, '0': 11, '~': 12},
     '{"":6,"0":11,"A":4,"B":2,"Z":9,"_":5,"a":3,"a ":8,"aa":7,"b":1,"z":10,"~":12}'),
    ({'\xe9': 1,
      'e': 2,
      '\U0001f600': 3,
      '\uffff': 4,
      '\ue000': 5,
      '\ud800': 6,
      '\udfff': 7,
      '\x7f': 8,
      '\x00': 9,
      '\u0100': 10,
      '\U00010000': 11},
     '{"\\u0000":9,"e":2,"\\u007f":8,"\\u00e9":1,"\\u0100":10,"\\ud800":6,"\\udfff":7,"\\ue000":5,"\\uff'
     'ff":4,"\\ud800\\udc00":11,"\\ud83d\\ude00":3}'),
    ({'\xe9a': {'Z': [], 'z': {}}, '\xe9': {'\U0001f600': -0.0, '\uffff': 1e+16}},
     '{"\\u00e9":{"\\uffff":1e+16,"\\ud83d\\ude00":-0.0},"\\u00e9a":{"Z":[],"z":{}}}'),
    ('\ud83d\ude00', '"\\ud83d\\ude00"'),
    ('x\ud83d\ude00y', '"x\\ud83d\\ude00y"'),
    ({'\U0001f600': 1, '\ud83d\ude00': 2}, '{"\\ud83d\\ude00":2,"\\ud83d\\ude00":1}'),
    ({'\ud83d\ude00': 1, '\U0001f600': 2}, '{"\\ud83d\\ude00":1,"\\ud83d\\ude00":2}'),
    (['\ud83d', '\ude00'], '["\\ud83d","\\ude00"]'),
    ({'\ude00': 1, '\ud83d': 2, '\ue000': 3, '\U00010000': 4},
     '{"\\ud83d":2,"\\ude00":1,"\\ue000":3,"\\ud800\\udc00":4}'),
]
BOUNDARY_NODES = {'mid': [[1, -76.5986796875, 39.27478914553457],
                          [2, -76.57270703125, 39.27478914553457],
                          [3, -76.585693359375, 39.26428442213065],
                          [4, -76.585693359375, 39.285293868938496],
                          [5, -76.5986796875, 39.26428442213065],
                          [6, -76.57270703125, 39.285293868938496],
                          [11, -76.59867968750001, 39.27478914553457],
                          [12, -76.57270703124999, 39.27478914553457],
                          [13, -76.585693359375, 39.26428442213064],
                          [14, -76.585693359375, 39.2852938689385],
                          [21, -76.59867968749998, 39.27478914553457],
                          [22, -76.57270703125002, 39.27478914553457],
                          [23, -76.585693359375, 39.26428442213066],
                          [24, -76.585693359375, 39.28529386893849]],
                  'west': [[1, -180.002, 39.27478914553457],
                           [2, -179.97602734375, 39.27478914553457],
                           [3, -179.989013671875, 39.26428442213065],
                           [4, -179.989013671875, 39.285293868938496],
                           [5, -180.002, 39.26428442213065],
                           [6, -179.97602734375, 39.285293868938496],
                           [11, -180.00200000000004, 39.27478914553457],
                           [12, -179.97602734374996, 39.27478914553457],
                           [13, -179.989013671875, 39.26428442213064],
                           [14, -179.989013671875, 39.2852938689385],
                           [21, -180.00199999999998, 39.27478914553457],
                           [22, -179.97602734375002, 39.27478914553457],
                           [23, -179.989013671875, 39.26428442213066],
                           [24, -179.989013671875, 39.28529386893849]],
                  'east': [[1, 179.97602734375, 39.27478914553457],
                           [2, 180.002, 39.27478914553457],
                           [3, 179.989013671875, 39.26428442213065],
                           [4, 179.989013671875, 39.285293868938496],
                           [5, 179.97602734375, 39.26428442213065],
                           [6, 180.002, 39.285293868938496],
                           [11, 179.97602734374996, 39.27478914553457],
                           [12, 180.00200000000004, 39.27478914553457],
                           [13, 179.989013671875, 39.26428442213064],
                           [14, 179.989013671875, 39.2852938689385],
                           [21, 179.97602734375002, 39.27478914553457],
                           [22, 180.00199999999998, 39.27478914553457],
                           [23, 179.989013671875, 39.26428442213066],
                           [24, 179.989013671875, 39.28529386893849]],
                  'north': [[1, -76.5986796875, 85.0501808440379],
                            [2, -76.57270703125, 85.0501808440379],
                            [3, -76.585693359375, 85.04723290826918],
                            [4, -76.585693359375, 85.0531287798066],
                            [5, -76.5986796875, 85.04723290826918],
                            [6, -76.57270703125, 85.0531287798066],
                            [11, -76.59867968750001, 85.0501808440379],
                            [12, -76.57270703124999, 85.0501808440379],
                            [13, -76.585693359375, 85.04723290826917],
                            [14, -76.585693359375, 85.05312877980661],
                            [21, -76.59867968749998, 85.0501808440379],
                            [22, -76.57270703125002, 85.0501808440379],
                            [23, -76.585693359375, 85.0472329082692],
                            [24, -76.585693359375, 85.05312877980658]],
                  'south': [[1, -76.5986796875, -85.0501808440379],
                            [2, -76.57270703125, -85.0501808440379],
                            [3, -76.585693359375, -85.0531287798066],
                            [4, -76.585693359375, -85.04723290826918],
                            [5, -76.5986796875, -85.0531287798066],
                            [6, -76.57270703125, -85.04723290826918],
                            [11, -76.59867968750001, -85.0501808440379],
                            [12, -76.57270703124999, -85.0501808440379],
                            [13, -76.585693359375, -85.05312877980661],
                            [14, -76.585693359375, -85.04723290826917],
                            [21, -76.59867968749998, -85.0501808440379],
                            [22, -76.57270703125002, -85.0501808440379],
                            [23, -76.585693359375, -85.05312877980658],
                            [24, -76.585693359375, -85.0472329082692]],
                  'zero': [[1, -0.002, -0.010986327855709422],
                           [2, 0.023972656250000002, -0.010986327855709422],
                           [3, 0.010986328125, -0.023972655711418843],
                           [4, 0.010986328125, 0.002],
                           [5, -0.002, -0.023972655711418843],
                           [6, 0.023972656250000002, 0.002],
                           [11, -0.0020000000000000005, -0.010986327855709422],
                           [12, 0.023972656250000005, -0.010986327855709422],
                           [13, 0.010986328125, -0.023972655711418846],
                           [14, 0.010986328125, 0.0020000000000000005],
                           [21, -0.0019999999999999996, -0.010986327855709422],
                           [22, 0.02397265625, -0.010986327855709422],
                           [23, 0.010986328125, -0.02397265571141884],
                           [24, 0.010986328125, 0.0019999999999999996]],
                  'z3corner': [[1, 134.998, 82.11123171031304],
                               [2, 180.002, 82.11123171031304],
                               [3, 157.5, 79.16933464081946],
                               [4, 157.5, 85.0531287798066],
                               [5, 134.998, 79.16933464081946],
                               [6, 180.002, 85.0531287798066],
                               [11, 134.99799999999996, 82.11123171031304],
                               [12, 180.00200000000004, 82.11123171031304],
                               [13, 157.5, 79.16933464081944],
                               [14, 157.5, 85.05312877980661],
                               [21, 134.99800000000002, 82.11123171031304],
                               [22, 180.00199999999998, 82.11123171031304],
                               [23, 157.5, 79.16933464081947],
                               [24, 157.5, 85.05312877980658]]}
PAD_GOLD = {('mid', 0): 'fc7341118ead99b1655e4634199ca36e',
            ('mid', 63): 'fc7341118ead99b1655e4634199ca36e',
            ('mid', 64): 'fc7341118ead99b1655e4634199ca36e',
            ('west', 0): '0bc8a441007a45e5102c3706ceafb481',
            ('west', 63): '0bc8a441007a45e5102c3706ceafb481',
            ('west', 64): '0bc8a441007a45e5102c3706ceafb481',
            ('east', 0): '8884b25a69972d44300b76ca595c3dc3',
            ('east', 63): '8884b25a69972d44300b76ca595c3dc3',
            ('east', 64): '8884b25a69972d44300b76ca595c3dc3',
            ('north', 0): '0d350b09f05182b2395f158d970c3c82',
            ('north', 63): '0d350b09f05182b2395f158d970c3c82',
            ('north', 64): '0d350b09f05182b2395f158d970c3c82',
            ('south', 0): '62f3feb781a1d4cd21fed1e6cd7068a7',
            ('south', 63): '62f3feb781a1d4cd21fed1e6cd7068a7',
            ('south', 64): '62f3feb781a1d4cd21fed1e6cd7068a7',
            ('zero', 0): '6cc64aaecec88e8998e542e24f8d5f49',
            ('zero', 63): '6cc64aaecec88e8998e542e24f8d5f49',
            ('zero', 64): '6cc64aaecec88e8998e542e24f8d5f49',
            ('z3corner', 0): 'c8afec3232b0929452bd0aa20c1f5f7f',
            ('z3corner', 63): 'c8afec3232b0929452bd0aa20c1f5f7f',
            ('z3corner', 64): 'c8afec3232b0929452bd0aa20c1f5f7f'}
EDGE_NODES = {'negzero': ((14, 8192, 8192),
                          [[1, -0.0, -0.0],
                           [1, 0.0, -0.0],
                           [1, 0, 0],
                           [1, -0.0, 0.0],
                           [2, 0.0, -0.001, {'z': -0.0}],
                           (3, -0.0, -0.0),
                           [1, False, 0],
                           [1, 0.0, 0.0],
                           [4, -0.0, -0.002],
                           [5, -0.002, -0.0]]),
              'west': ((14, 0, 6245),
                       [[100, -180.002, 39.275],
                        [101, -180.0019, 39.275],
                        [102, -180.0, 39.275],
                        [103, -179.999, 39.275],
                        [104, 179.999, 39.275],
                        [105, 180.0, 39.275],
                        [106, 180.0019, 39.275],
                        [107, 180.002, 39.275],
                        [108, -180.0021, 39.275],
                        [109, 180.0021, 39.275],
                        [110, 360.0, 39.275],
                        [111, -360.0, 39.275],
                        [112, 1e+300, 39.275],
                        [113, -1e+300, 39.275],
                        [114, 540.0, 39.275]]),
              'east': ((14, 16383, 6245),
                       [[100, -180.002, 39.275],
                        [101, -180.0019, 39.275],
                        [102, -180.0, 39.275],
                        [103, -179.999, 39.275],
                        [104, 179.999, 39.275],
                        [105, 180.0, 39.275],
                        [106, 180.0019, 39.275],
                        [107, 180.002, 39.275],
                        [108, -180.0021, 39.275],
                        [109, 180.0021, 39.275],
                        [110, 360.0, 39.275],
                        [111, -360.0, 39.275],
                        [112, 1e+300, 39.275],
                        [113, -1e+300, 39.275],
                        [114, 540.0, 39.275]]),
              'north': ((14, 4706, 0),
                        [[100, -76.585, 85.0511287798066],
                         [101, -76.585, 85.0531287798066],
                         [102, -76.585, 85.05],
                         [103, -76.585, 85.0533],
                         [104, -76.585, 85.06],
                         [105, -76.585, 89.999],
                         [106, -76.585, 90.0],
                         [107, -76.585, 1000.0],
                         [108, -76.585, -90.0],
                         [109, -76.585, 1e+300],
                         [110, -76.585, -1e+300],
                         [111, -76.585, 85.04723290826918],
                         [112, -76.585, 85.0472]]),
              'south': ((14, 4706, 16383),
                        [[100, -76.585, -85.0511287798066],
                         [101, -76.585, -85.0531287798066],
                         [102, -76.585, -85.05],
                         [103, -76.585, -85.0533],
                         [104, -76.585, -85.06],
                         [105, -76.585, -89.999],
                         [106, -76.585, -90.0],
                         [107, -76.585, -1000.0],
                         [108, -76.585, 90.0],
                         [109, -76.585, -1e+300],
                         [110, -76.585, 1e+300],
                         [111, -76.585, -85.04723290826918],
                         [112, -76.585, -85.0472]]),
              'z0': ((0, 0, 0),
                     [[1, -180.0, 0.0],
                      [2, 180.0, 0.0],
                      [3, 0.0, 85.06],
                      [4, 0.0, -85.06],
                      [5, 180.002, 0.0],
                      [6, -180.0021, 0.0],
                      [7, 0.0, 85.0531287798066],
                      [8, 0.0, -85.0531287798066]]),
              'sortkeys': ((14, 4706, 6245),
                           [[7, -76.585, 39.275, {'b': 1, 'B': 2, '\xe9': 3, '\U0001f600': 4, '\uffff': 5}],
                            [7, -76.585, 39.275, {'a': '\ud800'}],
                            [7, -76.585, 39.275, [True, 1, 1.0]],
                            [7, -76.585, 39.275, []],
                            [7, -76.585, 39.275, {}],
                            [7, -76.585, 39.275, None],
                            [7, -76.585, 39.275, '\xe9'],
                            [7, -76.585, 39.275, '\U0001f600'],
                            [7, -76.585, 39.275, '\uffff'],
                            ['7', -76.585, 39.275],
                            [7.0, -76.585, 39.275],
                            [True, -76.585, 39.275],
                            [7, -76.585, 39.275, 18446744073709551616],
                            [7, -76.585, 39.275, -0.0],
                            [7, -76.585, 39.275, 1e+16],
                            [7, -76.585, 39.275, 1e-07],
                            (7, -76.585, 39.275, ()),
                            [7, -76.585, 39.275, '\x7f'],
                            [7, -76.585, 39.275, '~']])}
EDGE_GOLD = {('negzero', 0): '27237c7333c8565d555b46bdf1662f9a',
             ('negzero', 63): '27237c7333c8565d555b46bdf1662f9a',
             ('negzero', 64): '27237c7333c8565d555b46bdf1662f9a',
             ('west', 0): 'cd50b09f7b5e279d6b969170654cc717',
             ('west', 63): 'cd50b09f7b5e279d6b969170654cc717',
             ('west', 64): 'cd50b09f7b5e279d6b969170654cc717',
             ('east', 0): '02e60f4e09a8948886c3afc2887b8f37',
             ('east', 63): '02e60f4e09a8948886c3afc2887b8f37',
             ('east', 64): '02e60f4e09a8948886c3afc2887b8f37',
             ('north', 0): 'c32fd6496f5f4a30b449c9bcd32aaada',
             ('north', 63): 'c32fd6496f5f4a30b449c9bcd32aaada',
             ('north', 64): 'c32fd6496f5f4a30b449c9bcd32aaada',
             ('south', 0): '2f543862bcbef71f68482a98e685ee98',
             ('south', 63): '2f543862bcbef71f68482a98e685ee98',
             ('south', 64): '2f543862bcbef71f68482a98e685ee98',
             ('z0', 0): 'ba1d22b0eb004a93fb8d666c3d2912c1',
             ('z0', 63): '2a45f8f33a4b37077619c03b9e726fd7',
             ('z0', 64): 'c83724e149392846dc6a1098a2fdad85',
             ('sortkeys', 0): 'df39d8a9ddc5b07587da7fa2d10448b6',
             ('sortkeys', 63): 'df39d8a9ddc5b07587da7fa2d10448b6',
             ('sortkeys', 64): 'df39d8a9ddc5b07587da7fa2d10448b6'}
MALFORMED = {'short': ((14, 4706, 6245), [[1, -76.585]]),
             'strlon': ((14, 4706, 6245), [[1, 'x', 39.275]]),
             'numstr': ((14, 4706, 6245), [[1, '-76.585', 39.275]]),
             'nonelat': ((14, 4706, 6245), [[1, -76.585, None]]),
             'nanlon': ((14, 4706, 6245), [[1, NAN, 39.275]]),
             'inflon': ((14, 4706, 6245), [[1, INF, 39.275]]),
             'neginflon': ((14, 4706, 6245), [[1, -INF, 39.275]]),
             'nanlat': ((14, 4706, 6245), [[1, -76.585, NAN]]),
             'inflat': ((14, 4706, 6245), [[1, -76.585, INF]]),
             'neginflat': ((14, 4706, 6245), [[1, -76.585, -INF]]),
             'biglon': ((14, 4706, 6245), [[1, 1e+300, 39.275]]),
             'lon1e308': ((14, 4706, 6245), [[1, 1e+308, 39.275]]),
             'nantag': ((14, 4706, 6245), [[1, -76.585, 39.275, NAN]]),
             'settag': ((14, 4706, 6245), [[1, -76.585, 39.275, {1, 2}]])}
MALFORMED_GOLD = {('short', 63): 'IndexError',
                  ('short', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('strlon', 63): 'TypeError',
                  ('strlon', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('numstr', 63): 'TypeError',
                  ('numstr', 64): 'TypeError',
                  ('nonelat', 63): 'TypeError',
                  ('nonelat', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('nanlon', 63): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('nanlon', 64): 'ValueError',
                  ('inflon', 63): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('inflon', 64): 'OverflowError',
                  ('neginflon', 63): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('neginflon', 64): 'OverflowError',
                  ('nanlat', 63): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('nanlat', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('inflat', 63): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('inflat', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('neginflat', 63): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('neginflat', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('biglon', 63): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('biglon', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('lon1e308', 63): '57b753cffe2cb931ce93ed5d1d0331fa',
                  ('lon1e308', 64): 'OverflowError',
                  ('nantag', 63): 'ValueError',
                  ('nantag', 64): 'ValueError',
                  ('settag', 63): 'TypeError',
                  ('settag', 64): 'TypeError'}
RING_GOLD = {((14, 0, 16383), 2): ([(14, 16382, 16381),
                                    (14, 16383, 16381),
                                    (14, 0, 16381),
                                    (14, 1, 16381),
                                    (14, 2, 16381),
                                    (14, 16382, 16382),
                                    (14, 16383, 16382),
                                    (14, 0, 16382),
                                    (14, 1, 16382),
                                    (14, 2, 16382),
                                    (14, 16382, 16383),
                                    (14, 16383, 16383),
                                    (14, 0, 16383),
                                    (14, 1, 16383),
                                    (14, 2, 16383)],
                                   '078e72e6db3436b9'),
             ((14, 16383, 0), 2): ([(14, 16381, 0),
                                    (14, 16382, 0),
                                    (14, 16383, 0),
                                    (14, 0, 0),
                                    (14, 1, 0),
                                    (14, 16381, 1),
                                    (14, 16382, 1),
                                    (14, 16383, 1),
                                    (14, 0, 1),
                                    (14, 1, 1),
                                    (14, 16381, 2),
                                    (14, 16382, 2),
                                    (14, 16383, 2),
                                    (14, 0, 2),
                                    (14, 1, 2)],
                                   '1ba3d3a5372b0cb1'),
             ((0, 0, 0), 1): ([(0, 0, 0), (0, 0, 0), (0, 0, 0)], '6d80a1e19143f39e'),
             ((1, 1, 0), 1): ([(1, 0, 0), (1, 1, 0), (1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 0, 1)], '381e6da0bedf773e'),
             ((1, 0, 1), 2): ([(1, 0, 0),
                               (1, 1, 0),
                               (1, 0, 0),
                               (1, 1, 0),
                               (1, 0, 0),
                               (1, 0, 1),
                               (1, 1, 1),
                               (1, 0, 1),
                               (1, 1, 1),
                               (1, 0, 1)],
                              'f862f1f2d8e7a22b'),
             ((14, 4706, 6245), 0): ([(14, 4706, 6245)], '686597545d4cb704'),
             ((14, 8192, 8192), 1): ([(14, 8191, 8191),
                                      (14, 8192, 8191),
                                      (14, 8193, 8191),
                                      (14, 8191, 8192),
                                      (14, 8192, 8192),
                                      (14, 8193, 8192),
                                      (14, 8191, 8193),
                                      (14, 8192, 8193),
                                      (14, 8193, 8193)],
                                     'b15a4a566df8435a'),
             ((2, 3, 3), 3): ([(2, 0, 0),
                               (2, 1, 0),
                               (2, 2, 0),
                               (2, 3, 0),
                               (2, 0, 0),
                               (2, 1, 0),
                               (2, 2, 0),
                               (2, 0, 1),
                               (2, 1, 1),
                               (2, 2, 1),
                               (2, 3, 1),
                               (2, 0, 1),
                               (2, 1, 1),
                               (2, 2, 1),
                               (2, 0, 2),
                               (2, 1, 2),
                               (2, 2, 2),
                               (2, 3, 2),
                               (2, 0, 2),
                               (2, 1, 2),
                               (2, 2, 2),
                               (2, 0, 3),
                               (2, 1, 3),
                               (2, 2, 3),
                               (2, 3, 3),
                               (2, 0, 3),
                               (2, 1, 3),
                               (2, 2, 3)],
                              '5b92a58387f8dd15')}
LKEY_CASES = {'default': (True, None), 'nogaps': (False, None), 'cdn': (True, '0.0.14')}
LKEY_GOLD = {
    'default': ('{"cell":2,"dem":[5,15,"mt:0.0.13","3e33e9db32df24e0"],"gaps":true,"lz":2,"native":[102,107],"params":{'
         '"APPROACH_END_TOL_M":1.0,"APPROACH_MIN_DEV_M":0.5,"APPROACH_REJOIN_M":0.3,"BOX_STEP_M":40.0,"CLIP_PAD_'
         'M":60.0,"DATUM_MAX_MAD_M":2.0,"DATUM_MIN_PTS":50,"DEM_ZOOM":15,"LIDAR_DATASETS":2,"LIDAR_DENSITY":0.5,'
         '"LIDAR_GAP_END_TOL_M":1.5,"LIDAR_GAP_MIN_M":8.0,"LIDAR_GAP_MISS":1,"LIDAR_GAP_RISE_M":3.0,"LIDAR_MAX_D'
         'EPTH":14,"LIDAR_MAX_GRADE":0.1,"LIDAR_NODES_MAX":160,"LIDAR_PAD_M":2.0,"LIDAR_STEP_M":4.0,"MASK_M":8.0'
         '},"roadz":3}',
         'a2898385ccf2792ab709c9bb093fad80e831222f101607ea7cecb5d5f89f8b5c'),
    'nogaps': ('{"cell":2,"dem":[5,15,"mt:0.0.13","3e33e9db32df24e0"],"gaps":false,"lz":2,"native":[102,107],"params":'
         '{"APPROACH_END_TOL_M":1.0,"APPROACH_MIN_DEV_M":0.5,"APPROACH_REJOIN_M":0.3,"BOX_STEP_M":40.0,"CLIP_PAD'
         '_M":60.0,"DATUM_MAX_MAD_M":2.0,"DATUM_MIN_PTS":50,"DEM_ZOOM":15,"LIDAR_DATASETS":2,"LIDAR_DENSITY":0.5'
         ',"LIDAR_GAP_END_TOL_M":1.5,"LIDAR_GAP_MIN_M":8.0,"LIDAR_GAP_MISS":1,"LIDAR_GAP_RISE_M":3.0,"LIDAR_MAX_'
         'DEPTH":14,"LIDAR_MAX_GRADE":0.1,"LIDAR_NODES_MAX":160,"LIDAR_PAD_M":2.0,"LIDAR_STEP_M":4.0,"MASK_M":8.'
         '0},"roadz":3}',
         '978d24575530506adcc33ada61f7612b56b52737d6fdf1ee81aa088294b99636'),
    'cdn': ('{"cell":2,"dem":[5,15,"mt:0.0.14","20be3e5734152f9a"],"gaps":true,"lz":2,"native":[102,107],"params":{'
         '"APPROACH_END_TOL_M":1.0,"APPROACH_MIN_DEV_M":0.5,"APPROACH_REJOIN_M":0.3,"BOX_STEP_M":40.0,"CLIP_PAD_'
         'M":60.0,"DATUM_MAX_MAD_M":2.0,"DATUM_MIN_PTS":50,"DEM_ZOOM":15,"LIDAR_DATASETS":2,"LIDAR_DENSITY":0.5,'
         '"LIDAR_GAP_END_TOL_M":1.5,"LIDAR_GAP_MIN_M":8.0,"LIDAR_GAP_MISS":1,"LIDAR_GAP_RISE_M":3.0,"LIDAR_MAX_D'
         'EPTH":14,"LIDAR_MAX_GRADE":0.1,"LIDAR_NODES_MAX":160,"LIDAR_PAD_M":2.0,"LIDAR_STEP_M":4.0,"MASK_M":8.0'
         '},"roadz":3}',
         'f3d284e15d660f8aa6f0db72eab984108430382e685d49acefce251e21a56467'),
}


@unittest.skipUnless(HAVE, "earthfast too old for the decision digests")
class CanonicalVectorsTest(unittest.TestCase):
    def test_vectors(self):
        """-0.0, float repr (1e16, 1e-7, 5e-324, max, 0.1 + 0.2, 2.0), big ints, bool vs int, empty containers,
        tuple vs list, escapes (non-ASCII, astral, lone and paired surrogates, controls), key order (code points)."""
        for v, want in CANON_GOLD:
            with self.subTest(v=ascii(v)):
                self.assertEqual(decisions.canonical(v), want.encode("ascii"))


@unittest.skipUnless(HAVE, "earthfast too old for the decision slices")
class ShardSliceBoundaryTest(unittest.TestCase):
    def test_pad_edges(self):
        """Nodes exactly on lon0 - pad / lon1 + pad / lat0 - pad / lat1 + pad are in, one ulp outside out; mid-cell,
        across the date line (x 0 and 2^z - 1), the polar rows (y 0 and 2^z - 1), at 0/0 and at z3; 63 and 64 nodes."""
        for name, cell in SLICE_CELLS.items():
            b = BOUNDARY_NODES[name]
            for total in (0, 63, 64):
                with self.subTest(cell=name, nodes=total):
                    nodes = b + fillers(total - len(b)) if total else list(b)
                    self.assertEqual(rails_only(cell, nodes), PAD_GOLD[(name, total)])
            with self.subTest(cell=name, part="one ulp outside"):
                empty = rails_only(cell, [])
                self.assertEqual(rails_only(cell, b[6:10]), empty)
                self.assertEqual(rails_only(cell, b[6:10] + fillers(60)), empty)

    def test_edge_nodes(self):
        """-0.0 / 0.0 / 0 / False coordinates and their sort order, nodes across the date line, past the 85.05 clamp
        and the poles, z0, the node sort key (escapes, mixed keys, types)."""
        for name, (cell, nodes) in EDGE_NODES.items():
            for total in (0, 63, 64):
                with self.subTest(case=name, nodes=total):
                    ns = nodes + fillers(total - len(nodes)) if total else list(nodes)
                    self.assertEqual(outcome(cell, ns), EDGE_GOLD[(name, total)])

    def test_malformed_both_sides_of_the_index(self):
        """63 nodes (no index: the filter reads every node) vs 64 (the index skips what float() refuses, int(nan) /
        int(inf) raise): the same malformed node gives the base's digest or error on each side."""
        for name, (cell, nodes) in MALFORMED.items():
            for total in (63, 64):
                with self.subTest(case=name, nodes=total):
                    self.assertEqual(outcome(cell, nodes + fillers(total - len(nodes))), MALFORMED_GOLD[(name, total)])

    def test_rings_and_dep_digests(self):
        """ring at the date line, the poles, z0 (x wraps onto itself), z1; dep_digest of each (reversed input)."""
        for (cell, r), (cells, dep) in RING_GOLD.items():
            with self.subTest(cell=cell, r=r):
                ring = decisions.ring(cell, r)
                self.assertEqual([tuple(c) for c in ring], cells)
                slices = [(c, "%032x" % (i * 104729 + 1)) for i, c in enumerate(ring)][::-1]
                self.assertEqual(decisions.dep_digest(slices), dep)


@unittest.skipUnless(HAVE, "earthfast too old for the decision digests")
class LidarzKeyParityTest(unittest.TestCase):
    def test_lkey_doc_bytes_and_lkey(self):
        """lidarz.lkey_doc()'s canonical bytes and lkey as the base made them (the lkey stays a gate: a change of its
        inputs must change these literals on purpose, every lidarz record is then missed)."""
        import lidarz
        import mtrelease
        import roads
        self.assertEqual(LKEY_GOLD["default"][1][:32], LKEY)
        for name, (gaps, cdn) in LKEY_CASES.items():
            doc, full = LKEY_GOLD[name]
            with self.subTest(case=name), mock.patch.object(roads, "LIDAR_GAPS_ON", gaps), \
                    mock.patch.object(mtrelease, "MT_CDN_RELEASE", cdn):
                self.assertEqual(decisions.canonical(lidarz.lkey_doc()), doc.encode("ascii"))
                h, d = lidarz.lkey()
                self.assertEqual((h, d.hex()), (full[:32], full))


# --- review r1 vectors (Codex diff review P2 a/b/c): what the base read, in its order -----------------------------------
# The inputs sit between the two P2-INPUTS markers; scratch/vectors/gen_p2.py execs that very text on the BASE server
# tree (git archive da48d6fe3 server) and printed P2_GOLD / P2_CANON_GOLD / P2_ORDER_GOLD below. Never regenerate them
# to clear a difference.
# P2-INPUTS-BEGIN
P2X, P2Y = -76.585, 39.275          # (inside CELL)


def deep(n, leaf=0):
    """A list nested n deep (past decslice's 900: Python 3.14 itself writes tens of thousands)."""
    v = leaf
    for _ in range(n):
        v = [v]
    return v


P2_NODES = {
    # (a) nodes that are not lists: nd[1] of a dict raises KeyError (the index's try lets it through), of a str a
    # one-character str, of an int / None TypeError
    "dict": [{}], "dictkeys": [{"1": P2X, "2": P2Y}], "str": ["157"], "strshort": ["x"], "int": [5], "none": [None],
    "dict_after_inf": [[1, INF, P2Y], {}], "inf_after_dict": [{}, [1, INF, P2Y]],
    "dict_after_short": [[1], {}], "dict_after_far": [[2, 100.0, 10.0], {}],
    # (b) coordinates as str: Python's float() (Unicode digits, underscores, spaces, words), then `<=` refuses a str
    "uni_far": [[1, "１２", P2Y]], "under_far": [[1, "1_0", P2Y]], "space_far": [[1, " 5 ", P2Y]],
    "strnan": [[1, "nan", P2Y]], "strinf": [[1, "inf", P2Y]], "strneginf": [[1, "-Infinity", P2Y]],
    "uni_in": [[1, "-７６.５８５", "３９.２７５"]], "arabic_in": [[1, "-٧٦.٥٨٥", "٣٩.٢٧٥"]],
    "under_in": [[1, "-7_6.585", "39.27_5"]], "space_in": [[1, " -76.585\n", " 39.275 "]],
    "uni_lat_nan": [[1, P2X, "ｎａｎ"]], "bad_under": [[1, "1__0", P2Y]], "biglon": [[1, 10 ** 400, P2Y]],
    "biglat_in": [[1, P2X, -(10 ** 400)]],
    # (c) payloads the base never read, and the order of the errors
    "deep_far": [[2, 100.0, 10.0, deep(1000)]], "deep_in_850": [[1, P2X, P2Y, deep(850)]],
    "badcoord_then_deep": [[1, "x", P2Y], [2, 100.0, 10.0, {"t": deep(1000)}]],
    "nan_then_badcoord": [[1, P2X, P2Y, NAN], [2, "-76.585", P2Y]],
    "deep_in_then_badcoord": [[1, P2X, P2Y, deep(1000)], [2, "x", P2Y]],
    "deep_far_then_dict": [[2, 100.0, 10.0, deep(1000)], {}],
    "nan_and_bigint_payload": [[1, P2X, P2Y, {"b": 10 ** 5000, "a": NAN}]],
}
P2_CANON = {"nan_before_deep": {"b": deep(1000), "a": NAN}, "set_before_bigint": {"b": 10 ** 5000, "a": {1, 2}},
            "bigint_before_set": {"a": 10 ** 5000, "b": {1, 2}}, "nan_then_deep": [NAN, deep(1000)]}


def p2_order(decisions, name):
    """(the calls slice_digest made, in order; its digest, None or error type) of scenario name: the I/O order and
    the first error kept (dedecks, osmtags, rails fetched and sliced, then lanes; each None stops it)."""
    import threading
    from unittest import mock
    calls = []
    good = {"ways": {"101": {"lanes": "2"}}, "nodes": [[1, P2X, P2Y, {"k": "v"}]]}
    bad = {"ways": {}, "nodes": [[1, P2X, P2Y], {}]}
    bad64 = {"ways": {}, "nodes": [[1, P2X, P2Y], {}] + [[1000 + i, 100.0 + i, 10.0] for i in range(62)]}
    badtype = {"ways": {}, "nodes": [[1, P2X, "39.275"]]}

    class Src:
        def __init__(self, tag, sh, built="b1"):
            self.tag, self.sh, self.built = tag, sh, built
            self.lock = threading.Lock()
            self.shards = {(4706 >> 7, 6245 >> 7): sh}

        def known(self):
            calls.append((self.tag, "known"))
            return self.built

        def cip_pin(self, network=True):
            if not network:             # (tq557: fetch=False asks the pin offline, not known())
                calls.append((self.tag, "cip_pin", False))
                return ("reader", None) if self.built is None else (None, None)
            return None, None

        def cip_read(self, key):
            return False

        def join_record(self, key):
            return 0, None

        def of_cell_route(self, key, route=None):
            calls.append((self.tag, "of_cell", key.z, key.x, key.y))
            return self.sh, "weekly"

    class Osm:
        def __init__(self, d):
            self.d = d

        def cell_slice(self, key, fetch=True):
            calls.append(("osmtags", key.z, key.x, key.y, fetch))
            return self.d

    def ident(network=True):
        calls.append(("dedecks", network))
        return None if name == "dedecks_none" else "b-2026"

    rails, lanes, osm, fetch = good, good, "d1", True
    if name == "osm_none":
        osm = None
    if name == "rails_none":
        rails = None
    if name == "rails_bad_before_lanes":
        rails = bad
    if name == "rails_bad_index":
        rails = bad64
    if name == "lanes_bad":
        lanes = badtype
    if name.startswith("fetch_false"):
        fetch = False
    srcs = {"rails": Src("rails", rails, None if name == "fetch_false_unknown" else "b1"), "lanes": Src("lanes", lanes),
            "osmtags": Osm(osm)}
    try:
        with mock.patch("roadz.de_cell", return_value=True), mock.patch("dedom.identity", side_effect=ident):
            got = decisions.slice_digest(srcs, (14, 4706, 6245), ["101"], fetch=fetch)
    except Exception as e:      # noqa: BLE001 (the type is the vector)
        got = type(e).__name__
    return calls, got


P2_ORDER = ("all_ok", "dedecks_none", "osm_none", "rails_none", "rails_bad_before_lanes", "rails_bad_index",
            "lanes_bad", "fetch_false", "fetch_false_unknown")
# P2-INPUTS-END
P2_GOLD = {('dict', 63): 'KeyError',
           ('dict', 64): 'KeyError',
           ('dictkeys', 63): 'KeyError',
           ('dictkeys', 64): 'KeyError',
           ('str', 63): 'TypeError',
           ('str', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('strshort', 63): 'IndexError',
           ('strshort', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('int', 63): 'TypeError',
           ('int', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('none', 63): 'TypeError',
           ('none', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('dict_after_inf', 63): 'KeyError',
           ('dict_after_inf', 64): 'OverflowError',
           ('inf_after_dict', 63): 'KeyError',
           ('inf_after_dict', 64): 'KeyError',
           ('dict_after_short', 63): 'IndexError',
           ('dict_after_short', 64): 'KeyError',
           ('dict_after_far', 63): 'KeyError',
           ('dict_after_far', 64): 'KeyError',
           ('uni_far', 63): 'TypeError',
           ('uni_far', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('under_far', 63): 'TypeError',
           ('under_far', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('space_far', 63): 'TypeError',
           ('space_far', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('strnan', 63): 'TypeError',
           ('strnan', 64): 'ValueError',
           ('strinf', 63): 'TypeError',
           ('strinf', 64): 'OverflowError',
           ('strneginf', 63): 'TypeError',
           ('strneginf', 64): 'OverflowError',
           ('uni_in', 63): 'TypeError',
           ('uni_in', 64): 'TypeError',
           ('arabic_in', 63): 'TypeError',
           ('arabic_in', 64): 'TypeError',
           ('under_in', 63): 'TypeError',
           ('under_in', 64): 'TypeError',
           ('space_in', 63): 'TypeError',
           ('space_in', 64): 'TypeError',
           ('uni_lat_nan', 63): 'TypeError',
           ('uni_lat_nan', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('bad_under', 63): 'TypeError',
           ('bad_under', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('biglon', 63): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('biglon', 64): 'OverflowError',
           ('biglat_in', 63): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('biglat_in', 64): 'OverflowError',
           ('deep_far', 63): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('deep_far', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('deep_in_850', 63): 'd848862b6cf104bf3b55637e45edc286',
           ('deep_in_850', 64): 'd848862b6cf104bf3b55637e45edc286',
           ('badcoord_then_deep', 63): 'TypeError',
           ('badcoord_then_deep', 64): '57b753cffe2cb931ce93ed5d1d0331fa',
           ('nan_then_badcoord', 63): 'TypeError',
           ('nan_then_badcoord', 64): 'TypeError',
           ('deep_in_then_badcoord', 63): 'TypeError',
           ('deep_in_then_badcoord', 64): '4b8e4c02997318e386fd8b5fbe156a3c',
           ('deep_far_then_dict', 63): 'KeyError',
           ('deep_far_then_dict', 64): 'KeyError',
           ('nan_and_bigint_payload', 63): 'ValueError',
           ('nan_and_bigint_payload', 64): 'ValueError'}
P2_CANON_GOLD = {'nan_before_deep': 'ValueError',
                 'set_before_bigint': 'TypeError',
                 'bigint_before_set': 'ValueError',
                 'nan_then_deep': 'ValueError'}
P2_ORDER_GOLD = {'all_ok': ([('dedecks', True),
                             ('osmtags', 14, 4706, 6245, True),
                             ('rails', 'of_cell', 14, 4706, 6245),
                             ('lanes', 'of_cell', 14, 4706, 6245)],
                            'c33df23df0a2c51e9064a6a801a7f6ec'),
                 'dedecks_none': ([('dedecks', True)], None),
                 'osm_none': ([('dedecks', True), ('osmtags', 14, 4706, 6245, True)], None),
                 'rails_none': ([('dedecks', True),
                                 ('osmtags', 14, 4706, 6245, True),
                                 ('rails', 'of_cell', 14, 4706, 6245)],
                                None),
                 'rails_bad_before_lanes': ([('dedecks', True),
                                             ('osmtags', 14, 4706, 6245, True),
                                             ('rails', 'of_cell', 14, 4706, 6245)],
                                            'KeyError'),
                 'rails_bad_index': ([('dedecks', True),
                                      ('osmtags', 14, 4706, 6245, True),
                                      ('rails', 'of_cell', 14, 4706, 6245)],
                                     'KeyError'),
                 'lanes_bad': ([('dedecks', True),
                                ('osmtags', 14, 4706, 6245, True),
                                ('rails', 'of_cell', 14, 4706, 6245),
                                ('lanes', 'of_cell', 14, 4706, 6245)],
                               'TypeError'),
                 'fetch_false': ([('dedecks', False),
                                  ('osmtags', 14, 4706, 6245, False),
                                  ('rails', 'cip_pin', False),
                                  ('lanes', 'cip_pin', False)],
                                 'c33df23df0a2c51e9064a6a801a7f6ec'),
                 'fetch_false_unknown': ([('dedecks', False), ('osmtags', 14, 4706, 6245, False),
                                                          ('rails', 'cip_pin', False)],
                                         None)}


@unittest.skipUnless(HAVE, "earthfast too old for the decision slices")
class ReviewR1Test(unittest.TestCase):
    """Codex diff review r1: what the base read of malformed shards, and in its order (63 nodes: no index; 64: the
    index). Needs the module built with these fixes (the 703 trial binary of 2026-12-17 predates them)."""
    def test_nodes_not_lists(self):
        """(P2-a) a dict node raises KeyError on both sides of the index (the index's try does not catch it); a str /
        int / None node: the filter's error under 64 nodes, skipped by the index at 64; the first error in order."""
        self._nodes(("dict", "dictkeys", "str", "strshort", "int", "none", "dict_after_inf", "inf_after_dict",
                     "dict_after_short", "dict_after_far"))

    def test_str_coordinates(self):
        """(P2-b) Python's float(): Unicode digits, underscores, spaces, "nan" / "inf" words, a too-big int; `<=`
        then refuses a str in the cell's bucket."""
        self._nodes(("uni_far", "under_far", "space_far", "strnan", "strinf", "strneginf", "uni_in", "arabic_in",
                     "under_in", "space_in", "uni_lat_nan", "bad_under", "biglon", "biglat_in"))

    def test_payloads_read_and_error_order(self):
        """(P2-c) a payload the base never read (deep, far) does not raise; every node is filtered before any sort
        key; canonical's errors in sorted-key order (a NaN before a too-deep or too-long value)."""
        self._nodes(("deep_far", "deep_in_850", "badcoord_then_deep", "nan_then_badcoord", "deep_in_then_badcoord",
                     "deep_far_then_dict", "nan_and_bigint_payload"))
        for name, v in P2_CANON.items():
            with self.subTest(canonical=name):
                try:
                    got = decisions.canonical(v).decode("ascii")
                except Exception as e:      # noqa: BLE001 (the type is the vector)
                    got = type(e).__name__
                self.assertEqual(got, P2_CANON_GOLD[name])

    def test_io_order(self):
        """(P3) slice_digest's lookups in the base's order and its first error / None: dedecks, osmtags, rails
        fetched and sliced (a malformed rail shard raises before lanes are fetched), lanes; fetch=False."""
        for name in P2_ORDER:
            with self.subTest(case=name):
                self.assertEqual(p2_order(decisions, name), P2_ORDER_GOLD[name])

    def _nodes(self, names):
        for name in names:
            for total in (63, 64):
                with self.subTest(case=name, nodes=total):
                    nodes = P2_NODES[name]
                    want = P2_GOLD[(name, total)]
                    if NEED and (name, total) in P2_NARROWED:
                        self.assertNotEqual(P2_NARROWED[(name, total)], want)   # (a difference, stated)
                        want = P2_NARROWED[(name, total)]
                    self.assertEqual(outcome(CELL, nodes + fillers(total - len(nodes))), want)


# The port's DOCUMENTED narrowing (decslice_core.rs MAX_DEPTH 900; PORT-REPORT "Review r2"): a node KEPT in the cell
# whose data nests past 900 raises RecursionError, where the base Python wrote it (its limit is its C stack's: tens of
# thousands deep on Linux, less on a Windows thread, so no exact limit exists to copy). Shard nodes are
# [id, lon, lat, flat tags] (3 deep) as the weekly builders write them; only a corrupt or forged shard reaches this.
# Every other case (an unread deep node, 850 deep, the error order) is the base's own.
P2_NARROWED = {("deep_in_then_badcoord", 64): "RecursionError"}


if __name__ == "__main__":
    unittest.main()
