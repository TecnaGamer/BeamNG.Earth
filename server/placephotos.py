"""Place photos for the modding API (api.placePhotos, 1.16): a photo of each place an add-on shows, as a JPEG file in
the game's temp folder, with who took it and under what licence.

The game's UI may not fetch anything (its browser's policy allows only connections to the computer itself, and
cancels even those: maptiles.py), so the server looks the photo up, downloads it, shrinks it and writes it where the
UI can show it by path (/temp/beamngEarth/photos/<key>.jpg), as it does the world map's tiles. Two sources, both
CC BY-SA, both credited in the answer:

  * Wikimedia Commons: a file within COMMONS_M of the place whose title names it (half the name's words, one of
    them more than a kind of place: "church" alone never matches). Only the position is sent: the titles that come
    back are compared with the name here (rank_commons). Most landmarks, churches, parks, museums.
  * Mapillary street-level photos, with the player's own client token (read only; an add-on passes it, it goes in
    the request's Authorization header and is never written anywhere): the photo taken from the road MLY_NEAR_M -
    MLY_FAR_M from the storefront, best MLY_BEST_AIM_DEG off the camera's heading (straight ahead the shop is far
    down the street and small) at MLY_BEST_M, the newer the better; no panoramas. Phones' positions are often
    5-10 m off, so it is the right block more often than the exact door: fx (where across the picture the place
    should be) lets the add-on lean its crop that way.

Off until the player allows it (settings addonPhotos). The mod asks the setting first, and so does this side: the
player's saved settings file is read when a request arrives and again before every request to the internet
(allowed(), GatedNet), so neither a message sent past the mod nor a queued lookup reaches a photo service while it is
off. No file, an unreadable one or anything but a saved yes is off. While off nothing is asked, written or shown.

The token is the player's: only in the Authorization header to graph.mapillary.com, never in a log line, a file, a
reply or a URL, and the mod does not send it while the game connection is being recorded (earthd's apiCaps). Log
lines name a host and the kind of error only: a URL holds the place's position.

Every request goes through a netfetch.Fetcher of this module's own (PhotoNet: per-host limits, breakers, no
redirects followed), whose failures mark no world build incomplete (netfetch.stale_ok). An answer, a photo or none,
is kept on disk (<root>/photos/<key>.json, naming its <key>.<digest>.jpg) for KEEP_S / NONE_S, at most KEEP_FILES
photos and KEEP_NONE notes.
"""
import hashlib
import io
import json
import logging
import math
import os
import re
import time
import unicodedata
import urllib.parse
import uuid

import dmath
import experimental
import netfetch

log = logging.getLogger("earthd.placephotos")

PHOTOS_MAX = 8              # places per request
ID_MAX = 64
NAME_MAX = 200
COMMONS_M = 120
MLY_BOX_M = 55              # Mapillary's search box half-size round the place
MLY_NEAR_M, MLY_FAR_M = 6.0, 48.0
MLY_BEST_M = 18.0
MLY_AIM_DEG = 38.0          # the place within this of the camera's heading (a phone's or dashcam's 60-70 degree lens)
MLY_BEST_AIM_DEG = 22.0
LENS_DEG = 70.0
ZOOM = 1.3                  # how much an add-on may enlarge a Mapillary photo round fx (no more: positions are rough)
MAX_W, MAX_H = 640, 420     # the file's size (the card shows it ~340 px wide)
JPEG_QUALITY = 82
KEEP_S = 30 * 86400         # a photo is looked up again after this
NONE_S = 7 * 86400          # "no photo" is asked again after this (or at once when a token came since)
KEEP_FILES = 800            # .jpg files kept (the longest unused go first)
KEEP_NONE = 2000            # "no photo" notes kept
RECENT_S = 600.0            # a file this young or this lately shown is never pruned (a reply may just have named it)
PRUNE_EVERY = 25            # batches between two prunes
CANDIDATES = 2              # Commons files tried when a download fails
CACHE_V = "v1"              # a change to what is picked or written: a new one (the old files are pruned)
DEADLINE_S = 45.0           # no request to a photo service starts later than this after the batch came (the mod gives
                            # up at 60 s)
JOBS_MAX = 6                # batches waiting or running, all connections; a further one is refused at once
JOBS_PER_CONNECTION = 4
PHOTOS_OFF = "photos are off: BeamNG.Earth settings > Interface > Photos of places for add-ons"
BUSY = "busy: too many photo requests at once"
IMG_MAX_BYTES = 4_000_000   # a picture's download: no more is read (netfetch TooLarge)
IMG_MAX_PIXELS = 25_000_000 # a picture's size by its header, before it is decoded (PIL's own limit is process-wide)
JSON_MAX_BYTES = 2_000_000  # a Commons / Mapillary answer
VFS_DIR = "/temp/beamngEarth/photos/"
TOKEN_RE = re.compile(r"^MLY\|[0-9]+\|[0-9a-fA-F]+$")
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
MLY_API = "https://graph.mapillary.com/images"
IMG_HOSTS = re.compile(r"(?:upload|thumb)\.wikimedia\.org|(?:[a-z0-9-]+\.)+(?:fbcdn\.net|mapillary\.com)")
IMG_FORMATS = ("JPEG", "PNG", "WEBP")
FILE_RE = re.compile(r"[0-9a-f]{20}\.[0-9a-f]{8}\.jpg")

_API = dict(rate=2.0, burst=4.0, max_conc=1, daily_budget=2000, daily_hard=3000, max_wait=3.0, timeout=8.0,
            max_attempts=1, optional=True)
_IMG = dict(_API, timeout=10.0)
POLICIES = {"commons.wikimedia.org": netfetch.HostPolicy(**_API), "upload.wikimedia.org": netfetch.HostPolicy(**_IMG),
            "thumb.wikimedia.org": netfetch.HostPolicy(**_IMG), "graph.mapillary.com": netfetch.HostPolicy(**_API),
            "fbcdn.net": netfetch.HostPolicy(**_IMG), "mapillary.com": netfetch.HostPolicy(**_IMG)}
DENIED = netfetch.HostPolicy(denied=True)       # (every other host)

R = 6371008.8


def request(msg):
    """The message {"places": [{"id", "lat", "lon", "name"}], "mapillaryToken"} -> ([(id, lat, lon, name)], token),
    None or (None, why). Pure."""
    places = msg.get("places") if isinstance(msg, dict) else None
    if not isinstance(places, list) or not places:
        return None, "no places"
    if len(places) > PHOTOS_MAX:
        return None, f"at most {PHOTOS_MAX} places"
    out = []
    for i, p in enumerate(places, 1):
        if not isinstance(p, dict):
            return None, f"place {i} needs id, lat and lon"
        pid, lat, lon = p.get("id"), p.get("lat"), p.get("lon")
        if not isinstance(pid, str) or not pid or len(pid) > ID_MAX:
            return None, f"place {i} needs id, lat and lon"
        if isinstance(lat, bool) or isinstance(lon, bool) or not isinstance(lat, (int, float)) \
                or not isinstance(lon, (int, float)) or not (-90 <= lat <= 90 and -180 <= lon <= 180) \
                or math.isnan(lat) or math.isnan(lon):
            return None, f"place {i} needs id, lat and lon"
        name = p.get("name") if isinstance(p.get("name"), str) else ""
        out.append((pid, float(lat), float(lon), name[:NAME_MAX]))
    tok = msg.get("mapillaryToken")
    tok = tok.strip() if isinstance(tok, str) and len(tok) < 120 and TOKEN_RE.match(tok.strip()) else None
    return out, tok


# --- geometry (pure) --------------------------------------------------------------------------------------------
def enu(lat0, lon0, lat, lon):
    """Metres east, north of (lat0, lon0) (equirectangular: exact enough within a street)."""
    return (math.radians(lon - lon0) * R * dmath.cos(math.radians(lat0)), math.radians(lat - lat0) * R)


def bearing(lat0, lon0, lat, lon):
    e, n = enu(lat0, lon0, lat, lon)
    return (math.degrees(dmath.atan2(e, n)) + 360.0) % 360.0


def bbox(lat, lon, m):
    dlat = math.degrees(m / R)
    dlon = dlat / dmath.cos(math.radians(lat))
    return ",".join(f"{v:.6f}" for v in (lon - dlon, lat - dlat, lon + dlon, lat + dlat))


def across(aim_deg):
    """Where across a picture (0 left, 1 right) something aim_deg right of the camera's heading is."""
    f = 0.5 + dmath.tan(math.radians(max(-89.0, min(89.0, aim_deg)))) / (2 * dmath.tan(math.radians(LENS_DEG / 2)))
    return max(0.0, min(1.0, f))


def pick_mapillary(rows, lat, lon, now_ms):
    """The Graph API /images row that shows the place at (lat, lon) best, as (row, aim degrees), or None. Pure."""
    best, best_s = None, math.inf
    for im in rows or []:
        if not isinstance(im, dict) or im.get("is_pano") or not isinstance(im.get("thumb_1024_url"), str):
            continue
        g = im.get("computed_geometry") or im.get("geometry") or {}
        c = g.get("coordinates") if isinstance(g, dict) else None
        if not (isinstance(c, list) and len(c) >= 2 and all(isinstance(v, (int, float)) for v in c[:2])):
            continue
        clon, clat = c[0], c[1]
        e, n = enu(clat, clon, lat, lon)
        dist = math.hypot(e, n)
        if dist < MLY_NEAR_M or dist > MLY_FAR_M:
            continue
        heading = im.get("computed_compass_angle")
        if not isinstance(heading, (int, float)):
            heading = im.get("compass_angle")
        if not isinstance(heading, (int, float)):
            continue
        aim = (bearing(clat, clon, lat, lon) - heading + 540.0) % 360.0 - 180.0
        if abs(aim) > MLY_AIM_DEG:
            continue
        cap = im.get("captured_at")
        years = max(0.0, (now_ms - cap) / 3.156e10) if isinstance(cap, (int, float)) else 8.0
        s = abs(abs(aim) - MLY_BEST_AIM_DEG) / MLY_BEST_AIM_DEG + abs(dist - MLY_BEST_M) / 20.0 + min(years, 12.0) * 0.06
        if s < best_s:
            best, best_s = (im, aim), s
    return best


STOP = {"the", "and", "des", "les", "del", "von", "und", "jpg", "jpeg", "png", "file", "tif", "tiff", "webp", "img",
        "dsc", "photo", "view", "from"}
KIND = {"church", "chapel", "cathedral", "park", "school", "museum", "library", "hall", "centre", "center", "station",
        "hotel", "restaurant", "cafe", "bar", "house", "building", "street", "avenue", "united", "catholic", "anglican",
        "baptist", "presbyterian", "saint", "city", "store", "shop"}


def words(s):
    """The words of a name or a title worth matching: folded case, no accents, 3+ letters, no numbers; any script. Pure."""
    s = unicodedata.normalize("NFKD", str(s or "").casefold())
    s = unicodedata.normalize("NFC", "".join(ch for ch in s if not unicodedata.combining(ch)))
    return [w for w in re.findall(r"[^\W_]+", s) if len(w) >= 3 and w not in STOP and not w.isdigit()]


def _squeezed(s):
    """The letters and digits of s in one run, folded as words() folds them. Pure."""
    s = unicodedata.normalize("NFKD", str(s or "").casefold())
    return unicodedata.normalize("NFC", "".join(ch for ch in s if ch.isalnum()))


def _unspaced(s):
    """Whether s is written without spaces between its words, or in words shorter than words() takes (Han, kana, Hangul,
    Thai, Lao, Khmer, Burmese): matched as one run of letters. Pure."""
    return any(0x0E00 <= ord(c) <= 0x0EFF or 0x1000 <= ord(c) <= 0x109F or 0x1780 <= ord(c) <= 0x17FF
               or 0x3040 <= ord(c) <= 0x30FF or 0x3400 <= ord(c) <= 0x9FFF or 0xAC00 <= ord(c) <= 0xD7AF
               or 0x20000 <= ord(c) <= 0x3FFFF for c in s)


def _strip_tags(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", "", str(s or ""))).strip()


def rank_commons(pages, name):
    """The Commons files (query.pages values with imageinfo) whose title names the place, best first: half the name's
    words in the title, and its own words (not just the kind of place) up to two of them ("Ottawa Mission" is not
    "Ottawa City Hall"); a name written without spaces ("東京タワー") must be in the title whole. Pure."""
    nw, run = words(name), _squeezed(name)
    own = [w for w in nw if w not in KIND]
    unspaced = _unspaced(run) and len(run) >= 2
    if not (own or unspaced) or not isinstance(pages, dict):
        return []
    out = []
    for p in pages.values():
        info = p.get("imageinfo") if isinstance(p, dict) else None
        ii = info[0] if isinstance(info, list) and info else None
        title = p.get("title") if isinstance(p, dict) else None
        if not isinstance(ii, dict) or not isinstance(title, str) or not re.search(r"\.(jpe?g|png|webp)$", title, re.I):
            continue
        if not isinstance(ii.get("thumburl") or ii.get("url"), str):
            continue
        if unspaced:
            if run not in _squeezed(title):
                continue
            share = 1.0
        else:
            tw = set(words(title))
            share = sum(1 for w in nw if w in tw) / len(nw)
            if sum(1 for w in own if w in tw) < min(2, len(own)) or share < 0.5:
                continue
        i = p.get("index")
        out.append((-share, i if isinstance(i, int) else 999, title, p))
    out.sort(key=lambda t: t[:3])
    return [t[3] for t in out]


def pick_commons(pages, name):
    """The best of rank_commons, or None. Pure."""
    return next(iter(rank_commons(pages, name)), None)


def commons_url(lat, lon):
    return COMMONS_API + "?" + urllib.parse.urlencode({
        "action": "query", "format": "json", "generator": "geosearch", "ggscoord": f"{lat:.5f}|{lon:.5f}",
        "ggsradius": COMMONS_M, "ggsnamespace": 6, "ggslimit": 40, "prop": "imageinfo", "iiprop": "url|extmetadata",
        "iiurlwidth": MAX_W, "iiextmetadatafilter": "Artist|LicenseShortName|LicenseUrl"})


def mapillary_url(lat, lon):
    return MLY_API + "?" + urllib.parse.urlencode({
        "fields": "id,thumb_1024_url,computed_geometry,geometry,computed_compass_angle,compass_angle,captured_at,"
                  "is_pano,creator", "limit": 100, "bbox": bbox(lat, lon, MLY_BOX_M)})


def folded(lat, lon):
    """The position a lookup uses and is kept under: 5 decimals (about 1 m), one zero, one antimeridian. Pure."""
    lat, lon = round(lat, 5) + 0.0, round(lon, 5) + 0.0
    return lat, (180.0 if lon == -180.0 else lon)


def key_of(lat, lon, name, mapillary):
    """A lookup's name on disk: everything its answer depends on (the folded position, the name, whether Mapillary is
    asked too), and not the add-on's own id for the place. Pure."""
    lat, lon = folded(lat, lon)
    name = " ".join(unicodedata.normalize("NFC", name).casefold().split())
    return hashlib.sha1(f"{CACHE_V}|{lat:.5f}|{lon:.5f}|{int(bool(mapillary))}|{name}".encode("utf-8", "replace")).hexdigest()[:20]


def allowed(user_dir):
    """Whether the player's saved settings allow photos (addonPhotos): only a saved yes does."""
    return experimental.saved_bool(experimental.read_settings(user_dir).get("addonPhotos")) is True


class Stop(Exception):
    """This batch asks nothing more; str() is the reply's error."""


class Job:
    """One batch: check() raises Stop once the player switched photos off, its connection closed (stop()) or it is
    late. It is asked before every place and every request."""

    def __init__(self, allow, clock=time.monotonic):
        self.allow, self.clock, self.t0, self.stopped = allow, clock, clock(), False

    def stop(self):
        self.stopped = True

    def check(self):
        if self.stopped:
            raise Stop("closed")
        if not self.allow():
            raise Stop(PHOTOS_OFF)
        if self.clock() - self.t0 > DEADLINE_S:
            raise Stop("timed out")


class Jobs:
    """The batches waiting or running, counted per connection (the server's event loop only)."""

    def __init__(self):
        self.held = {}

    def take(self, owner):
        """A place for one more batch of owner's: False when it, or the server, has too many."""
        if sum(self.held.values()) >= JOBS_MAX or self.held.get(owner, 0) >= JOBS_PER_CONNECTION:
            return False
        self.held[owner] = self.held.get(owner, 0) + 1
        return True

    def give(self, owner):
        n = self.held.get(owner, 0) - 1
        if n > 0:
            self.held[owner] = n
        else:
            self.held.pop(owner, None)


def _cdn(host):
    """The name a host is counted under: Mapillary's image hosts as their domain, for one limit over all of them and
    because the full name ("scontent-yyz1-1...") says which region the player is in (the anonymous reports count
    requests by host)."""
    for d in ("fbcdn.net", "mapillary.com"):
        if host != "graph.mapillary.com" and host.endswith("." + d):
            return d
    return host


class PhotoNet(netfetch.Fetcher):
    """The photo services' own fetcher: only POLICIES' hosts, no other host is ever asked."""

    def __init__(self, **kw):
        super().__init__(policies=POLICIES, default_policy=DENIED, **kw)

    def policy(self, host):
        return self.policies.get(_cdn(host), self.default_policy)

    def host(self, name):
        return super().host(_cdn(name))


class GatedNet:
    """net behind a job's check(): the one way this module reaches the internet."""

    def __init__(self, net, job):
        self.net, self.job = net, job

    def get(self, url, headers=None, max_bytes=None):
        self.job.check()
        with netfetch.stale_ok():           # (a photo that fails is no world build's gap)
            return self.net.get(url, kind="demand", headers=headers, max_bytes=max_bytes)


def _why(what, url, e):
    """A failure in the log: the host and the kind of error (an error's text can hold the URL, a place's position)."""
    log.debug("%s: %s: %s", what, urllib.parse.urlsplit(url).hostname, type(e).__name__)


class Photos:
    """The lookups over net (a PhotoNet), the files under root/photos. find() blocks (the one photo thread's)."""

    def __init__(self, net, root, clock=time.time):
        self.net = net
        self.dir = os.path.join(root, "photos")
        self.clock = clock
        self._batches = 0

    def _json(self, net, url, headers=None):
        d = json.loads(net.get(url, headers=headers, max_bytes=JSON_MAX_BYTES).body.decode("utf-8"))
        if not isinstance(d, dict) or "error" in d:         # (both services can say "error" in an HTTP 200)
            raise ValueError("an error answer")
        return d

    def _meta(self, k):
        """A kept answer: a dict with its time, and a photo file that is there or None; None when there is none."""
        try:
            with open(os.path.join(self.dir, k + ".json"), encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(m, dict) or not isinstance(m.get("t"), (int, float)) or isinstance(m["t"], bool):
            return None
        n = m.get("jpg")
        if n is None:
            return m
        if not isinstance(n, str) or not FILE_RE.fullmatch(n) or not os.path.isfile(os.path.join(self.dir, n)):
            return None
        return m

    def _put(self, name, data):
        tmp = os.path.join(self.dir, f"{name}.{uuid.uuid4().hex}.tmp")
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, os.path.join(self.dir, name))
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    def _write(self, k, meta, jpg=None):
        """The picture first, under a name of its content, then the note naming it: a reader sees a whole pair."""
        os.makedirs(self.dir, exist_ok=True)
        if jpg is not None:
            meta["jpg"] = f"{k}.{hashlib.sha1(jpg).hexdigest()[:8]}.jpg"
            self._put(meta["jpg"], jpg)
        self._put(k + ".json", json.dumps(meta).encode("utf-8"))

    def _image(self, net, url):
        """The picture at url shrunk to MAX_W x MAX_H as JPEG bytes (only from the photo hosts)."""
        u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or not IMG_HOSTS.fullmatch(u.hostname or "") or u.netloc.lower() != u.hostname:
            raise ValueError("not a photo host")
        from PIL import Image
        with Image.open(io.BytesIO(net.get(url, max_bytes=IMG_MAX_BYTES).body), formats=IMG_FORMATS) as im:
            if im.width * im.height > IMG_MAX_PIXELS:   # (open reads the header only: nothing decoded yet)
                raise ValueError("picture too large")
            im.draft("RGB", (MAX_W * 2, MAX_H * 2))
            im = im.convert("RGB")
        im.thumbnail((MAX_W, MAX_H))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
        return out.getvalue()

    def _commons(self, net, lat, lon, name):
        """[(credit, image url)] of the Commons files to try, best first."""
        d = self._json(net, commons_url(lat, lon))
        if "query" not in d and "batchcomplete" not in d:
            raise ValueError("an answer without a result")
        out = []
        for p in rank_commons((d.get("query") or {}).get("pages"), name)[:CANDIDATES]:
            ii = p["imageinfo"][0]
            md = ii.get("extmetadata") if isinstance(ii.get("extmetadata"), dict) else {}

            def text(k, md=md):
                return _strip_tags(md[k].get("value")) if isinstance(md.get(k), dict) else ""
            page, lic = ii.get("descriptionurl"), text("LicenseUrl")
            out.append(({"source": "Wikimedia Commons", "by": text("Artist")[:60],
                         "licence": text("LicenseShortName")[:60] or "see Commons",
                         "licenceUrl": lic[:300] if re.match(r"https?://", lic) else "",
                         "sourceUrl": page[:500] if isinstance(page, str)
                         and page.startswith("https://commons.wikimedia.org/") else "https://commons.wikimedia.org/",
                         "year": None, "fx": 0.5, "zoom": 1.0}, ii.get("thumburl") or ii["url"]))
        return out

    def _mapillary(self, net, lat, lon, token, now):
        """[(credit, image url)] of the Mapillary photo that shows the place best (none or one)."""
        d = self._json(net, mapillary_url(lat, lon), {"Authorization": "OAuth " + token})
        if not isinstance(d.get("data"), list):
            raise ValueError("an answer without a result")
        got = pick_mapillary(d["data"], lat, lon, now * 1000.0)
        if got is None:
            return []
        im, aim = got
        cap, who, iid = im.get("captured_at"), im.get("creator"), re.sub(r"[^0-9A-Za-z_-]", "", str(im.get("id")))[:40]
        return [({"source": "Mapillary", "by": str((who.get("username") if isinstance(who, dict) else None) or "")[:60],
                  "licence": "CC BY-SA 4.0", "licenceUrl": "https://creativecommons.org/licenses/by-sa/4.0/",
                  "sourceUrl": "https://www.mapillary.com/app/?pKey=" + iid,
                  "year": time.gmtime(cap / 1000.0).tm_year if isinstance(cap, (int, float)) else None,
                  "fx": round(across(aim), 3), "zoom": ZOOM}, im["thumb_1024_url"])]

    def _look(self, net, lat, lon, name, token, now):
        """(credit, jpeg bytes, failed): the best photo that downloads, or (None, None, failed); failed = something
        could not be asked or downloaded (a "none" then is not remembered: asked again next time)."""
        failed = False
        sources = [("commons", commons_url(lat, lon), lambda: self._commons(net, lat, lon, name))]
        if token:
            sources.append(("mapillary", MLY_API, lambda: self._mapillary(net, lat, lon, token, now)))
        for what, url, ask in sources:
            try:
                rows = ask()
            except Stop:
                raise
            except Exception as e:      # (netfetch errors, a broken answer: none from this source, for now)
                _why(what, url, e)
                failed = True
                continue
            for credit, img in rows:
                try:
                    return credit, self._image(net, img), False
                except Stop:
                    raise
                except Exception as e:
                    _why("photo", img, e)
                    failed = True
        return None, None, failed

    def find(self, wanted, token=None, job=None):
        """wanted: [(id, lat, lon, name)] -> (photos [{"id", "file", "source", "by", "year", "licence", "licenceUrl",
        "sourceUrl", "modified", "fx", "zoom"}], missing [id], error or None): missing has none to be had (now), or
        was not reached when error says why the batch stopped. job: its Job (its consent, deadline, connection)."""
        found, missing, error = [], [], None
        net = GatedNet(self.net, job)
        self._batches += 1
        if self._batches % PRUNE_EVERY == 1:
            self.prune()
        for i, (pid, lat, lon, name) in enumerate(wanted):
            try:
                job.check()                 # (a kept photo is not shown either while photos are off)
                meta = self._one(net, lat, lon, name, token)
            except Stop as e:
                error = str(e)
                missing += [w[0] for w in wanted[i:]]
                break
            if meta is None or meta.get("jpg") is None:
                missing.append(pid)
            else:
                found.append({"id": pid, "file": VFS_DIR + meta["jpg"], "modified": True,
                              **{f: meta.get(f) for f in ("source", "by", "year", "licence", "licenceUrl", "sourceUrl",
                                                          "fx", "zoom")}})
        return found, missing, error

    def _one(self, net, lat, lon, name, token):
        """The kept or new answer for one place, or None (a failure: nothing kept)."""
        now = self.clock()
        k = key_of(lat, lon, name, token)
        meta = self._meta(k)
        if meta is not None and 0 <= now - meta["t"] < (KEEP_S if meta.get("jpg") else NONE_S):
            if meta.get("jpg"):
                try:
                    os.utime(os.path.join(self.dir, meta["jpg"]), (now, now))       # (last shown: prune)
                except OSError:
                    pass
            return meta
        credit, jpg, failed = self._look(net, *folded(lat, lon), name, token, now)
        if credit is None and failed:
            return None
        meta = {"t": now, "jpg": None, **(credit or {})}
        try:
            self._write(k, meta, jpg)
        except OSError as e:
            log.info("place photos: not written: %s", type(e).__name__)
            return None
        return meta

    def prune(self, keep=KEEP_FILES, keep_none=KEEP_NONE):
        """The photos longest unused beyond keep and the oldest "none" notes beyond keep_none removed, and what no note
        names any more; nothing written or shown in the last RECENT_S. The number of files removed."""
        now, jpgs, notes, other = self.clock(), {}, {}, []
        try:
            with os.scandir(self.dir) as it:
                for e in it:
                    try:
                        t = e.stat().st_mtime
                    except OSError:
                        continue
                    if e.name.endswith(".json"):
                        notes[e.name] = t
                    elif FILE_RE.fullmatch(e.name):
                        jpgs[e.name] = t
                    elif e.name.endswith((".jpg", ".tmp")):
                        other.append((t, e.name))
        except OSError:
            return 0
        named = {}                      # photo -> its note
        for n in notes:
            m = self._meta(n[:-5])
            if m is not None and m.get("jpg"):
                named[m["jpg"]] = n
        by_age = sorted((t, n) for n, t in jpgs.items() if n in named)
        drop = [(t, n) for t, n in other] + [(t, n) for n, t in jpgs.items() if n not in named]
        drop += [x for t, n in by_age[:max(0, len(by_age) - keep)] for x in ((t, named[n]), (t, n))]
        kept = set(named.values())
        nones = sorted((t, n) for n, t in notes.items() if n not in kept)
        drop += nones[:max(0, len(nones) - keep_none)]
        gone = 0
        for t, n in drop:
            if now - t >= RECENT_S:
                try:
                    os.remove(os.path.join(self.dir, n))
                    gone += 1
                except OSError:         # (Windows: the game's UI has the file open; next time)
                    pass
        return gone
