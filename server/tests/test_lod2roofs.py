import os
"""lod2roofs: a measured record fills what the map leaves out of the footprint it stands in; the map's own values stay,
nothing is asked for outside Germany, and a missing shard means the predicted roofs."""
import io
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import buildings as bld  # noqa: E402
import geodesy  # noqa: E402
import lod2roofs as lr  # noqa: E402
import netfetch  # noqa: E402
import pagesdata  # noqa: E402

LAT, LON = 50.9, 9.1
BUILT = "2026-12-01"
MANIFEST = ('{"built": "%s"}' % BUILT).encode()     # (a revision's manifest on the site: its build)


def shard(rows, ridge=True):
    """npz bytes of [(lat, lon, code, height m, roof m)] or [(..., ridge degrees)] (lr.NO_RIDGE: none, the default);
    ridge False: without the ridge column (a shard of revision 1, before the ridge was kept)."""
    a = np.array(rows, np.float64)
    buf = io.BytesIO()
    cols = dict(lat=np.round(a[:, 0] * 1e6).astype(np.int32), lon=np.round(a[:, 1] * 1e6).astype(np.int32),
                code=a[:, 2].astype(np.int16), height=np.round(a[:, 3] * 10).astype(np.uint16),
                roof=np.round(a[:, 4] * 10).astype(np.uint16))
    if ridge:
        cols["ridge"] = (a[:, 5] if a.shape[1] > 5 else np.full(len(a), lr.NO_RIDGE)).astype(np.uint8)
    np.savez_compressed(buf, **cols)
    return buf.getvalue()


class Body:
    def __init__(self, body):
        self.body = body


class Fetcher:
    """The site: every revision's manifest (MANIFEST; None: not published, 404) and every shard (body, or error)."""

    def __init__(self, body=None, error=None, manifest=MANIFEST):
        self.body, self.error, self.manifest, self.urls = body, error, manifest, []

    def get(self, url, kind="demand", **_):
        self.urls.append(url)
        if url.endswith("/manifest.json"):
            if self.manifest is None:
                raise netfetch.NotFound(url)
            return Body(self.manifest)
        if self.error:
            raise self.error
        return Body(self.body)

    def shards(self):
        return [u for u in self.urls if u.endswith(".npz")]


def ring(cx, cy, r=6.0):
    return np.array([cx - r, cx + r, cx + r, cx - r]), np.array([cy - r, cy - r, cy + r, cy + r])


class Base(unittest.TestCase):
    def setUp(self):
        pagesdata.session_reset()           # (each test a server run of its own: the manifests decided again)

    def records(self, rows):
        frame = geodesy.EnuFrame(LAT, LON)
        src = lr.Source(None, Fetcher(shard(rows)))
        return src.tile(frame, -200, -200, 200, 200), src


class FillTest(Base):
    def test_a_measured_roof_fills_an_unknown_building(self):
        rec, _ = self.records([(LAT, LON, 3300, 9.4, 3.2)])
        at = rec.fill({"roof_shape": None, "height": None}, *ring(0, 0))
        self.assertEqual(at["roof_shape"], "half-hipped")
        self.assertAlmostEqual(at["height"], 9.4, 3)
        self.assertAlmostEqual(at["roof_height"], 3.2, 3)

    def test_the_maps_own_values_stay(self):
        rec, _ = self.records([(LAT, LON, 3100, 9.4, 3.2)])
        at = rec.fill({"roof_shape": "hipped", "height": 12.0, "roof_height": 2.0}, *ring(0, 0))
        self.assertEqual((at["roof_shape"], at["height"], at["roof_height"]), ("hipped", 12.0, 2.0))

    def test_the_survey_replaces_a_machine_learned_height(self):
        """Overture merges Microsoft's and Google's guesses onto OSM footprints: not the map's own value (in Freising 6.0 m
        under the surveyed height at the median, OSM's own 0.7 m), so two-storey houses were drawn as bungalows."""
        rec, _ = self.records([(LAT, LON, 3100, 9.4, 3.2)])
        for src in bld.ML_HEIGHT_SOURCES:
            at = rec.fill({"height": np.float32(4.7), "height_src": src}, *ring(0, 0))
            self.assertAlmostEqual(at["height"], 9.4, 3)
            self.assertNotIn(at["height_src"], bld.ML_HEIGHT_SOURCES)
        at = rec.fill({"height": 7.0, "height_src": "OpenStreetMap"}, *ring(0, 0))
        self.assertEqual((at["height"], at["height_src"]), (7.0, "OpenStreetMap"))
        far = rec.fill({"height": 4.7, "height_src": "Microsoft ML Buildings"}, *ring(40, 0))   # (no record: as it was)
        self.assertEqual((far["height"], far["height_src"]), (4.7, "Microsoft ML Buildings"))

    def test_a_surveyed_height_is_not_checked_as_a_guess(self):
        """plan drops a machine-learned height that does not fit the mapped floors: not the survey's in its place."""
        rec, _ = self.records([(LAT, LON, 1000, 13.0, 0.0)])
        e, n = ring(0, 0)
        at = rec.fill({"class": "house", "height": 5.0, "height_src": "Microsoft ML Buildings", "num_floors": 2,
                       "seed_id": "a"}, e, n)
        spec = bld.plan(np.stack([e, n], 1), at)
        self.assertAlmostEqual(spec.floors * spec.floor_h, 13.0, 1)

    def test_a_swiss_height_fills_but_replaces_nothing(self):
        lat, lon = 47.499, 8.729
        frame = geodesy.EnuFrame(lat, lon)
        guess = {"height": 6.0, "height_src": "Microsoft ML Buildings"}
        with mock.patch.object(lr, "SOURCES", lr.SOURCES[1:2]):
            rec = lr.Source(None, Fetcher(shard([(lat, lon, 3100, 14.7, 4.0)]))).tile(frame, -200, -200, 200, 200)
        self.assertEqual(rec.fill(dict(guess), *ring(0, 0))["height"], 6.0)
        self.assertAlmostEqual(rec.fill({"height": None}, *ring(0, 0))["height"], 14.7, 3)

    def test_a_mixed_roof_gives_its_height_but_no_shape(self):
        rec, _ = self.records([(LAT, LON, 5000, 8.0, 3.0)])
        at = rec.fill({"roof_shape": None, "height": None}, *ring(0, 0))
        self.assertIsNone(at["roof_shape"])
        self.assertAlmostEqual(at["height"], 8.0, 3)

    def test_a_record_beside_the_footprint_does_not_join(self):
        rec, _ = self.records([(LAT, LON, 3100, 9.4, 3.2)])
        at = rec.fill({"roof_shape": None, "height": None}, *ring(40, 0))
        self.assertIsNone(at["roof_shape"])

    def test_the_tallest_part_says_what_the_building_is(self):
        d = 2e-5
        rec, _ = self.records([(LAT, LON, 1000, 4.0, 0.0), (LAT + d, LON, 3200, 11.0, 4.0)])
        at = rec.fill({"roof_shape": None, "height": None}, *ring(0, 0))
        self.assertEqual(at["roof_shape"], "hipped")
        self.assertAlmostEqual(at["height"], 11.0, 3)

    def test_plan_draws_the_filled_shape(self):
        rec, _ = self.records([(LAT, LON, 3400, 9.0, 3.5)])
        e, n = ring(0, 0)
        at = rec.fill({"class": "house", "roof_shape": None, "height": None, "seed_id": "a"}, e, n)
        spec = bld.plan(np.stack([e, n], 1), at)
        self.assertEqual(spec.roof, "mansard")


def long_ring(cx, cy, along_east, half_long=8.0, half_short=4.0):
    """A 16 x 8 m footprint, its long side east-west (along_east) or north-south."""
    hx, hy = (half_long, half_short) if along_east else (half_short, half_long)
    return np.array([cx - hx, cx + hx, cx + hx, cx - hx]), np.array([cy - hy, cy - hy, cy + hy, cy + hy])


class RidgeTest(Base):
    """The measured ridge says which way a pitched roof runs (2026-11-27: on an LGL LoD2 tile 641 of 2174 pitched roofs
    run across their footprint's long axis; the ridge was measured by the build tool but left out of the shards)."""

    def spec(self, rows, along_east=True, **mapped):
        rec, _ = self.records(rows)
        e, n = long_ring(0, 0, along_east)
        at = rec.fill(dict({"class": "house", "roof_shape": None, "height": None, "seed_id": "a"}, **mapped), e, n)
        return at, bld.plan(np.stack([e, n], 1), at)

    def test_a_ridge_across_the_long_side_turns_the_roof(self):
        at, spec = self.spec([(LAT, LON, 3100, 9.0, 3.0, 0)])          # (the ridge north-south, the house east-west)
        self.assertEqual(at["roof_ridge"], 0.0)
        self.assertTrue(spec.across)
        _, spec = self.spec([(LAT, LON, 3100, 9.0, 3.0, 90)])           # (along it)
        self.assertFalse(spec.across)
        _, spec = self.spec([(LAT, LON, 3100, 9.0, 3.0, 90)], along_east=False)
        self.assertTrue(spec.across)

    def test_a_roof_without_a_ridge_follows_its_footprint(self):
        at, spec = self.spec([(LAT, LON, 3100, 9.0, 3.0, lr.NO_RIDGE)])
        self.assertNotIn("roof_ridge", at)
        self.assertFalse(spec.across)

    def test_a_shard_without_the_ridge_column_is_not_of_this_revision(self):
        """A revision 1 shard has no ridge column: read as one of this revision it drew other roofs than the
        revision's own (the review of PR #1577, 2026-12-01). It reads as none."""
        self.assertEqual(lr.decode(shard([(LAT, LON, 3100, 9.0, 3.0)], ridge=False)), {})

    def test_the_maps_orientation_and_direction_win(self):
        _, spec = self.spec([(LAT, LON, 3100, 9.0, 3.0, 0)], roof_orientation="along")
        self.assertFalse(spec.across)
        # (a roof:direction 0: the slopes face north, so the ridge runs east-west, along this house)
        _, spec = self.spec([(LAT, LON, 3100, 9.0, 3.0, 0)], roof_direction=0.0)
        self.assertFalse(spec.across)

    def test_records_whose_ridges_disagree_give_none(self):
        d = 2e-5
        at, _ = self.spec([(LAT, LON, 3100, 9.0, 3.0, 0), (LAT + d, LON, 3100, 7.0, 3.0, 85)])
        self.assertNotIn("roof_ridge", at)              # (a cross wing: the tallest part's ridge would turn it all)
        at, _ = self.spec([(LAT, LON, 3100, 9.0, 3.0, 0), (LAT + d, LON, 3100, 7.0, 3.0, 175)])
        self.assertAlmostEqual(at["roof_ridge"], 0.0)   # (a terrace: 0 and 175 degrees are 5 apart)
        at, _ = self.spec([(LAT, LON, 3100, 9.0, 3.0, 0), (LAT + d, LON, 1000, 7.0, 0.0, lr.NO_RIDGE)])
        self.assertAlmostEqual(at["roof_ridge"], 0.0)   # (a flat annex says nothing about the ridge)

    def test_a_flat_tallest_record_gives_no_ridge(self):
        d = 2e-5
        at, _ = self.spec([(LAT, LON, 1000, 12.0, 0.0, lr.NO_RIDGE), (LAT + d, LON, 3100, 7.0, 3.0, 0)])
        self.assertNotIn("roof_ridge", at)

    def test_ridge_frame_alone(self):
        e, n = long_ring(0, 0, True)
        ring = np.stack([e, n], 1)
        self.assertEqual(bld.ridge_frame(ring, "gabled", None, None, 10.0), (True, None))
        self.assertEqual(bld.ridge_frame(ring, "gabled", None, None, 100.0), (False, None))
        self.assertEqual(bld.ridge_frame(ring, "gabled", "", float("nan"), None), (False, None))
        self.assertEqual(bld.ridge_frame(ring, "flat", None, None, 10.0), (False, None))
        self.assertEqual(bld.ridge_frame(ring, "gabled", "across", None, 100.0), (True, None))


class ShardTest(Base):
    def test_every_code_in_the_table_is_a_shape_plan_knows(self):
        known = {"gabled", "hipped", "flat", "pyramidal", "half-hipped", "mansard", "skillion", "round"} | set(bld.DOME_ROOFS)
        self.assertLessEqual(set(lr.SHAPES.values()), known)

    def test_nothing_is_asked_for_outside_germany(self):
        self.assertEqual(lr.tiles_over(40.0, -3.0, 40.2, -2.8), [])
        f = Fetcher(shard([(LAT, LON, 3100, 9.0, 3.0)]))
        self.assertIsNone(lr.Source(None, f).tile(geodesy.EnuFrame(40.0, -3.0), -200, -200, 200, 200))
        self.assertEqual(f.urls, [])

    def test_a_missing_shard_means_the_predicted_roofs_and_is_remembered(self):
        f = Fetcher(error=netfetch.NotFound("none"))
        src = lr.Source(None, f)
        frame = geodesy.EnuFrame(LAT, LON)
        self.assertIsNone(src.tile(frame, -200, -200, 200, 200))
        asked = len(f.urls)
        self.assertGreater(asked, 0)
        self.assertIsNone(src.tile(frame, -200, -200, 200, 200))
        self.assertEqual(len(f.urls), asked)

    def test_a_shard_not_asked_while_offline_faults_the_build_as_the_first_failure_did(self):
        """After one failed fetch the next RETRY_S answers none without asking; a tile built then must not be kept
        under "@<built>" with predicted roofs (the review of PR #1577, 2026-12-02): every such answer faults."""
        import revisit
        src = lr.Source(None, Fetcher(error=OSError("offline")))
        x, y = lr.tile_of(LAT, LON)
        ns = lr.namespace(lr.SOURCES[0])
        self.assertEqual(src.shard(x, y, ns), {})           # (asked, failed: down_at set)
        before = revisit.faults()
        self.assertEqual(src.shard(x + 1, y, ns), {})       # (inside RETRY_S: not asked)
        self.assertGreater(revisit.faults(), before)
        self.assertEqual(len(src.fetcher.shards()), 1)

    def test_a_missing_shard_kept_on_disk_is_asked_again_after_a_week(self):
        """A 404 is kept on disk (no asking again every session), but not for good: before the shards were
        published every German tile answered 404, and those players would never have got the roofs."""
        import os, tempfile, time
        with tempfile.TemporaryDirectory() as d:
            f = Fetcher(error=netfetch.NotFound("none"))
            frame = geodesy.EnuFrame(LAT, LON)
            self.assertIsNone(lr.Source(d, f).tile(frame, -200, -200, 200, 200))
            kept = [os.path.join(dp, n) for dp, _, ns in os.walk(d) for n in ns if n.endswith(lr.MISS_SUFFIX)]
            self.assertTrue(kept)
            self.assertFalse([n for _, _, ns in os.walk(d) for n in ns if n.endswith(".npz")])
            asked = len(f.urls)
            lr.Source(d, f).tile(frame, -200, -200, 200, 200)
            self.assertEqual(len(f.urls), asked, "a fresh miss on disk: not asked again")
            old = time.time() - lr.MISS_TTL_S - 60
            for p in kept:
                os.utime(p, (old, old))
            lr.Source(d, f).tile(frame, -200, -200, 200, 200)
            self.assertGreater(len(f.urls), asked, "a week-old miss: asked again")

    def test_offline_asks_again_only_after_a_while(self):
        f = Fetcher(error=OSError("offline"))
        src = lr.Source(None, f)
        frame = geodesy.EnuFrame(LAT, LON)
        self.assertIsNone(src.tile(frame, -200, -200, 200, 200))
        asked = len(f.urls)
        self.assertIsNone(src.tile(frame, -200, -200, 200, 200))
        self.assertEqual(len(f.urls), asked)

    def test_a_shard_on_disk_is_not_fetched_again(self):
        with tempfile.TemporaryDirectory() as d:
            f = Fetcher(shard([(LAT, LON, 3100, 9.0, 3.0)]))
            frame = geodesy.EnuFrame(LAT, LON)
            self.assertIsNotNone(lr.Source(d, f).tile(frame, -200, -200, 200, 200))
            asked = len(f.urls)
            self.assertIsNotNone(lr.Source(d, f).tile(frame, -200, -200, 200, 200))
            self.assertEqual(len(f.urls), asked)

    def test_shards_from_the_host_the_folders_manifest_names(self):
        import json
        body = shard([(LAT, LON, 3100, 9.0, 3.0)])

        class Site(Fetcher):
            def get(self, url, kind="demand", **_):
                self.urls.append(url)
                if url.endswith("/manifest.json"):
                    return Body(json.dumps({"built": "2026-11-09", "data": "https://tiles.test/data/lod2/k1"}).encode())
                return Body(body)
        with tempfile.TemporaryDirectory() as d:
            f = Site()
            self.assertIsNotNone(lr.Source(d, f).tile(geodesy.EnuFrame(LAT, LON), -200, -200, 200, 200))
            x, y = lr.tile_of(LAT, LON)
            self.assertIn(f"https://tiles.test/data/lod2/k1/{x}/{y}.npz", f.urls)
            self.assertFalse([u for u in f.urls if u.endswith(".npz") and u.startswith(lr.railtags.PAGES)])

    def test_a_broken_shard_reads_as_none(self):
        self.assertEqual(lr.decode(b"not a shard"), {})


class RevisionTest(Base):
    """The shards of each revision are kept, asked for and keyed under it: a warm cache's revision 1 shards (no ridge)
    and a cold one's revision 2 built different roofs under one key (the maintainer's review of PR #1577,
    2026-12-01)."""

    def test_a_warm_caches_older_shard_is_neither_read_nor_kept_in_its_place(self):
        with tempfile.TemporaryDirectory() as d:
            x, y = lr.tile_of(LAT, LON)
            old = os.path.join(d, "pagesdata", "lod2", f"{x}_{y}.npz")          # (revision 1: the folder itself)
            os.makedirs(os.path.dirname(old))
            with open(old, "wb") as fh:
                fh.write(shard([(LAT, LON, 1000, 30.0, 0.0)], ridge=False))
            f = Fetcher(shard([(LAT, LON, 3100, 9.0, 3.0, 0)]))
            rec = lr.Source(d, f).tile(geodesy.EnuFrame(LAT, LON), -200, -200, 200, 200)
            at = rec.fill({"roof_shape": None, "height": None}, *ring(0, 0))
            self.assertEqual((at["roof_shape"], at["roof_ridge"]), ("gabled", 0.0))
            ns = lr.namespace(lr.SOURCES[0])
            self.assertIn(f"{lr.railtags.PAGES}/{ns}/{x}/{y}.npz", f.urls)
            self.assertTrue(os.path.getsize(os.path.join(d, "pagesdata", *ns.split("/"), f"{x}_{y}.npz")) > 0)
            with open(old, "rb") as fh:
                self.assertEqual(lr.decode(fh.read()), {})              # (left as it was, never read)

    def test_a_revision_2_shard_of_a_country_at_revision_3_is_not_read(self):
        """Germany's and Vienna's shards with the "mixed" / "other" roofs read from their faces are revision 3 (PR
        #1578); a warm cache's revision 2 shard of PR #1577's classification is left as it was."""
        self.assertEqual({c.key: c.rev for c in lr.SOURCES}, {"de": 3, "ch": 2, "ee": 2, "wien": 3})
        with tempfile.TemporaryDirectory() as d:
            x, y = lr.tile_of(LAT, LON)
            old = os.path.join(d, "pagesdata", "lod2", "r2", f"{x}_{y}.npz")
            os.makedirs(os.path.dirname(old))
            with open(old, "wb") as fh:
                fh.write(shard([(LAT, LON, 5000, 30.0, 0.0)]))
            f = Fetcher(shard([(LAT, LON, 3100, 9.0, 3.0, 0)]))
            rec = lr.Source(d, f).tile(geodesy.EnuFrame(LAT, LON), -200, -200, 200, 200)
            self.assertEqual(rec.fill({"roof_shape": None, "height": None}, *ring(0, 0))["roof_shape"], "gabled")
            self.assertIn(f"{lr.railtags.PAGES}/lod2/r3/{x}/{y}.npz", f.urls)

    def test_the_shards_in_memory_are_keyed_by_revision(self):
        src = lr.Source(None, Fetcher(shard([(LAT, LON, 3100, 9.0, 3.0, 0)])))
        x, y = lr.tile_of(LAT, LON)
        src.shards[("lod2", x, y)] = {"stale": True}                    # (an older revision's key)
        self.assertIn("ridge", src.shard(x, y, lr.namespace(lr.SOURCES[0])))
        self.assertIn((lr.namespace(lr.SOURCES[0]), x, y), src.shards)

    def test_identity_names_every_countrys_revision(self):
        from types import SimpleNamespace
        md = SimpleNamespace(lod2_roofs=lr.Source(None, None))
        got = lr.identity(md)
        self.assertEqual(got.split(","), [f"{c.folder}/r{c.rev}@none" for c in lr.SOURCES])
        self.assertEqual(lr.identity(SimpleNamespace(lod2_roofs=None)), "off")
        self.assertEqual(lr.identity(SimpleNamespace(lod2_roofs=lr.Source(None, None, local="d"))),
                         "local:" + ",".join(f"{c.folder}/r{c.rev}" for c in lr.SOURCES))
        bumped = tuple(c._replace(rev=c.rev + 1) if c.key == "de" else c for c in lr.SOURCES)
        from unittest import mock
        with mock.patch.object(lr, "SOURCES", bumped):
            self.assertNotEqual(lr.identity(md), got)

    def test_a_tiles_key_names_the_countries_it_lies_in(self):
        """A new build of one country's shards builds that country's building tiles again, not the world's (the
        automated review of PR #1577, 2026-12-22): the tile's key names the countries its roofs are asked in."""
        def key(lat, lon, versions):
            return lr.tile_versions(versions, geodesy.EnuFrame(lat, lon), (0.0, 0.0, 256.0, 256.0))
        ns = {c.key: lr.namespace(c) for c in lr.SOURCES}

        def versions(ee):
            return {"pipeline": 1, "lod2": ",".join(f"{v}@{ee if k == 'ee' else BUILT}" for k, v in ns.items())}
        old, new = versions("none"), versions("2026-12-08")
        tallinn, stuttgart, basel, baltimore = (59.43, 24.75), (48.78, 9.18), (47.56, 7.59), (39.29, -76.61)
        self.assertEqual(key(*tallinn, new), {"pipeline": 1, "lod2": f"{ns['ee']}@2026-12-08"})
        self.assertNotEqual(key(*tallinn, new), key(*tallinn, old))
        self.assertEqual(key(*stuttgart, new), {"pipeline": 1, "lod2": f"{ns['de']}@{BUILT}"})
        self.assertEqual(key(*stuttgart, new), key(*stuttgart, old))
        self.assertEqual(key(*basel, new)["lod2"], f"{ns['de']}@{BUILT},{ns['ch']}@{BUILT}")
        self.assertEqual(key(*baltimore, new), {"pipeline": 1})
        self.assertEqual(key(*stuttgart, {"lod2": "off"}), {"lod2": "off"})
        self.assertEqual(key(*stuttgart, {"lod2": "local:" + ",".join(ns.values())}), {"lod2": "local:" + ns["de"]})
        for v in (None, "v", (), {"pipeline": 1}):          # (no map data, or a tile without buildings)
            self.assertEqual(key(*stuttgart, v), v)

    def test_every_building_tile_key_goes_through_tile_versions(self):
        """The near, far and skyline tiles alike: a key made of the building versions without it is the world's."""
        import re
        import blockworker
        with open(blockworker.__file__, encoding="utf-8") as fh:
            src = fh.read()
        asked = re.findall(r"(.{0,60})_md_versions\((?!\)|buildings)", src)
        self.assertEqual(len(asked), 5)
        for before in asked:
            self.assertTrue(before.endswith("lod2roofs.tile_versions("), before)

    def test_a_key_names_every_country_its_tile_reads(self):
        """No tile reads a country's shards that its key leaves out: tiles across each box's edges."""
        got = []
        src = lr.Source(None, None)
        src.shard = lambda x, y, ns: got.append(ns) or {}
        v = {"lod2": ",".join(f"{lr.namespace(c)}@{BUILT}" for c in lr.SOURCES)}
        box = (0.0, 0.0, 256.0, 256.0)
        read = 0
        for c in lr.SOURCES:
            s, w, n, e = c.box
            for lat, lon in ((s, (w + e) / 2), (n, (w + e) / 2), ((s + n) / 2, w), ((s + n) / 2, e)):
                for d in (-0.004, -0.0024, -0.001, 0.0, 0.001):
                    got.clear()
                    frame = geodesy.EnuFrame(lat + d, lon + d)
                    src.tile(frame, *box)
                    named = {p.split("@")[0] for p in lr.tile_versions(v, frame, box).get("lod2", "").split(",")}
                    self.assertLessEqual(set(got), named)
                    read += bool(got)
        self.assertGreater(read, 20)

    def test_a_revision_not_published_yet_builds_no_roofs_under_the_final_key(self):
        """A server started before its revision is on the site: its manifest is a 404, so the run reads no shards of
        it (none asked, none kept) and the building tiles are keyed "@none"; the first run after the publication keys
        them with the build and reads the shards. Keyed by the revision alone, the 404s were kept for a week and the
        tiles built meanwhile kept the predicted roofs for good (the review of PR #1577, 2026-12-02)."""
        from types import SimpleNamespace
        ns = lr.namespace(lr.SOURCES[0])
        frame = geodesy.EnuFrame(LAT, LON)
        with tempfile.TemporaryDirectory() as d:
            f = Fetcher(shard([(LAT, LON, 3100, 9.0, 3.0, 0)]), manifest=None)
            src = lr.Source(d, f)
            before = lr.identity(SimpleNamespace(lod2_roofs=src))
            self.assertIn(f"{ns}@none", before.split(","))
            self.assertIsNone(src.tile(frame, -200, -200, 200, 200))
            self.assertEqual(f.shards(), [])
            self.assertFalse([n for _, _, names in os.walk(d) for n in names
                              if n.endswith((".npz", lr.MISS_SUFFIX))])
            pagesdata.session_reset()           # (the next run, after the publication)
            f.manifest = MANIFEST
            src = lr.Source(d, f)
            after = lr.identity(SimpleNamespace(lod2_roofs=src))
            self.assertIn(f"{ns}@{BUILT}", after.split(","))
            self.assertNotEqual(after, before)
            rec = src.tile(frame, -200, -200, 200, 200)
            self.assertEqual(rec.fill({"roof_shape": None, "height": None}, *ring(0, 0))["roof_shape"], "gabled")

    def test_a_published_revisions_404_is_kept_for_its_build_only(self):
        """A shard the site does not have under a published manifest is kept as such (not asked again each run); a
        later build of the revision (a state added) asks again."""
        x, y = lr.tile_of(LAT, LON)
        frame = geodesy.EnuFrame(LAT, LON)
        with tempfile.TemporaryDirectory() as d:
            f = Fetcher(error=netfetch.NotFound("none"))
            self.assertIsNone(lr.Source(d, f).tile(frame, -200, -200, 200, 200))
            miss = os.path.join(d, "pagesdata", *lr.namespace(lr.SOURCES[0]).split("/"), f"{x}_{y}{lr.MISS_SUFFIX}")
            with open(miss, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), BUILT)
            asked = len(f.shards())
            pagesdata.session_reset()
            self.assertIsNone(lr.Source(d, f).tile(frame, -200, -200, 200, 200))
            self.assertEqual(len(f.shards()), asked, "the same build: not asked again")
            pagesdata.session_reset()
            for c in lr.SOURCES:                # (the next build published, and pinned for this run)
                pin = os.path.join(d, "pagesdata", *lr.namespace(c).split("/"), "manifest.json")
                os.makedirs(os.path.dirname(pin), exist_ok=True)
                with open(pin, "w", encoding="utf-8") as fh:
                    fh.write('{"built": "2026-12-08"}')
            f.error, f.body = None, shard([(LAT, LON, 3100, 9.0, 3.0, 0)])
            self.assertIsNotNone(lr.Source(d, f).tile(frame, -200, -200, 200, 200))
            self.assertGreater(len(f.shards()), asked, "another build: asked again")

    def test_the_revisions_builds_are_decided_before_the_workers_start(self):
        """MapData.freeze_manifests decides each revision's manifest with the weekly datasets', so a run's first
        building tiles are keyed as its later ones."""
        from types import SimpleNamespace
        import mapdata
        f = Fetcher()
        src = lr.Source(None, f)
        md = SimpleNamespace(lod2_roofs=src, cache_dir=None, fetcher=None)
        for k in ("rail_tags", "lane_tags", "station_tags", "drive_tags", "highway_signs"):
            setattr(md, k, None)
        md._osm_shards = lambda: None
        md.weekly_builds = lambda: {}
        mapdata.MapData.freeze_manifests(md, wait_s=10.0)()
        for c in lr.SOURCES:
            self.assertIn(f"{lr.railtags.PAGES}/{lr.namespace(c)}/manifest.json", f.urls)
        self.assertEqual(lr.identity(SimpleNamespace(lod2_roofs=src)).split(","),
                         [f"{lr.namespace(c)}@{BUILT}" for c in lr.SOURCES])

    def test_building_tile_keys_name_the_revisions(self):
        """The tiles that draw buildings (blockworker._md_versions(True), MapData.versions(buildings=True)) are keyed
        on the revisions; the others are not."""
        from types import SimpleNamespace
        from unittest import mock
        import blockworker
        import mapdata
        md = SimpleNamespace(lod2_roofs=lr.Source(None, None), fetcher=None, cache_dir=None)
        md.versions = lambda buildings=False: (mapdata.MapData.versions(md, buildings=True) if buildings
                                               else {"pipeline": 1})
        with mock.patch.object(blockworker, "_s", SimpleNamespace(md=md)):
            self.assertNotIn("lod2", blockworker._md_versions())
            self.assertEqual(blockworker._md_versions(True)["lod2"], lr.identity(md))
        v = mapdata.MapData.versions(md, buildings=True)
        self.assertEqual((v["lod2"], v["pipeline"]), (lr.identity(md), 1))


if __name__ == "__main__":
    unittest.main()


class CreditTest(unittest.TestCase):
    def test_credited_only_with_a_shard_on_disk(self):
        import tempfile, credits
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        lat, lon = 52.52, 13.405                    # (Berlin)
        self.assertFalse(lr.credited_near(d, lat, lon, 500.0))
        x, y = lr.tile_of(lat, lon)
        os.makedirs(os.path.join(d, "pagesdata", "lod2", f"r{lr.SOURCES[0].rev}"))
        path = os.path.join(d, "pagesdata", "lod2", f"r{lr.SOURCES[0].rev}", f"{x}_{y}.npz")
        open(path, "wb").close()                    # (a 404 kept as an empty file: no records, no credit)
        self.assertFalse(lr.credited_near(d, lat, lon, 500.0))
        with open(path, "wb") as fh:
            fh.write(b"x")
        self.assertTrue(lr.credited_near(d, lat, lon, 500.0))
        self.assertFalse(lr.credited_near(d, 48.85, 2.35, 500.0))     # (Paris: outside Germany)
        self.assertEqual(lr.credited_near(d, lat, lon, 500.0), {"roof:lod2-de"})
        self.assertIn("GeoBasis-DE", credits.full_label("roof:lod2-de"))
        self.assertIn("roof:lod2-de", credits.ORDER)


class CountriesTest(unittest.TestCase):
    """Several countries' shards, each in its own folder and box; a local folder (BNE_LOD2_DIR) instead of the site."""

    def folders(self, lat, lon):
        f = Fetcher(error=netfetch.NotFound("none"))
        lr.Source(None, f).tile(geodesy.EnuFrame(lat, lon), -200, -200, 200, 200)
        return {u.split(f"{lr.railtags.PAGES}/", 1)[1].split("/")[0] for u in f.urls}

    def test_each_place_asks_only_the_countries_whose_box_it_is_in(self):
        self.assertEqual(self.folders(59.437, 24.7536), {"lod2-ee"})                 # (Tallinn)
        self.assertEqual(self.folders(46.948, 7.4474), {"lod2-ch"})                  # (Bern)
        self.assertEqual(self.folders(47.3769, 8.5417), {"lod2", "lod2-ch"})         # (Zurich: in both boxes)
        self.assertEqual(self.folders(52.52, 13.405), {"lod2"})                      # (Berlin)
        self.assertEqual(self.folders(48.2082, 16.3738), {"lod2-wien"})              # (Vienna)
        self.assertEqual(self.folders(47.07, 15.44), set())                          # (Graz: Austria, not Vienna)
        self.assertEqual(self.folders(48.85, 2.35), set())                           # (Paris)

    def local(self, d, folder, lat, lon, rows):
        x, y = lr.tile_of(lat, lon)
        rev = f"r{next(c.rev for c in lr.SOURCES if c.folder == folder)}"
        os.makedirs(os.path.join(d, folder, rev, str(x)), exist_ok=True)
        with open(os.path.join(d, folder, rev, str(x), f"{y}.npz"), "wb") as fh:
            fh.write(shard(rows))

    def test_a_local_folder_is_read_and_nothing_fetched(self):
        lat, lon = 59.437, 24.7536
        with tempfile.TemporaryDirectory() as d:
            self.local(d, "lod2-ee", lat, lon, [(lat, lon, 3200, 12.0, 4.0)])
            f = Fetcher(error=AssertionError("fetched"))
            rec = lr.Source(None, f, local=d).tile(geodesy.EnuFrame(lat, lon), -200, -200, 200, 200)
            self.assertEqual(f.urls, [])
            at = rec.fill({"roof_shape": None, "height": None}, *ring(0, 0))
            self.assertEqual((at["roof_shape"], at["height"]), ("hipped", 12.0))

    def test_a_border_tile_joins_both_countries_records(self):
        lat, lon = 47.3769, 8.5417
        with tempfile.TemporaryDirectory() as d:
            self.local(d, "lod2", lat, lon, [(lat, lon + 0.002, 3100, 9.0, 3.0)])
            self.local(d, "lod2-ch", lat, lon, [(lat, lon, 3300, 14.0, 5.0)])
            frame = geodesy.EnuFrame(lat, lon)
            rec = lr.Source(None, None, local=d).tile(frame, -400, -400, 400, 400)
            self.assertEqual(rec.fill({"roof_shape": None, "height": None}, *ring(0, 0))["roof_shape"], "half-hipped")
            e, _, _ = frame.geodetic_to_enu(np.array([lat]), np.array([lon + 0.002]), 0.0)
            self.assertEqual(rec.fill({"roof_shape": None}, *ring(float(e[0]), 0))["roof_shape"], "gabled")

    def test_each_country_credited_near_its_own_shards(self):
        import credits
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(lr.credited_near(None, 59.437, 24.7536, 500.0, local=d), set())
            self.local(d, "lod2-ee", 59.437, 24.7536, [(59.437, 24.7536, 3100, 9.0, 3.0)])
            self.local(d, "lod2-ch", 46.948, 7.4474, [(46.948, 7.4474, 3100, 9.0, 3.0)])
            self.assertEqual(lr.credited_near(None, 59.437, 24.7536, 500.0, local=d), {"roof:lod2-ee"})
            self.assertEqual(lr.credited_near(None, 46.948, 7.4474, 500.0, local=d), {"roof:lod2-ch"})
            self.assertEqual(lr.credited_near(None, 52.52, 13.405, 500.0, local=d), set())
        for c in lr.SOURCES:
            self.assertIn(c.credit, credits.ORDER)
        self.assertIn("swisstopo", credits.full_label("roof:lod2-ch"))
        self.assertIn("Land and Spatial Development Board", credits.full_label("roof:lod2-ee"))
