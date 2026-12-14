"""tq410: the road facts read no bus station state. A station's drive lanes were widened and paved by a process-global
set (busstations.PASSAGE_IDS, filled by the road jobs' finds in job order) through roads._passage_widths and a branch of
roads._map_surface_value, so bridge ranges, plans, paint, tapers, corners and the trees' deck clearing that were kept
under one key differed by which station tile a process built first. The set and its widths were deleted; this guard
fails if one of those station-widening APIs comes back in the code that makes or keeps products. (It names them alone:
`passages=` in general stays legal, e.g. buildings.road_clearance's open-tunnel clearance.)"""
import inspect
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, ".."))

DELETED = ("PASSAGE_IDS", "PASSAGE_W_ONEWAY_M", "PASSAGE_W_TWOWAY_M", "_passage_widths")
SCANNED = ("server", "tools", "native")
SKIP_DIRS = {"tests", "target", ".git", "node_modules", "__pycache__"}


class StationFreeRoadsGuardTest(unittest.TestCase):
    def test_the_deleted_station_widening_apis_stay_deleted(self):
        pat = re.compile(r"\b(" + "|".join(map(re.escape, DELETED)) + r")\b")
        hits = []
        for top in SCANNED:
            for d, dirs, files in os.walk(os.path.join(ROOT, top)):
                dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
                for name in sorted(files):
                    if not name.endswith((".py", ".rs", ".lua")):
                        continue
                    path = os.path.join(d, name)
                    with open(path, encoding="utf-8", errors="replace") as fh:
                        for n, line in enumerate(fh, 1):
                            if pat.search(line):
                                hits.append(f"{os.path.relpath(path, ROOT)}:{n}: {line.strip()[:120]}")
        self.assertEqual(hits, [], "station state is back in the road facts (tq410)")

    def test_no_passages_argument_on_the_road_specs_and_corners(self):
        import busstations
        import roadcorners
        import roads
        for fn in (roads.road_specs, roads._road_specs_kept, roadcorners._entry, roadcorners.pads):
            self.assertNotIn("passages", inspect.signature(fn).parameters, fn.__qualname__)
        for name in DELETED:
            self.assertFalse(hasattr(busstations, name) or hasattr(roads, name), name)


if __name__ == "__main__":
    unittest.main()
