"""Fetch NIBIO's SRVTRESLAG tiles for the opt-in Norwegian canopy classification."""
import functools
import logging
import os
import time
from urllib.parse import urlencode

import numpy as np

import countrybounds
import fast
import mapcells
import netfetch
import revisit
import staging

log = logging.getLogger("earthd.sr16")
ON = revisit.switch_on("BNE_SR16", log)
ABI = 1             # sr16.rs' SR16_ABI
SOURCE = "https://wms.nibio.no/cgi-bin/sr16"
LAYER = "SRVTRESLAG"
PIXELS = 256
MAX_BYTES = 512 * 1024
VARIANT = "sr16-wms-v1"
# (the service names no release: its tiles, and the trees made from them, are kept for the half-year they were read in)
HALF_YEAR = int(time.time() // (182 * 86400))
RETRY_S = 600.0     # a cell whose tile could not be had is asked for again after this


def ident():
    """What the trees' key has of it while on (Vegetation._ident): the map's variant and half-year, the borders."""
    return [VARIANT, HALF_YEAR, countrybounds.signature()]


def wanted(x, y):
    """Is map cell (x, y) one centred on land in the SR16 service area?"""
    return ON and _in_area(x, y, countrybounds.signature())


@functools.lru_cache(maxsize=4096)
def _in_area(x, y, borders):
    # (borders: the border data's signature, so a cell asked for before the data was there is asked again)
    lat, lon = mapcells.CellKey(mapcells.ZOOM, x, y).center()
    return 57.9 <= lat <= 71.3 and 4.0 <= lon <= 31.3 and countrybounds.bundled().at(lat, lon) == "NO"


def _url(bounds):
    return SOURCE + "?" + urlencode({
        "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "LAYERS": LAYER,
        "STYLES": "", "FORMAT": "image/png", "TRANSPARENT": "TRUE", "CRS": "EPSG:3857",
        "BBOX": ",".join(map(str, bounds)), "WIDTH": PIXELS, "HEIGHT": PIXELS,
    })


class Source:
    """Netfetch and cached PNG bytes. All map sampling and classification are native."""

    def __init__(self, fetcher, cache_dir):
        self.fetcher = fetcher
        self.dir = os.path.join(cache_dir, "mapdata", f"{VARIANT}-{HALF_YEAR}") if cache_dir else None

    def groups(self, key, bounds, lat, lon, xs, ys, original, mappings):
        """Return group IDs for the candidate trees, or None on a temporary source failure."""
        inside = np.asarray(countrybounds.bundled().codes_at(np.column_stack((lat, lon)))) == "NO"
        if not inside.any():
            return original
        fast.require_abi("SR16_ABI", ABI, "Norway's forest map (SR16)")
        _, x, y = key
        path = os.path.join(self.dir, str(x), f"{y}.png") if self.dir else None
        bounds = tuple(round(float(p), 2) for p in bounds)

        def decode(data):
            return fast._ef.sr16_groups(data, PIXELS, bounds, xs, ys, inside, original, mappings)

        if path:
            try:
                with open(path, "rb") as f:
                    data = f.read(MAX_BYTES + 1)
                if len(data) <= MAX_BYTES:
                    return decode(data)
            except (OSError, ValueError):
                pass
        try:
            data = self.fetcher.get(_url(bounds), max_bytes=MAX_BYTES).body
            result = decode(data)
        except (netfetch.FetchError, ValueError) as exc:
            log.debug("SR16 cell %s unavailable: %s", key, exc)
            return None
        if path:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with staging.staged_write(path) as tmp:
                    with open(tmp, "wb") as f:
                        f.write(data)
            except OSError as exc:
                log.debug("SR16 cell %s not kept: %s", key, exc)
        return result
