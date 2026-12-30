"""New Zealand's Topo50 fences and shelter belts, from the LINZ Data Service (Land Information New Zealand, Creative
Commons Attribution 4.0 International: "Source: Land Information New Zealand (LINZ)").

OpenStreetMap maps a few dozen farm fences and tree rows where LINZ has thousands (Waipukurau, a 12 km square: 2171
fence lines and 174 shelter belts against 39 and 9), so the farm fences and shelter belts of nzfarm.py come from
here. The layers need a free LINZ Data Service key (https://data.linz.govt.nz/ , account menu, API keys): the
environment's LINZ_API_KEY, else the first of KEY_FILES that exists. Without one nothing is read and the world is as
it was (ON is False, and MapData.versions() carries no "linz" entry).

The key is a secret: it is never logged, never in a cache path and never sent anywhere but data.linz.govt.nz (no
redirect is followed, an answer over MAX_BYTES is refused). The
data is fetched a BLOCK_DEG square at a time (one WFS request each) and kept under <cache>/linz/v<VERSION>/<layer>/
(a block with nothing in it too, so it is asked once). A failed request (no network, a quota) keeps nothing and marks
the build that asked for it short (revisit.fault), so what is built without the data is not kept either; the
requests then rest for RETRY_S.
"""
import gzip
import json
import logging
import math
import os
import threading
import time
import urllib.error
import urllib.request
import zlib

import numpy as np

import netfetch
import revisit

log = logging.getLogger("earthd.linz")

VERSION = 1
LAYERS = {"fences": 50268, "belts": 50341}         # NZ Fence Centrelines, NZ Shelter Belt Centrelines (Topo, 1:50k)
NZ_BOX = (-47.6, 166.0, -34.0, 179.0)               # south, west, north, east (surface.NZ_BOX)
BLOCK_DEG = 0.05
RETRY_S = 60.0
TIMEOUT_S = 15                  # (a build waits for it: a service that hangs must not hold the roads for a minute)
UNREADABLE = (OSError, ValueError, EOFError, zlib.error)       # a kept block that is damaged or cut short: asked again
HOST = "https://data.linz.govt.nz"
_HERE = os.path.dirname(os.path.abspath(__file__))
KEY_FILES = (os.path.join(os.path.dirname(os.path.dirname(_HERE)), "linz_api_key.txt"),      # (beside the repo's folder)
             os.path.join(os.path.expanduser("~"), ".config", "beamng-earth", "linz_api_key.txt"))


def _read_key():
    key = os.environ.get("LINZ_API_KEY", "").strip()
    if not key:
        for path in KEY_FILES:
            try:
                with open(path, encoding="utf-8-sig") as f:     # (-sig: Notepad's byte order mark)
                    key = f.read().strip()
            except OSError:
                continue
            except UnicodeError:            # (UTF-16, as Windows PowerShell's ">" writes it)
                log.warning("linz: the key file %s is not UTF-8 text: ignored", os.path.basename(path))
                continue
            if key:
                break
    return key if key.isalnum() else ""             # (a key is letters and digits: nothing else goes in a URL)


_KEY = _read_key()
ON = bool(_KEY) and os.environ.get("BNE_LINZ", "on").lower() not in ("0", "off", "false")
_lock = threading.Lock()
_block_locks = {}
_failed_at = [0.0]
_rejected_at = [0.0]


def active():
    """ON, read where a build is about to use LINZ. Just after the key was rejected the build is marked short too: its
    cache keys may have been made while LINZ was on."""
    if ON:
        return True
    if _rejected_at[0] and time.monotonic() - _rejected_at[0] < RETRY_S:
        revisit.fault(here=True)
    return False


def _reject(code):
    """LINZ refused the key: off for the rest of the run (MapData.versions() then carries no "linz" entry)."""
    global ON
    ON = False
    _rejected_at[0] = time.monotonic()
    log.error("linz: the key was refused (HTTP %s): LINZ data is off until the server restarts with a good key", code)


def in_nz(lat, lon):
    return NZ_BOX[0] <= lat <= NZ_BOX[2] and NZ_BOX[1] <= lon <= NZ_BOX[3]


def _path(cache_dir, layer, ix, iy):
    return os.path.join(cache_dir, "linz", f"v{VERSION}", layer, f"{ix}_{iy}.json.gz")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The key is in the request's address: a redirect (to any other host) would carry it there, so none is followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


MAX_BYTES = 64 << 20            # a block's answer is a few MB at most; more is refused
_OPENER = None                  # (made at the first request: nothing at start without a key)


def _request(layer_id, south, west, north, east):
    url = (f"{HOST}/services;key={_KEY}/wfs?service=WFS&version=2.0.0&request=GetFeature&typeNames=layer-{layer_id}"
           f"&outputFormat=json&srsName=EPSG:4326&count=50000"
           f"&bbox={south:.6f},{west:.6f},{north:.6f},{east:.6f},urn:ogc:def:crs:EPSG::4326")
    assert url.startswith(HOST + "/services;key=")          # (the one host the key is ever sent to)
    global _OPENER
    if _OPENER is None:
        _OPENER = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=netfetch.windows_ssl_context()))
    with _OPENER.open(url, timeout=TIMEOUT_S) as r:
        body = r.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("LINZ answer too large")
    return json.loads(body)


def _lines(doc):
    """[[(lon, lat), ...], ...] of a GeoJSON document's lines."""
    out = []
    for ft in doc.get("features") or ():
        g = ft.get("geometry") or {}
        if g.get("type") == "LineString":
            out.append(g["coordinates"])
        elif g.get("type") == "MultiLineString":
            out.extend(g["coordinates"])
    return [[(round(float(x), 6), round(float(y), 6)) for x, y, *_ in ln] for ln in out if len(ln) >= 2]


def _block(cache_dir, layer, ix, iy):
    """The lines of one BLOCK_DEG block ([] for none, None when it could not be had now)."""
    path = _path(cache_dir, layer, ix, iy)
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    except UNREADABLE:
        pass
    with _lock:
        lock = _block_locks.setdefault((layer, ix, iy), threading.Lock())
    with lock:
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:      # (another thread's, just now)
                return json.load(f)
        except UNREADABLE:
            pass
        if not ON:                              # (refused while this thread waited: not asked again)
            return None
        if time.monotonic() - _failed_at[0] < RETRY_S and _failed_at[0]:
            return None
        s, w = iy * BLOCK_DEG, ix * BLOCK_DEG
        try:
            lines = _lines(_request(LAYERS[layer], s, w, s + BLOCK_DEG, w + BLOCK_DEG))
        except urllib.error.HTTPError as e:         # (the code only: an error's text may hold the request)
            if e.code in (401, 403):
                if ON:
                    _reject(e.code)
                return None
            log.warning("linz: %s block %s,%s: HTTP %s", layer, ix, iy, e.code)
            _failed_at[0] = time.monotonic()
            return None
        except Exception as e:
            log.warning("linz: %s block %s,%s: %s", layer, ix, iy, type(e).__name__)
            _failed_at[0] = time.monotonic()
            return None
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                json.dump(lines, f, separators=(",", ":"))
            os.replace(tmp, path)
        except OSError as e:                    # (a full disk: used now, asked again next time)
            log.warning("linz: %s block %s,%s not kept: %s", layer, ix, iy, type(e).__name__)
        return lines


_credit_memo = {}
CREDIT_DATASET = "LINZ"


def credited(cache_dir, bounds):
    """Whether LINZ data is on disk for the map cell with lon / lat bounds (lon0, lat0, lon1, lat1): the credits line
    names LINZ there (mapdata.layer_provenance). Looked at again after 30 s (a block arrives as the player drives)."""
    if not ON or not cache_dir:
        return False
    lon0, lat0, lon1, lat1 = bounds
    key = (cache_dir, round(lon0, 4), round(lat0, 4))
    now = time.monotonic()
    got = _credit_memo.get(key)
    if got is not None and now - got[0] < 30.0:
        return got[1]
    found = False
    if in_nz((lat0 + lat1) / 2, (lon0 + lon1) / 2):
        for layer in LAYERS:
            for ix in range(math.floor(lon0 / BLOCK_DEG), math.floor(lon1 / BLOCK_DEG) + 1):
                for iy in range(math.floor(lat0 / BLOCK_DEG), math.floor(lat1 / BLOCK_DEG) + 1):
                    try:
                        with gzip.open(_path(cache_dir, layer, ix, iy), "rb") as f:
                            found = found or len(f.read(3)) > 2                         # (an empty block is "[]")
                    except UNREADABLE:
                        pass
    _credit_memo[key] = (now, found)
    return found


def lines(cache_dir, layer, south, west, north, east):
    """The lines of LINZ layer ("fences" or "belts") that reach the box (degrees) as [(n, 2) float64 (lon, lat)], from
    the cache or the service. [] without a key, outside New Zealand or without a cache folder; a block that could not
    be had marks the build short (revisit.fault) and leaves out what it holds."""
    if not ON or not cache_dir or not (in_nz(south, west) or in_nz(north, east)):
        return []
    out, failed, seen = [], False, set()
    ix0, ix1 = math.floor(west / BLOCK_DEG), math.floor(east / BLOCK_DEG)
    iy0, iy1 = math.floor(south / BLOCK_DEG), math.floor(north / BLOCK_DEG)
    for ix in range(ix0, ix1 + 1):
        for iy in range(iy0, iy1 + 1):
            got = _block(cache_dir, layer, ix, iy)
            if got is None:
                failed = True
                continue
            for ln in got:
                a = np.asarray(ln, np.float64)
                ident = (tuple(ln[0]), tuple(ln[-1]), len(ln))            # (a line across two blocks is in both)
                if ident in seen:
                    continue
                seen.add(ident)
                if a[:, 0].max() >= west and a[:, 0].min() <= east and a[:, 1].max() >= south and a[:, 1].min() <= north:
                    out.append(a)
    if failed:
        revisit.fault(here=True)
    return out
