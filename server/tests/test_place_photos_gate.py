"""placephotos.py's limits (our review of PR #1566): nothing while the player's saved settings do not allow photos, also
for a message sent past the mod and for a batch the switch stops half way; the player's token only in Mapillary's
request header; a kept answer keyed by all it depends on; bounded batches, late and closed ones dropped; failures not
remembered; names in any script; the credit's links; other hosts, redirects and region names kept out."""
import asyncio
import io
import json
import logging
import os
import sys
import tempfile
import threading
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import experimental  # noqa: E402
import netfetch  # noqa: E402
import placephotos as pp  # noqa: E402
import revisit  # noqa: E402

NOW = 1795262400.0
SHOP = (45.4039, -75.6890)
KEY = "MLY|12|abcdef0123"           # (made up)
PAGES = {"1": {"title": "File:Aberdeen Pavilion.jpg", "index": 1, "imageinfo": [{
    "thumburl": "https://upload.wikimedia.org/a.jpg", "url": "https://upload.wikimedia.org/o.jpg",
    "descriptionurl": "https://commons.wikimedia.org/wiki/File:Aberdeen_Pavilion.jpg",
    "extmetadata": {"Artist": {"value": "<b>Ann</b>"}, "LicenseShortName": {"value": "CC BY-SA 4.0"},
                    "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0"}}}]}}


def jpeg(color=(9, 9, 9)):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (900, 700), color).save(out, "JPEG")
    return out.getvalue()


JPEG = jpeg()
STREET = {"id": 77, "thumb_1024_url": "https://scontent-yyz1-1.xx.fbcdn.net/m1/77.jpg", "computed_compass_angle": 0,
          "computed_geometry": {"coordinates": [SHOP[1] - 7.4 / 78100, SHOP[0] - 18.3 / 111195]},
          "captured_at": 1717200000000, "creator": {"username": "u"}}


class Net:
    """A PhotoNet's get(): answers by host; before(url) runs first."""

    def __init__(self, pages=PAGES, street=None, before=None, bad=()):
        self.pages, self.street, self.before, self.bad = pages, street, before, set(bad)
        self.calls = []

    def get(self, url, kind="demand", headers=None, max_bytes=None):
        self.calls.append((url, dict(headers or {})))
        if self.before:
            self.before(url)
        host = urlsplit(url).hostname
        if host in self.bad or url in self.bad:
            raise netfetch.FetchFailed(f"{url}: HTTP 500", url, host)
        if host == "commons.wikimedia.org":
            d = self.pages if "error" in self.pages or not self.pages else {"query": {"pages": self.pages}}
            return types.SimpleNamespace(body=json.dumps(d or {"batchcomplete": ""}).encode())
        if host == "graph.mapillary.com":
            return types.SimpleNamespace(body=json.dumps({"data": [self.street] if self.street else []}).encode())
        return types.SimpleNamespace(body=JPEG)


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = t.name
        self.photo_dir = os.path.join(self.root, "photos")

    def save(self, text):
        d = os.path.join(self.root, experimental.SETTINGS_FILE[0])
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, experimental.SETTINGS_FILE[1]), "w", encoding="utf-8") as f:
            f.write(text)

    def on(self, yes=True):
        self.save(json.dumps({"addonPhotos": yes}))

    def find(self, net, wanted, token=None, job=None, now=NOW):
        return pp.Photos(net, self.root, clock=lambda: now).find(wanted, token, job or pp.Job(lambda: True))


class Consent(Case):
    def test_only_a_saved_yes(self):
        self.assertFalse(pp.allowed(self.root), "no settings file")
        self.assertFalse(pp.allowed(None))
        for text in ("{", "[]", "{}", '{"addonPhotos": false}', '{"addonPhotos": "maybe"}', '{"addonPhotos": null}'):
            self.save(text)
            self.assertFalse(pp.allowed(self.root), text)
        self.on()
        self.assertTrue(pp.allowed(self.root))

    def conn(self, net):
        import earthd
        c = object.__new__(earthd.Connection)
        sent = []
        c.send = sent.append
        c.s = types.SimpleNamespace(net=types.SimpleNamespace(offline_flag=False), root=self.root, user_dir=self.root,
                                    photo_lookups=None, photo_jobs=pp.Jobs())
        self.addCleanup(lambda: c.s.photo_lookups and c.s.photo_lookups[1].shutdown())
        return c, sent

    def ask(self, c, rid=1, n=1, **more):
        return c.place_photos({"id": rid, "places": [{"id": f"p{i}", "lat": SHOP[0] + i, "lon": SHOP[1],
                                                      "name": "Aberdeen Pavilion"} for i in range(n)], **more})

    def test_a_direct_request_while_off_reaches_nothing(self):
        """A message that never passed the mod's own check: refused here, before a lookup, thread or folder exists."""
        net = Net()
        with mock.patch.object(pp, "PhotoNet", lambda **kw: net):
            c, sent = self.conn(net)
            for setting in (None, False, "maybe"):
                if setting is not None:
                    self.on(setting)
                asyncio.run(self.ask(c, n=2, mapillaryToken=KEY))
                self.assertEqual(sent[-1], {"type": "place_photos_result", "id": 1, "photos": [], "missing": ["p0", "p1"],
                                            "error": pp.PHOTOS_OFF})
            self.assertIsNone(c.s.photo_lookups)
            self.assertEqual((net.calls, os.path.exists(self.photo_dir)), ([], False))
            self.on()
            asyncio.run(self.ask(c))
            self.assertEqual([p["id"] for p in sent[-1]["photos"]], ["p0"])
            n = len(net.calls)
            self.on(False)
            asyncio.run(self.ask(c))
            self.assertEqual((sent[-1]["photos"], len(net.calls)), ([], n), "a kept photo is not shown either")

    def test_switched_off_half_way(self):
        self.on()
        images = []

        def before(url):
            if "upload." in url:
                images.append(url)
                self.on(False)
        net = Net(before=before)
        wanted = [(f"p{i}", SHOP[0] + i, SHOP[1], "Aberdeen Pavilion") for i in range(4)]
        found, missing, error = self.find(net, wanted, job=pp.Job(lambda: pp.allowed(self.root)))
        self.assertEqual(([p["id"] for p in found], missing, error), (["p0"], ["p1", "p2", "p3"], pp.PHOTOS_OFF))
        self.assertEqual(len(net.calls), 2, "the first place's lookup and picture, nothing after")

    def test_no_request_without_the_check(self):
        job = pp.Job(lambda: False)
        net, photos = Net(), None
        photos = pp.Photos(net, self.root)
        with self.assertRaises(pp.Stop):
            photos._look(pp.GatedNet(net, job), *SHOP, "Aberdeen Pavilion", KEY, NOW)
        with self.assertRaises(pp.Stop):
            photos._image(pp.GatedNet(net, job), "https://upload.wikimedia.org/a.jpg")
        self.assertEqual(net.calls, [])

    def test_bounded_batches_and_a_closed_connection(self):
        self.on()
        go, seen = threading.Event(), threading.Event()

        def before(url):
            seen.set()
            go.wait(10)
        net = Net(before=before)
        with mock.patch.object(pp, "PhotoNet", lambda **kw: net):
            c, sent = self.conn(net)

            async def run():
                tasks = [asyncio.create_task(self.ask(c, rid=i)) for i in range(pp.JOBS_PER_CONNECTION + 1)]
                await asyncio.get_running_loop().run_in_executor(None, seen.wait, 10)
                await asyncio.sleep(0)
                self.assertEqual([(m["id"], m["error"]) for m in sent], [(pp.JOBS_PER_CONNECTION, pp.BUSY)])
                for t in tasks:         # (as Connection.close does)
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            try:
                asyncio.run(run())
            finally:
                go.set()
            c.s.photo_lookups[1].shutdown()
        self.assertEqual(c.s.photo_jobs.held, {})
        self.assertEqual(len(net.calls), 1, "the closed connection's other requests were never made")
        self.assertEqual(len(sent), 1)

    def test_global_bound_over_connections(self):
        jobs = pp.Jobs()
        got = [jobs.take(f"c{i // 2}") for i in range(pp.JOBS_MAX + 1)]
        self.assertEqual(got, [True] * pp.JOBS_MAX + [False])
        jobs.give("c0")
        self.assertTrue(jobs.take("new"))

    def test_late_batches_stop(self):
        t = [0.0]
        job = pp.Job(lambda: True, clock=lambda: t[0])

        def before(url):
            t[0] += pp.DEADLINE_S / 2 - 1
        net = Net(before=before)
        found, missing, error = self.find(net, [(f"p{i}", SHOP[0] + i, SHOP[1], "Aberdeen Pavilion") for i in range(3)],
                                          job=job)
        self.assertEqual((len(found), missing, error), (1, ["p1", "p2"], "timed out"))


class Key(Case):
    def test_key_covers_what_the_answer_depends_on(self):
        a = pp.key_of(*SHOP, "Aberdeen Pavilion", False)
        self.assertEqual(a, pp.key_of(SHOP[0] + 1e-7, SHOP[1], " aberdeen  PAVILION ", None))
        others = {a, pp.key_of(SHOP[0] + 1e-4, SHOP[1], "Aberdeen Pavilion", False),
                  pp.key_of(SHOP[0], SHOP[1] + 1e-4, "Aberdeen Pavilion", False),
                  pp.key_of(*SHOP, "Lansdowne", False), pp.key_of(*SHOP, "Aberdeen Pavilion", True)}
        self.assertEqual(len(others), 5)
        self.assertEqual(pp.key_of(-0.0, -180.0, "x", False), pp.key_of(0.0, 180.0, "x", False))

    def test_one_id_with_two_names_or_places(self):
        """An add-on's id is its own: another place under the same id must not get the first one's photo."""
        net = Net()
        self.assertEqual(len(self.find(net, [("1", *SHOP, "Aberdeen Pavilion")])[0]), 1)
        self.assertEqual(self.find(net, [("1", *SHOP, "Some Other Shop")])[1], ["1"])
        n = len(net.calls)
        self.find(net, [("1", SHOP[0] + 1, SHOP[1], "Aberdeen Pavilion")])
        self.assertGreater(len(net.calls), n)

    def test_a_token_gone_does_not_show_its_answer(self):
        net = Net(pages={}, street=STREET)
        found, _, _ = self.find(net, [("1", *SHOP, "Corner Shop")], KEY)
        self.assertEqual(found[0]["source"], "Mapillary")
        self.assertEqual(self.find(net, [("1", *SHOP, "Corner Shop")])[1], ["1"])

    def test_a_note_cannot_name_another_file(self):
        self.find(Net(), [("1", *SHOP, "Aberdeen Pavilion")])
        note = next(Path(self.photo_dir).glob("*.json"))
        for jpg in ("../../x.jpg", 5, "0" * 20 + ".00000000.jpg"):
            note.write_text(json.dumps({**json.loads(note.read_text()), "jpg": jpg}))
            net = Net()
            found, _, _ = self.find(net, [("1", *SHOP, "Aberdeen Pavilion")])
            self.assertTrue(net.calls and pp.FILE_RE.fullmatch(found[0]["file"][len(pp.VFS_DIR):]), jpg)


class Private(Case):
    def test_the_token_goes_to_mapillary_only(self):
        """In one header of one host's requests: no URL, log line, file or reply; also when the service fails."""
        for bad in ((), ("graph.mapillary.com",), ("scontent-yyz1-1.xx.fbcdn.net",)):
            net = Net(pages={}, street=STREET, bad=bad)
            with self.assertLogs(level=1) as logs:
                logging.getLogger("t").info("(one line)")
                result = self.find(net, [("1", *SHOP, "Corner Shop")], KEY)
            text = "\n".join(logs.output)
            self.assertNotIn(KEY, text + json.dumps(result))
            self.assertNotIn("45.40", text, "no position in the log")
            for url, headers in net.calls:
                self.assertNotIn("MLY", url)
                self.assertEqual("Authorization" in headers, urlsplit(url).hostname == "graph.mapillary.com")
            for f in Path(self.photo_dir).glob("*") if os.path.isdir(self.photo_dir) else ():
                self.assertNotIn(KEY.encode(), f.read_bytes())

    def test_a_recorded_connection_gets_no_token(self):
        src = (Path(pp.__file__).parent / "earthd.py").read_text(encoding="utf-8")
        self.assertIn('list(API_CAPS) + ([] if protocol.RECORD else [PHOTO_KEY_CAP])', src)

    def test_the_fetcher_asks_its_hosts_only_and_folds_the_cdn(self):
        asked = []

        class Transport:
            def request(self, url, headers, timeout):
                asked.append(url)
                return 302, {"location": "https://evil.example/x"}, b""
        net = pp.PhotoNet(transport=Transport(), sleep=lambda s: None)
        faults = revisit._faults[0]
        with netfetch.stale_ok():
            with self.assertRaises(netfetch.PolicyDenied):
                net.get("https://evil.example/x")
            for url in ("https://scontent-yyz1-1.xx.fbcdn.net/a", "https://scontent-lhr8-2.xx.fbcdn.net/b"):
                with self.assertRaises(netfetch.FetchError):
                    net.get(url)
        self.assertEqual(asked, ["https://scontent-yyz1-1.xx.fbcdn.net/a", "https://scontent-lhr8-2.xx.fbcdn.net/b"],
                         "no other host, no redirect followed")
        self.assertEqual([h for h in net._hosts if "fbcdn" in h], ["fbcdn.net"])
        self.assertEqual(revisit._faults[0], faults)

    def test_a_failed_photo_is_no_build_fault(self):
        faults = revisit._faults[0]
        self.find(Net(bad=("commons.wikimedia.org",)), [("1", *SHOP, "Aberdeen Pavilion")])
        self.assertEqual(revisit._faults[0], faults)

    def test_picture_urls(self):
        photos, net = pp.Photos(Net(), self.root), None
        net = pp.GatedNet(photos.net, pp.Job(lambda: True))
        for url in ("http://upload.wikimedia.org/a.jpg", "https://upload.wikimedia.org:8443/a.jpg",
                    "https://u@upload.wikimedia.org/a.jpg", "https://upload.wikimedia.org.evil.example/a.jpg",
                    "https://evilfbcdn.net/a.jpg", "https://.fbcdn.net/a.jpg"):
            with self.assertRaises(ValueError, msg=url):
                photos._image(net, url)
        self.assertEqual(photos.net.calls, [])


class Answers(Case):
    def test_an_error_inside_a_200_is_not_kept(self):
        for pages in ({"error": {"code": "maxlag"}},):
            net = Net(pages=pages)
            self.assertEqual(self.find(net, [("1", *SHOP, "Aberdeen Pavilion")])[1], ["1"])
            self.assertFalse(os.path.exists(self.photo_dir))
        self.assertEqual(len(self.find(Net(), [("1", *SHOP, "Aberdeen Pavilion")])[0]), 1)

    def test_the_next_file_when_a_download_fails(self):
        info = PAGES["1"]["imageinfo"][0]
        two = {**PAGES, "2": {"title": "File:Aberdeen Pavilion night.jpg", "index": 2, "imageinfo": [
            {**info, "thumburl": "https://upload.wikimedia.org/b.jpg"}]}}
        net = Net(pages=two, bad=("https://upload.wikimedia.org/a.jpg",))
        found, _, _ = self.find(net, [("1", *SHOP, "Aberdeen Pavilion")])
        self.assertEqual((len(found), net.calls[-1][0]), (1, "https://upload.wikimedia.org/b.jpg"))

    def test_credit(self):
        ph = self.find(Net(), [("1", *SHOP, "Aberdeen Pavilion")])[0][0]
        self.assertEqual((ph["by"], ph["licence"], ph["licenceUrl"], ph["sourceUrl"], ph["modified"]),
                         ("Ann", "CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0",
                          "https://commons.wikimedia.org/wiki/File:Aberdeen_Pavilion.jpg", True))
        ph = self.find(Net(pages={}, street=STREET), [("1", *SHOP, "Corner Shop")], KEY)[0][0]
        self.assertEqual(ph["sourceUrl"], "https://www.mapillary.com/app/?pKey=77")
        self.assertEqual(ph["licenceUrl"], "https://creativecommons.org/licenses/by-sa/4.0/")

    def test_names_in_other_scripts(self):
        def pages(*titles):
            return {str(i): {**PAGES["1"], "title": f"File:{t}.jpg", "index": i} for i, t in enumerate(titles)}
        for name, right, wrong in (("東京タワー", "東京タワー（日本電波塔）", "東京駅"),
                                   ("Храм Василия Блаженного", "Храм Василия Блаженного зимой", "Храм Христа"),
                                   ("Музей Κέντρο Πομπιντού", "Κέντρο Πομπιντού Музей", "Κέντρο"),
                                   ("Cathédrale Sacré-Cœur", "Cathedrale Sacre-Cœur 2019", "Cathedral")):
            got = pp.rank_commons(pages(wrong, right), name)
            self.assertEqual([p["title"] for p in got], [f"File:{right}.jpg"], name)
        self.assertEqual(pp.rank_commons(pages("塔", "Church"), "塔"), [])
        order = [p["title"] for p in pp.rank_commons(pages("Alma Hall b", "Alma Hall a"), "Alma Hall")]
        self.assertEqual(order, ["File:Alma Hall b.jpg", "File:Alma Hall a.jpg"], "Commons' own order breaks a tie")

    def test_two_threads_one_place(self):
        """Both replies name a whole file whose note carries its credit."""
        with ThreadPoolExecutor(2) as pool:
            out = list(pool.map(lambda _: self.find(Net(), [("1", *SHOP, "Aberdeen Pavilion")]), range(8)))
        for found, missing, error in out:
            self.assertIsNone(error)
            if missing and os.name == "nt":     # (Windows: a note open in the other thread cannot be replaced)
                continue
            self.assertTrue(os.path.getsize(os.path.join(self.photo_dir, found[0]["file"][len(pp.VFS_DIR):])))
        self.assertEqual([n for n in os.listdir(self.photo_dir) if n.endswith(".tmp")], [])


if __name__ == "__main__":
    unittest.main()
