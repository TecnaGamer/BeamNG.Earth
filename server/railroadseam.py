"""A track laid beside a road, without a step between them (plan 028, 2026-11-08: prospekt Heroiv in Nemiia, a track whose
bed stood 2.1 m under the road 3 m past its edge, 1.2 m under the ground beside it: a vertical cut between the two).

The bed line (railways.bed_heights) is the smoothed ground under the track, laid to the DEM alone, so beside a road it
knows nothing of the road's height. The grader lays the ground to every plan's flat band and slopes it between two bands at
SLOPE_RUN : 1; where the room between a road's band and the bed's is less than that asks for, the ground stood as a wall.

couple() takes the bed to where the room is enough: per vertex, every road within REACH_M gives a band of heights,
its own +- (room / SEAM_SLOPE + SEAM_TOL_M), the room being the distance between the road's band and the bed's; the bed is
moved into the strictest. The moves are then spread along the track at the track's own grade, so no step is made
further on, and more where the road runs on beside it. A track crossing a road at grade has no room at all there: its bed
is the road's, which is the flush crossing (railways._flush) already, kept. A road the track crosses on a bridge (SEAM_CROSS_M
or more of height at a crossing angle) is not beside it: it is left alone, or the approach fill was taken down to the
road under the deck. Pure given its inputs."""
import numpy as np

SEAM_SLOPE = 3.0        # m of room a metre of height difference needs between two flat bands (the grader's SLOPE_RUN is 2)
SEAM_TOL_M = 0.10       # m of difference allowed with no room at all
REACH_M = 40.0          # m from the bed line a road is looked at
MAX_MOVE_M = 6.0        # m the bed is moved at most (bad data: rather a step than a mountain)
SPREAD_GRADE = 0.02     # the track's own grade, at which a move is run out along it (railways.GRADE)
SEAM_CROSS_COS = 0.7071067811865476  # 45 deg: a road this far from parallel at the bed crosses it
SEAM_CROSS_M = 2.0      # m of height between the bed and such a road: it crosses on a bridge, not beside it


def couple(xy, z, half, roads, lowered=(), lower_m=0.0, decks=None):
    """The bed heights z (n,) of a track on xy (n, 2) taken to where the roads beside it leave room for the ground between
    (module doc); z itself where no road is near. half: the bed's flat band's half width; roads: [(xy (k, 2), z (k,),
    half width)]: the roads' bands; lowered: the indices of roads taken lower_m lower (railways.seam_lowered: the ones
    the track crosses at grade). decks: per road which of its ends (first, last) are a bridge's abutments: it goes on over
    the track there, not beside it. Native (railseam.rs, 2026-11-09: in numpy per bed vertex per road plan it was ~5 s
    of a Manhattan cell's 35 s of planning); the roads flattened once per list (_packed: a cell's every plan was
    flattened again for each of its tracks)."""
    import fast
    xy = np.asarray(xy, np.float64)[:, :2]
    z = np.asarray(z, np.float64)
    if len(z) < 2 or not roads:
        return z
    got = _packed(roads)
    if got is None:
        return z
    pts, zs, off, hw, at = got
    if lowered:
        zs = zs.copy()
        for k in lowered:
            j = at.get(k)
            if j is not None:
                rxy, rz, _rh = roads[k]
                zs[off[j]:off[j + 1]] = (np.asarray(rz, np.float64) - lower_m)[:off[j + 1] - off[j]]
    if decks is not None and hasattr(fast._ef, "rail_seam_couple_decks"):
        return _couple_decks(xy, z, z, half, pts, zs, zs, zs, off, hw, False, _deck_flags(decks, at))
    out = fast.rail_seam_couple(xy, z, half, pts, zs, off, hw, REACH_M, SEAM_SLOPE, SEAM_TOL_M, MAX_MOVE_M,
                                SPREAD_GRADE)
    return z if out is None else out


def _deck_flags(decks, at):
    """(r,) uint8 of the packed roads (_packed's at): 1 where the first end is a bridge's abutment, 2 where the last is."""
    out = np.zeros(len(at), np.uint8)
    for k, j in at.items():
        a = decks[k] or (False, False)
        out[j] = int(bool(a[0])) + 2 * int(bool(a[1]))
    return out


def _couple_decks(xy, z, ground, half, pts, zs, own, rdem, off, hw, natural, flags):
    import fast
    a = lambda v, t=np.float64: np.ascontiguousarray(np.asarray(v, t))      # noqa: E731
    out = fast._ef.rail_seam_couple_decks(a(xy), a(z), a(ground), float(half), a(pts), a(zs), a(own), a(rdem),
                                          a(off, np.int64), a(hw), REACH_M, SEAM_SLOPE, SEAM_TOL_M, MAX_MOVE_M,
                                          SPREAD_GRADE, natural, flags)
    return z if out is None else out


def couple_ground(xy, z, ground, half, roads, rdem, lowered=(), lower_m=0.0, decks=None):
    """couple() with the ground's own slope between a road and the bed allowed (grading.seam_on_ground,
    BNE_RAIL_SEAM_NATURAL): ground (n,) the DEM under the bed's vertices, rdem (m,) under the packed roads' points
    (_packed(roads)[0]); per bed vertex and road foot the ground's own difference past what the room allows is taken off
    the road's height for the band, while whether the road crosses on a bridge (a grade separation) is still read from
    its own height, neither eased nor lowered for a crossing at grade elsewhere on it (railseam.rs bounds' nat). z
    itself where nothing moves. Pure."""
    import fast
    xy = np.asarray(xy, np.float64)[:, :2]
    z = np.asarray(z, np.float64)
    if len(z) < 2 or not roads:
        return z
    got = _packed(roads)
    if got is None:
        return z
    pts, zs, off, hw, at = got
    own = zs                        # (the roads' own heights: the grade-separation test reads these, never lowered)
    if lowered:
        zs = zs.copy()
        for k in lowered:
            j = at.get(k)
            if j is not None:
                _rxy, rz, _rh = roads[k]
                zs[off[j]:off[j + 1]] = (np.asarray(rz, np.float64) - lower_m)[:off[j + 1] - off[j]]
    if decks is not None and hasattr(fast._ef, "rail_seam_couple_decks"):
        return _couple_decks(xy, z, ground, half, pts, zs, own, rdem, off, hw, True, _deck_flags(decks, at))
    fast.require(423, "rail_seam_couple_ground")
    out = fast._ef.rail_seam_couple_ground(np.ascontiguousarray(xy), np.ascontiguousarray(z),
                                           np.ascontiguousarray(np.asarray(ground, np.float64)), float(half),
                                           np.ascontiguousarray(pts), np.ascontiguousarray(zs),
                                           np.ascontiguousarray(own),
                                           np.ascontiguousarray(np.asarray(rdem, np.float64)),
                                           np.ascontiguousarray(off, np.int64), np.ascontiguousarray(hw), REACH_M,
                                           SEAM_SLOPE, SEAM_TOL_M, MAX_MOVE_M, SPREAD_GRADE)
    return z if out is None else out


_PACKED = ()        # ((the roads list, its packing), ...): a cell's tracks ask with the same list


def _packed(roads):
    """(points (m, 2), heights (m,), offsets (r + 1,), half widths (r,), {index in roads: packed road}) of roads (the
    roads of fewer than 2 points left out), None without any; kept for the last few lists."""
    global _PACKED
    for lst, got in _PACKED:
        if lst is roads:
            return got
    pts, zs, off, hw, at = [], [], [0], [], {}
    for k, (rxy, rz, rh) in enumerate(roads):
        rxy = np.asarray(rxy, np.float64)[:, :2]
        if len(rxy) < 2:
            continue
        at[k] = len(hw)
        pts.append(rxy)
        zs.append(np.asarray(rz, np.float64)[:len(rxy)])
        off.append(off[-1] + len(rxy))
        hw.append(float(rh))
    got = None if not hw else (np.concatenate(pts), np.concatenate(zs), np.asarray(off, np.int64),
                               np.asarray(hw, np.float64), at)
    _PACKED = ((roads, got),) + tuple(_PACKED[:3])
    return got
