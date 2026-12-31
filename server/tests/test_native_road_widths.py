"""The Python-free world server's copies of the road rules' tables (native/world-server/src/terrain/roads: the widths in
dimensions.rs, the words, limits and places beside it) have the Python server's values. Change both together. Nothing of
the native server is built or run here: its tables are read from the source."""
import math
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

import europeinfra  # noqa: E402
import roads  # noqa: E402
import sweden  # noqa: E402

SOURCE = "native/world-server/src/terrain/roads/dimensions.rs"
NAN = float("nan")
# the native name of each constant (earthfast's WidthRules has the same fields)
NAMES = {"lane_w_default": "LANE_W_DEFAULT", "link_shoulder": "LINK_SHOULDER_M", "link_lane": "LINK_LANE_M",
         "shoulder": "SHOULDER_M", "shoulder_wide": "SHOULDER_WIDE_M", "shoulder_wide_lanes": "SHOULDER_WIDE_LANES",
         "parking": "PARKING_M", "motorway_rural": "MOTORWAY_RURAL_M", "edge_strip": "EDGE_STRIP_M",
         "ring_lane": "RING_LANE_M", "ring_extra_lane": "RING_EXTRA_LANE_M", "ring_small_r": "RING_SMALL_R_M",
         "ring_small_per": "RING_SMALL_PER_M", "ring_small_max": "RING_SMALL_MAX_M",
         "dual_min_median": "DUAL_MIN_MEDIAN_M", "dual_min_w": "DUAL_MIN_W", "urban_median": "URBAN_MEDIAN_M",
         "urban_median_gap": "URBAN_MEDIAN_GAP_M", "urban_dual_max_w": "URBAN_DUAL_MAX_W",
         "ramp_deg": "RAMP_JOIN_DEG", "deck_oneway": "ONEWAY_DECK_M", "deck_tertiary": "ONEWAY_DECK_TERTIARY_M"}
REGIONS = {"other": "Other", "US": "Us", "JP": "Japan"}


def same(a, b):
    return len(a) == len(b) and all(x == y or (math.isnan(x) and math.isnan(y)) for x, y in zip(a, b))


class NativeRoadWidthsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = (ROOT / SOURCE).read_text(encoding="utf-8")
        text = re.sub(r"//[^\n]*", "", text)
        cls.consts = {k: float(v) for k, v in re.findall(r"const (\w+): f64 = ([\d.e-]+);", text)}
        cls.classes = re.search(r"const CLASSES: [^=]*= \[(.*?)\n\];", text, re.S)[1]
        cls.measured = re.search(r"const MEASURED: [^=]*= \[(.*?)\n\];", text, re.S)[1]
        cls.rules = re.search(r"let rules = WidthRules \{(.*?)\n        \};", text, re.S)[1]
        cls.sets = re.search(r"fn sets\(.*?match class \{(.*?)_ => 0", text, re.S)[1]
        cls.parks = re.search(r"fn parks\(.*?matches!\((.*?)\)\n", text, re.S)[1]

    def numbers(self, text):
        return [NAN if t == "NONE" else self.consts[t] if t in self.consts else float(t)
                for t in re.findall(r"[^\s,\[\]()]+", text)]

    def test_classes(self):
        native = {name: self.numbers(rest) for name, rest in re.findall(r'\(\s*"(\w+)",([^()]*)\)', self.classes)}
        python = {name: [style[0]] + [d.get(name, NAN) for d in (
            roads.ONEWAY_STYLE, roads.LANE_W, roads.URBAN_ARTERIAL, roads.EDGE_STRIP_CLASS_M)]
                  for name, style in roads.STYLE.items()}
        self.assertEqual(set(native), set(python))
        for name, row in python.items():
            self.assertTrue(same(native[name], row), f"{name}: {SOURCE} has {native[name]}, roads.py {row}")

    def test_measured_widths(self):
        native = {(region, name): self.numbers(rest) for region, name, rest in
                  re.findall(r'\(\s*Region::(\w+),\s*"(\w+)",([^()]*)\)', self.measured)}
        python = {(REGIONS[region], name): [NAN if v is None else v for v in row]
                  for region, table in roads.WIDTH_TABLE.items() for name, row in table.items()}
        self.assertEqual(set(native), set(python))
        for key, row in python.items():
            self.assertTrue(same(native[key], row), f"{key}: {SOURCE} has {native[key]}, roads.py {row}")

    def test_the_other_constants(self):
        native = {k: self.numbers(v)[0] for k, v in re.findall(r"(\w+): ([\w.-]+),", self.rules) if k in NAMES}
        self.assertEqual(native, {k: float(getattr(roads, name)) for k, name in NAMES.items()})
        links = re.search(r"link_m: vec!\[(.*?)\]", self.rules)[1]
        self.assertEqual({int(k): float(v) for k, v in re.findall(r"\((\d+), ([\d.]+)\)", links)}, roads.LINK_M)
        other = re.search(r'other: row\(&\("",([^()]*)\)\)', self.rules)[1]
        self.assertTrue(same(self.numbers(other), [roads.STYLE["unknown"][0]] + [NAN] * 4))
        self.assertEqual(self.consts["PLATFORM_X"], roads.WIDTH_PLATFORM_X)
        self.assertEqual(set(re.findall(r'"(\w+)"', self.parks)), set(roads.PARKING_CLASSES))

    def test_class_sets(self):
        got = {"F_DUAL": set(), "F_MTN": set(), "F_SEG": set(), "F_SENS": set()}
        for names, flags in re.findall(r"([^,]+) => ([^,]+),", self.sets):
            for flag in flags.split("|"):
                got[flag.strip()] |= set(re.findall(r'"(\w+)"', names))
        self.assertEqual(got, {"F_DUAL": set(roads.DUAL_CLASSES), "F_MTN": set(roads.MOUNTAIN_CLASSES),
                               "F_SEG": set(roads.SE_GRAVEL_CLASSES), "F_SENS": set(roads.SE_NO_STRIPS)})

    def test_when_two_roads_are_a_pair(self):
        text = (ROOT / SOURCE).with_name("pairing.rs").read_text(encoding="utf-8")
        got = re.search(r"gap: \(([\d.]+), ([\d.]+)\),\s*share: ([\d.]+),\s*cos: libm::cos\((\d+)f64", text).groups()
        self.assertEqual([float(v) for v in got], [*roads.DUAL_GAP_M, roads.DUAL_SHARE, roads.DUAL_ANGLE_DEG])


class NativeRoadWordsTest(unittest.TestCase):
    def source(self, name):
        return re.sub(r"//[^\n]*", "", ((ROOT / SOURCE).parent / name).read_text(encoding="utf-8"))

    def words(self, text):
        return re.findall(r'"([^"]*)"', text)

    def test_surfaces(self):
        text = self.source("surfaces.rs")
        table = re.search(r"fn list\(.*?match token \{(.*?)_ => return None", text, re.S)[1]
        arms = re.findall(r"([^=>]*)=>\s*\{?\s*List::(\w+)", table)
        python = {"Paved": roads.PAVED, "Cobble": roads.COBBLE | roads.COBBLE_ALIASES, "Gravel": roads.GRAVEL,
                  "Unpaved": roads.UNPAVED}
        self.assertEqual([(name, sorted(self.words(names))) for names, name in arms],
                         [(name, sorted(words)) for name, words in python.items()])
        # (nothing else in the table: no guard, no other result)
        self.assertRegex(re.sub(r'"[^"]*"|\s', "", table), r"^(\|*=>\{?List::\w+[,}]?)+$")
        dirt = re.search(r'fn paved\(.*?class != Some\("(\w+)"\)', text, re.S)[1]
        self.assertEqual({dirt}, {c for c, style in roads.STYLE.items() if not style[1]})
        regional = re.search(r"const REGIONAL_CLASSES: [^=]*= \[(.*?)\];", text, re.S)[1]
        self.assertEqual(sorted(self.words(regional)), sorted(roads.REGIONAL_CLASSES))
        ground = re.findall(r"fn (\w+)\(&self, token: &str\) -> bool \{\s*matches!\(token, ([^)]*)\)",
                            self.source("surfaces/merged.rs"))
        self.assertEqual({name: set(self.words(v)) for name, v in ground},
                         {"rockish": set(roads.ROCKISH), "grassy": set(roads.GRASSY)})

    def test_the_words_both_servers_share(self):
        text = (ROOT / "native/earthfast/src/roadnet/words.rs").read_text(encoding="utf-8")
        code = {name: re.search(rf"pub fn {name}\(.*?\n\}}", text, re.S)[0] for name in ("sidewalk", "ring", "smooth")}
        sides = re.findall(r"is\(&\[(.*?)\]\) \{\s*Some\((\d)\)", code["sidewalk"])
        self.assertEqual({w: roads._SIDES_OF[int(k)] for names, k in sides for w in self.words(names)},
                         roads.SIDEWALK_TAG)
        self.assertEqual(set(self.words(code["ring"])), set(roads.RING_JUNCTIONS))
        self.assertEqual(set(self.words(code["smooth"])), set(roads.GOOD_SMOOTHNESS))

    def test_regional_limits(self):
        text = self.source("regional.rs")
        names = {"POOL_M": "REGIONAL_POOL_MIN_M", "US_TAGGED": "REGIONAL_US_TAGGED"}
        native = {k: float(v) for k, v in re.findall(r"const (\w+): f64 = ([\d.]+);", text)}
        self.assertEqual(native, {k: getattr(roads, name) for k, name in names.items()})
        native = {k: v for k, v in re.findall(r"(share|min_m|pool_m|min_roads): ([\w.]+),", text)}
        self.assertEqual([float(native["share"]), float(native["min_m"]), native["pool_m"], int(native["min_roads"])],
                         [roads.REGIONAL_SHARE, roads.REGIONAL_MIN_M, "POOL_M", roads.REGIONAL_MIN_ROADS])
        self.assertIn('r.class != "service"', text)
        self.assertEqual(roads.REGIONAL_CLASSES - roads.REGIONAL_SAMPLE_CLASSES, {"service"})

    def test_places(self):
        text = self.source("locations.rs")
        outline = re.search(r"const SWEDEN: [^=]*= &\[(.*?)\n\];", text, re.S)[1]
        native = [[float(x), float(y)] for x, y in re.findall(r"\[([^,\]]+), ([^,\]]+)\]", outline)]
        self.assertEqual(native, sweden.OUTLINE.tolist())
        # the quick test before it: nothing of the outline is past the box
        box = re.search(r"\(([\d.]+)\.\.=([\d.]+)\)\.contains\(&x\) \|\| !\(([\d.]+)\.\.=([\d.]+)\)", text).groups()
        (x0, y0), (x1, y1) = sweden.OUTLINE.min(axis=0), sweden.OUTLINE.max(axis=0)
        self.assertEqual([float(v) for v in box], [x0, x1, y0, y1])
        japan = re.search(r"const JAPAN: [^=]*= \(([^)]*)\);", text)[1]
        self.assertEqual(tuple(float(v) for v in japan.split(",")), roads.JAPAN_BOX)
        countries = re.search(r"const COUNTRIES: [^=]*= &\[(.*?)\];", self.source("europe.rs"), re.S)[1]
        self.assertEqual(self.words(countries), sorted(europeinfra.COUNTRIES))


if __name__ == "__main__":
    unittest.main()
