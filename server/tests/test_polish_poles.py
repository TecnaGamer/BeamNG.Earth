"""Placement from Polish survey points, including the unmapped side of a border tile."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).parent)]
import deckseat
import furniture
import geodesy
import polishpoles
import powerlines
import mappedpoles
from test_furniture import road
from test_mapped_poles import infrastructure, line, pole


class PolishPolesTest(unittest.TestCase):
    def setUp(self):
        mock = patch("mapillarypoles.enabled", return_value=False)
        mock.start()
        self.addCleanup(mock.stop)

    def test_foreign_tiles_never_query_polish_survey_or_mapillary(self):
        box = (-256., -256., 256., 256.)
        with patch("polishpoles._data", side_effect=AssertionError("foreign survey lookup")), \
                patch("mapillarypoles.enabled", return_value=True), \
                patch("mapillarypoles.signature", side_effect=AssertionError("foreign Mapillary lookup")):
            for lat in (-90., -65., 0., 49., 52., 55., 70., 90.):
                for lon in (-180., -179.999, -120., -30., 0., 30., 120., 179.999, 180.):
                    with self.subTest(lat=lat, lon=lon):
                        frame = geodesy.EnuFrame(lat, lon)
                        self.assertIsNone(polishpoles.bounds(frame, box, polishpoles.LIVE_MARGIN))
                        self.assertEqual(polishpoles.cache_parts(frame, box), ())

    def test_border_and_roadside_guesses(self):
        self.assertTrue(polishpoles.inside(52.35, 14.56))    # Słubice
        self.assertFalse(polishpoles.inside(52.34, 14.54))   # Frankfurt (Oder)
        args = ([road("c", "tertiary", False)], [], (0., 0., 256., 256.))
        frame = geodesy.EnuFrame(52.34, 14.54)
        self.assertEqual(furniture.place(*args, pole_frame=frame), furniture.place(*args))
        wires = []
        rows = furniture.place(*args, pole_frame=geodesy.EnuFrame(52.35, 14.56), wires=wires)
        self.assertFalse(any(row[0] == furniture.G_POLE for row in rows))
        self.assertEqual(wires, [])

    def test_one_road_crosses_the_polish_german_border(self):
        west, east = 14.54, 14.56
        for _ in range(26):
            middle = (west + east) / 2
            if polishpoles.inside(52.35, middle):
                east = middle
            else:
                west = middle
        frame = geodesy.EnuFrame(52.35, middle)
        args = ([road("c", "tertiary", False, -480., 480.)], [], (-500., -100., 500., 100.))
        candidates = [r for r in furniture.place(*args) if r[0] == furniture.G_POLE]
        expected = [r for r in candidates if not polishpoles.at_position(frame, *r[1:3])]
        self.assertTrue(0 < len(expected) < len(candidates))
        actual = furniture.place(*args, pole_frame=frame)
        self.assertEqual([r for r in actual if r[0] == furniture.G_POLE], expected)

        # Put a bridge band between the last two foreign supports. The span is
        # finalized when the next pole falls inside Poland.
        x = (expected[-2][1] + expected[-1][1]) / 2
        bands = deckseat.ContentBands(frame, None)
        bands.nearby = True
        band = (x - 1., -100., x + 1., 100.)
        wires = []
        with patch.object(bands, "window", return_value=(frame, [band])):
            rows = furniture.place(*args, pole_frame=frame, wires=wires, bands=bands)
        self.assertGreater(len(wires), 0)
        self.assertIn(expected[-2], rows)  # shared with the preceding clear span
        self.assertNotIn(expected[-1], rows)
        for wire in wires:
            points = wire[0] if isinstance(wire, tuple) else wire
            self.assertFalse(points[:, 0].min() < x < points[:, 0].max())

    def test_survey_window_keeps_inclusive_edges_and_snapshot_precision(self):
        # Latitude bounds round outwards to the survey grid. Duplicates at the
        # upper edge must all be included, with no expansion in longitude.
        points = np.array([[520000000, 210000000], [520000001, 210000000],
                           [520000002, 210000010], [520000002, 210000005],
                           [520000002, 210000011], [520000003, 210000005]], dtype="<i4")
        for south, north in ((52.0000001, 52.0000002), (52.00000011, 52.00000019)):
            extent = (south, 21., north, 21.000001)
            with patch.object(np, "searchsorted", wraps=np.searchsorted) as search:
                got = polishpoles.survey_points(extent, points)
            self.assertEqual(np.asarray(search.call_args.args[1]).dtype, points.dtype)
            self.assertEqual(got.tobytes(), (points[1:4, ::-1] / 1e7).tobytes())
            self.assertEqual(polishpoles.survey_points(extent, points[:0]).shape, (0, 2))

    def test_project_each_source_once_and_keep_adjacent_survey_points(self):
        frame = geodesy.EnuFrame(52.23, 21.01)
        layer = infrastructure(frame, [pole("n1", 0., 0.)])
        osm = tuple(layer.parts(0)[0][0][0])
        a, b = (21.011, 52.23), (21.011001, 52.23)
        # One BDOT point overlaps OSM, two are next to each other. Neither
        # the offline observation nor the live one should add a support.
        with patch.object(polishpoles, "survey_points", side_effect=[np.array([osm, a, b]), np.array([a])]), \
                patch("mapillarypoles.enabled", return_value=True), patch("mapillarypoles.points", return_value=[b]), \
                patch.object(frame, "geodetic_to_enu", wraps=frame.geodetic_to_enu) as project:
            supports = polishpoles.Supports(frame, (52., 21., 53., 22.), [layer])
        self.assertEqual([len(c.args[0]) for c in project.call_args_list], [1, 3, 1, 1])
        self.assertEqual(list(supports.points), [osm, a, b])
        self.assertEqual(supports.survey, {a, b})
        self.assertEqual(supports.corroborated, {a, b})
        for (lon, lat), (x, y, tower) in supports.points.items():
            px, py, _ = frame.geodetic_to_enu(lat, lon, 0.)
            self.assertEqual(np.array([x, y]).tobytes(), np.array([px, py]).tobytes())
            self.assertEqual(tower, (lon, lat) != osm)

    def test_survey_point_without_a_line(self):
        frame = geodesy.EnuFrame(51.4141825, 15.615475)
        md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={}))
        import roads
        with patch("roads.tile_bbox", return_value=(-10., -10., 10., 10.)), \
                patch.object(roads, "cells_of_tile", wraps=roads.cells_of_tile) as cells:
            props, wires = [], []
            powerlines.tile_lines(frame, 0, 0, md, lambda la, lo: np.zeros_like(la), props, wires)
        cells.assert_called_once_with(frame, 0, 0, margin=powerlines.MAX_SPAN_M / 4)
        self.assertEqual([(r[0], r[1], r[2]) for r in props], [("pylon", 0., 0.)])
        self.assertEqual(wires, [])

    def test_only_confirmed_high_line_vertices_and_spans(self):
        frame = geodesy.EnuFrame(52.23, 21.01)
        points = [[25., 30.], [125., 30.]]
        # The unsupported first vertex is close enough to thin away the first real pole.
        way = [[13., 30.], *points, [230., 30.]]
        layer = infrastructure(frame, [pole("n1", *points[0]), pole("n2", *points[1]),
                                       line(way, "power_line", voltage="15000")])
        md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"infrastructure": layer}))
        box = (0., 0., 256., 256.)
        elev = lambda la, lo: np.zeros_like(la)
        with patch("roads.tile_bbox", return_value=box), patch("roads.cells_of_tile", return_value=[]):
            # Exercise the native layout, with the road relocation proposing a shifted position.
            evidence = polishpoles.Supports(frame, polishpoles.bounds(frame, box), [layer])
            ll = layer.parts(2)[0][0]
            props, wires = [], []
            # A second way has no confirmed vertices. It must not change the first way's offsets.
            with patch.object(powerlines, "_off_roads", side_effect=lambda fr, md, e, n, ll, m: (e + 5., n + 3.)):
                ways = [("empty", ll[[0, -1]]), ("way", ll)]
                powerlines._lay(frame, md, elev, [], ways, powerlines.G_POLE, powerlines.POLE_H,
                                powerlines.POLE_ARMS, 1., .012, box, props, wires, None, evidence)
        self.assertEqual([r[1:3] for r in props], points)
        self.assertEqual(len(wires), len(powerlines.POLE_ARMS))

    def test_alignment_uses_original_vertices_even_at_the_match_threshold(self):
        frame = geodesy.EnuFrame(52.23, 21.01)
        with patch.object(polishpoles, "survey_points", return_value=[]):
            supports = polishpoles.Supports(frame, (52., 21., 53., 22.), [])
        key = (frame.lon0, frame.lat0)
        supports.add(*key, False, False, xy=(0., 0.))
        x, y = np.array([1.5, np.nextafter(1.5, 2.)]), np.zeros(2)
        lat, lon, _ = frame.enu_to_geodetic(x, y, 0.)
        # Clearance moves the first out of range and the second onto the pole.
        east, north = np.array([10., 0.]), y.copy()
        with patch.object(frame, "geodetic_to_enu", side_effect=AssertionError("reprojected line")):
            keep, confirmed = supports.align(np.column_stack((lon, lat)), east, north, (x, y))
        np.testing.assert_array_equal(keep, [True, False])
        self.assertEqual(confirmed, {(0., 0.): key})
        self.assertEqual(east[0], 0.)

    def _line_tiles(self, records, survey=(), exported=(), live=()):
        """Build both owners with the same OSM ways, BDOT10k points and optional observations."""
        frame = geodesy.EnuFrame(52.23, 21.01)
        layer = infrastructure(frame, records)
        md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"infrastructure": layer}))

        def lonlat(points):
            return [tuple(frame.enu_to_geodetic(x, y, 0.)[:2][::-1]) for x, y in points]

        def snapshot(points):
            return np.rint(np.asarray(sorted((lat, lon) for lon, lat in lonlat(points))).reshape(-1, 2)
                           * 1e7).astype("<i4")

        data = (*polishpoles._data()[:3], snapshot(survey), snapshot(exported))
        props, wires = [], []
        with patch.object(polishpoles, "_data", return_value=data), \
                patch("mapillarypoles.enabled", return_value=bool(live)), \
                patch("mapillarypoles.points", return_value=lonlat(live)):
            for tx in range(2):
                powerlines.tile_lines(frame, tx, 0, md, lambda la, lo: np.zeros_like(la), props, wires)
        return props, wires

    def test_mapillary_cannot_supply_a_support_or_wire(self):
        points = [(80., 60.), (320., 60.)]
        way = line(points, "power_line", voltage="15000")
        for source in ("live", "exported"):
            with self.subTest(source=source):
                observations = {source: points + [(140., 160.)]}
                self.assertEqual(self._line_tiles([], **observations), ([], []))
                self.assertEqual(self._line_tiles([way], **observations), ([], []))
                props, wires = self._line_tiles([pole("n1", *points[0]), way], **observations)
                self.assertEqual([r[1:3] for r in props], [list(points[0])])
                self.assertEqual(wires, [])

    def test_mapillary_cannot_promote_telecom_or_generic_utility_poles(self):
        points = [(80., 60.), (320., 60.)]
        way = line(points, "power_line", voltage="15000")
        for tags in ({"utility": "telecom"}, {}, {"utility": "power", "disused": "yes"}):
            with self.subTest(tags=tags):
                nodes = [(f"n{i}", "utility_pole", [p], tags) for i, p in enumerate(points)]
                self.assertEqual(self._line_tiles([*nodes, way], live=points), ([], []))

    def test_survey_tie_uses_coordinates_except_for_a_single_confirmation(self):
        frame = geodesy.EnuFrame(52.23, 21.01)
        a, b = (21., 52.), (21.1, 52.)
        with patch.object(polishpoles, "survey_points", return_value=[]):
            supports = polishpoles.Supports(frame, (52., 21., 52.1, 21.1), [])
        supports.add(*b, True, True, xy=(4., 0.))
        supports.add(*a, True, True, xy=(-4., 0.))
        supports.survey.update((a, b))
        self.assertEqual(supports._nearest_xy(0., 0., 8., line_vertex=True), a)
        supports.corroborated.add(b)
        self.assertEqual(supports._nearest_xy(0., 0., 8.), a)
        self.assertEqual(supports._nearest_xy(0., 0., 8., line_vertex=True), b)
        supports.corroborated.add(a)
        self.assertEqual(supports._nearest_xy(0., 0., 8., line_vertex=True), a)

    def test_mapillary_breaks_only_a_survey_tie_at_an_existing_line_vertex(self):
        # The BDOT10k points are on opposite sides of the tile edge. Both are 4.00 m
        # from the line vertex to the nearest cm. The western one is slightly closer.
        records = [pole("n1", 80., 60.), line([(80., 60.), (254., 60.)], "power_line", voltage="15000")]
        survey = [(250., 60.), (258., 60.)]

        def connected(survey, **observations):
            props, wires = self._line_tiles(records, survey, **observations)
            self.assertEqual(len(wires), len(powerlines.POLE_ARMS))
            self.assertEqual(len(props), 3)  # The other survey point remains standalone.
            return sorted(r[1] for r in props if r[0] == powerlines.G_POLE)

        self.assertEqual(connected(survey), [80., 250.])
        for source in ("live", "exported"):
            with self.subTest(source=source):
                observation = {source: [(258.5, 60.)]}
                self.assertEqual(connected(survey, **observation), [80., 258.])
                self.assertEqual(connected(survey, **{source: [(260., 60.)]}), [80., 250.])
                self.assertEqual(connected([(250., 60.), (258.02, 60.)], **observation), [80., 250.])
                self.assertEqual(connected(survey, **{source: survey[::-1]}), [80., 250.])

        # An explicit OSM pole wins over both nearby survey points and any observation.
        props, wires = self._line_tiles([*records, pole("n2", 254., 60.)], survey, live=[(258.5, 60.)])
        self.assertEqual(sorted(r[1] for r in props), [80., 254.])
        self.assertEqual(len(wires), len(powerlines.POLE_ARMS))

    def test_mapped_pole_in_road_is_skipped_with_its_wires(self):
        frame = geodesy.EnuFrame(52.23, 21.01)
        layer = infrastructure(frame, [pole("n1", 10.), pole("n2", 50.), line([[10., 10.], [50., 10.]])])
        props, wires = [], []
        clearance = SimpleNamespace(clear=lambda row: row[1:3] != [10., 10.])
        mappedpoles.place(frame, (0., 0., 100., 100.), [layer], lambda la, lo: np.zeros_like(la),
                          props, wires, None, everywhere=True, clearance=clearance)
        self.assertEqual([r[1:3] for r in props], [[50., 10.]])
        self.assertEqual(wires, [])

    def test_minor_line_checks_remote_pole_before_emitting_wires_or_bridge_context(self):
        import roads
        from test_roadsmooth import _features

        frame = geodesy.EnuFrame(52.23, 21.01)
        xy = [(180., 90.), (380., 90.)]
        service = _features(frame, [[(380., 0.), (380., 200.)]], ["service"])

        def flat(lat, lon):
            return np.zeros_like(lat)

        for ids in (("n1", "n2"), ("n2", "n1")):  # Either end can own the span.
            layer = infrastructure(frame, [pole(key, *p) for key, p in zip(ids, xy)] + [line(xy)])
            md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"infrastructure": layer}))
            for blocked in (False, True):
                cells = [service] if blocked else []
                with self.subTest(ids=ids, blocked=blocked):
                    for tx in range(2):
                        props, wires, context = [], [], []
                        flat.content_bands = SimpleNamespace(clear_wires=lambda rows, spans, nearby: context.extend(nearby))
                        clearance = roads.build_clearance(frame, tx, 0, cells, flat)
                        remote = powerlines.adjacent_clearance(frame, tx, lambda key: service if blocked else None,
                                                               flat, None, None, None, False, "PL", None)
                        mappedpoles.tile_poles(frame, tx, 0, md, flat, props, wires, None,
                                               clearance=clearance, remote_clear=remote)
                        self.assertEqual([row[1:3] for row in props], [] if blocked and tx == 1 else [list(xy[tx])])
                        self.assertEqual(len(wires), 3 if not blocked and ids[tx] == "n1" else 0)
                        self.assertEqual(len(context), 0 if blocked else 3)

    def test_infrastructure_read_error_keeps_fallback_road_tile(self):
        import revisit
        import roads
        from earthd import Server
        from test_blockworker import FakeMapData
        from test_highway_signs import server
        from test_roadsmooth import _features

        frame = geodesy.EnuFrame(52.23, 21.01)
        f = _features(frame, [[(0., 100.), (256., 100.)]], ["residential"])
        md = FakeMapData(f, roads.cells_of_tile(frame, 0, 0)[0])
        with tempfile.TemporaryDirectory() as root:
            srv = server(md, root)
            srv.buildings = True
            srv.country = lambda anchor: "PL"
            anchor = srv.anchors[1]
            anchor.lat, anchor.lon, anchor.frame = frame.lat0, frame.lon0, frame
            with patch.object(mappedpoles, "EVERYWHERE", True), \
                    patch.object(mappedpoles, "_layers", side_effect=PermissionError("infrastructure unavailable")) as read, \
                    self.assertLogs("earthd", "WARNING") as logged, revisit.scope() as reads:
                path, count = Server.build_roads_tile(srv, 1, 0, 0)
            read.assert_called_once()
            self.assertTrue(any("mapped poles: tile 0_0 left out: PermissionError" in entry for entry in logged.output))
            self.assertEqual(reads.n, 1)
            self.assertGreater(count, 0)
            self.assertIn("road", json.loads(Path(root, Path(path).name).read_bytes()))

    def test_rejected_remote_support_has_no_conductors_or_bridge_context(self):
        import roads
        from test_roadsmooth import _features

        frame = geodesy.EnuFrame(52.23, 21.01)
        xy = [(40., 90.), (400., 90.), (470., 90.), (510., 90.)]
        layer = infrastructure(frame, [pole(f"n{i}", *p) for i, p in enumerate(xy)] +
                               [line(xy, "power_line", voltage="15000")])
        md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"infrastructure": layer}))
        service = _features(frame, [[(400., 0.), (400., 250.)]], ["service"])

        def flat(lat, lon):
            return np.zeros_like(lat)

        def cell_fn(key):
            return service

        target = powerlines.tower_row(powerlines.G_POLE, powerlines.POLE_H, 400., 90., 0., 0.)
        indexes = [roads.build_clearance(frame, tx, 0, [service], flat) for tx in range(2)]
        self.assertTrue(indexes[0].clear(target))  # The span's tile cannot see the service road.
        self.assertFalse(indexes[1].clear(target))
        for with_bands in (False, True):
            with self.subTest(with_bands=with_bands):
                drawn = []
                for tx, clearance in enumerate(indexes):
                    props, wires = [], []
                    box = roads.tile_bbox(tx, 0)
                    evidence = polishpoles.Supports(frame, polishpoles.bounds(frame, box, polishpoles.LIVE_MARGIN), [layer])
                    remote = powerlines.adjacent_clearance(frame, tx, cell_fn, flat, None, None, None, False, "PL", None)
                    bands = deckseat.ContentBands(frame, None) if with_bands else None
                    flat.content_bands = bands
                    if bands is not None:
                        bands.nearby = True
                        # A rejected span must not make the bands remove its clear endpoint.
                        bands.window = lambda xy, pad: (frame, [(210., 80., 230., 100.)])
                    with patch.object(polishpoles, "Supports", return_value=evidence):
                        powerlines.tile_lines(frame, tx, 0, md, flat, props, wires, clearance, remote_clear=remote)
                    expected = [[40., 90.]] if tx == 0 else [[470., 90.], [510., 90.]]
                    self.assertEqual([row[1:3] for row in props], expected)
                    self.assertEqual(len(wires), 0 if tx == 0 else len(powerlines.POLE_ARMS))
                    drawn.extend((round(evidence.points[key][0]), round(evidence.points[key][1]))
                                 for key in evidence.drawn)
                self.assertEqual(set(drawn), {(40, 90), (470, 90), (510, 90)})

    def test_geotile_checks_the_tower_in_its_own_frame(self):
        import geotiles
        import roads
        from test_roadsmooth import _features

        gx, gy = geotiles.tile_of(52.23, 21.01)
        start, middle, end = [geotiles.geobox(x, gy) for x in range(gx, gx + 3)]
        end_xy = geotiles.world_xy_map(end.frame, start.frame, [[0., 0.]])[0]
        xy = [(0., 0.), end_xy]
        line_layer = infrastructure(start.frame, [pole("a", *xy[0]), pole("b", *xy[1]),
                                                  line(xy, "power_line", voltage="15000")])
        md = SimpleNamespace(cell=lambda *a, **kw: SimpleNamespace(layers={"infrastructure": line_layer}))
        service = _features(end.frame, [[(0., -60.), (0., 60.)]], ["service"])

        def flat(lat, lon):
            return np.zeros_like(lat)

        def cell_fn(key):
            return service

        with patch.object(polishpoles, "survey_points", return_value=[]):
            for tile, count in [(start, 1), (middle, 0), (end, 0)]:
                clearance, props, wires = [], [], []
                roads.build_tile(tile.frame, tile, None, [service], flat, clearance_out=clearance)
                remote = powerlines.adjacent_clearance(tile.frame, tile, cell_fn, flat, None, None, None, False, "PL", None)
                powerlines.tile_lines(tile.frame, tile, None, md, flat, props, wires, clearance[0], remote_clear=remote)
                self.assertEqual(len(props), count, tile.key)
                self.assertEqual(wires, [], tile.key)
