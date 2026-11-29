"""Earth Radio's per-connection directory, cached terrain and shared synth plumbing.

Directory refreshes run in a dedicated worker pool. Only directory endpoints listed here may be asked. Station URLs
remain inside the native catalogue and travel only to the synth. See native/radio/README.md
for the weekly FCC pack and the switches used by the optional third-party directories.
"""
import asyncio
import datetime
import hashlib
import json
import logging
import math
import os
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

import cache
import cdn
import fast
import netfetch
import pagesdata

log = logging.getLogger("earthd.radio")
ef = fast.native(668, "Earth Radio")
DIRECTORY_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="radio-directory")
POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="radio")
TEST = os.environ.get("BNE_RADIO_TEST", "")
OFFICIAL = ("fcc", "wikidata", "icecast", "wb")
THIRD_PARTY = ("radiogarden", "tunein", "iheart", "streamtheworld")
BANDS = ("FM1", "FM2", "AM", "WB")
REFRESH_SECONDS = 60
COMMAND_WAIT_SECONDS = 3
DAY = 86400
MIB = 1 << 20
CAP = {"rb": 8*MIB, "fcc": 8*MIB, "wd": 4*MIB, "yp": 32*MIB, "nwr": 4*MIB,
       "radiogarden": 8*MIB, "tunein": 4*MIB, "iheart": 8*MIB, "streamtheworld": 16384}
HOST = {"wd": "query.wikidata.org", "yp": "dir.xiph.org", "nwr": "www.weather.gov",
        "radiogarden": "radio.garden", "tunein": "opml.radiotime.com", "iheart": "us.api.iheart.com",
        "streamtheworld": "playerservices.streamtheworld.com", "fcc": urlsplit(pagesdata.PAGES).hostname}
FCC_BASE = pagesdata.PAGES.rstrip("/") + "/radio-fcc"
WD_QUERY = """SELECT ?item ?itemLabel ?coord ?amount ?unit ?call ?stream WHERE {
 SERVICE wikibase:around { ?item wdt:P625 ?coord .
 bd:serviceParam wikibase:center "Point(%s %s)"^^geo:wktLiteral ; wikibase:radius "270". }
 ?item p:P2144/psv:P2144 ?v . ?v wikibase:quantityAmount ?amount .
 OPTIONAL { ?v wikibase:quantityUnit ?unit } OPTIONAL { ?item wdt:P2317 ?call }
 OPTIONAL { ?item wdt:P963 ?stream } SERVICE wikibase:label { bd:serviceParam wikibase:language "en,mul". }
} LIMIT 4000"""


def digest(body):
    return hashlib.sha256(body).hexdigest()


def snap(lat, lon, step):
    return round(lat / step) * step, (round(lon / step) * step + 180) % 360 - 180


def point(lat, lon):
    return (type(lat) in (int, float) and type(lon) in (int, float)
            and -90 <= lat <= 90 and -180 <= lon <= 180)


def number(value, default, lo, hi):
    if type(value) not in (float, int) or not lo <= value <= hi:
        if type(value) in (float, int):
            if value > hi:
                return hi
            if value < lo:
                return lo
        return default
    return value


def radio_hosts():
    """Discover IPv4 reverse names. Discard the entire DNS spelling unless it matches the policy."""
    names = set()
    for ip in sorted(set(socket.gethostbyname_ex("all.api.radio-browser.info")[2]))[:16]:
        try:
            host = socket.gethostbyaddr(ip)[0].lower().removesuffix(".")
        except OSError:
            continue
        if netfetch.RB_HOST.fullmatch(host):
            names.add(host)
    return sorted(names)


class Discovery:
    """At most one outstanding system DNS lookup, even if the system resolver hangs."""
    def __init__(self):
        self.lock = threading.Lock()
        self.names = ()
        self.bad_host = None
        self.until = 0
        self.pending = None

    def get(self, guard=None):
        with self.lock:
            if time.monotonic() < self.until:
                return self.names
            if self.pending is None:
                self.pending = threading.Event()
                threading.Thread(target=self._lookup, daemon=True, name="radio-dns").start()
            pending = self.pending
        if guard is None:
            pending.wait(3)
        else:
            end = time.monotonic() + 3
            while time.monotonic() < end and not pending.wait(min(0.05, guard())):
                pass
        return self.names

    def _lookup(self):
        try:
            names = tuple(radio_hosts())
        except OSError:
            names = ()
        with self.lock:
            self.names = tuple(sorted(names, key=lambda name: name == self.bad_host))
            self.until = time.monotonic() + (DAY if names else 60)
            self.pending.set()
            self.pending = None

    def failed(self, host):
        with self.lock:
            self.bad_host = host
            self.until = 0


DISCOVERY = Discovery()


@dataclass(frozen=True)
class Request:
    kind: str
    url: str
    cap: int = 0
    sha256: str = ""  # FCC shards use the manifest length as their cap.

    def __post_init__(self):
        parts = urlsplit(self.url)
        ok = netfetch.RB_HOST.fullmatch(parts.netloc) if self.kind == "rb" else parts.netloc == HOST[self.kind]
        if parts.scheme != "https" or not ok:
            raise ValueError("outside the radio directory policies")
        if not self.cap:
            object.__setattr__(self, "cap", CAP[self.kind])

    @property
    def key(self):
        # Mirrors serve the same directory with the same parameters.
        url = self.url.split(".api.radio-browser.info", 1)[1] if self.kind == "rb" else self.url
        return "v1_" + digest(url.encode()) + ("_" + self.sha256 if self.sha256 else "")


def plan(lat, lon, sources, country, rb_host):
    rb = snap(lat, lon, 1)
    wd = snap(lat, lon, 0.5)
    us = country == "US" or (24 <= lat <= 50 and -126 <= lon <= -66)
    if rb_host:
        params = dict(geo_lat=rb[0], geo_long=rb[1], geo_distance=310, limit=5000,
                      has_geo_info="true", hidebroken="true", order="votes", reverse="true")
        yield Request("rb", f"https://{rb_host}/json/stations/search?" + urlencode(params))
    if "fcc" in sources and us:
        yield Request("fcc", FCC_BASE + "/manifest.json", 128 << 10)
    if "wikidata" in sources:
        yield Request("wd", "https://query.wikidata.org/sparql?" + urlencode(
            {"format": "json", "query": WD_QUERY % (wd[1], wd[0])}))
    if "wb" in sources and us:
        yield Request("nwr", "https://www.weather.gov/source/nwr/JS/CCL.js")
    if "icecast" in sources:
        yield Request("yp", "https://dir.xiph.org/yp.xml")
    if "iheart" in sources and us:
        yield Request("iheart", "https://us.api.iheart.com/api/v2/content/liveStations?limit=5000&countryCode=US")
    if "radiogarden" in sources:
        yield Request("radiogarden", "https://radio.garden/api/ara/content/places")


def fcc_tiles(raw, lat, lon, night, far_centre=None):
    manifest = json.loads(raw)
    if not isinstance(manifest, dict) or manifest.get("format") != 2:
        raise ValueError("unknown FCC pack format")
    built = manifest.get("built")
    tiles = manifest.get("tiles")
    if not isinstance(built, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", built):
        raise ValueError("invalid FCC build")
    if not isinstance(tiles, list) or len(tiles) > 1296:
        raise ValueError("oversize FCC tile index")
    # Each tile covers 10 degrees. Its centre is within 790 km of any point in it.
    nearby = []
    seen = set()
    for entry in tiles:
        if not isinstance(entry, dict):
            raise ValueError("invalid FCC tile entry")
        tile, size, sha = entry.get("tile"), entry.get("bytes"), entry.get("sha256")
        if not isinstance(tile, str) or not re.fullmatch(r"(fm|am)_[0-9]{2}_[0-9]{2}", tile):
            raise ValueError("invalid FCC tile name")
        band, y, x = tile.split("_")
        if (tile in seen or int(y) >= 18 or int(x) >= 36 or type(size) is not int
                or not 0 < size <= (8 if band == "am" else 4)*MIB
                or not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha)):
            raise ValueError("invalid FCC shard metadata")
        seen.add(tile)
        far = band == "am" and night
        centre = far_centre if far and far_centre is not None else (lat, lon)
        d = ef.radio_distance(centre, (-85 + 10 * int(y), -175 + 10 * int(x)))
        if d <= 790 + (1400 + 300 if far else 230):
            nearby.append((d, tile, size, sha))
    for _, tile, size, sha in sorted(nearby)[:32]:
        yield Request("fcc", f"{FCC_BASE}/{built}/{tile}.txt", size, sha)


_GENERATION = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})_([0-9]{16})_([0-9a-f]{64})\.raw")


def newest_generation(folder, before=None, built=""):
    # The cache manages the same 60-day retention as for shards. Walk one
    # candidate at a time so neither file enumeration nor parsing fills memory.
    try:
        with os.scandir(folder) as files:
            return max((f.name for f in files if f.name.startswith(built) and (before is None or f.name < before)
                        and _GENERATION.fullmatch(f.name)), default=None)
    except OSError:
        return None


def fixture_rows(lat, lon):
    return json.dumps([{"stationuuid": f"00000000-0000-4000-8000-{i:012d}",
                        "name": f"Fixture {freq} FM", "geo_lat": lat, "geo_long": lon,
                        "url": "http://fixture.example/" + file}
                       for i, (freq, file) in enumerate(((97.1, "tone.mp3"), (97.3, "tone.aac")), 1)]).encode()


Cancelled = netfetch.RequestCancelled


class Directory:
    """One server's directory cache, DNS selection and aggregate click and WD budgets."""
    def __init__(self, server, discovery=DISCOVERY, fixture=None):
        self.server = server
        self.net = server.net
        self.root = Path(server.cache_dir) / "radio"
        self.disk = getattr(server, "cache", None) or cache.NONE
        self.discovery = discovery
        self.fixture = TEST == "fixture" if fixture is None else fixture
        self.lock = threading.Lock()
        self.clicks = {}
        self.wd_day = None
        self.wd_count = 0
        self.health = {}  # station key + URL digest -> expiry; no stream addresses on disk
        self.health_loaded = self.health_writing = False

    def load_health(self):
        with self.lock:
            if self.health_loaded:
                return
        raw = self.read(self.root / "health.json", 256 << 10, 1)
        try:
            entries = json.loads(raw) if raw else {}
            now = time.time()
            entries = {k: v for k, v in entries.items()
                       if len(k) <= 129 and type(v) in (float, int) and now < v <= now + DAY
                       } if isinstance(entries, dict) and len(entries) <= 1024 else {}
        except (ValueError, RecursionError):
            entries = {}
        with self.lock:
            if not self.health_loaded:
                self.health = dict(entries, **self.health)
                self.health_loaded = True

    def save_health(self):
        while True:
            with self.lock:
                entries = self.health.copy()
            self.save(self.root / "health.json", json.dumps(entries, sort_keys=True).encode())
            with self.lock:
                if entries == self.health:
                    self.health_writing = False
                    return

    def failed_url(self, key, url, reason, retry_after=None):
        if reason in ("http 403", "http 404", "http 410"):
            seconds = 6 * 3600
        elif reason in ("http 429", "http 503"):
            seconds = number(retry_after, 60, 60, DAY)
        else:
            return
        ident = key + "/" + digest(url.encode())
        now = time.time()
        with self.lock:
            if self.health.get(ident, 0) > now:
                return
            self.health = {k: v for k, v in self.health.items() if v > now}
            if len(self.health) >= 1024:
                del self.health[min(self.health, key=self.health.get)]
            self.health[ident] = now + seconds
            if not self.health_writing:
                self.health_writing = True
                POOL.submit(self.save_health)

    def available(self, key, urls):
        now = time.time()
        with self.lock:
            if not self.health:
                return urls
            return [u for u in urls if self.health.get(key + "/" + digest(u.encode()), 0) <= now]

    def read(self, path, cap, days):
        try:
            if time.time() - path.stat().st_mtime <= days * DAY:
                with path.open("rb") as f:
                    body = f.read(cap + 1)
                if len(body) <= cap:
                    self.disk.used(str(path), len(body))
                    return body
        except OSError:
            pass
        return None

    def save(self, path, body):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            pagesdata.write_atomic(path, body)
            self.disk.wrote(str(path), len(body))
        except OSError as e:
            log.debug("radio cache write: %r", e)

    def raw(self, req, guard, stale_only=False, validate=None):
        yp = req.kind == "yp"
        path = self.root / req.kind / (req.key + (".zst" if yp else ".raw"))
        cap = req.cap + (1 << 20 if yp else 0)

        def verified(body):
            return not req.sha256 or (len(body) == req.cap and digest(body) == req.sha256)

        def cached(days):
            old = self.read(path, cap, days)
            if yp and old is not None:
                size = int.from_bytes(old[:4], "big")
                if len(old) < 4 or size > req.cap:
                    return None
                try:
                    return ef.zstd_unpack(old[4:], size)
                except ValueError:
                    return None
            return old if old is not None and verified(old) else None

        stale = cache.RADIO_KEEP_DAYS[req.kind]
        fresh = cache.RADIO_FRESH_DAYS[req.kind]
        if req.kind == "fcc" and req.url.endswith(".txt"):
            fresh = stale  # dated shards are immutable, only the manifest changes weekly
        hit = cached(stale if stale_only else fresh)
        if hit is not None or stale_only:
            return hit
        guard()
        try:
            if req.kind == "wd":
                with self.lock:
                    day = int(time.time() // DAY)
                    if self.wd_day != day:
                        self.wd_count, self.wd_day = 0, day
                    if self.wd_count >= 100:
                        raise IOError("radio Wikidata daily allowance reached")
                    self.wd_count += 1
            with netfetch.stale_ok():
                if req.kind == "streamtheworld":
                    response = self.net.head(req.url)
                    location = response.headers.get("location")
                    if location and (len(location) > 2048 or "\n" in location or "\r" in location):
                        raise ValueError("invalid mount redirect")
                    line = f"Location: {location}\r\n" if location else ""
                    body = f"HTTP/1.1 {response.status} Mount\r\n{line}\r\n".encode()
                else:
                    body = self.net.get(req.url, kind="demand", max_bytes=req.cap,
                                         lane="radio" if req.kind == "wd" else None).body
            if len(body) > req.cap:
                raise ValueError("radio directory over its cap")
            guard()
            if not verified(body):
                raise ValueError("FCC shard integrity check failed")
            if validate is not None:
                validate(body)             # malformed input must never replace a good cached copy
            guard()
            self.save(path, len(body).to_bytes(4, "big") + ef.zstd_pack(body, 1) if yp else body)
            return body
        except (ValueError, RecursionError, OSError) as e:
            if req.kind == "rb":
                self.discovery.failed(urlsplit(req.url).hostname)
            log.debug("radio %s directory: %r", req.kind, e)
            return cached(stale) if stale > fresh else None

    def click(self, uuid, cancel):
        if self.fixture or getattr(self.net, "offline_flag", False) or cancel.is_set() or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", uuid):
            return
        hosts = self.discovery.get()
        if not hosts or not netfetch.RB_HOST.fullmatch(hosts[0]):
            return
        now = time.monotonic()
        with self.lock:
            self.clicks = {k: v for k, v in self.clicks.items() if now - v < 3600}
            if cancel.is_set() or uuid in self.clicks or len(self.clicks) >= 3000:
                return
            self.clicks[uuid] = now
        try:
            with netfetch.stale_ok():
                self.net.get(f"https://{hosts[0]}/json/url/{uuid}", kind="demand", max_bytes=16384)
        except OSError:
            self.discovery.failed(hosts[0])

    def icecast(self, body, sha):
        path = self.root / "yp" / ("v1_" + sha + ".bin")
        packed = self.read(path, 32*MIB, cache.RADIO_FRESH_DAYS["yp"])
        if packed and len(packed) >= 4:
            size = int.from_bytes(packed[:4], "big")
            if size <= 32*MIB:
                try:
                    return ef.radio_load_yp_index(ef.zstd_unpack(packed[4:], size))
                except ValueError:
                    pass
        parsed = ef.radio_parse_yp(body)
        index = parsed.yp_index()
        if len(index) <= 32*MIB:
            self.save(path, len(index).to_bytes(4, "big") + ef.zstd_pack(index, 1))
        return parsed

    def fcc_pack(self, req, centre, night, far_centre, guard, disk_only, budget, memo):
        """Return the newest complete selection at this listener's exact coordinates."""
        folder = self.root / "fcc"
        history = folder / (req.key + "_generations")
        # Legacy pointers stay readable until the normal cache retention expires.
        index = folder / (req.key + "_v2.raw")
        region = (snap(*centre, 1), night, snap(*(far_centre or centre), 1) if night else None)
        local = folder / (req.key + "_" + digest(json.dumps(region).encode()) + ".raw")
        keep = cache.RADIO_KEEP_DAYS["fcc"]

        def assemble(body, cached_only):
            if body is None:
                return None
            try:
                tiles = list(fcc_tiles(body, *centre, night, far_centre))
                size = len(body) + sum(tile.cap for tile in tiles)
                if size > budget:
                    raise ValueError("too much FCC data in one refresh")
                pack = []
                parsed = {}
                for tile in tiles:
                    guard()
                    shard = self.raw(tile, guard, cached_only)
                    if shard is None:
                        return None
                    key = ("fcc", tile.key, tile.sha256)
                    am = "/am_" in tile.url
                    rows = memo.get(key)
                    if rows is None:
                        rows = parsed[key] = ef.radio_parse_fcc(shard, am)
                    pack.append((key, am, rows))
                memo.update(parsed)
                return size, digest(body), pack
            except (ValueError, RecursionError):
                return None

        def remember(body):
            # Order by publisher build, then publication order for corrections
            # at the same dated URL. A digest tie-break keeps concurrent writes
            # distinct even if two processes choose the same sequence number.
            sha = digest(body)
            built = json.loads(body)["built"]
            latest = newest_generation(history, built=built)
            seq = 0
            if latest:
                _, revision, latest_sha = _GENERATION.fullmatch(latest).groups()
                if sha == latest_sha:
                    self.save(history / latest, body)
                    return
                seq = int(revision) + 1
            self.save(history / f"{built}_{seq:016d}_{sha}.raw", body)

        def generation_body(name, days):
            body = self.read(history / name, req.cap, days)
            if body is not None and digest(body) == _GENERATION.fullmatch(name)[3]:
                return body
            return None

        def cached_pack():
            name = newest_generation(history)
            while name:
                guard()
                pack = assemble(generation_body(name, keep), True)
                if pack is not None:
                    return pack
                name = newest_generation(history, before=name)
            for pointer in (index, local):
                pack = assemble(self.read(pointer, req.cap, keep), True)
                if pack is not None:
                    return pack
            return None

        if disk_only:
            return cached_pack(), False

        name = newest_generation(history)
        days = cache.RADIO_FRESH_DAYS["fcc"]
        body = generation_body(name, days) if name else self.read(index, req.cap, days)
        pack = assemble(body, False)
        if pack is None:
            guard()
            try:
                with netfetch.stale_ok():
                    fresh = self.net.get(req.url, kind="demand", max_bytes=req.cap).body
                guard()
                if len(fresh) <= req.cap and fresh != body:
                    pack = assemble(fresh, False)
                    if pack is not None:
                        guard()
                        remember(fresh)
            except OSError as e:
                log.debug("radio FCC manifest: %r", e)
        if pack is not None:
            return pack, False
        return cached_pack(), True

    def refresh(self, centre, sources, night, cancel, publish_cached, publish_sources=None, far_centre=None):
        with netfetch.request_window(time.monotonic() + REFRESH_SECONDS, cancel) as window:
            return self._refresh(centre, sources, night, window.remaining, publish_cached, publish_sources, far_centre)

    def _refresh(self, centre, sources, night, guard, publish_cached, publish_sources, far_centre):
        lat, lon = centre
        guard()
        country = "" if self.fixture else (self.server.country_at(lat, lon) or "")
        area = ("japan" if country == "JP" else "americas" if -170 <= lon <= -30
                and -57 <= lat <= 83 else "world")
        if self.fixture:
            rows = ef.radio_parse_rb(fixture_rows(lat, lon))
            return ef.radio_build_db([rows], lat, lon, area, [], False), cdn.SWITCH_TTL_S
        self.load_health()
        pn = self.server.place_names()
        towns = [(n, a, b, int(number(pop, 0, 0, 200_000_000))) for n, a, b, _, pop in
                 pn.labels(lat, lon, 230000, fetch=False)] if pn is not None else []
        if set(sources).intersection(THIRD_PARTY):
            guard()
            switch = cdn.switch(self.net, str(self.root.parent)).get("radio", {})
            switch = switch if isinstance(switch, dict) else {}
            sources = tuple(s for s in sources if s not in THIRD_PARTY or switch.get(s, True) is True)
        guard()
        if publish_sources is not None:
            publish_sources(sources)
        # DNS is skipped in offline mode. A placeholder matching the strict policy addresses only the disk cache.
        offline = getattr(self.net, "offline_flag", False)

        memo = {}   # identical raw inputs in the stale and revalidation passes share their parsed rows

        def collect(stale_only):
            hosts = () if offline or stale_only else self.discovery.get(guard)
            host = hosts[0] if hosts else "all.api.radio-browser.info"
            requests = plan(lat, lon, sources, country, host)
            rows, inputs = [], []
            raw_size = 0
            missing = False

            def load(req, parser, *args):
                nonlocal raw_size, missing
                guard()
                def parse(body):
                    if raw_size + len(body) > 80*MIB:
                        raise ValueError("too much directory data in one refresh")
                    sha = digest(body)
                    key = (req.kind, req.key, sha)
                    if key not in memo:
                        memo[key] = self.icecast(body, sha) if req.kind == "yp" else parser(body, *args)
                    return key, memo[key]

                try:
                    body = self.raw(req, guard, stale_only or (req.kind == "rb" and not hosts), validate=parse)
                    if body is None:
                        missing = True
                        return None
                    key, parsed = parse(body)
                except (ValueError, RecursionError):
                    missing = True
                    return None
                raw_size += len(body)
                inputs.append(key)
                return parsed

            calls = []
            for req in requests:
                if req.kind == "fcc":
                    pack, retry = self.fcc_pack(req, centre, night, far_centre, guard, stale_only,
                                                80*MIB - raw_size, memo)
                    missing = missing or retry or pack is None
                    if pack is None:
                        continue
                    size, manifest_sha, shards = pack
                    raw_size += size
                    inputs.append(("fcc", req.key, manifest_sha))
                    for key, am, result in shards:
                        inputs.append(key)
                        rows.append(result)
                        calls.extend((c, am, town) for c, town in result.nearby(lat, lon))
                elif req.kind == "rb":
                    parsed = load(req, ef.radio_parse_rb)
                    if parsed is None and len(hosts) > 1:
                        alternate = Request("rb", req.url.replace(host, hosts[1], 1))
                        parsed = load(alternate, ef.radio_parse_rb)
                    if parsed is not None:
                        rows.append(parsed)
                    if (parsed is None or not parsed.has_local_rb(lat, lon)) and re.fullmatch("[A-Z]{2}", country):
                        # Older mirrors may ignore the geographic search parameters. Use their country API,
                        # then let the native builder retain local rows and match unlocated streams.
                        alternate = Request("rb", f"https://{host}/json/stations/bycountrycodeexact/{country}"
                                            "?limit=5000&hidebroken=true&order=votes&reverse=true")
                        parsed = load(alternate, ef.radio_parse_rb)
                        if parsed is not None:
                            rows.append(parsed)
                elif req.kind == "radiogarden":
                    places = load(req, ef.radio_parse_places)
                    if places is not None:
                        rows.append(places)
                        for ident, _ in places.nearby(lat, lon)[:4]:
                            channels = load(Request("radiogarden", "https://radio.garden/api/ara/content/page/"
                                                    + quote(ident, safe="") + "/channels", 4*MIB),
                                            ef.radio_parse_channels, ident)
                            if channels is not None:
                                rows.append(channels)
                else:
                    parsed = load(req, getattr(ef, "radio_parse_" + req.kind))
                    if parsed is not None:
                        rows.append(parsed)
            if "tunein" in sources:
                names = [r[0] for r in towns[:2]] or [c[2] for c in calls[:2]] or [country]
                for n in dict.fromkeys(filter(None, names)):
                    parsed = load(Request("tunein", "https://opml.radiotime.com/Search.ashx?" +
                                          urlencode({"query": n, "types": "station"})), ef.radio_parse_tunein)
                    if parsed is not None:
                        rows.append(parsed)
            if "streamtheworld" in sources:
                for call, am, _ in list(dict.fromkeys(calls))[:4]:
                    base = call.upper().split("-")[0]
                    if not re.fullmatch(r"[A-Z0-9]{2,8}", base):
                        continue
                    mount = base + ("AM" if am else "FM")
                    parsed = load(Request("streamtheworld", "https://playerservices.streamtheworld.com/"
                                          "api/livestream-redirect/" + mount), ef.radio_parse_mount, mount, base, am)
                    if parsed is not None:
                        rows.append(parsed)
            if stale_only and (missing or not rows):
                return None
            guard()
            identity = (ef.RADIO_DB_FORMAT, ef.RADIO_REGION_VERSION, centre, area, sources,
                        night, towns, sorted(inputs))
            path = self.root / "db" / (digest(json.dumps(identity, separators=(",", ":")).encode()) + ".json")
            binary = self.read(path, 16*MIB, cache.RADIO_FRESH_DAYS["db"])
            if binary is not None:
                try:
                    return ef.radio_load_db(binary, area), missing
                except ValueError:
                    pass
            db = ef.radio_build_db(rows, lat, lon, area, towns, night)
            if rows:
                self.save(path, db.dump())
            if missing and not rows and not stale_only:
                raise IOError("no station directory available")
            return db, missing

        cached = collect(True)
        if cached is not None:
            publish_cached(cached[0])
        db, missing = collect(False)
        guard()
        return db, (300 if missing else cdn.SWITCH_TTL_S)


def game_utc(tod, wall):
    if isinstance(tod, dict):
        try:
            date = datetime.date(tod["y"], tod["mo"], tod["d"])
            t, offset = tod["t"], tod["u"]
            if 0 <= t <= 1 and -14 <= offset <= 14:
                days = (date - datetime.date(1970, 1, 1)).days
                return (days + (t + 0.5) % 1) * DAY - offset * 3600
        except (TypeError, KeyError, ValueError, OverflowError):
            pass
    return wall


def horizon(dem, centre, zoom):
    lat, lon, distances = ef.radio_horizon_points(*centre)
    heights = dem.sample(lat, lon, zoom, cached_only=True).ravel()
    return ef.radio_horizon(heights[1:], distances, float(heights[0]) + 1.5)


def idle_state():
    return dict(band="FM1", freq=97.1, present=False, q=0.0, stereo=0.0, scan=False, audio="none")


class RadioService:
    """Owned by the event loop. Generation flags invalidate worker answers before any DB or horizon swap."""
    def __init__(self, conn, directory, clock=time.monotonic):
        self.conn, self.directory = conn, directory
        self.synth = conn.s.liveaudio
        self.clock = clock
        self.on = False
        self.timer = self.worker = self.terrain = self.click_job = None
        self.cancel = threading.Event()
        self.click_cancel = threading.Event()
        self.seq = -1
        self.state = idle_state()
        self.pose = None
        self.pose_at = self.tuned_pose_at = -math.inf
        self.tuner = None
        self.centre = None
        self.far_centre = None
        self.epoch = 0

    def setup(self, msg):
        if msg.get("on") is not True:
            self.stop()
            return
        options = msg.get("sources")
        options = options if isinstance(options, dict) else {}
        sources = tuple(s for s in (*OFFICIAL, *THIRD_PARTY) if options.get(s, s in OFFICIAL) is True)
        self.realism = "clean" if msg.get("realism") == "clean" else "real"
        if self.on:
            if self.sources != sources:
                self._invalidate()
                self._sources_allowed(self.epoch, sources)
            self.sources = sources
            return
        self.sources = sources
        self.effective = frozenset(sources)
        self.on = True
        self.tuner = ef.RadioTuner()
        self.restore = (msg.get("band"), msg.get("freq"))
        self._restore()
        self.seq = -1
        self.ctl_at = -math.inf
        self.ctl = {}
        self.commands = []
        self.cmd_id = -1
        self.last_state = self.last_synth = None
        self.sent_at = self.synth_at = self.horizon_at = -math.inf
        self.horizon_centre = self.profile = self.clicked = None
        self.synth_error = self.db_error = None
        self.reported_failures = set()
        self.last_tick = self.clock()
        self._invalidate()
        self._tick()

    def _restore(self):
        if self.restore:
            band, freq = self.restore
            if band in BANDS:
                self.tuner.set_band(band)
                if type(freq) in (int, float) and 0 < freq <= 1710:
                    self.tuner.command("tune", freq)

    def _invalidate(self):
        self.cancel.set()
        self.click_cancel.set()
        self.clicked = None
        self.cancel = threading.Event()
        self.epoch += 1
        self.centre = None
        self.ready = False
        self.refresh_at = 0

    def _clear_catalogue(self):
        self.restore = (self.state["band"], self.state["freq"])
        self.tuner.set_db(ef.radio_build_db([], 0, 0, "world", [], False))
        self.tuner.stream_status([])
        self._restore()
        self.click_cancel.set()
        self.clicked = None
        self.synth.radio_line(self.conn, {"on": False})
        self.last_synth = None
        self.ready = False

    def _sources_allowed(self, epoch, sources):
        if not self.on or epoch != self.epoch:
            return
        if self.effective.difference(sources):
            # Stop revoked stations even when fetching the replacement catalogue fails.
            self._clear_catalogue()
        self.effective = frozenset(sources)

    def stop(self):
        if not self.on:
            return
        self.on = False
        self._invalidate()
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        self.synth.radio_stop(self.conn)
        self.tuner = self.profile = self.pose = None
        self.state = dict(idle_state(), band=self.state["band"], freq=self.state["freq"])
        if not self.conn.closing:
            self.conn.send(dict(self.state, type="radio_state", seq=max(0, self.seq), on=False, status="off"))

    def fix(self, msg):
        if self.on and point(msg.get("lat"), msg.get("lon")):
            if self.pose and ef.radio_distance(self.pose[:2], (msg["lat"], msg["lon"])) > 2:
                self._invalidate()
                self.profile = self.horizon_centre = self.far_centre = None
                self._clear_catalogue()
            self.pose = (msg["lat"], msg["lon"], number(msg.get("speed"), 0, 0, 1000))
            self.pose_at = self.clock()

    def control(self, msg):
        seq = msg.get("seq")
        if not self.on or type(seq) is not int or not self.seq < seq < 2**53:
            return
        self.seq = seq
        ctl = {k: msg.get(k) is True for k in ("inVeh", "power", "quiet", "tunnel")}
        ctl["ign"] = msg.get("ign") if msg.get("ign") in ("off", "acc", "on", "crank") else "off"
        ctl["music"] = number(msg.get("music"), 1, 0, 1)
        ctl["vol"] = number(msg.get("vol"), 1, 0, 2)
        ctl["ducks"] = []
        ducks = msg.get("ducks")
        if isinstance(ducks, list):
            for d in ducks[:8]:
                if isinstance(d, dict) and all(type(d.get(k)) in (int, float) and -1e12 < d[k] < 1e12
                                               for k in ("flash", "t0", "depth")):
                    ctl["ducks"].append({k: d[k] for k in ("flash", "t0", "depth")})
        self.game_time = game_utc(msg.get("tod"), time.time())
        self.ctl_at = self.clock()
        self.ctl = ctl

    def command(self, msg):
        ident, cmd = msg.get("id"), msg.get("cmd")
        if (not self.on or type(ident) is not int or not self.cmd_id < ident < 2**53 or
                cmd not in ("seek", "scan", "tune", "step", "band", "autostore") or len(self.commands) >= 16):
            return
        self.cmd_id = ident
        self.commands.append((ident, cmd, number(msg.get("arg"), 1, -10000, 10000),
                              self.clock() + COMMAND_WAIT_SECONDS))

    def list(self, msg):
        ident, band = msg.get("id"), msg.get("band")
        if self.on and type(ident) is int and 0 <= ident < 2**53 and band in BANDS:
            self.conn.send({"type": "radio_list_result", "id": ident, "band": band,
                            "items": json.loads(self.tuner.list(band))})

    def synth_status(self, report, reason=None):
        if not self.on:
            return
        self.synth_error = reason
        slots = report.get("slots") if isinstance(report, dict) else None
        titles = report.get("rt") if isinstance(report, dict) else None
        rows = []
        failures = set()
        sent = self.last_synth.get("voices", ()) if self.last_synth else ()
        for slot in slots[:3] if isinstance(slots, list) else ():
            if not isinstance(slot, dict):
                continue
            key, st = slot.get("key"), slot.get("st")
            if isinstance(key, str) and len(key) <= 64 and isinstance(st, str):
                rt = titles.get(key) if isinstance(titles, dict) else None
                rows.append((key, st[:16], rt[:512] if isinstance(rt, str) else ""))
                reason = slot.get("reason")
                if st == "failed" and isinstance(reason, str):
                    failure = (key, slot.get("slot"), reason[:32])
                    if type(failure[1]) is not int:
                        continue
                    failures.add(failure)
                    if failure not in self.reported_failures:
                        voice = next((v for v in sent if v["slot"] == failure[1] and v["key"] == key), None)
                        # S6 rotates alternate URLs internally. A single URL is unambiguous across retries.
                        if voice is not None and len(voice["urls"]) == 1 and not self.directory.fixture:
                            self.directory.failed_url(key, voice["urls"][0], reason, slot.get("retryAfter"))
        self.reported_failures = failures
        self.tuner.stream_status(rows)

    def _swap(self, epoch, db):
        if self.on and epoch == self.epoch:
            self.tuner.set_db(db)
            self._restore()
            self.restore = None
            if not self.ready:
                self.ready_since = self.clock()
            self.ready = True
            self.db_error = None

    def _database(self, ll, utc, now):
        night = ef.radio_night(*ll, int(utc))
        if self.centre is None or night != self.night or ef.radio_distance(self.centre, ll) > 25:
            self._invalidate()
            self.centre, self.night = ll, night
            if not night:
                self.far_centre = None
            elif self.far_centre is None or ef.radio_distance(self.far_centre, ll) > 300:
                self.far_centre = ll
            self.db_error = None
        if self.worker is not None or now < self.refresh_at:
            return
        epoch = self.epoch
        loop = self.conn.loop

        def cached(db):
            loop.call_soon_threadsafe(self._swap_if_current, epoch, db)

        def sources_allowed(sources):
            loop.call_soon_threadsafe(self._sources_allowed, epoch, sources)

        def done(future):
            self.worker = None
            try:
                db, delay = future.result()
                if epoch == self.epoch:
                    self.refresh_at = self.clock() + delay
                self._swap_if_current(epoch, db)
            except (Exception, asyncio.CancelledError) as e:
                if epoch == self.epoch:
                    self.db_error = "station directory unavailable"
                    self.refresh_at = self.clock() + 30
                    if isinstance(e, (OSError, ValueError, Cancelled, asyncio.CancelledError)):
                        log.debug("radio refresh: %r", e)
                    else:
                        log.exception("radio refresh failed")

        self.refresh_at = math.inf
        self.worker = loop.run_in_executor(DIRECTORY_POOL, self.directory.refresh, self.centre, self.sources, night,
                                           self.cancel, cached, sources_allowed, self.far_centre)
        self.worker.add_done_callback(done)

    def _swap_if_current(self, epoch, db):
        # A pose can arrive between the last tick and this pool callback.
        if (self.on and self.epoch == epoch and self.pose is not None and self.centre is not None
                and ef.radio_distance(self.centre, self.pose[:2]) <= 25):
            self._swap(epoch, db)

    def _horizon(self, ll, now):
        anchor = getattr(self.conn.s, "anchors", {}).get(getattr(self.conn, "active", None))
        zoom = min(12, getattr(anchor, "hm_zoom", 12))
        if self.terrain is not None or (self.horizon_centre and now - self.horizon_at < 10
                                       and zoom == self.horizon_zoom and ef.radio_distance(ll, self.horizon_centre) < 0.15):
            return
        self.horizon_centre, self.horizon_at, self.horizon_zoom = ll, now, zoom
        epoch = self.epoch

        def done(future):
            self.terrain = None
            try:
                profile = future.result()
            except (ValueError, OSError) as e:
                log.debug("radio horizon: %r", e)
                return
            if self.on and epoch == self.epoch and self.pose and ef.radio_distance(ll, self.pose[:2]) < 0.15:
                self.profile = profile

        self.terrain = self.conn.loop.run_in_executor(POOL, horizon, self.conn.s.dem, ll, zoom)
        self.terrain.add_done_callback(done)

    def _tick(self):
        if not self.on or self.conn.closing:
            self.stop()
            return
        try:
            self.tick()
        except (OSError, ValueError, RuntimeError) as e:
            log.warning("radio tick: %r", e)
            self.stop()
            return
        self.timer = self.conn.loop.call_later(0.25, self._tick)

    def tick(self):
        now = self.clock()
        ctl = self.ctl
        live_ctl = now - self.ctl_at < 2
        utc = self.game_time + (now - self.ctl_at) if live_ctl else time.time()
        pose = self.pose if self.pose_at > self.tuned_pose_at and now - self.pose_at < 3 else None
        self.tuned_pose_at = self.pose_at
        if self.pose and now - self.pose_at < 3:
            self._database(self.pose[:2], utc, now)
            self._horizon(self.pose[:2], now)
        reply = {}
        dt = now - self.last_tick
        for i, (ident, cmd, arg, deadline) in enumerate(self.commands):
            station_command = cmd in ("seek", "scan", "autostore")
            if station_command and (not self.ready or self.ready_since > deadline):
                if not self.ready and self.db_error is None and now < deadline:
                    continue  # later manual controls can run on the empty dial
                reply["msg"] = "unavailable"
            else:
                if station_command and pose is not None:
                    self.tuner.update(pose, dt, int(utc * 1000), ctl.get("tunnel", False),
                                      self.profile, self.realism == "clean")
                    pose, dt, self.profile = None, 0, None
                self.restore = None
                reply = json.loads(self.tuner.command(cmd, arg))
            reply["cmdId"] = ident
            del self.commands[i]
            break
        state, line, uuid = self.tuner.update(pose, dt, int(utc * 1000), ctl.get("tunnel", False),
                                              self.profile, self.realism == "clean")
        self.profile = None
        self.last_tick = now
        powered = live_ctl and ctl["power"] and ctl["inVeh"] and ctl["ign"] in ("on", "acc")
        capable = self.synth.radio_start(self.conn, powered)
        self.state = json.loads(state)
        snapshot = json.loads(line)
        voices = []
        for voice in snapshot["voices"] if powered else ():
            voice["urls"] = self.directory.available(voice["key"], voice["urls"])
            if voice["urls"]:
                voices.append(voice)
            elif voice["key"] == self.state.get("key"):
                self.state["audio"] = "failed"
        reason = self.synth_error or self.db_error
        status = ("failed" if reason else "starting" if not capable else "ready" if self.ready else "loading")
        display = dict(self.state, **reply, status=status, on=True)
        if reason:
            display["reason"] = reason
        if display != self.last_state or now - self.sent_at >= 1:
            self.conn.send(dict(display, type="radio_state", seq=max(0, self.seq)))
            self.last_state, self.sent_at = display, now
        if not capable or not live_ctl:
            self.click_cancel.set()
            self.last_synth = None
            self.clicked = None
            return
        snapshot.update(on=powered, quiet=ctl["quiet"], music=ctl["music"], voices=voices,
                        vol=ctl["vol"], ducks=ctl["ducks"], tone={"bass": 0, "treble": 0})
        if snapshot != self.last_synth or now - self.synth_at >= 1:
            self.synth.radio_line(self.conn, snapshot)
            self.last_synth, self.synth_at = snapshot, now
        playing = uuid if powered and self.state["audio"] == "playing" else None
        if playing != self.clicked:
            self.click_cancel.set()
            self.clicked = None
            if playing and (self.click_job is None or self.click_job.done()):
                self.click_cancel = threading.Event()
                self.click_job = self.conn.loop.run_in_executor(POOL, self.directory.click, playing, self.click_cancel)
                self.clicked = playing
