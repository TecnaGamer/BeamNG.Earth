"""aeroways: an airport's aprons and taxiways as paved pads (GitHub #607), kept off unpaved ones, widened by the width
tag and by an international airport, and painted through surface.paint_lots / lot_pads like the parking lots; the
Features of anywhere else give nothing and change no paint."""
import json
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import aeroways  # noqa: E402
import geodesy  # noqa: E402
import mapgeom  # noqa: E402
import polygon  # noqa: E402
import surface as sf  # noqa: E402

FRAME = geodesy.EnuFrame(40.0, -76.0)


def lonlat(e, n):
    la, lo, _ = FRAME.enu_to_geodetic(np.asarray(e, np.float64), np.asarray(n, np.float64), 0.0)
    return np.stack([lo, la], 1)


def line(*pts):
    return (mapgeom.LINE, [[lonlat([p[0] for p in pts], [p[1] for p in pts])]])


def poly(*pts):
    pts = list(pts) + [pts[0]]
    return (mapgeom.POLYGON, [[lonlat([p[0] for p in pts], [p[1] for p in pts])]])


def feats(*rows):
    """Infrastructure Features of (geometry, class, subtype, tags dict, surface) rows."""
    ids = np.array([f"f{i:03d}" for i in range(len(rows))])
    f = mapgeom.build("infrastructure", ids, [r[0] for r in rows])
    f.attrs = {"class": mapgeom.text_column([r[1] for r in rows]),
               "subtype": mapgeom.text_column([r[2] for r in rows]),
               "tags": mapgeom.text_column([json.dumps(r[3]) for r in rows]),
               "surface": mapgeom.text_column([r[4] for r in rows])}
    return f


def taxiway(*pts, tags=None, surface=None, cls="taxiway"):
    return (line(*pts), cls, "airport", tags or {}, surface)


def intl_field():
    return (poly((-900, -900), (900, -900), (900, 900), (-900, 900)), "international_airport", "airport", {}, None)


def covered(pad_list, e, n):
    """Is the point (e, n) m east / north of the frame's origin inside any of the pads?"""
    la, lo, _ = FRAME.enu_to_geodetic(np.array([float(e)]), np.array([float(n)]), 0.0)
    for pla, plo in pad_list:
        ring = np.stack([plo, pla], 1)
        if polygon.contains_points(ring, np.array([[lo[0], la[0]]]))[0]:
            return True
    return False


class Pads(unittest.TestCase):
    def test_apron_gives_its_outer_ring(self):
        f = feats((poly((0, 0), (100, 0), (100, 60), (0, 60)), "apron", "airport", {"aeroway": "apron"}, None))
        got = aeroways.pads([f])
        self.assertEqual(len(got), 1)
        self.assertTrue(covered(got, 50, 30))
        self.assertFalse(covered(got, 150, 30))

    def test_taxiway_covers_its_line_and_half_width_only(self):
        f = feats(taxiway((0, 0), (200, 0), (200, 150)))
        got = aeroways.pads([f])
        width = aeroways.TAXIWAY_M
        for e, n in ((0, 0), (100, 0), (200, 0), (200, 75), (200, 150), (100, width * 0.45), (100, -width * 0.45),
                     (200 + width * 0.45, 75)):
            self.assertTrue(covered(got, e, n), (e, n))
        for e, n in ((100, 2 * width), (100, -2 * width), (200 + 2 * width, 75), (300, 0), (-3 * width, 0)):
            self.assertFalse(covered(got, e, n), (e, n))

    def test_bend_has_no_gap_on_its_outside(self):
        f = feats(taxiway((0, 0), (100, 0), (100, 100)))
        got = aeroways.pads([f])
        h = aeroways.TAXIWAY_M / 2
        self.assertTrue(covered(got, 100 + h * 0.9, -h * 0.5), "the outer corner is joined, not notched")

    def test_width_tag_widens_it(self):
        base = aeroways.pads([feats(taxiway((0, 0), (200, 0)))])
        wide_tag = {"width": "40"}
        wide = aeroways.pads([feats(taxiway((0, 0), (200, 0), tags=wide_tag))])
        y = (aeroways.TAXIWAY_M / 2 + 40 / 2) / 2           # (between the two half widths)
        self.assertFalse(covered(base, 100, y))
        self.assertTrue(covered(wide, 100, y))
        self.assertFalse(covered(wide, 100, 40 / 2 + 6))

    def test_width_tag_reads(self):
        self.assertEqual(aeroways.width_tag("23"), 23.0)
        self.assertEqual(aeroways.width_tag("23 m"), 23.0)
        self.assertEqual(aeroways.width_tag("23,5m"), 23.5)
        self.assertAlmostEqual(aeroways.width_tag("75 ft"), 22.86)
        for bad in (None, "", "wide", "2300", "0", "-5", "23 km"):
            self.assertIsNone(aeroways.width_tag(bad), bad)

    def test_unreadable_width_tag_falls_to_the_default(self):
        got = aeroways.pads([feats(taxiway((0, 0), (200, 0), tags={"width": "wide"}))])
        self.assertTrue(covered(got, 100, aeroways.TAXIWAY_M * 0.45))
        self.assertFalse(covered(got, 100, aeroways.TAXIWAY_M * 1.5))

    def test_taxilane_is_narrower_than_a_taxiway(self):
        lane = aeroways.pads([feats(taxiway((0, 0), (200, 0), cls="taxilane"))])
        way = aeroways.pads([feats(taxiway((0, 0), (200, 0)))])
        y = (aeroways.TAXILANE_M / 2 + aeroways.TAXIWAY_M / 2) / 2
        self.assertTrue(covered(lane, 100, 0))
        self.assertFalse(covered(lane, 100, y))
        self.assertTrue(covered(way, 100, y))

    def test_unpaved_ones_give_nothing(self):
        for surface in ("grass", "dirt", "gravel", "ground", "sand", "unpaved", "earth", "compacted", "fine_gravel",
                        "Grass"):
            self.assertEqual(aeroways.pads([feats(taxiway((0, 0), (200, 0), surface=surface))]), [], surface)
        self.assertEqual(aeroways.pads([feats(taxiway((0, 0), (200, 0), tags={"surface": "grass"}))]), [])
        self.assertEqual(aeroways.pads([feats((poly((0, 0), (100, 0), (100, 60)), "apron", "airport", {}, "gravel"))]),
                         [])
        self.assertTrue(aeroways.pads([feats(taxiway((0, 0), (200, 0), surface="asphalt"))]), "paved: kept")
        self.assertTrue(aeroways.pads([feats(taxiway((0, 0), (200, 0), tags={"surface": "concrete"}))]))

    def test_international_airport_widens_the_defaults(self):
        plain = aeroways.pads([feats(taxiway((0, 0), (200, 0)))])
        intl = aeroways.pads([feats(taxiway((0, 0), (200, 0)), intl_field())])
        y = (aeroways.TAXIWAY_M / 2 + aeroways.TAXIWAY_INTL_M / 2) / 2
        self.assertFalse(covered(plain, 100, y))
        self.assertTrue(covered(intl, 100, y))
        regional = (poly((-900, -900), (900, -900), (900, 900)), "regional_airport", "airport", {}, None)
        self.assertFalse(covered(aeroways.pads([feats(taxiway((0, 0), (200, 0)), regional)]), 100, y))
        lane = aeroways.pads([feats(taxiway((0, 0), (200, 0), cls="taxilane"), intl_field())])
        self.assertTrue(covered(lane, 100, (aeroways.TAXILANE_M / 2 + aeroways.TAXILANE_INTL_M / 2) / 2))

    def test_a_tag_width_beats_the_airport_default(self):
        got = aeroways.pads([feats(taxiway((0, 0), (200, 0), tags={"width": "12"}), intl_field())])
        self.assertFalse(covered(got, 100, 12 / 2 + 2))

    def test_only_airport_subtype_counts(self):
        f = feats((line((0, 0), (200, 0)), "taxiway", "recreation", {}, None),
                  (poly((0, 0), (50, 0), (50, 50)), "apron", "transit", {}, None),
                  (line((0, 0), (200, 0)), "service", "airport", {}, None))
        self.assertEqual(aeroways.pads([f]), [])

    def test_no_airport_features_give_nothing(self):
        lot = feats((poly((0, 0), (50, 0), (50, 50)), "parking", "transit", {}, None))
        self.assertEqual(aeroways.pads([lot]), [])
        self.assertEqual(aeroways.pads([None, mapgeom.empty("infrastructure")]), [])
        bare = feats(taxiway((0, 0), (10, 0)))
        bare.attrs.pop("subtype")
        self.assertEqual(aeroways.pads([bare]), [], "no subtype column")

    def test_kept_on_the_features(self):
        f = feats(taxiway((0, 0), (200, 0)))
        first = aeroways.pads([f])
        self.assertTrue(first)
        f.lonlat = f.lonlat + 1.0           # (what is kept is read, not built again)
        again = aeroways.pads([f])
        self.assertEqual(len(again), len(first))
        for a, b in zip(first, again):
            self.assertTrue(np.array_equal(a[0], b[0]) and np.array_equal(a[1], b[1]))

    def test_shallow_crossing_of_a_runway_is_filleted(self):
        # a taxiway crossing a runway at 25 degrees in one piece: the acute wedge between its edge and the runway's is
        # paved (Brisbane's dirt triangles), the obtuse side's grass is not, and a way along the runway gets no fillet
        a = np.radians(25.0)
        rw = (line((-500, 0), (500, 0)), "runway", "airport", {"width": "45"}, None)
        tw = taxiway((-300 * np.cos(a), -300 * np.sin(a)), (0, 0), (300 * np.cos(a), 300 * np.sin(a)))   # (OSM: a shared node)
        pads = aeroways.pads([feats(rw, tw)])
        self.assertTrue(covered(pads, 75, 24))
        self.assertFalse(covered(pads, -60, 30))
        along = aeroways.pads([feats(rw, taxiway((-200, 5), (200, 5)))])
        self.assertFalse(covered(along, 0, 25))

    def test_runway_and_stopway_lines_end_square_taxiways_keep_the_octagon(self):
        # the octagon's cap stuck out past a runway's end into the grass (Heathrow 27R): a runway or stopway line is
        # paved flat to its end, a taxiway's end still has its octagon, and a runway's sharp bend keeps its join
        for cls in ("runway", "stopway"):
            rw = (line((-500, 0), (500, 0)), cls, "airport", {"width": "45"}, None)
            pads = aeroways.pads([feats(rw, taxiway((0, 400), (50, 400)))])      # (a runway is paved with the ways)
            self.assertTrue(covered(pads, 499, 20), cls)
            self.assertFalse(covered(pads, 505, 0), cls)
            self.assertFalse(covered(pads, -505, 0), cls)
            self.assertFalse(covered(pads, 505, 20), cls)
        tw = aeroways.pads([feats(taxiway((-200, 0), (200, 0), tags={"width": "30"}))])
        self.assertTrue(covered(tw, 205, 0))
        bend = (line((-300, 0), (0, 0), (0, 300)), "runway", "airport", {"width": "45"}, None)
        pads = aeroways.pads([feats(bend, taxiway((600, 600), (650, 600)))])
        self.assertTrue(covered(pads, 12, -12))
        self.assertFalse(covered(pads, 0, 305))

    def test_degenerate_lines_are_skipped(self):
        got = aeroways.pads([feats(taxiway((0, 0), (0, 0)), taxiway((5, 5), (5, 5), (60, 5)))])
        self.assertTrue(covered(got, 30, 5))
        for la, lo in got:
            self.assertTrue(np.isfinite(la).all() and np.isfinite(lo).all())


class Painted(unittest.TestCase):
    def grid(self):
        e, n = np.meshgrid(np.arange(-100.0, 100.0, 2.0), np.arange(-100.0, 100.0, 2.0))
        la, lo, _ = FRAME.enu_to_geodetic(e, n, 0.0)
        return la, lo, e, n

    def test_ground_and_photo_paint_a_taxiway(self):
        la, lo, e, n = self.grid()
        f = feats(taxiway((-80, 0), (80, 0)))
        idx = np.full(la.shape, sf.DIRT, np.uint8)
        out = sf.paint_lots(idx, la, lo, [f])
        on = (np.abs(n) < 4) & (np.abs(e) < 60)
        self.assertTrue((out[on] == sf.ASPHALT).all())
        self.assertTrue((out[np.abs(n) > 30] == sf.DIRT).all())
        self.assertTrue((idx == sf.DIRT).all(), "the input untouched")
        rgb = np.full((64, 64, 3), 30, np.uint8)
        photo = sf.photo_lots(rgb, FRAME, -32.0, -32.0, 64.0, [feats(taxiway((-30, 0), (30, 0)))])
        self.assertGreater(int(photo[32, 32, 0]), 60, "the taxiway painted in the photo")
        self.assertEqual(int(photo[2, 2, 0]), 30)
        mask = sf.lots_mask(FRAME, -32.0, -32.0, 64.0, 64, [feats(taxiway((-30, 0), (30, 0)))])
        self.assertEqual(int(mask[32, 32]), 255, "and in the near tiles' asphalt mask")
        self.assertEqual(int(mask[2, 2]), 0)

    def test_nothing_changes_without_an_airport(self):
        la, lo, e, n = self.grid()
        lot = feats((poly((-20, -20), (20, -20), (20, 20), (-20, 20)), "parking", "transit", {}, None),
                    (line((-80, 0), (80, 0)), "taxiway", "recreation", {}, None))
        idx = np.full(la.shape, sf.GRASS, np.uint8)
        with_it = sf.paint_lots(idx, la, lo, [lot])
        real = aeroways.pads
        aeroways.pads = lambda feats_list: []
        try:
            without = sf.paint_lots(idx, la, lo, [lot])
            lots_without = sf.lot_pads([lot])
        finally:
            aeroways.pads = real
        self.assertTrue(np.array_equal(with_it, without))
        self.assertEqual(len(sf.lot_pads([lot])), len(lots_without))
        self.assertTrue((with_it == sf.ASPHALT).any(), "the lot still painted")
        self.assertIs(sf.paint_lots(idx, la, lo, [None]), idx)


class ApronPhoto(unittest.TestCase):
    """Brisbane's international apron: a taxiway across it a darker band, a pale haze past the paving onto the grass."""
    GRASS, CONCRETE, ASPHALT = (70, 110, 50), (185, 183, 178), (95, 95, 95)

    def scene(self):
        apron = (poly((-60, -60), (60, -60), (60, 60), (-60, 60)), "apron", "airport", {}, None)
        f = feats(intl_field(), apron, taxiway((-90, -20), (90, 20)))
        px, size = 256, 256.0
        e, n = np.meshgrid((np.arange(px) + 0.5) * size / px - 128, 128 - (np.arange(px) + 0.5) * size / px)
        inside = (np.abs(e) < 62) & (np.abs(n) < 62)
        lane = np.abs(n - 20 * e / 90) * np.cos(np.arctan(20 / 90)) < 11.5           # (the lane's 23 m, as the photo has it)
        rgb = np.empty((px, px, 3), np.uint8)
        rgb[:] = self.GRASS
        rgb[inside] = self.CONCRETE
        rgb[lane & (np.abs(e) < 90)] = self.ASPHALT         # (the aerial's real asphalt lane, across the apron and past it)
        rgb[lane & ~inside] = self.GRASS                    # ... where the lane runs over grass in the photo
        return f, rgb, inside, lane

    def test_ways_and_aprons_are_told_apart(self):
        f, _, _, _ = self.scene()
        self.assertEqual(len(aeroways.aprons([f])), 1)
        self.assertGreaterEqual(len(aeroways.ways([f])), 1)
        self.assertEqual(len(aeroways.aprons([f])) + len(aeroways.ways([f])), len(aeroways.pads([f], runways=False)))
        self.assertEqual(aeroways.aprons([None]), [])
        self.assertEqual(aeroways.ways([feats(taxiway((-30, 0), (30, 0), surface="grass"))]), [])

    def test_a_taxiway_across_an_apron_takes_the_aprons_tone(self):
        f, rgb, inside, lane = self.scene()
        was = sf.photo_pads(rgb, FRAME, -128.0, -128.0, 256.0, sf.lot_pads([f]))
        out = sf.photo_lots(rgb, FRAME, -128.0, -128.0, 256.0, [f])
        cols, rows = np.arange(256)[None, :] - 128, 128 - np.arange(256)[:, None]
        deep = (np.abs(cols) < 58) & (np.abs(rows) < 58)         # (inside the apron's own ring, not its 2 m margin)
        band, rest = inside & lane & deep, inside & ~lane
        self.assertGreater(abs(float(was[band].mean()) - float(was[rest].mean())), 40.0, "(the band the aerial had)")
        self.assertLess(abs(float(np.median(out[band])) - float(np.median(out[rest]))), 3.0, "one surface")
        self.assertLess(float(out[band].std()), 8.0, "(no asphalt band)")
        self.assertTrue((rgb == np.where(inside[..., None] & lane[..., None], np.array(self.ASPHALT, np.uint8),
                                         rgb)).all(), "the photo itself untouched")

    def test_the_grass_the_photo_shows_is_not_painted_over(self):
        f, rgb, inside, lane = self.scene()
        was = sf.photo_pads(rgb, FRAME, -128.0, -128.0, 256.0, sf.lot_pads([f]))
        out = sf.photo_lots(rgb, FRAME, -128.0, -128.0, 256.0, [f])
        cols = np.arange(256)[None, :] - 128
        grass = ~inside & lane & (np.abs(cols) > 66)           # (the lane's overshoot past the apron's edge)
        mown = sf._infield_grass(rgb, FRAME, -128.0, -128.0, 256.0, [f])      # (the infield's own pull to a mown green)
        self.assertGreater(int((was[grass] != rgb[grass]).any(axis=1).sum()), 100, "(painted before)")
        self.assertLessEqual(int((out[grass] != mown[grass]).any(axis=1).sum()), 4, "(the pad's overshoot left as grass)")
        core = ~lane & (np.abs(cols) < 56) & (np.abs(np.arange(256)[:, None] - 128) < 56)
        self.assertTrue((out[core] != rgb[core]).any(axis=1).all(), "the paving still painted")

    def test_parking_lots_are_painted_as_before(self):
        lot = feats((poly((-20, -20), (20, -20), (20, 20), (-20, 20)), "parking", "transit", {}, None))
        rgb = np.full((64, 64, 3), (70, 110, 50), np.uint8)       # (a lot over grass: still painted, no airport near)
        got = sf.photo_lots(rgb, FRAME, -32.0, -32.0, 64.0, [lot])
        self.assertTrue(np.array_equal(got, sf.photo_pads(rgb, FRAME, -32.0, -32.0, 64.0, sf.lot_pads([lot]))))
        self.assertTrue((got[32, 32] != rgb[32, 32]).any())


def point(e, n):
    return (mapgeom.POINT, [[lonlat([e], [n])]])


class Boundaries(unittest.TestCase):
    """The airport's boundary for the infield (aeroways.boundaries) and the gates (aeroways.gates)."""

    def inside(self, ring_list, e, n):
        return covered(ring_list, e, n)

    def test_the_aerodrome_polygon_is_the_boundary(self):
        f = feats(intl_field(), (poly((0, 0), (100, 0), (100, 60), (0, 60)), "apron", "airport", {}, None))
        got = aeroways.boundaries([f])
        self.assertEqual(len(got), 1)
        self.assertTrue(self.inside(got, 800, 800))
        self.assertFalse(self.inside(got, 1000, 0))

    def test_other_aerodrome_classes_count_but_not_a_heliport_or_a_closed_field(self):
        box = poly((-300, -300), (300, -300), (300, 300), (-300, 300))
        for cls, n in (("airport", 1), ("regional_airport", 1), ("military_airfield", 1), ("private_airstrip", 1),
                       ("heliport", 0), ("seaplane_base", 0), ("closed_airport", 0), ("runway", 0)):
            f = feats((box, cls, "airport", {}, None))
            self.assertEqual(len(aeroways.boundaries([f])), n, cls)
        self.assertEqual(aeroways.boundaries([feats((box, "airport", "recreation", {}, None))]), [])

    def test_without_a_polygon_the_pads_hull_grown_150_m(self):
        f = feats(taxiway((0, 0), (400, 0)),
                  (poly((100, 100), (300, 100), (300, 200), (100, 200)), "apron", "airport", {}, None))
        got = aeroways.boundaries([f])
        self.assertEqual(len(got), 1)
        for e, n in ((200, 150), (0, 0), (400, 0), (-100, 0), (200, 330), (200, -100)):
            self.assertTrue(self.inside(got, e, n), (e, n))
        for e, n in ((-200, 0), (600, 0), (200, 400), (200, -200), (900, 900)):
            self.assertFalse(self.inside(got, e, n), (e, n))
        self.assertEqual(len(aeroways.boundaries([f])), 1, "kept: the same again")

    def test_none_for_anywhere_else(self):
        lot = feats((poly((-20, -20), (20, -20), (20, 20), (-20, 20)), "parking", "transit", {}, None))
        self.assertEqual(aeroways.boundaries([lot, None]), [])
        self.assertEqual(aeroways.gates([lot, None]), [])

    def test_gates_are_the_gate_and_parking_position_points(self):
        f = feats((point(5, 6), "airport_gate", "airport", {}, None),
                  (point(30, 6), "parking_position", "airport", {}, None),
                  (point(50, 6), "other", "airport", {"aeroway": "gate"}, None),
                  (point(70, 6), "other", "airport", {}, None),
                  (point(90, 6), "airport_gate", "recreation", {}, None))
        got = aeroways.gates([f])
        self.assertEqual(len(got), 3)
        la, lo, _ = FRAME.enu_to_geodetic(np.array([5.0, 30.0, 50.0]), np.array([6.0, 6.0, 6.0]), 0.0)
        for (a, b), x, y in zip(got, la, lo):
            self.assertAlmostEqual(a, float(x), 9)
            self.assertAlmostEqual(b, float(y), 9)


if __name__ == "__main__":
    unittest.main()


class RoadEdges(unittest.TestCase):
    def test_edge_strip_stops_on_the_pavement(self):
        # a service road crossing an apron: its edge strip (gravel / grass decal) is cut where it lies on the paving
        import roads
        fr = geodesy.EnuFrame(-27.0, 153.0)
        la, lo, _ = fr.enu_to_geodetic(np.array([-10.0, 10, 10, -10]), np.array([-10.0, -10, 10, 10]), np.zeros(4))
        pads = roads._pads_xy(fr, [(np.asarray(la), np.asarray(lo))], (-50, -50, 50, 50))
        pieces = roads.cut_in_pads(np.array([[-40.0, 0, 0], [40.0, 0, 0]]), pads)
        self.assertEqual(len(pieces), 2)
        self.assertTrue(all(abs(p[:, 0]).min() >= 9.0 for p in pieces))
        self.assertEqual(len(roads.cut_in_pads(np.array([[-40.0, 30, 0], [40.0, 30, 0]]), pads)), 1)


class RunwaySnap(unittest.TestCase):
    """The mapped runway and stopway lines are laid on the OurAirports runway they are (a few metres across, a fraction of a degree
    off, a runway's length along), the taxiways' ends on them with them (runwaysnap)."""
    OA = [(0.0, 0.0), (3000.0, 0.0)]                                 # the OurAirports runway: 3000 m east from the frame's origin, 45 m wide

    def setUp(self):
        import runwaysnap
        self.rs = runwaysnap
        (e0, n0), (e1, n1) = self.OA
        la, lo, _ = FRAME.enu_to_geodetic(np.array([e0, e1]), np.array([n0, n1]), 0.0)
        self.rws = [(float(la[0]), float(lo[0]), float(la[1]), float(lo[1]), 45.0)]
        runwaysnap.set_provider(lambda la0, lo0, la1, lo1: list(self.rws))
        self.addCleanup(runwaysnap.set_provider, None)

    @staticmethod
    def runway(*pts, width="45"):
        return (line(*pts), "runway", "airport", {"width": width}, None)

    def rows(self):
        return (self.runway((100, 5), (3075, 20)),                                   # (4 to 20 m across, 75 m past the end)
                (line((3075, 20), (3135, 22)), "stopway", "airport", {}, None),
                taxiway((1500, 200), (1500, 12.06), tags={"width": "15"}))

    def test_the_runway_line_is_paved_on_the_oa_centreline_at_its_width_and_only_between_its_ends(self):
        pads = aeroways.pads([feats(*self.rows())])
        self.assertTrue(covered(pads, 1000, 0.0))
        self.assertTrue(covered(pads, 1000, 22.0))
        self.assertTrue(covered(pads, 1000, -22.0))
        self.assertFalse(covered(pads, 1000, 24.0), "the pale strip beside the real runway is gone (the mapped line was 9 m across there)")
        self.assertFalse(covered(pads, 1000, -24.0))
        self.assertTrue(covered(pads, 2990, 0.0))
        self.assertFalse(covered(pads, 3100, 0.0), "... and beyond it")

    def test_a_stopway_line_follows_to_the_runways_end_its_length_kept(self):
        pads = aeroways.pads([feats(*self.rows())])
        self.assertTrue(covered(pads, 3030, 0.0))                                      # (from the runway's end ...)
        self.assertTrue(covered(pads, 3055, 20.0))
        self.assertFalse(covered(pads, 3075, 0.0))                                     # (... 60 m on, not at the mapped line's end)

    def test_a_taxiways_end_on_the_mapped_runway_line_ends_on_the_centreline(self):
        f = feats(*self.rows())
        lines, ways = aeroways.snapped(f)
        self.assertEqual(len(ways), 1)
        (_row, _k), ln = next(iter(ways.items()))
        e, n, _ = FRAME.geodetic_to_enu(ln[:, 1], ln[:, 0], np.zeros(len(ln)))
        self.assertAlmostEqual(float(n[-1]), 0.0, delta=0.15)                           # (the end on the runway's centreline ...)
        self.assertAlmostEqual(float(e[-1]), 1500.0, delta=0.2)                         # (... where it was along it)
        self.assertAlmostEqual(float(n[0]), 200.0, delta=0.5)                           # (the far end moved by little or nothing)
        self.assertTrue(covered(aeroways.pads([f]), 1500, 60.0))                        # (its pad still reaches the apron end)

    def test_a_line_off_the_runways_heading_or_too_far_across_is_left_alone(self):
        skew = feats(self.runway((100, 5), (3075, 5 + 2975 * 0.2)))                    # 11 degrees off
        far = feats(self.runway((100, 100), (3075, 100)), taxiway((3200, 0), (3400, 0)))   # 100 m across
        for f in (skew, far):
            self.assertEqual(aeroways.snapped(f), ({}, {}))
        self.assertTrue(covered(aeroways.pads([far]), 1000, 100.0))
        self.assertTrue(covered(aeroways.pads([far]), 3070, 100.0))

    def test_nothing_moves_without_the_oa_runways(self):
        self.rs.set_provider(None)
        f = feats(*self.rows())
        self.assertEqual(aeroways.snapped(f), ({}, {}))
        self.assertTrue(covered(aeroways.pads([f]), 1000, 30.0))                        # (the pale strip, as mapped)
        self.assertTrue(covered(aeroways.pads([f]), 3070, 20.0))


class AirfieldGround(unittest.TestCase):
    """The ground photo of an airfield (surface.paint_square, as the game paints it): every apron, taxiway and runway pad
    is painted, flat, one solid colour a surface, and the satellite's shadows and stains do not show on it (the user,
    2026-11-17: "why are it and the runway no longer their solid colours"; upstream's 1.10 paint list painted only the car
    parks, the airfield was left the bare photo). Each is concrete or asphalt: by its surface tag, else by the photo."""
    PX, SIZE = 256, 256.0
    ORIGIN = -128.0

    class Surf:
        urban = None

        def __init__(self, lots):
            self.lots_ = lots

        def roads(self, la, lo):
            return [], True

        def lots(self, la, lo):
            return self.lots_

    def scene(self, surface=None):
        apron = (poly((-60, -60), (60, -60), (60, 60), (-60, 60)), "apron", "airport", {}, None)
        rw = (line((-125, -95), (125, -95)), "runway", "airport", {"width": "45"}, surface)
        return feats(intl_field(), apron, taxiway((-125, 0), (125, 0), surface=surface), rw)

    def photo(self, base):
        """The satellite's pavement: base (r, g, b) with grain and soft shadow stripes (a fixed seed)."""
        rng = np.random.RandomState(7)
        px = self.PX
        c = (np.arange(px)[None, :] * np.ones((px, 1)))
        shade = 1.0 - 0.25 * (np.sin(c / 9.0) > 0.6)                    # (shadow stripes)
        grain = 1.0 + rng.uniform(-0.12, 0.12, (px, px))
        rgb = np.asarray(base, np.float64)[None, None, :] * (shade * grain)[..., None]
        return np.clip(np.round(rgb), 0, 255).astype(np.uint8)

    def paint(self, f, rgb):
        return sf.paint_square(rgb, FRAME, self.ORIGIN, self.ORIGIN, self.SIZE, self.Surf([f]), None)

    def grid(self):
        px = self.PX
        e = (np.arange(px)[None, :] + 0.5) * self.SIZE / px + self.ORIGIN
        n = self.ORIGIN + self.SIZE - (np.arange(px)[:, None] + 0.5) * self.SIZE / px
        return np.broadcast_arrays(e, n)

    def ways_of(self, out):
        e, n = self.grid()
        taxi = (np.abs(n) < 8) & (np.abs(e) > 75) & (np.abs(e) < 118)    # (the taxiway's core, outside the apron)
        run = (np.abs(n + 95) < 18) & (np.abs(e) < 110)
        self.assertTrue(taxi.sum() > 500 and run.sum() > 500)
        return {"taxiway": out[taxi], "runway": out[run]}

    def test_taxiway_and_runway_are_solid_asphalt(self):
        f = self.scene()
        rgb = self.photo((92, 92, 94))                                  # (the photo's own asphalt, shadows and grain)
        was = rgb.copy()
        out = self.paint(f, rgb)
        self.assertTrue(np.array_equal(rgb, was), "the photo itself untouched")
        for name, got in self.ways_of(out).items():
            self.assertTrue((got == np.array(sf.AIRFIELD_ASPHALT, np.uint8)).all(), name + " one solid asphalt colour")
        self.assertLessEqual(sf.AIRFIELD_ASPHALT[0], 82, "darker than a road's pavement")

    def test_concrete_taxiways_and_runways_are_solid_concrete(self):
        # Atlanta's taxiways are pale concrete in the photo: not a dark band in their pale shoulders
        out = self.paint(self.scene(), self.photo((190, 188, 182)))
        for name, got in self.ways_of(out).items():
            self.assertTrue((got == np.array(sf.AIRFIELD_CONCRETE, np.uint8)).all(), name + " one solid concrete colour")

    def test_the_surface_tag_beats_the_photo(self):
        pale, dark = self.photo((190, 188, 182)), self.photo((92, 92, 94))
        for surface, photo, flat in (("asphalt", pale, sf.AIRFIELD_ASPHALT), ("tarmac", pale, sf.AIRFIELD_ASPHALT),
                                     ("concrete", dark, sf.AIRFIELD_CONCRETE), ("paving_stones", dark, sf.AIRFIELD_CONCRETE)):
            out = self.paint(self.scene(surface), photo)
            for name, got in self.ways_of(out).items():
                self.assertTrue((got == np.array(flat, np.uint8)).all(), (surface, name))

    def test_an_apron_is_painted_whole_and_flat(self):
        f = self.scene()
        e, n = self.grid()
        core = (np.abs(e) < 52) & (np.abs(n) < 52) & (np.abs(n) > 14)  # (inside the apron, off the taxiway across it)
        for base, flat in (((190, 188, 182), sf.AIRFIELD_CONCRETE), ((92, 92, 94), sf.AIRFIELD_ASPHALT)):
            rgb = self.photo(base)
            out = self.paint(f, rgb)
            lo = np.floor(np.array(flat, np.float64) * (1.0 - sf.APRON_DARKEN_MAX)) - 1
            hi = np.array(flat, np.float64) + 1
            vals = out[core].astype(np.float64)
            self.assertTrue(((vals >= lo) & (vals <= hi)).all(), (base, "the apron's own colour, a few joints and stains only"))
            self.assertLess(float(vals.std(axis=0).max()), 6.0, (base, "no photo shadows or grain"))
            across = (np.abs(e) < 52) & (np.abs(n) < 6)
            self.assertLess(abs(float(np.median(out[across])) - float(np.median(out[core]))), 4.0,
                            "a taxiway across the apron is the apron's surface")

    def test_no_pad_is_left_unpainted(self):
        f = self.scene()
        for base in ((190, 172, 132), (92, 92, 94)):
            rgb = self.photo(base)
            out = self.paint(f, rgb)
            mask = sf.pads_mask(FRAME, self.ORIGIN, self.ORIGIN, self.SIZE, self.PX, aeroways.pads([f])) == 255
            inner = mask.copy()
            for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1), (2, 0), (-2, 0), (0, 2), (0, -2)):
                inner &= np.roll(np.roll(mask, dr, axis=0), dc, axis=1)
            inner[:3, :] = inner[-3:, :] = False
            inner[:, :3] = inner[:, -3:] = False
            self.assertTrue(inner.sum() > 20000)
            changed = (out != rgb).any(axis=2)
            self.assertEqual(int((inner & ~changed).sum()), 0, "every pixel of every apron, taxiway and runway pad is painted")

    def test_a_square_without_an_airport_is_as_it_was(self):
        lot = feats((poly((-20, -20), (20, -20), (20, 20), (-20, 20)), "parking", "transit", {}, None))
        rgb = self.photo((190, 172, 132))
        self.assertTrue(np.array_equal(sf.photo_airfield(rgb, FRAME, self.ORIGIN, self.ORIGIN, self.SIZE, [lot]), rgb))
        self.assertIs(sf.photo_airfield(rgb, FRAME, self.ORIGIN, self.ORIGIN, self.SIZE, []), rgb)


class FilletsKernel(unittest.TestCase):
    """aeroways._fillets (earthfast 678's aero_fillets, aerofillets.rs, its one implementation) gives the fixed rings recorded
    when the Python it replaced still ran beside it and agreed to the bit (2026-12-01): ways ending on ways, on a runway,
    crossing a runway at a vertex, a shallow exit, a bent joined way; a one-point line is no line."""
    WANT = {
        "test_a_one_point_line_is_no_line": "2:e35ac096c78b6d922ffaa151",
        "test_a_t_junction_a_crossing_runway_and_a_rapid_exit": "10:67a04299406d089823fb14c3",
        "test_nothing": "0:e3b0c44298fc1c149afbf4c8",
        "test_ways_alone_meet_at_their_ends_only": "2:e35ac096c78b6d922ffaa151",
    }

    @staticmethod
    def digest(rings):
        import hashlib
        h = hashlib.sha256()
        for r in rings:
            h.update(np.ascontiguousarray(np.asarray(r, np.float64)).tobytes() + b"|")
        return f"{len(rings)}:{h.hexdigest()[:24]}"

    def same(self, ways, runways):
        ways = [(np.asarray(xy, np.float64), h) for xy, h in ways]
        runways = [(np.asarray(xy, np.float64), h) for xy, h in runways]
        rs = aeroways._fillets(ways, runways)
        self.assertEqual(self.digest(rs), self.WANT[self._testMethodName])
        return rs

    def test_nothing(self):
        self.assertEqual(self.same([], [([(0, 0), (100, 0)], 22.5)]), [])

    def test_a_t_junction_a_crossing_runway_and_a_rapid_exit(self):
        rw = [([(-2000.0, 0.0), (2000.0, 0.0)], 22.5)]
        ways = [([(0.0, 300.0), (0.0, 120.0), (0.0, 0.0)], 7.5),                    # (onto the runway square)
                ([(-500.0, 120.0), (500.0, 120.0), (900.0, 300.0)], 7.5),          # (the parallel, bent; the first ends on it)
                ([(300.0, 120.0), (600.0, 0.0)], 7.5),                              # (a rapid exit, shallow)
                ([(-300.0, -200.0), (-280.0, 0.0), (-260.0, 200.0)], 7.5)]          # (across the runway at a vertex)
        got = self.same(ways, rw)
        self.assertTrue(got)

    def test_ways_alone_meet_at_their_ends_only(self):
        self.assertTrue(self.same([([(0.0, 0.0), (0.0, 200.0)], 5.25), ([(-200.0, 200.0), (200.0, 200.0)], 7.5),
                                   ([(30.0, 10.0), (30.0, 150.0), (60.0, 170.0)], 5.25)], []) is not None)

    def test_a_one_point_line_is_no_line(self):
        ways = [([(0.0, 0.0), (0.0, 200.0)], 5.25), ([(-200.0, 200.0), (200.0, 200.0)], 7.5)]
        got = self.same(ways + [([(5.0, 5.0)], 7.5)], [([(9.0, 9.0)], 22.5)])
        self.assertEqual(self.digest(got), self.digest(aeroways._fillets([(np.asarray(xy, np.float64), h) for xy, h in ways], [])))


def field(apron=True):
    """An airport (not international) with an apron, or a field with none."""
    rows = [(poly((-900, -900), (900, -900), (900, 900), (-900, 900)), "airport", "airport", {}, None)]
    if apron:
        rows.append((poly((300, 300), (400, 300), (400, 400), (300, 400)), "apron", "airport", {}, None))
    return rows


class Shoulders(unittest.TestCase):
    """The paving past a way's mapped width (the user, 2026-11-29: Schiphol's taxiways are 44 m of concrete, the map's 23 m)."""

    def test_an_international_taxiway_gets_eight_metres_a_side(self):
        f = feats(intl_field(), taxiway((-100, 0), (100, 0)))
        got = aeroways.shoulders([f])
        self.assertTrue(covered(got, 0, 11.5 + 7.5))
        self.assertFalse(covered(got, 0, 11.5 + 8.5))
        self.assertFalse(covered(aeroways.pads([f]), 0, 11.5 + 2.0), "(the mapped paving itself unchanged)")

    def test_an_airport_with_an_apron_gets_four_a_field_without_one_none(self):
        f = feats(*field(), taxiway((-100, 0), (100, 0)))
        got = aeroways.shoulders([f])
        self.assertTrue(covered(got, 0, 7.5 + 3.5))
        self.assertFalse(covered(got, 0, 7.5 + 4.5))
        self.assertEqual(aeroways.shoulders([feats(*field(False), taxiway((-100, 0), (100, 0)))]), [])

    def test_no_runway_and_no_unpaved_way_is_widened(self):
        rw = (line((-300, -200), (300, -200)), "runway", "airport", {"width": "45"}, None)
        f = feats(intl_field(), rw, taxiway((-100, 0), (100, 0), surface="grass"))
        self.assertEqual(aeroways.shoulders([f]), [])

    def test_the_fill_radius_by_class(self):
        self.assertEqual(aeroways.fill_radius([feats(*field(), intl_field())]), aeroways.FILL_INTL_M)
        self.assertEqual(aeroways.fill_radius([feats(*field())]), aeroways.FILL_M)
        self.assertEqual(aeroways.fill_radius([feats(*field(False)), None]), 0.0)


class LeftOutPaving(unittest.TestCase):
    """Schiphol's piers: each pier's apron its own polygon, the taxilane between two of them a line, the 60 m corridor
    between them concrete; painted in the aprons' colour, under the photo's grass."""
    BROWN, GRASS = (150, 146, 138), (70, 110, 50)

    def scene(self, gap=30.0):
        a1 = (poly((-100, gap), (100, gap), (100, 100), (-100, 100)), "apron", "airport", {}, None)
        a2 = (poly((-100, -100), (100, -100), (100, -gap), (-100, -gap)), "apron", "airport", {}, None)
        return feats(intl_field(), a1, a2, taxiway((-100, 0), (100, 0), cls="taxilane"))

    def paint(self, f, rgb, x0=-128.0, y0=-128.0, size=256.0):
        return sf.photo_airfield(rgb, FRAME, x0, y0, size, [f])

    def grid(self, px=256):
        e = np.arange(px)[None, :] + 0.5 - 128.0
        n = 128.0 - (np.arange(px)[:, None] + 0.5)
        return np.broadcast_arrays(e, n)

    def test_the_corridor_between_two_aprons_is_painted_as_the_aprons(self):
        rgb = np.full((256, 256, 3), self.BROWN, np.uint8)
        out = self.paint(self.scene(), rgb)
        e, n = self.grid()
        apron = out[(np.abs(e) < 90) & (n > 40) & (n < 90)]
        corridor = out[(np.abs(e) < 80) & (np.abs(n) > 17) & (np.abs(n) < 28)]
        colour = np.median(apron, axis=0)
        self.assertTrue((corridor == colour).all(), "the corridor flat, in the apron's colour")

    def test_a_gap_wider_than_twice_the_radius_is_left(self):
        rgb = np.full((256, 256, 3), self.BROWN, np.uint8)
        f = feats(intl_field(),
                  (poly((-100, 40), (100, 40), (100, 100), (-100, 100)), "apron", "airport", {}, None),
                  (poly((-100, -100), (100, -100), (100, -40), (-100, -40)), "apron", "airport", {}, None))
        out = self.paint(f, rgb)
        e, n = self.grid()
        mid = (np.abs(e) < 80) & (np.abs(n) < 5)
        self.assertTrue((out[mid] == np.array(self.BROWN, np.uint8)).all(), "an 80 m gap with no way across it: no fill")

    def test_the_grass_the_photo_shows_stays_grass(self):
        e, n = self.grid()
        rgb = np.full((256, 256, 3), self.BROWN, np.uint8)
        grass = (np.abs(n) > 16) & (np.abs(n) < 29)
        rgb[grass] = self.GRASS
        out = self.paint(self.scene(), rgb)
        core = grass & (np.abs(n) > 18) & (np.abs(n) < 27) & (np.abs(e) < 80)
        apron = np.median(out[(np.abs(e) < 90) & (n > 40) & (n < 90)], axis=0)
        self.assertFalse((out[core] == apron).all(axis=1).any(), "no fill over the photo's grass")

    def test_a_photo_square_gets_the_same_fill_wherever_its_edges_fall(self):
        rgb = np.full((256, 256, 3), self.BROWN, np.uint8)
        f = self.scene()
        whole = self.paint(f, rgb)
        for r0, c0 in ((0, 0), (0, 128), (128, 0), (128, 128)):     # (the four quarters: row 0 north)
            got = self.paint(f, np.ascontiguousarray(rgb[r0:r0 + 128, c0:c0 + 128]), c0 - 128.0, -r0, 128.0)
            part = whole[r0:r0 + 128, c0:c0 + 128]
            differ = (np.abs(part.astype(int) - got.astype(int)).max(axis=2) > 2).mean()
            self.assertLess(differ, 0.005, (r0, c0))


    def terrain(self, f, land=sf.LOOSE):
        """The block's terrain layers on a 2 m grid over [-100, 100]² (row 0 north): paint_lots over land."""
        e, n = np.meshgrid(np.arange(-99.0, 100.0, 2.0), np.arange(99.0, -100.0, -2.0))
        la, lo, _ = FRAME.enu_to_geodetic(e.ravel(), n.ravel(), 0.0)
        idx = np.full(e.shape, land, np.uint8)
        return sf.paint_lots(idx, la.reshape(e.shape), lo.reshape(e.shape), [f]), e, n

    def test_the_corridor_is_the_aprons_terrain_layer(self):
        # (the user, 2026-11-29: "it has like a gravel kind of texture that is clearly different from the other drawn
        # concrete": the photo was painted, the ground layer under it was the bare land's)
        idx, e, n = self.terrain(self.scene())
        corridor = (np.abs(e) < 80) & (np.abs(n) > 18) & (np.abs(n) < 27)
        self.assertTrue((idx[corridor] == sf.ASPHALT).all())
        self.assertTrue((idx[(np.abs(e) < 80) & (np.abs(n) > 40)] == sf.ASPHALT).all(), "the aprons as before")

    def test_mapped_grass_in_the_corridor_keeps_its_layer_the_shoulders_do_not(self):
        idx, e, n = self.terrain(self.scene(), land=sf.GRASS)
        self.assertTrue((idx[(np.abs(e) < 80) & (np.abs(n) > 24) & (np.abs(n) < 28)] == sf.GRASS).all())
        self.assertTrue((idx[(np.abs(e) < 80) & (np.abs(n) > 9) & (np.abs(n) < 15)] == sf.ASPHALT).all(),
                        "the taxilane's shoulders (15 m / 2 + 8 m a side) paved whatever the land")

    def test_a_gap_wider_than_twice_the_radius_keeps_its_layer(self):
        f = feats(intl_field(),
                  (poly((-100, 40), (100, 40), (100, 100), (-100, 100)), "apron", "airport", {}, None),
                  (poly((-100, -100), (100, -100), (100, -40), (-100, -40)), "apron", "airport", {}, None))
        idx, e, n = self.terrain(f)
        self.assertTrue((idx[(np.abs(e) < 80) & (np.abs(n) < 5)] == sf.LOOSE).all())


class TaxiwayOnRunway(unittest.TestCase):
    """A taxiway's end out on the runway (the user, 2026-11-29: "where the taxiways extend out on to the runway tarmac, that they
    do not influence the local colour"): the runway's own colour there, and the runway's pixels no part of the taxiway's tone."""
    PALE, DARK = (190, 188, 182), (92, 92, 94)

    def scene(self, taxi_surface=None):
        rw = (line((-125, -60), (125, -60)), "runway", "airport", {"width": "45"}, None)
        return feats(intl_field(), rw, taxiway((0, 120), (0, -60), surface=taxi_surface))

    def grid(self):
        e = np.arange(256)[None, :] + 0.5 - 128.0
        n = 128.0 - (np.arange(256)[:, None] + 0.5)
        return np.broadcast_arrays(e, n)

    def test_a_concrete_taxiways_end_on_an_asphalt_runway_is_asphalt(self):
        rgb = np.full((256, 256, 3), self.DARK, np.uint8)
        out = sf.photo_airfield(rgb, FRAME, -128.0, -128.0, 256.0, [self.scene("concrete")])
        e, n = self.grid()
        on_runway = (np.abs(e) < 20) & (np.abs(n + 60) < 18)
        taxi = (np.abs(e) < 8) & (n > 20) & (n < 100)
        self.assertTrue((out[on_runway] == np.array(sf.AIRFIELD_ASPHALT, np.uint8)).all(), "the runway's colour, not the taxiway's")
        self.assertTrue((out[taxi] == np.array(sf.AIRFIELD_CONCRETE, np.uint8)).all(), "the taxiway itself still concrete")

    def test_the_runways_pixels_do_not_decide_the_taxiways_tone(self):
        e, n = self.grid()
        rgb = np.full((256, 256, 3), self.DARK, np.uint8)
        rgb[(np.abs(e) < 12) & (n > -37)] = self.PALE          # (a pale concrete taxiway in the photo, off the dark runway)
        out = sf.photo_airfield(rgb, FRAME, -128.0, -128.0, 256.0, [self.scene()])
        taxi = (np.abs(e) < 8) & (n > 20) & (n < 100)
        on_runway = (np.abs(e) < 20) & (np.abs(n + 60) < 18)
        self.assertTrue((out[taxi] == np.array(sf.AIRFIELD_CONCRETE, np.uint8)).all())
        self.assertTrue((out[on_runway] == np.array(sf.AIRFIELD_ASPHALT, np.uint8)).all())
