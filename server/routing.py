"""Whole-route planning for the world map's GPS (the user, 2026-10-14: "have the server plan out the whole route so
it can work with much longer distances").

The game's own road graph (navgraph.py) only covers ~1 km around the player, so the route itself comes from OSRM
on OpenStreetMap data, the FOSSGIS-hosted instance (https://routing.openstreetmap.de; fair use: a valid
User-Agent, at most ~1 request a second, no bulk use; netfetch's routing.openstreetmap.de policy). One request per
destination (and per re-route when the player leaves the route); the geometry is simplified and sent to the mod,
which draws it on the map and steers the stock route arrows along it on its local graph (gps.lua).
"""
import json
import math
import sys
import urllib.parse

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


fast.require(726, "route providers")
_provider = fast._ef
if getattr(_provider, "ROUTE_PROVIDER_ABI", None) != 1:
    raise fast.NativeMissing(f"route providers need ROUTE_PROVIDER_ABI 1: {fast.REBUILD}")


def url(lat0, lon0, lat1, lon1, bearing=None, via=()):
    """bearing: the car's heading (compass degrees): the route starts on a road the car can follow that way. via:
    [(lat, lon)] the route passes through on the way, in order (at most MAX_VIA)."""
    return _provider.osrm_url(OSRM_URL, (lat0, lon0, lat1, lon1), bearing, via, MAX_VIA, BEARING_RANGE)


fast.require(726, "route geometry")
_geo = fast._ef
if getattr(_geo, "ROUTE_GEOMETRY_ABI", None) != 1:
    raise fast.NativeMissing(f"route geometry needs ROUTE_GEOMETRY_ABI 1: {fast.REBUILD}")


def simplify(points, tol_m=SIMPLIFY_M):
    """Select original vertices with iterative Ramer-Douglas-Peucker on a continuous longitude."""
    return _geo.route_simplify(points, tol_m)


def resample(points, max_points=120, min_step_m=50.0):
    """Equally spaced elevation samples (lat, lon, distance in metres), including the last point."""
    return _geo.route_profile_samples(points, max_points, min_step_m)


fast.require(726, "route instructions")
_directions = fast._ef
if getattr(_directions, "DIRECTIONS_ABI", None) != 1:
    raise fast.NativeMissing(f"route instructions need DIRECTIONS_ABI 1: {fast.REBUILD}")


def _steps(legs):
    """OSRM maneuvers in leg order, independent of the simplified overview's vertices (GitHub #1075): directions.rs."""
    return _directions.route_steps(legs)


fast.require(726, "route responses")
_replies = fast._ef
if getattr(_replies, "ROUTE_RESPONSE_ABI", None) != 1:
    raise fast.NativeMissing(f"route responses need ROUTE_RESPONSE_ABI 1: {fast.REBUILD}")


def parse(data):
    """{points: [[lat, lon], ...], dist (m), dur (s)} of an OSRM route response, or raises ValueError. "slack": the
    tolerance (m) of a very long route's coarser line, which may be this far off the road (gps.lua takes no car on the
    road for a stray)."""
    return _replies.route_parse_osrm(sys.modules[__name__], data)


def valhalla_url(lat0, lon0, lat1, lon1, heading=None):
    return _provider.valhalla_url(VALHALLA_URL, (lat0, lon0, lat1, lon1), heading, json.dumps)


VALHALLA_MAX_LOCATIONS = 10     # the public server's ("Exceeded max locations: 10", error 150; 2026-11-17)


def valhalla_bus_url(points, heading=None):
    """Valhalla's bus route through points [(lat, lon)] in order (a bus line's stops: costing "bus" drives the
    bus-only streets a car may not, Frölundagatan in Göteborg 421 m where a car goes round by 1.3 to 3 km, measured
    2026-11-17), the first leaving the way heading points."""
    locs = [{"lat": float(la), "lon": float(lo)} for la, lo in points]
    if heading is not None:
        locs[0]["heading"] = int(heading) % 360
    q = {"locations": locs, "costing": "bus"}
    return VALHALLA_URL + urllib.parse.quote(json.dumps(q, separators=(",", ":")))


SHAPE_MAX_CHARS = _geo.ROUTE_SHAPE_MAX_CHARS    # an encoded shape longer is refused (~200k points, a 4,000 km drive's)
SHAPE_MAX_SHIFT = _geo.ROUTE_SHAPE_MAX_SHIFT    # 7 groups of 5 bits: more is no coordinate (an endless varint)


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


def _nonnegative(value, default=0.0):
    return float(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else default


def parse_valhalla_trip(data):
    """parse_valhalla's answer for a trip of one leg or more (a route through waypoints): the legs' shapes joined, and
    with two legs or more each one's [length m, time s] as "legs" and its steps numbered by leg. Raises ValueError (no
    route) or ValhallaUnavailable (an answer that cannot be used). Pure."""
    trip = data.get("trip") if isinstance(data, dict) else None
    if isinstance(data, dict) and ("error_code" in data or "error" in data) and trip is None:
        raise ValueError("no route (valhalla)")
    if not isinstance(trip, dict):
        raise ValhallaUnavailable("no trip in the answer")
    legs = trip.get("legs")
    if trip.get("status", 0) != 0 or not isinstance(legs, list) or not legs:
        raise ValueError("no route (valhalla)")
    pts, sizes, steps, offset = [], [], [], 0.0
    for index, leg in enumerate(legs, 1):
        sm = leg.get("summary") if isinstance(leg, dict) else None
        if not isinstance(sm, dict) or not isinstance(leg.get("shape"), str):
            raise ValhallaUnavailable("malformed trip")
        try:
            shape = decode_polyline(leg["shape"])
        except ValueError as e:
            raise ValhallaUnavailable(str(e)) from None
        length, time = _nonnegative(sm.get("length")) * 1000.0, _nonnegative(sm.get("time"))
        pts += shape[1:] if pts and shape and shape[0] == pts[-1] else shape
        sizes.append([round(length, 1), round(time, 1)])
        for st in valhalla_steps(leg.get("maneuvers"), shape) or ():
            st["leg"], st["offset"] = index, round(st["offset"] + offset, 1)
            steps.append(st)
        offset += length
    if len(pts) < 2:
        raise ValhallaUnavailable("shape of under two points")
    out = parse({"code": "Ok", "routes": [{"distance": offset, "duration": sum(t for _, t in sizes),
                                           "geometry": {"coordinates": [[lo, la] for la, lo in pts]}}]})
    if steps:
        out["steps"] = steps
    if len(sizes) > 1:
        out["legs"] = sizes
    return out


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
    if profile == "bus":
        r = _valhalla_bus([(lat0, lon0), *via, (lat1, lon1)], net, bearing)
        if r is not None:
            return r
    avoid_highways = avoid_highways and not via
    avoided = None          # (None: Valhalla not reached, the normal route without a "no route" note)
    for b in ([bearing, None] if bearing is not None else [None]) if avoid_highways else []:
        try:
            body = net.get(valhalla_url(lat0, lon0, lat1, lon1, b), kind="demand").body
            try:
                data = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as e:
                raise ValhallaUnavailable(f"not JSON: {e}") from None
            try:
                r = parse_valhalla(data)
            except (TypeError, KeyError, AttributeError, IndexError, OverflowError) as e:
                raise ValhallaUnavailable(f"malformed answer: {type(e).__name__}") from None
            return dict(r, avoided=True)
        except ValhallaUnavailable:     # (a malformed answer: the normal route, no "no route" note)
            avoided = None
            break
        except ValueError:      # (no route that way: again without the heading, then the normal route)
            avoided = False
        except netfetch.FetchError:     # (the service down or slow: straight to the normal route, asked once)
            avoided = None
            break
    r = _osrm(lat0, lon0, lat1, lon1, net, bearing, via)
    return dict(r, avoided=avoided) if avoid_highways else r


def _valhalla_bus(points, net, bearing):
    """Valhalla's bus route through points ({..., "profile": "bus"}), with the heading and then without; None when it
    has none or cannot be reached (the normal route then)."""
    if len(points) > VALHALLA_MAX_LOCATIONS:
        return None             # (more than the public server takes: busline.lua's ROUTE_AHEAD keeps within it)
    for b in [bearing, None] if bearing is not None else [None]:
        try:
            body = net.get(valhalla_bus_url(points, b), kind="demand", max_bytes=OSRM_MAX_BYTES).body
            try:
                data = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as e:
                raise ValhallaUnavailable(f"not JSON: {e}") from None
            try:
                return dict(parse_valhalla_trip(data), profile="bus")
            except (TypeError, KeyError, AttributeError, IndexError, OverflowError) as e:
                raise ValhallaUnavailable(f"malformed answer: {type(e).__name__}") from None
        except (ValhallaUnavailable, netfetch.FetchError):
            return None
        except ValueError:      # (no route that way: again without the heading)
            continue
    return None


def _osrm(lat0, lon0, lat1, lon1, net, bearing, via=()):
    if bearing is not None:
        try:
            return parse(json.loads(net.get(url(lat0, lon0, lat1, lon1, bearing, via), kind="demand",
                                            max_bytes=OSRM_MAX_BYTES).body.decode("utf-8")))
        except (ValueError, netfetch.FetchFailed) as e:   # no road that way near the start (OSRM: 400 NoSegment,
            if isinstance(e, netfetch.FetchFailed) and (    # a car across a field): any direction. An answer too
                    e.status != 400 or isinstance(e, netfetch.TooLarge)):    # large: the route fails, not asked again
                raise
    return parse(json.loads(net.get(url(lat0, lon0, lat1, lon1, via=via), kind="demand",
                                    max_bytes=OSRM_MAX_BYTES).body.decode("utf-8")))
