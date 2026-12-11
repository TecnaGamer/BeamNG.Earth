"""tq457 (A): the IGN WFS lane (roadz's BD TOPO road heights, bdtopo's buildings) faults a build once, when the logical
request fails, never for an attempt a later 200 makes good (netfetch get(..., retry_fault="final")); and a 200 that is
not a whole feature page (roadz.wfs_page: no feature list, an exception envelope, counts that do not add up) is a failed
read (SurveyDataError), so a cell is never saved, and a plan never kept, on a page the service did not mean.

The page shapes are the real service's (tests/fixtures/ign_wfs_pages.json: data.geopf.fr GetFeature answers captured
2026-12-10, ~/bnge-tests/ign-capture/LOG.txt). No network: a fake fetcher, or netfetch's FakeTransport."""
import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bdtopo  # noqa: E402
import fast  # noqa: E402
import geodesy  # noqa: E402
import grading  # noqa: E402
import mapcells  # noqa: E402
import plancache  # noqa: E402
import revisit  # noqa: E402
import roadz  # noqa: E402
from test_grading import FakeMD  # noqa: E402
from test_roads import features  # noqa: E402

EF = getattr(fast._ef, "VERSION", 0) if fast.AVAILABLE else 0
PAGES = json.loads((Path(__file__).resolve().parent / "fixtures" / "ign_wfs_pages.json").read_text("utf-8"))
PARIS = (48.8563, 2.3505)           # (inside the captured pages' bbox)


def page(name, **change):
    d = copy.deepcopy(PAGES[name])
    for k, v in change.items():
        if v is None:
            d.pop(k, None)
        else:
            d[k] = v
    return d


def _startindex(url):
    return int(url.split("STARTINDEX=", 1)[1].split("&", 1)[0])


class Res:
    def __init__(self, body):
        self.body, self.headers = body, {}


class PageFetcher:
    """get(url): the page answering its STARTINDEX (pages: {startindex: dict or bytes}); the keywords each call had."""

    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get(self, url, kind="demand", headers=None, lane=None, **kw):
        self.calls.append(dict(kw, lane=lane, start=_startindex(url)))
        got = self.pages[_startindex(url)]
        return Res(got if isinstance(got, bytes) else json.dumps(got).encode("utf-8"))


class WfsPageTest(unittest.TestCase):
    """roadz.wfs_page(d, start, count): (features, numberMatched or None) of a real feature page, else SurveyDataError."""

    def ok(self, d, start, count, n):
        feats, nm = roadz.wfs_page(d, start, count)
        self.assertEqual(len(feats), n)
        return nm

    def bad(self, d, start=0, count=3):
        with self.assertRaises(roadz.SurveyDataError):
            roadz.wfs_page(d, start, count)

    def test_the_services_pages_pass(self):
        self.assertEqual(self.ok(PAGES["road_full"], 0, 3, 3), 5)
        self.assertEqual(self.ok(PAGES["road_last"], 3, 3, 2), 5)
        self.assertEqual(self.ok(PAGES["road_past_end"], 6, 3, 0), 5, "a page asked past the end: empty, valid")
        self.assertEqual(self.ok(PAGES["road_empty"], 0, 1000, 0), 0)
        self.assertEqual(self.ok(PAGES["bat_full"], 0, 2, 2), 3)
        self.assertEqual(self.ok(PAGES["bat_last"], 2, 2, 1), 3)
        self.assertEqual(self.ok(PAGES["bat_empty"], 0, 5000, 0), 0)

    def test_without_counts_only_the_list_is_checked(self):
        self.assertIsNone(self.ok(page("road_full", numberMatched=None, numberReturned=None), 0, 3, 3))
        self.ok(page("road_full", numberMatched="unknown"), 0, 3, 3)        # (WFS 2.0's "unknown": not counted)

    def test_no_feature_list_is_refused(self):
        for d in ({}, [], "x", None, {"features": None, "type": "FeatureCollection"},
                  {"type": "FeatureCollection"}, {"type": "FeatureCollection", "features": {}},
                  page("road_full", type=None), page("road_full", type="Feature")):
            self.bad(d)

    def test_an_exception_envelope_is_refused(self):
        for k in ("exception", "exceptions", "error"):
            self.bad({"type": "FeatureCollection", "features": [], "numberMatched": 0, "numberReturned": 0,
                      k: "InvalidParameterValue"})

    def test_counts_that_do_not_add_up_are_refused(self):
        self.bad(page("road_full", numberReturned=2))
        self.bad(page("road_full", numberReturned=True))
        self.bad(page("road_full", numberReturned="3"))
        self.bad(page("road_full", features=[], numberReturned=0), 0, 3)     # (a first page [] of 5 matched)
        self.bad(page("road_last", features=[], numberReturned=0), 3, 3)     # (a last page short of its 2)
        self.bad(page("road_full", features=PAGES["road_full"]["features"][:2], numberReturned=2), 0, 3)


class RoadzIgnTest(unittest.TestCase):
    """RoadZ.lines("ign", key): every page checked; a bad one (later pages too) is a failed read: None, one fault,
    nothing saved (read again next time)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.key = mapcells.cell_of(*PARIS)
        p = mock.patch.object(roadz, "WFS_PAGE", 3)         # (the captured pages' COUNT)
        p.start()
        self.addCleanup(p.stop)

    def lines(self, pages):
        fx = PageFetcher(pages)
        rz = roadz.RoadZ(self.dir, fx)
        n0 = revisit.faults()
        with revisit.scope() as b:
            got = rz.lines("ign", self.key)
        return got, revisit.faults() - n0, b.n, os.path.exists(rz._path("ign", self.key)), fx

    def test_whole_pages_saved(self):
        got, d, n, saved, fx = self.lines({0: PAGES["road_full"], 3: PAGES["road_last"]})
        self.assertEqual(len(got), 5)
        self.assertEqual((d, n, saved), (0, 0, True))
        self.assertEqual([c.get("retry_fault") for c in fx.calls], ["final", "final"])
        self.assertEqual([c["lane"] for c in fx.calls], [roadz.WFS_LANE] * 2)

    def test_full_last_page_then_past_end(self):
        got, d, n, saved, fx = self.lines({0: page("road_full", numberMatched=6, totalFeatures=6),
                                           3: page("road_full", numberMatched=6, totalFeatures=6),
                                           6: page("road_past_end", numberMatched=6, totalFeatures=6)})
        self.assertEqual((len(got), d, saved), (6, 0, True))
        self.assertEqual([c["start"] for c in fx.calls], [0, 3, 6])

    def test_empty_cell_saved(self):
        got, d, n, saved, _ = self.lines({0: PAGES["road_empty"]})
        self.assertEqual((len(got), d, n, saved), (0, 0, 0, True))

    def test_bad_first_page_not_saved(self):
        for bad in ({}, {"features": None}, b"{}", page("road_full", features=[], numberReturned=0)):
            got, d, n, saved, _ = self.lines({0: bad})
            self.assertIsNone(got, bad)
            self.assertEqual((n, saved), (1, False), bad)
            self.assertGreaterEqual(d, 1)

    def test_bad_later_page_not_saved(self):
        for bad in ({}, page("road_last", features=[], numberReturned=0),
                    page("road_last", numberMatched=7, totalFeatures=7)):     # (short for its own count: 2 of 3)
            got, d, n, saved, _ = self.lines({0: PAGES["road_full"], 3: bad})
            self.assertIsNone(got, bad)
            self.assertEqual((n, saved), (1, False), bad)

    def test_count_changed_between_pages_not_saved(self):
        # (a later page whole for its own count (3 at STARTINDEX 3 of 7) but of another total: wfs_matched's refusal)
        later = page("road_full", numberMatched=7, totalFeatures=7)
        roadz.wfs_page(later, 3, 3)
        got, d, n, saved, _ = self.lines({0: PAGES["road_full"], 3: later})
        self.assertIsNone(got)
        self.assertEqual((n, saved), (1, False))

    def test_empty_page_without_total_after_one_not_saved(self):
        # (Codex rv1 P2: a full first page of 5 matched, then an empty page with no numeric total: 3 of 5 read)
        for tot in (None, "unknown", "5"):
            later = page("road_past_end", numberMatched=tot, totalFeatures=tot)
            if tot is None:
                later.pop("numberMatched", None)
            got, d, n, saved, _ = self.lines({0: PAGES["road_full"], 3: later})
            self.assertIsNone(got, tot)
            self.assertEqual((n, saved), (1, False), tot)

    def test_total_below_the_features_read_not_saved(self):
        # (no total on the first page, then a total under the 3 already read on an empty page whole for it)
        got, d, n, saved, _ = self.lines({0: page("road_full", numberMatched=None, totalFeatures=None),
                                          3: page("road_past_end", numberMatched=2, totalFeatures=2)})
        self.assertIsNone(got)
        self.assertEqual((n, saved), (1, False))

    def test_pages_without_totals_saved(self):
        got, d, n, saved, _ = self.lines({0: page("road_full", numberMatched=None, totalFeatures=None),
                                          3: page("road_last", numberMatched=None, totalFeatures=None)})
        self.assertEqual((len(got), d, n, saved), (5, 0, 0, True))


class WfsTotalTest(unittest.TestCase):
    """roadz.wfs_matched(prev, nm, read) / wfs_done(nm, read): a cell's total across its pages."""

    def test_rules(self):
        self.assertEqual(roadz.wfs_matched(None, 5, 3), 5)
        self.assertEqual(roadz.wfs_matched(5, 5, 5), 5)
        self.assertIsNone(roadz.wfs_matched(None, None, 3))
        for prev, nm, read in ((5, None, 3), (5, 7, 3), (5, 4, 5), (None, 2, 3)):
            with self.assertRaises(roadz.SurveyDataError, msg=(prev, nm, read)):
                roadz.wfs_matched(prev, nm, read)
        roadz.wfs_done(None, 3)
        roadz.wfs_done(5, 5)
        for nm, read in ((5, 3), (5, 6)):
            with self.assertRaises(roadz.SurveyDataError, msg=(nm, read)):
                roadz.wfs_done(nm, read)


@unittest.skipUnless(EF >= bdtopo.NATIVE, "earthfast bdtopo_points")
class BdtopoPageTest(unittest.TestCase):
    """bdtopo.Source.load: the same check of every page; a bad one: None, nothing saved (asked again after RETRY_S)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.key = mapcells.cell_of(*PARIS)
        p = mock.patch.object(bdtopo, "PAGE", 2)            # (the captured pages' COUNT)
        p.start()
        self.addCleanup(p.stop)

    def load(self, pages):
        fx = PageFetcher(pages)
        s = bdtopo.Source(self.dir, fx)
        return s.load(self.key), os.path.exists(s.path(self.key)), fx

    def test_whole_pages_saved(self):
        got, saved, fx = self.load({0: PAGES["bat_full"], 2: PAGES["bat_last"]})
        self.assertEqual((got.n, saved), (3, True))
        self.assertEqual([c.get("retry_fault") for c in fx.calls], ["final", "final"])

    def test_empty_cell_saved(self):
        got, saved, _ = self.load({0: PAGES["bat_empty"]})
        self.assertEqual((got.n, saved), (0, True))

    def test_bad_first_page_not_saved(self):
        for bad in ({}, {"features": None}, page("bat_full", features=[], numberReturned=0)):
            got, saved, _ = self.load({0: bad})
            self.assertEqual((got, saved), (None, False), bad)

    def test_bad_later_page_not_saved(self):
        for bad in ({}, page("bat_last", features=[], numberReturned=0)):
            got, saved, _ = self.load({0: PAGES["bat_full"], 2: bad})
            self.assertEqual((got, saved), (None, False), bad)

    def test_empty_page_without_total_after_one_not_saved(self):
        # (Codex rv1 P2: a full first page of 3 matched, then an empty page with no numeric total: 2 of 3 read)
        for tot in (None, "unknown"):
            later = page("bat_last", features=[], numberReturned=0, numberMatched=tot, totalFeatures=tot)
            got, saved, _ = self.load({0: PAGES["bat_full"], 2: later})
            self.assertEqual((got, saved), (None, False), tot)

    def test_total_below_the_features_read_not_saved(self):
        got, saved, _ = self.load({0: page("bat_full", numberMatched=None, totalFeatures=None),
                                   2: page("bat_last", features=[], numberReturned=0, numberMatched=1,
                                           totalFeatures=1)})
        self.assertEqual((got, saved), (None, False))

    def test_full_last_page_then_past_end(self):
        full = page("bat_full", numberMatched=4, totalFeatures=4)
        got, saved, fx = self.load({0: full, 2: full,
                                    4: page("bat_last", features=[], numberReturned=0, numberMatched=4,
                                            totalFeatures=4)})
        self.assertEqual((got.n, saved), (4, True))
        self.assertEqual([c["start"] for c in fx.calls], [0, 2, 4])


# ---- end to end: a cell's plans after a retried survey read equal those after a first-try one ----
FR = geodesy.EnuFrame(45.1885, 5.7245, 0.0)        # (Grenoble: roadz.FR_BOUNDS, outside Switzerland's box)
FLAT = 210.0
ROADS = [[(-300.0, 20.0), (300.0, 20.0)], [(0.0, -300.0), (0.0, 300.0)]]


def fr_features():
    f = features(ROADS, ["residential", "secondary"])
    xy = np.concatenate([np.asarray(ln, np.float64) for ln in ROADS])
    la, lo, _ = FR.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)
    f.lonlat[:] = np.c_[lo, la]
    return f


def survey_body():
    """BD TOPO's answer over the map's roads: ground lines 1.5 m over our datum with a 4 m swell (so the plans differ
    from the coarse DEM's)."""
    feats = []
    for ln in ROADS:
        (x0, y0), (x1, y1) = ln
        t = np.linspace(0.0, 1.0, 121)
        x, y = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
        la, lo, _ = FR.enu_to_geodetic(x, y, 0.0)
        z = FLAT + 1.5 + 4.0 * np.sin((x + y) / 90.0)
        feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": [
            [float(a), float(b), round(float(c), 2)] for a, b, c in zip(lo, la, z)]},
            "properties": {"position_par_rapport_au_sol": "0", "cpx_numero": None,
                           "nom_collaboratif_gauche": None, "fictif": False}})
    return json.dumps({"type": "FeatureCollection", "features": feats, "totalFeatures": len(feats),
                       "numberMatched": len(feats), "numberReturned": len(feats), "timeStamp": "x",
                       "crs": None}).encode("utf-8")


class Dem:
    def coarse_at(self, lat, lon):
        return True

    def sample(self, la, lo, zoom=None, progress=None):
        return np.full(np.shape(la), FLAT, np.float64)


class DemMD(FakeMD):
    def __init__(self, feats):
        super().__init__(feats)
        self.dem = Dem()


@unittest.skipUnless(EF >= roadz.NATIVE, "earthfast roadz kernels")
class RetriedSurveyPlanTest(unittest.TestCase):
    """Two isolated roots plan the same French cell from BD TOPO's heights through the real Grader and PlanCache: one
    read its survey at the first try, the other after a reset. Both plans are whole and kept, with equal bytes, and
    a later run reads them without planning. A retry answered by a 200 without a feature list: short, nothing kept."""

    def setUp(self):
        self.old = roadz.PROVIDER
        self.addCleanup(setattr, roadz, "PROVIDER", self.old)
        self.addCleanup(os.environ.pop, plancache.RUN_ENV, None)
        t = np.linspace(-200.0, 200.0, 50)
        la, lo, _ = FR.enu_to_geodetic(t, np.full(50, 20.0), 0.0)
        self.la, self.lo = np.asarray(la), np.asarray(lo)

    def root(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def plan(self, root, script, run="r1", md=None, provider=True):
        """(heights, grader, RoadZ, transport) of one root's run; script: the IGN host's answers (netfetch)."""
        import test_netfetch
        os.environ[plancache.RUN_ENV] = run
        md = md or DemMD(fr_features())
        rz = tr = None
        if provider:
            f, _clock, _sleep, tr = test_netfetch.fetcher({"data.geopf.fr": list(script)})
            rz = roadz.RoadZ(root, f, md)
            rz.enabled = True
        roadz.PROVIDER = rz
        g = grading.Grader(FR, md, lambda la_, lo_: FLAT + 0.0 * np.asarray(la_))
        g.shared = plancache.for_grader(root, g, None, None)
        z = g.apply(self.la, self.lo, np.full(len(self.la), FLAT))
        return z, g, rz, tr

    def keys(self, g):
        return sorted({k for pl, idx in g.store.planners_of(self.la, self.lo)
                       for k in pl._keys(self.la[idx], self.lo[idx])})

    def kept(self, root, g):
        out = []
        for k in self.keys(g):
            got = revisit.load(root, "plans", g.shared._revisit_key(k))
            out.append(None if got is None else got[0].get("plans.npz"))
        return out

    def test_retried_survey_plans_kept_equal(self):
        body = survey_body()
        ra, rb = self.root(), self.root()
        za, ga, _rza, tra = self.plan(ra, [(200, {}, body, 0)])
        zb, gb, _rzb, trb = self.plan(rb, [ConnectionResetError("reset"), (200, {}, body, 0)])
        self.assertEqual(len(trb.calls), len(tra.calls) + 1, "root B: one reset, then the same reads")
        z0, *_ = self.plan(self.root(), [], provider=False)
        self.assertFalse(np.array_equal(za, z0), "the survey's heights reached the plans")
        for g in (ga, gb):
            for k in self.keys(g):
                self.assertFalse(g.shared.is_short(k), k)
        ka, kb = self.kept(ra, ga), self.kept(rb, gb)
        self.assertTrue(ka and all(x is not None for x in ka), "root A's plans kept")
        self.assertTrue(all(x is not None for x in kb), "root B's plans kept (the retry made good)")
        self.assertEqual(ka, kb, "the kept plans' bytes")
        self.assertEqual(za.tobytes(), zb.tobytes())
        md = DemMD(fr_features())           # (a later run, the survey's host down: read from the revisit cache)
        zn, *_ = self.plan(rb, [ConnectionResetError("reset")], run="next", md=md)
        self.assertEqual(md.calls, 0, "read from the revisit cache, nothing planned")
        self.assertEqual(zn.tobytes(), zb.tobytes())

    def test_retry_answered_without_features_short_and_unsaved(self):
        rb = self.root()
        _z, g, rz, _tr = self.plan(rb, [ConnectionResetError("reset"), (200, {}, b"{}", 0)])
        self.assertTrue(self.keys(g), "the cell's plan keys")
        self.assertTrue(all(g.shared.is_short(k) for k in self.keys(g)), "short")
        self.assertTrue(all(x is None for x in self.kept(rb, g)), "not kept")
        cells = [os.path.join(dp, n) for dp, _dn, fs in os.walk(rz.dir) for n in fs if n.endswith(".npz")] \
            if rz.dir and os.path.isdir(rz.dir) else []
        self.assertEqual(cells, [], "no survey cell saved from a page without features")


if __name__ == "__main__":
    unittest.main()
