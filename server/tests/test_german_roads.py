"""Germany's surveyed roads (germanroads.py): the official axes' width, lanes and surface taken where the map says
nothing, matched by place and direction; the map's own values win; nothing outside the shards; and the shard format
tools/build_de_roads.py writes."""
import os
import struct
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))
import germanroads  # noqa: E402
import mapgeom  # noqa: E402
import roads  # noqa: E402
import build_de_roads  # noqa: E402

LAT, LON = 49.30, 7.05          # Saarland
M_LAT = 110540.0
M_LON = 111320.0 * np.cos(np.radians(LAT))


def ll(e, n):
    return LON + e / M_LON, LAT + n / M_LAT


def rules(entries, kind="text"):
    """RuleTable from [(feature, value[, start, end]), ...] (default: covering whole features)."""
    if not entries:
        return mapgeom.RuleTable(np.zeros(0, np.int32), np.zeros(0, "<U8"), np.zeros(0, np.float32),
                                 np.zeros(0, np.float32))
    return mapgeom.RuleTable(np.array([e[0] for e in entries], np.int32),
                             np.array([e[1] for e in entries], np.float32 if kind == "float" else "<U32"),
                             np.array([e[2] if len(e) > 2 else 0.0 for e in entries], np.float32),
                             np.array([e[3] if len(e) > 3 else 1.0 for e in entries], np.float32))


def features(lines, classes, oneway=(), widths=(), osm=None, levels=(), names=None):
    coords, part_off, ring_off, coord_off = [], [0], [0], [0]
    for ln in lines:
        coords += [ll(e, n) for e, n in ln]
        coord_off.append(len(coords))
        ring_off.append(len(coord_off) - 1)
        part_off.append(len(ring_off) - 1)
    n = len(lines)
    attrs = {"class": np.array(classes), "subtype": np.array(["road"] * n)}
    if names is not None:
        attrs["name"] = np.array(names, dtype=object)
    for k, v in (osm or {}).items():
        attrs[k] = np.array(v, dtype=object)
    return mapgeom.Features(
        layer="roads", ids=np.array([f"id{i:03d}" for i in range(n)]), kind=np.full(n, mapgeom.LINE, np.uint8),
        part_off=np.array(part_off, np.int64), ring_off=np.array(ring_off, np.int64),
        coord_off=np.array(coord_off, np.int64), lonlat=np.array(coords, np.float64), attrs=attrs,
        rules={"surface": rules([]), "width": rules(list(widths), "float"), "level": rules(list(levels), "float"),
               "flags": rules([]), "oneway": rules([(i, "1") for i in oneway])})


def write_shard(folder, axes):
    """axes: [(points [(e, n)], width m, lanes, surf, cls, flags)] -> folder/<x>/<y>.npz as build_de_roads writes."""
    off, lat, lon, attrs = [], [], [], []
    for pts, width, lanes, surf, cls, flags in axes:
        off.append(len(lat))
        for e, n in pts:
            x, y = ll(e, n)
            lat.append(round(y * 1e5))
            lon.append(round(x * 1e5))
        attrs.append((int(width * 10), lanes, surf, cls, flags, 0))
    a = np.array(attrs, np.int32)
    x, y = germanroads.tile_of(LAT, LON)
    os.makedirs(os.path.join(folder, str(x)), exist_ok=True)
    np.savez_compressed(os.path.join(folder, str(x), f"{y}.npz"), off=np.array(off + [len(lat)], np.int32),
                        dlat=np.diff(np.array(lat, np.int64), prepend=0).astype(np.int32),
                        dlon=np.diff(np.array(lon, np.int64), prepend=0).astype(np.int32),
                        width=a[:, 0].astype(np.uint16), lanes=a[:, 1].astype(np.uint8), surf=a[:, 2].astype(np.uint8),
                        cls=a[:, 3].astype(np.uint8), flags=a[:, 4].astype(np.uint8), level=a[:, 5].astype(np.int8))


EAST = [(-400.0, 0.0), (400.0, 0.0)]


class GermanRoadsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        germanroads._state["shards"].clear()
        p = mock.patch.object(germanroads, "LOCAL", self.tmp.name)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(germanroads._state["shards"].clear)
        germanroads._state["bad"].clear()
        self.addCleanup(germanroads._state["bad"].clear)

    def specs(self, feats):
        return roads._road_specs(feats, None, False)

    def test_an_unreadable_shard_faults_the_build_and_is_not_remembered_as_none(self):
        # (Codex r384-vegkey P1: decoded as {}, "none there", the build on the class widths was kept)
        import revisit
        x, y = germanroads.tile_of(LAT, LON)
        os.makedirs(os.path.join(self.tmp.name, str(x)), exist_ok=True)
        with open(os.path.join(self.tmp.name, str(x), f"{y}.npz"), "wb") as fh:
            fh.write(b"PK\x03\x04 damaged")
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["secondary"])
        with revisit.scope() as b:
            self.assertIs(germanroads.axes_for(f), False)
            germanroads.adjust_specs(f, roads._road_specs(f, None, False))
        self.assertFalse(b.complete)
        self.assertNotIn((x, y), germanroads._state["shards"])
        write_shard(self.tmp.name, [(EAST, 6.5, 2, 1, 4, 0)])
        self.assertIsNone(germanroads.shard(x, y), "asked again only after RETRY_S")
        germanroads._state["bad"][(x, y)] -= germanroads.RETRY_S + 1
        self.assertTrue(germanroads.shard(x, y))
        germanroads._state["shards"].clear()
        open(os.path.join(self.tmp.name, str(x), f"{y}.npz"), "wb").close()
        self.assertIsNone(germanroads.shard(x, y), "an empty shard is damaged, not none there")

    def test_an_empty_or_bad_answer_is_not_written_and_a_damaged_copy_is_fetched_again(self):
        # (Codex r384-vegkey r2 P1 / P2: an empty 200 was the 404's empty file; a damaged copy was removed, racing
        # another process's good one)
        x, y = germanroads.tile_of(LAT, LON)
        good = os.path.join(self.tmp.name, "good")
        write_shard(good, [(EAST, 6.5, 2, 1, 4, 0)])
        with open(os.path.join(good, str(x), f"{y}.npz"), "rb") as fh:
            ok = fh.read()
        answers = []
        fetcher = mock.Mock(get=lambda url, kind: mock.Mock(body=answers.pop(0)))
        cache = os.path.join(self.tmp.name, "cache")
        path = os.path.join(cache, "pagesdata", "deroads", f"{x}_{y}.npz")
        with mock.patch.object(germanroads, "LOCAL", None), mock.patch.dict(os.environ, {"BNE_DE_ROADS_DIR": ""}), \
                mock.patch.dict(germanroads._state, {"cache": cache, "fetcher": fetcher, "down_at": 0.0}):
            for body in (b"", b"PK\x03\x04 damaged"):
                answers.append(body)
                germanroads._state["bad"].clear()
                self.assertIsNone(germanroads.shard(x, y))
                self.assertFalse(os.path.exists(path), "not written")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"PK\x03\x04 damaged on the disk")
            answers.append(ok)
            germanroads._state["bad"].clear()
            self.assertTrue(germanroads.shard(x, y))
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), ok, "fetched again, written over")

    def test_an_empty_disk_copy_is_fetched_again_and_a_404_keeps_its_mark(self):
        # (Codex r384-vegkey r3 P1: an older build's empty answer, or a cut-short write, read as a confirmed 404)
        import netfetch
        x, y = germanroads.tile_of(LAT, LON)
        good = os.path.join(self.tmp.name, "good")
        write_shard(good, [(EAST, 6.5, 2, 1, 4, 0)])
        with open(os.path.join(good, str(x), f"{y}.npz"), "rb") as fh:
            ok = fh.read()
        answers = []

        def get(url, kind):
            a = answers.pop(0)
            if a is None:
                raise netfetch.NotFound(url)
            return mock.Mock(body=a)
        cache = os.path.join(self.tmp.name, "cache")
        path = os.path.join(cache, "pagesdata", "deroads", f"{x}_{y}.npz")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "wb").close()
        with mock.patch.object(germanroads, "LOCAL", None), mock.patch.dict(os.environ, {"BNE_DE_ROADS_DIR": ""}), \
                mock.patch.dict(germanroads._state, {"cache": cache, "fetcher": mock.Mock(get=get), "down_at": 0.0}):
            answers.append(ok)
            self.assertTrue(germanroads._fetched(x, y), "an empty copy: asked again")
            self.assertEqual(answers, [])
            answers.append(None)
            os.remove(path)
            self.assertEqual(germanroads._fetched(x, y), {})
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), germanroads.MISS_MARK)
            self.assertEqual(germanroads._fetched(x, y), {}, "the 404 kept: not asked again")
            self.assertEqual(answers, [])

    def test_surveyed_width_and_lanes_replace_the_class_guess(self):
        write_shard(self.tmp.name, [(EAST, 6.5, 2, 1, 4, 0)])          # a Kreisstraße, 6.5 m, two lanes
        before = roads.carriageway("secondary", "paved", False)
        sp = self.specs(features([[(-300.0, 2.0), (300.0, 2.5)]], ["secondary"]))[0]
        self.assertNotEqual(before, 6.5)
        self.assertEqual(sp.width, 6.5)
        self.assertEqual(sp.lanes, 2)

    def test_axes_of_many_segments(self):
        bent = [(-400.0, 0.0), (-200.0, 1.0), (0.0, 0.0), (200.0, 1.0), (400.0, 0.0)]
        write_shard(self.tmp.name, [(bent, 8.0, 2, 1, 3, 0),
                                    ([(-400.0, 60.0), (-200.0, 61.0), (0.0, 60.0), (400.0, 60.0)], 5.0, 2, 1, 5, 0),
                                    ([(-400.0, -60.0), (0.0, -60.0), (400.0, -60.0)], 0.0, 4, 1, 2,
                                     germanroads.DIVIDED_AXIS)])
        f = features([[(-300.0, 0.5), (300.0, 0.5)], [(-300.0, 60.5), (300.0, 60.5)]], ["primary", "residential"])
        a, b = self.specs(f)
        self.assertEqual((a.width, a.lanes), (8.0, 2))
        self.assertEqual((b.width, b.lanes), (5.0, None))     # (a town street: its width, not the survey's lanes)

    def test_axes_keep_their_own_lines_attributes_alone(self):
        """An Axes keeps the attribute rows of the lines near its roads alone (not its shards' whole table, ~25 km of
        roads, on every cell's Features), its grid in int32: the same lines found, the same rows read."""
        far = [(5000.0, 3000.0), (5400.0, 3000.0)]
        write_shard(self.tmp.name, [(far, 9.0, 3, 1, 2, 0), (EAST, 6.5, 2, 1, 4, 0), (far, 7.0, 1, 2, 5, 0),
                                    ([(-400.0, 60.0), (400.0, 60.0)], 5.0, 2, 1, 5, 0)])
        f = features([[(-300.0, 2.0), (300.0, 2.5)], [(-300.0, 60.5), (300.0, 60.5)]], ["secondary", "residential"])
        ax = germanroads.axes_for(f)
        self.assertEqual(len(ax.attrs), 2)                                  # (the two far ones left out)
        self.assertEqual(sorted(ax.attrs[:, 0].tolist()), [50, 65])
        self.assertEqual((ax.line.dtype, ax.gsid.dtype, ax.gcut.dtype, ax.gkey.dtype), (np.int32,) * 4)
        hit, n = ax.match(f.lonlat[0:2], carriageway=False)
        self.assertTrue(n and (hit >= 0).all())
        self.assertEqual(set(ax.attrs[hit][:, 0].tolist()), {65})
        a, b = self.specs(f)
        self.assertEqual((a.width, a.lanes), (6.5, 2))
        self.assertEqual(b.width, 5.0)

    def test_driveways_and_ramps(self):
        write_shard(self.tmp.name, [(EAST, 4.0, 1, 6, 1, 0)])
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["service"])
        self.assertEqual(self.specs(f)[0].width, roads.carriageway("service", "paved", False))

    def test_a_mapped_width_and_osm_lanes_win(self):
        write_shard(self.tmp.name, [(EAST, 6.5, 2, 1, 4, 0)])
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["secondary"], widths=[(0, 9.0)],
                     osm={"osm_lanes": ["3"]})
        sp = self.specs(f)[0]
        self.assertEqual(sp.width, 9.0)
        self.assertEqual(sp.lanes, 3)

    def test_a_crossing_or_distant_road_takes_nothing(self):
        write_shard(self.tmp.name, [(EAST, 6.5, 2, 1, 4, 0)])
        cross = features([[(0.0, -300.0), (0.0, 300.0)]], ["secondary"])
        far = features([[(-300.0, 20.0), (300.0, 20.0)]], ["secondary"])
        plain = roads.carriageway("secondary", "paved", False)
        self.assertEqual(self.specs(cross)[0].width, plain)
        self.assertEqual(self.specs(far)[0].width, plain)

    def test_a_carriageway_takes_its_own_axis_not_the_centre(self):
        write_shard(self.tmp.name, [(EAST, 0.0, 4, 1, 1, germanroads.DIVIDED_AXIS),
                                    ([(-400.0, 7.0), (400.0, 7.0)], 11.5, 2, 1, 1, germanroads.CARRIAGEWAY),
                                    ([(400.0, -7.0), (-400.0, -7.0)], 11.5, 2, 1, 1, germanroads.CARRIAGEWAY)])
        f = features([[(-300.0, 7.5), (300.0, 7.5)], [(300.0, -7.5), (-300.0, -7.5)]], ["motorway", "motorway"],
                     oneway=[0, 1])
        for sp in self.specs(f):
            self.assertEqual(sp.lanes, 2)
            self.assertLessEqual(sp.width, 11.5)
            self.assertGreater(sp.width, 7.0)

    def test_a_one_way_road_on_a_divided_centre_axis_takes_nothing(self):
        write_shard(self.tmp.name, [(EAST, 14.0, 4, 1, 2, germanroads.DIVIDED_AXIS)])
        f = features([[(-300.0, 1.0), (300.0, 1.0)]], ["trunk"], oneway=[0])
        self.assertEqual(germanroads.surveyed(germanroads.axes_for(f), f.lonlat, True)[:2], (None, None))

    def test_one_half_of_a_split_road_does_not_take_both_halves_width(self):
        write_shard(self.tmp.name, [(EAST, 20.0, 2, 1, 3, 0)])       # (Mainzer Straße: 20 m, two lanes)
        f = features([[(-300.0, 4.0), (300.0, 4.0)]], ["primary"], oneway=[0])
        before = roads._road_specs(f, None, False)
        with mock.patch.object(germanroads, "ON", False):
            plain = roads._road_specs(f, None, False)[0]
        self.assertEqual((before[0].width, before[0].lanes), (plain.width, plain.lanes))

    def test_track_surfaces(self):
        for surf, kind in ((6, "dirt"), (5, "gravel"), (1, "paved")):
            germanroads._state["shards"].clear()
            write_shard(self.tmp.name, [(EAST, 0.0, 0, surf, 9, 0)])
            sp = self.specs(features([[(-300.0, 0.0), (300.0, 0.0)]], ["track"]))[0]
            self.assertEqual(sp.kind, kind, surf)

    def test_a_bridge_is_as_wide_as_its_road(self):
        write_shard(self.tmp.name, [(EAST, 6.5, 2, 1, 4, 0)])
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["secondary"], levels=[(0, 1.0, 0.4, 0.6)])
        self.assertEqual(roads.road_specs(f)[0].width, 6.5)
        self.assertEqual(roads.bridge_specs(f)[0].width, 6.5)

    def test_the_halves_of_a_town_avenue_take_half_its_width(self):
        write_shard(self.tmp.name, [(EAST, 20.0, 2, 1, 3, 0)])       # (Mainzer Straße: one 20 m axis)
        f = features([[(-300.0, 8.0), (300.0, 8.0)], [(300.0, -8.0), (-300.0, -8.0)]], ["primary", "primary"],
                     oneway=[0, 1], names=["Mainzer Straße", "Mainzer Straße"])
        a, b = roads._road_specs(f, None, False)
        self.assertTrue(a.median and b.median)
        for sp in (a, b):
            self.assertLessEqual(sp.width, 10.0)
            self.assertAlmostEqual(sp.width, roads.dual_cap(sp.median, 10.0), places=6)

    def test_parking_only_where_the_lanes_still_fit(self):
        sp = roads.Spec(6.0, "paved", True, "secondary", True, lanes=2)       # (a divided avenue's 6 m half)
        self.assertGreater(roads.assumed_parking(sp._replace(width=12.0)), 0)     # (6 m: none fits, WIDTH_TABLE's rule)
        got = germanroads._fit_parking(sp)
        self.assertFalse(got.parking and roads.parking_width(got))     # (no parking lane: WIDTH_TABLE's width rule)
        self.assertEqual(roads.parking_width(got), 0.0)
        wide = roads.Spec(12.0, "paved", True, "secondary", True, lanes=2)
        self.assertTrue(germanroads._fit_parking(wide).parking)
        street = roads.Spec(9.0, "paved", True, "residential", False)        # (one shared lane between parked cars)
        self.assertTrue(germanroads._fit_parking(street).parking)

    def test_in_town_the_survey_is_a_lower_bound(self):
        town = lambda la, lo: np.ones(len(np.atleast_1d(la)), bool)   # noqa: E731
        write_shard(self.tmp.name, [(EAST, 8.0, 0, 1, 7, 0)])                 # (Berlin: 8 m driven between parked cars)
        today = roads._road_specs(features([[(-300.0, 0.0), (300.0, 0.0)]], ["residential"]), town, False)[0]
        germanroads._state["shards"].clear()
        with mock.patch.object(germanroads, "ON", False):
            off = roads._road_specs(features([[(-300.0, 0.0), (300.0, 0.0)]], ["residential"]), town, False)[0]
        self.assertGreater(off.width, 8.0)
        self.assertEqual(today.width, off.width)                              # (never narrowed in town)
        germanroads._state["shards"].clear()
        write_shard(self.tmp.name, [(EAST, 16.0, 0, 1, 7, 0)])
        wide = roads._road_specs(features([[(-300.0, 0.0), (300.0, 0.0)]], ["residential"]), town, False)[0]
        self.assertGreaterEqual(wide.width, 16.0 - 1e-6)                      # (widened)

    def test_the_buildings_width_stays_above_the_survey(self):
        write_shard(self.tmp.name, [(EAST, 10.0, 0, 1, 7, 0)])
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["residential"])
        town = lambda la, lo: np.ones(len(np.atleast_1d(la)), bool)   # noqa: E731
        sp = roads._road_specs(f, town, False)[0]
        self.assertEqual(roads._measured_widths(f, [sp], lambda fid, ll: (17.0, 2.5))[0].width, 17.0)
        self.assertEqual(roads._measured_widths(f, [sp], lambda fid, ll: (7.0, 2.5))[0].width, 10.0)

    def test_half_of_a_narrow_single_axis_does_not_narrow_the_halves(self):
        write_shard(self.tmp.name, [(EAST, 5.0, 2, 1, 5, 0)])        # (Saarbrücken: one 5 m axis, halves 7 m real)
        f = features([[(-300.0, 8.0), (300.0, 8.0)], [(300.0, -8.0), (-300.0, -8.0)]], ["secondary", "secondary"],
                     oneway=[0, 1], names=["X", "X"])
        a, b = roads._road_specs(f, None, False)
        with mock.patch.object(germanroads, "ON", False):
            germanroads._state["shards"].clear()
            f2 = features([[(-300.0, 8.0), (300.0, 8.0)], [(300.0, -8.0), (-300.0, -8.0)]], ["secondary", "secondary"],
                          oneway=[0, 1], names=["X", "X"])
            a0, b0 = roads._road_specs(f2, None, False)
        self.assertEqual((a.width, b.width), (a0.width, b0.width))
        self.assertGreater(a.width, 2.5)

    def test_surveyed_lanes_alone_leave_the_width_to_the_buildings(self):
        write_shard(self.tmp.name, [(EAST, 0.0, 2, 1, 3, 0)])         # (two lanes, no width surveyed)
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["tertiary"])
        town = lambda la, lo: np.ones(len(np.atleast_1d(la)), bool)   # noqa: E731
        sp = roads._road_specs(f, town, False)[0]
        self.assertEqual(sp.lanes, 2)
        self.assertTrue(germanroads.gave_lanes(f, 0, sp))
        self.assertEqual(roads._measured_widths(f, [sp], lambda fid, ll: (12.9, 2.5))[0].width, 12.9)
        osm = features([[(-300.0, 0.0), (300.0, 0.0)]], ["tertiary"], osm={"osm_lanes": ["2"]})
        sp2 = roads._road_specs(osm, town, False)[0]
        self.assertFalse(germanroads.gave_lanes(osm, 0, sp2))               # (the map's own lanes: as before)

    def test_a_main_road_never_turns_to_earth(self):
        write_shard(self.tmp.name, [(EAST, 0.0, 0, 6, 3, 0)])
        self.assertEqual(self.specs(features([[(-300.0, 0.0), (300.0, 0.0)]], ["primary"]))[0].kind, "paved")

    def test_a_mapped_surface_wins(self):
        write_shard(self.tmp.name, [(EAST, 0.0, 0, 6, 9, 0)])
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["track"], osm={"osm_surface": ["asphalt"]})
        self.assertEqual(self.specs(f)[0].kind, "paved")

    def test_a_process_short_of_memory_drops_the_shards_and_reads_them_again(self):
        write_shard(self.tmp.name, [(EAST, 6.5, 2, 1, 4, 0)])
        line = [[(-300.0, 2.0), (300.0, 2.5)]]
        self.assertEqual(self.specs(features(line, ["secondary"]))[0].width, 6.5)
        self.assertTrue(germanroads._state["shards"])
        germanroads.clear_memory()
        self.assertFalse(germanroads._state["shards"])
        self.assertEqual(self.specs(features(line, ["secondary"]))[0].width, 6.5)

    def test_many_roads_at_once_match_as_each_alone(self):
        # Axes.match_many (a cell's roads in one pass): every road's samples find the axis match() finds for the road
        # alone, whatever the carriageways asked for and each road's own reach
        rng = np.random.default_rng(11)
        axes = []
        for k in range(60):
            e, n = rng.uniform(-900, 900, 2)
            t = rng.uniform(0, np.pi)
            pts = [(e + s * np.cos(t) + rng.normal(0, 1.5), n + s * np.sin(t) + rng.normal(0, 1.5))
                   for s in np.arange(-150.0, 151.0, 50.0)]
            axes.append((pts, 6.5 + k % 5, 2, 1, 4, germanroads.CARRIAGEWAY if k % 3 == 0 else 0))
        write_shard(self.tmp.name, axes)
        lines = []
        for pts, *_ in axes:                # roads along the axes, beside them, across them, and elsewhere
            off = rng.uniform(-16, 16)
            lines.append([(e + off, n + rng.uniform(-3, 3)) for e, n in pts[1:-1]])
            lines.append([(pts[0][0], pts[0][1]), (pts[0][0] + 80.0, pts[0][1] - 90.0)])
        lines += [[(1500.0, 1500.0), (1600.0, 1500.0)], [(10.0, 10.0), (10.0, 10.0)]]
        f = features(lines, ["secondary"] * len(lines))
        ax = germanroads.axes_for(f)
        lls = [f.lonlat[f.coord_off[i]:f.coord_off[i + 1]] for i in range(len(lines))]
        found = 0
        for cw in (None, True, False):
            reach = rng.uniform(3.0, germanroads.REACH_MAX_M, len(lls))
            for ll_, r, (hit, n) in zip(lls, reach, ax.match_many(lls, cw, reach)):
                one, n1 = ax.match(ll_, carriageway=cw, reach=float(r))
                self.assertEqual(n, n1)
                np.testing.assert_array_equal(hit, one)
                found += int((hit >= 0).sum())
        self.assertGreater(found, 100)
        with mock.patch.object(germanroads.Axes, "PAIRS", 50):       # (the pairs in many runs: the same)
            small = ax.match_many(lls, None, reach)
        for (hit, n), (hit1, n1) in zip(small, ax.match_many(lls, None, reach)):
            self.assertEqual(n, n1)
            np.testing.assert_array_equal(hit, hit1)

    def test_a_bus_station_lane_takes_the_survey_whatever_this_process_found(self):
        # (tq396: the specs are remembered in memory and on disk, keyed by nothing of station state; the map-says-
        # nothing test read busstations.PASSAGE_IDS, so a station's unclassified lane took the survey's setts or not by
        # job order. tq410 deleted the set: a real find of a station on the lane changes nothing.)
        from test_tq410_passage_keys import _find
        write_shard(self.tmp.name, [(EAST, 0.0, 0, 3, 9, 0)])
        line = [[(-300.0, 0.0), (300.0, 0.0)]]
        cold = self.specs(features(line, ["unclassified"]))[0]
        self.assertEqual(_find((300.0, 0.0), [("id000", "unclassified", line[0])]), ["id000"], "the lane is found")
        found = self.specs(features(line, ["unclassified"]))[0]
        self.assertEqual(cold.kind, "cobble")
        self.assertEqual(found, cold)

    def test_no_shard_changes_nothing(self):
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["secondary"])
        self.assertEqual(self.specs(f)[0].width, roads.carriageway("secondary", "paved", False))

    def test_unreachable_shard_is_a_fault(self):
        import revisit
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["secondary"])
        with mock.patch.object(germanroads, "shard", return_value=None):
            n = revisit.thread_faults()
            out = germanroads.adjust_specs(f, [roads.Spec(6.0, "paved", False, "secondary", False)])
        self.assertEqual(out[0].width, 6.0)
        self.assertEqual(revisit.thread_faults(), n + 1)

    def test_off(self):
        write_shard(self.tmp.name, [(EAST, 6.5, 2, 1, 4, 0)])
        f = features([[(-300.0, 0.0), (300.0, 0.0)]], ["secondary"])
        with mock.patch.object(germanroads, "ON", False):
            self.assertNotEqual(self.specs(f)[0].width, 6.5)


class BuilderTest(unittest.TestCase):
    def test_geopackage_lines(self):
        wkb = struct.pack("<BII", 1, 5, 2)
        for pts in ([(7.0, 49.0), (7.1, 49.1)], [(7.2, 49.2), (7.3, 49.3), (7.4, 49.4)]):
            wkb += struct.pack("<BII", 1, 2, len(pts)) + b"".join(struct.pack("<dd", *p) for p in pts)
        blob = b"GP\x00\x03" + struct.pack("<i", 4326) + b"\x00" * 32 + wkb      # (flags 3: little endian, xy envelope)
        got = build_de_roads.lines(blob)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[1][2], (7.4, 49.4))

    def test_simplify_keeps_bends(self):
        line = [(7.0 + i * 1e-4, 49.0) for i in range(11)] + [(7.001, 49.001)]
        got = build_de_roads.simplify(line)
        self.assertEqual(got[0], line[0])
        self.assertEqual(got[-1], line[-1])
        self.assertLess(len(got), len(line))
        self.assertIn(line[10], got)


if __name__ == "__main__":
    unittest.main()
