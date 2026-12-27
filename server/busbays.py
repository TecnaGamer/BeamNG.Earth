"""Bus bays of a station (task 020): where each bay's painted outline and number go, (the numbers are plates on posts: busstationsign.plate_spots).

    layout_bays(st) -> [Bay]       (pure: from busstations.Station: mapped stops, else a row along the main roof)

A bay is a rectangle beside a platform's (or a roof's) edge, on the side buses drive in from: the near side is the kerb,
the far side and the two ends are painted. Deterministic (no randomness).
"""
import fast

fast.require(703, "bus bays")
_native = fast._ef
if getattr(_native, "BUS_BAYS_ABI", None) != 1:
    raise fast.NativeMissing(f"bus bays need BUS_BAYS_ABI 1: {fast.REBUILD}")

# (the layout's other distances: native/earthfast/src/busbays/rows.rs)
BAY_LEN_M = 12.0            # along the kerb (a 12 m bus)
BAY_WID_M = 3.4             # from the kerb out
KERB_GAP_M = _native.BUS_BAYS_KERB_GAP_M     # the painted outline's near side is this far from the platform's edge


class Bay:
    """One bay: centre c of its rectangle, t along the kerb (reads left to right), n out from the kerb, label."""

    def __init__(self, c, t, n, label, synth=False, length=BAY_LEN_M, width=BAY_WID_M):
        return _native.bay_init(self, c, t, n, label, synth, length, width)

    def corners(self):
        """(near start, near end, far start, far end) of the rectangle."""
        return _native.bay_corners(self)


def _unit(v):
    return _native.bay_unit(v)


def _reading(t):
    """t turned (or not) so that the text along it reads left to right: x > 0, or straight up."""
    return _native.bay_reading(t)


def _nearest(path, closed, p):
    """(distance, nearest point, unit tangent there) of p on the polyline (closing edge too when closed)."""
    return _native.bay_nearest(path, closed, p)


def _refs(st):
    """The kerbs buses draw up to: [(polyline, closed, half width, kind)]: the platforms and the roofs' edges."""
    return _native.bay_refs(st)


def _side(st, q, t, p=None):
    """The unit normal of t that points to the side buses come from: toward the nearest service road, else toward the
    stop, else the left."""
    return _native.bay_side(st, q, t, p)


def _rect(bay):
    return _native.bay_rect(bay)


def _sat_overlap(r1, r2):
    """Penetration depth (m) of two convex quadrilaterals (0 when they are apart): the smallest overlap over the
    normals of their edges."""
    return _native.bay_sat_overlap(r1, r2)


def _samples(bay):
    """Points over the bay's rectangle: corners, edge middles, centre and the quarter points."""
    return _native.bay_samples(bay)


def _lane_hit(st, bay):
    """Does the bay lie on a drive lane (the drawn road) or in a mouth?"""
    return _native.bay_lane_hit(st, bay)


def _parallel_to_lanes(st, bay):
    """Is the bay along the lane it lies on (a bus pulls up to the kerb on the road itself)? Not in a mouth."""
    return _native.bay_parallel_to_lanes(st, bay)


def _shifted(st, bay, along):
    return _native.bay_shifted(st, bay, along)


def _place(st, bay, parallel_ok=True):
    """The bay kept off the drive lanes and mouths: as it is, or slid along its kerb (3 m steps, 12 m at most) to a place
    where it is clear, or (a bay along the lane it stands on: the bus pulls up to the kerb on the road) as it is; else None."""
    return _native.bay_place(st, bay, parallel_ok)


def _usable(st, bay, lanes=True):
    """Can a bus stand here: the rectangle is clear of every building and public street, and lies in the yard's reach; and,
    with lanes, of the drive lanes and the mouths."""
    return _native.bay_usable(st, bay, lanes)


def layout_bays(st):
    """The bays of a station: one per mapped stop beside a kerb (a platform's or a roof's edge); then bays added along the
    kerbs that serve buses but have no stop of their own (a long island with one stop mapped: every 15 m of it), and,
    when fewer than 3 are mapped, along the biggest kerb. Each must be clear of buildings and public streets and
    of the bays before it (mapped ones first). Memoised on the station."""
    return _native.bay_layout_bays(st)


def _road_bay(st, stop):
    """The bay of a mapped stop that has no kerb: along the nearest service road, on the road's side of the stop."""
    return _native.bay_road_bay(st, stop)


def _road_row(st):
    """Bays every 15 m along the biggest service road near the hub (both sides, where they fit)."""
    return _native.bay_road_row(st)


def _number(bays):
    """The synthesised bays' numbers 1.. in the order they were laid out, after the mapped labels' count (a mapped label is
    never reused)."""
    return _native.bay_number(bays)


def _fill_edges(st, refs, bays, min_edge):
    """Bays every 15 m along the long edges of the platforms refs (line: both sides; polygon: outside), where a
    bay fits: clear of buildings and streets, not over the bays already there."""
    return _native.bay_fill_edges(st, refs, bays, min_edge)


def _drop_overlaps(bays):
    """Bays that overlap a bay before them by more than 0.5 m go (mapped stops 4 m apart along one kerb: every third)."""
    return _native.bay_drop_overlaps(bays)


def _synth_row(st, refs):
    """A numbered row of bays along the long side of the biggest reference (a roof, a platform), on the side with more
    room: the axis is its longest edge's direction, the row spans the shape's extent along it."""
    return _native.bay_synth_row(st, refs)
