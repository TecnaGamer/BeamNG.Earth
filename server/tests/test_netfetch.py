"""server/netfetch.py (docs/research/2026-10-10-rate-limits.md §5.4): the token bucket, the per-host
concurrency cap, backoff with full jitter, Retry-After, the circuit breaker and the failover of the
DEM chain, response classes and .404 marker TTLs, host policies, daily budgets (persisted per UTC
day), the User-Agent, --offline and the status note earthd sends. No network: a FakeTransport
answers from a script, a FakeClock / FakeSleep pair stands in for time, the rng is seeded."""
import email.utils
import getpass
import io
import json
import os
import random
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dem as demmod  # noqa: E402
import earthd  # noqa: E402
import farfield as ff  # noqa: E402
import missindex  # noqa: E402
import gravity  # noqa: E402
import netfetch as nf  # noqa: E402
import test_server  # noqa: E402

USGS = "basemap.nationalmap.gov"
EOX = "tiles.maps.eox.at"
MT = "tiles.mapterhorn.com"
T0 = 1791700000.0           # the fake wall clock's start (2026-10-11 UTC)


def url(host=USGS, n=0):
    return f"https://{host}/tile/10/{n}/{n}"


class FakeClock:
    """Monotonic and wall clock in one (thread-safe); advance() moves both."""

    def __init__(self, now=T0):
        self.now = now
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            return self.now

    def advance(self, s):
        with self.lock:
            self.now += s


class FakeSleep:
    """time.sleep on the fake clock: advances it and records every sleep."""

    def __init__(self, clock):
        self.clock, self.sleeps = clock, []

    def __call__(self, s):
        self.sleeps.append(s)
        self.clock.advance(max(0.0, s))


class FakeTransport:
    """A script per URL pattern: a list of (status, headers, body, latency s) answered in order (the
    last one repeats); an exception instance in the list is raised. Logs (time, url, headers)."""

    def __init__(self, clock=None, script=None, real_latency=False):
        self.clock, self.real_latency = clock, real_latency
        self.script = dict(script or {})
        self.calls = []
        self.inflight = self.max_inflight = 0
        self.lock = threading.Lock()

    def request(self, url, headers, timeout):
        with self.lock:
            self.calls.append((self.clock() if self.clock else time.monotonic(), url, dict(headers)))
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)
            pat = next((p for p in self.script if re.search(p, url)), None)
            steps = self.script.get(pat, [(200, {}, b"data", 0.0)])
            step = steps.pop(0) if len(steps) > 1 else steps[0]
        try:
            if isinstance(step, BaseException):
                raise step
            status, hd, body, lat = step
            if lat:
                time.sleep(lat) if self.real_latency else self.clock.advance(lat)
            return status, hd, body
        finally:
            with self.lock:
                self.inflight -= 1


def fetcher(script=None, policies=None, **kw):
    clock = FakeClock()
    sleep = FakeSleep(clock)
    tr = FakeTransport(clock, script)
    f = nf.Fetcher(clock=clock, sleep=sleep, rng=random.Random(7), transport=tr, wall=clock,
                   policies=policies, **kw)
    return f, clock, sleep, tr


class ThroughputTest(unittest.TestCase):
    """GitHub #241: map data at a crawl looked like stuck road workers; the status says the connection is slow."""

    def test_large_responses_measure_the_connection(self):
        big = b"x" * (1 << 20)
        f, clock, _, _ = fetcher({USGS: [(200, {}, big, 10.0)]})            # 1 MiB in 10 s: ~0.1 MB/s
        self.assertIsNone(f.throughput())
        for n in range(3):
            f.get(url(USGS, n))
        self.assertAlmostEqual(f.throughput(), len(big) / 10.0 / 1e6, places=3)
        self.assertIsNotNone(f.slow())
        clock.advance(nf.RATE_WINDOW_S + 1)                                # (old samples age out)
        self.assertIsNone(f.throughput())

    def test_fast_or_small_responses_are_not_slow(self):
        f, _, _, _ = fetcher({USGS: [(200, {}, b"x" * (1 << 20), 0.1)]})   # ~10 MB/s
        for n in range(4):
            f.get(url(USGS, n))
        self.assertIsNone(f.slow())
        g, _, _, _ = fetcher({USGS: [(200, {}, b"x" * 1000, 5.0)]})        # small and slow: latency, no sample
        for n in range(4):
            g.get(url(USGS, n))
        self.assertIsNone(g.throughput())


class GzipTest(unittest.TestCase):
    """A host with policy gzip: JSON asked for and sent compressed, decoded here; the counters keep the wire's bytes."""
    JSON = b'{"entities": [' + b'{"id": "Q1", "label": "x"},' * 400 + b'{}]}'

    def setUp(self):
        import gzip
        self.packed = gzip.compress(self.JSON)
        self.pol = {"api.example": nf.HostPolicy(gzip=True), USGS: nf.HostPolicy()}

    def test_asked_and_decoded(self):
        f, _, _, tr = fetcher({"api.example": [(200, {"content-encoding": "gzip"}, self.packed, 0.0)]}, self.pol)
        r = f.get("https://api.example/w/api.php")
        self.assertEqual(r.body, self.JSON)
        self.assertNotIn("content-encoding", r.headers)
        self.assertEqual(tr.calls[0][2].get("Accept-Encoding"), "gzip")
        self.assertEqual(f.host("api.example").total["bytes"], len(self.packed))

    def test_not_asked_with_a_range_nor_by_other_hosts(self):
        f, _, _, tr = fetcher(policies=self.pol)
        f.get("https://api.example/file", headers={"Range": "bytes=0-9"})
        f.get(url(USGS))
        self.assertNotIn("Accept-Encoding", tr.calls[0][2])
        self.assertNotIn("Accept-Encoding", tr.calls[1][2])

    def test_a_caller_that_asks_itself_gets_the_bytes_as_sent(self):
        """airports.py and bdtopo.py set Accept-Encoding and decode the body themselves."""
        f, _, _, _ = fetcher({"api.example": [(200, {"content-encoding": "gzip"}, self.packed, 0.0)]}, self.pol)
        r = f.get("https://api.example/x", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r.body, self.packed)

    def test_a_broken_stream_is_a_failed_attempt(self):
        f, _, _, tr = fetcher({"api.example": [(200, {"content-encoding": "gzip"}, b"not gzip", 0.0)]}, self.pol)
        with self.assertRaises(nf.FetchFailed):
            f.get("https://api.example/x")
        self.assertEqual(len(tr.calls), nf.HostPolicy().max_attempts)

    def test_a_body_that_decodes_past_the_cap_is_a_failed_attempt(self):
        f, _, _, _ = fetcher({"api.example": [(200, {"content-encoding": "gzip"}, self.packed, 0.0)]}, self.pol)
        with mock.patch.object(nf, "GZIP_MAX_BYTES", len(self.JSON) - 1), self.assertRaises(nf.FetchFailed):
            f.get("https://api.example/x")

    def test_every_member_of_a_multi_member_stream(self):
        """RFC 1952: members one after another; the cap counts them all."""
        import gzip
        two = self.packed + gzip.compress(b"tail")
        f, _, _, _ = fetcher({"api.example": [(200, {"content-encoding": "gzip"}, two, 0.0)] * 2}, self.pol)
        self.assertEqual(f.get("https://api.example/x").body, self.JSON + b"tail")
        with mock.patch.object(nf, "GZIP_MAX_BYTES", len(self.JSON) + 2), self.assertRaises(nf.FetchFailed):
            f.get("https://api.example/y")


class TokenBucketTest(unittest.TestCase):
    def test_burst_then_rate(self):
        """N demand requests at t=0: `burst` less URGENT_TOKENS go at once, the rest 1/rate apart (the bucket keeps
        URGENT_TOKENS for urgent requests)."""
        f, clock, sleep, tr = fetcher()
        p = nf.POLICIES[USGS]
        b = int(p.burst - nf.URGENT_TOKENS)
        n = b + 10
        for i in range(n):
            f.get(url(USGS, i))
        t = [c[0] - T0 for c in tr.calls]
        self.assertEqual(t[:b], [0.0] * b)
        for k, ti in enumerate(t[b:], 1):
            self.assertAlmostEqual(ti, k / p.rate, places=4)

    def test_urgent_goes_first(self):
        """With demand holding the bucket at its floor, an urgent request still gets a token at once (GitHub
        #116: the player's block behind the far field's requests)."""
        f, clock, sleep, tr = fetcher()
        p = nf.POLICIES[USGS]
        for i in range(int(p.burst - nf.URGENT_TOKENS)):
            f.get(url(USGS, i))
        t0 = clock()
        f.get(url(USGS, 999), kind="urgent")
        self.assertEqual(tr.calls[-1][0], t0, "the urgent request did not wait")
        self.assertTrue(f.allow(USGS, "urgent"))

    def test_prefetch_only_above_half(self):
        f, clock, sleep, tr = fetcher()
        p = nf.POLICIES[USGS]
        for i in range(int(p.burst / 2) - 1):          # 31 left of 60
            f.get(url(USGS, i))
        f.get(url(USGS, 100), kind="prefetch")          # 31 > 30: allowed (30 left)
        with self.assertRaises(nf.Deferred):
            f.get(url(USGS, 101), kind="prefetch")      # 30: not above half
        self.assertFalse(f.allow(USGS, "prefetch"))
        with self.assertRaises(nf.Deferred):            # background keeps even more for demand
            f.get(url(USGS, 102), kind="background")
        n = len(tr.calls)
        f.get(url(USGS, 103))                            # demand still goes
        self.assertEqual(len(tr.calls), n + 1)
        self.assertEqual(sleep.sleeps, [])
        clock.advance(10.0)                              # refilled
        self.assertTrue(f.allow(USGS, "prefetch"))
        f.get(url(USGS, 104), kind="background")

    def test_take_timeout(self):
        clock = FakeClock()
        b = nf.TokenBucket(2.0, 1.0, clock, FakeSleep(clock))
        self.assertTrue(b.take(0))
        self.assertFalse(b.take(0.4))                   # the next token is 0.5 s away
        self.assertTrue(b.take(0.6))
        self.assertAlmostEqual(clock() - T0, 0.5)

    def test_demand_waiting_too_long_is_rate_limited(self):
        pol = nf.with_policy(nf.POLICIES, USGS, rate=0.01, burst=1.0, max_wait=5.0)
        f, clock, sleep, tr = fetcher(policies=pol)
        f.get(url())
        with self.assertRaises(nf.RateLimited) as cm:
            f.get(url(USGS, 1))
        self.assertGreater(cm.exception.retry_after, 5.0)
        self.assertEqual(len(tr.calls), 1)


    def test_waits_on_our_own_limit_are_counted(self):
        # (telemetry's "waited on our limit" / "refused by our limit": netfetch COUNTERS waited, wait_ms, limit_fail)
        pol = nf.with_policy(nf.POLICIES, USGS, rate=1.0, burst=1.0, max_wait=5.0)
        f, clock, sleep, tr = fetcher(policies=pol)
        f.get(url())
        f.get(url(USGS, 1))                             # waits ~1 s for the next token
        t = f.host(USGS).total
        self.assertEqual(t["waited"], 1)
        self.assertGreaterEqual(t["wait_ms"], 900)
        pol = nf.with_policy(nf.POLICIES, USGS, rate=0.01, burst=1.0, max_wait=5.0)
        f, clock, sleep, tr = fetcher(policies=pol)
        f.get(url())
        with self.assertRaises(nf.RateLimited):
            f.get(url(USGS, 1))
        self.assertEqual(f.host(USGS).total["limit_fail"], 1)

    def test_a_pause_while_waiting_gives_up(self):
        """A demand request waiting for a token when another worker's request meets a Retry-After does
        not sleep out the pause and then fire (the breaker would allow one probe, not every waiter):
        it gives up at once, RateLimited, and the caller fails over."""
        f, clock, sleep, tr = fetcher({f"{USGS}/tile/10/999/": [(429, {"Retry-After": "20"}, b"", 0)]})
        p = nf.POLICIES[USGS]
        for i in range(int(p.burst)):                   # the bucket is empty: the next one waits
            f.get(url(USGS, i))
        h = f.host(USGS)
        hit = []

        def other_worker_meets_429(s):
            if not hit:
                hit.append(s)
                with self.assertRaises(nf.RateLimited):
                    f.get(url(USGS, 999))
            sleep(s)
        h.bucket.sleep = other_worker_meets_429
        n = len(tr.calls)
        t0 = clock()
        with self.assertRaises(nf.RateLimited):
            f.get(url(USGS, 1000))
        self.assertEqual(len(tr.calls), n + 1)          # the 429 alone
        self.assertLess(clock() - t0, 1.0)


class ColdStartTest(unittest.TestCase):
    # The first selection's requests on a cold cache (session start or teleport), from
    # test_demand.NetDemandTest (rate-limit report §2.2): Baltimore (USGS first) and Munich (EOX
    # first); AWS is the no-lidar worst case. Before netfetch only the pools bounded them: ~32 req/s
    # to USGS (6 workers / 0.19 s), up to ~80 req/s to Mapterhorn (8 workers / 0.1 s).
    BURSTS = {USGS: 1431, EOX: 1185, MT: 237, "s3.amazonaws.com": 300}

    def test_bursts_are_bounded(self):
        """Every cold-start burst goes out at most `burst` at once, then at the policy rate: no 1 s
        window holds more than burst + rate requests, no minute more than burst + 60 x rate."""
        for host, n in self.BURSTS.items():
            with self.subTest(host=host):
                f, clock, sleep, tr = fetcher()
                p = nf.POLICIES[host]
                for i in range(n):
                    f.get(f"https://{host}/tile/16/{i}/0")
                t = [c[0] - T0 for c in tr.calls]
                peak1 = max(sum(1 for u in t[i:] if u < ti + 1.0) for i, ti in enumerate(t))
                first_min = sum(1 for u in t if u < 60.0)
                print(f"\n  {host}: {n} requests in {t[-1]:.1f} s, peak {peak1} in 1 s, {first_min} in the "
                      f"first minute, then {p.rate:g}/s", file=sys.stderr)
                self.assertLessEqual(peak1, p.burst + p.rate + 1)
                self.assertLessEqual(first_min, p.burst + 60 * p.rate + 1)
                self.assertAlmostEqual(t[-1], max(0.0, (n - p.burst + nf.URGENT_TOKENS) / p.rate), delta=1e-3)

    def test_a_pool_cannot_outrun_the_bucket(self):
        """8 threads (the DEM pool) with zero latency, real clock: the bucket still sets the pace."""
        pol = nf.with_policy(nf.POLICIES, MT, rate=200.0, burst=20.0, max_conc=8)
        tr = FakeTransport()
        f = nf.Fetcher(transport=tr, policies=pol)
        urls = [url(MT, i) for i in range(200)]
        t0 = time.monotonic()
        threads = [threading.Thread(target=lambda k=k: [f.get(u) for u in urls[k::8]]) for k in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(10)
        self.assertEqual(len(tr.calls), 200)
        self.assertGreaterEqual(time.monotonic() - t0, (200 - 20) / 200.0 - 0.05)
        self.assertLessEqual(tr.max_inflight, 8)


class ConcurrencyTest(unittest.TestCase):
    def test_cap(self):
        """16 threads against a host with max_conc=2: never more than 2 in flight."""
        pol = nf.with_policy(nf.POLICIES, EOX, max_conc=2, rate=1e6, burst=1e6)
        tr = FakeTransport(script={EOX: [(200, {}, b"x", 0.02)]}, real_latency=True)
        f = nf.Fetcher(transport=tr, policies=pol)
        threads = [threading.Thread(target=f.get, args=(url(EOX, i),)) for i in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(len(tr.calls), 16)
        self.assertEqual(tr.max_inflight, 2)

    def test_prefetch_never_waits_for_a_slot(self):
        pol = nf.with_policy(nf.POLICIES, EOX, max_conc=1)
        f, clock, sleep, tr = fetcher(policies=pol)
        h = f.host(EOX)
        h.sem.acquire()                     # a demand request in flight
        with self.assertRaises(nf.Deferred):
            f.get(url(EOX), kind="prefetch")
        h.sem.release()
        f.get(url(EOX), kind="prefetch")


class TransportTest(unittest.TestCase):
    """HttpsTransport over a fake connection class (no sockets): a failed request is sent again on a
    fresh connection only when it went out on a reused keep-alive one (the server may have closed it
    while idle); a fresh connection's failure is the attempt's result, so a timeout costs one timeout
    and the retry goes through the limiter and its backoff."""

    def transport(self, errors):
        made = []

        class Resp:
            status = 200

            def getheaders(self):
                return [("Content-Type", "image/jpeg")]

            def read(self):
                return b"ok"

        class Conn:
            def __init__(self, netloc, port=None, timeout=None, context=None, **kwargs):
                made.append(self)
                self.sent = 0
                self.context = context
                self.netloc, self.requests, self.tunnel = netloc, [], None

            def set_tunnel(self, host, port, headers=None):
                self.tunnel = (host, port, headers)

            def request(self, method, path, headers=None):
                self.sent += 1
                self.requests.append((method, path, headers))
                e = errors.pop(0) if errors else None
                if e is not None:
                    raise e

            def getresponse(self):
                return Resp()

            def close(self):
                pass
        patch = mock.patch.object(nf.http.client, "HTTPSConnection", Conn)
        patch.start()
        self.addCleanup(patch.stop)
        # no system proxy in tests: the dev machine has one configured
        gpatch = mock.patch("netfetch.urllib.request.getproxies", return_value={})
        gpatch.start()
        self.addCleanup(gpatch.stop)
        # also clear env proxy vars (the dev machine has them set)
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                    "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
            self.addCleanup(os.environ.pop, var, None)
            os.environ.pop(var, None)
        return nf.HttpsTransport(), made

    def test_fresh_connection_failure_is_not_repeated(self):
        for err in (TimeoutError("timed out"), ConnectionRefusedError("refused"), OSError("no route")):
            with self.subTest(err=type(err).__name__):
                tr, made = self.transport([err])
                with self.assertRaises(OSError):
                    tr.request(url(), {}, 20.0)
                self.assertEqual(sum(c.sent for c in made), 1)

    def test_closed_keep_alive_connection_is_reopened_once(self):
        tr, made = self.transport([None, nf.http.client.RemoteDisconnected("closed")])
        self.assertEqual(tr.request(url(), {}, 20.0)[0], 200)
        self.assertEqual(tr.request(url(), {}, 20.0)[0], 200)      # reused, closed by the server: reopened
        self.assertEqual((len(made), [c.sent for c in made]), (2, [2, 1]))

    def test_configured_tls_context_reaches_connection(self):
        context = object()
        with mock.patch.object(nf, "windows_ssl_context", return_value=context):
            tr, made = self.transport([])
        self.assertEqual(tr.request(url(), {}, 20.0)[0], 200)
        self.assertIs(made[0].context, context)

    def test_public_s3_dualstack_only_after_no_ipv4_route(self):
        """GitHub #763 / PR #808: an IPv6-only network (no NAT64) finds no route to a public S3 host's IPv4 address:
        that request goes to the bucket's dual-stack endpoint, and so does every later one this run. A network where
        IPv4 works is never sent there (http.client has no Happy Eyeballs: a broken IPv6 would stall each connection).
        The source URL stays the cache / quota identity."""
        import errno
        nf._DUALSTACK_HOSTS.clear()
        self.addCleanup(nf._DUALSTACK_HOSTS.clear)
        source = "https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com/release/a%20b?versionId=abc"
        headers = {"Range": "bytes=0-15", "If-Match": '"etag"'}
        tr, made = self.transport([])
        f = nf.Fetcher(transport=tr)
        with mock.patch.object(tr, "_resolve_proxy", return_value=None):
            f.get(source, headers=headers)
        self.assertEqual(made[0].netloc, nf.host_of(source), "IPv4 works: the source's own host")
        tr, made = self.transport([OSError(errno.ENETUNREACH, "Network is unreachable")])
        f = nf.Fetcher(transport=tr)
        with mock.patch.object(tr, "_resolve_proxy", return_value=None):
            f.get(source, headers=headers)
            f.get(source + "&x=1", headers=headers)
        dual = "overturemaps-us-west-2.s3.dualstack.us-west-2.amazonaws.com"
        self.assertEqual([c.netloc for c in made], [nf.host_of(source), dual], "no route: the dual-stack endpoint")
        self.assertEqual(made[1].requests[0][1], "/release/a%20b?versionId=abc")
        self.assertEqual({k: made[1].requests[0][2][k] for k in headers}, headers)
        self.assertEqual(len(made[1].requests), 2, "and from then on, straight there")
        self.assertEqual(set(f.snapshot()), {nf.host_of(source)})

    def test_other_errors_and_proxies_keep_the_source_host(self):
        import errno
        nf._DUALSTACK_HOSTS.clear()
        self.addCleanup(nf._DUALSTACK_HOSTS.clear)
        tr, made = self.transport([ConnectionResetError(errno.ECONNRESET, "reset")])
        with mock.patch.object(tr, "_resolve_proxy", return_value=None):
            with self.assertRaises(OSError):
                tr.request("https://copernicus-dem-30m.s3.amazonaws.com/a.tif", {}, 20)
        self.assertEqual([c.netloc for c in made], ["copernicus-dem-30m.s3.amazonaws.com"])
        tr, made = self.transport([OSError(errno.ENETUNREACH, "unreachable")])
        with mock.patch.object(tr, "_resolve_proxy", return_value=("proxy.test", 8080, None, None)):
            with self.assertRaises(OSError):
                tr.request("https://copernicus-dem-30m.s3.amazonaws.com/a.tif", {"Range": "bytes=0-15"}, 20)
        self.assertEqual(made[0].tunnel[:2], ("copernicus-dem-30m.s3.amazonaws.com", 443), "a proxy routes it")

    def test_authorized_s3_requests_keep_the_signed_host(self):
        import errno
        nf._DUALSTACK_HOSTS.clear()
        self.addCleanup(nf._DUALSTACK_HOSTS.clear)
        tr, made = self.transport([OSError(errno.ENETUNREACH, "unreachable")])
        source = "https://copernicus-dem-30m.s3.amazonaws.com/a.tif"
        with self.assertRaises(OSError):
            tr.request(source, {"Authorization": "AWS4-HMAC-SHA256 test"}, 20)
        self.assertEqual([c.netloc for c in made], [nf.host_of(source)])


class ConnectionWindowTest(unittest.TestCase):
    address = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))

    def setUp(self):
        policy = nf.HostPolicy(max_conc=1, connect_timeout=30, timeout=40)
        self.f = nf.Fetcher(policies={USGS: policy})
        self.cancel = threading.Event()
        self.clock = FakeClock(100)
        self.slot = mock.Mock()
        self.gate = mock.Mock()
        self.gate.acquire.return_value = self.slot, 0
        self.dials = threading.BoundedSemaphore(1)
        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(mock.patch.object(nf, "shared_gate", return_value=self.gate))
        patches.enter_context(mock.patch.object(nf, "_DIAL_SLOTS", self.dials))
        patches.enter_context(mock.patch.object(nf.time, "monotonic", self.clock))
        self.proxy = patches.enter_context(mock.patch.object(self.f.transport, "_resolve_proxy", return_value=None))
        self.resolve = patches.enter_context(mock.patch.object(socket, "getaddrinfo", return_value=[self.address]))
        self.socket = patches.enter_context(mock.patch.object(socket, "socket"))
        self.sock = self.socket.return_value
        self.tls = self.f.transport._tls_context = mock.Mock()
        self.pool = patches.enter_context(mock.patch.object(self.f.transport, "_give"))

    def cancelled_get(self):
        with nf.request_window(110, self.cancel), self.assertRaises(nf.RequestCancelled):
            self.f.get(url())
        sem = self.f.host(USGS).sem
        self.assertTrue(sem.acquire(blocking=False), "local permit leaked")
        sem.release()
        self.slot.release.assert_called_once_with()
        self.pool.assert_not_called()
        self.assertEqual(self.f.host(USGS).total["retries"], 0)
        self.assertEqual(self.f.host(USGS).total["errors"], 0)

    def dial_finished(self):
        self.assertTrue(self.dials.acquire(timeout=2), "connection worker did not exit")
        self.dials.release()

    def test_cancel_during_system_dns_releases_fetch_permits(self):
        release = threading.Event()

        def resolver(*args):
            self.cancel.set()
            if not release.wait(2):
                raise AssertionError("request waited for DNS")
            return [self.address]

        self.resolve.side_effect = resolver
        try:
            self.cancelled_get()
            self.assertFalse(self.dials.acquire(blocking=False), "resolver still owns its worker")
        finally:
            release.set()
            self.dial_finished()
        self.socket.assert_not_called()  # a late DNS result cannot open a connection

    def test_stalled_socket_setup_releases_fetch_permits(self):
        for stage in ("tcp", "proxy", "tls"):
            with self.subTest(stage=stage):
                self.cancel.clear()
                self.clock.now = 100
                self.slot.reset_mock()
                self.sock.reset_mock(side_effect=True)
                shutdown = threading.Event()
                interrupt = self.sock if stage == "tcp" else self.sock.dup.return_value
                interrupt.shutdown.side_effect = lambda _: shutdown.set()

                def stall(*args, **kwargs):
                    if stage == "proxy":
                        self.clock.advance(11)  # deadline even while reading CONNECT headers
                    else:
                        self.cancel.set()
                    if not shutdown.wait(2):
                        raise AssertionError("connecting socket was not interrupted")
                    raise OSError("fixture socket shut down")

                if stage == "tcp":
                    self.sock.connect.side_effect = stall
                if stage == "proxy":
                    self.proxy.return_value = ("proxy.example", 8080, None, None)
                    def proxy_line(size):
                        self.sock.makefile.return_value.readline.side_effect = stall
                        return b"HTTP/1.1 200 OK\r\n"
                    self.sock.makefile.return_value.readline.side_effect = proxy_line
                if stage == "tls":
                    self.proxy.return_value = None
                    self.tls.wrap_socket.side_effect = stall
                self.cancelled_get()
                self.dial_finished()
                interrupt.shutdown.assert_called_once_with(socket.SHUT_RDWR)
                interrupt.close.assert_called_once_with()
                self.sock.close.assert_called_once_with()
                if stage == "proxy":
                    self.assertIn(b"CONNECT " + USGS.encode() + b":443 ", self.sock.sendall.call_args.args[0])
                    self.tls.wrap_socket.assert_not_called()
                if stage == "tls":
                    self.tls.wrap_socket.assert_called_once_with(self.sock, server_hostname=USGS)

    def test_each_address_uses_the_remaining_absolute_budget(self):
        second = mock.Mock()
        self.socket.side_effect = [self.sock, second]

        def resolve(*args):
            self.clock.advance(2)
            return [self.address, self.address[:4] + (("127.0.0.2", 443),)]

        def refuse(addr):
            self.clock.advance(3)
            raise ConnectionRefusedError

        self.resolve.side_effect = resolve
        self.sock.connect.side_effect = refuse
        tls = self.tls.wrap_socket.return_value
        tls.makefile.return_value = io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        with nf.request_window(110, self.cancel):
            self.assertEqual(self.f.get(url(), max_bytes=2).body, b"ok")
        self.assertEqual(self.sock.settimeout.call_args_list, [mock.call(8)])
        self.sock.close.assert_called_once_with()
        self.sock.dup.assert_not_called()
        second.dup.return_value.close.assert_called_once_with()
        self.assertEqual(second.settimeout.call_args_list, [mock.call(5), mock.call(5)])
        tls.settimeout.assert_called_once_with(5)
        self.tls.wrap_socket.assert_called_once_with(second, server_hostname=USGS)
        self.pool.assert_called_once()
        self.assertIs(self.pool.call_args.args[1]._create_connection, socket.create_connection)
        self.slot.release.assert_called_once_with()

    def test_late_tls_result_is_closed_after_caller_releases_permits(self):
        # Platform certificate verification can outlast shutdown of the socket.
        release = threading.Event()
        wrapped = mock.Mock()

        def verify(*args, **kwargs):
            self.cancel.set()
            if not release.wait(2):
                raise AssertionError("request waited for platform verification")
            return wrapped

        self.tls.wrap_socket.side_effect = verify
        try:
            self.cancelled_get()
            self.sock.dup.return_value.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        finally:
            release.set()
            self.dial_finished()
        wrapped.close.assert_called_once_with()
        wrapped.sendall.assert_not_called()
        self.pool.assert_not_called()

    def test_without_window_uses_standard_connect_read_timeout_and_byte_cap(self):
        # This transport also serves tile fetchers. Only http.client's normal
        # connector should see their fresh connection, with their policy timeout.
        self.tls.wrap_socket.return_value = self.sock
        self.sock.makefile.return_value = io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\nabcdef")
        with mock.patch.object(socket, "create_connection", return_value=self.sock) as connect:
            with self.assertRaises(nf.TooLarge):
                self.f.get(url(), max_bytes=2)
        connect.assert_called_once_with((USGS, 443), 30, None)
        self.sock.settimeout.assert_called_once_with(40)
        self.resolve.assert_not_called()
        self.sock.dup.assert_not_called()
        self.pool.assert_not_called()
        self.slot.release.assert_called_once_with()


class RetryTest(unittest.TestCase):
    def test_backoff_full_jitter(self):
        """503, 503, 200: two sleeps, each within [0, base * 2^k] and exactly the seeded draws."""
        f, clock, sleep, tr = fetcher({USGS: [(503, {}, b"", 0), (503, {}, b"", 0), (200, {}, b"ok", 0)]})
        r = f.get(url())
        self.assertEqual((r.status, r.body), (200, b"ok"))
        self.assertEqual(len(tr.calls), 3)
        p = nf.POLICIES[USGS]
        self.assertEqual(len(sleep.sleeps), 2)
        rng = random.Random(7)
        for k, s in enumerate(sleep.sleeps):
            self.assertTrue(0 <= s <= p.base_delay * 2 ** k)
            self.assertEqual(s, rng.uniform(0.0, min(p.max_delay, p.base_delay * 2 ** k)))
        self.assertEqual(f.snapshot()[USGS]["retries"], 2)

    def test_attempts_bounded(self):
        f, clock, sleep, tr = fetcher({USGS: [(500, {}, b"", 0)]})
        with self.assertRaises(nf.FetchFailed) as cm:
            f.get(url())
        self.assertEqual(cm.exception.status, 500)
        self.assertEqual(len(tr.calls), nf.POLICIES[USGS].max_attempts)

    def test_network_errors_retried(self):
        f, clock, sleep, tr = fetcher({USGS: [ConnectionResetError("reset"), (200, {}, b"ok", 0)]})
        self.assertEqual(f.get(url()).body, b"ok")
        self.assertEqual(f.snapshot()[USGS]["errors"], 1)


IGN_WFS = "https://data.geopf.fr/wfs/ows?SERVICE=WFS&REQUEST=GetFeature&TYPENAMES=BDTOPO_V3:troncon_de_route"


class FinalFaultTest(unittest.TestCase):
    """tq457 (A): a request that opts in (get(..., retry_fault="final"): the IGN WFS lane, roadz / bdtopo) faults the
    builds once when the LOGICAL fetch fails (its last attempt, or a cancel after a failed attempt), never for an
    attempt a later 200 makes good. Every other request faults per failed attempt as before (pinned here too)."""

    def get(self, f, final=True):
        kw = {"retry_fault": "final"} if final else {}
        return f.get(IGN_WFS, lane="ign_wfs", **kw)

    def delta(self, script, final=True, exc=None):
        """(faults added, the build's n, the exception or None) of one get under a revisit scope."""
        import revisit
        f, clock, sleep, tr = fetcher({"data.geopf.fr": list(script)})
        self.f, self.tr = f, tr
        n0 = revisit.faults()
        got = None
        with revisit.scope() as b:
            try:
                self.get(f, final)
            except BaseException as e:      # noqa: B902 (RequestCancelled is no FetchError)
                got = e
        if exc is None:
            self.assertIsNone(got)
        else:
            self.assertIsInstance(got, exc)
        return revisit.faults() - n0, b.n, got

    def test_reset_then_200_faults_nothing(self):
        d, n, _ = self.delta([ConnectionResetError("reset"), (200, {}, b"{}", 0)])
        self.assertEqual((d, n), (0, 0))
        self.assertEqual(self.f.snapshot()["data.geopf.fr#ign_wfs"]["errors"], 1)     # (telemetry as before)

    def test_503_503_200_faults_nothing(self):
        d, n, _ = self.delta([(503, {}, b"", 0), (503, {}, b"", 0), (200, {}, b"{}", 0)])
        self.assertEqual((d, n), (0, 0))
        snap = self.f.snapshot()["data.geopf.fr#ign_wfs"]
        self.assertEqual((snap["retries"], snap["s5xx"]), (2, 2))

    def test_final_failure_faults_once(self):
        d, n, e = self.delta([(500, {}, b"", 0)], exc=nf.FetchFailed)
        self.assertEqual((d, n), (1, 1))
        self.assertTrue(e.faulted)
        self.assertEqual(len(self.tr.calls), nf.POLICIES["data.geopf.fr#ign_wfs"].max_attempts)

    def test_503_then_404_faults_nothing(self):
        d, n, _ = self.delta([(503, {}, b"", 0), (404, {}, b"", 0)], exc=nf.NotFound)
        self.assertEqual((d, n), (0, 0))

    def test_lone_404_faults_nothing(self):
        self.assertEqual(self.delta([(404, {}, b"", 0)], exc=nf.NotFound)[:2], (0, 0))

    def test_stale_ok_failure_faults_nothing(self):
        import revisit
        f, *_ = fetcher({"data.geopf.fr": [(500, {}, b"", 0)]})
        n0 = revisit.faults()
        with nf.stale_ok(True), self.assertRaises(nf.FetchFailed) as cm:
            self.get(f)
        self.assertEqual(revisit.faults(), n0)
        self.assertFalse(cm.exception.faulted)

    def test_retry_after_faults_once(self):
        d, n, _ = self.delta([(503, {"Retry-After": "30"}, b"", 0)], exc=nf.RateLimited)
        self.assertEqual((d, n), (1, 1))

    def test_cancel_after_a_failed_attempt_faults_once(self):
        """The request window cancelled while the first attempt fails: the retry is never made (RequestCancelled, no
        FetchError) and the failed attempt is the logical fetch's failure: one fault, as before (a build must not be
        kept on a fetch that never answered)."""
        cancel = threading.Event()

        def reset_and_cancel():
            cancel.set()
            return ConnectionResetError("reset")

        class Tr(FakeTransport):
            def request(self, url, headers, timeout):
                self.calls.append(url)
                raise reset_and_cancel()
        import revisit
        f, clock, sleep, _ = fetcher()
        f.transport = Tr(clock)
        n0 = revisit.faults()
        with revisit.scope() as b, nf.request_window(time.monotonic() + 60.0, cancel):
            with self.assertRaises(nf.RequestCancelled):
                self.get(f)
        self.assertEqual((revisit.faults() - n0, b.n), (1, 1))
        self.assertEqual(len(f.transport.calls), 1)

    def test_cancel_before_any_failed_attempt_faults_nothing(self):
        cancel = threading.Event()

        class Tr(FakeTransport):
            def request(self, url, headers, timeout):
                cancel.set()        # (the window closes while the first attempt's 200 comes)
                return 200, {}, b"{}"
        import revisit
        f, clock, sleep, _ = fetcher()
        f.transport = Tr(clock)
        n0 = revisit.faults()
        with revisit.scope() as b, nf.request_window(time.monotonic() + 60.0, cancel):
            with self.assertRaises(nf.RequestCancelled):
                self.get(f)
        self.assertEqual((revisit.faults() - n0, b.n), (0, 0))

    def test_breaker_opened_between_attempts_faults_once(self):
        """[reset], then another worker opens the lane's breaker before the retry: HostUnavailable (built, and
        counted, as any admission error) is the one fault; the reset before it is not counted again."""
        f, clock, sleep, _ = fetcher()
        h = f.host("data.geopf.fr#ign_wfs")

        class Tr(FakeTransport):
            def request(self, url, headers, timeout):
                h.breaker.trip(60.0)
                raise ConnectionResetError("reset")
        import revisit
        f.transport = Tr(clock)
        n0 = revisit.faults()
        with revisit.scope() as b, self.assertRaises(nf.HostUnavailable):
            self.get(f)
        self.assertEqual((revisit.faults() - n0, b.n), (1, 1))

    # ---- not opted in: per attempt, as before (pins) ----
    def test_default_reset_then_200_faults_per_attempt(self):
        self.assertEqual(self.delta([ConnectionResetError("reset"), (200, {}, b"{}", 0)], final=False)[:2], (1, 1))

    def test_default_503_503_200_faults_per_attempt(self):
        self.assertEqual(self.delta([(503, {}, b"", 0), (503, {}, b"", 0), (200, {}, b"{}", 0)], final=False)[:2],
                         (2, 2))

    def test_default_500x3_faults_per_attempt(self):
        d, n, e = self.delta([(500, {}, b"", 0)], final=False, exc=nf.FetchFailed)
        self.assertEqual((d, n), (3, 3))
        self.assertTrue(e.faulted)

    def test_default_other_host_faults_per_attempt(self):
        import revisit
        f, *_ = fetcher({USGS: [ConnectionResetError("reset"), (200, {}, b"ok", 0)]})
        n0 = revisit.faults()
        self.assertEqual(f.get(url()).body, b"ok")
        self.assertEqual(revisit.faults() - n0, 1)

    def test_unknown_retry_fault_refused(self):
        f, *_ = fetcher()
        with self.assertRaises(ValueError):
            f.get(IGN_WFS, lane="ign_wfs", retry_fault="sometimes")

    def test_direct_construction_still_faults(self):
        import revisit
        n0 = revisit.faults()
        e = nf.FetchFailed("x")
        self.assertEqual(revisit.faults(), n0 + 1)
        self.assertTrue(e.faulted)


class RetryAfterTest(unittest.TestCase):
    def test_pauses_the_host(self):
        """429 with Retry-After: 7: no retry, and no request to the host (from any thread) before t+7."""
        f, clock, sleep, tr = fetcher({USGS: [(429, {"Retry-After": "7"}, b"", 0), (200, {}, b"ok", 0)]})
        with self.assertRaises(nf.RateLimited) as cm:
            f.get(url())
        self.assertEqual(cm.exception.retry_after, 7.0)
        self.assertEqual((len(tr.calls), sleep.sleeps), (1, []))
        clock.advance(6.9)
        out = []

        def other():
            try:
                f.get(url(USGS, 1))
            except nf.FetchError as e:
                out.append(e)
        t = threading.Thread(target=other)
        t.start()
        t.join(5)
        self.assertIsInstance(out[0], nf.HostUnavailable)
        self.assertEqual(len(tr.calls), 1)
        self.assertEqual(f.host(USGS).bucket.level(), 0.0)      # emptied, nothing refilled yet
        clock.advance(0.1)
        self.assertEqual(f.get(url(USGS, 2)).body, b"ok")      # the probe at t+7
        self.assertGreaterEqual(tr.calls[1][0] - tr.calls[0][0], 7.0)
        self.assertEqual(f.unavailable_hosts(), [])

    def test_503_retry_after(self):
        f, clock, sleep, tr = fetcher({MT: [(503, {"retry-after": "20"}, b"", 0)]})
        with self.assertRaises(nf.RateLimited):
            f.get(url(MT))
        self.assertEqual(f.unavailable_hosts(), [MT])

    def test_a_lane_has_its_own_breaker_under_the_hosts_policy(self):
        """GitHub #350: the status bar's town lookups timed out, opened photon.komoot.io's breaker and the map's
        search said 'unavailable'. A lane is the host's policy with its own bucket and breaker."""
        P = "photon.komoot.io"
        f, clock, sleep, tr = fetcher()
        f.host(P + "#reverse").breaker.trip(60)
        with self.assertRaises(nf.HostUnavailable):
            f.get(f"https://{P}/reverse?lat=1&lon=2", lane="reverse")
        self.assertEqual(f.get(f"https://{P}/api/?q=x").body, b"data")          # search: still open
        self.assertIs(f.host(P + "#reverse").policy, f.host(P).policy)

    def test_optional_hosts_left_out_of_the_status(self):
        """GitHub #23: SourceForge (gravity only) blocked in the player's country showed "Degraded" for good."""
        f, clock, sleep, tr = fetcher()
        for h in (MT, "downloads.sourceforge.net", "api.open-meteo.com"):
            f.host(h).breaker.trip(60)
        self.assertEqual(f.unavailable_hosts(), sorted([MT, "downloads.sourceforge.net", "api.open-meteo.com"]))
        self.assertEqual(f.unavailable_hosts(optional=False), [MT])

    def test_regional_imagery_left_out_of_the_status(self):
        """Lower Saxony's WMS down for maintenance (2026-10-21): the banner named it while Sentinel-2 drew every tile."""
        f, clock, sleep, tr = fetcher()
        for h in (MT, "opendata.lgln.niedersachsen.de"):
            f.host(h).breaker.trip(60)
        self.assertEqual(f.unavailable_hosts(optional=False), [MT])

    def test_parse(self):
        self.assertEqual(nf.parse_retry_after("7"), 7.0)
        self.assertEqual(nf.parse_retry_after("0"), nf.RETRY_AFTER_MIN)
        self.assertEqual(nf.parse_retry_after("86400"), nf.RETRY_AFTER_MAX)         # clamped to 15 min
        date = email.utils.formatdate(T0 + 20, usegmt=True)                         # an HTTP date
        self.assertAlmostEqual(nf.parse_retry_after(date, now_wall=T0), 20.0, places=3)
        self.assertEqual(nf.parse_retry_after(email.utils.formatdate(T0 + 4 * 3600, usegmt=True), now_wall=T0),
                         nf.RETRY_AFTER_MAX)
        self.assertIsNone(nf.parse_retry_after("soon"))
        self.assertIsNone(nf.parse_retry_after(None))

    def test_429_without_header_backs_off(self):
        f, clock, sleep, tr = fetcher({USGS: [(429, {}, b"", 0)]})
        with self.assertRaises(nf.RateLimited):
            f.get(url())
        self.assertEqual(len(tr.calls), nf.POLICIES[USGS].max_attempts)
        self.assertEqual(len(sleep.sleeps), nf.POLICIES[USGS].max_attempts - 1)


class BreakerTest(unittest.TestCase):
    def test_open_probe_double_close(self):
        pol = nf.with_policy(nf.POLICIES, USGS, max_attempts=1)
        f, clock, sleep, tr = fetcher({USGS: [(502, {}, b"", 0)]}, policies=pol)
        p = pol[USGS]
        for i in range(p.breaker_threshold):
            with self.assertRaises(nf.FetchFailed):
                f.get(url(USGS, i))
        n = len(tr.calls)
        with self.assertRaises(nf.HostUnavailable) as cm:
            f.get(url(USGS, 99))
        self.assertEqual(len(tr.calls), n)                      # no network while open
        self.assertAlmostEqual(cm.exception.retry_after, p.breaker_open)
        clock.advance(p.breaker_open)
        with self.assertRaises(nf.FetchFailed):                 # the probe fails ...
            f.get(url(USGS, 100))
        self.assertEqual(len(tr.calls), n + 1)
        with self.assertRaises(nf.HostUnavailable) as cm:      # ... open for twice as long
            f.get(url(USGS, 101))
        self.assertAlmostEqual(cm.exception.retry_after, 2 * p.breaker_open)
        clock.advance(2 * p.breaker_open)
        tr.script[USGS] = [(200, {}, b"ok", 0)]
        self.assertEqual(f.get(url(USGS, 102)).body, b"ok")   # the probe succeeds: closed
        self.assertEqual(f.host(USGS).breaker.state, "closed")
        self.assertEqual(f.host(USGS).breaker.open_s, p.breaker_open)

    def test_one_probe_at_a_time(self):
        clock = FakeClock()
        b = nf.CircuitBreaker(2, 30.0, 10.0, 900.0, clock)
        b.failure()
        self.assertTrue(b.failure())
        clock.advance(10.0)
        self.assertEqual(b.allow()[:2], (True, True))
        self.assertFalse(b.allow()[0])                          # a probe is out
        b.release_probe()                                       # it was dropped before the network
        self.assertEqual(b.allow()[:2], (True, True))

    def test_may_try_once_the_open_time_is_over(self):
        """may_try: false while open, true once a probe is due (is_open() stays true until a request probes),
        false again while that probe is out."""
        clock = FakeClock()
        b = nf.CircuitBreaker(2, 30.0, 10.0, 900.0, clock)
        self.assertTrue(b.may_try())
        b.failure()
        b.failure()
        self.assertFalse(b.may_try())
        clock.advance(10.0)
        self.assertTrue(b.is_open())
        self.assertTrue(b.may_try())
        self.assertEqual(b.allow()[:2], (True, True))
        self.assertFalse(b.may_try())                           # its probe is out
        b.success()
        self.assertTrue(b.may_try())

    def test_a_late_success_does_not_close_an_open_breaker(self):
        """A request sent before the host said Retry-After answers 200 afterwards: the breaker stays
        open (only its probe closes it), so demand keeps failing over at once instead of sleeping out
        the pause on the emptied bucket."""
        gate, sent = threading.Event(), threading.Event()
        f, clock, sleep, tr = fetcher({f"{USGS}/tile/10/1/": [(429, {"Retry-After": "20"}, b"", 0)]})
        request = tr.request

        def gated(u, headers, timeout):
            if u == url(USGS, 0):
                sent.set()
                gate.wait(5)
            return request(u, headers, timeout)
        tr.request = gated
        out = []
        th = threading.Thread(target=lambda: out.append(f.get(url(USGS, 0))))
        th.start()
        self.assertTrue(sent.wait(5))
        with self.assertRaises(nf.RateLimited):
            f.get(url(USGS, 1))
        gate.set()
        th.join(5)
        self.assertEqual(out[0].body, b"data")                 # the late answer is still delivered
        self.assertEqual(f.unavailable_hosts(), [USGS])
        n = len(tr.calls)
        with self.assertRaises(nf.HostUnavailable):
            f.get(url(USGS, 2))
        self.assertEqual((len(tr.calls), sleep.sleeps), (n, []))

    def test_failures_outside_the_window_do_not_add_up(self):
        clock = FakeClock()
        b = nf.CircuitBreaker(3, 30.0, 10.0, 900.0, clock)
        for _ in range(5):
            self.assertFalse(b.failure())
            self.assertFalse(b.failure())
            clock.advance(31.0)
        self.assertEqual(b.state, "closed")

    def test_on_circuit_closed_callback_fires_on_recovery(self):
        closed_hosts = []
        pol = nf.with_policy(nf.POLICIES, USGS, max_attempts=1)
        f, clock, sleep, tr = fetcher({USGS: [(502, {}, b"", 0)]}, policies=pol)
        f.on_circuit_closed = lambda name: closed_hosts.append(name)
        p = pol[USGS]
        for i in range(p.breaker_threshold):
            with self.assertRaises(nf.FetchFailed):
                f.get(url(USGS, i))
        self.assertEqual(f.host(USGS).breaker.state, "open")
        self.assertEqual(closed_hosts, [])

        clock.advance(p.breaker_open)
        tr.script[USGS] = [(200, {}, b"ok", 0)]
        self.assertEqual(f.get(url(USGS, 100)).body, b"ok")
        self.assertEqual(f.host(USGS).breaker.state, "closed")
        self.assertEqual(closed_hosts, [USGS])


def terrarium_png(elev, size):
    v = np.full((size, size), elev + 32768.0)
    r = np.floor(v / 256)
    g = np.floor(v - r * 256)
    b = np.round((v - r * 256 - g) * 256)
    a = np.stack([r, g, b], -1).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(a, "RGB").save(buf, "PNG")
    return buf.getvalue()


class DemFailoverTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def dem(self, script):
        f, clock, sleep, tr = fetcher(script)
        return demmod.Dem(self.tmp.name, fetch_workers=2, fetcher=f), f, clock, tr

    def test_open_mapterhorn_uses_aws(self):
        d, f, clock, tr = self.dem({"amazonaws": [(200, {}, terrarium_png(123.0, 256), 0)]})
        f.host(MT).breaker.trip(60.0)
        a = d.tiles([(13, 1000, 2000)])[(13, 1000, 2000)]
        self.assertTrue(np.allclose(a, 123.0))
        self.assertTrue(tr.calls and all("amazonaws" in c[1] for c in tr.calls))
        self.assertEqual(len(tr.calls), 4)                      # AWS z14 for the z13 key
        self.assertEqual(d.stats_snapshot()["mapterhorn:failover"], 1)

    def test_failing_mapterhorn_fails_over(self):
        d, f, clock, tr = self.dem({MT: [(503, {}, b"", 0)], "amazonaws": [(200, {}, terrarium_png(-5.0, 256), 0)]})
        a = d.tiles([(10, 1, 2)])[(10, 1, 2)]
        self.assertTrue(np.allclose(a, -5.0))                   # AWS as it is (no sea clamp on failover)

    def test_both_down(self):
        d, f, clock, tr = self.dem({MT: [OSError("down")], "amazonaws": [OSError("down")]})
        with self.assertRaises(demmod.DemUnavailable):
            d.tiles([(10, 1, 2)])

    @mock.patch.object(demmod, "ENDPOINT_RELEASE", demmod.MT_RELEASE)
    def test_404_marker_ttl_and_400(self):
        mt = terrarium_png(50.0, 512)
        d, f, clock, tr = self.dem({MT: [(404, {}, b"", 0)], "amazonaws": [(200, {}, terrarium_png(7.0, 256), 0)]})
        d._download(demmod.MAPTERHORN, 10, 1, 2)
        miss = os.path.join(self.tmp.name, "mapterhorn", demmod.MT_RELEASE, "10", "1", "2.404")
        self.assertTrue(missindex.known(miss))
        self.assertFalse(os.path.exists(miss), "a line in the column's miss index, no marker file")
        n = len(tr.calls)
        self.assertIsNone(d._download(demmod.MAPTERHORN, 10, 1, 2))     # remembered
        self.assertEqual(len(tr.calls), n)
        old = clock() - nf.POLICIES[MT].miss_ttl - 60      # the fetcher's wall clock (T0), not the real one
        missindex.record(miss, t=old)                           # 90 days old
        tr.script[MT] = [(200, {}, mt, 0)]
        self.assertEqual(d._download(demmod.MAPTERHORN, 10, 1, 2), mt)  # asked again: Mapterhorn has lidar now
        self.assertFalse(missindex.known(miss))
        # an old-style marker file works the same way, and goes when the data arrives
        old_miss = os.path.join(self.tmp.name, "mapterhorn", demmod.MT_RELEASE, "10", "3", "3.404")
        os.makedirs(os.path.dirname(old_miss))
        open(old_miss, "wb").close()
        n = len(tr.calls)
        self.assertIsNone(d._download(demmod.MAPTERHORN, 10, 3, 3))
        self.assertEqual(len(tr.calls), n, "a fresh old marker: remembered")
        os.utime(old_miss, (old, old))
        tr.script[MT] = [(200, {}, mt, 0)]
        self.assertEqual(d._download(demmod.MAPTERHORN, 10, 3, 3), mt)
        self.assertFalse(os.path.exists(old_miss))
        # AWS misses never expire
        aws_miss = os.path.join(self.tmp.name, "aws-terrarium", "11", "0", "0.404")
        missindex.record(aws_miss, t=1)
        self.assertIsNone(d._download(demmod.AWS, 11, 0, 0))
        # 400: an error, no miss remembered
        tr.script[MT] = [(400, {}, b"", 0)]
        with self.assertRaises(nf.FetchFailed):
            d._download(demmod.MAPTERHORN, 10, 5, 5)
        self.assertFalse(missindex.known(os.path.join(self.tmp.name, "mapterhorn", demmod.MT_RELEASE, "10", "5", "5.404")))

    def test_undecodable_tile_fails_over_and_is_not_kept(self):
        """A 200 whose body is no image (empty, or cut short where the server sent no length): the tile
        comes from AWS and the bad file leaves the cache (kept, it would fail every later session)."""
        bad = terrarium_png(50.0, 512)[:120]
        d, f, clock, tr = self.dem({MT: [(200, {}, bad, 0)], "amazonaws": [(200, {}, terrarium_png(7.0, 256), 0)]})
        a = d.tiles([(10, 1, 2)])[(10, 1, 2)]
        self.assertTrue(np.allclose(a, 7.0))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "mapterhorn", demmod.MT_RELEASE, "10", "1", "2.webp")))
        tr.script["amazonaws"] = [(200, {}, b"", 0)]
        with self.assertRaises(demmod.DemUnavailable):          # AWS too: no exception from PIL
            d.tiles([(10, 3, 3)])
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "aws-terrarium", "11", "6", "6.png")))
        self.assertEqual(d.stats_snapshot()["aws-terrarium:undecodable"], 1)

    def test_disk_hits_offline(self):
        f, clock, sleep, tr = fetcher(offline=True)
        p = os.path.join(self.tmp.name, "mapterhorn", demmod.MT_RELEASE, "10", "1", "2.webp")
        os.makedirs(os.path.dirname(p))
        buf = io.BytesIO()
        Image.open(io.BytesIO(terrarium_png(77.0, 512))).save(buf, "WEBP", lossless=True)
        with open(p, "wb") as fh:
            fh.write(buf.getvalue())
        d = demmod.Dem(self.tmp.name, fetch_workers=2, fetcher=f)
        self.assertTrue(np.allclose(d.tiles([(10, 1, 2)])[(10, 1, 2)], 77.0))
        with self.assertRaises(demmod.DemUnavailable):
            d.tiles([(10, 3, 3)])
        self.assertEqual(tr.calls, [])


class ClassifyTest(unittest.TestCase):
    def test_classes(self):
        f, clock, sleep, tr = fetcher({
            "/404/": [(404, {}, b"", 0)], "/410/": [(410, {}, b"", 0)],
            "/400/": [(400, {}, b"", 0)],
            "/302/": [(302, {"location": "https://maps.eox.at/"}, b"", 0)],
            "/html/": [(200, {"content-type": "text/html"}, b"<!DOCTYPE html><html>busy</html>", 0)]})
        with self.assertRaises(nf.NotFound):
            f.get(f"https://{EOX}/404/1")
        with self.assertRaises(nf.NotFound):
            f.get(f"https://{EOX}/410/1")
        n = len(tr.calls)
        with self.assertRaises(nf.FetchFailed) as cm:
            f.get(f"https://{EOX}/400/1")
        self.assertEqual((cm.exception.status, len(tr.calls)), (400, n + 1))       # not retried
        with self.assertRaises(nf.RateLimited):                                     # EOX's throttle redirect
            f.get(f"https://{EOX}/302/1")
        n = len(tr.calls)
        with self.assertRaises(nf.BadResponse):
            f.get(f"https://{EOX}/html/1")
        self.assertEqual(len(tr.calls), n + 1)
        self.assertEqual(f.host(EOX).breaker.state, "open")         # 5 failures: 400, 3 x 302, the HTML page
        st = f.snapshot()[EOX]
        self.assertEqual((st["s404"], st["s3xx"], st["s4xx"]), (2, 3, 3))


class PolicyTest(unittest.TestCase):
    def test_category_overpass_timeout_and_breaker(self):
        f, clock, sleep, tr = fetcher()
        with mock.patch.object(tr, "request", side_effect=TimeoutError("slow Overpass")) as request:
            with self.assertRaises(nf.FetchFailed):
                f.get("https://overpass-api.de/api/interpreter?data=offline-test")
            self.assertEqual(request.call_count, 1, "no automatic retry")
            self.assertEqual(request.call_args.args[2], (4.0, 65.0), "connect quickly, allow the 60 s bus query to finish")
            with self.assertRaises(nf.HostUnavailable):
                f.get("https://overpass-api.de/api/interpreter?data=offline-test")
            self.assertEqual(request.call_count, 1, "the breaker still prevents another request")
        self.assertEqual(nf.POLICIES["query.wikidata.org"].timeout, 7.0)

    def test_denied_hosts(self):
        f, clock, sleep, tr = fetcher()
        for host in ("vector.openstreetmap.org", "build.protomaps.com"):
            for kind in nf.KINDS:
                with self.assertRaises(nf.PolicyDenied):
                    f.get(f"https://{host}/x", kind=kind)
        self.assertEqual(tr.calls, [])

    def test_interactive_only_and_predownload(self):
        pol = dict(nf.POLICIES, **{"tile.example.org": nf.HostPolicy(interactive_only=True, allow_prefetch=True)})
        f, clock, sleep, tr = fetcher(policies=pol)
        with self.assertRaises(nf.PolicyDenied):
            f.get("https://tile.example.org/1/2/3.png", kind="prefetch")
        f.get("https://tile.example.org/1/2/3.png")
        with self.assertRaises(nf.PolicyDenied):                     # not for offline storage
            f.get("https://api.open-meteo.com/v1/forecast", kind="predownload")
        f.get(url(USGS), kind="predownload")                          # public domain: may be pre-downloaded
        with self.assertRaises(nf.PolicyDenied):                     # the weather is never prefetched
            f.get("https://api.open-meteo.com/v1/forecast", kind="prefetch")

    def test_unknown_host_default(self):
        f, clock, sleep, tr = fetcher()
        self.assertEqual(f.policy("example.org"), nf.DEFAULT_POLICY)
        self.assertFalse(nf.DEFAULT_POLICY.allow_prefetch)
        self.assertLessEqual(nf.DEFAULT_POLICY.rate, 2.0)

    def test_policies_match_the_plan(self):
        """docs/research/2026-10-10-rate-limits.md §5.2 for the hosts in use, raised 2026-10-16 (USGS again 2026-10-23)
        (docs/research/2026-10-16-rate-limits-raised.md); EOX again 2026-10-30, weather and IMS 2026-11-30."""
        want = {USGS: (100, 300, 32, 150000), EOX: (40, 160, 24, 80000), MT: (50, 200, 32, 80000),
                "s3.amazonaws.com": (50, 100, 8, None), "api.open-meteo.com": (0.25, 4, 1, 1000),
                "noaadata.apps.nsidc.org": (0.2, 2, 1, 24),
                "downloads.sourceforge.net": (1, 1, 1, None)}
        for h, (rate, burst, conc, soft) in want.items():
            p = nf.POLICIES[h]
            self.assertEqual((p.rate, p.burst, p.max_conc, p.daily_budget), (rate, burst, conc, soft), h)
        self.assertEqual(nf.POLICIES["api.open-meteo.com"].daily_hard, 1500)         # 3,000 forecast calls
        self.assertEqual(nf.POLICIES["noaadata.apps.nsidc.org"].daily_hard, 48)
        self.assertEqual(nf.POLICIES[MT].miss_ttl, 90 * nf.DAY)
        self.assertIsNone(nf.POLICIES["s3.amazonaws.com"].miss_ttl)


class BudgetTest(unittest.TestCase):
    def test_soft_and_hard(self):
        pol = nf.with_policy(nf.POLICIES, USGS, daily_budget=10, burst=100.0, rate=100.0)
        f, clock, sleep, tr = fetcher(policies=pol)
        with self.assertLogs("earthd.net", "WARNING") as logs:
            for i in range(8):
                f.get(url(USGS, i), kind="prefetch")
            with self.assertRaises(nf.BudgetExceeded):           # 80 %: no more prefetch
                f.get(url(USGS, 8), kind="prefetch")
            f.get(url(USGS, 9))                                   # demand goes on
            f.get(url(USGS, 10))
            self.assertEqual(f.host(USGS).bucket.rate, 100.0)
            f.get(url(USGS, 11))                                  # 100 %: half rate
            self.assertEqual(f.host(USGS).bucket.rate, 50.0)
            f.get(url(USGS, 12))
        self.assertEqual(len(logs.output), 2)                     # 80 %, then over budget (once an hour)
        pol = nf.with_policy(nf.POLICIES, "api.open-meteo.com", daily_hard=2, burst=10.0, rate=10.0)
        f, clock, sleep, tr = fetcher(policies=pol)
        f.get("https://api.open-meteo.com/a")
        f.get("https://api.open-meteo.com/b")
        with self.assertRaises(nf.BudgetExceeded):
            f.get("https://api.open-meteo.com/c")
        self.assertEqual(len(tr.calls), 2)

    def test_persisted_per_utc_day(self):
        with tempfile.TemporaryDirectory() as d:
            f, clock, sleep, tr = fetcher(stats_dir=d)
            for i in range(3):
                f.get(url(USGS, i))
            f.get(url(MT))
            f.close()
            day = time.strftime("%Y-%m-%d", time.gmtime(T0))
            with open(os.path.join(d, f"{day}.json")) as fh:
                saved = json.load(fh)
            self.assertEqual(saved["hosts"][USGS]["requests"], 3)
            self.assertEqual(saved["hosts"][USGS]["budget_left"], nf.POLICIES[USGS].daily_budget - 3)
            # a restart the same day goes on counting
            f2 = nf.Fetcher(clock=clock, sleep=sleep, transport=tr, wall=clock, stats_dir=d)
            self.assertEqual(f2.snapshot()[MT]["requests"], 1)    # loaded, not used yet: kept
            f2.get(url(USGS, 9))
            self.assertEqual(f2.snapshot()[USGS]["requests"], 4)
            f2.flush()
            with open(os.path.join(d, f"{day}.json")) as fh:
                self.assertEqual(json.load(fh)["hosts"][MT]["requests"], 1)
            # the next UTC day starts at zero; yesterday's file stays
            clock.advance(nf.DAY)
            f2.get(url(USGS, 10))
            self.assertEqual(f2.snapshot()[USGS]["requests"], 1)
            self.assertNotIn(MT, f2.snapshot())
            with open(os.path.join(d, f"{day}.json")) as fh:
                self.assertEqual(json.load(fh)["hosts"][USGS]["requests"], 4)

    def test_summary_once_a_minute(self):
        with tempfile.TemporaryDirectory() as d:
            f, clock, sleep, tr = fetcher({MT: [(404, {}, b"", 0)]}, stats_dir=d)
            self.assertEqual(f.tick(), "")
            f.get(url(USGS))
            with self.assertRaises(nf.NotFound):
                f.get(url(MT))
            line = f.tick()
            self.assertIn(f"{USGS} 1 req", line)
            self.assertIn(f"{MT} 1 req", line)
            self.assertIn("s404 1", line)
            self.assertEqual(f.tick(), "")                        # nothing new
            self.assertTrue(os.listdir(d))


class UserAgentTest(unittest.TestCase):
    def test_project_user_agent_and_nothing_personal(self):
        self.assertEqual(nf.USER_AGENT, f"BeamNG.Earth/{earthd.SERVER_VERSION} (+https://github.com/TecnaGamer/BeamNG.Earth)")
        f, clock, sleep, tr = fetcher()
        for u in (url(USGS), url(EOX), url(MT), "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/1/0/0.png",
                  "https://api.open-meteo.com/v1/forecast?latitude=1"):
            f.get(u)
        personal = {os.path.expanduser("~"), socket.gethostname(), getpass.getuser()}
        try:
            personal.add(os.getlogin())
        except OSError:
            pass
        for _, u, headers in tr.calls:
            # (a gzip host's Accept-Encoding says nothing about the player)
            self.assertEqual({k: v for k, v in headers.items() if k != "Accept-Encoding"}, {"User-Agent": nf.USER_AGENT})
            # the project URL is the one identifying part (its owner is the project, not the player)
            text = (u + " " + json.dumps(headers)).replace(nf.PROJECT_URL, "")
            for s in personal:
                if s:
                    self.assertNotIn(s, text)
            self.assertNotRegex(text, r"[\w.]+@[\w.]+")

    def test_gravity_download_through_the_fetcher(self):
        """gravity._download: the project UA through a session (one slot), and no download offline."""
        data = b"egm" * 1000
        import hashlib
        seen = []

        class Resp(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

        def urlopen(req, timeout, context=None):       # (context: the Windows certificate check, #640)
            seen.append(dict(req.header_items()))
            return Resp(data)
        f, clock, sleep, tr = fetcher()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(gravity.urllib.request, "urlopen", urlopen):
            dest = os.path.join(d, "egm.tar.bz2")
            gravity._download(gravity.EGM2008_URL, dest, hashlib.sha256(data).hexdigest(), len(data),
                              log=lambda s: None, net=f)
            self.assertTrue(os.path.exists(dest))
            self.assertEqual(seen, [{"User-agent": nf.USER_AGENT}])
            self.assertEqual(f.snapshot()["downloads.sourceforge.net"]["requests"], 1)
            off, *_ = fetcher(offline=True)
            with self.assertRaises(nf.Offline):
                gravity._download(gravity.EGM2008_URL, dest + "2", "0", 10, log=lambda s: None, net=off)
            self.assertEqual(len(seen), 1)
        p = gravity.Provider(tempfile.gettempdir() + "/no-such-gravity-cache", net=off)
        p._start_download()
        self.assertIsNone(p.fetcher)                    # --offline: no download thread

    def test_session_honours_retry_after(self):
        f, clock, sleep, tr = fetcher()
        u = gravity.EGM2008_URL
        err = urllib.error.HTTPError(u, 503, "busy", {"Retry-After": "30"}, None)
        self.addCleanup(err.close)
        import revisit
        n0 = revisit.faults()
        with self.assertRaises(urllib.error.HTTPError):
            with f.session(u):
                raise err
        self.assertEqual(revisit.faults(), n0 + 1)     # (tq457: _classify's error, the session's only fault)
        with self.assertRaises(nf.HostUnavailable) as cm:
            with f.session(u):
                pass
        self.assertAlmostEqual(cm.exception.retry_after, 30.0)
        self.assertEqual(revisit.faults(), n0 + 2)     # (+1: the HostUnavailable's own)

    def test_session_503_faults_once(self):
        """gravity.py's download through session(): a 503 without Retry-After is one fault (tq457: session() keeps
        faulting per request; only get's opted-in requests changed)."""
        import revisit
        f, *_ = fetcher()
        u = gravity.EGM2008_URL
        err = urllib.error.HTTPError(u, 503, "busy", {}, None)
        self.addCleanup(err.close)
        n0 = revisit.faults()
        with revisit.scope() as b, self.assertRaises(urllib.error.HTTPError):
            with f.session(u):
                raise err
        self.assertEqual((revisit.faults() - n0, b.n), (1, 1))


class _Writer:
    def __init__(self):
        self.msgs = []

    def write(self, data):
        self.msgs.append(json.loads(data[4:].decode()))

    def is_closing(self):
        return False

    def get_extra_info(self, name):
        return ("127.0.0.1", 0)


class OfflineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def server(self, net, imagery=("usgs", "eox2016")):
        s = earthd.Server(self.tmp.name, os.path.join(self.tmp.name, "cache"), imagery=imagery, net=net)
        s.dem = test_server.FakeDem()
        return s

    def connection(self, s):
        import asyncio

        async def make():
            return earthd.Connection(s, None, _Writer())
        return asyncio.run(make())

    def test_offline_flag(self):
        f, clock, sleep, tr = fetcher(offline=True)
        self.assertTrue(f.offline)
        with self.assertRaises(nf.Offline):
            f.get(url())
        self.assertEqual(tr.calls, [])
        s = self.server(f)
        c = self.connection(s)
        c.status("Far field ready (12 tiles)")
        self.assertEqual(c.writer.msgs[-1]["text"], "Far field ready (12 tiles) | Offline - using cached data")
        self.assertEqual(c.last_status, "Far field ready (12 tiles)")
        # an uncached tile: palette material, recorded as degraded
        a = s.new_anchor(test_server.LAT, test_server.LON)
        s.anchors[a.id] = a
        info = s.make_tile(a, ff.Tile(3, 0, 0))
        self.assertIsNone(info.material)
        self.assertEqual(s.degraded, {(a.id, ff.Tile(3, 0, 0).key)})
        s.tile_pool.shutdown(wait=True)
        s.hm_pool.shutdown(wait=True)

    def test_all_chain_hosts_open_is_offline(self):
        f, clock, sleep, tr = fetcher()
        s = self.server(f)
        c = self.connection(s)
        c.status("Ready")
        self.assertEqual(c.writer.msgs[-1]["text"], "Ready")          # all well: the text as before
        f.host(EOX).breaker.trip(60.0)
        self.assertFalse(f.offline)
        c.refresh_status()                                              # the note changed: re-sent
        self.assertEqual(c.writer.msgs[-1]["text"],
                         f"Ready | Degraded: {EOX} unreachable ({nf.ROLES[EOX]})")     # (what it affects)
        for h in (USGS, MT, "s3.amazonaws.com"):
            f.host(h).breaker.trip(60.0)
        self.assertTrue(f.offline)
        c.refresh_status()
        self.assertEqual(c.writer.msgs[-1]["text"], "Ready | Offline - using cached data")
        n = len(c.writer.msgs)
        c.refresh_status()                                              # unchanged: nothing sent
        self.assertEqual(len(c.writer.msgs), n)
        clock.advance(61.0)
        tr.script[USGS] = [(200, {}, b"ok", 0)]
        f.get(url(USGS))                                                # a probe closes USGS
        self.assertFalse(f.offline)
        c.refresh_status()
        self.assertIn("Degraded", c.writer.msgs[-1]["text"])
        self.assertNotIn(USGS, c.writer.msgs[-1]["text"])
        s.tile_pool.shutdown(wait=True)
        s.hm_pool.shutdown(wait=True)

    def test_expired_marker_counts_while_the_host_is_down(self):
        f, clock, sleep, tr = fetcher()
        with tempfile.TemporaryDirectory() as d:
            m = os.path.join(d, "x.404")
            open(m, "wb").close()
            os.utime(m, (0, 0))
            t = os.path.join(d, "16", "1", "2.404")         # a tile's miss (missindex)
            missindex.record(t, t=1)
            self.assertFalse(f.miss_alive(m, url(USGS)))
            self.assertFalse(f.miss_alive(t, url(USGS)))
            f.host(USGS).breaker.trip(60.0)
            self.assertTrue(f.miss_alive(m, url(USGS)))
            self.assertTrue(f.miss_alive(t, url(USGS)))
            self.assertFalse(f.miss_alive(m + "-none", url(USGS)))
            self.assertFalse(f.miss_alive(os.path.join(d, "16", "1", "3.404"), url(USGS)))

    def test_cli_flag(self):
        got = []
        with mock.patch.object(sys, "argv", ["earthd.py", "--offline", "--nice", "0"]), \
                mock.patch.object(earthd.logging, "basicConfig"), \
                mock.patch.object(earthd, "main_async", lambda args, *rest: got.append(args)), \
                mock.patch.object(earthd.asyncio, "run", lambda coro: None):
            earthd.main()
            sys.argv[1:] = ["--nice", "0"]
            earthd.main()
        self.assertEqual([a.offline for a in got], [True, False])


if __name__ == "__main__":
    unittest.main()


class ProxyTransportTest(unittest.TestCase):
    """HttpsTransport honours HTTP_PROXY / HTTPS_PROXY / NO_PROXY (system proxy via getproxies())."""

    def _env(self, **kw):
        saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy",
                                                "https_proxy", "ALL_PROXY", "all_proxy",
                                                "NO_PROXY", "no_proxy")}
        for k in saved:
            os.environ.pop(k, None)
        os.environ.update(kw)
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in kw])
        self.addCleanup(lambda: [os.environ.__setitem__(k, v) for k, v in saved.items() if v is not None])

    def test_no_proxy_direct(self):
        self._env()
        with mock.patch("netfetch.urllib.request.getproxies", return_value={}):
            made = []

            class Conn:
                def __init__(self, netloc, timeout=None, **kw):
                    made.append(self)
                    self.sent = 0
                    self.netloc = netloc

                def request(self, method, path, headers=None):
                    self.sent += 1

                def getresponse(self):
                    class R:
                        status = 200
                        def getheaders(self): return [("Content-Type", "image/jpeg")]
                        def read(self): return b"ok"
                    return R()

                def close(self):
                    pass

            with mock.patch.object(nf.http.client, "HTTPSConnection", Conn):
                tr = nf.HttpsTransport()
                tr.request("https://example.com/path", {}, 20.0)
                self.assertEqual(len(made), 1)
                self.assertEqual(made[0].netloc, "example.com")

    def test_a_whole_file_for_a_range_is_not_read(self):
        # the CDN once answered a 9 KB range of a 2.4 GB archive with the whole file (HTTP 200): not read, the
        # connection dropped, a 200 with no body for the caller (its range check fails as before)
        self._env()
        self.assertTrue(nf._range_ignored({"Range": "bytes=100-9099"}, str(2366306078)))
        self.assertFalse(nf._range_ignored({"Range": "bytes=0-1023"}, "4096"))        # (a small file sent whole)
        self.assertFalse(nf._range_ignored({}, str(2366306078)))
        with mock.patch("netfetch.urllib.request.getproxies", return_value={}):
            closed, read = [], []

            class Conn:
                def __init__(self, netloc, timeout=None, **kw):
                    pass

                def request(self, method, path, headers=None):
                    pass

                def getresponse(self):
                    class R:
                        status = 200
                        def getheaders(self): return [("Content-Length", "2366306078")]
                        def read(self): read.append(1); return b"x"
                    return R()

                def close(self):
                    closed.append(1)

            with mock.patch.object(nf.http.client, "HTTPSConnection", Conn):
                st, hd, body = nf.HttpsTransport().request("https://example.com/a.pmtiles",
                                                           {"Range": "bytes=100-9099"}, 20.0)
            self.assertEqual((st, body, read), (200, b"", []))
            self.assertTrue(closed)

    def test_https_proxy_uses_connect_tunnel(self):
        self._env(HTTPS_PROXY="http://proxy:8080")
        with mock.patch("netfetch.urllib.request.getproxies", return_value={}):
            made = []

            class Conn:
                def __init__(self, host, port, timeout=None, context=None):
                    made.append(self)
                    self.host = host
                    self.port = port
                    self.tunnel_host = None
                    self.tunnel_port = None
                    self.sent = 0

                def set_tunnel(self, host, port, headers=None):
                    self.tunnel_host = host
                    self.tunnel_port = port
                    self.tunnel_headers = headers

                def request(self, method, path, headers=None):
                    self.sent += 1

                def getresponse(self):
                    class R:
                        status = 200
                        def getheaders(self): return [("Content-Type", "image/jpeg")]
                        def read(self): return b"ok"
                    return R()

                def close(self):
                    pass

            with mock.patch.object(nf.http.client, "HTTPConnection", Conn):
                with mock.patch.object(nf.http.client, "HTTPSConnection", Conn):
                    tr = nf.HttpsTransport()
                    tr.request("https://example.com/path", {}, 20.0)
                    self.assertEqual(len(made), 1)
                    self.assertEqual(made[0].host, "proxy")
                    self.assertEqual(made[0].port, 8080)
                    self.assertEqual(made[0].tunnel_host, "example.com")
                    self.assertEqual(made[0].tunnel_port, 443)

    def test_no_proxy_bypasses(self):
        self._env(HTTPS_PROXY="http://proxy:8080", NO_PROXY="example.com")
        with mock.patch("netfetch.urllib.request.getproxies", return_value={}):
            made = []

            class Conn:
                def __init__(self, netloc, timeout=None, **kw):
                    made.append(self)
                    self.netloc = netloc
                    self.sent = 0

                def request(self, method, path, headers=None):
                    self.sent += 1

                def getresponse(self):
                    class R:
                        status = 200
                        def getheaders(self): return [("Content-Type", "image/jpeg")]
                        def read(self): return b"ok"
                    return R()

                def close(self):
                    pass

            with mock.patch.object(nf.http.client, "HTTPSConnection", Conn):
                tr = nf.HttpsTransport()
                tr.request("https://example.com/path", {}, 20.0)
                self.assertEqual(len(made), 1)
                self.assertEqual(made[0].netloc, "example.com")

    def test_proxy_auth_header(self):
        self._env(HTTPS_PROXY="http://user:pass@proxy:8080")
        with mock.patch("netfetch.urllib.request.getproxies", return_value={}):
            made = []

            class Conn:
                def __init__(self, host, port, timeout=None, context=None):
                    made.append(self)
                    self.host = host
                    self.port = port
                    self.tunnel_headers = None
                    self.sent = 0

                def set_tunnel(self, host, port, headers=None):
                    self.tunnel_host = host
                    self.tunnel_port = port
                    self.tunnel_headers = headers

                def request(self, method, path, headers=None):
                    self.sent += 1

                def getresponse(self):
                    class R:
                        status = 200
                        def getheaders(self): return [("Content-Type", "image/jpeg")]
                        def read(self): return b"ok"
                    return R()

                def close(self):
                    pass

            with mock.patch.object(nf.http.client, "HTTPSConnection", Conn):
                tr = nf.HttpsTransport()
                tr.request("https://example.com/path", {}, 20.0)
                self.assertEqual(len(made), 1)
                self.assertIn("Proxy-Authorization", made[0].tunnel_headers)
                self.assertTrue(made[0].tunnel_headers["Proxy-Authorization"].startswith("Basic "))


class RolesTest(unittest.TestCase):
    def test_every_source_says_what_it_affects(self):
        # the status line names what a source that does not answer affects (the user, 2026-10-27); SOURCES.md too
        import imagery_regional
        missing = [h for h, p in nf.POLICIES.items() if not p.denied and nf.role_of(h) is None]
        self.assertEqual(missing, [])
        self.assertEqual(sorted(set(imagery_regional.REGIONAL) - set(imagery_regional.PLACE)), [])
        self.assertIn("Lower Saxony", nf.role_of("opendata.lgln.niedersachsen.de"))
        self.assertIsNone(nf.role_of("example.com"))

    def test_sources_md_names_every_source(self):
        doc = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "SOURCES.md"),
                   encoding="utf-8").read()
        missing = [h for h, p in nf.POLICIES.items() if not p.denied and h.split("#", 1)[0] not in doc]
        self.assertEqual(missing, [])
