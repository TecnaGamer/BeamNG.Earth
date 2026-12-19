"""bnwtunit.py / tools/build_bnwt.py on a release with no bundled STAC index (tq557, 2026-12-16.0's base shards):
Overture's STAC items are numbered (base/water/00003/00003.json), never named after their parquet file, so the file's
box comes from what StacIndex.files recorded for the files it gave (the same box a bundle's rows hold); a file with no
box is a RuntimeError naming it and the release, never StopIteration (out of a pool worker, StopIteration ended the
builder's result loop silently and every chunk stopped at its first unit); a chunk that gives fewer results than it has
units fails the run. StacIndex.files' answer, requests and cache files are the same as before (the player's read path).

BNGE_BNWT_REAL=1 (with BNGE_BNWT_REAL_CACHE: a cache holding Overture 2026-11-18.0's base blocks; it downloads what
is missing): 6 base units of 2026-11-18.0 built from the bundled index and with the bundle off are the same bytes."""
import filecmp
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bnwt  # noqa: E402
import bnwtunit  # noqa: E402
import fast  # noqa: E402
import netfetch  # noqa: E402
import overture  # noqa: E402

HAVE = getattr(fast._ef, "VERSION", 0) >= bnwt.NATIVE
_spec = importlib.util.spec_from_file_location(
    "build_bnwt", str(Path(__file__).resolve().parents[2] / "tools" / "build_bnwt.py"))
build_bnwt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_bnwt)

NEW = "1999-01-01.0"            # (no index of it ships: StacIndex reads Overture's STAC)
S3 = f"overturemaps-us-west-2/release/{NEW}/theme=base/type=water"
# (name, box) of the water files, in the collection's order; the items are numbered, as Overture's are
FILES = [("part-00000-9e3d885f-0001-c000.zstd.parquet", [-10.0, 40.0, -5.0, 45.0]),
         ("part-00001-9e3d885f-0002-c000.zstd.parquet", [-6.0, 42.0, 2.5, 48.25]),
         ("part-00002-9e3d885f-0003-c000.zstd.parquet", [100.0, -10.0, 120.0, 5.0])]
BOUNDS = (-5.5, 42.5, -5.25, 42.75)      # (touches the first two files)


class Resp:
    def __init__(self, body):
        self.body = body


class NumberedStac:
    """Overture's STAC of an unbundled release: base/water's three items at .../00000/00000.json and so on."""

    def __init__(self):
        base = f"{overture.STAC_ROOT}/{NEW}/base/water"
        self.pages = {f"{base}/collection.json": {
            "license": "ODbL-1.0",
            "links": [{"rel": "item", "href": f"{base}/{i:05d}/{i:05d}.json"} for i in range(len(FILES))],
            "extent": {"spatial": {"bbox": [[-180.0, -90.0, 180.0, 90.0]] + [bb for _n, bb in FILES]}}}}
        for i, (name, _bb) in enumerate(FILES):
            self.pages[f"{base}/{i:05d}/{i:05d}.json"] = {"assets": {
                "aws": {"href": f"s3://{S3}/{name}", "file:size": 1000 + i},
                "azure": {"href": f"https://overturemapswestus2.blob.core.windows.net/release/{NEW}/{name}"}}}
        self.asked = []

    def get(self, url, kind="demand", **kw):
        self.asked.append(url)
        if url not in self.pages:
            raise netfetch.NotFound("404", url=url)
        return Resp(json.dumps(self.pages[url]).encode())


def tree(root):
    return sorted(os.path.relpath(os.path.join(d, f), root) for d, _s, fs in os.walk(root) for f in fs)


class StacFilesTest(unittest.TestCase):
    """(c) files() records each file's box by its name; its answer, its requests, its cache files and the collection's
    other fields are what they were (literal values: the same with the code before the fix)."""

    def test_unbundled_answer_unchanged_and_boxes_recorded(self):
        stac = NumberedStac()
        with tempfile.TemporaryDirectory() as raw:
            idx = overture.StacIndex(NEW, raw, stac)
            self.assertEqual(idx._bundled, {})
            got = idx.files("base", "water", BOUNDS)
            self.assertEqual(got, [
                (FILES[0][0], [f"s3://{S3}/{FILES[0][0]}",
                               f"https://overturemapswestus2.blob.core.windows.net/release/{NEW}/{FILES[0][0]}"], 1000),
                (FILES[1][0], [f"s3://{S3}/{FILES[1][0]}",
                               f"https://overturemapswestus2.blob.core.windows.net/release/{NEW}/{FILES[1][0]}"], 1001)])
            base = f"{overture.STAC_ROOT}/{NEW}/base/water"
            self.assertEqual(stac.asked, [f"{base}/collection.json", f"{base}/00000/00000.json",
                                          f"{base}/00001/00001.json"])
            self.assertEqual(tree(raw), [f"overture/{NEW}/stac/base/water/collection.json",
                                         f"overture/{NEW}/stac/base/water/items/00000.json",
                                         f"overture/{NEW}/stac/base/water/items/00001.json"])
            c = idx.collection("base", "water")
            self.assertEqual(c["items"], [f"{base}/{i:05d}/{i:05d}.json" for i in range(3)])
            self.assertEqual(c["bboxes"], [bb for _n, bb in FILES])
            self.assertEqual(c["license"], "ODbL-1.0")
            self.assertEqual(set(c) - {"boxes"}, {"items", "bboxes", "license"})
            self.assertEqual(c["boxes"], {FILES[0][0]: FILES[0][1], FILES[1][0]: FILES[1][1]})
            again = idx.files("base", "water", BOUNDS)
            self.assertEqual(again, got)
            self.assertEqual(len(stac.asked), 3, "the items read from the cache")
            self.assertEqual(idx.files("base", "water", (0.0, 0.0, 0.1, 0.1)), [])

    def test_boxes_are_the_bundle_s(self):
        """The boxes recorded for the whole world are the rows' a bundle of the release holds (bundle_rows)."""
        stac = NumberedStac()
        with tempfile.TemporaryDirectory() as raw, \
                mock.patch.object(overture, "_stac_pairs", return_value=[("base", "water")]):
            idx = overture.StacIndex(NEW, raw, stac)
            rows = overture.bundle_rows(idx)["base/water"]["files"]
            self.assertEqual({r[0]: r[1] for r in rows}, idx.collection("base", "water")["boxes"])
            self.assertEqual([r[0] for r in rows], [n for n, _bb in FILES])

    def test_bundled_release_untouched(self):
        """The shipped index: no request, the rows path, nothing added to its collection."""
        class NoNetwork:
            def get(self, url, kind="demand", **kw):
                raise AssertionError(url)
        with tempfile.TemporaryDirectory() as raw:
            idx = overture.StacIndex(overture.RELEASE, raw, NoNetwork())
            got = idx.files("base", "water", (-76.7, 39.2, -76.5, 39.4))
            self.assertTrue(got)
            c = idx.collection("base", "water")
            self.assertEqual(set(c), {"items", "bboxes", "license", "rows"})
            self.assertEqual(got, [(n, list(u), int(s)) for n, bb, u, s in c["rows"]
                                   if overture.intersects(bb, (-76.7, 39.2, -76.5, 39.4))])
            self.assertEqual(tree(raw), [])


class Reached(Exception):
    """unit_rows got past the files' boxes to its first query."""


class FakeCon:
    def execute(self, sql, *a):
        raise Reached(sql)

    def close(self):
        pass


class FakeReader:
    """What unit_rows asks of an overture.Reader, up to its first query; _plan gives rows of `planned` files."""

    def __init__(self, index, planned):
        self.index, self.planned, self._meta = index, planned, {}

    def _remote(self, theme, typ, name, urls, size):
        return (name, urls, size)

    def _connect(self, files, kind):
        return FakeCon(), None, []

    def _plan(self, con, proto, paths, files, spec, bounds, kind):
        overture._PLAN.present = None           # (as an unknown file's: tolerant keeps the spec; no earlier test's)
        rows = []
        for name in self.planned:
            path = f"{S3}/{name}"
            self._meta[path] = {0: {"first": 0, "bbox": {}}}
            rows.append((f"s3://{path}", 0, 9))
        return rows

    def _local_rows(self, con, layer, spec, rows, files, kind):
        return [f"/nonexistent/{i}.parquet" for i in range(len(rows))]


class UnitRowsBoxTest(unittest.TestCase):
    """(a) unit_rows on a release with no bundle."""

    def index(self, raw):
        idx = overture.StacIndex(NEW, raw, NumberedStac())
        self.assertNotIn("rows", idx.collection("base", "water"))
        return idx

    def test_each_file_s_box_found(self):
        with tempfile.TemporaryDirectory() as raw:
            rd = FakeReader(self.index(raw), [FILES[0][0], FILES[1][0]])
            with self.assertRaises(Reached):
                bnwtunit.unit_rows(rd, "water", BOUNDS)

    def test_file_without_a_box_names_it_and_the_release(self):
        stray = "part-00007-9e3d885f-0008-c000.zstd.parquet"
        with tempfile.TemporaryDirectory() as raw:
            rd = FakeReader(self.index(raw), [FILES[0][0], stray])
            with self.assertRaises(RuntimeError) as e:
                bnwtunit.unit_rows(rd, "water", BOUNDS)
            self.assertNotIsInstance(e.exception, (StopIteration, Reached))
            self.assertIn(stray, str(e.exception))
            self.assertIn(NEW, str(e.exception))


@unittest.skipUnless(HAVE, "native module older than bnwt.NATIVE")
class BuildFailsLoudTest(unittest.TestCase):
    """(b) a unit that raises StopIteration, or a chunk short of results, fails the build (never a silent short run)."""
    BBOX = "10.4151,46.5136,10.4809,46.5588"         # (4 zoom-13 units)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bnwt_stac_test_", dir=os.environ.get("BNGE_TEST_TMP"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def main(self, jobs=1):
        build_bnwt.main(["--archive", "base", "--bbox", self.BBOX, "--out", os.path.join(self.tmp, "o"), "--jobs",
                         str(jobs), "--cache-dir", self.tmp, "--unit-zoom", "13"])

    @staticmethod
    def cells(archive, unit, cells, raw_dir, release, check=0):
        return {(x, y): {ly: bnwt.empty(archive, ly) for ly in bnwt.ARCHIVES[archive]["layers"]} for _t, x, y in cells}

    def test_build_unit_turns_stop_iteration_into_an_error(self):
        def stop(*a, **kw):
            raise StopIteration
        with mock.patch.object(build_bnwt, "cell_layers", stop):
            with self.assertRaises(RuntimeError) as e:
                build_bnwt.build_unit(((13, 4337, 2895), [(0, 0, 1, 1)], "base", NEW, self.tmp, self.tmp, False,
                                       bnwt.LEVEL, 0))
        self.assertIn("(13, 4337, 2895)", str(e.exception))

    def test_a_unit_stopping_fails_the_run(self):
        seen = []

        def cells(archive, unit, cells, raw_dir, release, check=0):
            seen.append(unit)
            if len(seen) == 2:
                raise StopIteration
            return self.cells(archive, unit, cells, raw_dir, release, check)
        with mock.patch.object(build_bnwt, "cell_layers", cells):
            with self.assertRaises(RuntimeError) as e:
                self.main()
        self.assertIn(str(seen[1]), str(e.exception))

    def test_a_chunk_short_of_results_fails_the_run(self):
        """build_unit itself stopping (as it did before) ends map's loop early: the count catches it."""
        real, n = build_bnwt.build_unit, []

        def unit(args):
            n.append(args[0])
            if len(n) == 3:
                raise StopIteration
            return real(args)
        with mock.patch.object(build_bnwt, "cell_layers", self.cells), mock.patch.object(build_bnwt, "build_unit", unit):
            with self.assertRaises(RuntimeError) as e:
                self.main()
        self.assertIn("gave no result", str(e.exception))

    def test_a_pool_short_of_results_fails_the_run(self):
        """A pool whose result iterator ends one unit short (as imap_unordered's did on a worker's StopIteration)."""
        class FakePool:
            def __init__(self, n):
                pass

            def imap_unordered(self, fn, chunk):
                return iter([build_bnwt.build_unit(a) for a in chunk[:-1]])

            def close(self):
                pass

            def join(self):
                pass

        class Ctx:
            Pool = FakePool
        with mock.patch.object(build_bnwt, "cell_layers", self.cells), \
                mock.patch.object(build_bnwt.mp, "get_context", return_value=Ctx()):
            with self.assertRaises(RuntimeError) as e:
                self.main(jobs=2)
        self.assertIn("gave no result", str(e.exception))

    def test_whole_run_still_passes(self):
        with mock.patch.object(build_bnwt, "cell_layers", self.cells):
            self.main()
        self.assertEqual(len(list(Path(self.tmp, "o", ".work", overture.RELEASE, "base", "parts").glob("*.idx"))), 4)


REAL_RELEASE = "2026-11-18.0"
REAL_UNITS = ["10_306_390", "10_288_384", "10_295_387", "10_298_397", "10_301_399", "10_305_397"]


@unittest.skipUnless(os.environ.get("BNGE_BNWT_REAL") == "1", "real Overture data: set BNGE_BNWT_REAL=1")
@unittest.skipUnless(HAVE, "native module older than bnwt.NATIVE")
class RealBundleOffTest(unittest.TestCase):
    """(d) 2026-11-18.0 base units built from its bundled index and with the bundle off (StacIndex reading Overture's
    STAC items, as for a release with no bundle): the same .bin and .idx bytes."""

    def build(self, raw, parts, bundled):
        build_bnwt._W.clear()
        rd, _pmt = build_bnwt._readers(raw, REAL_RELEASE)
        if not bundled:
            rd.index._bundled = {}              # (as keep_local_bundle forces it off)
            rd.index._coll.clear()
        os.makedirs(parts, exist_ok=True)
        for u in REAL_UNITS:
            unit = tuple(int(v) for v in u.split("_"))
            build_bnwt.build_unit((unit, [(0, 0, build_bnwt.N - 1, build_bnwt.N - 1)], "base", REAL_RELEASE, raw,
                                   parts, True, bnwt.LEVEL, 0))
        self.assertEqual("rows" in rd.index.collection("base", "water"), bundled)
        build_bnwt._W.clear()

    def test_bundle_off_same_bytes(self):
        cache = os.environ.get("BNGE_BNWT_REAL_CACHE") or os.path.expanduser("~/.cache/beamng-earth")
        raw = os.path.join(cache, "mapdata", "raw")
        work = tempfile.mkdtemp(prefix="bnwt_real_", dir=os.environ.get("BNGE_TEST_TMP"))
        try:
            a, b = os.path.join(work, "bundled"), os.path.join(work, "unbundled")
            self.build(raw, a, True)
            self.build(raw, b, False)
            for u in REAL_UNITS:
                for ext in (".bin", ".idx"):
                    self.assertTrue(filecmp.cmp(os.path.join(a, u + ext), os.path.join(b, u + ext), shallow=False),
                                    u + ext)
        finally:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
