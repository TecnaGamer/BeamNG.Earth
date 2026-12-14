"""tq477: the corpus build pins Mapterhorn's CDN release as a player's server does (offline, no network)."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "server"), str(HERE)]
import common  # noqa: E402
import dem  # noqa: E402
import mtrelease  # noqa: E402


class PinDemCdn(unittest.TestCase):
    def setUp(self):
        self._rel = mtrelease.MT_CDN_RELEASE
        self._env = os.environ.pop("BNGE_DEM_CDN", None)
        self.addCleanup(self._restore)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _restore(self):
        mtrelease.MT_CDN_RELEASE = self._rel
        os.environ.pop("BNGE_DEM_CDN", None)
        if self._env is not None:
            os.environ["BNGE_DEM_CDN"] = self._env

    def seed(self, doc):
        d = Path(self.tmp.name) / "cdn"
        d.mkdir()
        (d / "cdn.json").write_text(json.dumps(doc))
        os.utime(d / "cdn.json")            # (fresh: the switch is read from disk, no fetch)
        return self.tmp.name

    def test_switch_file_release_is_set_and_reaches_dem(self):
        cache = self.seed({"dem": {"bngmt": {"enabled": True, "release": "0.0.13"}}})
        with mock.patch("netfetch.Fetcher.get", side_effect=AssertionError("network")):
            self.assertEqual(common.pin_dem_cdn(cache, True), "0.0.13")
        self.assertEqual(os.environ["BNGE_DEM_CDN"], "0.0.13")
        fetcher = mock.Mock()
        fetcher.get.side_effect = AssertionError("network")
        d = dem.Dem(os.path.join(cache, "dem"), fetch_workers=1, fetcher=fetcher)
        self.assertEqual(d.cdn_release, "0.0.13")       # a z10 tile now goes to the pack, not the stand-in

    def test_switch_off_or_missing_is_off(self):
        cache = self.seed({"dem": {"bngmt": {"enabled": False}}})
        self.assertIsNone(common.pin_dem_cdn(cache, True))
        self.assertEqual(os.environ["BNGE_DEM_CDN"], "off")

    def test_environment_wins(self):
        os.environ["BNGE_DEM_CDN"] = "0.0.9"
        cache = self.seed({"dem": {"bngmt": {"enabled": True, "release": "0.0.13"}}})
        self.assertEqual(common.pin_dem_cdn(cache, True), "0.0.9")

    def test_resolve_is_offline_safe_and_off_without_a_switch(self):
        with mock.patch("netfetch.Fetcher.get", side_effect=OSError("offline")):
            self.assertEqual(common.resolve_dem_cdn(self.tmp.name, True), "off")        # (no switch file at all)
            cache = self.seed({"dem": {"bngmt": {"enabled": True, "release": "0.0.13"}}})
            self.assertEqual(common.resolve_dem_cdn(cache, True), "0.0.13")

    def test_build_pins_before_the_dem_is_made(self):
        src = (HERE / "build.py").read_text()
        self.assertLess(src.index("common.pin_dem_cdn("), src.index("bw.init("))


if __name__ == "__main__":
    unittest.main()
