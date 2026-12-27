"""The ground a bus station keeps for itself (plan 033): its yard, platforms, roofs and drive lanes. Props that belong to the
stations' surroundings (power poles, the map's own bus stop posts and shelters, parked cars) stood on the platforms and in
the yard (the user's shots of Trutnov, Cesky Krumlov, Rakovnik, 2026-11-09: wooden poles on the platforms, a stock
shelter and a white post beside every one of our bays). One answer to "is this point the station's?" for all of them.

keepout(md, frame, box) -> Keepout (empty without a station): contains(pts, margin), push_out(pts, margin).
"""
import fast

fast.require(703, "station ground")
_native = fast._ef
if getattr(_native, "BUS_GROUND_ABI", None) != 1:
    raise fast.NativeMissing(f"station ground needs BUS_GROUND_ABI 1: {fast.REBUILD}")

MARGIN_M = 1.5              # props keep this far off the station's ground


class Keepout:
    def __init__(self, rings=()):
        return _native.bus_keep_init(self, rings)

    def __bool__(self):
        return _native.bus_keep_bool(self)

    def depth(self, pts, margin=MARGIN_M):
        """(k,) how far inside the station's ground (grown by margin) each point is: > 0 in it, <= 0 out of it."""
        return _native.bus_keep_depth(self, pts, margin)

    def contains(self, pts, margin=MARGIN_M):
        """(k,) bool: the points on the station's ground or within margin of it."""
        return _native.bus_keep_contains(self, pts, margin)

    def push_out(self, pts, margin=MARGIN_M + 0.5):
        """pts (k, 2) with the ones on the station's ground moved out to margin beyond the nearest edge of it (a power
        line's vertex steps off the yard): across the nearest ring edge whose far side is not another ring's ground (the yard
        is many touching rectangles). The rest as they were. A copy."""
        return _native.bus_keep_push_out(self, pts, margin)


def _nearest_edge(ring, p):
    """(nearest point of the ring's outline to p, unit vector from it into the ring)."""
    return _native.bus_keep_nearest_edge(ring, p)


def of_stations(stations):
    """A Keepout of the stations' yards, platforms and roofs."""
    return _native.bus_keep_stations(Keepout, stations)


def of_rail_stations(stations):
    """A Keepout of the railway stations' platforms and roofs (the tracks' own ground is the railway mesh's)."""
    return _native.bus_keep_rail_stations(Keepout, stations)


def keepout(md, frame, box):
    """The Keepout of the stations (bus and railway) near frame's box (x0, y0, x1, y1); empty (falsy) when there is none or
    the features are off. Errors cost the keepout, never the tile."""
    return _native.bus_keep_near(Keepout, md, frame, box)
