"""Whole-route planning for the world map's GPS (the user, 2026-10-14: "have the server plan out the whole route so
it can work with much longer distances").

The game's own road graph (navgraph.py) only covers ~1 km around the player, so the route itself comes from OSRM
on OpenStreetMap data, the FOSSGIS-hosted instance (https://routing.openstreetmap.de; fair use: a valid
User-Agent, at most ~1 request a second, no bulk use; netfetch's routing.openstreetmap.de policy). One request per
destination (and per re-route when the player leaves the route); the geometry is simplified and sent to the mod,
which draws it on the map and steers the stock route arrows along it on its local graph (gps.lua).
"""
import json
import sys

import fast
import netfetch

# "Avoid highways" (GitHub #330): FOSSGIS's OSRM has no exclude=motorway, its Valhalla has use_highways=0 (a trip over
# 1500 km crow-fly is refused there: the normal route is used, like for any other failure)
VALHALLA_URL = "https://valhalla1.openstreetmap.de/route?json="
OSRM_URL = "https://routing.openstreetmap.de/routed-car/route/v1/driving/{coords}" \
           "?overview=full&geometries=geojson&steps=true"
# Waypoints between the start and the destination (GitHub #935 / #886: a charging stop, a route with several stops):
# OSRM's own intermediate coordinates, at most MAX_VIA of them (one request for the whole trip, the FOSSGIS fair use).
MAX_VIA = 10
# The most an OSRM answer may be, on the wire and decoded (netfetch.Fetcher.get max_bytes), checked before any JSON
# decode: a larger one is refused (netfetch.TooLarge) and the route fails like any other fetch failure, not asked
# again. Before, a gzip answer could decode to 256 MiB (netfetch.GZIP_MAX_BYTES) and a plain one had no limit (Codex
# r323 P1-1). Sizes (estimates, not measured with this URL): NY->LA, 4,497 km with 34,642 vertices and 1,747
# intersections (docs/research/2026-10-10-long-distance-gps.md), is ~1.9 MB as geojson (the vertices twice: overview
# and steps) = ~0.4 KB/km; an 8.6 km Paris route is 36 KB = 4.1 KB/km. 16 MiB (the user's choice)
# is ~40,000 km of route at the NY->LA density but only ~4,100 km at the Paris (dense city) density; NY->LA itself
# is ~1.9 MB, far under it.
OSRM_MAX_BYTES = 16 * 1024 * 1024
SIMPLIFY_M = 4.0
MAX_POINTS = 6000
ATTRIBUTION = "Routing: OSRM (FOSSGIS), data (c) OpenStreetMap contributors (ODbL)"


BEARING_RANGE = 60          # degrees either side of the car's heading the start may take


fast.require(716, "route providers")
_provider = fast._ef
if getattr(_provider, "ROUTE_PROVIDER_ABI", None) != 2:
    raise fast.NativeMissing(f"route providers need ROUTE_PROVIDER_ABI 2: {fast.REBUILD}")


def url(lat0, lon0, lat1, lon1, bearing=None, via=()):
    """bearing: the car's heading (compass degrees): the route starts on a road the car can follow that way. via:
    [(lat, lon)] the route passes through on the way, in order (at most MAX_VIA)."""
    return _provider.osrm_url(OSRM_URL, (lat0, lon0, lat1, lon1), bearing, via, MAX_VIA, BEARING_RANGE)


fast.require(703, "route geometry")
_geo = fast._ef
if getattr(_geo, "ROUTE_GEOMETRY_ABI", None) != 1:
    raise fast.NativeMissing(f"route geometry needs ROUTE_GEOMETRY_ABI 1: {fast.REBUILD}")


def simplify(points, tol_m=SIMPLIFY_M):
    """Select original vertices with iterative Ramer-Douglas-Peucker on a continuous longitude."""
    return _geo.route_simplify(points, tol_m)


def resample(points, max_points=120, min_step_m=50.0):
    """Equally spaced elevation samples (lat, lon, distance in metres), including the last point."""
    return _geo.route_profile_samples(points, max_points, min_step_m)


fast.require(716, "route instructions")
_directions = fast._ef
if getattr(_directions, "DIRECTIONS_ABI", None) != 2:
    raise fast.NativeMissing(f"route instructions need DIRECTIONS_ABI 2: {fast.REBUILD}")


def _steps(legs):
    """OSRM maneuvers and first-intersection lanes, with cumulative route offsets."""
    return _directions.route_steps(legs)


fast.require(716, "route responses")
_replies = fast._ef
if getattr(_replies, "ROUTE_RESPONSE_ABI", None) != 2:
    raise fast.NativeMissing(f"route responses need ROUTE_RESPONSE_ABI 2: {fast.REBUILD}")


def parse(data):
    """OSRM overview, step and leg records in game order."""
    return _replies.route_parse_osrm(sys.modules[__name__], data)


def valhalla_url(lat0, lon0, lat1, lon1, heading=None):
    return _provider.valhalla_url(VALHALLA_URL, (lat0, lon0, lat1, lon1), heading, json.dumps)


SHAPE_MAX_CHARS = _geo.ROUTE_SHAPE_MAX_CHARS     # an encoded shape longer than this is refused (~200k points, a 4,000 km drive's)
SHAPE_MAX_SHIFT = _geo.ROUTE_SHAPE_MAX_SHIFT            # 7 groups of 5 bits: more is no coordinate (an endless varint)

VALHALLA_MAX_LOCATIONS = 10


def valhalla_bus_url(points, heading=None):
    return _provider.bus_url(VALHALLA_URL, points, heading)




class ValhallaUnavailable(Exception):
    """Valhalla's answer could not be used (malformed, oversized): the normal route, with no "no route" note."""


def decode_polyline(s, precision=6):
    """[(lat, lon)] of an encoded polyline (Valhalla's shape). Raises ValueError when it is cut short, too long, has a
    character outside the encoding's range or an overlong number, or leaves the lat / lon ranges."""
    if not isinstance(s, str) or len(s) > SHAPE_MAX_CHARS:
        raise ValueError("bad shape")
    return _geo.route_decode(s, {5: 5, 6: 6}.get(precision, 0))


def parse_valhalla(data):
    """Use the original decoded shape for turn indexes, simplifying only the overview."""
    return _replies.route_parse_valhalla(sys.modules[__name__], data)


def parse_valhalla_trip(data):
    """Join bus legs, keeping maneuver offsets relative to the start of the trip."""
    return _replies.route_parse_trip(sys.modules[__name__], data)




def _sign_text(sign, key, limit=3):
    """The first texts of a Valhalla sign's elements ("exit_number_elements": [{"text": "12"}, ...]), joined; "" without
    them. Pure."""
    rows = sign.get(key) if isinstance(sign, dict) else None
    texts = [e["text"] for e in rows if isinstance(e, dict) and isinstance(e.get("text"), str) and e["text"]] \
        if isinstance(rows, list) else []
    return ", ".join(texts[:limit])


def valhalla_steps(maneuvers, pts):
    """Translate Valhalla maneuvers into the game's OSRM step format."""
    return _directions.route_valhalla_steps(maneuvers, pts)


def via_points(raw):
    """Return at most MAX_VIA valid (latitude, longitude) pairs."""
    return _directions.route_via(raw, MAX_VIA)


def plan(lat0, lon0, lat1, lon1, net=None, bearing=None, via=(), avoid_highways=False, profile=None):
    """The road route from (lat0, lon0) to (lat1, lon1) (blocking) through via [(lat, lon)] in order, starting the way
    bearing points if it can (else without it). avoid_highways (only without via): Valhalla's route without
    motorways, {..., "avoided": True}; without its answer the normal route, "avoided": False. profile "bus" (a bus
    line, busline.lua): Valhalla's bus route through the stops, {..., "profile": "bus"}; without its answer the normal
    route. Raises netfetch.FetchError or ValueError."""
    net = net if net is not None else netfetch.default_fetcher()
    return _provider.route_plan(net, sys.modules[__name__], (lat0, lon0, lat1, lon1), bearing, via, bool(avoid_highways), profile)
