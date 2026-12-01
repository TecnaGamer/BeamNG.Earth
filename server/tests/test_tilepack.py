"""tilepack.py and the imagery pack sources (cdn.py: the project's tile host): the format round trip, and a pack source
fetching a whole pack in one request from a local HTTP server, every tile of it on disk after, a missing pack every
tile a miss; cdn.chain puts the source ahead of USGS only where its switch says so."""
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cdn  # noqa: E402
import imagery  # noqa: E402
import netfetch  # noqa: E402
import tilepack  # noqa: E402


def jpeg(colour, fmt="JPEG"):
    buf = io.BytesIO()
    Image.fromarray(np.full((256, 256, 3), colour, np.uint8)).save(buf, fmt, quality=90)
    return buf.getvalue()


class FormatTest(unittest.TestCase):
    def test_round_trip_and_indices(self):
        tiles = {0: b"a", 5: b"bcd", 63: b"e" * 10}
        z, px, py, k, out = tilepack.parse(tilepack.build(12, 7, 9, 3, tiles))
        self.assertEqual((z, px, py, k), (12, 7, 9, 3))
        self.assertEqual(out, tiles)
        (pz, ppx, ppy), i = tilepack.pack_of(12, 7 * 8 + 5, 9 * 8 + 0, 3)
        self.assertEqual(((pz, ppx, ppy), i), ((12, 7, 9), 5))
        self.assertEqual(tilepack.tile_at(12, 7, 9, 3, 5), (12, 61, 72))
        with self.assertRaises(tilepack.PackError):
            tilepack.parse(b"nope")


class PackSourceTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="packsrv_")
        p = os.path.join(self.root, "s2wc", "v1", tilepack.path(12, 10, 20))
        os.makedirs(os.path.dirname(p))
        with open(p, "wb") as fh:
            fh.write(tilepack.build(12, 10, 20, 3, {0: jpeg(120), 9: jpeg(60)}))
        p13 = os.path.join(self.root, "s2wc", "v1", tilepack.path(13, 20, 40))   # (zoom 13: WebP tiles)
        os.makedirs(os.path.dirname(p13))
        with open(p13, "wb") as fh:
            fh.write(tilepack.build(13, 20, 40, 3, {0: jpeg(90, "WEBP"), 63: jpeg(200, "WEBP")}))
        root = self.root
        self.hits = []
        hits = self.hits

        class H(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **kw):
                super().__init__(*a, directory=root, **kw)

            def log_request(self, *a):
                hits.append(self.path)

            def log_message(self, *a):
                pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.src = imagery.Source("packtest", base + "/s2wc/v1/{z}/{px}/{py}.bngp", 13, "test", pack=3,
                                  max_view_zoom=13)
        imagery.SOURCES["packtest"] = self.src
        self.addCleanup(imagery.SOURCES.pop, "packtest", None)
        self.cache = tempfile.mkdtemp(prefix="packcache_")
        pol = {"127.0.0.1": netfetch.HostPolicy(rate=100.0, burst=100.0, max_conc=4, daily_budget=1000,
                                                allow_prefetch=True, offline_ok=True, binary=True)}
        self.im = imagery.Imagery(self.cache, ["packtest"], fetcher=netfetch.Fetcher(policies=pol))

    def test_one_request_for_the_pack(self):
        a = (self.src, 12, 80, 160)          # index 0 of pack (12, 10, 20)
        b = (self.src, 12, 81, 161)          # index 9
        c = (self.src, 12, 82, 160)          # index 2: no tile in the pack
        got = self.im.tiles([a])
        self.assertIsNotNone(got[a])
        self.assertTrue(abs(int(got[a].rgb.mean()) - 120) < 4)
        got = self.im.tiles([b, c])
        self.assertTrue(abs(int(got[b].rgb.mean()) - 60) < 4)
        self.assertIsNone(got[c])
        self.assertEqual(len([h for h in self.hits if h.endswith(".bngp")]), 1)

    def test_webp_tiles(self):
        a = (self.src, 13, 160, 320)         # index 0 of pack (13, 20, 40)
        b = (self.src, 13, 167, 327)         # index 63
        got = self.im.tiles([a, b])
        self.assertTrue(abs(int(got[a].rgb.mean()) - 90) < 4)
        self.assertTrue(abs(int(got[b].rgb.mean()) - 200) < 4)
        self.assertEqual(len([h for h in self.hits if h.endswith(".bngp")]), 1)

    def test_missing_pack_is_a_miss_for_every_tile(self):
        k = (self.src, 12, 8 * 11, 8 * 20)   # pack (12, 11, 20) is not there
        self.assertIsNone(self.im.tiles([k])[k])
        k2 = (self.src, 12, 8 * 11 + 3, 8 * 20 + 4)
        self.assertIsNone(self.im.tiles([k2])[k2])
        self.assertEqual(len([h for h in self.hits if h.endswith(".bngp")]), 1)


class SwitchTest(unittest.TestCase):
    def test_chain_by_switch(self):
        d = tempfile.mkdtemp(prefix="cdnsw_")
        os.makedirs(os.path.join(d, "cdn"))
        names = ["md6in", "naip", "usgs", "eox2016"]
        fine = ["md6in", "naip", "bngs2", "usgs", "bngs2fine", "eox2016"]
        self.addCleanup(os.environ.pop, "BNGE_S2_FINE", None)
        os.environ.pop("BNGE_S2_FINE", None)
        for doc, want in (({"imagery": {"bngs2": {"enabled": True}}}, fine),
                          ({"imagery": {"bngs2": {"enabled": True, "fine": False}}},
                           ["md6in", "naip", "bngs2", "usgs", "eox2016"]),
                          ({"imagery": {"bngs2": {"enabled": False}}}, names), ({}, names),
                          ({"imagery": {"bngs2": {"enabled": True}}}, fine)):     # (again: a chain of its own)
            with open(os.path.join(d, "cdn", "cdn.json"), "w") as fh:
                json.dump(doc, fh)
            self.assertEqual(list(cdn.chain(names, None, d)), want)

    def test_stale_switch_if_error(self):
        """A copy past SWITCH_TTL_S is used when the net fails (offline, an HTTP error, a malformed answer) without a
        build fault, the net asked again only after the backoff; an answer replaces the copy. No copy: {} (off)."""
        import revisit
        import time

        class Site:
            def __init__(self):
                self.calls, self.answer = [], netfetch.Offline

            def get(self, url, kind="demand", max_bytes=None):
                self.calls.append(url)
                if isinstance(self.answer, type):
                    raise self.answer(f"down: {url}", url, "raw.githubusercontent.com")
                return mock.Mock(body=self.answer)
        d = tempfile.mkdtemp(prefix="cdnsw_")
        os.makedirs(os.path.join(d, "cdn"))
        path = os.path.join(d, "cdn", "cdn.json")
        with open(path, "w") as fh:
            json.dump({"imagery": {"bngs2": {"enabled": True}}}, fh)
        old = time.time() - cdn.SWITCH_TTL_S - 60
        os.utime(path, (old, old))
        fresh = {"lock": cdn._refresh["lock"], "backoff": netfetch.Backoff(cdn.SWITCH_TTL_S / 6, cdn.SWITCH_TTL_S)}
        with mock.patch.object(cdn, "_refresh", fresh):
            for answer in (netfetch.Offline, netfetch.FetchFailed, b"<html>"):
                fresh["backoff"].ok()
                site = Site()
                site.answer = answer
                f0 = revisit.faults()
                with revisit.scope() as b:
                    self.assertEqual(cdn.switch(site, d), {"imagery": {"bngs2": {"enabled": True}}}, "the stale copy")
                    self.assertEqual(cdn.switch(site, d), {"imagery": {"bngs2": {"enabled": True}}})
                self.assertEqual(len(site.calls), 1, "asked once: then not before the backoff")
                self.assertTrue(b.complete, f"{answer}: no build short ({b.why_not()})")
                self.assertEqual(revisit.faults(), f0)
            fresh["backoff"].until = time.monotonic() - 1        # (the backoff passed)
            cdn.switch(site, d)
            self.assertEqual(len(site.calls), 2, "asked again after the backoff")
            self.assertEqual(fresh["backoff"].failures, 2)
            fresh["backoff"].until = time.monotonic() - 1
            site.answer = json.dumps({"imagery": {}}).encode()
            self.assertEqual(cdn.switch(site, d), {"imagery": {}}, "an answer replaces it")
            self.assertLess(time.time() - os.path.getmtime(path), 60)
            self.assertEqual(fresh["backoff"].failures, 0)
            os.remove(path)
            site.answer = netfetch.Offline
            self.assertEqual(cdn.switch(site, d), {}, "no copy: off, as before")

    def test_s2_can_be_a_fallback_without_losing_other_sources(self):
        names = ["naip", "usgs", "eox2023"]
        doc = {"imagery": {"bngs2": {"enabled": True}}}
        with mock.patch.dict(os.environ, {"BNGE_S2_CDN": "fallback"}), mock.patch.object(cdn, "switch", return_value=doc):
            self.assertEqual(cdn.chain(names, None, None), ("naip", "usgs", "bngs2", "eox2023", "bngs2fine"))

    def test_max_zoom_by_switch(self):
        d = tempfile.mkdtemp(prefix="cdnsw_")
        os.makedirs(os.path.join(d, "cdn"))
        self.addCleanup(os.environ.pop, imagery.S2_MAX_ZOOM_ENV, None)
        self.addCleanup(imagery.set_s2_max_zoom, 12)
        names = ["naip", "usgs", "eox2016"]
        for doc, want in (({"enabled": True}, 12), ({"enabled": True, "max_zoom": 13}, 13),
                          ({"enabled": True, "max_zoom": 99}, 14), ({"enabled": True, "max_zoom": "x"}, 12)):
            imagery.set_s2_max_zoom(12)
            with open(os.path.join(d, "cdn", "cdn.json"), "w") as fh:
                json.dump({"imagery": {"bngs2": doc}}, fh)
            self.assertIn("bngs2", cdn.chain(names, None, d))
            s = imagery.SOURCES["bngs2"]
            self.assertEqual((s.max_zoom, s.max_view_zoom), (want, want))
            f = imagery.SOURCES["bngs2fine"]        # (its second place: the same zoom, every finer view)
            self.assertEqual((f.max_zoom, f.max_view_zoom, f.enlarge_only), (want, 99, True))
            self.assertEqual(os.environ.get(imagery.S2_MAX_ZOOM_ENV), "12" if want == 12 else str(want))
            # an Imagery made now (a spawned block worker imports imagery afresh: the environment) asks zoom want
            im = imagery.Imagery(d, ["bngs2"], fetcher=netfetch.Fetcher(offline=True))
            self.assertEqual(im.chain[0].max_view_zoom, want)


if __name__ == "__main__":
    unittest.main()
