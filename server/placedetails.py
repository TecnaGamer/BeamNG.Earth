"""The modding API's place details (api.placeDetails in the mod's api.lua, docs/ADDONS.md "Place details"): the
address, phones, websites, socials, emails, brand and category path of a few places an add-on already has from
api.places, for a card about the place the player is passing (a drive-by info mode, a career's job board).

The map cells' places layer keeps only what the world's own readers use (names, categories, brand, status,
confidence: mapdata slims it for memory), so the details are read back from Overture's own place tile on disk
instead, the one the cell was built from. The Rust reader decodes place tags and retains a small LRU. It never
downloads a missing tile.

Request {type="place_details", id, places=[{id, lat, lon}, ...]} (at most DETAILS_MAX; lat / lon as api.places gave
them) -> place_details_result {id, details, missing, error}:
  details  [{id, name, category, taxonomy, hierarchy, brand {name, wikidata}, address {freeform, locality,
           postcode, region, country}, phones, websites, socials, emails, open, confidence, sources}, ...] in the
           order asked; lists capped (LIST_MAX), strings cleaned and capped (TEXT_MAX), only http(s) links
  missing  [id, ...] the places not found in a tile on disk
Every field comes from Overture (CDLA Permissive 2.0 / ODbL by source: `sources` names each one's licence, for the
add-on's credits)."""
import gzip
import json
import re
import struct  # noqa: F401  Used by the native lookup for struct.error.
import sys
import threading  # noqa: F401  Lock factory for the native lookup.
import zlib  # noqa: F401  Native lookup checks zlib.error.
from collections import OrderedDict  # noqa: F401  Native LRU factory.

import mapcells
import pmtiles

DETAILS_MAX = 20
TEXT_MAX = 200
LIST_MAX = 4
ID_MAX = 64
TILES_KEPT = 24                 # decoded tiles (a few MB at most: one tile's tags are ~0.5 MB of Python strings)
LAYER = "place"                 # the places archive's MVT layer
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_URL = re.compile(r"^https?://[^\s\"'<>]+$", re.I)
_EMAIL = re.compile(r"^[^@\s\"'<>]+@[^@\s\"'<>]+\.[^@\s\"'<>]+$")


def _pd_native():
    import fast
    fast.require(703, "place details")
    if getattr(fast._ef, "PLACE_DETAILS_ABI", None) != 1:
        raise fast.NativeMissing("Place details requires PLACE_DETAILS_ABI 1. Rebuild the native module.")
    return fast._ef


def _varint(b, i):
    return _pd_native().pd_varint(b, i)


def _fields(b):
    yield from _pd_native().pd_fields(b)


def _value(b):
    return _pd_native().pd_value(b)


def decode_tile(raw, layer=LAYER):
    """Map place IDs to their tags from compressed or raw tile bytes."""
    return _pd_native().pd_decode_tile(raw, layer, gzip)


def request_id(msg):
    """Return an integer protocol correlation ID or None."""
    return _pd_native().pd_request_id(msg)


def request(msg):
    """Return unique places in request order or the first validation error."""
    return _pd_native().pd_request(msg, DETAILS_MAX, ID_MAX, mapcells.MAX_LAT)


def _json(v):
    return _pd_native().pd_json(v, json)


def _text(v):
    return _pd_native().pd_text(v, _CTRL, TEXT_MAX)


def _strings(v, ok=None):
    return _pd_native().pd_strings(v, ok, json, _CTRL, TEXT_MAX, LIST_MAX)


def details(tags):
    """Return the public fields of one place in protocol order."""
    return _pd_native().pd_details(tags, json, _CTRL, _URL, _EMAIL, TEXT_MAX, LIST_MAX)


def tile_on_disk(archive, z, x, y):
    """Use only the reader's memory and the tile on disk."""
    return _pd_native().pd_tile_on_disk(pmtiles, archive, z, x, y)


class Lookup:
    """Place details cached by archive release and tile, with reads outside the lock."""

    def __init__(self, tile_bytes, kept=TILES_KEPT, release=""):
        _pd_native().pd_lookup_init(sys.modules[__name__], self, tile_bytes, kept, release, lambda: release)

    def _tile(self, key):
        return _pd_native().pd_lookup_tile(sys.modules[__name__], self, key)

    def _tags(self, key, pid):
        return _pd_native().pd_lookup_tags(self, key, pid)

    def find(self, wanted):
        return _pd_native().pd_lookup_find(sys.modules[__name__], self, wanted)


EDGE_DEG = 1e-6     # api.places rounds the coordinates to six decimal places


def _near_cells(lat, lon, own):
    return _pd_native().pd_near_cells(mapcells, EDGE_DEG, lat, lon, own)
