"""The project's own tile host (the user, 2026-11-07: "sure lets setup the r2 stuff"): Cloudflare R2 behind its CDN at
CDN_BASE, tile packs (tilepack.py) built by the data repo's GitHub Action. A switch file in the data repo
(SWITCH_URL, cdn.json) turns each dataset on or off for every player (the kill switch: R2 bills per request and has no
spending cap), read at the server's start and every SWITCH_TTL_S; unreachable or off: the original sources as before.

    cdn.json: {"imagery": {"bngs2": {"enabled": true}},
               "dem": {"bngmt": {"enabled": true, "release": "0.0.13"}}}
    cdn.json: {"imagery": {"bngs2": {"enabled": true, "max_zoom": 13}}, ...}   # the zoom-13 WebP packs too

"max_zoom" (default 12, the JPEG packs) raises bngs2's finest zoom (imagery.set_s2_max_zoom: max_zoom and
max_view_zoom, in this process and the block workers it spawns): the far rings of that zoom take its packs instead
of EOX's tiles. Read once at the server's start, so a change reaches a player at their next start.

With bngs2 on, its second place (imagery "bngs2fine": the same packs enlarged, enlarge_only) goes right after USGS:
the views finer than the packs take them where USGS has nothing, EOX's 2016 mosaic only at sea, past the packs'
latitude and wherever no pack exists (EOX's 2018+ mosaics are CC BY-NC-SA: none in the chain since 2026-11-23).
"fine": false ({"imagery": {"bngs2": {"enabled": true, "fine": false}}}) leaves it out: EOX 2016 draws those views
(blurrier, but none of the 2021 composite's snow and cloud in the Alps and the Arctic, ~/bnge-tests/eoxswap/sheets);
BNGE_S2_FINE=0 / 1 overrides the switch.

"max_lat" (a number: for max_zoom; or {"14": 50, ...} per zoom): the packs of that zoom end at that latitude (the z14
packs are built to 50 degrees: tiles.yml max_lat); farther out bngs2's finest zoom is the next coarser one
(imagery.zoom_caps), as before the switch raised it there.

"bngaer" ({"imagery": {"bngaer": {"enabled": true}}}): the 1 m aerial packs (aerialpacks.py) first in the chain, where
their coverage files list packs; elsewhere the live sources as before, and the mini PC asked to build the place's cell
("request": false: never asked). Left out when this build's Pillow cannot decode AVIF. BNGE_AERIAL=off / on overrides
the switch (tests).

"decisions" ({"decisions": {"enabled": true}}): the shared decision archives (decisions.py: road plans and cell facts
built and signed by the project's builder for each release); BNGE_DECISIONS=on / off overrides the switch.

"lidarz" ({"lidarz": {"enabled": true}}): the lidar road heights per map cell (lidarz.py: what the server's roadz
measures in the USGS 3DEP point clouds, built and signed by the project's builder); BNGE_LIDARZ=on / off overrides
the switch.

"overture" ({"overture": {"release": "2026-12-16.0"}}): the Overture release the map data is read from instead of the
build's own (overture.RELEASE), once the project's pipeline has built its products. Not read here: the server's
supervisor decides it once per app session (overturepick.Pick: listed in Overture's STAC catalogue, a schema this
build reads, one short deadline) and hands it to every server it starts (overturepick.RELEASE_ENV). The switch file
is not signed: the most an edit of it can do is pick a release Overture lists, of a schema this build reads.

"bnwt" ({"bnwt": {"enabled": true, "release": "2026-11-18.0"}}): the prepacked Overture input tiles (bnwt.py) read
from the tile host in place of Overture's own tiles and parquet; the release the archives were built from, which must
be the one this process reads (overture.effective: another, the sources as before). BNGE_BNWT_URL (a base URL, or
"off") overrides it.

"cip" ({"cip": {"enabled": true, "release": "2026-11-18.0", "build": "6f0baf33df92ef53"}}): architecture v2's compact
per-cell inputs (cip.py) from the tile host; "build" (optional) names the build, else the release's latest.json does.
A build made by other code (cip.code_inputs) is refused by the reader, as with BNE_V2_CIP=on. BNE_V2_CIP (on / off)
and BNE_V2_CIP_BUILD override it.

"radar" ({"radar": {"clouds": true}}): the volumetric cloud settings (the mod's cloudctl.lua, the engine patch
cloudctl), sent to the game at its hello and whenever the pose check (every 15 s) sees it change: clouds_on, the copy
on disk at any age (stale-if-error), refreshed through switch() in the background once past SWITCH_TTL_S.

"dem" / "bngmt": Mapterhorn's z0-12 elevation tiles repacked (dem.MT_CDN_*, the data repo's dem workflow), the release
the packs were built from; the server's BNGE_DEM_CDN (a release, or "off") overrides it.
"""
import logging
import os  # noqa: F401  (host API for tilepacks.rs)
import threading
import time  # noqa: F401  (host API for tilepacks.rs)

import aerialpacks as aerialpacksmod  # noqa: F401  (host API for tilepacks.rs)
import imagery as imagerymod  # noqa: F401  (host API for tilepacks.rs)
import netfetch  # noqa: F401  (host API for tilepacks.rs)
from mtrelease import release_ok  # noqa: F401  (host API for tilepacks.rs)
import overturepick  # noqa: F401  (host API for tilepacks.rs)

log = logging.getLogger("earthd.cdn")

CDN_BASE = imagerymod.CDN_BASE
# (in the data repo itself, read raw: a commit flips it for everyone within ~an hour, no site rebuild)
SWITCH_URL = overturepick.SWITCH_URL     # (BNGE_CDN_SWITCH, else the data repo's cdn.json)
SWITCH_TTL_S = overturepick.SWITCH_TTL_S
CDN_HOST = CDN_BASE.split("://", 1)[-1].split("/", 1)[0]
S2 = imagerymod.SOURCES["bngs2"]
S2_FINE = "bngs2fine"       # its tiles enlarged for the finer views: right after BEFORE
BEFORE = "usgs"             # the chain position: ahead of this source (after the regional and NAIP ones)


_refresh = {"lock": threading.Lock(), "backoff": netfetch.Backoff(SWITCH_TTL_S / 6, SWITCH_TTL_S)}


_tp_api = None
_tp_ctx = None


def _tp_native():
    global _tp_api, _tp_ctx
    import fast
    import sys
    fast.require(703, "tile packs and dataset selection")
    if getattr(fast._ef, "TILE_PACKS_ABI", None) != 2:
        raise fast.NativeMissing("Rebuild earthfast for tile packs. " + fast.REBUILD)
    _tp_ctx = sys.modules[__name__]
    _tp_api = fast._ef
    return _tp_api


def _tp_switch_except(error, callback, *args):
    # Host callbacks and context managers must see the active exception.
    try:
        raise error
    except BaseException:
        return callback(*args)


def switch(fetcher, cache_dir):
    """The switch file's dict (from the net at most every SWITCH_TTL_S, else the copy on disk), {} when unknown.
    An older copy on disk is used when the net fails (stale-if-error: no build faulted, netfetch.stale_ok), and the net
    is asked again only after a backoff (the server's start reads the switch four times: one try, not four)."""
    # (the lock and the request wait here, not under a native call: a daemon thread's Rust frames hold up the exit)
    native = _tp_api or _tp_native()
    path, doc, old = native.tp_switch_copy(_tp_ctx, cache_dir)
    if doc is not None:
        return doc
    with netfetch.request_lock(_refresh["lock"]):
        if not native.tp_switch_due(_tp_ctx, old is not None):
            return old
        try:
            with netfetch.stale_ok(old is not None):
                doc = overturepick.get_switch(
                    lambda url: fetcher.get(url, kind="demand", max_bytes=overturepick.SWITCH_MAX_BYTES).body)
            return native.tp_switch_keep(_tp_ctx, path, doc)
        except netfetch.RequestCancelled:
            raise
        except Exception as e:
            return native.tp_switch_failed(_tp_ctx, old, e)


_clouds = {"lock": threading.Lock(), "thread": None, "next": 0.0}
CLOUDS_RETRY_S = SWITCH_TTL_S / 6       # (switch()'s backoff base: it has none of its own while no copy exists)


def clouds_on(cache_dir, fetcher=None):
    """The volumetric cloud settings opt-in ({"radar": {"clouds": true}}), read by the companion connection's pose
    check every 15 s for as long as a session lasts. The copy on disk counts at any age, as switch()'s stale-if-error
    does for every other switch (a copy past SWITCH_TTL_S read as off turned the clouds back to stock an hour into a
    session, when the server's start had been the only refresh). With a fetcher, a copy past SWITCH_TTL_S (or none)
    is refreshed through switch() itself, so through its backoff and lock, in a thread of its own: this caller never
    waits for the net, and the next check reads what the refresh kept. Missing or malformed: off."""
    return (_tp_api or _tp_native()).tp_clouds_on(_tp_ctx, cache_dir, fetcher)


def _refresh_clouds(fetcher, cache_dir):
    """switch() in a daemon thread, one at a time and at most every CLOUDS_RETRY_S (its backoff then decides whether
    the net is asked at all)."""
    def run():
        try:
            switch(fetcher, cache_dir)
        except Exception as e:          # (switch() keeps the copy on disk; the next check tries again)
            log.info("cdn: the cloud switch's refresh: %s: %s", type(e).__name__, e)
    return (_tp_api or _tp_native()).tp_refresh_clouds(_tp_ctx, run)


AER = "bngaer"


def _max_lat(on, max_zoom):
    """The switch's "max_lat" as {zoom: degrees}; None when absent or unreadable."""
    return (_tp_api or _tp_native()).tp_max_lat(_tp_ctx, on, max_zoom)


def chain(names, fetcher, cache_dir):
    """The imagery chain (source names) with the CDN's sources the switch turns on, each where it belongs."""
    names = list(names)
    doc = switch(fetcher, cache_dir)
    return (_tp_api or _tp_native()).tp_chain(_tp_ctx, names, doc)


def dem_release(fetcher, cache_dir):
    """The Mapterhorn pack release the switch turns on ("dem" -> "bngmt"), or None."""
    doc = switch(fetcher, cache_dir)
    return (_tp_api or _tp_native()).tp_dem_release(_tp_ctx, doc)


def decisions_on(fetcher, cache_dir):
    """Does the switch turn the shared decision archives on ({"decisions": {"enabled": true}}: decisions.py)?"""
    doc = switch(fetcher, cache_dir)
    return (_tp_api or _tp_native()).tp_decisions_on(_tp_ctx, doc)


def lidarz_on(fetcher, cache_dir):
    """Does the switch turn the lidar road heights product on ({"lidarz": {"enabled": true}}: lidarz.py)?"""
    doc = switch(fetcher, cache_dir)
    return (_tp_api or _tp_native()).tp_lidarz_on(_tp_ctx, doc)


def snowpack_version(fetcher, cache_dir):
    """The snow pack version enabled by the shared CDN switch."""
    doc = switch(fetcher, cache_dir)
    return (_tp_api or _tp_native()).tp_snowpack_version(_tp_ctx, doc)


def _word_ok(v):
    return (_tp_api or _tp_native()).tp_word_ok(_tp_ctx, v)


def bnwt_base(fetcher, cache_dir, release):
    """The tile host's base URL when the switch turns the BNWT archives of this process's Overture release on
    ({"bnwt": {"enabled": true, "release": ...}}), else None (the sources as before)."""
    doc = switch(fetcher, cache_dir)
    return (_tp_api or _tp_native()).tp_bnwt_base(_tp_ctx, doc, release)


def cip_build(fetcher, cache_dir, release):
    """(base URL, build or None) when the switch turns the CIP cells of this process's Overture release on
    ({"cip": {"enabled": true, "release": ..., "build": ...}}), else None. No "build": the release's latest.json."""
    doc = switch(fetcher, cache_dir)
    return (_tp_api or _tp_native()).tp_cip_build(_tp_ctx, doc, release)
