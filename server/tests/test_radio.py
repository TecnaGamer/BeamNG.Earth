"""Offline coverage of the R1 server, through the native catalogue and tuner."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import numpy as np

import dem
import earthd
import liveaudio
import netfetch
import radio

FIX = Path(__file__).resolve().parents[2] / "native/radio/tests/fixtures/sources"
LL = (39.3, -76.6)
RB = "de1.api.radio-browser.info"
UUID = "00000000-0000-4000-8000-000000000001"
CTL = dict(type="radio_ctl", seq=1, power=True, ign="on", inVeh=True, tunnel=False, quiet=False,
           music=0.8, vol=0.5, ducks=[dict(flash=10, t0=12, depth=-9)])


class Net:
    def __init__(self):
        self.calls = []
        self.switch = {}
        self.rb = radio.fixture_rows(*LL)

    def head(self, url):
        self.calls.append((url, 0))
        return netfetch.Response(302, b"", {"location": "https://relay.example/mount"})

    def get(self, url, *, kind, max_bytes):
        self.calls.append((url, max_bytes))
        parts = urlsplit(url)
        if parts.hostname == RB:
            body = self.rb if "search" in parts.path else b'{"ok":true}'
        elif url == radio.cdn.SWITCH_URL:
            body = json.dumps({"radio": self.switch}).encode()
        elif url.startswith(radio.FCC_BASE):
            if url.endswith(".json"):
                body = b'{"format":1,"built":"2026-11-29","tiles":["fm_12_10","am_12_10","fm_12_07"]}'
            else:
                body = (FIX / ("amq.txt" if "/am_" in url else "fmq.txt")).read_bytes()
        else:
            filename = {"www.weather.gov": "CCL.js", "query.wikidata.org": "wikidata.json", "dir.xiph.org": "yp.xml",
                        "us.api.iheart.com": "iheart.json", "opml.radiotime.com": "tunein.opml",
                        "radio.garden": "places.json" if url.endswith("/places") else "channels.json"}[parts.hostname]
            body = (FIX / filename).read_bytes()
        return netfetch.Response(200, body)


def server(root):
    towns = SimpleNamespace(labels=lambda *args, **kwargs: [("Mill Bay", *LL, "town", 5000)])
    return SimpleNamespace(net=Net(), cache_dir=root, country_at=lambda *ll: "US", place_names=lambda: towns)


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = server(tmp.name)
        self.discovery = Mock(get=Mock(return_value=[RB]))
        self.dir = radio.Directory(self.s, self.discovery, fixture=False)

    def test_plan_and_caps(self):
        sources = radio.OFFICIAL
        p = list(radio.plan(*LL, sources, "US", RB))
        self.assertEqual([r.kind for r in p], ["rb", "fcc", "wd", "nwr", "yp"])
        self.assertEqual(p, list(radio.plan(39.31, -76.59, sources, "US", RB)))
        q = parse_qs(urlsplit(p[0].url).query)
        self.assertEqual((q["geo_lat"], q["geo_long"], q["limit"]), (["39"], ["-77"], ["5000"]))
        self.assertEqual(p[3].cap, 4 << 20)
        self.assertEqual([r.kind for r in radio.plan(50, 9, (), "DE", RB)], ["rb"])
        with self.assertRaises(ValueError):
            radio.Request("rb", "http://de1.api.radio-browser.info/stations")
        with self.assertRaises(ValueError):
            radio.Request("yp", "https://relay.example/station")
        self.s.net.rb = b"x" * 101
        self.assertIsNone(self.dir.raw(radio.Request("rb", p[0].url, 100), lambda: None))
        self.assertFalse(list(self.dir.root.rglob("*.raw")))

    def test_build_cache_and_source_switches(self):
        off = threading.Event()
        sources = radio.OFFICIAL + radio.THIRD_PARTY
        self.s.net.switch = {"iheart": False, "tunein": False}
        calls = self.s.net.calls
        db, _ = self.dir.refresh(LL, sources, False, off, lambda _: None)
        urls = [url for url, _ in calls]
        self.assertTrue(any("/fm_12_10.txt" in u for u in urls))
        self.assertTrue(any("api/ara/content/places" in u for u in urls))
        self.assertFalse(any("iheart" in u or "radiotime" in u for u in urls))
        for u in urls:
            h = urlsplit(u).hostname
            self.assertIn(h, {*radio.HOST.values(), RB, urlsplit(radio.cdn.SWITCH_URL).hostname})
        hit = []
        db2, _ = self.dir.refresh(LL, sources, False, off, hit.append)
        self.assertEqual(db.dump(), db2.dump())
        self.assertEqual(len(hit), 1)
        self.assertEqual(len(calls), len(urls))
        self.assertTrue(list(self.dir.root.glob("yp/*.zst")))
        self.assertTrue(list(self.dir.root.glob("yp/*.bin")))
        self.assertTrue(list(self.dir.root.glob("db/*.json")))
        # A changed raw file at the same query URL must never reopen the previous catalogue.
        prev = list(self.dir.root.glob("db/*.json"))
        rb = next(self.dir.root.glob("rb/*.raw"))
        rb.write_bytes(radio.fixture_rows(*LL).replace(b"Fixture", b"Changed"))
        db3, _ = self.dir.refresh(LL, sources, False, off, lambda _: None)
        self.assertNotEqual(db.dump(), db3.dump())
        self.assertGreater(len(list(self.dir.root.glob("db/*.json"))), len(prev))

    def test_each_third_party_directory_has_both_switches(self):
        self.s.net.rb = radio.fixture_rows(39.7, -105.2)
        sources = ("fcc", *radio.THIRD_PARTY)
        def requested(enabled, switches):
            self.s.net.calls.clear()
            # Independently exercise the network selection, with a fresh cache for each case.
            with tempfile.TemporaryDirectory() as tmp:
                self.s.cache_dir = tmp
                directory = radio.Directory(self.s, self.discovery, fixture=False)
                with patch.object(radio.cdn, "switch", return_value={"radio": switches}):
                    directory.refresh((39.7, -105.2), enabled, False, threading.Event(), lambda _: None)
            return {urlsplit(u).hostname for u, _ in self.s.net.calls}

        for source in radio.THIRD_PARTY:
            hosts = requested(("fcc", source), {})
            self.assertIn(radio.HOST[source], hosts)
            for other in radio.THIRD_PARTY:
                if other != source:
                    self.assertNotIn(radio.HOST[other], hosts)
        self.assertFalse(requested(sources, dict.fromkeys(radio.THIRD_PARTY, False)) &
                         {radio.HOST[s] for s in radio.THIRD_PARTY})

    def test_stale_input_and_failed_revalidation(self):
        req = next(iter(radio.plan(*LL, (), "", RB)))
        directory = self.dir
        good = directory.raw(req, lambda: None)
        path = next(directory.root.glob("rb/*.raw"))
        for days in (10, 29):
            old = radio.time.time() - days * radio.DAY
            os.utime(path, (old, old))
            self.s.net.rb = b"invalid"
            body = directory.raw(req, lambda: None, validate=radio.ef.radio_parse_rb)
            if days == 10:
                self.assertEqual(body, good)
            else:
                self.assertIsNone(body)
            self.assertEqual(path.read_bytes(), good)

    def test_health_is_bounded_by_station_url_and_age(self):
        first, second = "https://stream.example/one", "https://stream.example/two"
        key = "rb:" + UUID
        with patch.object(radio.POOL, "submit") as queue:
            self.dir.failed_url(key, first, "http 404")
            self.dir.failed_url(key, first, "http 404")
            queue.assert_called_once()
            self.dir.save_health()
        self.assertNotIn(first, (self.dir.root / "health.json").read_text())
        other = radio.Directory(self.s, self.discovery, fixture=False)
        other.load_health()
        self.assertEqual(other.available(key, [first, second]), [second])
        self.assertEqual(other.available("other", [first]), [first])
        with patch.object(radio.time, "time", return_value=radio.time.time() + 6 * 3600 + 1):
            self.assertEqual(other.available(key, [first]), [first])

    def test_click_only_once_per_hour_for_valid_key(self):
        event = threading.Event()
        self.dir.click(UUID, event)
        self.dir.click(UUID, event)
        self.dir.click("../../station", event)
        self.dir.clicks[UUID] -= 3601
        self.dir.click(UUID, event)
        event.set()
        self.dir.clicks.clear()
        self.dir.click(UUID, event)
        self.assertEqual(self.s.net.calls, [(f"https://{RB}/json/url/{UUID}", 16384)] * 2)

    def test_host_discovery_and_suffix(self):
        with patch.object(radio.socket, "gethostbyname_ex", return_value=("", [], ["1.2.3.4", "1.2.3.5"])), \
             patch.object(radio.socket, "gethostbyaddr", side_effect=[(RB + ".", [], []), ("a.example", [], [])]):
            self.assertEqual(radio.radio_hosts(), [RB])
        net = netfetch.Fetcher(offline=True)
        self.assertIs(net.policy(RB), netfetch.RADIO_BROWSER_POLICY)
        for host in ("a-b.api.radio-browser.info", "x.y.api.radio-browser.info", RB + ".evil", "api.radio-browser.info"):
            self.assertIs(net.policy(host), netfetch.DEFAULT_POLICY)
        self.assertEqual(net.policy("api.weather.gov").max_bytes, 512 << 10)
        self.assertEqual(net.policy(RB).max_bytes, 8 << 20)
        for host in radio.HOST.values():
            self.assertIsNot(net.policy(host), netfetch.DEFAULT_POLICY)

    def test_mount_probe_uses_a_single_budgeted_head(self):
        seen = []
        def transport(url, headers, timeout):
            seen.append((url, netfetch._body_cap.method))
            return 302, {"location": "https://relay.example/stream"}, b""

        url = "https://playerservices.streamtheworld.com/api/livestream-redirect/KVODFM"
        result = netfetch.Fetcher(transport=SimpleNamespace(request=transport)).head(url)
        self.assertEqual(result.headers["location"], "https://relay.example/stream")
        self.assertEqual(seen, [(url, "HEAD")])

    def test_cached_dem_horizon_cannot_enter_fetch_path(self):
        terrain = dem.Dem(self.s.cache_dir, fetch_workers=1)
        with patch.object(terrain, "tiles", side_effect=AssertionError("tile fetch")), \
             patch.object(terrain.fetcher, "get", side_effect=AssertionError("DEM download")):
            got = terrain.sample([*([39.3]*2), 89], [-76.6, -76.6, 10], 12, cached_only=True)
            self.assertTrue(np.isnan(got).all())
            tile = np.full((dem.TILE, dem.TILE), 123, dtype=np.float32)
            with patch.object(terrain, "_mirror_get", return_value=tile):
                self.assertAlmostEqual(terrain.sample([39.3], [-76.6], 12, cached_only=True)[0], 123)
                self.assertIsNotNone(radio.horizon(terrain, LL, 12))

    def test_native_parser_caps_and_nws(self):
        with self.assertRaises(ValueError):
            radio.ef.radio_parse_rb(b"[" + b"{},"*16384 + b"{}]")
        with self.assertRaises(ValueError):
            radio.ef.radio_parse_nwr(b" "*(4*radio.MIB+1))
        self.assertTrue(json.loads(radio.ef.radio_parse_nws((FIX/"alerts.json").read_bytes(), False)))
        self.assertTrue(json.loads(radio.ef.radio_parse_nws((FIX/"forecast.json").read_bytes(), True)))


class Synth:
    def __init__(self):
        self.capable = False
        self.starts = 0
        self.lines = []

    def radio_start(self, conn, active=True):
        self.starts += 1
        return self.capable

    def radio_line(self, conn, snapshot):
        self.lines.append(snapshot)

    def radio_stop(self, conn):
        self.lines.append({"on": False})


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = server(tmp.name)
        self.s.dem = SimpleNamespace(sample=lambda a, b, z, *, cached_only: np.zeros(len(a)))
        self.s.liveaudio = Synth()
        self.s.radio_directory = radio.Directory(self.s, Mock(get=Mock(side_effect=AssertionError("DNS"))), fixture=True)
        self.sent = []
        self.c = SimpleNamespace(s=self.s, closing=False, radio=None, send=self.sent.append,
                                 loop=asyncio.get_running_loop())
        self.dispatch(dict(type="radio_setup", on=False))
        self.assertIsNone(self.c.radio)

    def dispatch(self, msg):
        earthd.Connection.dispatch(self.c, msg)

    async def asyncTearDown(self):
        if self.c.radio:
            self.c.radio.stop()
            for f in (self.c.radio.worker, self.c.radio.terrain, self.c.radio.click_job):
                if f:
                    await asyncio.gather(f, return_exceptions=True)

    async def test_off_and_full_synth_snapshots(self):
        self.dispatch(CTL)
        self.dispatch(dict(type="radio_cmd", cmd="step", id=1))
        self.assertEqual(self.s.net.calls, [])
        self.assertEqual(self.s.liveaudio.starts, 0)
        self.dispatch(dict(type="radio_setup", on=True, band="FM1", freq=97.1))
        r = self.c.radio
        self.dispatch(CTL)
        r.fix(dict(lat=LL[0], lon=LL[1], speed=10))
        r.tick()
        await r.worker
        await asyncio.sleep(0)
        r.tick()
        self.assertFalse(self.s.liveaudio.lines)
        self.s.liveaudio.capable = True
        r.tick()
        s = self.s.liveaudio.lines[-1]
        self.assertTrue(s["on"])
        self.assertEqual((s["music"], s["vol"], s["ducks"]), (0.8, 0.5, CTL["ducks"]))
        self.assertEqual(s["rf"]["band"], "FM")
        self.assertTrue(s["voices"])
        self.assertEqual(s["voices"][0]["urls"], ["http://fixture.example/tone.mp3"])
        self.assertLess(len(json.dumps(s)), 65536)
        before = len(self.s.liveaudio.lines)
        r.synth_at -= 1.01
        r.tick()
        self.assertGreater(len(self.s.liveaudio.lines), before)
        self.assertIsNone(r.click_job)
        r.ctl_at -= 3
        before = len(self.s.liveaudio.lines)
        r.tick()
        self.assertEqual(len(self.s.liveaudio.lines), before)
        key = s["voices"][0]["key"]
        r.synth_status({"slots": [{"key": key, "st": "playing"}], "rt": {key: "T\u202eitle"}})
        self.dispatch(dict(type="radio_cmd", cmd="autostore", id=4))
        r.tick()
        self.assertEqual(r.state["rt"], "Title")
        self.assertEqual(r.state["audio"], "playing")
        self.assertEqual(self.sent[-1]["cmdId"], 4)
        self.assertEqual(len(self.sent[-1]["presets"]["FM1"]), 6)
        self.dispatch(dict(type="radio_list", id=7, band="FM1"))
        self.assertEqual(self.sent[-1]["type"], "radio_list_result")
        self.assertEqual(self.sent[-1]["items"][0]["key"], key)
        self.assertNotIn("urls", self.sent[-1]["items"][0])
        self.assertIsNone(r.click_job)  # Reports alone cannot count a play after the controls timed out.
        with patch.object(r.directory, "click") as click:
            self.dispatch(dict(CTL, seq=2))
            r.tick()
            await r.click_job
            click.assert_called_once_with(UUID, r.click_cancel)
            self.dispatch(dict(CTL, seq=3, power=False))
            r.tick()
            self.assertTrue(r.click_cancel.is_set())
        self.assertFalse(self.s.net.calls)
        self.dispatch(dict(type="radio_setup", on=False))
        self.assertIsNone(r.timer)
        self.assertFalse(self.sent[-1]["on"])
        self.assertEqual(self.s.liveaudio.lines[-1], {"on": False})
        from tests.test_protocol_agreement import ServerMessagesTest
        check = ServerMessagesTest("test_session_messages").check
        for msg in self.sent:
            check(msg)

    async def test_teleport_drops_inflight_answer(self):
        started, release = threading.Event(), threading.Event()
        original = self.s.radio_directory.refresh

        def slow(*args):
            started.set()
            release.wait(3)
            return original(*args)

        self.s.radio_directory.refresh = slow
        self.dispatch(dict(type="radio_setup", on=True))
        r = self.c.radio
        r.fix(dict(lat=39, lon=-77))
        r.tick()
        for _ in range(100):
            if started.is_set():
                break
            await asyncio.sleep(0.005)
        self.assertTrue(started.is_set())
        r.fix(dict(lat=51, lon=9))
        release.set()
        await asyncio.gather(r.worker, return_exceptions=True)
        await asyncio.sleep(0)
        self.assertFalse(r.ready)
        r.tick()
        await r.worker
        await asyncio.sleep(0)
        self.assertTrue(r.ready)
        self.assertEqual(r.centre, (51, 9))


class SharedChildTests(unittest.TestCase):
    def test_coalescing_per_kind(self):
        q = liveaudio.LineQueue()
        q.put({"mode": "live", "thunders": [{"id": "strike"}]})
        for i in range(300):
            q.put({"radio": {"on": True, "music": i}})
        q.put({"mode": "live", "volume": 1})
        self.assertEqual(len(q.items), 2)
        self.assertEqual(q.get()["thunders"], [{"id": "strike"}])
        self.assertEqual(q.get()["radio"]["music"], 299)

    def test_weather_and_radio_share_child_and_capability(self):
        # The fake reads the real stdin protocol and emits the radio capability only on request.
        fake = ('import sys,json\nfor line in sys.stdin:\n d=json.loads(line)\n'
                ' s={"state":"live","radio":{"slots":[]}} if "mode" in d else {"state":"live","radio":{"slots":[],'
                '"rt":{"test":"received"}}}\n print(json.dumps(s),flush=True)')
        calls, capabilities = [], []
        ready = threading.Event()
        received = threading.Event()

        def popen(args, **kwargs):
            calls.append(args)
            return subprocess.Popen([sys.executable, "-I", "-c", fake], **kwargs)

        child = liveaudio.LiveAudio(call=lambda fn, *args: fn(*args), binary="fake-synth", popen=popen)
        self.addCleanup(child.stop)
        class Conn:
            closing = False

            def send(self, msg):
                self.last = msg
                if msg.get("state") == "live":
                    weather.set()

        weather = threading.Event()
        conn = Conn()
        def status(report, reason):
            capabilities.append(report)
            if report.get("rt"):
                received.set()
            ready.set()

        conn.radio = SimpleNamespace(synth_status=status)
        with patch.dict(os.environ, {"BNE_RADIO_TEST": "fixture"}):
            self.assertFalse(child.radio_start(conn))
            child.radio_line(conn, {"on": True})
            child.on_message(conn, {"mode": "live", "thunders": [{"id": "t"}]})
            self.assertTrue(ready.wait(3))
            self.assertEqual(capabilities[0], {"slots": []})
            self.assertTrue(weather.wait(3))
            self.assertNotIn("radio", conn.last)
            ready.clear()
            child.on_message(conn, {"mode": "prerecorded"})
            self.assertTrue(child.radio_start(conn))
            child.radio_line(conn, {"on": True})
            self.assertTrue(received.wait(3))
            child.radio_stop(conn)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][2], "--radio-fixture")
            self.assertTrue((Path(calls[0][3])/"tone.mp3").is_file())
            child.on_close(conn)
