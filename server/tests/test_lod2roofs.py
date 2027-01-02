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
# Every country switched to the new shards: what these tests are about. Countries still on rev 1: TodaysFoldersTest
# and test_lod2roofs_today.py.
NEW = tuple(c._replace(rev=lr.BUILD_REV) for c in lr.SOURCES)
TODAY = tuple(c._replace(rev=1) for c in lr.SOURCES)
REAL = lr.SOURCES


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


def kept_at(d, ns, built, x, y):
    """Where cache d keeps a revision's shard: the build's folder in the namespace's."""
    return os.path.join(d, "pagesdata", *ns.split("/"), built.replace("-", "_"), f"{x}_{y}.npz")


def ring(cx, cy, r=6.0):
    return np.array([cx - r, cx + r, cx + r, cx - r]), np.array([cy - r, cy - r, cy + r, cy + r])


class Base(unittest.TestCase):
    def setUp(self):
        pagesdata.session_reset()           # (each test a server run of its own: the manifests decided again)
        p = mock.patch.object(lr, "SOURCES", NEW)
        p.start()
        self.addCleanup(p.stop)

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

    def planned(self, row, hx=8.0, hy=5.0, **at):
        """(attributes, Spec) of a 2 hx by 2 hy building in Germany with one measured record on it."""
        rec, _ = self.records([(LAT, LON, *row)])
        r = np.array([[-hx, -hy], [hx, -hy], [hx, hy], [-hx, hy]])
        at = rec.fill({"class": "apartments", "seed_id": "b", **at}, r[:, 0], r[:, 1])
        return at, bld.plan(r, dict(at), neighbours=1, lat=LAT, lon=LON)

    def test_a_flat_roof_of_several_levels_is_drawn_to_their_middle(self):
        """Luebeck's old town: 24.3 m high, its lowest level 9 m, the whole outline stood 24.3 m tall."""
        at, spec = self.planned((1000, 24.3, 15.3))
        self.assertEqual(spec.roof, "flat")
        self.assertAlmostEqual(spec.height, 24.3 - 15.3 / 2, 3)
        at, spec = self.planned((1000, 20.0, 50.0))         # (a roof height over the height: a slip)
        self.assertAlmostEqual(spec.height, 10.0, 3)
        at, spec = self.planned((1000, 24.3, 15.3), num_floors=7)       # (the map's storeys fit in)
        self.assertAlmostEqual(spec.height, 21.0, 3)
        self.assertEqual(spec.floors, 7)

    def test_a_plain_flat_roof_keeps_its_height(self):
        for rise in (0.0, 0.6, 1.0, 3.0):
            at, spec = self.planned((1000, 21.0, rise))
            self.assertEqual((spec.roof, at.get("roof_survey")), ("flat", None))
            self.assertAlmostEqual(spec.height, 21.0, 3)

    def test_a_roof_of_no_shape_rises_as_measured(self):
        for code in (5000, 9999):
            at, spec = self.planned((code, 22.0, 4.1))      # (over six floors: was a flat block of 22 m)
            self.assertNotIn("roof_shape", at)
            self.assertIn(spec.roof, ("gabled", "hipped"))
            self.assertAlmostEqual(spec.height, 17.9, 3)
            self.assertAlmostEqual(spec.roof_h, 4.1, 3)
            _, spec = self.planned((code, 20.0, 18.0))      # (a tower's top: at most half the height)
            self.assertAlmostEqual(spec.height, 10.0, 3)
            _, spec = self.planned((code, 22.0, 4.1), 30.0, 25.0)       # (too wide for a pitched roof: its eaves)
            self.assertEqual(spec.roof, "flat")
            self.assertAlmostEqual(spec.height, 17.9, 3)
            at, _ = self.planned((code, 22.0, 0.0))         # (none measured: predicted as before)
            self.assertNotIn("roof_survey", at)

    def test_a_tagged_building_keeps_its_tags(self):
        at, spec = self.planned((1000, 24.3, 15.3), height=12.0, height_src="OpenStreetMap")
        self.assertAlmostEqual(spec.height, 12.0, 3)
        at, spec = self.planned((5000, 22.0, 4.1), roof_shape="flat", height=12.0, height_src="OpenStreetMap")
        self.assertNotIn("roof_survey", at)
        self.assertEqual((spec.roof, spec.height), ("flat", 12.0))
        at, spec = self.planned((5000, 22.0, 4.1), height=12.0, height_src="OpenStreetMap")     # (its top, as tagged)
        self.assertAlmostEqual(spec.height + spec.roof_h, 12.0, 3)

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


class OrderTest(Base):
    """What a building takes from its records does not depend on their order in the shard, nor on the frame of the tile
    that draws it (our review of PRs #1577 / #1578, 2026-12-13)."""

    def taken(self, rows, frame, e0, n0):
        rec = lr.Source(None, Fetcher(shard(rows))).tile(frame, e0 - 200, n0 - 200, e0 + 200, n0 + 200)
        # (an outline of 80 m: its records lie in several cells of the lookup grid, taken cell by cell)
        return rec.fill({"roof_shape": None, "height": None, "roof_height": None}, *ring(e0, n0, 40.0))

    def test_equally_tall_records_in_any_order_and_frame(self):
        import itertools
        d = 1.5e-4                                                      # (~17 m: other cells of the grid)
        rows = [(LAT + d, LON, 3100, 9.0, 3.0, 20), (LAT - d, LON, 3200, 9.0, 4.0, 30), (LAT, LON + d, 1000, 9.0, 0.0, 255),
                (LAT, LON - d, 3100, 9.0, 4.0, 35), (LAT + d, LON + d, 3100, 7.0, 5.0, 40)]
        got = set()
        for dlat, dlon in ((0.0, 0.0), (0.0012, 0.0), (0.0, 0.0014), (-0.0013, 0.0011)):    # (the grid shifted)
            frame = geodesy.EnuFrame(LAT + dlat, LON + dlon)
            e, n, _ = frame.geodetic_to_enu(np.array([LAT]), np.array([LON]), 0.0)
            for order in itertools.permutations(rows):
                pagesdata.session_reset()
                at = self.taken(order, frame, float(e[0]), float(n[0]))
                got.add((at["roof_shape"], at["height"], round(at["roof_height"], 3), at["roof_ridge"]))
        self.assertEqual(got, {("gabled", 9.0, 4.0, 35.0)})              # (the higher roof, then the lower code)

    def test_a_roof_runs_the_same_way_in_every_frame(self):
        """Near and far detail are drawn in frames of their own: the near tiles in the anchor's, the far ones in their
        geotile's. A ridge about 45 degrees to its outline has to come out the same way in all of them."""
        lat, lon = 48.6, 9.0
        frames = [geodesy.EnuFrame(lat, lon + d) for d in (0.0, 0.05, 0.9, -0.9)]       # (0.9 degrees: ~40 miles)
        split = 0
        for tenth in range(0, 900, 7):
            t = np.radians(tenth / 10.0)                                # (the long side's bearing)
            along, side = np.array([np.sin(t), np.cos(t)]), np.array([np.cos(t), -np.sin(t)])
            c = np.array([along * 8 * a + side * 4 * b for a, b in ((1, 1), (1, -1), (-1, -1), (-1, 1), (1, 1))])
            lonlat = np.stack([lon + c[:, 0] / (111320.0 * np.cos(np.radians(lat))), lat + c[:, 1] / 111190.0], 1)
            az = int(round(tenth / 10.0 + 45.0)) % 180
            ways, plain = set(), set()
            for frame in frames:
                pagesdata.session_reset()
                e, n, _ = frame.geodetic_to_enu(lonlat[:, 1], lonlat[:, 0], 0.0)
                e0, n0 = float(e[:-1].mean()), float(n[:-1].mean())
                rec = lr.Source(None, Fetcher(shard([(lat, lon, 3100, 9.0, 3.0, az)]))).tile(
                    frame, e0 - 100, n0 - 100, e0 + 100, n0 + 100)
                r = np.stack([e, n], 1)[:-1] - (e0, n0)
                at = rec.fill({"roof_shape": None, "height": None}, e, n, lonlat)
                ways.add(bld.ridge_frame(r, "gabled", None, None, at["roof_ridge"])[0])
                plain.add(bld.ridge_frame(r, "gabled", None, None, float(az))[0])
            self.assertEqual(len(ways), 1, tenth)
            split += len(plain) > 1
        self.assertGreater(split, 10)           # (compared in each tile's own frame these parted)

    def test_the_ridge_keeps_its_side_of_the_outline(self):
        """Turned to the outline's nearer axis, never to the other."""
        lat, lon = 48.6, 9.0
        k = 1.0 / np.cos(np.radians(lat))
        box = np.array([(-8, -4), (8, -4), (8, 4), (-8, 4), (-8, -4)], float) / 111190.0
        lonlat = np.stack([lon + box[:, 0] * k, lat + box[:, 1]], 1)     # (16 m east-west, 8 m north-south)
        for az, want in ((0, 0), (44, 0), (46, 90), (90, 90), (134, 90), (136, 0), (179, 0)):
            got = lr.along_outline(float(az), lonlat)
            self.assertAlmostEqual((got - want + 90.0) % 180.0 - 90.0, 0.0, 6, az)
        self.assertEqual(lr.along_outline(30.0, lonlat[:1]), 30.0)       # (no outline: as measured)

    def test_the_buildings_of_a_tile_pass_their_outline(self):
        """buildings' one call of fill hands it the outline as the map has it."""
        import re
        with open(bld.__file__, encoding="utf-8") as fh:
            self.assertEqual(re.findall(r"roofs\.fill\(([^)]*)\)", fh.read()), ["at, e, n, outer"])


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
            kept = [os.path.join(dp, n) for dp, _, ns in os.walk(d) for n in ns if n.endswith(".npz")]
            self.assertTrue(kept and all(os.path.getsize(p) == 0 for p in kept))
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
            self.assertTrue(os.path.getsize(kept_at(d, ns, BUILT, x, y)) > 0)
            with open(old, "rb") as fh:
                self.assertEqual(lr.decode(fh.read()), {})              # (left as it was, never read)

    def test_a_revision_2_shard_of_a_country_at_revision_3_is_not_read(self):
        """The shards with the "mixed" / "other" roofs read from their faces are revision 3 (PR #1578); a local
        revision 2 shard of PR #1577's classification is left as it was."""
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
                         "local:" + ",".join(c.folder for c in lr.SOURCES))      # (no revision's folder in it)
        bumped = tuple(c._replace(rev=c.rev + 1) if c.key == "de" else c for c in lr.SOURCES)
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
                              if n.endswith(".npz")])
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
            self.assertEqual(os.path.getsize(kept_at(d, lr.namespace(lr.SOURCES[0]), BUILT, x, y)), 0)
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
            f.manifest = b'{"built": "2026-12-08"}'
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


class CreditTest(unittest.TestCase):
    def test_credited_only_with_a_shard_on_disk(self):
        """Both of today's folder and of a revision's builds (each kept in a folder of its own)."""
        import credits
        lat, lon = 52.52, 13.405                    # (Berlin)
        x, y = lr.tile_of(lat, lon)
        for sources, where in ((TODAY, ("lod2",)), (NEW, ("lod2", "r3", "2026_12_01"))):
            with tempfile.TemporaryDirectory() as d, mock.patch.object(lr, "SOURCES", sources):
                self.assertFalse(lr.credited_near(d, lat, lon, 500.0))
                path = os.path.join(d, "pagesdata", *where, f"{x}_{y}.npz")
                os.makedirs(os.path.dirname(path))
                open(path, "wb").close()            # (a 404 kept as an empty file: no records, no credit)
                self.assertFalse(lr.credited_near(d, lat, lon, 500.0))
                with open(path, "wb") as fh:
                    fh.write(b"x")
                self.assertTrue(lr.credited_near(d, lat, lon, 500.0))
                self.assertFalse(lr.credited_near(d, 48.85, 2.35, 500.0))     # (Paris: outside Germany)
                self.assertEqual(lr.credited_near(d, lat, lon, 500.0), {"roof:lod2-de"})
        self.assertIn("GeoBasis-DE", credits.full_label("roof:lod2-de"))
        self.assertIn("roof:lod2-de", credits.ORDER)


class TodaysFoldersTest(unittest.TestCase):
    """Countries whose new shards are not published stay on the folders they have, under keys of their own."""

    def setUp(self):
        pagesdata.session_reset()
        p = mock.patch.object(lr, "SOURCES", TODAY)
        p.start()
        self.addCleanup(p.stop)

    def one_new(self, key="de"):
        p = mock.patch.object(lr, "SOURCES", tuple(c._replace(rev=lr.BUILD_REV) if c.key == key else c for c in TODAY))
        p.start()
        self.addCleanup(p.stop)

    def test_only_germany_is_switched(self):
        """A country's rev is raised only after its new shards are published (lod2roofs.SOURCES)."""
        self.assertEqual({c.key: c.rev for c in REAL}, {"de": 3, "ch": 1, "ee": 1, "wien": 1})

    def test_what_germany_asks_the_site_for(self):
        """Its revision's manifest on Pages, then the shard at the address that manifest names."""
        data = "https://tiles.example/data/lod2/r3/2026_12_01-0123456789ab"
        f = Fetcher(shard([(LAT, LON, 3100, 9.0, 3.0, 40)]),
                    manifest=('{"built": "%s", "data": "%s"}' % (BUILT, data)).encode())
        x, y = lr.tile_of(LAT, LON)
        with mock.patch.object(lr, "SOURCES", REAL):
            self.assertIsNotNone(lr.Source(None, f).tile(geodesy.EnuFrame(LAT, LON), -200, -200, 200, 200))
        self.assertEqual(f.urls, [f"{pagesdata.PAGES}/lod2/r3/manifest.json", f"{data}/{x}/{y}.npz"])

    def test_only_a_switched_country_names_a_build(self):
        from types import SimpleNamespace
        md = SimpleNamespace(lod2_roofs=lr.Source(None, Fetcher()))
        self.assertEqual(lr.identity(md), "lod2,lod2-ch,lod2-ee,lod2-wien")
        self.assertEqual(md.lod2_roofs.fetcher.urls, [])                    # (no manifest asked for the key)
        self.one_new()
        self.assertEqual(lr.identity(md), f"lod2/r3@{BUILT},lod2-ch,lod2-ee,lod2-wien")
        v = {"lod2": lr.identity(md)}
        box = (0.0, 0.0, 256.0, 256.0)
        self.assertEqual(lr.tile_versions(v, geodesy.EnuFrame(47.56, 7.59), box)["lod2"], f"lod2/r3@{BUILT},lod2-ch")
        self.assertEqual(lr.tile_versions(v, geodesy.EnuFrame(59.43, 24.75), box)["lod2"], "lod2-ee")

    def test_a_switched_country_beside_one_that_is_not(self):
        """Basel: Germany's new shard (with a ridge) and Switzerland's present one (without) in one tile."""
        self.one_new()
        lat, lon = 47.561, 7.592
        old = shard([(lat, lon, 3300, 14.0, 5.0)], ridge=False)
        new = shard([(lat, lon + 0.002, 3100, 9.0, 3.0, 40)])

        class Site(Fetcher):
            def get(self, url, kind="demand", **_):
                self.body = new if "/r3/" in url else old
                return super().get(url, kind)
        f = Site()
        frame = geodesy.EnuFrame(lat, lon)
        with tempfile.TemporaryDirectory() as d:
            rec = lr.Source(d, f).tile(frame, -400, -400, 400, 400)
            x, y = lr.tile_of(lat, lon)
            self.assertTrue(os.path.exists(os.path.join(d, "pagesdata", "lod2-ch", f"{x}_{y}.npz")))
            self.assertTrue(os.path.exists(kept_at(d, "lod2/r3", BUILT, x, y)))
        at = rec.fill({"roof_shape": None, "height": None}, *ring(0, 0))
        self.assertEqual((at["roof_shape"], at.get("roof_ridge")), ("half-hipped", None))
        e, _, _ = frame.geodetic_to_enu(np.array([lat]), np.array([lon + 0.002]), 0.0)
        at = rec.fill({"roof_shape": None, "height": None}, *ring(float(e[0]), 0))
        self.assertEqual((at["roof_shape"], at["roof_ridge"]), ("gabled", 40.0))

    def test_todays_manifests_are_not_frozen(self):
        """The start waits for no manifest it did not wait for before."""
        from types import SimpleNamespace
        import mapdata
        f = Fetcher()
        md = SimpleNamespace(lod2_roofs=lr.Source(None, f), cache_dir=None, fetcher=None)
        for k in ("rail_tags", "lane_tags", "station_tags", "drive_tags", "highway_signs"):
            setattr(md, k, None)
        md._osm_shards = lambda: None
        md.weekly_builds = lambda: {}
        mapdata.MapData.freeze_manifests(md, wait_s=10.0)()
        self.assertEqual([u for u in f.urls if "lod2" in u], [])

    def test_a_local_folder_with_the_new_shards_is_read_as_such(self):
        """BNE_LOD2_DIR: a build tried in the game before a country is switched to it."""
        x, y = lr.tile_of(LAT, LON)
        with tempfile.TemporaryDirectory() as d:
            for ns, body in (("lod2", shard([(LAT, LON, 1000, 5.0, 0.0)], ridge=False)),
                             ("lod2/r3", shard([(LAT, LON, 3100, 9.0, 3.0, 10)]))):
                p = os.path.join(d, *ns.split("/"), str(x), f"{y}.npz")
                os.makedirs(os.path.dirname(p))
                with open(p, "wb") as fh:
                    fh.write(body)
                rec = lr.Source(None, None, local=d).tile(geodesy.EnuFrame(LAT, LON), -200, -200, 200, 200)
                at = rec.fill({"roof_shape": None, "height": None}, *ring(0, 0))
                self.assertEqual((at["roof_shape"], at.get("roof_ridge")),
                                 ("flat", None) if ns == "lod2" else ("gabled", 10.0))


class BuildTest(Base):
    """A run reads one build of a revision, the one its tiles' key names (our review of PRs #1577 / #1578, 2026-12-13)."""

    def pin(self, d, built):
        for c in lr.SOURCES:
            p = os.path.join(d, "pagesdata", *lr.namespace(c).split("/"), "manifest.json")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write('{"built": "%s"}' % built)

    def test_a_pinned_build_refuses_a_later_builds_shard(self):
        """The pin on disk names one build while Pages already serves the next (a state added, the shards along its
        borders changed): its shard is not read under the pinned build's key, not kept, and the tile is faulted."""
        import revisit
        with tempfile.TemporaryDirectory() as d:
            self.pin(d, "2026-11-20")
            f = Fetcher(shard([(LAT, LON, 3100, 9.0, 3.0, 0)]))         # (its manifest says BUILT)
            src = lr.Source(d, f)
            before = revisit.faults()
            self.assertIsNone(src.tile(geodesy.EnuFrame(LAT, LON), -200, -200, 200, 200))
            self.assertGreater(revisit.faults(), before)
            self.assertFalse([n for _, _, ns in os.walk(d) for n in ns if n.endswith(".npz")])
            self.assertEqual(src.down_at, 0.0)                          # (the site is up: other countries still asked)

    def test_a_later_build_does_not_read_the_earlier_ones_shards(self):
        """The shards on disk are of the build that was in use: another build's run fetches its own."""
        frame = geodesy.EnuFrame(LAT, LON)
        x, y = lr.tile_of(LAT, LON)
        with tempfile.TemporaryDirectory() as d:
            f = Fetcher(shard([(LAT, LON, 3100, 9.0, 3.0, 0)]))
            self.assertIsNotNone(lr.Source(d, f).tile(frame, -200, -200, 200, 200))
            pagesdata.session_reset()
            self.pin(d, "2026-12-08")
            f = Fetcher(shard([(LAT, LON, 3200, 9.0, 3.0, 0)]), manifest=b'{"built": "2026-12-08"}')
            rec = lr.Source(d, f).tile(frame, -200, -200, 200, 200)
            self.assertEqual(rec.fill({"roof_shape": None, "height": None}, *ring(0, 0))["roof_shape"], "hipped")
            self.assertTrue(os.path.exists(kept_at(d, "lod2/r3", BUILT, x, y)))
            self.assertTrue(os.path.exists(kept_at(d, "lod2/r3", "2026-12-08", x, y)))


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
        rev = f"r{lr.BUILD_REV}"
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


if __name__ == "__main__":
    unittest.main()
