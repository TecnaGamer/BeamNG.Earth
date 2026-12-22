"""The pinned Overture release's STAC index ships with the app (overture.BUNDLED, tools/build_stac_index.py): the files
of a box come without a request (stac.overturemaps.org was down for an hour on 2026-10-26, GitHub #357)."""
import glob
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import overture  # noqa: E402


class NoNetwork:
    def get(self, url, kind="demand", **kw):
        raise AssertionError(f"no request expected: {url}")


class BundleTest(unittest.TestCase):
    def test_edge_matches_order_and_mirror_lists_survive_repeated_queries(self):
        with tempfile.TemporaryDirectory() as raw:
            idx = overture.StacIndex("fixture", raw, NoNetwork())
            rows = [["a", [0, 0, 1, 1], ["first", "second"], "8"],
                    ["b", [1, 1, 2, 2], ["third"], 15],
                    ["a", [1, 1, 1, 1], ["fourth"], 2],
                    ["c", [1.0000000000000002, 1, 2, 2], ["far"], 1]]
            idx._bundled = {"test/items": {"files": rows}}
            hits = idx.files("test", "items", (1, 1, 1, 1))
            self.assertEqual(hits, [("a", ["first", "second"], 8), ("b", ["third"], 15),
                                    ("a", ["fourth"], 2)])
            hits[0][1].clear()
            self.assertEqual(idx.files("test", "items", (0, 0, 0, 0)), [("a", ["first", "second"], 8)])
            self.assertEqual(idx.collection("test", "items")["rows"], rows)
            self.assertEqual(set(idx.collection("test", "items")), {"items", "bboxes", "license", "rows"})

    def test_clearing_collections_replaces_the_native_boxes(self):
        with tempfile.TemporaryDirectory() as raw:
            idx = overture.StacIndex("fixture", raw, NoNetwork())
            idx._bundled = {"test/items": {"files": [["a", [0, 0, 1, 1], ["url"], 3]]}}
            self.assertEqual(idx.files("test", "items", (0, 0, 1, 1)), [("a", ["url"], 3)])
            idx._bundled = {"test/items": {"files": [["b", [4, 4, 5, 5], ["other"], 7]]}}
            idx._coll.clear()
            self.assertEqual(idx.files("test", "items", (0, 0, 1, 1)), [])
            self.assertEqual(idx.files("test", "items", (5, 5, 6, 6)), [("b", ["other"], 7)])

    def test_bundle_rows_preserve_world_coverage_order_and_float_boxes(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as raw, patch.object(overture, "_stac_pairs", return_value=[("test", "items")]):
            idx = overture.StacIndex("fixture", raw, NoNetwork())
            idx._bundled = {"test/items": {"license": "fixture", "files": [["one", [0, -1, 1, 0], ["url"], 7]]}}
            result = overture.bundle_rows(idx)
            self.assertEqual(result, idx._bundled)
            self.assertTrue(all(type(v) is float for v in result["test/items"]["files"][0][1]))
            self.assertTrue(overture.bundle_complete(result))
            self.assertFalse(overture.bundle_complete({"test/missing": {}}))

    def test_every_layer_without_a_request(self):
        self.assertTrue(os.path.exists(overture.BUNDLED.format(release=overture.RELEASE)),
                        "run tools/build_stac_index.py after a release bump")
        with tempfile.TemporaryDirectory() as raw:
            idx = overture.StacIndex(overture.RELEASE, raw, NoNetwork())
            for v in overture.LAYERS.values():
                got = idx.files(v["theme"], v["type"], (-76.7, 39.2, -76.5, 39.4))    # Baltimore
                self.assertTrue(got, v["type"])
                for name, urls, size in got:
                    self.assertTrue(name.endswith(".parquet") and urls[0].endswith(name) and size > 0)

    def test_every_shipped_bundle_is_whole(self):
        """A bundle of a release other than the pinned one (the data build's code_ref carries the next release's: the CI
        shards cannot fetch the 13 collections and their items, stac.overturemaps.org answers HTTP 429): it reads as its
        own release and holds every collection the build asks for, each with files that serve a box without a request."""
        here = os.path.dirname(os.path.abspath(overture.__file__))
        got = sorted(glob.glob(os.path.join(here, "overture_stac_*.json.gz")))
        self.assertIn(overture.BUNDLED.format(release=overture.RELEASE), got)
        pairs = overture._stac_pairs()
        for path in got:
            release = re.fullmatch(r"overture_stac_(\d{4}-\d{2}-\d{2}\.\d+)\.json\.gz", os.path.basename(path)).group(1)
            b = overture.overturepick.read_bundle(path, release)
            self.assertTrue(b, path)
            for theme, typ in pairs:
                self.assertTrue(b.get(f"{theme}/{typ}", {}).get("files"), f"{release} {theme}/{typ}")
            with tempfile.TemporaryDirectory() as raw:
                idx = overture.StacIndex(release, raw, NoNetwork())
                for theme, typ in pairs:
                    got = idx.files(theme, typ, (-76.7, 39.2, -76.5, 39.4))
                    self.assertTrue(got, (release, theme, typ))
                    for name, urls, size in got:
                        self.assertTrue(name.endswith(".parquet") and urls[0].endswith(name) and size > 0, (release, typ))

    def test_another_release_falls_back_to_the_network(self):
        with tempfile.TemporaryDirectory() as raw:
            idx = overture.StacIndex("1999-01-01.0", raw, NoNetwork())
            with self.assertRaises(AssertionError):
                idx.files("buildings", "building", (-76.7, 39.2, -76.5, 39.4))

    def test_the_app_packs_every_bundle_from_the_pinned_release_on(self):
        """tools/build_app.py ships the pinned release's file list and every newer one in the tree, so a player the switch
        file moves to the newer release reads it from the shipped file (overture._bundle), not a walk of STAC's items."""
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        import build_app
        names = [os.path.basename(f) for f in build_app._stac_bundles()]
        self.assertIn(f"overture_stac_{overture.RELEASE}.json.gz", names)
        here = os.path.dirname(os.path.abspath(overture.__file__))
        newer = [os.path.basename(f) for f in glob.glob(os.path.join(here, "overture_stac_*.json.gz"))
                 if tuple(map(int, re.split(r"[-.]", re.search(r"(\d{4}-\d{2}-\d{2}\.\d+)", f).group(1))))
                 >= tuple(map(int, re.split(r"[-.]", overture.RELEASE)))]
        self.assertEqual(sorted(names), sorted(newer))


if __name__ == "__main__":
    unittest.main()
