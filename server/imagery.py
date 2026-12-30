"""Satellite imagery for the visual tiles (docs/V1_3_SPEC.md §A).

Sources (all Web-Mercator XYZ, 256 px tiles, no key; verified 2026-10-10):
  usgs     USGS The National Map ImageryOnly. Public domain. US only, z <= 16 (~1.9 m/px at 36 N).
           Outside its coverage it answers 404, or (at low zooms) a uniform white tile.
  bngs2    the project's own Sentinel-2 packs (ESA WorldCover's 2021 composite, CC BY 4.0; cdn.py puts it in the chain):
           the land to z13 (z12 JPEG / z13 WebP packs); open sea is black ("no data": the next source).
  bngs2fine  the same packs enlarged for the views finer than their zoom, after USGS (whose sharper tiles keep those
           views in the US): never asked for a view its own zoom draws (enlarge_only).
  eox2016  Sentinel-2 cloudless 2016 by EOX. Global, ~10 m (native around z14). CC BY 4.0. Last fallback: the sea, the
           ice past the packs, and everything when the CDN switch has the packs off. Open ocean is a uniform deep blue
           tile (a real colour, not "no data").
  (eox2023, EOX's 2023 mosaic, was the global layer until 2026-11-23: CC BY-NC-SA 4.0, like every EOX year after 2017,
  so it is never fetched; --imagery still accepts the name and leaves it out, RETIRED.)

A texture is rendered for a tile's ENU footprint by sampling the imagery at every texel centre:
ENU plane point (anchor frame) -> lat/lon (the same mapping the tile geometry uses, so the
image sits exactly on the terrain) -> Web-Mercator pixel at a zoom whose ground resolution is
about the texel size (never finer than the source's max zoom) -> bilinear. Each sample takes the
first source of the chain that has data there: a source tile that is 404, or uniform (blank)
while a later source remains, counts as missing, so the chain falls back per source tile.
Samples no source covers (404 everywhere) get FALLBACK_RGB; beyond +-85.05 deg (all ice) POLAR_RGB.

Caching: raw tiles on disk under <cache>/<source>/<z>/<x>/<y>.jpg (whatever format the server
sent), 404s remembered in a column's miss index (missindex.py, as dem.py does; they expire after the host's miss_ttl,
90 days), decoded tiles in an in-memory LRU. Downloads run on a small pool (FETCH_WORKERS <= 6)
through a netfetch.Fetcher: the host's rate limit, concurrency cap, retries and circuit breaker
(keyed by host), one persistent HTTPS connection per thread and
host. A source whose host cannot be asked fails at once (ImageryError), and render() takes the
next source. prefetch() asks with kind="prefetch" (dropped when the host's bucket is low; render
then fetches the tile on demand).

The finished pyramid (geotiles phase 3a, 2026-10-29): what does not depend on the anchor is done once per source
tile and kept: Imagery.finished() is the tile de-shadowed (--deshadow), colour-matched (--colormatch) and tone-mapped,
with its nodata mask, under <cache>/imagery/fin<FIN_VERSION>-<settings>/<source>/z/x/y.bnf (a JPEG, FIN_QUALITY), in
memory as that JPEG (MEM_FINISHED_MB) and the recent ones decoded (MEM_DECODED). A texture for any anchor is then a
warp of finished tiles (PhotoCanvas.warp: decode, mosaic, Pillow's MESH / BILINEAR, the chain's composite, no GIL),
the season grade (earthfast.season_img: date and texel size dependent, so per texture) and its DDS: a rebase or a
teleport back renders none of the corrections again. A tile made while a correction's region was not ready (or beyond
REQUEST_M) is kept with that region noted and made again once it is ready (_fresh).

Output: DDS DXT1 with a full mip chain (write_dds): linear-light 2 x 2 levels, each sharpened, and their BC1 blocks
(bc1fast.rs builds the DDS header, integer mips and ISPC BC1 blocks on the CPU).
"""
from runtimeprofiler import step as profile_step
import contextlib
import hashlib
import io
import logging
import math
import missindex
import os
import struct
import threading
import time
from collections import OrderedDict
from runtimeprofiler import ThreadPoolExecutor
from dataclasses import dataclass, replace as dc_replace

import numpy as np

from PIL import Image

import cache as cachemod
import dem as demmod
import fast     # Rust kernels (earthfast): the warp, mips and BC1 blocks
import dmath
import dnp
import netfetch
import rangeread
import revisit
import season
import staging

log = logging.getLogger("earthd.imagery")

TILE = 256
MAX_LAT = demmod.MAX_LAT
EARTH_CIRC = 40075016.686          # m, equatorial circumference (Web-Mercator scale)
R_MERC = EARTH_CIRC / (2 * math.pi)  # m, the Web-Mercator sphere
FETCH_WORKERS = 16      # (the photo hosts allow 24 (USGS, 2026-10-23) / 6 at once; more threads here only queue)
URGENT_WORKERS = 4      # Imagery.urgent(): its own fetch threads (netfetch gives urgent requests URGENT_CONC slots)
MEM_TILES = 512                    # decoded 256² RGB tiles kept in memory (~100 MB)
# Attempts, retry delays, timeouts and the "source unreachable" backoff are the host's netfetch
# policy now: once its circuit is open, its tiles fail at once instead of each paying the attempts
# and timeouts (offline, every texture took ~10 s before the backoff existed), and fall back to
# the next source or, with none left, to the palette material.
# source tiles per texture and source (zoom is lowered beyond). A 1024 m ground block at z17 takes 6 x 6 at 39 deg, 7 x 7
# north of ~47.5 deg, 8 x 8 north of ~57 deg: at 36 every z17-only regional source (Germany, Poland, Czechia, the
# Netherlands...) was skipped for the near ground there (found adding Poland, 2026-10-22); 81 = 9 x 9 (~64 deg),
# a 2304 px RGBA mosaic (~21 MB) while one texture renders
MAX_MOSAIC = 81
# A far texture's gutter (gutter(): the texels round its footprint that keep the WRAP sampler's mips from blending in
# the opposite edge) asks no photo tile of its own: the footprint's own tiles are fetched (the taps of its texels,
# _core_tiles), the gutter takes the neighbouring tiles that are on hand (memory, disk) and the footprint's edge texels
# (clamped) elsewhere. A global far tile is a Web-Mercator tile, so its texture's footprint ends on photo tile edges: at
# 256 px the 8-texel gutter and the 1 px margin asked for the 8 photo tiles round the one it shows (31 % of a cold
# French teleport's EOX requests were tiles only a gutter touched, 15 % with neighbours sharing them). The footprint's
# texels are the same either way (the zoom still goes by the whole square). BNGE_GUTTER_FETCH=1: as before.
GUTTER_FETCH = os.environ.get("BNGE_GUTTER_FETCH") == "1"
MESH_CELLS = 8                     # render(): exact reprojection on an 8 x 8 grid of texture cells
FALLBACK_RGB = (100, 89, 69)       # no imagery anywhere: the terrain material's dirt colour
POLAR_RGB = (226, 232, 240)        # ... past Web Mercator's limit, where it is all ice (polar ice sheet, sea ice): snow
BLANK_RANGE = 2                    # a tile whose pixels all lie within this many levels is uniform
SEA_RGB, SEA_TOL = (24, 44, 78), 3  # ... unless it is this colour: EOX cloudless' open sea (every year alike), data
NODATA_MAX, NODATA_SHARE = 6, 0.02   # an export tile with > 2 % texels this black is outside the data
NODATA_BLOCK = 8                   # px: inside a tile, a square this size all this black is outside the data
NODATA_EDGE = 2                    # ... and this much round it (the JPEG's grey fringe on the black)
NODATA_WHITE_MIN, NODATA_WHITE_SHARE = 250, 0.25   # ... or (nodata "white") > 25 % this white: white roofs
                                                   # are bright but rarely a quarter of a 240 m tile (MD
                                                   # iMAP's white comes back as 253 in its JPEGs)


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    max_zoom: int
    attribution: str
    # Coverage probes: a tile is only fetched if its ancestors at these zooms have data (not 404,
    # not blank). USGS answers outside the US with 404s or white tiles, ~280 ms each; without the
    # probes a start in the Alps asked it 1132 times before using EOX.
    probe_zooms: tuple = ()
    # Below this zoom the source is not used. USGS serves a global low-resolution basemap at
    # z <= 9 (verified 2026-10-10: imagery for the Alps / Pyrenees / open Pacific at z6 and z8,
    # 404 at z10), which would put a different source on the far rings outside the US.
    min_zoom: int = 0
    # ArcGIS exportImage instead of XYZ tiles: one request covers 2^export x 2^export tiles of zoom z
    # (the parent at z - export, (TILE << export)² px), split into z tiles on disk; url takes {bbox}
    # (EPSG:3857) and {size}. 0: an XYZ source (url takes {z}, {x}, {y}).
    export: int = 0
    # An export source that burns a mark into its images' top-left corner (imagery_regional.MARGIN): px its request
    # reaches past the parent's top and left edges, cut off before the split. 0: the parent's box as it is.
    margin: int = 0
    # Never fetched by a render: a tile not on disk yet is missing there this time (the next source fills
    # it); warm() fetches them ahead of the player, one request at a time (slow hosts: USGS's NAIP
    # service took ~10 s a request in-game, 512 or 1024 px alike, and 5xx'd under parallel requests).
    lazy: bool = False
    # The coverage probes ask this source instead (an export source's own probe would be a huge area)
    probe_source: str = ""
    # (south, west, north, east) degrees: tiles wholly outside are never asked (a state's own service)
    bounds: tuple = ()
    # The colour an export source fills outside its data with ("black" or "white"), see NODATA_*
    nodata: str = "black"
    # Flown leaf-off (bare trees, dormant grass): render() gives its vegetation the summer reference's colour
    # (season.leaf_on) when the Imagery's leaf_on is set
    leaf_off: bool = False
    # Tile packs (tilepack.py: the project's own tile host): one request is the (2^pack)^2 tiles of a zoom under one
    # tile pack levels up, all written to disk; url takes {z}, {px}, {py} (the pack). 0: one tile a request.
    pack: int = 0
    # Never used for a view finer than this zoom (not enlarged: the next source's sharper tiles there), unlike
    # max_zoom, which a finer view uses enlarged
    max_view_zoom: int = 99
    # A pack source whose packs a coverage file lists (aerialpacks.py: the 1 m aerial packs, "bngaer"): a pack it does
    # not list is never asked for (missing here: the next source draws it); url takes {g}, the cell's generation
    coverage: bool = False
    # ((zoom, |latitude| limit), ...): that zoom's tiles exist only within the limit (the Sentinel-2 z14 packs to 50
    # degrees: cdn.json "max_lat"); farther out the source's finest zoom is the next coarser one (zoom_caps)
    zoom_max_lat: tuple = ()
    # The folder (and pack fetches) of another source's tiles this one shares: the same tiles under a second place in
    # the chain (bngs2fine: bngs2's); "": its own name
    store: str = ""
    # Used only for views finer than its own finest zoom at that latitude (its tiles enlarged): the same source's earlier
    # place in the chain draws the views of its own zooms
    enlarge_only: bool = False


def store_of(src):
    """The name of the folder a source's tiles are kept under (Source.store)."""
    return src.store or src.name


SOURCES = {
    "usgs": Source("usgs", "https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}",
                   16, "USGS The National Map; Map services and data available from U.S. Geological Survey, National Geospatial Program (public domain)", probe_zooms=(10, 12),
                   min_zoom=10),
    "eox2016": Source("eox2016", "https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless_3857/default/g/{z}/{y}/{x}.jpg",
                      14, "EOxCloudless https://cloudless.eox.at by EOX IT Services GmbH (Contains modified "
                          "Copernicus Sentinel data 2016 & 2017), CC BY 4.0"),
}
# NAIP (USDA aerial photography, 0.3-0.6 m, the flights the USGS layer above is made from at ~1.9 m),
# at z17 only (~0.9 m): the block's base photo (1 m texels) and the nearest far tiles (L0 1 m, L-1
# 0.5 m texels: capped at z17 so they use the tiles warm() fetched for the block; 0.5 m texels from
# z18 looked hardly sharper in the 2026-10-13 comparison); where it has
# nothing (outside the lower 48: a uniform image) or its tile is not fetched yet, USGS takes over.
SOURCES["naip"] = Source(
    "naip", "https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPImagery/ImageServer/exportImage"
            "?bbox={bbox}&bboxSR=3857&imageSR=3857&size={size},{size}&format=jpg&f=image",
    17, "USDA NAIP via USGS The National Map; Map services and data available from U.S. Geological Survey, National Geospatial Program (public domain)", probe_zooms=(10, 12), min_zoom=17,
    export=2, lazy=True, probe_source="usgs")
# The same NAIP from USDA's own service: newer flights (2024-25, some states 0.3 m) and 2-5x faster
# (1.6-4 s per 1024² in-game 2026-10-13 vs ~10 s), but blank in places (Maryland, Denver: black, so
# missing, and "naip" fills in).
SOURCES["naipusda"] = Source(
    "naipusda", "https://apps.geo.fpac.usda.gov/geo-imagery/rest/services/naip/conus_naip/ImageServer/exportImage"
                "?bbox={bbox}&bboxSR=3857&imageSR=3857&size={size},{size}&format=jpg&f=image",
    17, "USDA NAIP (public domain)", probe_zooms=(10, 12), min_zoom=17, export=2, lazy=True, probe_source="usgs")
# Maryland's own six-inch orthophotos (MD iMAP, 0.15 m, flown 2023-25, leaf-off spring): ~1.3 s per
# 1024² (in-game 2026-10-13, vs ~10 s for the USGS NAIP service Maryland otherwise needs; USDA's has none
# there). White outside the state. Free with acknowledgement (docs/research/2026-10-10-us-state-imagery.md).
# A cached MapServer: it draws only at ~1 m per pixel or coarser (0.75 and 0.5 m requests came back all
# white, 2026-10-13); the z15 parent at 1024 px is 0.93 m at 39 N. Keep max_zoom 17 / export 2 (finer
# texels need the three-inch ImageServer of that research).
SOURCES["md6in"] = Source(
    "md6in", "https://mdgeodata.md.gov/imagery/rest/services/SixInch/SixInchImagery2023_2024_2025/MapServer/export"
             "?bbox={bbox}&bboxSR=3857&imageSR=3857&size={size},{size}&format=jpg&f=image",
    17, "State of Maryland, MD iMAP / DoIT six-inch imagery", min_zoom=17, export=2, lazy=True,
    bounds=(37.88, -79.49, 39.73, -75.04), nodata="white", leaf_off=True)
BASE_CHAIN = ("md6in", "naipusda", "naip", "usgs", "eox2016")     # the chain before the regional sources
# Regional aerial imagery (imagery_regional.py: state and national orthophoto services, each within its box)
import bcortho as bcorthomod  # noqa: E402
import nzortho as nzorthomod  # noqa: E402
import imagery_regional
import tilepack as tilepackmod  # noqa: E402
import aerialpacks as aerialpacksmod  # noqa: E402
# The project's own tile host (cdn.py: its switch puts this in the chain): Sentinel-2 photos of the whole land, ESA
# WorldCover's 2021 Sentinel-2 RGBNIR composite (CC BY 4.0), tone-mapped Web-Mercator JPEG tiles to z12 in packs of 8 x 8
# (tools/build_s2_packs.py); the far rings everywhere, ahead of USGS / EOX, whose sharper tiles keep the nearer zooms in
# the US; elsewhere (bngs2fine, after USGS) its tiles enlarged keep them too: sharper than EOX's 2016 mosaic in the
# comparison of 2026-11-23 (~/bnge-tests/eoxswap/sheets), and EOX's later years are CC BY-NC-SA
CDN_BASE = os.environ.get("BNGE_CDN_BASE", "https://tiles.tgforever.net").rstrip("/")
# Its finest zoom: 12 (JPEG packs) until the switch file raises it (cdn.chain: "max_zoom" 13, the WebP packs of 2026-11-11,
# once the whole land is built); kept in the environment so the block workers (spawned) read the same
S2_MAX_ZOOM_ENV = "BNGE_S2_MAX_ZOOM"
S2_MAX_LAT_ENV = "BNGE_S2_MAX_LAT"      # ... and its per-zoom latitude limits ("14:50")
S2_ZOOMS = (12, 14)                     # (the zooms a switch may set: built ones only)


def _s2_max_lat(text):
    """((zoom, limit), ...) from "14:50,13:80" (S2_MAX_LAT_ENV); () when unset or unreadable."""
    out = []
    for part in str(text or "").split(","):
        try:
            zs, ls = part.split(":")
            out.append((int(zs), max(0.0, min(90.0, float(ls)))))
        except ValueError:
            continue
    return tuple(sorted(out))


def _s2_zoom(z):
    try:
        return max(S2_ZOOMS[0], min(S2_ZOOMS[1], int(z)))
    except (TypeError, ValueError):
        return S2_ZOOMS[0]


SOURCES["bngs2"] = Source(
    "bngs2", CDN_BASE + "/s2wc/v1/{z}/{px}/{py}.bngp", _s2_zoom(os.environ.get(S2_MAX_ZOOM_ENV)),
    "Contains modified Copernicus Sentinel data 2021 (ESA WorldCover Sentinel-2 composite, CC BY 4.0)",
    pack=3, max_view_zoom=_s2_zoom(os.environ.get(S2_MAX_ZOOM_ENV)), zoom_max_lat=_s2_max_lat(os.environ.get(S2_MAX_LAT_ENV)))
SOURCES["bngs2fine"] = dc_replace(SOURCES["bngs2"], name="bngs2fine", store="bngs2", max_view_zoom=99, enlarge_only=True)


def set_s2_max_zoom(z, max_lat=None):
    """bngs2's finest zoom (its max_zoom and max_view_zoom) from now on, and per zoom the latitude its packs end at
    (max_lat {zoom: degrees}: the z14 packs were built to 50 degrees), in this process and the ones it spawns later
    (call before any Imagery is made: an Imagery keeps the Source it was given)."""
    z = _s2_zoom(z)
    os.environ[S2_MAX_ZOOM_ENV] = str(z)
    lim = SOURCES["bngs2"].zoom_max_lat
    if max_lat is not None:
        lim = _s2_max_lat(",".join(f"{k}:{v}" for k, v in dict(max_lat).items()))
        os.environ[S2_MAX_LAT_ENV] = ",".join(f"{k}:{v}" for k, v in lim)
    if SOURCES["bngs2"].max_zoom != z or SOURCES["bngs2"].zoom_max_lat != lim:
        SOURCES["bngs2"] = dc_replace(SOURCES["bngs2"], max_zoom=z, max_view_zoom=z, zoom_max_lat=lim)
        SOURCES["bngs2fine"] = dc_replace(SOURCES["bngs2fine"], max_zoom=z, zoom_max_lat=lim)
    return SOURCES["bngs2"]
# The 1 m aerial packs (aerialpacks.py, tools/build_aerial_packs.py; the user, 2026-11-13: prebaked for metro areas and
# main road corridors, built on demand elsewhere): AVIF 4:4:4 tiles of zooms 14-17 from openly licensed photos (NAIP,
# the open European agencies) in packs of 8 x 8, where the coverage files list them. cdn.chain puts it first in the
# chain when the switch file turns it on and this build's Pillow decodes AVIF; one request per ~2 km instead of the live
# services' exports (1.6-10 s each) and USGS / EOX's tiles for the nearer far rings.
AERIAL_BASE = os.environ.get("BNGE_AERIAL_BASE", CDN_BASE + "/aerial/v1").rstrip("/")
SOURCES["bngaer"] = Source(
    "bngaer", AERIAL_BASE + "/g{g}/{z}/{px}/{py}.bngp", 17,
    "BeamNG.Earth aerial packs: USDA NAIP (public domain) and open national orthophotos (SOURCES.md)",
    min_zoom=14, pack=3, coverage=True)
_AERIAL_HOST = netfetch.host_of(AERIAL_BASE)
if _AERIAL_HOST not in netfetch.POLICIES:          # (BNGE_AERIAL_BASE: a test server, the CDN's own policy)
    netfetch.POLICIES[_AERIAL_HOST] = netfetch.POLICIES[netfetch.host_of(CDN_BASE)]
# A state's tile cache serves the far rings from this zoom on; coarser rings (texels of ~15 m and more, kilometres
# away) take USGS / Sentinel-2 (the user, 2026-10-22: "the world gen is really slow": Columbus's far field waited
# 4 minutes on Ohio's cache at its 6 requests/s, ~1,000 tiles for the 2-4 km tiles: z15 / z14).  z16: L2 and nearer.
REGIONAL_XYZ_MIN_ZOOM = 16
# s an expired "nothing there" answer reused while its host cannot be asked (offline, breaker open) holds what is built
# on it (lazy_state's expiry): asked again after that
UNAVAILABLE_RETRY_S = 3600.0
for _n, (_url, _attr, _bounds, _kind, _leaf) in imagery_regional.REGIONAL.items():
    if _kind == "xyz":          # a tile cache: also on the nearer far rings (REGIONAL_XYZ_MIN_ZOOM+)
        SOURCES[_n] = Source(_n, _url, 17, _attr, probe_zooms=(12,), min_zoom=REGIONAL_XYZ_MIN_ZOOM, bounds=_bounds,
                             leaf_off=_leaf)
    else:                       # a WMS / ArcGIS export: one 1024 px image per z15 parent, ahead of the player
        SOURCES[_n] = Source(_n, _url, 17, _attr, min_zoom=17, export=2, lazy=True, bounds=_bounds, nodata="white",
                             leaf_off=_leaf, margin=imagery_regional.MARGIN.get(_n, 0))
# British Columbia's lidar-programme orthophotos (bcortho.py: 10-15 cm, rendered from the Province's GeoTIFFs, not
# fetched as images): after the regional services, like an export source
SOURCES["bcortho"] = Source("bcortho", bcorthomod.URL, 17, bcorthomod.ATTRIBUTION, min_zoom=17, export=2, lazy=True,
                            bounds=(47.9, -130.1, 51.1, -121.9), nodata="black")
# New Zealand's aerial photos (nzortho.py: LINZ's flights, rendered from its open GeoTIFFs): the same way. On by default
# (the user, 2026-12-28, once every flight's licence was checked); BNE_NZORTHO=0 (off, false, no) leaves it out of the
# chain. Not for the roofs' colours (buildings.PHOTO_EXTRA_SOURCES)
SOURCES["nzortho"] = Source("nzortho", nzorthomod.URL, 17, nzorthomod.ATTRIBUTION, min_zoom=17, export=2, lazy=True,
                            bounds=nzorthomod.BOUNDS, nodata="black")
DEFAULT_CHAIN = ("md6in", *imagery_regional.REGIONAL, *(("bcortho",) if os.environ.get("BNE_BCORTHO", "1") != "0" else ()),
                 *(() if revisit.keyed_env("BNE_NZORTHO") else ("nzortho",)),     # (keyed only when off)
                 "naipusda", "naip", "usgs", "eox2016")
# Names --imagery still accepts and leaves out: EOX's 2023 mosaic (CC BY-NC-SA 4.0, dropped 2026-11-23)
RETIRED = ("eox2023",)
# The line the mod shows (V1_3_SPEC §C), for the default chain: every source's own credit, EOX's in
# its June 2026 wording (docs/research/2026-10-10-rate-limits.md: "EOxCloudless https://cloudless.eox.at
# by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2016 & 2017)").
def _attribution(srcs):
    seen, out = set(), []
    for s_ in srcs:
        if s_.attribution not in seen:          # (bngs2 and bngs2fine: one credit)
            seen.add(s_.attribution)
            out.append(s_.attribution)
    return "Imagery: " + "; ".join(out)


ATTRIBUTION = _attribution(SOURCES[n] for n in DEFAULT_CHAIN)


class ImageryError(IOError):
    """Imagery could not be fetched (network or server errors, not a missing tile). deferred: a
    prefetch / background request the limiter dropped (a demand fetch may still get it). damaged: the photo's file is
    broken at its source (its export parent's good tiles are written)."""

    def __init__(self, msg, deferred=False, unavailable=False, damaged=False):
        super().__init__(msg)
        self.deferred = deferred
        self.unavailable = unavailable      # the host's circuit breaker was open (netfetch logged that once)
        self.damaged = damaged


# netfetch errors of a non-demand request that a demand request would not get
_DEFERRED = (netfetch.Deferred, netfetch.PolicyDenied, netfetch.BudgetExceeded)


def parse_chain(text):
    """--imagery value -> tuple of source names, or None for 'off'."""
    import earthargs
    return earthargs.parse_chain(text, SOURCES, RETIRED)


def tone_lut(strength=1.0, lift=1.0):
    """Mild global tone curve as a 256-entry LUT (applied per channel, sRGB values).

    Satellite images have the sun's shading and shadows baked in, and the engine lights the
    ground again, so the curve lifts the deepest shadows a little (+0.06 at black) and pulls
    the brightest highlights down (-0.10 at white, so bare rock and sand do not glow under the
    sun) while leaving mid-tones almost unchanged (-0.005 at 0.5). strength 0 = identity; the
    curve stays monotonic for strength <= 3. lift scales the shadow lift alone (de-shadowed
    texels, deshadow.FULL_TONE_LIFT)."""
    x = np.arange(256) / 255.0
    y = x + strength * (lift * 0.06 * dnp.power(1 - x, 3) - 0.10 * dnp.power(x, 3))
    return np.clip(np.rint(y * 255), 0, 255).astype(np.uint8)


# The far field's best photos (the user, 2026-11-11: "sharpen with the best source available in the region"): far tiles
# in sight sized for the lazy sources too (NAIP's z17 in the US, the regional services' in theirs: sharp_zoom), their
# photos fetched by warm()'s thread after the near list (far_warm), the tile rendered again when they are in
FAR_LAZY = os.environ.get("BNGE_FAR_LAZY", "1") != "0"
FAR_WARM_MAX = 400                  # far tiles queued at most (the farthest dropped)
FAR_BUDGET_SHARE = 0.5              # ... fetched only while the host's daily budget is less used than this
# An export answer is read only up to EXPORT_MAX_BYTES (a 1024 px JPEG is ~0.1-0.5 MB, the DGT PNG ~2 MB) and decoded
# only when it is the asked format at no more than EXPORT_MAX_SIDE times the asked size per side: a faulty or hostile
# endpoint must not exhaust the server's memory (review of #1542).
EXPORT_MAX_BYTES = 8 * 1024 * 1024
EXPORT_MAX_SIDE = 2
# warm()'s thread and a lazy key that failed (not a missing tile: that is remembered by missindex): asked again after
# WARM_RETRY_S[fails - 1] s, and its host's other keys after WARM_HOST_RETRY_S when the host is down (its circuit
# breaker open) or WARM_DEFERRED_S when it takes no prefetch now. The keys after it (the next source of the chain where
# the failing one has no photo on disk) go on meanwhile; a key that failed len(WARM_RETRY_S) times is left out of
# every list for the last of them (then asked again). Before (review of #1542): a failing Hamburg or Bremen host was
# asked for the same key every 30 s, and nothing after it on the list (Lower Saxony's photo there) was ever fetched.
WARM_RETRY_S = (30.0, 120.0, 600.0)
WARM_HOST_RETRY_S = 120.0
WARM_DEFERRED_S = 5.0
ROCK_WARM_M = 12000.0               # the rock's photo is fetched this far round the player (warm: rock)
ROCK_AGAIN_S = 60.0
WARM_RETRY_MAX = 4096               # failed keys remembered at most (the oldest dropped)
SHARP_FALLBACK_ZOOM = 14            # Imagery.sharp_zoom while unknown (Sentinel-2's native zoom, everywhere)
SHARP_PROBE_ALL = os.environ.get("BNGE_SHARP_PROBE_ALL") == "1"
# (Imagery._needed; BNGE_PREFETCH_PAST_REGIONAL=1: on. Off by default: measured 2026-11-11 it made a cold French
# teleport's IGN requests 2,600-3,100 (from ~2,000-2,400: tiles prefetched at a queued size the build then did not use)
# and its settled time no shorter in 12 places, with event-loop stalls from the busier fetch threads)
PREFETCH_STOP_REGIONAL = os.environ.get("BNGE_PREFETCH_PAST_REGIONAL") != "1"


def require_photo_budget():
    fast.require(743, "photo resolution")
    fast.require_abi("PHOTO_BUDGET_ABI", 1, "photo resolution")
    for name in ("photo_ground_res", "photo_zoom_for", "photo_request", "photo_pixels"):
        if not callable(getattr(fast._ef, name, None)):
            raise fast.NativeMissing(f"Missing photo resolution kernel {name}. {fast.REBUILD}")


def ground_res(lat, z):
    """Web-Mercator ground resolution (m per 256 px tile pixel) at latitude lat and zoom z."""
    return fast._ef.photo_ground_res(lat, z)


def zoom_for(lat, texel_m, max_zoom=19):
    """Zoom whose ground resolution is closest (in log2) to the texel size."""
    return fast._ef.photo_zoom_for(lat, texel_m, max_zoom)


def mercator_px(lat, lon, z):
    """Global pixel coordinates (x right, y down; pixel centres at +0.5) of lat/lon at zoom z."""
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        w = float(TILE * (1 << int(z)))
        x = (float(lon) / 360.0 + 0.5) * w
        y = (0.5 - dmath.asinh(dmath.tan(math.radians(float(lat)))) / (2.0 * math.pi)) * w
        return x, y
    w = TILE * 2 ** z
    x = (np.asarray(lon, np.float64) / 360.0 + 0.5) * w
    y = (0.5 - dnp.arcsinh(dnp.tan(np.radians(lat))) / (2 * np.pi)) * w
    return x, y


def _tile_masks():
    fast.require(703, "imagery tile inspection")
    if getattr(fast._ef, "IMAGERY_MASK_ABI", None) != 1:
        raise fast.NativeMissing(f"imagery tile inspection needs IMAGERY_MASK_ABI 1: {fast.REBUILD}")
    return fast._ef


def is_uniform(a):
    """A decoded uint8 tile is blank if all channel ranges fit BLANK_RANGE, except for EOX open sea."""
    return _tile_masks().imagery_uniform(np.ascontiguousarray(a), BLANK_RANGE, SEA_RGB, SEA_TOL)


MATCH_SIGMA_M = 40.0     # m: match_colours keeps the detail below this scale, the colours above it (20: haloes)


MATCH_DOWN, MATCH_MIN_PX = 8, 16    # render(): the reference at px / MATCH_DOWN (at least MATCH_MIN_PX)


def match_colours(rgb, ref, sigma_px):
    """rgb with the large-scale colour of ref (uint8; ref the same size or coarser, sigma_px in ref's texels):
    rgb * blur(ref) / blur(rgb), per channel, the gain clipped to [1/3, 3] (Gaussian blur of sigma_px
    texels) and, for a coarser ref, computed at its size and scaled up. Where rgb already is ref, nothing
    changes; elsewhere the detail is rgb's and everything coarser than ~sigma ref's."""
    fast.require(559, "match_colours")
    if rgb.shape[:2] != ref.shape[:2] and (rgb.shape[0] != rgb.shape[1] or ref.shape[0] != ref.shape[1]):
        # The installed Pillow determines the pass order for rectangular resize operations.
        small = Image.fromarray(rgb).resize(ref.shape[1::-1], Image.Resampling.BOX)
        gain = fast._ef.photo_colour_gain(np.asarray(small), ref, sigma_px)
        gain = np.stack([np.asarray(Image.fromarray(gain[..., c]).resize(rgb.shape[1::-1], Image.Resampling.BILINEAR))
                         for c in range(3)], axis=-1)
        return np.clip(np.rint(rgb * gain), 0, 255).astype(np.uint8)
    return fast._ef.match_colours(rgb, ref, sigma_px)


def zoom_caps(src, lat):
    """(max_zoom, max_view_zoom) of src at latitude lat: each zoom whose zoom_max_lat limit lat is beyond is dropped
    (a coarser one stands in, as at a source's own max_zoom). An enlarge_only source keeps its max_view_zoom (it is
    the one that draws the finer views; view_ok)."""
    mz, mv = src.max_zoom, src.max_view_zoom
    if src.zoom_max_lat:
        a = abs(float(lat))
        lim = dict(src.zoom_max_lat)
        while mz in lim and a > lim[mz]:
            mz -= 1
        if mz != src.max_zoom and mv >= src.max_zoom and not src.enlarge_only:
            mv = mz             # (its finest view zoom follows its finest zoom down, as bngs2's max_view_zoom = max_zoom)
    # (no limit hit: both as the source says; a finer view than max_zoom still takes its tiles enlarged when its
    # max_view_zoom allows: capping mv at max_zoom for every source made finer views skip them, 2026-11-13: the far
    # rings' imagery and terrain came late, the drive test's commit margin fell from +12 m to -44 m)
    return mz, mv


def view_ok(src, zw, mz, mv):
    """Does src draw a view of zoom zw, given its zoom_caps (mz, mv) there? Not finer than mv, and an enlarge_only
    source only finer than mz (its own zooms are drawn by its first place in the chain)."""
    return zw <= mv and not (src.enlarge_only and zw <= mz)


def tile_lat(z, y):
    """The latitude (deg) of Web-Mercator row y (tiles, fractional) at zoom z."""
    return math.degrees(dmath.atan(dmath.sinh(math.pi * (1 - 2 * y / 2 ** z))))


def in_bounds(src, z, x, y):
    """Tile (z, x, y) overlaps src.bounds (True when the source has none)."""
    if not src.bounds:
        return True
    s, w, n, e = src.bounds
    k = 2 ** z
    lon0, lon1 = x / k * 360 - 180, (x + 1) / k * 360 - 180
    lat1 = math.degrees(dmath.atan(dmath.sinh(math.pi * (1 - 2 * y / k))))
    lat0 = math.degrees(dmath.atan(dmath.sinh(math.pi * (1 - 2 * (y + 1) / k))))
    return lon1 > w and lon0 < e and lat1 > s and lat0 < n


# Sources that joined the default chain after places were saved: named in a kept picture's key only where they can have
# drawn it, so everywhere else the key, and the picture saved under it, stays the one of before
PLACE_KEYED = ("nzortho",)
PLACE_PAD_DEG = 0.5             # (past a picture's own reach: its gutter, the frame's curvature)


def place_chain(names, lat, lon, reach_deg):
    """The chain's names (a list) as a kept picture's key holds them: without the PLACE_KEYED sources whose bounds lie
    beyond reach_deg degrees (of latitude; a longitude's are wider by the latitude) of (lat, lon), the middle of what
    the picture shows. Outside its bounds a source is never asked (in_bounds), so the picture is the same."""
    dlat = float(reach_deg) + PLACE_PAD_DEG
    far = min(abs(float(lat)) + dlat, 89.0)
    dlon = dlat / dmath.cos(math.radians(far))
    out = []
    for name in names:
        b = SOURCES[name].bounds if name in PLACE_KEYED else None
        if b:
            s, w, n, e = b
            off = abs((float(lon) - (w + e) / 2 + 180.0) % 360.0 - 180.0)       # (across the antimeridian too)
            if lat + dlat < s or lat - dlat > n or off > (e - w) / 2 + dlon:
                continue
        out.append(name)
    return out


def box_reach_deg(*metres):
    """place_chain's reach of a picture in an anchor's frame: its coordinates (m from the anchor), the largest twice (a
    corner is at most 1.42 of it away)."""
    return 2.0 * max(abs(float(m)) for m in metres) / 111000.0


# The US federal sources have no bounds (their coverage probes find where they have data); for the world map's
# credits their area is the US: (s, w, n, e), the lower 48 for NAIP, with Alaska and Hawaii for USGS
US_CREDIT_BOXES = {"naip": (24.0, -125.0, 50.0, -66.0), "naipusda": (24.0, -125.0, 50.0, -66.0),
                   "usgs": (18.0, -180.0, 72.0, -65.0)}


def range_in_bounds(src, z, tx0, tx1, ty0, ty1):
    """Any tile of the range (z; tx0..tx1, ty0..ty1, inclusive) overlaps src.bounds."""
    if not src.bounds:
        return True
    s, w, n, e = src.bounds
    k = 2 ** z
    lon0, lon1 = tx0 / k * 360 - 180, (tx1 + 1) / k * 360 - 180
    lat1 = math.degrees(dmath.atan(dmath.sinh(math.pi * (1 - 2 * ty0 / k))))
    lat0 = math.degrees(dmath.atan(dmath.sinh(math.pi * (1 - 2 * (ty1 + 1) / k))))
    return lon1 > w and lon0 < e and lat1 > s and lat0 < n


def _under(pz, px, py, z):
    """(x0, x1, y0, y1) of the zoom-z tiles under tile (pz, px, py), or its ancestor at z when z < pz."""
    if z >= pz:
        s = z - pz
        return px << s, ((px + 1) << s) - 1, py << s, ((py + 1) << s) - 1
    s = pz - z
    return px >> s, px >> s, py >> s, py >> s


def lat_lon_bbox(mb):
    """An EPSG:3857 extent (minx, miny, maxx, maxy) as WMS 1.3.0's EPSG:4326 BBOX: "south,west,north,east" (latitude
    first). The source draws it in plate carree: over an export parent (~1 km) its rows are within ~1e-4 of the
    tile's Mercator rows (a fraction of a pixel)."""
    x0, y0, x1, y1 = mb
    lon = lambda x: math.degrees(x / R_MERC)                                            # noqa: E731
    lat = lambda y: math.degrees(2.0 * dmath.atan(dmath.exp(y / R_MERC)) - math.pi / 2)  # noqa: E731
    return f"{lat(y0):.7f},{lon(x0):.7f},{lat(y1):.7f},{lon(x1):.7f}"


def mercator_bbox(z, x, y):
    """EPSG:3857 extent (minx, miny, maxx, maxy) of XYZ tile (z, x, y)."""
    size = EARTH_CIRC / 2 ** z
    x0, y1 = -EARTH_CIRC / 2 + x * size, EARTH_CIRC / 2 - y * size
    return x0, y1 - size, x0 + size, y1


def export_format(url):
    """The image format (PIL's name) an export source's URL asks for: PNG for the DGT's, JPEG for every other."""
    u = url.lower()
    return "PNG" if "image/png" in u or "format=png" in u else "JPEG"


def _open_export(body, fmt, want, what):
    """An export answer (bytes) as an RGB image, after its header is checked: the format asked for (fmt), and no side
    past EXPORT_MAX_SIDE times the size asked for (want px), before any pixel is decoded; ImageryError otherwise."""
    try:
        im = Image.open(io.BytesIO(body))       # (lazy: the header only)
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise ImageryError(f"undecodable {what}: {e}") from None
    if im.format != fmt:
        raise ImageryError(f"{what}: {im.format} where {fmt} was asked")
    w, h = im.size
    if not (0 < w <= want * EXPORT_MAX_SIDE and 0 < h <= want * EXPORT_MAX_SIDE):
        raise ImageryError(f"{what}: {w}x{h} px where {want} px was asked")
    try:
        return im.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise ImageryError(f"undecodable {what}: {e}") from None


def margin_bbox(mb, size, m):
    """An EPSG:3857 extent (minx, miny, maxx, maxy) drawn at size px, widened by m px to the west and the north: the
    box of a (size + m)² request whose bottom-right size² px are mb's (Source.margin)."""
    x0, y0, x1, y1 = mb
    d = (x1 - x0) / size * m
    return x0 - d, y0, x1, y1 + d


def _box_any(a, k):
    """For each element of the bool image a: is it inside some k x k window of a that is all True? Pure."""
    h, w = a.shape
    if h < k or w < k:
        return np.zeros_like(a)
    s = np.zeros((h + 1, w + 1), np.int32)
    s[1:, 1:] = a.cumsum(0).cumsum(1)
    full = (s[k:, k:] - s[:-k, k:] - s[k:, :-k] + s[:-k, :-k]) == k * k      # window starts, (h-k+1, w-k+1)
    f = np.zeros((h, w), bool)
    f[:h - k + 1, :w - k + 1] = full
    # a texel (i, j) is covered when a full window starts within [i-k+1, i] x [j-k+1, j]: the starts grown down-right
    g = np.zeros((h + 1, w + 1), np.int32)
    g[1:, 1:] = f.cumsum(0).cumsum(1)
    i0, i1 = np.clip(np.arange(h) - k + 1, 0, h), np.arange(h) + 1
    j0, j1 = np.clip(np.arange(w) - k + 1, 0, w), np.arange(w) + 1
    return (g[np.ix_(i1, j1)] - g[np.ix_(i0, j1)] - g[np.ix_(i1, j0)] + g[np.ix_(i0, j0)]) > 0


def _dilate(m, e):
    """m grown by e texels each way (a (2e+1)-square window). Pure."""
    h, w = m.shape
    s = np.zeros((h + 1, w + 1), np.int32)
    s[1:, 1:] = m.cumsum(0).cumsum(1)
    i0, i1 = np.clip(np.arange(h) - e, 0, h), np.clip(np.arange(h) + e + 1, 0, h)
    j0, j1 = np.clip(np.arange(w) - e, 0, w), np.clip(np.arange(w) + e + 1, 0, w)
    return (s[np.ix_(i1, j1)] - s[np.ix_(i0, j1)] - s[np.ix_(i1, j0)] + s[np.ix_(i0, j0)]) > 0


def nodata_mask(rgb):
    """The texels of a source tile outside its data: in a NODATA_BLOCK square all black (NODATA_MAX), and NODATA_EDGE
    round it; None when there are none. A regional photo stops mid-tile with black past its edge (New Jersey's over
    Manhattan drew black streets and blocks: GitHub #251); a whole tile mostly black was caught (NODATA_SHARE, export
    sources), a black part of one was not. A deep shadow is rarely a whole square of pure black. Pure."""
    return _tile_masks().imagery_holes(np.ascontiguousarray(rgb), NODATA_MAX, NODATA_BLOCK, NODATA_EDGE)


@dataclass(frozen=True)
class Tile:
    """A decoded source tile: RGB uint8 [256, 256, 3], and whether it is one colour (blank)."""
    rgb: np.ndarray
    uniform: bool


def as_tile(rgb):
    return Tile(rgb, is_uniform(rgb))


QUICK_OVERZOOM = 4          # levels up a quick render looks for the same source's tile on disk (Imagery._quick_ancestor)


def _overzoom(a, key, d):
    """Tile key's part of its d-levels-up ancestor tile a, enlarged to a whole tile (bilinear)."""
    _, _, x, y = key
    n = TILE >> d
    ox, oy = (x & ((1 << d) - 1)) * n, (y & ((1 << d) - 1)) * n
    part = np.ascontiguousarray(a.rgb[oy:oy + n, ox:ox + n])
    return Tile(np.asarray(Image.fromarray(part).resize((TILE, TILE), Image.BILINEAR)), a.uniform)


# The finished pyramid (geotiles phase 3a, .claude/work/geotiles_plan.md): every source tile once de-shadowed,
# colour-matched and tone-mapped (Imagery.finished), kept on disk under <cache>/imagery/fin<FIN_VERSION>-<settings>/
# <source>/z/x/y.bnf, so a far tile's texture or a block's photo for any anchor is a warp of these (PhotoCanvas.warp)
# and a rebase or a teleport back renders none of it again.
FIN_VERSION = 1             # bump: every finished tile is made again (its directory holds it)
FIN_MAGIC = b"BNF1"
FIN_QUALITY = 95            # its JPEG (4:4:4): ~44 KB a tile, PSNR ~50 dB to the finished pixels, 0.6 ms to decode
MEM_FINISHED_MB = 160       # finished tiles kept in memory as their JPEGs (~44 KB; a rebase's far field ~2000 of them)
MEM_DECODED = 384           # ... and the most recent ones decoded too (192 KB each: neighbouring textures share tiles)


@dataclass
class Finished:
    """A source tile as the textures sample it (Imagery.finished), de-shadowed, colour-matched and tone-mapped. data:
    its JPEG as kept on disk (bytes: PhotoCanvas.warp decodes it, so a texture is the same from memory or disk),
    or its RGB (256, 256, 3) uint8 (a uniform tile, or one not kept); relit: by --deshadow (its texels count as
    such); uniform: one colour (a later source fills it); hole: its nodata texels (nodata_mask, None: none), left out
    where a later source can fill them; cm: the colour match changed it; wait: the corrections not applied because
    their region was not ready, (("ds" | "cm", (rx, ry)), ...): it is made again once one is (Imagery._fresh)."""
    data: object
    relit: bool
    uniform: bool
    hole: object = None
    cm: bool = False
    wait: tuple = ()

    @property
    def is_jpeg(self):
        return isinstance(self.data, bytes)

    def for_mosaic(self, last):
        """(data, alpha, hole) for PhotoCanvas.warp: the nodata texels left out for a source that is not the chain's
        last (the next one fills them); a relit tile's alpha 254 (counted as relit)."""
        return self.data, 254 if self.relit else 255, (None if last else self.hole)

    def nbytes(self):
        return (len(self.data) if isinstance(self.data, bytes) else self.data.nbytes) + \
            (self.hole.nbytes if self.hole is not None else 0) + 200

# render(pending=) entries: a colour-match region is (rx, ry); a de-shadow region still to come is
# (DS_PENDING, rx, ry) (both z12, so the tag keeps them apart; earthd asks the matching object)
DS_PENDING = "ds"
# A texture rendered quick (Imagery.quick: the 3D map) without some sources' tiles that were not on disk yet: its
# pending token (IMG_PENDING, batch id) until their background download is done (fetch_later, img_status)
IMG_PENDING = "img"
LATER_WORKERS = 6           # fetch_later's batches downloading at once


@dataclass
class FarPhoto:
    """A completed source composite waiting for the far geometry, which builds concurrently."""
    pixels: object
    grade: object

    def shade(self, rock, snow=None):
        """snow: the texture's earthfast.SnowLook (snowcover.look_from_rock; winter on), applied last."""
        if snow is None:
            fast.require(559, "finish_far_photo")
            return fast._ef.finish_far_photo(self.pixels, self.grade, rock, None)
        fast.require(625, "finish_far_photo snow")
        return fast._ef.finish_far_photo(self.pixels, self.grade, rock, None, snow=snow)

    def write(self, path, rock, srgb, paint=None, snow=None):
        fast.require(563 if snow is None else 625, "finish_far_photo")
        tmp = staging.tmp_for(path)
        kw = {} if snow is None else {"snow": snow}
        size = fast._ef.finish_far_photo(self.pixels, self.grade, rock, (_TO_LIN, MIP_SHARPEN, srgb), path=tmp,
                                         paint=paint, **kw)
        staging.replace(tmp, path)
        return size


def require_warm_policy():
    fast.require(742, "background imagery")
    fast.require_abi("WARM_POLICY_ABI", 1, "background imagery")
    if not all(callable(getattr(fast._ef, name, None))
               for name in ("warm_order", "warm_evict", "warm_failure", "warm_not_before")):
        raise fast.NativeMissing(f"Missing background imagery scheduler. {fast.REBUILD}")


class Imagery:
    disk = cachemod.NONE    # the server's cache.Cache (last use per file, the size cap); set by earthd
    # strict: a source that fails (offline: its tile not on disk) fails the render instead of the next source
    # standing in, so a far-tile worker's texture (blockworker.far_tile, from the disk alone) is the one the server
    # would render, or none (the server renders it)
    strict = False
    # finished_only: the finished tiles on disk alone (their directories the server's, _fin_sigs preset: its de-shadow
    # and colour match applied): one missing, or with a correction still to come, fails the render (ImageryError) and
    # nothing is made from a raw tile here (that would be the uncorrected picture, kept under the server's names).
    # A far-tile worker's texture with the analyses on (blockworker._imagery, tex["fin"])
    finished_only = False

    def __init__(self, cache_dir, chain=DEFAULT_CHAIN, fetch_workers=FETCH_WORKERS, mem_tiles=None,
                 tone=1.0, deshadow=None, colormatch=None, fetcher=None, leaf_on=True, season_mode="off"):
        """deshadow: an optional deshadow.Deshadow (--deshadow lambert|full): _mosaic relights its
        source's tiles; None = the imagery as served (byte-identical textures).
        colormatch: an optional colormatch.ColorMatch (--colormatch s2): _mosaic removes the colour
        seams of its source's tiles, after the relight and before the tone curve; None = off.
        fetcher: the server's netfetch.Fetcher (shared limits); None = one of its own.
        leaf_on: leaf-off sources' vegetation takes the summer reference's colour (season.leaf_on).
        season_mode: the season grade of every texture (season.amounts_for: "auto" = today's, "fall", "off")."""
        require_warm_policy()
        self.cache_dir = cache_dir
        self.chain = tuple(SOURCES[s] if isinstance(s, str) else s for s in chain)
        self.fetcher = fetcher if fetcher is not None else netfetch.Fetcher()
        self.fetcher.register_chain("imagery", [s.url for s in self.chain])
        self.pool = HostPools(min(fetch_workers, FETCH_WORKERS), "img-fetch")
        # urgent(): the player's block's photo, fetched on threads of its own as netfetch "urgent" (ahead of the far
        # field's demand: a teleport's first block waited 37 s behind it with EOX at its budget, GitHub #116)
        self.urgent_pool = ThreadPoolExecutor(URGENT_WORKERS, thread_name_prefix="img-urgent")
        self._caller = threading.local()
        self.quick_all = False          # (a far-tile worker's quick render: blockworker.far_tile tex["quick"])
        self._later = {}                # fetch_later: batch id -> None (downloading) / True (done)
        self._later_seq = 0
        self._later_pool = None
        self._img_listeners = []
        self.mem_tiles = MEM_TILES if mem_tiles is None else mem_tiles
        self.leaf_on = leaf_on
        self.season_mode = season_mode
        self.lut = tone_lut(tone)
        self.deshadow = deshadow
        if deshadow is not None:
            deshadow.bind(self)
            self.lut_ds = tone_lut(tone, deshadow.tone_lift)    # texels of relit source tiles
        self.colormatch = colormatch
        if colormatch is not None:
            colormatch.bind(self)
        self.mem_finished = MEM_FINISHED_MB * 1_000_000      # (bytes)
        self._fin = OrderedDict()           # (source, z, x, y) -> Finished (finished())
        self._fin_bytes = 0
        self._fin_rgb = OrderedDict()       # (source, z, x, y) -> (its Finished, its JPEG decoded): MEM_DECODED
        self._fin_busy = {}                 # (source, z, x, y) -> Event: a thread is finishing it
        self._fin_sigs = {}                 # source name -> its finished tiles' settings hash (_fin_sig)
        self._lru = OrderedDict()           # (source, z, x, y) -> Tile, or None (404)
        self._export_locks = {}             # export parent -> its fetch lock (_download_export)
        self._rock_near = (None, [])        # rock_keys' last answer
        self._photo_ok, self._photo_bad = {}, set()     # photo_settled: key -> the file read whole; damaged once
        self._photo_lock = threading.Lock()             # ... held to drop a damaged one
        self._rock_again = 0.0              # warm(): an unchanged list of rock photos is looked at again then
        self._warm_want = []                # warm(): lazy tiles ahead of the player, nearest first
        self._warm_cv = threading.Condition()
        self._warm_thread = None
        self._closed = False                # close(): the warm thread returns
        self._fetch_closed = False          # under _lock, before any queued fetch is cancelled
        self._far_order = None              # cached tag order, invalidated on insertion or priority change
        self._far_warm = {}                 # far_warm(): tag -> (priority, frame, x0, y0, size, px, done callback)
        self._far_keys = {}                 # ... tag -> (its item, its lazy keys, [any fetched]) (the warm thread's)
        self._warm_failed = OrderedDict()   # warm thread: key -> (failures, not asked before: monotonic s)
        self._damaged_wait = {}             # export parent with a damaged photo -> not rendered before (monotonic s)
        self._warm_host_wait = {}           # ... source name -> not asked before (its host down / no prefetch now)
        self._inflight = {}
        self._lock = threading.RLock()     # RLock: a done future's callback runs at once
        self._sharp = {}                    # sharp_zoom: (lat, lon) ~5 km square -> zoom
        self._local = threading.local()     # per fetch thread: the kind of the request being loaded
        self.stats = {}                     # counters ("usgs:net", "eox2016:404", ...), and fetch times
        self.fetch_ms = []                  # network fetch latencies (ms), for the log / measurements

    def clear_memory(self):
        """Release source pixels and finished textures, keeping their disk files and in-flight work."""
        with self._lock:
            self._lru.clear()
            self._fin.clear()
            self._fin_rgb.clear()
            self._fin_bytes = 0

    def attribution(self):
        """Attribution line for the sources in use (with --colormatch, its reference layers too:
        their data shape the USGS colours even where they are not in the chain)."""
        names = [s.name for s in self.chain]
        extra = [SOURCES[n] for n in getattr(self.colormatch, "refs", ()) if n not in names]
        if names == list(DEFAULT_CHAIN) and not extra:
            return ATTRIBUTION
        return _attribution(list(self.chain) + extra)

    def aerial(self):
        """The process's coverage of the 1 m aerial packs (aerialpacks.Coverage; their files kept under this cache): the
        chain's coverage source's base (its url up to /g{g}/)."""
        src = next((s for s in self.chain if s.coverage), SOURCES["bngaer"])
        return aerialpacksmod.coverage(self.fetcher, src.url.split("/g{g}/", 1)[0],
                                       os.path.join(self.cache_dir, src.name, "_cov"))

    def _pack_covers(self, z, x, y, wait=0.0):
        """Does a coverage source of the chain hold tile (z, x, y) (its zoom capped at the source's)? Only what is known
        now unless `wait` (s: a background thread): the lazy sources' exports are not fetched where its packs draw the
        place."""
        for src in self.chain:
            if not src.coverage:
                continue
            zz = min(z, src.max_zoom)
            if zz < src.min_zoom:
                continue
            st = self.aerial().tile_state(zz, x >> (z - zz), y >> (z - zz), wait)
            if st is not None and st[0] == 1:
                return True
        return False

    def credits_by_area(self):
        """[[attribution, w, s, e, n] or [attribution]] per source in use (a box: the source covers only that
        area), for the world map to credit what its view shows (2026-10-15: the map listed 31 regional services
        over Paris)."""
        names = [s.name for s in self.chain]
        extra = [SOURCES[n] for n in getattr(self.colormatch, "refs", ()) if n not in names]
        out = []
        for src in list(self.chain) + extra:
            if src.store:               # (bngs2fine: bngs2's credit, listed once)
                continue
            box = src.bounds or US_CREDIT_BOXES.get(src.name)
            if box:
                s_, w_, n_, e_ = box
                out.append([src.attribution, w_, s_, e_, n_])
            else:
                out.append([src.attribution])
        return out

    def _count(self, what):
        with self._lock:
            self.stats[what] = self.stats.get(what, 0) + 1

    def stats_snapshot(self):
        with self._lock:
            return dict(self.stats)

    # --- raw tiles -------------------------------------------------------------------------
    def summary(self):
        """Counters and network fetch latency (median / p95 ms), for the log."""
        with self._lock:
            ms = sorted(self.fetch_ms)
            st = dict(sorted(self.stats.items()))
        lat = f"fetch {ms[len(ms) // 2]:.0f}/{ms[int(len(ms) * 0.95)]:.0f} ms (median/p95, n={len(ms)})" if ms else "no fetches"
        extra = [o.summary() for o in (self.deshadow, self.colormatch) if o is not None]
        return "; ".join([lat, str(st)] + extra)

    def _paths(self, src, z, x, y):
        d = os.path.join(self.cache_dir, store_of(src), str(z), str(x))
        return os.path.join(d, f"{y}.jpg"), os.path.join(d, f"{y}.404")

    def _discard(self, src, z, x, y):
        try:
            os.remove(self._paths(src, z, x, y)[0])
        except OSError:
            pass
        self.disk.forget(self._paths(src, z, x, y)[0])

    def _download(self, src, z, x, y):
        """Raw tile bytes from the disk cache or the network; None for a (remembered) 404."""
        path, miss = self._paths(src, z, x, y)
        data = self.disk.read(path)             # None: not cached (or evicted a moment ago)
        if data is not None:
            self._count(src.name + ":disk")
            return data
        if src.export:
            return self._download_export(src, z, x, y)
        if src.pack:
            return self._download_pack(src, z, x, y)
        url = src.url.format(z=z, x=x, y=y, ty=(1 << z) - 1 - y)     # {ty}: a TMS cache's flipped row
        if self.fetcher.miss_alive(miss, url):
            return None
        kind = getattr(self._local, "kind", "demand")
        try:
            r = self.fetcher.get(url, kind=kind)
        except netfetch.NotFound:               # outside the source's coverage
            missindex.record(miss, self.disk)   # (again: its time starts the miss TTL)
            self._count(src.name + ":404")
            return None
        except netfetch.FetchError as e:
            deferred = kind not in ("demand", "urgent") and isinstance(e, _DEFERRED)
            self._count(src.name + (":deferred" if deferred else ":skipped" if isinstance(e, netfetch.HostUnavailable)
                                    else ":error"))
            raise ImageryError(f"imagery fetch failed: {url}: {e}", deferred,
                               unavailable=isinstance(e, netfetch.HostUnavailable)) from None
        data = r.body
        with self._lock:
            self.fetch_ms.append(r.elapsed * 1000)
            del self.fetch_ms[:-2000]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{threading.get_ident()}.tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        staging.replace_cached(tmp, path)
        self.disk.wrote(path, len(data))
        missindex.clear(miss, self.disk)        # an expired miss: the source has data there now
        self._count(src.name + ":net")
        return data

    def _download_pack(self, src, z, x, y):
        """A pack source's tile: its pack (tilepack.py) fetched as one request and every tile in it written to disk (a
        missing one as a 404 marker), one fetch per pack at a time; None if there is no tile there."""
        (pz, px, py), _ = tilepackmod.pack_of(z, x, y, src.pack)
        key = (store_of(src), pz, px, py, "pack")
        with self._lock:
            lock = self._export_locks.setdefault(key, threading.Lock())
        with lock:
            path, miss = self._paths(src, z, x, y)
            data = self.disk.read(path)         # (another tile of the pack fetched it meanwhile)
            if data is not None:
                self._count(src.name + ":disk")
                return data
            if src.coverage:                    # (not listed: nothing to ask; its cell asked to be built)
                st = self.aerial().state(pz, px, py, wait=aerialpacksmod.COV_WAIT_S)
                if st is None or st[0] != 1:
                    if st is not None and st[0] == 0:
                        self.aerial().ask_build(pz, px, py)
                    self._count(src.name + (":unknown" if st is None else ":uncovered"))
                    return None
                url = src.url.format(g=st[1], z=pz, px=px, py=py)
            else:
                url = src.url.format(z=pz, px=px, py=py)
            if self.fetcher.miss_alive(miss, url):
                return None
            kind = getattr(self._local, "kind", "demand")
            try:
                r = self.fetcher.get(url, kind=kind)
            except netfetch.NotFound:           # no pack there (open sea, outside it): every tile of it a miss
                missindex.record([self._paths(src, *tilepackmod.tile_at(pz, px, py, src.pack, i))[1]
                                  for i in range(dnp.sq(1 << src.pack))], self.disk)
                self._count(src.name + ":404")
                return None
            except netfetch.FetchError as e:
                deferred = kind not in ("demand", "urgent") and isinstance(e, _DEFERRED)
                self._count(src.name + (":deferred" if deferred else ":skipped" if isinstance(e, netfetch.HostUnavailable)
                                        else ":error"))
                raise ImageryError(f"imagery fetch failed: {url}: {e}", deferred,
                                   unavailable=isinstance(e, netfetch.HostUnavailable)) from None
            try:
                _, _, _, k, tiles = tilepackmod.parse(r.body)
            except tilepackmod.PackError as e:
                raise ImageryError(f"bad {src.name} pack {url}: {e}") from None
            with self._lock:
                self.fetch_ms.append(r.elapsed * 1000)
                del self.fetch_ms[:-2000]
            out = None
            misses = []
            for i in range(dnp.sq(1 << k)):
                tz, tx, ty = tilepackmod.tile_at(pz, px, py, k, i)
                tp, mm = self._paths(src, tz, tx, ty)
                b = tiles.get(i)
                if b is None:
                    misses.append(mm)
                    continue
                os.makedirs(os.path.dirname(tp), exist_ok=True)
                tmp = f"{tp}.{threading.get_ident()}.tmp"
                with open(tmp, "wb") as f:
                    f.write(b)
                staging.replace_cached(tmp, tp)
                self.disk.wrote(tp, len(b))
                if (tx, ty) == (x, y):
                    out = b
            if misses:
                missindex.record(misses, self.disk)
            self._count(src.name + ":net")
            return out

    def _download_export(self, src, z, x, y):
        """An export source's tile: its parent (src.export levels up) fetched as one image and split into
        its children on disk (one fetch per parent at a time); None if the host has no image there."""
        k = src.export
        parent = (src.name, z - k, x >> k, y >> k)
        with self._lock:
            lock = self._export_locks.setdefault(parent, threading.Lock())
        with lock:
            path, miss = self._paths(src, z, x, y)
            data = self.disk.read(path)         # a sibling's fetch wrote it meanwhile
            if data is not None:
                self._count(src.name + ":disk")
                return data
            mb = mercator_bbox(z - k, x >> k, y >> k)
            if src.url == bcorthomod.URL:
                return self._render_bcortho(src, z, x, y, mb)
            if src.url == nzorthomod.URL:
                return self._render_nzortho(src, z, x, y, mb)
            m = src.margin
            if m:                               # (the mark lands in the strip cut off below)
                mb = margin_bbox(mb, TILE << k, m)
            url = src.url.format(bbox=",".join(f"{v:.3f}" for v in mb), bbox4326=lat_lon_bbox(mb),
                                 size=(TILE << k) + m)
            if self.fetcher.miss_alive(miss, url):
                return None
            kind = getattr(self._local, "kind", "demand")
            try:
                r = self.fetcher.get(url, kind=kind, max_bytes=EXPORT_MAX_BYTES)
            except netfetch.NotFound:
                missindex.record(miss, self.disk)
                self._count(src.name + ":404")
                return None
            except netfetch.FetchError as e:
                deferred = kind not in ("demand", "urgent") and isinstance(e, _DEFERRED)
                self._count(src.name + (":deferred" if deferred else ":skipped" if isinstance(e, netfetch.HostUnavailable)
                                        else ":error"))
                raise ImageryError(f"imagery fetch failed: {url}: {e}", deferred,
                               unavailable=isinstance(e, netfetch.HostUnavailable)) from None
            with self._lock:
                self.fetch_ms.append(r.elapsed * 1000)
                del self.fetch_ms[:-2000]
            im = _open_export(r.body, export_format(src.url), (TILE << k) + m, f"{src.name} image {parent}")
            if m:
                if im.size != ((TILE << k) + m, (TILE << k) + m):
                    im = im.resize(((TILE << k) + m, (TILE << k) + m), Image.BILINEAR)
                im = im.crop((m, m, m + (TILE << k), m + (TILE << k)))
            if im.size != (TILE << k, TILE << k):
                im = im.resize((TILE << k, TILE << k), Image.BILINEAR)
            out = self._split_export(src, z, x, y, np.asarray(im))
            self._count(src.name + ":net")
            return out

    def _render_bcortho(self, src, z, x, y, mb):
        """The bcortho source's export parent rendered from the LidarBC orthophotos (bcortho.py) instead of fetched,
        split like an export's (texels it has no photo for are black: the next source fills those tiles)."""
        return self._render_photos(src, z, x, y, mb, "_bcortho", "bcortho-src", bcorthomod.BCOrtho)

    def _render_nzortho(self, src, z, x, y, mb):
        """The nzortho source's export parent rendered from LINZ's aerial photos (nzortho.py): as _render_bcortho."""
        return self._render_photos(src, z, x, y, mb, "_nzortho", "nzortho-src", nzorthomod.NZOrtho, by_kind=True)

    def _render_photos(self, src, z, x, y, mb, attr, folder, factory, by_kind=False):
        """by_kind: its render takes the request's kind (netfetch), so a download ahead gives way to the photos round the
        car."""
        k = src.export
        parent = (src.name, z - k, x >> k, y >> k)
        if time.monotonic() < self._damaged_wait.get(parent, 0.0):      # (its good tiles are written already)
            raise ImageryError(f"imagery render failed: {src.name} {z}/{x}/{y}: a damaged photo", damaged=True)
        bo = getattr(self, attr, None)
        if bo is None:
            with self._lock:
                bo = getattr(self, attr, None)
                if bo is None:
                    root = os.path.dirname(os.path.abspath(self.cache_dir))     # <cache>/imagery -> <cache>
                    bo = factory(os.path.join(root, "imagery", folder), self.fetcher)
                    setattr(self, attr, bo)
        path, miss = self._paths(src, z, x, y)
        kind = getattr(self._local, "kind", "demand")
        bad = None
        try:
            rgb, ok = bo.render(mb, TILE << k, kind=kind) if by_kind else bo.render(mb, TILE << k)
        except nzorthomod.Damaged as e:
            rgb, ok, bad = e.rgb, e.ok, e.bad
            self._damaged_wait[parent] = time.monotonic() + WARM_RETRY_S[-1]
        except (netfetch.FetchError, rangeread.RangeError) as e:        # (a bad range answer too: the next source stands in)
            deferred = kind not in ("demand", "urgent") and isinstance(e, _DEFERRED)
            down = isinstance(e, netfetch.HostUnavailable)
            self._count(src.name + (":deferred" if deferred else ":skipped" if down else ":error"))
            raise ImageryError(f"imagery render failed: {src.name} {z}/{x}/{y}: {e}", deferred, unavailable=down) from None
        if rgb is None:
            missindex.record(miss, self.disk)
            self._count(src.name + ":404")
            return None
        rgb = np.where(ok[..., None], rgb, 0).astype(np.uint8)          # (the export's black: outside the photos)
        out = self._split_export(src, z, x, y, rgb, bad)
        if bad is not None and out is None and not self.on_disk_or_missing((src, z, x, y)):
            self._count(src.name + ":error")
            raise ImageryError(f"imagery render failed: {src.name} {z}/{x}/{y}: a damaged photo", damaged=True)
        self._count(src.name + ":net")
        return out

    def _split_export(self, src, z, x, y, a, bad=None):
        """An export parent's image a ((TILE << export)² RGB) written as its children's tiles; tile (x, y)'s bytes, or
        None when it is outside the data (a miss remembered: missindex). bad: the texels a damaged file left without
        photo: a tile with any is neither written nor remembered as missing, nor is the last one (_warm_done: the
        parent is asked for again)."""
        k = src.export
        out = None
        misses = []
        for j in range(1 << k):
            for i in range(1 << k):
                cx, cy = ((x >> k) << k) + i, ((y >> k) << k) + j
                cpath, cmiss = self._paths(src, z, cx, cy)
                child = a[j * TILE:(j + 1) * TILE, i * TILE:(i + 1) * TILE]
                if bad is not None and (i == j == (1 << k) - 1
                                        or bad[j * TILE:(j + 1) * TILE, i * TILE:(i + 1) * TILE].any()):
                    continue
                if (child.max(axis=2) <= NODATA_MAX).mean() > NODATA_SHARE or (
                        src.nodata == "white" and (child.min(axis=2) >= NODATA_WHITE_MIN).mean() > NODATA_WHITE_SHARE):
                    # outside the flights (the image is black there): missing, the next source fills it
                    misses.append(cmiss)
                    continue
                if misses and i == j == (1 << k) - 1:
                    # (the last child goes in last: _warm_done reads it as the whole parent done)
                    missindex.record(misses, self.disk)
                    misses = []
                buf = io.BytesIO()
                Image.fromarray(child).save(buf, "JPEG", quality=92)
                b = buf.getvalue()
                os.makedirs(os.path.dirname(cpath), exist_ok=True)
                tmp = f"{cpath}.{threading.get_ident()}.tmp"
                with open(tmp, "wb") as f:
                    f.write(b)
                staging.replace_cached(tmp, cpath)
                self.disk.wrote(cpath, len(b))
                if (cx, cy) == (x, y):
                    out = b
        if misses:
            missindex.record(misses, self.disk)
        return out

    def raw(self, src, z, x, y, kind="demand"):
        """A source tile's bytes as served (disk cache, else the network; in the calling thread), None where the
        source has none (404). Also for sources outside the chain (the world map's EOX map / labels layers,
        maptiles.LAYER_SOURCES). Raises ImageryError when the fetch failed."""
        self._local.kind = kind
        try:
            return self._download(src, z, x, y)
        finally:
            self._local.kind = "demand"

    def predownload_sources(self, pz, px, py, zw, fetch_probes=True, excluded=None, without=()):
        """A saved area's square (areas.py): per source of the chain in order, (src, [(src, z, x, y)]) of the tiles a
        render at zoom zw would ask for under tile (pz, px, py): its zoom capped at the source's, inside its bounds.
        Sources whose host takes no pre-download (the regional services) are left out (their names added to
        `excluded`), and a source whose coverage probe says it has nothing there (fetch_probes: the probe fetched as
        "predownload"; else only a probe known on disk). Lazy sources (NAIP, Maryland's 6-inch photos: only warm()
        fetches them while driving) are in: a render uses their tiles once they are on disk; one request of an export
        source writes 4 ** export tiles (raw: _download_export). The caller fetches a source's tiles and stops at the
        first that had any. without: names of sources left out (a place saved before they joined the chain)."""
        plat = math.degrees(dmath.atan(dmath.sinh(math.pi * (1 - 2 * (py + 0.5) / 2 ** pz))))
        for src in self.chain:
            mz, mv = zoom_caps(src, plat)
            if src.name in without or not view_ok(src, zw, mz, mv):
                continue
            z = min(zw, mz)
            p = self.fetcher.policy(netfetch.host_of(src.url))
            if z < src.min_zoom:
                continue
            if p is None or p.interactive_only or not p.offline_ok:
                if excluded is not None and range_in_bounds(src, z, *_under(pz, px, py, z)):
                    excluded.add(src.name)
                continue
            x0, x1, y0, y1 = _under(pz, px, py, z)
            if not range_in_bounds(src, z, x0, x1, y0, y1):
                continue
            keys = [(src, z, x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1) if in_bounds(src, z, x, y)]
            if not keys:
                continue
            probe = self._probe_key(keys[0])
            if probe is not None and _under(pz, px, py, probe[1])[0] == _under(pz, px, py, probe[1])[1]:
                if fetch_probes:
                    got = self.tiles([probe], kind="predownload").get(probe)
                    if not self._covered(got):
                        continue
                elif missindex.known(self._paths(*probe)[1]):
                    continue
            yield src, keys

    def predownload_cost(self, src, keys):
        """(tiles, requests, bytes downloaded, bytes kept) of fetching a source's tiles keys (none on disk) ahead, where
        it is not one small file per request: LINZ's photos (nzortho.py), rendered from blocks that are kept too, the
        places without a flight left out. None: any other source."""
        if src.url != nzorthomod.URL:
            return None
        k = src.export
        index = self._nzindex = getattr(self, "_nzindex", None) or nzorthomod.NZOrtho(None, None)
        have = {}
        for _, z, x, y in keys:
            p = (z - k, x >> k, y >> k)
            have[p] = have.get(p, 0) + 1
        have = {p: n for p, n in have.items() if index.covers(mercator_bbox(*p))}
        tiles, raw = sum(have.values()), len(have) * nzorthomod.PARENT_BYTES
        return tiles, len(have) * nzorthomod.PARENT_REQUESTS, raw, raw + tiles * nzorthomod.TILE_BYTES

    def sharp_zoom(self, lat, lon, reach=None):
        """The finest zoom the chain's photos hold at (lat, lon): the most of its sources' whose coverage there is known
        (their probes on hand: NAIP's z17 in the US (lazy: FAR_LAZY, far_warm fetches them), USGS's z16, a regional
        service's z17; Sentinel-2's z14 everywhere), SHARP_FALLBACK_ZOOM while a probe is unknown (its fetch started). Kept
        per ~5 km square once known (farpvs.UP_ON: a far tile is never made finer than this). reach: the finest zoom
        the caller's texture can come to (a far tile at farpvs.UP_PX_MAX): a source that only draws finer zooms (a
        regional tile cache's REGIONAL_XYZ_MIN_ZOOM) can never draw it, its coverage there is not probed (its box
        stands in: the same answer where it covers; outside its data but in its box a texture there may come out larger,
        its photos the next source's enlarged; 142-154 of IGN's z12 probes a cold French teleport were for tiles out to
        300 km, ~6 % of its requests). BNGE_SHARP_PROBE_ALL=1: probed as before."""
        if reach is not None and SHARP_PROBE_ALL:
            reach = None
        k = (round(lat * 20), round(lon * 20)) if reach is None else (round(lat * 20), round(lon * 20), int(reach))
        got = self._sharp.get(k)
        if got is not None:
            return got
        best, unknown = None, False
        with self._lock:
            for src in self.chain:
                if (src.lazy and not FAR_LAZY) or src.enlarge_only:     # (the same tiles' first place counts)
                    continue
                z = min(zoom_caps(src, lat))
                if z < src.min_zoom or (best is not None and z <= best):
                    continue
                if reach is not None and src.min_zoom > reach and src.bounds:
                    bs, bw, bn, be = src.bounds
                    if bs <= lat <= bn and bw <= lon <= be:
                        best = z
                    continue
                n = 2 ** z
                x = int((lon / 360.0 + 0.5) * n) % n
                y = int(min(n - 1, max(0, (0.5 - dmath.asinh(dmath.tan(math.radians(lat))) / (2 * math.pi)) * n)))
                st = self._probe_status((src, z, x, y))
                if st == "covered":
                    best = z
                elif st == "unknown":
                    unknown = True
        z = best if best is not None else SHARP_FALLBACK_ZOOM
        if not unknown:
            if len(self._sharp) > 20000:
                self._sharp.clear()
            self._sharp[k] = z
        return z

    def on_disk(self, key):
        """A source tile's file is there (no read)."""
        return self._on_disk(key)

    def on_disk_or_missing(self, key):
        """A source tile is on disk or known to be missing there (a remembered 404: missindex)."""
        jpg, miss = self._paths(*key)
        return os.path.exists(jpg) or missindex.known(miss)

    def photo_settled(self, key):
        """on_disk_or_missing for the rock's photo, its file read once: a damaged one is dropped, to be fetched again;
        damaged again, it is remembered as missing (asked for again after the host's miss_ttl). Damaged: its bytes, read
        whole, are no picture. One that cannot be read now (Windows: held by another process or thread; no file handle
        left) is kept and says nothing: False, looked at again later."""
        path, miss = self._paths(*key)
        try:
            stamp = self._photo_stamp(path)
            if stamp is None:
                return missindex.known(miss)
            if self._photo_ok.get(key) == stamp:
                return True
            data = self.disk.read(path)
        except OSError as e:
            log.debug("imagery: %s not readable now: %s", path, e)
            return False
        if data is None:                    # (held, or evicted a moment ago)
            return False
        try:
            with Image.open(io.BytesIO(data)) as im:
                im.convert("RGB")
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            return self._photo_damaged(key, path, miss, stamp)
        self._photo_ok[key] = stamp
        self._photo_bad.discard(key)
        return True

    @staticmethod
    def _photo_stamp(path):
        """Which copy of a file is at path (None: no file)."""
        try:
            st = os.stat(path)
        except FileNotFoundError:
            return None
        return st.st_mtime_ns, st.st_size, st.st_ino

    def _photo_damaged(self, key, path, miss, stamp):
        """photo_settled's answer for the damaged copy `stamp`, dropped: True when it was the second in a row (now
        remembered as missing). Another thread dropped it first, or a new copy is there: nothing is done."""
        with self._photo_lock:
            try:
                if self._photo_stamp(path) != stamp:
                    return False
                os.remove(path)
            except OSError:                 # (held: dropped at a later look)
                return False
            self.disk.forget(path)
            if key not in self._photo_bad:
                self._photo_bad.add(key)
                return False
            self._photo_bad.discard(key)
            missindex.record(miss, self.disk)
            return True

    def _on_disk(self, key):
        src, z, x, y = key
        return os.path.exists(self._paths(src, z, x, y)[0])

    def _load_kind(self, key, kind, why=None):
        """_load(key) in a pool thread, its requests made as `kind` (subclasses override _load(key)); why: the
        submitter's frames (netfetch.NETLOG_STACK, debugging)."""
        self._local.kind = kind
        if why is not None:
            netfetch._why.tag = why
        try:
            return self._load(key)
        finally:
            self._local.kind = "demand"
            if why is not None:
                netfetch._why.tag = None

    def _load(self, key):
        """Decoded tile (Tile), or None if the source has none there."""
        src, z, x, y = key
        data = self._download(src, z, x, y)
        if data is None:
            return None
        try:
            im = Image.open(io.BytesIO(data))
            if im.mode in ("P", "LA", "RGBA"):     # EOX's ocean PNG: paletted with transparency
                im = im.convert("RGBA")
            im = im.convert("RGB")
        except (OSError, ValueError) as e:     # not an image (an error page served as 200?)
            self._discard(src, z, x, y)
            raise ImageryError(f"undecodable {src.name} tile {z}/{x}/{y}: {e}") from None
        if im.size != (TILE, TILE):
            im = im.resize((TILE, TILE), Image.BILINEAR)
        return as_tile(np.asarray(im))

    @staticmethod
    def _probe_key(key):
        """The finest coverage-probe ancestor of a tile, or None (probes chain: the probe's own
        probe is checked when the probe is fetched through tiles())."""
        src, z, x, y = key
        pz = max((p for p in src.probe_zooms if p < z), default=None)
        if pz is None:
            return None
        return (SOURCES[src.probe_source] if src.probe_source else src, pz, x >> (z - pz), y >> (z - pz))

    @staticmethod
    def _covered(probe):
        return probe is not None and not probe.uniform

    def _miss_until(self, key):
        """(unix s) when the remembered "nothing there" of a tile kept in memory as None ends: its miss marker's time
        plus its host's miss_ttl; None when it never ends (no TTL) or nothing on disk says when (kept as before)."""
        src, z, x, y = key
        t = missindex.when(self._paths(src, z, x, y)[1])
        if t is None:
            return None
        ttl = self.fetcher.policy(netfetch.host_of(src.url)).miss_ttl
        return None if ttl is None else t + ttl

    def _lru_fresh(self, key):
        """Is key's memory copy usable (caller holds the lock)? A None (a 404) is not once its miss has expired and
        its host can be asked again: dropped, so the next look fetches it afresh (a probe's "outside" was kept in
        memory for the process's life, and recovered coverage never seen: review of 6cbcfd2b)."""
        if key not in self._lru:
            return False
        if self._lru[key] is not None:
            return True
        src, z, x, y = key
        until = self._miss_until(key)
        if until is None or self.fetcher.wall() < until or \
                self.fetcher.miss_alive(self._paths(src, z, x, y)[1], src.url):
            return True
        del self._lru[key]
        return False

    def _probe_until(self, key):
        """(unix s, or None: never) when the coverage probe that says key's source holds nothing there may say
        otherwise: the expiry of its remembered 404 (_miss_until), or its tile's host cache_ttl from now for a blank
        probe tile (data: None when the host's tiles are kept for good). Caller holds the lock."""
        src, z, x, y = key
        if src.coverage or not in_bounds(*key):
            return None
        psrc = SOURCES[src.probe_source] if src.probe_source else src
        for pz in sorted(p for p in src.probe_zooms if p < z):
            p = (psrc, pz, x >> (z - pz), y >> (z - pz))
            if p in self._lru and not self._covered(self._lru[p]):
                if self._lru[p] is None:
                    return self._miss_until(p)
                ttl = self.fetcher.policy(netfetch.host_of(psrc.url)).cache_ttl
                return None if ttl is None else self.fetcher.wall() + ttl
        return None

    def _probe_status(self, key):
        """'covered' / 'outside' / 'unknown' from the key's coverage probes, coarsest first;
        starts the fetch of the first unknown one (or of one whose remembered 404 has expired: _lru_fresh). Caller
        holds the lock."""
        src, z, x, y = key
        if not in_bounds(*key):
            return "outside"                # (never ask a source about a place outside its area)
        if src.coverage:                    # (its coverage file: fetched in the background while unknown)
            st = self.aerial().tile_state(z, x, y) if src.min_zoom <= z <= src.max_zoom else (3, 0)
            return "unknown" if st is None else "covered" if st[0] == 1 else "outside"
        psrc = SOURCES[src.probe_source] if src.probe_source else src
        for pz in sorted(p for p in src.probe_zooms if p < z):
            p = (psrc, pz, x >> (z - pz), y >> (z - pz))
            if not self._lru_fresh(p):
                self._future(p, "prefetch")
                return "unknown"
            if not self._covered(self._lru[p]):
                return "outside"
        return "covered"

    def _future(self, key, kind="demand", stale=None):
        """The fetch of key (started if needed, or when the one in flight is `stale`, a finished
        fetch whose done callback has not run yet). Caller holds the lock. An urgent one does not wait for a
        fetch queued as another kind: it fetches on the urgent threads."""
        fut = self._inflight.get(key)
        if fut is None or fut is stale or (kind == "urgent" and not getattr(fut, "urgent", False)):
            if self._fetch_closed:
                raise RuntimeError("cannot schedule new futures after shutdown")
            pool = self.urgent_pool if kind == "urgent" else self.pool
            if isinstance(pool, HostPools):
                pool = pool.of(netfetch.host_of(key[0].url))
            why = (f"{kind}:" + netfetch._caller(2)) if netfetch.NETLOG_STACK else None
            fut = self._inflight[key] = pool.submit(self._load_kind, key, kind, why)
            fut.urgent = kind == "urgent"
            fut.add_done_callback(lambda f: self._finish(key, f))
        return fut

    @contextlib.contextmanager
    def urgent(self):
        """Within: this thread's demand fetches go as netfetch "urgent" (the block the player waits on)."""
        prev = getattr(self._caller, "urgent", False)
        self._caller.urgent = True
        try:
            yield
        finally:
            self._caller.urgent = prev

    def _result(self, key, fut, kind):
        """fut's tile; a demand caller that met a dropped prefetch fetches the tile itself (one fetch
        shared by every caller that met the same dropped one)."""
        while True:                         # (a demand fetch is never dropped: this ends)
            try:
                return fut.result()
            except ImageryError as e:
                if not e.deferred or kind not in ("demand", "urgent"):
                    raise
            with self._lock:
                fut = self._future(key, stale=fut)

    def tiles(self, keys, kind="demand"):
        """{(source, z, x, y): Tile or None (404, or outside the coverage probe)}, fetched
        concurrently and deduplicated across callers. Raises ImageryError if a fetch failed.
        kind: the netfetch kind of the requests ("background": de-shadow region fits; demand within urgent(): urgent)."""
        if kind == "demand" and getattr(self._caller, "urgent", False):
            kind = "urgent"
        keys = list(dict.fromkeys(keys))
        # (quick, the 3D map: a source before the chain's last only from disk, fetch_later downloads the rest)
        quick = self.quick_all or getattr(self._caller, "quick", False)
        last = self.chain[-1] if self.chain else None
        probes = {k: self._probe_key(k) for k in keys}
        known = self.tiles({p for p in probes.values() if p is not None}, kind) if any(probes.values()) else {}
        out, futs, over, ancestors = {}, {}, {}, {}
        with self._lock:
            for k in keys:
                if probes[k] is not None and not self._covered(known[probes[k]]):
                    out[k] = None           # the source has nothing in this area
                elif self._lru_fresh(k):
                    self._lru.move_to_end(k)
                    out[k] = self._lru[k]
                elif not in_bounds(*k):
                    out[k] = None                   # outside the source's area
                elif (k[0].lazy or (quick and k[0] is not last)) and not self._on_disk(k):
                    anc = self._quick_ancestor(k) if quick and not k[0].lazy else None
                    if anc is not None:
                        over[k] = anc
                        a = self._lru.get(anc[0])
                        if a is None:
                            futs.setdefault(anc[0], self._future(anc[0], kind))
                        else:
                            # Keep this source tile while the other requests finish. Cache eviction or a
                            # memory shed can remove it from the LRU before the overzoom uses it.
                            ancestors[anc[0]] = a
                    else:
                        out[k] = None               # not fetched (warm() does, ahead): the next source now
                else:
                    futs[k] = self._future(k, kind)
        err = None
        got = {}
        for k, fut in futs.items():
            try:
                got[k] = self._result(k, fut, kind)
            except ImageryError as e:
                err = e
        if err is not None:
            raise err
        for k in keys:
            if k in got:
                out[k] = got[k]
        for k, (pk, d) in over.items():
            a = got[pk] if pk in got else ancestors.get(pk)
            out[k] = None if a is None else _overzoom(a, k, d)
        return out

    def _quick_ancestor(self, key):
        """(ancestor key, levels up) of a tile not on disk whose ancestor is (in memory or on disk), for the 3D map's
        quick render: the same photo enlarged, not the chain's last source (2026-11-07, the user: "a tile will switch
        between a lower and higher res image several times before settling": the satellite stand-in between two
        aerial photos), or None. Under the lock."""
        src, z, x, y = key
        for d in range(1, QUICK_OVERZOOM + 1):
            if z - d < max(0, src.min_zoom):
                break
            pk = (src, z - d, x >> d, y >> d)
            if pk in self._lru:
                return (pk, d) if self._lru[pk] is not None and not self._lru[pk].uniform else None
            if self._on_disk(pk):
                return pk, d
        return None

    def _needed(self, frame, x0, y0, size, px, gutter=False):
        """The source tiles render(frame, x0, y0, size, px, gutter=gutter) may need, source by source in chain order:
        (k, src, host, [keys]); nothing past the poles, a mosaic over MAX_MOSAIC, or a source's area ending the chain (as
        render fails over). With `gutter` (a far texture: x0, y0, size its gutter_square) only the footprint's own tiles
        (render takes the gutter's from what is on hand)."""
        where = self.square(frame, x0, y0, size, px, gutter)
        cells = min(MESH_CELLS, px)
        cw = px // cells
        if netfetch.NETLOG_STACK:
            netfetch._why.ctx = f"{where.size / px:.2f}m{px}px"
        grid = _photo_grid(where, cells)
        south, _, north, _, clat = grid.bounds()
        if max(-south, north) > MAX_LAT:
            return
        g = 0 if GUTTER_FETCH else int(getattr(where, "g", 0) or 0)
        zw = zoom_for(clat, where.size / px)
        for k, src in enumerate(self.chain):
            mz, mv = zoom_caps(src, clat)
            if not view_ok(src, zw, mz, mv):
                continue
            z = min(zw, mz)
            if z < src.min_zoom or src.lazy:    # (a lazy source's tiles: only warm() fetches them)
                continue
            mesh = grid.project(z, MAX_MOSAIC)
            if mesh is None:
                return
            tx0, ty0, nx, ny = mesh.tiles
            keys = _mosaic_keys(mesh, src, z)
            if not range_in_bounds(src, z, tx0, tx0 + nx - 1, ty0, ty0 + ny - 1):
                # outside the source's area: never asked, and the next source is the one render draws from (it skips
                # this one too). It ended the prefetch here (2026-10-15: carrying on to the base sources made the
                # integration drive's far field 1729 coverage holes), but with the regional tile caches first in
                # the chain (Connecticut's from z16) that ended every prefetch of a z16+ texture outside them: not one
                # of a cold French teleport's ~2,300 IGN tiles was prefetched, every far render fetched its own
                # while it waited (2026-11-11). It still ends here unless BNGE_PREFETCH_PAST_REGIONAL=1 (see
                # PREFETCH_STOP_REGIONAL)
                if PREFETCH_STOP_REGIONAL:
                    return
                continue
            if g:
                cx0, cx1, cy0, cy1 = mesh.core_tiles(cells, cw, g, px)
                keys = {t: kk for t, kk in keys.items() if cx0 <= t[0] <= cx1 and cy0 <= t[1] <= cy1}
            yield k, src, netfetch.host_of(src.url), list(keys.values())

    def _missing(self, k, key):
        """Is key's tile known to be missing (404, or uniform where a later source can fill it)? None: not known."""
        if key not in self._lru:
            return None
        a = self._lru[key]
        return a is None or (k < len(self.chain) - 1 and a.uniform)

    def prefetch(self, frame, x0, y0, size, px, soon=False, gutter=False):
        """Start fetching the source tiles render(frame, x0, y0, size, px) will need, without
        waiting: the first source of the chain, or the next one where every tile of the
        previous source is already known to be missing (an unknown coverage probe is fetched
        first). Errors are left for render to meet. Skips a source whose host's circuit is open
        (render fails over past it) and stops at one whose host takes no prefetch now (policy,
        budget, bucket below half): render fetches those on demand. soon: the far field's next tiles, needed in
        moments, not a guess: a host that takes no prefetch now still gets them, as demand (with a host past 80 %
        of its daily budget the far field fetched only its 2 tiles in flight at a time: a Deck's took 231 s, GitHub
        #116)."""
        for k, src, host, keys in self._needed(frame, x0, y0, size, px, gutter):
            if not self.fetcher.available(host):
                continue                    # circuit open: render fails over to the next source, warm that
            # --colormatch: their regions' seams, in the background (not under the lock: it may read a
            # field from disk); before the prefetch check, so a host that takes no prefetch right now
            # still gets the regions render will need queued (they fetch as kind "background")
            if self.colormatch is not None:
                for key in keys:
                    self.colormatch.request(key)
            kind = "prefetch"
            if not self.fetcher.allow(host, "prefetch"):
                if not soon or not self.fetcher.allow(host, "demand"):
                    return
                kind = "demand"
            missing = True                  # every tile of this source known to be missing
            with self._lock:
                for key in keys:
                    cover = self._probe_status(key)
                    if cover == "outside":
                        continue
                    if cover == "unknown":          # a probe is being fetched first
                        missing = False
                        continue
                    m = self._missing(k, key)
                    if m is not None:
                        missing &= m
                        continue
                    missing = False
                    self._future(key, kind)
            if not missing:
                return

    @contextlib.contextmanager
    def quick(self):
        """Within: this thread's renders take the sources before the chain's last from the tiles on disk alone (the
        next source fills the rest: EOX's Sentinel-2 at once instead of a slow host's aerial photo; the 3D map,
        the user 2026-11-07: "it still takes way to long to load detailed terrain as i zoom in")."""
        prev = getattr(self._caller, "quick", False)
        self._caller.quick = True
        try:
            yield
        finally:
            self._caller.quick = prev

    def add_img_listener(self, fn):
        """fn(token, changed) from a worker thread when a fetch_later batch is done."""
        self._img_listeners.append(fn)

    def img_status(self, token):
        """None while a fetch_later batch downloads, True once done (a texture rendered without it can be better)."""
        if len(token) != 2 or token[1] < 0:     # (done_token's: complete at creation)
            return True
        return self._later.get(token[1])

    def done_token(self):
        """A pending token that is ready at once ((IMG_PENDING, batch id), img_status True): a texture rendered raw
        (the 3D map's quick render in a far-tile process) re-rendered finished as soon as it is shown (far_retex)."""
        with self._lock:
            self._later_seq += 1
            bid = self._later_seq
        return (IMG_PENDING, -bid)      # (negative: ready by construction, no _later entry kept; Codex r259p S3)

    def fetch_later(self, frame, x0, y0, size, px, gutter=False):
        """The tiles a quick render of render(frame, x0, y0, size, px) leaves out (the sources before the chain's
        last, not on disk; not the lazy ones, warm() fetches those) downloaded in the background, together:
        [(IMG_PENDING, batch id)] for the texture's pending set (its live re-render once done: earthd far_retex), or
        [] when nothing is missing."""
        missing = []
        for k, src, host, keys in self._needed(frame, x0, y0, size, px, gutter):
            if k >= len(self.chain) - 1 or src.lazy:
                continue
            missing += [key for key in keys if in_bounds(*key) and not self._on_disk(key)]
        if not missing:
            return []
        with self._lock:
            if self._closed:
                return []
            self._later_seq += 1
            bid = self._later_seq
            self._later[bid] = None
            if len(self._later) > 20000:
                for old in [b for b, v in self._later.items() if v is not None][:10000]:
                    self._later.pop(old, None)
            if self._later_pool is None:
                self._later_pool = ThreadPoolExecutor(LATER_WORKERS, thread_name_prefix="img-later")
        token = (IMG_PENDING, bid)

        def run():
            try:
                self.tiles(missing, kind="background")
            except Exception as e:      # (a host down: the texture stays as it is; asked again when sent again)
                log.debug("fetch_later: %s: %s", type(e).__name__, e)
            self._later[bid] = True
            for fn in list(self._img_listeners):
                try:
                    fn(token, True)
                except Exception:
                    log.exception("fetch_later listener")
        with self._lock:
            if self._closed:
                self._later.pop(bid, None)
                return []
            self._later_pool.submit(run)
        return [token]

    def fetch_needed(self, frame, x0, y0, size, px, last_only=False, gutter=False):
        """Fetch (on demand, waiting) the source tiles render(frame, x0, y0, size, px) needs: the first source of the
        chain, the next where every tile of the previous is missing. For a far-tile worker that met a tile not on
        disk (its prefetch was dropped: a host at its budget, GitHub #116, or a fast drive): the tiles come here,
        the render goes back to the worker processes (one main-process render held the far field on a Deck).
        True when the tiles are there (or known to be missing); False on a fetch error."""
        for k, src, host, keys in self._needed(frame, x0, y0, size, px, gutter):
            if not self.fetcher.available(host) or (last_only and k < len(self.chain) - 1):
                continue
            try:
                got = self.tiles(keys)
            except ImageryError:
                return False
            if not all(v is None or (k < len(self.chain) - 1 and v.uniform) for v in got.values()):
                return True
        return True

    def rock_keys(self, lat, lon, rock):
        """The tiles (src, z, x, y), nearest first, of the photo rock (cliffcolors.rock_source) within ROCK_WARM_M of a
        place. [] where the chain has no such source."""
        store, z = rock
        src = next((s for s in self.chain if store_of(s) == store), None)
        if src is None or abs(lat) > MAX_LAT - 1.0:
            return []
        fx, fy = mercator_px(lat, lon, z)
        x, y = int(fx // TILE), int(fy // TILE)
        if self._rock_near[0] != (src, z, x, y):
            r = int(ROCK_WARM_M / (ground_res(lat, z) * TILE)) + 1
            n = 1 << z
            around = sorted((dnp.sq(i) + dnp.sq(j), j, i) for j in range(-r, r + 1) for i in range(-r, r + 1))
            self._rock_near = (src, z, x, y), [(src, z, (x + i) % n, y + j) for _, j, i in around if 0 <= y + j < n]
        return self._rock_near[1]

    def warm(self, frame, points, radius, texel_m, rock=None):
        """Fetch the lazy sources' tiles ahead of the player (one background thread, nearest first): the
        tiles at the zoom of `texel_m` m texels (the block's base photo) within `radius` m of the ENU
        points (the player's path, in order). Replaces the previous list (the player moved on). rock: the photo of the
        rock's colour (cliffcolors.rock_source), its tiles round the first point before the others: one pack holds
        some 20 miles of it, and what the ground or the far field fetched already is not fetched again."""
        if not points:
            return
        pts = np.asarray(points, float)
        lat, lon, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], np.zeros(len(pts)))
        lazy = self.route_keys(lat, lon, radius, texel_m)
        want = (self.rock_keys(float(lat[0]), float(lon[0]), rock) if rock else []) + lazy
        if not want:
            return
        now = time.monotonic()
        if not lazy and want == self._warm_want and now < self._rock_again:
            return                          # (the same rock photos as at the last pose: looked at a moment ago)
        self._rock_again = now + ROCK_AGAIN_S
        with self._warm_cv:
            self._warm_want = want
            if self._warm_thread is None:
                self._warm_thread = threading.Thread(target=self._warm_loop, name="img-warm", daemon=True)
                self._warm_thread.start()
            self._warm_cv.notify()

    def route_keys(self, lat, lon, radius, texel_m):
        """The lazy sources' tile keys (src, z, x, y: one per exported parent) at the zoom of `texel_m` m texels within
        `radius` m of the points (lat, lon arrays, in order: nearest first along a path), each once. Pure on the
        chain (warm; the route download, Connection.route_download)."""
        lazy = [s for s in self.chain if s.lazy]
        cov = any(s.coverage for s in self.chain)
        lat, lon = np.atleast_1d(np.asarray(lat, float)), np.atleast_1d(np.asarray(lon, float))
        if not lazy or not len(lat) or np.abs(lat).max() > MAX_LAT:
            return []
        want, seen = [], set()
        pad = radius / 111000.0 * 2         # deg: a generous margin for the bounds test below
        for la, lo in zip(np.atleast_1d(lat), np.atleast_1d(lon)):
            for src in lazy:                # per place, the lazy sources in chain order (_warm_done)
                if src.bounds:              # a regional source elsewhere: none of its tiles (17 of them since
                    bs, bw, bn, be = src.bounds     # the regional chain: their per-tile loop cost the far field)
                    if la < bs - pad or la > bn + pad or lo < bw - pad or lo > be + pad:
                        continue
                zp = zoom_for(float(la), texel_m)
                if zp > src.max_view_zoom:
                    continue
                z = min(zp, src.max_zoom)     # (each point's: a route spans latitudes)
                if z < src.min_zoom:
                    continue
                k = src.export
                r_px = radius / ground_res(float(la), z)
                fx, fy = mercator_px(float(la), float(lo), z)
                for ty in range(int((fy - r_px) // TILE), int((fy + r_px) // TILE) + 1):
                    for tx in range(int((fx - r_px) // TILE), int((fx + r_px) // TILE) + 1):
                        key = (src, z, (tx >> k) << k, (ty >> k) << k)   # one child per parent
                        if key not in seen and in_bounds(*key) and not (cov and self._pack_covers(*key[1:])):
                            seen.add(key)
                            want.append(key)
        return want

    def _lazy_children(self, frame, x0, y0, size, px):
        """[(src, z, [(tx, ty), ...])] in chain order: each lazy source's tiles a render(frame, x0, y0, size, px) would
        read (its own zoom range and bounds; the render's footprint and its one-texel margin)."""
        lazy = [s for s in self.chain if s.lazy]
        if not lazy:
            return []
        c = np.array([0.0, 0.5, 1.0]) * size
        E, N = np.meshgrid(x0 + c, y0 + c)
        lat, lon, _ = frame.enu_to_geodetic(E, N, 0.0)
        if np.abs(lat).max() > MAX_LAT:
            return []
        zw = zoom_for(float(lat[1, 1]), size / px)
        out = []
        for src in lazy:
            if zw > src.max_view_zoom:
                continue
            z = min(zw, src.max_zoom)
            if z < src.min_zoom:
                continue
            if src.bounds:
                bs, bw, bn, be = src.bounds
                if lat.max() < bs or lat.min() > bn or lon.max() < bw or lon.min() > be:
                    continue
            fx, fy = mercator_px(lat.ravel(), lon.ravel(), z)
            ty0, ty1 = int(math.floor(fy.min() - 1)) // TILE, int(math.floor(fy.max() + 1)) // TILE
            tx0, tx1 = int(math.floor(fx.min() - 1)) // TILE, int(math.floor(fx.max() + 1)) // TILE
            kids = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1) if in_bounds(src, z, tx, ty)]
            out.append((src, z, kids))
        return out

    def _child_state(self, src, z, tx, ty):
        """One lazy source tile, as a render would read it: ("data", None) on disk; ("none", expiry) known to hold
        nothing: a miss within its host's miss_ttl (expiry: when it ends; None: a host whose misses never do), an
        expired one while the host cannot be asked (offline, its breaker open: expiry UNAVAILABLE_RETRY_S from now,
        asked again then), a coverage probe's "outside" (expiry: that probe's own, _probe_until; an expired one is
        fetched again and the tile undecided meanwhile);
        ("todo", None) neither (never fetched, evicted by the cache cap, or a miss that expired: asked again). Every
        "none" but the never-expiring kind carries its expiry, so what is built on it is kept only that long
        (buildings.roof_photo_final: the photo of a later source too)."""
        path, miss = self._paths(src, z, tx, ty)
        if os.path.exists(path):
            return "data", None
        ttl = self.fetcher.policy(netfetch.host_of(src.url)).miss_ttl
        now = self.fetcher.wall()
        t = missindex.when(miss)
        if t is not None:
            if ttl is None:
                return "none", None
            if now - t < ttl:
                return "none", t + ttl
            if self.fetcher.miss_alive(miss, src.url):      # (expired, but the host cannot be asked now)
                return "none", now + UNAVAILABLE_RETRY_S
        with self._lock:
            if self._probe_status((src, z, tx, ty)) == "outside":
                return "none", self._probe_until((src, z, tx, ty))
        return "todo", None

    def lazy_state(self, frame, x0, y0, size, px):
        """(resolved, expiry, todo) of the lazy tiles a render(frame, x0, y0, size, px) would read: resolved when each
        is decided (on disk, or every lazy source that could fill it known to hold nothing there), decided per tile, not
        by an export parent's last child (an export mixes tiles with data and nodata ones, and the cache cap evicts
        tiles one by one); expiry: the earliest time (unix s) one of the deciding "nothing there" answers expires, None
        when none does; todo: [(src, z, tx, ty)] the tiles still to fetch (a later source's only where no earlier
        one has data)."""
        covered, waiting = set(), set()     # (a later source's tile only once the earlier ones hold nothing there)
        expiry, todo = None, []
        for src, z, kids in self._lazy_children(frame, x0, y0, size, px):
            for tx, ty in kids:
                if (z, tx, ty) in covered or (z, tx, ty) in waiting:
                    continue
                st, until = self._child_state(src, z, tx, ty)
                if st == "data":
                    covered.add((z, tx, ty))
                elif st == "todo":
                    todo.append((src, z, tx, ty))
                    waiting.add((z, tx, ty))
                elif until is not None:
                    expiry = until if expiry is None else min(expiry, until)
        return not todo, expiry, todo

    def fetch_lazy(self, frame, x0, y0, size, px):
        """Fetch now, in the calling thread, the lazy sources' tiles a render(frame, x0, y0, size, px) would read that
        are not decided yet (lazy_state: per tile, an expired miss asked again), as demand requests (netfetch "urgent"
        within urgent()), source by source in chain order (a later one only where no earlier one has data): a render
        that must not skip them (render reads a lazy tile only from disk; warm() fetches the ones round the player).
        The roofs' photo (buildings.roof_photo_final): a road tile read Maryland's md6in only where the ground photo's
        warm had fetched it first (2026-11-13). One request per export parent; the hosts' limits are the server's
        processes' together (netfetch.SharedGate). The number fetched; raises ImageryError (a fetch failed)."""
        kind = "urgent" if getattr(self._caller, "urgent", False) else "demand"
        old = getattr(self._local, "kind", None)
        self._local.kind = kind
        n, asked = 0, set()
        try:
            for _ in range(len(self.chain) + 1):        # (each pass fetches one source's missing parents at most)
                _ok, _exp, todo = self.lazy_state(frame, x0, y0, size, px)
                todo = [k for k in todo if (k[0].name, k[1], k[2] >> k[0].export, k[3] >> k[0].export) not in asked]
                if not todo:
                    break
                src = todo[0][0]
                for s_, z, tx, ty in todo:
                    if s_ is not src:
                        continue
                    parent = (src.name, z, tx >> src.export, ty >> src.export)
                    if parent in asked:
                        continue
                    asked.add(parent)
                    self._download(src, z, tx, ty)      # (the parent's every tile written: data, or a miss)
                    self._count(src.name + ":photo")
                    n += 1
        finally:
            self._local.kind = old if old is not None else "demand"
        return n

    def key_done(self, key):
        """Nothing (more) to fetch for a route_keys key (_warm_done, under the lock it needs)."""
        return self._warm_done(key)

    def lazy_tile_state(self, key):
        """A lazy source's tile (src, z, x, y) as a render would read it (_child_state): ("data", None) on disk,
        ("none", until) known to hold nothing there (until: unix s when that answer ends, None never), ("todo", None)
        not decided (never fetched, evicted, an expired miss)."""
        return self._child_state(*key)

    def fetch_lazy_tile(self, key):
        """A lazy source's undecided tile (lazy_tile_state "todo") fetched now in the calling thread, as a demand
        request (its export parent in one request: the parent's every tile written, data or a miss): the world map's
        and the car screens' tiles (maptiles.MapTiles.tile), which tiles() alone passes on to the next source while
        warm() has not fetched them yet. False: decided already, nothing fetched; raises ImageryError."""
        src, z, x, y = key
        if not src.lazy or self.lazy_tile_state(key)[0] != "todo":
            return False
        old = getattr(self._local, "kind", None)
        self._local.kind = "urgent" if getattr(self._caller, "urgent", False) else "demand"
        try:
            self._download(src, z, x, y)
            self._count(src.name + ":map")
        finally:
            self._local.kind = old if old is not None else "demand"
        return True

    def fetch_key(self, key):
        """Fetch one route_keys key now in the calling thread at "prefetch" priority (the route download's thread).
        False: nothing was fetched (done already); raises ImageryError (deferred: the limiter has no room for a
        prefetch now; ask again later)."""
        if self._warm_done(key):
            return False
        src, z, x, y = key
        last = (1 << src.export) - 1
        old = getattr(self._local, "kind", None)
        self._local.kind = "prefetch"
        try:
            self._download(src, z, x | last, y | last)
            self._count(src.name + ":route")
        finally:
            self._local.kind = old if old is not None else "demand"
        return True

    def far_warm(self, tag, priority, frame, x0, y0, size, px, done):
        """Fetch the lazy sources' photos a far tile's texture (the square x0, y0, size of frame at px: the best
        source in the region, the user, 2026-11-11: "sharpen with the best source available in the region") would use,
        after warm()'s near list (its tiles first), the lowest priority first; done() (on the warm thread) once they
        are on disk or known missing, when any was fetched. A tag already queued: its square and priority updated."""
        if not FAR_LAZY or not any(src.lazy for src in self.chain):
            return
        with self._warm_cv:
            self._far_warm[tag] = (priority, frame, x0, y0, size, px, done)
            self._far_order = None
            if len(self._far_warm) > FAR_WARM_MAX:
                tags = list(self._far_warm)
                for i in fast._ef.warm_evict([v[0] for v in self._far_warm.values()], FAR_WARM_MAX):
                    del self._far_warm[tags[i]]
            if self._warm_thread is None:
                self._warm_thread = threading.Thread(target=self._warm_loop, name="img-warm", daemon=True)
                self._warm_thread.start()
            self._warm_cv.notify()

    def lazy_keys(self, frame, x0, y0, size, px):
        """The lazy sources' keys (src, z, x, y: one per exported parent, route_keys') a render of the square x0, y0,
        size of frame at px would use (their own zoom range, bounds), in chain order."""
        lazy = [s_ for s_ in self.chain if s_.lazy]
        if not lazy:
            return []
        cov = any(s_.coverage for s_ in self.chain)
        xs = np.array([x0, x0 + size, x0, x0 + size], float)
        ys = np.array([y0, y0, y0 + size, y0 + size], float)
        lat, lon, _ = frame.enu_to_geodetic(xs, ys, np.zeros(4))
        if np.abs(lat).max() > MAX_LAT:
            return []
        zw = zoom_for(float(np.mean(lat)), size / px)
        want = []
        for src in lazy:
            if zw > src.max_view_zoom:
                continue
            z = min(zw, src.max_zoom)
            if z < src.min_zoom:
                continue
            if src.bounds:
                bs, bw, bn, be = src.bounds
                if lat.max() < bs or lat.min() > bn or lon.max() < bw or lon.min() > be:
                    continue
            k = src.export
            fx, fy = mercator_px(lat, lon, z)
            for ty in range(int(fy.min() // TILE) >> k << k, int(fy.max() // TILE) + 1, 1 << k):
                for tx in range(int(fx.min() // TILE) >> k << k, int(fx.max() // TILE) + 1, 1 << k):
                    key = (src, z, tx, ty)
                    if in_bounds(*key) and not (cov and self._pack_covers(z, tx, ty)):
                        want.append(key)
        return want

    def _far_next(self, now=None, later=None):
        """warm()'s thread with its near list done: the next lazy key of the far queue's first tile (nearest) that may
        be asked now, or None; a tile with nothing (more) to fetch leaves the queue (its callback when any was
        fetched). A tile whose only keys left failed a moment ago (_warm_fail) stays queued, their next ask added to
        later, and the tiles after it go on."""
        if now is None:
            now = time.monotonic()
        skip = set()
        order = None
        while True:
            with self._warm_cv:
                if not self._far_warm:
                    self._far_order = None
                    return None
                # A producer can replace a request during a cache check. Restart
                # in the new order, still skipping deferred tags for this pass.
                if self._far_order is None:
                    tags = list(self._far_warm)
                    ranks = fast._ef.warm_order([v[0] for v in self._far_warm.values()])
                    self._far_order = [tags[i] for i in ranks]
                if order is not self._far_order:
                    order = self._far_order
                    pending = iter(order)
                for tag in pending:
                    if tag in self._far_warm and tag not in skip:
                        break
                else:
                    return None
                item = self._far_warm[tag]
            prio, frame, x0, y0, size, px, done = item
            got = self._far_keys.get(tag)
            if got is None or got[0] is not item:
                got = self._far_keys[tag] = (item, self.lazy_keys(frame, x0, y0, size, px),
                                             got[2] if got is not None else [False])
            waiting = False
            for k in got[1]:
                if self._warm_done(k):
                    continue
                t = self._warm_not_before(k, now)
                if t is None:
                    return tag, k
                if t != math.inf:
                    waiting = True
                    if later is not None:
                        later.append(t)
            if waiting:
                skip.add(tag)
                continue
            with self._warm_cv:
                if self._far_warm.get(tag) is item:
                    del self._far_warm[tag]
            self._far_keys.pop(tag, None)
            if got[2][0]:
                try:
                    done()
                except Exception:
                    log.exception("far warm %s done", tag)

    def _warm_loop(self):
        self._local.kind = "prefetch"
        done, want = set(), None    # keys of this list found done: not looked at on disk again at every wake
        while True:
            with self._warm_cv:
                if self._closed:
                    return
                if self._warm_want is not want:     # a new list (the player moved on): looked at afresh
                    done, want = set(), self._warm_want
            # (the disk looked at outside the lock: warm(), on the server's event loop, waits for it, and 28 of the 40
            # stalls over a second at 200 mph were this list being read, A13 2026-11-04)
            key = None
            now = time.monotonic()
            later = []                      # (a failed key's next ask: the wait when nothing else is left)
            for k in want:
                if self._warm_want is not want:
                    break
                if k in done:
                    continue
                if self._warm_done(k):
                    done.add(k)
                    continue
                t = self._warm_not_before(k, now)
                if t is not None:           # (failed: the keys after it go on meanwhile)
                    if t == math.inf:
                        done.add(k)
                    else:
                        later.append(t)
                    continue
                key = k
                break
            far = None
            if key is None:
                far = self._far_next(now, later)    # (the near list done: the far tiles' best photos, nearest first)
                if far is not None:
                    key = far[1]
            if key is None:
                with self._warm_cv:
                    if self._warm_want is want and not self._closed:
                        if later:
                            self._warm_cv.wait(max(0.05, min(later) - time.monotonic()))
                        elif not self._far_warm:
                            self._warm_cv.wait()
                continue
            src, z, x, y = key
            last = (1 << src.export) - 1
            if any(s_.coverage for s_ in self.chain) and self._pack_covers(z, x, y, wait=aerialpacksmod.COV_WAIT_S):
                with self._warm_cv:         # (the aerial packs draw it: its coverage came in after warm() listed it)
                    done.add(key)
                continue
            share = getattr(self.fetcher, "budget_share", None)
            if far is not None and share is not None and share(src.url) >= FAR_BUDGET_SHARE:
                got = self._far_keys.get(far[0])      # (the rest of today's budget for the photos round the car)
                if got is not None and key in got[1]:
                    got[1].remove(key)
                continue
            try:
                # the child _warm_done looks for: with only some children on disk (the cache cap evicted the
                # others) the first one was a disk hit, the key never done, and this thread read it in a loop
                # (170 s of the server process's CPU in a 4-minute drive, 2026-10-20)
                self._download(src, z, x | last, y | last)
                self._count(src.name + (":far" if far else ":warm"))
                if far is not None:
                    got = self._far_keys.get(far[0])
                    if got is not None:
                        got[2][0] = True
            except ImageryError as e:       # the host takes no prefetch now / failed: this key (or host) later
                self._warm_fail(key, e)
                continue
            except Exception:
                log.exception("imagery warm %s", key[1:])
            self._warm_failed.pop(key, None)
            with self._warm_cv:             # fetched (or no use asking again): never the same key in a loop
                done.add(key)
            if far is not None and not self._warm_done(key):    # (a failed one: not again for this tile)
                got = self._far_keys.get(far[0])
                if got is not None:
                    got[1].remove(key)

    def _warm_fail(self, key, e):
        """warm()'s thread: key's fetch raised ImageryError e. Nothing is written to the disk (a transient failure is
        not a missing tile: missindex keeps those); the key is asked again after WARM_RETRY_S, its host's other keys
        after WARM_HOST_RETRY_S (down) or WARM_DEFERRED_S (no prefetch now)."""
        now = time.monotonic()
        name = key[0].name
        previous = self._warm_failed.get(key, (0, 0.0))[0]
        host, failure = fast._ef.warm_failure(now, previous, e.deferred, e.unavailable, WARM_RETRY_S,
                                               WARM_DEFERRED_S, WARM_HOST_RETRY_S)
        if host is not None:
            self._warm_host_wait[name] = host
        if failure is None:
            return
        self._warm_failed[key] = failure
        self._warm_failed.move_to_end(key)
        while len(self._warm_failed) > WARM_RETRY_MAX:
            self._warm_failed.popitem(last=False)
        self._count(name + ":warm-retry")

    def _warm_not_before(self, key, now):
        """None when warm()'s thread may ask key now; else the monotonic time it may, after its own failures or its
        host's (math.inf: it failed len(WARM_RETRY_S) times, left out of the lists until WARM_RETRY_S[-1] has
        passed)."""
        return fast._ef.warm_not_before(now, self._warm_host_wait.get(key[0].name, 0.0),
                                        len(WARM_RETRY_S), self._warm_failed.get(key))

    def _warm_done(self, key):
        """Nothing (more) to fetch for key's parent: it was fetched (its last child, the one written last, is
        on disk or known to be missing), an earlier lazy source of the chain has data there (its last
        child is on disk: this one is only the fallback where that one is black), or the area is outside
        the coverage probes."""
        src, z, x, y = key
        last = (1 << src.export) - 1
        for s in self.chain:
            if s is src:
                break
            if s.lazy and s.export == src.export and os.path.exists(self._paths(s, z, x | last, y | last)[0]):
                return True
        path, miss = self._paths(src, z, x | last, y | last)
        if os.path.exists(path) or missindex.known(miss):
            return True
        with self._lock:
            return self._probe_status(key) == "outside"

    def lazy_ready(self, frame, x0, y0, size, px):
        """True when render(frame, x0, y0, size, px) would find every lazy-source tile it can use on disk
        (or known missing, or outside the coverage probes): rendering again would not get any sharper."""
        lazy = [s for s in self.chain if s.lazy]
        if not lazy:
            return True
        cov = any(s.coverage for s in self.chain)
        c = np.array([0.0, 0.5, 1.0]) * size
        E, N = np.meshgrid(x0 + c, y0 + c)
        lat, lon, _ = frame.enu_to_geodetic(E, N, 0.0)
        if np.abs(lat).max() > MAX_LAT:
            return True
        zw = zoom_for(float(lat[1, 1]), size / px)
        z = min(zw, lazy[0].max_zoom)
        if z < lazy[0].min_zoom:
            return True
        fx, fy = mercator_px(lat.ravel(), lon.ravel(), z)
        lazy = [s_ for s_ in lazy if not s_.bounds or not (lat.max() < s_.bounds[0] or lat.min() > s_.bounds[2]
                                                           or lon.max() < s_.bounds[1] or lon.min() > s_.bounds[3])]
        for ty in range(int(math.floor(fy.min() - 1)) // TILE, int(math.floor(fy.max() + 1)) // TILE + 1):
            for tx in range(int(math.floor(fx.min() - 1)) // TILE, int(math.floor(fx.max() + 1)) // TILE + 1):
                if cov and self._pack_covers(z, tx, ty):
                    continue                # (the aerial packs draw it: no lazy tile to wait for)
                for src in lazy:            # the first with data decides; a missing one passes to the next
                    if not in_bounds(src, z, tx, ty):
                        continue
                    path, miss = self._paths(src, z, tx, ty)
                    if os.path.exists(path):
                        break
                    if missindex.known(miss):
                        continue
                    with self._lock:
                        if self._probe_status((src, z, tx, ty)) == "outside":
                            continue
                    return False
        return True

    def _finish(self, key, fut):
        with self._lock:
            if self._inflight.get(key) is fut:
                del self._inflight[key]
            if not fut.cancelled() and fut.exception() is None:
                self._lru[key] = fut.result()
                while len(self._lru) > self.mem_tiles:
                    self._lru.popitem(last=False)

    # --- the finished pyramid (geotiles phase 3a) ------------------------------------------------
    def _fin_sig(self, src):
        """The settings a source's finished tiles depend on, as a short hash (their directory): FIN_VERSION, the
        tone curves and, for the source the de-shadow / colour match correct, their mode and version."""
        parts = [FIN_VERSION, self.lut.tobytes(), self.lut_ds.tobytes() if self.deshadow is not None else None]
        for obj in (self.deshadow, self.colormatch):
            if obj is not None and getattr(obj, "source", src.name) == src.name:
                parts.append((type(obj).__name__, getattr(obj, "mode", None), getattr(obj, "version", None),
                              sorted((getattr(obj, "meta", None) or {}).items())))
        return hashlib.sha1(repr(parts).encode()).hexdigest()[:10]

    def _fin_path(self, key):
        src, z, x, y = key
        sig = self._fin_sigs.get(store_of(src))
        if sig is None:
            sig = self._fin_sigs[store_of(src)] = self._fin_sig(src)
        return os.path.join(self.cache_dir, f"fin{FIN_VERSION}-{sig}", store_of(src), str(z), str(x), f"{y}.bnf")

    def _raw_stamp(self, key):
        """(size, mtime ns) of a source tile's raw file, (0, 0) when there is none on disk."""
        try:
            st = os.stat(self._paths(*key)[0])
        except OSError:
            return 0, 0
        return st.st_size, st.st_mtime_ns

    def _fin_keep(self, key, f):
        """A finished tile kept: to disk (a small header: flags, the raw file it was made from, the corrections still
        to come; its RGB as a JPEG (FIN_QUALITY, 4:4:4; a uniform tile's as a PNG); its nodata mask as packed bits if it
        has one) and to memory as the disk has it (the JPEG: a texture is the same from either)."""
        path = self._fin_path(key)
        if f.uniform:                   # (one colour: a PNG of ~1 KB, exact)
            b = io.BytesIO()
            Image.fromarray(f.data, "RGB").save(b, "PNG", compress_level=1)
            jpg = b.getvalue()
        else:
            jpg = fast.photo_jpeg(f.data, FIN_QUALITY, True)
            f.data = jpg
        self._fin_put(key, f)
        flags = (1 if f.uniform else 0) | (2 if f.relit else 0) | (4 if f.cm else 0) | (8 if f.hole is not None else 0)
        head = FIN_MAGIC + struct.pack("<BBH2Q", flags, len(f.wait), 0, *self._raw_stamp(key))
        head += b"".join(struct.pack("<B2I", 1 if k == "ds" else 2, int(rk[0]), int(rk[1])) for k, rk in f.wait)
        data = head + struct.pack("<I", len(jpg)) + jpg + (np.packbits(f.hole).tobytes() if f.hole is not None else b"")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = staging.tmp_for(path)
            with open(tmp, "wb") as fh:
                fh.write(data)
            staging.replace(tmp, path)
            self.disk.wrote(path, len(data))
        except OSError as e:            # (a full disk: made again next time)
            log.debug("finished tile %s not kept: %s", key[1:], e)

    def _fin_read(self, key):
        """A finished tile from disk, or None (none, unreadable, or made from a raw file that has changed since)."""
        path = self._fin_path(key)
        fast.require(559, "read_finished_tile")
        got = fast._ef.read_finished_tile(path, self._paths(*key)[0])
        if got is None:
            return None
        tile, size = got
        self.disk.used(path, size)
        self._count("finished:disk")
        return tile

    def _fresh(self, key, f, pending):
        """Can a finished tile made before a correction's region was ready still be used? False once one of them
        is (then it is made again); else its regions still to come go into pending, as when it was made."""
        for kind, rk in f.wait:
            obj = self.deshadow if kind == "ds" else self.colormatch
            st = obj.poll(rk) if obj is not None else "ready"
            if st == "ready":
                return False
            if st == "wait" and pending is not None:
                pending.add((DS_PENDING,) + tuple(rk) if kind == "ds" else tuple(rk))
        return True

    def _make_finished(self, key, tile, pending):
        """(Finished, keep) of a decoded source tile: raw -> de-shadow -> colour gain -> tone curve (colormatch.py
        §6), and its nodata mask. keep: nothing it needed failed (a neighbour's fetch) and every correction not
        applied is one whose region can be polled later (Finished.wait)."""
        rgb, relit, wait, keep = tile.rgb, None, [], True
        ds = self.deshadow
        if ds is not None:
            # a region still to come is asked before the relight (see deshadow.pending_region)
            ds_wait = ds.pending_region(key, tile) if hasattr(ds, "pending_region") else None
            if hasattr(ds, "relight_final"):
                relit, state = ds.relight_final(key, tile, self)
            else:                       # (a stand-in without the states: never kept)
                relit, state = ds.relight(key, tile, self), None
            if relit is None and ds_wait is not None and pending is not None:
                pending.add((DS_PENDING,) + tuple(ds_wait))
            if isinstance(state, tuple) and state[0] == "wait" and hasattr(ds, "poll"):
                wait.append(("ds", tuple(state[1])))
            elif state != "final":
                keep = False
                if state == "error":    # (the raw tile given on in place of its relight: not kept, rule K)
                    revisit.fault(here=True)
        if relit is not None:
            rgb = relit
        cm = False
        c = self.colormatch
        if c is not None and not tile.uniform and c.handles(key):
            out, info = c.apply(key, rgb, self)
            if out is c.PENDING:        # its region is not ready: raw this time
                if pending is not None:
                    pending.add(info)
                if hasattr(c, "poll"):
                    wait.append(("cm", tuple(info)))
                else:
                    keep = False
            else:
                if info == "far" and hasattr(c, "poll"):    # beyond REQUEST_M of the anchor: raw while it is
                    wait.append(("cm", tuple(c.region_of(*key[1:]))))
                elif info is not True:                      # a neighbour-fetch fallback (not kept, rule K)
                    keep = False
                    revisit.fault(here=True)
                if out is not None:
                    rgb, cm = out, True
        self._count("finished:made")
        return Finished(np.ascontiguousarray((self.lut_ds if relit is not None else self.lut)[rgb]), relit is not None,
                        tile.uniform, nodata_mask(tile.rgb), cm, tuple(wait)), keep

    def _fin_put(self, key, f):
        with self._lock:
            old = self._fin.pop(key, None)
            if old is not None:
                self._fin_bytes -= old.nbytes()
            self._fin[key] = f
            self._fin_bytes += f.nbytes()
            while self._fin_bytes > self.mem_finished and len(self._fin) > 1:
                self._fin_bytes -= self._fin.popitem(last=False)[1].nbytes()

    def finished(self, keys, pending=None):
        """{(source, z, x, y): Finished, or None (no data there: 404, outside the coverage probes, a lazy tile not
        fetched)} of source tiles: from memory, else from disk (the finished pyramid), else made from the raw tile
        (fetched / decoded as tiles() does) and kept. pending: collects the correction regions not ready yet, as
        (DS_PENDING, rx, ry) / (rx, ry). Raises ImageryError (a raw tile could not be fetched)."""
        keys = list(dict.fromkeys(keys))
        out, need = {}, []
        for k in keys:
            with self._lock:
                f = self._fin.get(k)
                if f is not None:
                    self._fin.move_to_end(k)
            if f is None:
                f = self._fin_read(k)
                if f is not None and (not f.wait or self._fresh(k, f, pending)):
                    self._fin_put(k, f)
                    out[k] = f
                    continue
            elif not f.wait or self._fresh(k, f, pending):
                out[k] = f
                continue
            need.append(k)
        if not need:
            return out
        raw = self.tiles(need)
        if self.finished_only:
            # (no data there, a remembered 404 or outside the coverage probes: none, as for the server; one with
            # data but not finished as the server finishes it fails the render)
            if any(raw.get(k) is not None for k in need):
                raise ImageryError(f"{sum(raw.get(k) is not None for k in need)} finished tile(s) not on disk")
            for k in need:
                out[k] = None
            return out
        for k in need:
            t = raw.get(k)
            if t is None:
                out[k] = None
                continue
            with self._lock:            # another texture finishing the same tile: wait for it
                ev = self._fin_busy.get(k)
                mine = ev is None
                if mine:
                    ev = self._fin_busy[k] = threading.Event()
            if not mine:
                ev.wait()
                with self._lock:
                    f = self._fin.get(k)
                if f is not None and (not f.wait or self._fresh(k, f, pending)):
                    out[k] = f
                    continue
            try:
                f, keep = self._make_finished(k, t, pending)
                if keep:
                    self._fin_keep(k, f)
                out[k] = f
            finally:
                if mine:
                    with self._lock:
                        self._fin_busy.pop(k, None)
                    ev.set()
        return out

    @profile_step('Imagery render')
    def render(self, frame, x0, y0, size, px, pending=None, gutter=False, **output):
        """_render(); texels from a lazy source (NAIP) then take their large-scale colour from the rest of
        the chain (match_colours): NAIP's detail, USGS's colours, so the block's photo meets the far tiles
        around it (USGS, colour-matched and de-shadowed) without a seam (in-game 2026-10-13, Annapolis: the
        NAIP block was a darker, greener square, its water much darker)."""
        return self.render_where(self.square(frame, x0, y0, size, px, gutter), px, pending, **output)

    @profile_step('Imagery render')
    def render_merc(self, z, x, y, px, pending=None, **output):
        """render() of Web-Mercator tile (z, x, y) with a gutter(px) border: px x px, the tile itself covering texels
        g .. px - g on both axes (gutter_uv of its Mercator position), row 0 north (the far field's global tiles,
        farfield.GTile: the same texture for every anchor)."""
        return self.render_where(MercSquare(z, x, y, px), px, pending, **output)

    @profile_step('Imagery render')
    def far_photo(self, where, px, pending=None):
        """Keep the source composite native for the seasonal grade, rock and DDS once the height grid arrives."""
        return self.render_where(where, px, pending, far=True)

    @staticmethod
    def square(frame, x0, y0, size, px, gutter=False):
        """The area render(frame, x0, y0, size, px) draws: an EnuSquare, or with `gutter` (x0, y0, size: a
        gutter_square) one that knows its gutter; a global far tile's frame (earthd.tile_where: .merc = (z, x, y)) its
        exact Web-Mercator square (render_merc's)."""
        if gutter:
            merc = getattr(frame, "merc", None)
            if merc is not None:
                return MercSquare(*merc, px)
            sq = EnuSquare(frame, x0, y0, size)
            sq.g = gutter_px(px)
            return sq
        return EnuSquare(frame, x0, y0, size)

    def _on_hand(self, key):
        """A source tile a gutter may take without a request: its finished tile in memory or on disk, or its raw one
        (memory, disk) where nothing corrects that source (making it finished needs nothing else)."""
        with self._lock:
            if key in self._fin:
                return True
            t = self._lru.get(key, False)
        if t is None:
            return False                    # (known missing)
        if os.path.exists(self._fin_path(key)):
            return True
        if self.finished_only:
            return False
        src = key[0]
        for obj in (self.deshadow, self.colormatch):
            if obj is not None and getattr(obj, "source", src.name) == src.name:
                return False
        return t is not False or self._on_disk(key)

    @profile_step('Imagery source assembly')
    def render_where(self, where, px, pending=None, far=False):
        """Render an EnuSquare or MercSquare. With far=True, retain the native canvas for the DDS writer."""
        rgb, used = self._render(where, px, pending, keep_canvas=True)
        if any(s.lazy and s.name in used for s in self.chain) and not all(s.lazy for s in self.chain):
            # the reference only gives the colour above MATCH_SIGMA_M: rendered and matched at MATCH_DOWN times
            # coarser texels (64x fewer texels to render, blur and stream through memory than at full size)
            small = max(MATCH_MIN_PX, px // MATCH_DOWN)
            try:
                ref, ref_used = self._render(where, small, pending, skip_lazy=True, keep_canvas=True)
            except ImageryError:            # the reference is unreachable: NAIP as served (not kept: rule K)
                revisit.fault(here=True)
                ref, ref_used = None, {}
            if ref is not None and ref_used.get("none"):
                # (texels no source of the reference has, FALLBACK_RGB: none to match to. The roofs' photo, md6in
                # then Virginia's service, blank in Maryland and finer than the reference's zoom: every roof's colour
                # was pulled to the fallback's grey-brown, Fells Point's mean blue 115 -> 76, 2026-11-13)
                ref = None
            if ref is not None:
                leaf_on = self.leaf_on and any(s.leaf_off and s.name in used for s in self.chain)
                fast.require(563, "correct_lazy")
                rgb.correct_lazy(ref, MATCH_SIGMA_M / (where.size / small), leaf_on)
                if leaf_on:
                    used["leafon"] = sum(used.get(s.name, 0) for s in self.chain if s.leaf_off)
        if far:
            return FarPhoto(rgb, self._season_inputs(where)), used
        return self._seasoned(where, rgb.take_rgb()), used

    SEASON_GRID = 17            # world positions for the season noise: on this grid, bilinear in between

    def _seasoned(self, where, rgb):
        """rgb graded toward the season (season.grade; season_mode "off": unchanged)."""
        args = self._season_inputs(where)
        if args is None:
            return rgb
        out = fast._ef.season_img(np.asarray(rgb, np.uint8), *args)
        return rgb if out is None else out

    def _season_inputs(self, where):
        if self.season_mode in (None, "off", "summer"):
            return None
        lat, east, north = _photo_grid(where, self.SEASON_GRID - 1).season_grid()
        amounts = season.amounts_for(self.season_mode, lat)
        if not any(v > 0 for v in amounts.values()):
            return None
        return (east, north, season._PAL32, season.grade_params(amounts))

    def _render(self, where, px, pending=None, skip_lazy=False, keep_canvas=False):
        """Texture of a square (where: EnuSquare: [x0, x0+size] x [y0, y0+size] of an anchor's frame; MercSquare),
        px x px,
        row 0 = north edge, column 0 = west edge (texel centres at (i + 0.5) * size / px).
        Returns (uint8 [px, px, 3], tone-mapped, {source: texels}).

        A warp of the finished source tiles (finished(): de-shadowed, colour-matched, tone-mapped once per
        source tile and kept on disk, so nothing of that is done again for another anchor's tiles): the ENU ->
        lat/lon -> Web-Mercator mapping is evaluated on a MESH_CELLS² grid of cell corners and mapped bilinearly
        in between (Pillow's MESH transform, BILINEAR sampling, PhotoCanvas.warp): the mapping is smooth
        enough that this is exact to well under a texel (second-order error ~ R tan(lat) dphi² / 8 for a cell of
        dphi rad: ~4 m on a 131 km tile at 36 deg, 0.01 of its 512 m texel; nothing measurable on near tiles).
        Each texel takes the first source of the chain whose four bilinear taps all have data. pending: a set that
        collects the colour-match regions (--colormatch) that were not ready, i.e. whose tiles stayed raw here, and
        the de-shadow regions (--deshadow) still to come, as (DS_PENDING, rx, ry).
        The counts also carry "none" (fallback colour), "deshadow" (relit texels) and, with
        --colormatch, "colormatch": the texels of the sources whose mosaic had tiles the colour match
        changed (their colours then come partly from its S2 references: the data credits name them)."""
        cells = min(MESH_CELLS, px)
        cw = px // cells
        if netfetch.NETLOG_STACK:
            netfetch._why.ctx = f"{where.size / px:.2f}m{px}px{type(where).__name__[:4]}"
        grid = _photo_grid(where, cells)
        south, west, north, east, center = grid.bounds()
        polar = max(-south, north) > MAX_LAT
        south, north, clat = (min(89.9, max(-89.9, la)) for la in (south, north, center))
        zw = zoom_for(clat, where.size / px)
        used, error, relit, full = {}, None, 0, False
        g = 0 if GUTTER_FETCH else int(getattr(where, "g", 0) or 0)     # (the gutter: on hand or clamped)
        fast.require(559, "PhotoCanvas")
        canvas = fast._ef.PhotoCanvas(px, g)
        for i, src in enumerate(self.chain):
            last = i == len(self.chain) - 1
            mz, mv = zoom_caps(src, clat)
            if not view_ok(src, zw, mz, mv):
                continue
            z = min(zw, mz)
            if z < src.min_zoom or (skip_lazy and src.lazy):
                continue
            if src.bounds:                  # a regional source elsewhere: not even its mosaic's keys
                bs, bw, bn, be = src.bounds
                if north < bs or south > bn or east < bw or west > be:
                    continue
            while True:
                mesh = grid.project(z, MAX_MOSAIC)
                if mesh is not None or z <= src.min_zoom:
                    break
                z -= 1                      # footprint too large for the zoom: coarser
            if mesh is None:
                continue
            tx0, ty0, _, _ = mesh.tiles
            keys = _mosaic_keys(mesh, src, z)
            if g:
                cx0, cx1, cy0, cy1 = mesh.core_tiles(cells, cw, g, px)
                keys = {t: kk for t, kk in keys.items()
                        if (cx0 <= t[0] <= cx1 and cy0 <= t[1] <= cy1) or self._on_hand(kk)}
            if used:
                # a later source: only the tiles under the texels still unfilled (an all-sea tile of the first is
                # one colour, "missing", and the whole footprint was fetched again from the next: at Bergen EOX's
                # 2016 layer was fetched for 1347 of the 1792 tiles of its 2023 one, on the far field's slowest host)
                need = _unfilled_tiles(canvas, cells, cw, mesh)
                keys = {t: kk for t, kk in keys.items() if t in need}
                if not keys:
                    continue
            try:
                fin = self.finished(keys.values(), pending)
            except ImageryError as e:       # this source is unreachable: the next one may do (not kept: rule K)
                if self.strict:
                    raise
                revisit.fault(here=True)
                error = e
                continue
            tiles, cm_any, jpeg_of = [], False, {}
            for (tx, ty), key in keys.items():
                f = fin.get(key)
                if f is None or (not last and f.uniform):
                    continue                # missing here: the next source fills it
                data, alpha, hole = f.for_mosaic(last)
                if f.is_jpeg:
                    with self._lock:
                        d = self._fin_rgb.get(key)
                        if d is not None and d[0] is f:
                            self._fin_rgb.move_to_end(key)
                            data = d[1]
                        else:
                            jpeg_of[len(tiles)] = (key, f)
                tiles.append((tx - tx0, ty - ty0, data, alpha, hole))
                cm_any |= f.cm
            if not tiles:
                continue
            hits, rh, full, decoded = canvas.warp_mesh(tiles, mesh, cells, cw)
            if decoded:
                with self._lock:
                    for i, rgb in decoded:
                        if i in jpeg_of:
                            key, f = jpeg_of[i]
                            self._fin_rgb[key] = (f, rgb)
                            self._fin_rgb.move_to_end(key)
                    while len(self._fin_rgb) > MEM_DECODED:
                        self._fin_rgb.popitem(last=False)
            if hits:
                used[store_of(src)] = used.get(store_of(src), 0) + int(hits)     # (bngs2fine: bngs2's credit)
                relit += int(rh)
                if cm_any:
                    used["colormatch"] = used.get("colormatch", 0) + int(hits)
            if full:
                break
        if not full and error is not None:
            raise error
        cap = None
        if not full and polar:
            i, j = canvas.holes()
            cap = np.abs(where.texel_lat(i, j, px)) > MAX_LAT
        none, snow = canvas.fill(self.lut[list(FALLBACK_RGB)], self.lut[list(POLAR_RGB)], cap)
        if snow:
            used["polar"] = snow
        if none:
            used["none"] = none
        if relit:
            used["deshadow"] = relit
        return (canvas if keep_canvas else canvas.take_rgb()), used

    def close(self, wait=False):
        """Stop fetching: the fetches queued are dropped. wait: instead the warm thread stops and every fetch already
        queued (urgent and fetch_later's too) is done before this returns: nothing writes in cache_dir after (a
        test's folder removed right after, gate 293: "Directory not empty" with a prefetch still writing)."""
        with self._warm_cv:
            self._closed = True
            self._warm_cv.notify_all()
        if wait:
            if self._warm_thread is not None:
                self._warm_thread.join()
            with self._lock:
                later = self._later_pool
            if later is not None:
                later.shutdown(wait=True)
        if self.deshadow is not None:
            self.deshadow.close()
        if self.colormatch is not None:
            self.colormatch.close()
        # _future holds _lock while submitting. shutdown(cancel_futures=True)
        # holds the executor lock while calling _finish, which takes _lock.
        # Finish any submit and bar new ones before entering the executor.
        # Keep this after the optional drain: queued batches can submit tiles.
        with self._lock:
            self._fetch_closed = True
        if not wait and self._later_pool is not None:
            self._later_pool.shutdown(wait=False, cancel_futures=True)
        for pool in (self.urgent_pool, self.pool):
            pool.shutdown(wait=wait, cancel_futures=not wait)


_FAR_RENDERERS = (Imagery.render, Imagery.render_merc)
_RENDER_WHERE = Imagery.render_where


def render_far(render, *args, **kwargs):
    """Call the provider's public renderer. Only the built-in methods can defer shading and DDS encoding
    on the native canvas. An override (including one calling super()) gets its usual RGB and source counts."""
    if getattr(render, "__func__", None) in _FAR_RENDERERS and \
            getattr(render.__self__.render_where, "__func__", None) is _RENDER_WHERE:
        kwargs["far"] = True
    return render(*args, **kwargs)


class HostPools:
    """Imagery's fetch threads, a pool of `workers` per photo host: one host's queue never holds another's tiles back.
    One pool for all of them queued a cold French teleport's ~2,000 IGN tiles (prefetched at its 50/s) ahead of every
    EOX tile, and their threads waited on IGN's rate: EOX did all its work after IGN's, not beside it (Lille, Caen,
    Montpellier 2026-11-11: EOX ~5/s for the first 60 s, then 30-50/s). Only with BNGE_IMG_HOST_POOLS=1 (it goes with
    BNGE_PREFETCH_PAST_REGIONAL): without IGN's prefetch one pool held nothing back, and the threads of several pools
    (decoding photos under the interpreter lock) stalled the server's event loop for 2 s at times."""

    def __init__(self, workers, prefix):
        self.workers, self.prefix = workers, prefix
        self._pools = {}
        self._lock = threading.Lock()
        self._one = os.environ.get("BNGE_IMG_HOST_POOLS") != "1"

    def of(self, host):
        k = "" if self._one else host
        with self._lock:
            p = self._pools.get(k)
            if p is None:
                p = self._pools[k] = ThreadPoolExecutor(self.workers, thread_name_prefix=self.prefix)
            return p

    def submit(self, fn, *args, **kw):
        return self.of("").submit(fn, *args, **kw)

    def shutdown(self, wait=True, cancel_futures=False):
        with self._lock:
            pools = list(self._pools.values())
        for p in pools:
            p.shutdown(wait=wait, cancel_futures=cancel_futures)


class EnuSquare:
    """The square [x0, x0 + size] x [y0, y0 + size] of an anchor's frame (render's area)."""

    def __init__(self, frame, x0, y0, size):
        self.frame, self.x0, self.y0, self.size = frame, x0, y0, size

    def mesh(self, n):
        import geodesy
        import geotiles
        if type(self.frame) is geodesy.EnuFrame:
            return fast._ef.PhotoGrid.enu(n, self.x0, self.y0, self.size, self.frame.origin, self.frame.rot)
        if type(self.frame) is geotiles.WorldFrame:
            return fast._ef.PhotoGrid.world(n, self.x0, self.y0, self.size, self.frame.lat0, self.frame.lon0)
        # Custom projections supply the lat/lon grid themselves.
        k = np.arange(n + 1) * (self.size / n)
        E, N = np.meshgrid(self.x0 + k, self.y0 + self.size - k)
        lat, lon, _ = self.frame.enu_to_geodetic(E, N, 0.0)
        return fast._ef.PhotoGrid(lat, lon)

    def grid(self, n):
        fast.require(563, "PhotoGrid")
        return self.mesh(n).arrays()

    def texel_lat(self, i, j, px):
        t = self.size / px
        la, _, _ = self.frame.enu_to_geodetic(self.x0 + (j + 0.5) * t, self.y0 + self.size - (i + 0.5) * t, 0.0)
        return la


def _photo_grid(where, cells):
    fast.require(563, "PhotoGrid")
    if type(where) in (EnuSquare, MercSquare):
        return where.mesh(cells)
    return fast._ef.PhotoGrid(*where.grid(cells))


def _mosaic_keys(mesh, src, z):
    tx0, ty0, nx, ny = mesh.tiles
    n = 2 ** z
    return {(tx, ty): (src, z, tx % n, ty) for ty in range(ty0, ty0 + ny) for tx in range(tx0, tx0 + nx)}


def _unfilled_tiles(canvas, cells, cw, mesh):
    return canvas.unfilled_tiles(cells, cw, mesh)


class MercSquare:
    """Web-Mercator tile (z, x, y) and a gutter(px) border round it (render_merc's area): its size the tile's edge
    (m, at its centre's latitude) over the texels the tile covers, times px."""

    def __init__(self, z, x, y, px):
        g = self.g = gutter(px)
        self.z, self.x, self.y = int(z), int(x), int(y)
        self.f0 = -g / (px - 2 * g)                     # the square in tile fractions: [f0, f1]
        self.f1 = 1.0 - self.f0
        lat_c = math.degrees(dmath.atan(dmath.sinh(math.pi * (1.0 - 2.0 * (y + 0.5) / 2 ** z))))
        self.size = EARTH_CIRC * dmath.cos(math.radians(lat_c)) / 2 ** z * (self.f1 - self.f0)

    def _ll(self, fx, fy):
        w = float(2 ** self.z)
        lon = (self.x + fx) / w * 360.0 - 180.0
        lat = np.degrees(dnp.arctan(dnp.sinh(np.pi * (1.0 - 2.0 * (self.y + fy) / w))))
        return lat, lon

    def mesh(self, n):
        return fast._ef.PhotoGrid.mercator(n, self.z, self.x, self.y, self.f0, self.f1)

    def grid(self, n):
        fast.require(563, "PhotoGrid")
        return self.mesh(n).arrays()

    def texel_lat(self, i, j, px):
        t = (self.f1 - self.f0) / px
        return self._ll(self.f0 + (j + 0.5) * t, self.f0 + (i + 0.5) * t)[0]


# --- texture gutter ----------------------------------------------------------------------
def require_texture_gutter():
    """Reject an incomplete install before creating workers or generating textures."""
    fast.require(742, "terrain texture gutter")
    fast.require_abi("TEXTURE_GUTTER_ABI", 1, "terrain texture gutter")
    if not all(callable(getattr(fast._ef, name, None)) for name in ("texture_gutter", "gutter_square", "gutter_uv")):
        raise fast.NativeMissing(f"Missing terrain texture gutter kernels. {fast.REBUILD}")
    return fast._ef


# Keep imagery importable for tools that inspect sources without loading earthfast.
_texture_kernels = require_texture_gutter() if fast._ef is not None else None


def gutter(px):
    """Texels outside the footprint on each side. The engine's WRAP sampler would otherwise
    blend in the opposite edge at tile boundaries. Eight texels protect mip levels 0 to 3."""
    return (_texture_kernels or require_texture_gutter()).texture_gutter(px)


gutter_px = gutter      # (where a parameter named gutter hides it)


def gutter_square(x0, y0, size, px):
    """Rendered square including the border on both sides."""
    try:
        return (_texture_kernels or require_texture_gutter()).gutter_square(x0, y0, size, px)
    except ZeroDivisionError:
        if isinstance(size, int):
            raise ZeroDivisionError("division by zero") from None
        raise


def gutter_uv(planar, px):
    """Inset UV0 in the input's memory order. A scalar coordinate returns a NumPy scalar."""
    a = np.asarray(planar, np.float64)
    # Like a NumPy ufunc, ignore broadcast strides when ordering the output axes.
    out = np.empty(a.shape) if a.flags.c_contiguous else np.nditer([a, None], flags=["zerosize_ok"]).operands[1]
    (_texture_kernels or require_texture_gutter()).gutter_uv(a, px, out)
    value = out if out.ndim else out[()]
    # A zero width uses NumPy's scalar or array divide-by-zero handler.
    return value / px if px == 0 else value


# --- DDS ---------------------------------------------------------------------------------
DDS_MAGIC = b"DDS "
DDSD_CAPS, DDSD_HEIGHT, DDSD_WIDTH, DDSD_PIXELFORMAT = 0x1, 0x2, 0x4, 0x1000
DDSD_MIPMAPCOUNT, DDSD_LINEARSIZE = 0x20000, 0x80000
DDPF_FOURCC = 0x4
DDSCAPS_COMPLEX, DDSCAPS_TEXTURE, DDSCAPS_MIPMAP = 0x8, 0x1000, 0x400000
DDS_HEADER = 128                    # magic + 124-byte header


def dxt1_size(w, h):
    return max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * 8


# Mip levels (LOD research 2026-10-14: the plain sRGB 2 x 2 box is the softest possible chain, and ground at a
# grazing angle is drawn from the small levels): averaged in linear light (dark detail does not swallow light
# detail) and each smaller level sharpened a little (MIP_SHARPEN, a 3 x 3 unsharp mask).
MIP_SHARPEN = 0.35
_TO_LIN = (dnp.power(np.arange(256) / 255.0, 2.2)).astype(np.float32)


def mip_arrays(rgb):
    """[level 0, 1, ...] (uint8 [h, w, 3] arrays) down to 1 x 1 of a power-of-two image: linear-light 2 x 2
    averages, each level from the previous unsharpened one, then sharpened by MIP_SHARPEN."""
    rgb = np.asarray(rgb, np.uint8)
    fast.require(0, "mip_levels")       # the Rust loop (float32 maths)
    return [rgb] + list(fast._ef.mip_levels(np.ascontiguousarray(rgb), _TO_LIN, float(MIP_SHARPEN)))


def mip_chain(img):
    """[level 0, 1, ...] PIL images down to 1 x 1 (mip_arrays)."""
    return [Image.fromarray(a, "RGB") for a in mip_arrays(np.asarray(img.convert("RGB")))]


def encode_dds(rgb, srgb=False, fade=None):
    """DDS bytes of an RGB image (uint8 [h, w, 3], power-of-two sides): DXT1 (BC1, no alpha)
    with the full mip chain (mip_arrays' chain, in integers: within one sRGB step of it), in one Rust call
    (earthfast.encode_photo_dds, bc1fast.rs: ISPC's BC1 kernels on the CPU, ~10x our own encoder at its quality and
    faster than the GPU's round trip, which the game's frames paid for on a Steam Deck: no GPU here since 287).
    srgb: the same blocks under a DX10 header as DXGI_FORMAT_BC1_UNORM_SRGB (FAR_SRGB).
    fade (canopy rgb, texel m): the generated ground's mip fade (genground.write_far_dds): each mip of rgb and of the
    canopy version (the same chain) blended by genground.fade_weights, then encoded as dds_levels does (byte for byte
    the same with every weight 1)."""
    fast.require(559, "encode_photo_dds")
    if fade is not None:
        import genground
        fade = (np.asarray(fade[0], np.uint8), float(fade[1]), genground.FADE_NEAR_M, genground.FADE_FAR_M)
    return fast._ef.encode_photo_dds(np.asarray(rgb, np.uint8), _TO_LIN, MIP_SHARPEN, bool(srgb), fade)


# The far tiles' photos (2026-11-16, the near/far ground border the user saw in the mountains): the game drew them with
# a version 1.0 Material, whose legacy lighting left their shaded and mid-dark ground ~10-12 % darker than the same photo
# on the terrain block's v1.5 material (Stelvio: the block 105 luma, the far tiles 94; the far tiles as v1.5 materials
# reading the same blocks as sRGB, 106: ~/bnge-tests/texlayer). A v1.5 Material reads a plain DXT1 as linear (washed out),
# so the far tiles' textures are tagged sRGB (the GPU decodes them like the block's BC7_UNORM_SRGB photo) and the mod
# draws a tile whose texture is tagged so with a v1.5 Material (satmat.lua). BNE_FAR_SRGB=off: the plain DXT1 and the
# 1.0 Material, as before.
DXGI_BC1_UNORM_SRGB = 72
FAR_SRGB = os.environ.get("BNE_FAR_SRGB", "on").strip().lower() not in ("off", "0", "false", "no")


def write_dds(path, rgb, srgb=False, fade=None):
    """encode_dds() to path atomically; returns the file size."""
    data = encode_dds(rgb, srgb, fade)
    tmp = staging.tmp_for(path)
    with open(tmp, "wb") as f:
        f.write(data)
    staging.replace(tmp, path)
    return len(data)


def write_picture_dds(path, png_bytes):
    """A drawn picture (PNG bytes of any size: a sign's face) to path as a DDS the game takes as it is (write_dds, its sides
    stretched up to powers of two: the faces are mapped 0-1 over their boards). A PNG in the session folder goes through
    the engine's texture cooker at run time, and the cooker deadlocked the game for good ("TextureCooker| Texture[] started
    importing": direction signs at Heide 2026-11-05, the bus and railway stations' boards on cold teleports 2026-11-11).
    Returns the file size."""
    import io
    from PIL import Image
    with Image.open(io.BytesIO(bytes(png_bytes))) as im:
        im = im.convert("RGB")
        w, h = im.size
        pw, ph = 1 << max(2, (w - 1).bit_length()), 1 << max(2, (h - 1).bit_length())
        if (pw, ph) != (w, h):
            im = im.resize((pw, ph), Image.LANCZOS)
        rgb = np.asarray(im, np.uint8)
    return write_dds(path, rgb)


def read_dds_info(data):
    """(width, height, mip count, fourcc, [level byte sizes]) of a DXT1 DDS (for tests/checks)."""
    if data[:4] != DDS_MAGIC:
        raise ValueError("not a DDS file")
    size, flags, h, w, linear, depth, mips = struct.unpack_from("<7I", data, 4)
    fourcc = data[84:88]
    mips = mips if flags & DDSD_MIPMAPCOUNT else 1
    sizes = []
    for k in range(max(1, mips)):
        sizes.append(dxt1_size(max(1, w >> k), max(1, h >> k)))
    return w, h, mips, fourcc, sizes
