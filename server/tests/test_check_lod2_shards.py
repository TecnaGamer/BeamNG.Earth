"""tools/check_lod2_shards.py: a folder the builder made passes; everything wrong with a delivered one is named, and
nothing in it is executed or unpacked past its size."""
import gzip
import io
import json
import os
import pickle
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "server")]
import build_lod2_roofs as B  # noqa: E402
import check_lod2_shards as K  # noqa: E402

LAT, LON = 50.9, 9.1
RAN = []


class Boom:
    def __reduce__(self):
        return RAN.append, ("ran",)


def records(n=400, lat=LAT, lon=LON):
    """A tile's records as the builder orders them: every shape, a ridge on those that have one."""
    r = np.empty(n, B.RECORD)
    r["lat"] = np.round((lat + np.arange(n) // 20 * 2e-4) * 1e6)
    r["lon"] = np.round((lon + np.arange(n) % 20 * 3e-4) * 1e6)
    r["code"] = np.array([3100, 3200, 1000, 2100, 3100, 5000, 3100, 3300])[np.arange(n) % 8]
    r["height"] = 60 + np.arange(n) % 50
    r["roof"] = np.arange(n) % 40
    r["ridge"] = np.where(np.isin(r["code"], sorted(B.RIDGED)), np.arange(n) % 180, B.NO_RIDGE)
    return B.one_each(r)


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.dir = os.path.join(self.root, "lod2", f"r{B.REV}")
        x, y = (int(v[0]) for v in B.tiles(np.array([LAT]), np.array([LON])))
        self.rel = f"{x}/{y}.npz"
        self.path = os.path.join(self.dir, str(x), f"{y}.npz")
        os.makedirs(os.path.dirname(self.path))
        self.r = records()
        self.write(self.r)
        self.manifest()

    def write(self, r, path=None):
        np.savez_compressed(path or self.path, **{k: r[k] for k in r.dtype.names})

    def manifest(self, **kw):
        m = {"built": "2027-01-10", "rev": B.REV, "states": {"HE": len(self.r)}, "records": len(self.r),
             "shards": 1, "mixed": [], "doubt": {}}
        m.update(kw)
        m.setdefault("importer", {s: B.IMPORTER for s in m["states"]})
        with open(os.path.join(self.dir, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(m, fh)

    def check(self, **kw):
        return K.check(self.dir, log=lambda s: None, **kw)

    def bad(self, what, **kw):
        got = self.check(**kw)
        self.assertTrue(any(what in b for b in got), f"{what!r} not in {got}")

    def test_the_builders_folder_passes(self):
        self.assertEqual(self.check(), [])

    def test_a_pickled_column_is_refused_and_not_run(self):
        cols = {k: self.r[k] for k in B.RECORD.names}
        cols["roof"] = np.array([Boom()] * len(self.r), object)
        np.savez_compressed(self.path, **cols)
        self.bad("roof")
        with zipfile.ZipFile(self.path, "w") as z:          # (a bare pickle under a column's name)
            for k in B.RECORD.names:
                z.writestr(f"{k}.npy", pickle.dumps(Boom()))
        self.bad(self.rel)
        self.assertEqual(RAN, [])

    def test_the_format(self):
        r = self.r
        cols = {k: r[k] for k in B.RECORD.names}
        for change, what in (({"height": r["height"].astype(np.float64)}, "height: float64"),
                             ({"code": r["code"][:-1]}, "different lengths"),
                             ({"extra": r["code"]}, "holds"),
                             ({"lat": r["lat"].reshape(2, -1)}, "lat")):
            np.savez_compressed(self.path, **dict(cols, **change))
            self.bad(what)
        del cols["ridge"]                                   # (a shard of today's folder)
        np.savez_compressed(self.path, **cols)
        self.bad("holds")
        with open(self.path, "wb") as fh:
            fh.write(b"PK nothing")
        self.bad("BadZipFile")

    def test_a_shard_that_unpacks_to_too_much_is_not_unpacked(self):
        head = io.BytesIO()
        np.lib.format.write_array_header_1_0(head, {"descr": "<i4", "fortran_order": False, "shape": (len(self.r),)})
        with zipfile.ZipFile(self.path, "w", zipfile.ZIP_DEFLATED) as z:
            for k in B.RECORD.names:
                z.writestr(f"{k}.npy", head.getvalue() + b"\0" * (K.MAX_RECORDS * 4 + K.HEADER))
        self.bad("bytes")

    def test_the_values(self):
        def with_(**kw):
            r = self.r.copy()
            for k, v in kw.items():
                r[k][7] = v
            return r
        for r, what in ((with_(lat=48_000_000), "outside their tile"), (with_(height=0), "height out of range"),
                        (with_(roof=3000), "roof height"), (with_(code=1234), "unknown roof code"),
                        (with_(ridge=200), "no bearing"), (with_(code=1000, ridge=10), "a shape that has none"),
                        (self.r[::-1], "order"), (np.concatenate([self.r[:1], self.r]), "twice")):
            self.write(r)
            self.bad(what)

    def test_shards_without_ridges(self):
        r = self.r.copy()
        r["ridge"] = B.NO_RIDGE
        self.write(r)
        self.bad("pitched roofs have a ridge")

    def test_the_files(self):
        with open(os.path.join(self.dir, "run.py"), "w") as fh:
            fh.write("")
        self.bad("run.py: does not belong")
        os.remove(os.path.join(self.dir, "run.py"))
        far = os.path.join(self.dir, "1", "1.npz")
        os.makedirs(os.path.dirname(far))
        self.write(self.r, far)
        self.bad("1/1.npz: outside lod2's box")
        self.assertIn("not .../<", K.check(os.path.dirname(self.dir))[0])

    @unittest.skipIf(os.name == "nt", "links need a right on Windows")
    def test_a_link_is_not_followed(self):
        os.symlink("/etc/hostname", os.path.join(self.dir, "1.npz"))
        self.bad("not a plain file")

    def test_the_manifest(self):
        for kw, what in (({"data": "https://elsewhere.test/"}, "'data'"), ({"rev": 2}, "revision 2"),
                         ({"importer": 2}, "importer 2: each state's"), ({"importer": {"HE": 1}}, "importer {'HE': 1}"),
                         ({"importer": {}}, "importer {}"), ({"mixed": [self.rel[:-4]]}, "mixed"), ({"mixed": None}, "mixed"),
                         ({"doubt": {"HE": 2}}, "{'HE': 2}"), ({"records": 5}, "5 records"), ({"shards": 2}, "in 2 shards"),
                         ({"built": "soon"}, "no date"), ({"states": {}}, "without records"),
                         ({"states": {"HE": 9000}}, "add up"), ({"states": {"CH": len(self.r)}}, "CH does not belong"),
                         ({"states": {"XX": len(self.r)}}, "XX is not named in the credits")):
            self.manifest(**kw)
            self.bad(what)
        os.remove(os.path.join(self.dir, "manifest.json"))
        self.bad("manifest.json: FileNotFoundError")

    def test_the_credits_name_the_states_in_use(self):
        """The 13 states of today's shards; the others are named when their data is switched on, and until then a folder
        with them is refused."""
        import credits
        text = credits.LONG["roof:lod2-de"]
        self.assertEqual({s for s, c in K.CREDITS.items() if c not in text}, {"SH", "SL", "TH"})
        self.assertIn("HVBG Hessen (dl-de/by-2-0)", text)       # (docs/LOD2_LICENCES.md: not the zero licence)
        self.manifest(states={"SL": len(self.r)})
        self.bad("SL is not named in the credits")

    def old(self, r, states=None):
        """The shard in use today, without a ridge, as a player's cache keeps it."""
        d = os.path.join(self.root, "today")
        os.makedirs(d, exist_ok=True)
        names = [k for k in B.RECORD.names if k != "ridge"]
        np.savez_compressed(os.path.join(d, self.rel.replace("/", "_")), **{k: r[k] for k in names})
        with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"built": "2026-11-09", "states": states or {"HE": len(r)}, "records": len(r), "shards": 1}, fh)
        return d

    def test_rows_of_importer_2_are_taken_and_named(self):
        """Per state, and the border shards with rows of both importers: nothing mixed unsaid."""
        said = []
        self.manifest(importer={"HE": 2})
        self.assertEqual(K.check(self.dir, log=said.append), [])
        self.assertIn("importer 2: HE", said)
        half = len(self.r) // 2
        self.manifest(states={"HE": half, "HB": len(self.r) - half}, importer={"HE": 2, "HB": 3}, mixed=[self.rel[:-4]])
        self.assertEqual(K.check(self.dir, log=said.append), [])
        self.assertIn("importer 2: HE, 3: HB", said)
        self.assertTrue(any("two importers: " + self.rel[:-4] in t for t in said))
        self.manifest(states={"HE": half, "HB": len(self.r) - half}, importer={"HE": 2, "HB": 3}, mixed=["1/1"])
        self.bad("mixed")

    def test_a_lost_small_state_fails(self):
        """Bremen is 0.5 % of Germany: 97 % of all the records found said nothing of it (the review of PR #1578,
        2026-12-27). Named by the state, by the shard, and either alone is enough."""
        big = records(8000, 48.6)                           # (another shard, untouched)
        x, y = (int(v[0]) for v in B.tiles(big["lat"][:1] / 1e6, big["lon"][:1] / 1e6))
        path = os.path.join(self.dir, str(x), f"{y}.npz")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.write(big, path)
        old = self.old(self.r, {"HE": 8000 + 300, "HB": 100})
        np.savez_compressed(os.path.join(old, f"{x}_{y}.npz"), **{k: big[k] for k in big.dtype.names if k != "ridge"})
        n = 8000 + len(self.r)
        self.manifest(states={"HE": 8300, "HB": 100}, records=n, shards=2)
        self.assertEqual(self.check(old=old), [])
        self.write(self.r[:300])
        self.manifest(states={"HE": 8300}, records=n - 100, shards=2)
        got = self.check(old=old)
        self.assertEqual(len(got), 2, got)
        self.assertIn("HB: 0 of its 100 rows", got[0])
        self.assertIn(f"{self.rel} against the published one: found: 300 of 400", got[1])
        self.manifest(states={"HE": 8300, "HB": 100}, records=n - 100, shards=2)   # (the manifest says it is there)
        self.assertEqual([b for b in self.check(old=old) if "add up" not in b], got[1:])
        self.write(self.r)                                  # (the records are there, the state is not named)
        self.manifest(states={"HE": n}, records=n, shards=2)
        self.assertEqual(self.check(old=old), got[:1])

    def test_a_published_build_without_its_manifest_is_no_comparison(self):
        old = self.old(self.r)
        os.remove(os.path.join(old, "manifest.json"))
        self.bad("the published build: manifest.json", old=old)

    def test_the_tiles_in_doubt_are_named_where_the_shards_were_made(self):
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        with open(os.path.join(out, "HE.i2.done"), "w") as fh:
            fh.write("Kassel\nFulda\n")
        with open(os.path.join(out, "HE.i2.csv.gz"), "wb") as fh:
            fh.write(gzip.compress(b"500000.0,5600000.0,25832\n"))
        self.manifest(importer={"HE": 2}, doubt={"HE": 1})
        self.bad("by state: {'HE': 1}")
        self.bad("HE: 1 tiles were not there (404) and count as done, among these 2: Kassel Fulda", imports=self.root)
        self.manifest()                                     # (importer 3's files are not there)
        self.bad("the import of HE: FileNotFoundError", imports=self.root)

    def test_against_the_published_build(self):
        old = self.r.copy()
        old["lat"][::5] += 1                                # (a centre rounded to the next millionth)
        old["code"][old["code"] == 3300] = 5000             # (now read from the faces)
        self.assertEqual(self.check(old=self.old(old)), [])
        for k, by, what in (("height", 30, "height"), ("code", 100, "shape"), ("roof", 9, "roof"), ("lat", 400, "found")):
            other = old.copy()
            other[k][::3] += by
            self.bad(f"the published build: {what}", old=self.old(other))
        os.rename(os.path.join(self.root, "today", self.rel.replace("/", "_")), os.path.join(self.root, "today", "540_340.npz"))
        self.bad("540/340.npz: published today, missing here", old=os.path.join(self.root, "today"))

    def test_the_checksums(self):
        out = os.path.join(self.root, "SHA256SUMS")
        self.assertEqual(K.main([self.dir, "--write-sums", out]), 0)
        with open(out, encoding="utf-8") as fh:
            text = fh.read()
        self.assertEqual(sorted(ln.split("  ")[1] for ln in text.splitlines()), sorted([self.rel, "manifest.json"]))
        self.assertEqual(K.main([self.dir, "--sums", out]), 0)
        self.bad("no checksum for it", sums_text=text.splitlines()[0])
        self.bad("not in the folder", sums_text=text + "0" * 64 + "  9/9.npz\n")
        self.write(self.r[:-1])
        self.manifest(records=len(self.r) - 1)
        self.bad("another checksum", sums_text=text)
        self.assertEqual(K.main([self.dir, "--sums", out]), 1)


if __name__ == "__main__":
    unittest.main()
