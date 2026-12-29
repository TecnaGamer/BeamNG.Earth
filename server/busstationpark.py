"""The bus stations' bays for the buses that stand at them (plan 034, the user 2026-11-09: "spawn buses only when the traffic
is on, 2-3 of them"): a few parked-car-style rows [x, y, z, heading, 2] per station (the mod's busparked.py keeps them apart
from the parked cars, and puts at most three stock buses on the ones nearest the player while the traffic is on).

    rows(frame, md, box, elev) -> [[x, y, z, heading degrees, 2]] of the bays whose centre is in the tile box
"""
import numpy as np

import busstations as bs
import fast

fast.require(714, "station ground")
_native = fast._ef
if getattr(_native, "BUS_GROUND_ABI", None) != 2:
    raise fast.NativeMissing(f"station ground needs BUS_GROUND_ABI 2: {fast.REBUILD}")

PER_STATION = 1             # bays offered per station (the mod keeps ONE bus at most: the user 2026-11-09, three in a row closed a lane)
BUS_LEN_M, BUS_W_M = 12.4, 2.8          # the bus's footprint: it must stand clear of every drive lane and mouth
BAY_KIND = 2                # the row's fifth field: a bus bay (1 is a lot stall, none a curbside spot)
CLEAR_M = 1.0               # off every building, roof column and mouth by this much


def _heading(st, bay):
    """The bus's nose, in degrees: along the lane it stands by when that is one-way (the bay's own axis otherwise, the
    way its label reads)."""
    return _native.bus_park_heading(st, bay)


def _on_pavement(st, pts, yard):
    """True when any point of the bus's footprint is on the station's raised walking ground or off the yard's asphalt."""
    return _native.bus_park_on_pavement(st, pts, yard)


def station_bays(st):
    """[(bay, heading)]: the station's PER_STATION bays a bus may stand at: labelled or synthesised, whole bay on the drive
    area, the bus clear of every lane and mouth (none when no bay is), away from buildings, picked by a hash of the bay (the same ones in every tile and process). Memoised."""
    return _native.bus_park_bays(st, PER_STATION, BUS_LEN_M, BUS_W_M)


def rows(frame, md, box, elev):
    """[[x, y, z, heading, 2]] of the offered bays whose centre is in the tile box (x0, y0, x1, y1) of frame."""
    if md is None or not bs.ON:
        return []
    import busstationmesh
    box = tuple(float(v) for v in box)
    # (the map cells and the heights are asked for here, not in Rust: both may wait for a download)
    spots = _native.bus_park_spots(bs.stations_near(md, frame, box, shared=True), frame, box, PER_STATION, BUS_LEN_M, BUS_W_M)
    if not spots:
        return []
    z = busstationmesh.ground(frame, elev, np.array([[x, y] for x, y, _h in spots]))
    return [[round(x, 2), round(y, 2), round(float(zz), 2), round(h, 1), BAY_KIND] for (x, y, h), zz in zip(spots, z)]
