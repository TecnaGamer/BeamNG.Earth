"""season.amounts_for's "doy:<n>" (the mod's settings Season date 'game': message season_date) and Server.set_season_day."""
import datetime
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import season  # noqa: E402


class SeasonDateTest(unittest.TestCase):
    def test_doy_mode(self):
        today = datetime.date(2026, 11, 23)
        aug = season.amounts_for("doy:227", 50.0, today=today)
        self.assertEqual(aug, season.season_amounts(datetime.date(2026, 8, 15), 50.0))
        self.assertEqual(season.amounts_for("auto", 50.0, today=today), season.season_amounts(today, 50.0))
        self.assertLess(aug["fall"], season.amounts_for("auto", 50.0, today=today)["fall"] + 1e-9)
        self.assertEqual(season.amounts_for("doy:x", 50.0, today=today), season.season_amounts(today, 50.0))

    def test_set_season_day(self):
        import earthd
        s = SimpleNamespace(imagery=SimpleNamespace(season_mode="auto"), _season_base=None)
        f = earthd.Server.set_season_day
        self.assertTrue(f(s, 225))
        self.assertEqual(s.imagery.season_mode, "doy:225")
        self.assertFalse(f(s, 225), "unchanged")
        self.assertTrue(f(s, None))
        self.assertEqual(s.imagery.season_mode, "auto", "the server's own date again")
        fixed = SimpleNamespace(imagery=SimpleNamespace(season_mode="fall"), _season_base=None)
        self.assertFalse(f(fixed, 225))
        self.assertEqual(fixed.imagery.season_mode, "fall", "--season fall stays")


class Im:
    """The imagery's season parts (imagery.Imagery.season_now on a stand-in)."""
    chain = ()
    leaf_on = True

    def __init__(self, mode):
        self.season_mode = mode

    def season_now(self):
        import imagery
        return imagery.Imagery.season_now(self)


def photo_server(mode):
    """A server namespace that makes base photo keys (as test_ground_rules' kept kinds test)."""
    md = SimpleNamespace(highway_signs=SimpleNamespace(version=lambda: "1"), versions=lambda: {})
    return SimpleNamespace(imagery=Im(mode), _season_base=None, layout=SimpleNamespace(block=512), base_px=512,
                           tex_modes={}, tone=0, buildings=False, mapdata=md, surface=None, sea=None, airports=None,
                           lids=None, road_widths=None, grading=False)


class SeasonJobTest(unittest.TestCase):
    """A texture job takes one season spec for its lookup, its render and the key it is kept under (earthd.season_job):
    a season date arriving mid-job (set_season_day) no longer keeps the old grade under the new date's key (the owner's
    review, 2026-12-01)."""

    def test_pin(self):
        import imagery
        im = Im("auto")
        with imagery.season_pinned("doy:100"):
            im.season_mode = "doy:300"
            self.assertEqual(im.season_now(), "doy:100", "the job's spec")
            with imagery.season_pinned("fall"):
                self.assertEqual(im.season_now(), "fall")
            self.assertEqual(im.season_now(), "doy:100", "the outer pin back")
            seen = []
            import threading
            t = threading.Thread(target=lambda: seen.append(im.season_now()))
            t.start()
            t.join()
            self.assertEqual(seen, ["doy:300"], "another thread: its own (the live value)")
        self.assertEqual(im.season_now(), "doy:300", "unpinned: the live value")

    def test_base_photo_job_one_spec(self):
        from unittest import mock
        import earthd
        import revisit
        s = photo_server("auto")
        earthd.Server.set_season_day(s, 100)
        anchor = SimpleNamespace(lat=50.0, lon=10.0, zooms=[15])
        got = {}

        @earthd.season_job
        def job(srv):
            got["lookup"] = earthd.Server.base_revisit_key(srv, anchor, 0., 0.)
            earthd.Server.set_season_day(srv, 300)          # (the mod's date arriving mid-render)
            got["render"] = srv.imagery.season_now()         # (Imagery._season_inputs' mode, here)
            got["tex"] = earthd.Server.season_spec(srv)      # (a block process's tex season_mode)
            got["store"] = earthd.Server.base_revisit_key(srv, anchor, 0., 0.)
        with mock.patch.object(revisit, "ON", True):
            job(s)
            after = earthd.Server.base_revisit_key(s, anchor, 0., 0.)
        self.assertIsNotNone(got["lookup"])
        self.assertEqual(got["lookup"], got["store"], "kept under the key it was looked up with")
        self.assertEqual((got["render"], got["tex"]), ("doy:100", "doy:100"), "rendered with that grade")
        self.assertEqual(s.imagery.season_mode, "doy:300")
        self.assertNotEqual(after, got["lookup"], "the next job: the new date's key")

    def test_steps_on_other_threads(self):
        import concurrent.futures
        import earthd
        s = photo_server("doy:100")
        spec = earthd.Server.season_spec(s)
        s.imagery.season_mode = "doy:300"
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            got = pool.submit(earthd.in_season, spec, earthd.Server.season_spec, s).result()
        self.assertEqual(got, "doy:100", "base_refresh's steps: the spec it took")

    def test_jobs_are_pinned(self):
        import earthd
        for name in ("_base_photo", "_base_kept_photo", "write_base", "_quick_elsewhere", "_make_tile", "_retexture",
                     "coarse_texture"):
            self.assertTrue(hasattr(getattr(earthd.Server, name), "__wrapped__"), f"{name}: a season_job")


if __name__ == "__main__":
    unittest.main()
