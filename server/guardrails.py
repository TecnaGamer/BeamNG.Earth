"""Place mapped Overture guard rails using the stock Italy guardrail Forest models.

Mapped guard rails, jersey barriers (the stock jersey barrier) and cable barriers (the mod's model) are rendered.
Their Forest rows reuse the game's model batching and near-field collision path instead of creating a custom mesh
for every road tile. medians.py adds the median barriers where none is mapped, in the same rows.
"""
import hashlib
import json
import os

import geotiles
import logging
import math

import numpy as np
import dmath
import dnp

import mapcells
import mapgeom

log = logging.getLogger("earthd.guardrails")

BBOX_PAD_M = 2.0


# The Forest groups of the rows (trees.lua's CATALOG): Italy's rail, its caps and the reverse-facing three; the stock
# jersey barrier and its sloped end (they run along their model's y axis: the rows' first two columns swapped); the
# mod's cable barrier and Sweden's roadside post (tools/build_median_props.py). medians.py's rows use the same groups.
GROUPS = ("guardrail", "guardrail_start", "guardrail_end", "guardrail_back", "guardrail_back_start",
          "guardrail_back_end", "jersey", "jersey_end", "cable", "kantstolpe",
          "se_f17", "se_f17_400", "se_f17_300", "se_f17_200", "se_f18_11", "se_f18_12", "se_f18_21", "se_f2", "se_c1",
          "se_b3", "se_e1", "se_e2", "se_a19", "se_c1_t", "se_e16_r", "se_e16_l",
          "se_e9", "se_e10")      # (sesigns.py's: rows go in after every barrier's, medians only reads those)
STOCK_GROUPS = GROUPS
import euguardrails
ALL_GROUPS = GROUPS + euguardrails.GROUPS


def groups_for(rows):
    return ALL_GROUPS if any(int(r[0])>=len(STOCK_GROUPS)for r in rows) else STOCK_GROUPS
G_JERSEY, G_JERSEY_END, G_CABLE = 6, 7, 8
KINDS = {"guard_rail": 0, "jersey_barrier": G_JERSEY, "cable_barrier": G_CABLE}    # mapped class -> its module group
HEIGHTS = {G_JERSEY: 0.88, G_JERSEY_END: 0.88, G_CABLE: 1.0}                       # (the rest: MODULE_HEIGHT_M)


# A guard rail mapped in concrete is a concrete wall (OSM barrier=guard_rail + material=concrete: I-81 at Bristol VA's
# median, a Jersey wall in the street photos, drawn as Italy's steel rail inside the lane; the player's report
# JRHVD9QF, 2026-11-19): the stock jersey barrier, as barrier=jersey_barrier is.
CONCRETE_MATERIALS = {"concrete", "reinforced_concrete", "precast_concrete"}


def _osm_tags(feats, i):
    """The preserved OSM tags of feature i as a dict ({} none or unreadable)."""
    tags = feats.attrs.get("tags")
    if tags is None:
        return {}
    try:
        values = json.loads(str(tags[i]))
    except (TypeError, ValueError):
        return {}
    # source_tags is optional in Overture and may be absent, JSON null, or another
    # JSON value. Only an object can contain OSM tag keys.
    return values if isinstance(values, dict) else {}


def _barrier_kind(feats, i):
    """A mapped barrier line's kind among KINDS, or None: Overture's normalized class, falling back to the preserved
    OSM tags; a guard rail mapped in concrete (CONCRETE_MATERIALS) is a jersey barrier."""
    classes = feats.attrs.get("class")
    subtypes = feats.attrs.get("subtype")
    cls = str(classes[i]).strip().lower() if classes is not None else ""
    subtype = str(subtypes[i]).strip().lower() if subtypes is not None else ""
    values = _osm_tags(feats, i)
    kind = cls if subtype == "barrier" and cls in KINDS else None
    if kind is None:
        v = str(values.get("barrier", "")).strip().lower()
        kind = v if v in KINDS else None
    if kind == "guard_rail" and str(values.get("material", "")).strip().lower() in CONCRETE_MATERIALS:
        return "jersey_barrier"
    return kind


def _is_guardrail(feats, i):
    """Whether a mapped line is a guard rail (Overture's class, else the OSM tags)."""
    return _barrier_kind(feats, i) == "guard_rail"


def _deck_level_hint(feats, i):
    """Return True for a mapped bridge-level barrier, False for lower/ground level, else None.

    These tags belong to the barrier way itself. A negative layer must not be overwritten by a
    nearby bridge deck merely because both features overlap in XY.
    """
    tags = feats.attrs.get("tags")
    if tags is None:
        return None
    try:
        values = json.loads(str(tags[i]))
    except (TypeError, ValueError):
        return None
    if not isinstance(values, dict):
        return None

    norm = {str(k).strip().lower(): str(v).strip().lower() for k, v in values.items()}
    yes = {"yes", "true", "1"}
    no = {"no", "false", "0"}
    if norm.get("tunnel", "") in yes:
        return False

    layer = None
    try:
        layer = float(norm.get("layer", ""))
    except (TypeError, ValueError):
        pass
    if layer is not None and layer < 0:
        return False

    bridge = norm.get("bridge", "")
    if bridge in yes or bridge in {"viaduct", "movable", "swing", "drawbridge", "covered"}:
        return True
    if norm.get("location", "") in {"bridge", "on_bridge"}:
        return True
    if layer is not None:
        return layer > 0
    if bridge in no or norm.get("location", "") in {"underground", "underwater", "underground_passage"}:
        return False
    return None


# Mapped rails on a bridge deck's edge are dropped: bridge_rows() builds the deck's own rails from its
# geometry, so a mapped rail there would only double them (and z-fight with them).
BRIDGE_SIDE_CLEARANCE_M = 1.5   # m beyond the deck's road edge (its 0.45 m parapet strip is part of that)


def _at(line, arc, distance):
    """Point and unit tangent at arc length distance along a 2D polyline."""
    k = min(max(int(np.searchsorted(arc, distance, side="right") - 1), 0), len(line) - 2)
    span = max(float(arc[k + 1] - arc[k]), 1e-9)
    t = float(np.clip((distance - arc[k]) / span, 0.0, 1.0))
    d = line[k + 1] - line[k]
    length = max(float(dnp.hypot(d[0], d[1])), 1e-9)
    return line[k] + t * d, d / length


DECK_AUTO_SNAP_TOLERANCE_M = 1.5  # Untagged rails snap to a deck only when terrain agrees.



DECK_WIDE_REACH_M = 12.0     # m: the nearest deck's height is also looked up this far out (between two decks)


def _surface_info(frame, points, elev, decks, deck_preference=None):
    """Return (z, ground_z, deck_wide_z) for XY points.

    z: terrain first; snapped to a deck only when tags identify its level or heights agree.
    OSM barrier lines are 2-D. XY-only snapping is wrong at an overpass: a lower road's guardrail
    can otherwise be lifted onto the bridge above it. Explicit bridge/layer tags disambiguate levels;
    for untagged ways the terrain must be within a small tolerance of the candidate deck.
    ground_z: the terrain alone. deck_wide_z: the nearest deck's height within DECK_WIDE_REACH_M of its
    edge (NaN if none), for rails the caller knows stand on a deck (centre rails, medians).
    """
    points = np.asarray(points, np.float64).reshape(-1, 2)
    if not len(points):
        empty = np.zeros(0, np.float64)
        return empty, empty, empty

    la, lo, _ = frame.enu_to_geodetic(points[:, 0], points[:, 1], np.zeros(len(points), np.float64))
    ground = np.asarray(elev(la, lo), np.float64)
    ground_z = np.asarray(frame.geodetic_to_enu(la, lo, ground)[2], np.float64)

    deck_z = np.full(len(points), np.nan, np.float64)
    best = np.full(len(points), np.inf, np.float64)
    wide_z = np.full(len(points), np.nan, np.float64)
    wide_best = np.full(len(points), np.inf, np.float64)
    for deck in decks or ():
        line = np.asarray(deck.get("n", ()), np.float64)
        if len(line) < 2 or line.shape[1] < 3:
            continue
        a, b = line[:-1, :2], line[1:, :2]
        d = b - a
        l2 = np.maximum(np.sum(d * d, axis=1), 1e-12)
        v = points[:, None, :] - a[None, :, :]
        t = np.clip(np.sum(v * d[None, :, :], axis=2) / l2[None, :], 0.0, 1.0)
        near = a[None, :, :] + t[:, :, None] * d[None, :, :]
        dist = dnp.hypot(points[:, None, 0] - near[:, :, 0],
                        points[:, None, 1] - near[:, :, 1])
        k = np.argmin(dist, axis=1)
        row = np.arange(len(points))
        dmin = dist[row, k]
        half = float(deck.get("w", 0.0)) / 2.0
        seg_z = line[k, 2] + t[row, k] * (line[k + 1, 2] - line[k, 2])
        use = (dmin <= half + 2.0) & (dmin < best)
        if use.any():
            deck_z[use], best[use] = seg_z[use], dmin[use]
        wide = (dmin <= half + DECK_WIDE_REACH_M) & (dmin < wide_best)
        if wide.any():
            wide_z[wide], wide_best[wide] = seg_z[wide], dmin[wide]

    if deck_preference is None:
        preference = np.full(len(points), -1, np.int8)  # unknown: infer conservatively from terrain
    else:
        preference = np.asarray([
            -1 if value is None else (1 if bool(value) else 0)
            for value in deck_preference
        ], np.int8)
        if len(preference) != len(points):
            raise ValueError("deck_preference must contain one value per sample point")

    found = np.isfinite(deck_z)
    explicit_bridge = found & (preference > 0)
    terrain_matches = found & (preference < 0) & (
        np.abs(deck_z - ground_z) <= DECK_AUTO_SNAP_TOLERANCE_M)
    use_deck = explicit_bridge | terrain_matches
    return np.where(use_deck, deck_z, ground_z), ground_z, wide_z


# Stock Italy guardrail modules are 3 m long and overlap by 0.2 m at 2.8 m spacing.
# They are Forest items: the engine batches repeated shapes and caches their collision mesh.
MODULE_LENGTH_M = 3.0
MODULE_STEP_M = 2.8
MODULE_HEIGHT_M = 0.9
# The standard and reverse-facing models sit beside one another, rather than on the same line.
# This is the distance between their centre lines (0.25 m to either side of the mapped way).
TWO_SIDED_SPACING_M = 0.5


def _is_two_sided(feats, i):
    """OSM's two_sided=yes means the guardrail has a traffic-facing rail on both sides."""
    tags = feats.attrs.get("tags")
    if tags is None:
        return False
    try:
        values = json.loads(str(tags[i]))
    except (TypeError, ValueError):
        return False
    if not isinstance(values, dict):
        return False
    return str(values.get("two_sided", "")).strip().lower() in ("yes", "true", "1")


# Fallback duplicate suppression when a bridge profile is incomplete.
# The deck footprint test normally removes these models first; if no usable deck
# profile exists, tight inner-wall matching avoids deleting a central divider between decks.
PARAPET_DUPLICATE_M = 0.7
OUTER_PARAPET_DUPLICATE_M = 2.0
PARAPET_LEVEL_TOLERANCE_M = 1.0
PARAPET_PARALLEL_DOT = 0.75
PARAPET_MATCH_SHARE = 0.75
PARAPET_MATCH_SAMPLES = 7
OUTER_DECK_SEARCH_M = 30.0


def _parapet_deck_lines(decks):
    """(a, v, l2, unit, z0, z1) of every deck's centre line segments together (_deck_is_outward_of_parapet: made once
    per parapet set, not for every parapet segment and deck: ~0.4 s of a Manhattan tile set, 2026-11-02), or None."""
    parts = []
    for deck in decks or ():
        line = np.asarray(deck.get("n", ()), np.float64)
        if len(line) < 2 or line.ndim != 2 or line.shape[1] < 3:
            continue
        parts.append(line)
    if not parts:
        return None
    a = np.concatenate([ln[:-1, :2] for ln in parts])
    b = np.concatenate([ln[1:, :2] for ln in parts])
    z0 = np.concatenate([ln[:-1, 2] for ln in parts])
    z1 = np.concatenate([ln[1:, 2] for ln in parts])
    v = b - a
    l2 = np.maximum(np.sum(v * v, axis=1), 1e-12)
    length = np.maximum(dnp.norm(v, axis=1), 1e-9)
    return a, v, l2, v / length[:, None], z0, z1


def _deck_is_outward_of_parapet(mid, tangent, outward, z, decks, segs=None):
    """True when another same-level, parallel bridge deck lies outside this concrete parapet. segs: _parapet_deck_lines of
    decks (made here when not given)."""
    segs = _parapet_deck_lines(decks) if segs is None else segs
    if segs is None:
        return False
    a, v, l2, unit, z0, z1 = segs
    t = np.clip(np.sum((mid - a) * v, axis=1) / l2, 0.0, 1.0)
    near = a + t[:, None] * v
    delta = near - mid
    signed = dnp.matmul(delta, outward)
    dist = dnp.hypot(delta[:, 0], delta[:, 1])
    parallel = np.abs(dnp.matmul(unit, tangent)) >= PARAPET_PARALLEL_DOT
    deck_z = z0 + t * (z1 - z0)
    level_ok = np.abs(deck_z - z) <= PARAPET_LEVEL_TOLERANCE_M
    return bool(np.any(parallel & level_ok & (signed >= 1.0) &
                       (signed <= OUTER_DECK_SEARCH_M) & (dist <= OUTER_DECK_SEARCH_M)))


def _parapet_segments(parapets, decks=()):
    """Flatten generated bridge-parapet centre lines and identify inner versus outer walls.

    The parapet's outward normal points away from its own deck. If another parallel, same-level
    bridge deck lies in that direction, this is an inner parapet facing the central divider; only
    the tighter duplicate tolerance may match it. Outer parapets may replace mapped roadside rails
    that were mapped a little farther from the wall than its centre line.
    """
    starts, ends, z_starts, z_ends, outer_segments = [], [], [], [], []
    deck_segs = _parapet_deck_lines(decks)
    for parapet in parapets or ():
        line = np.asarray(parapet.get("line", ()) if isinstance(parapet, dict) else parapet,
                          np.float64).reshape(-1, 2)
        if len(line) < 2:
            continue
        z = np.asarray(parapet.get("z", ()) if isinstance(parapet, dict) else (), np.float64).reshape(-1)
        if len(z) != len(line):
            z = np.full(len(line), np.nan, np.float64)
        out = np.asarray(parapet.get("out", ()) if isinstance(parapet, dict) else (),
                         np.float64).reshape(-1, 2)
        if len(out) != len(line):
            out = np.zeros_like(line)
        a, b = line[:-1], line[1:]
        d = b - a
        length = dnp.hypot(d[:, 0], d[:, 1])
        keep = length > 1e-6
        if not keep.any():
            continue
        unit = d[keep] / length[keep, None]
        mids = (a[keep] + b[keep]) * 0.5
        normals = out[:-1][keep] + out[1:][keep]
        nl = dnp.norm(normals, axis=1)
        normals[nl > 1e-9] /= nl[nl > 1e-9, None]
        is_outer = []
        segment_z = (z[:-1][keep] + z[1:][keep]) * 0.5
        for mid, tangent, outward, level in zip(mids, unit, normals, segment_z):
            if dnp.norm(outward) < 1e-9 or not np.isfinite(level):
                is_outer.append(False)
                continue
            inner = deck_segs is not None and _deck_is_outward_of_parapet(mid, tangent, outward, float(level), decks,
                                                                          deck_segs)
            is_outer.append(not inner)
        starts.append(a[keep])
        ends.append(b[keep])
        z_starts.append(z[:-1][keep])
        z_ends.append(z[1:][keep])
        outer_segments.append(np.asarray(is_outer, bool))
    if not starts:
        return None
    a, b = np.concatenate(starts), np.concatenate(ends)
    d = b - a
    length = dnp.hypot(d[:, 0], d[:, 1])
    return {
        "a": a,
        "b": b,
        "unit": d / length[:, None],
        "lo": np.minimum(a, b),
        "hi": np.maximum(a, b),
        "za": np.concatenate(z_starts),
        "zb": np.concatenate(z_ends),
        "outer": np.concatenate(outer_segments),
    }


def _overlaps_bridge_parapet(a, b, segments, level=None, distance_limit=PARAPET_DUPLICATE_M,
                             outer_only=False):
    """Whether a module runs along a generated concrete parapet, not merely across it."""
    if segments is None:
        return False
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    d = b - a
    length = float(dnp.hypot(d[0], d[1]))
    if length < 1e-6:
        return False
    tangent = d / length
    lo = np.minimum(a, b) - distance_limit
    hi = np.maximum(a, b) + distance_limit
    box = ((segments["hi"][:, 0] >= lo[0]) & (segments["lo"][:, 0] <= hi[0]) &
           (segments["hi"][:, 1] >= lo[1]) & (segments["lo"][:, 1] <= hi[1]))
    if outer_only:
        box &= segments["outer"]
    if not box.any():
        return False
    pa, pb, unit = segments["a"][box], segments["b"][box], segments["unit"][box]
    v = pb - pa
    v2 = np.maximum(np.sum(v * v, axis=1), 1e-12)
    samples = a[None, :] + np.linspace(0.1, 0.9, PARAPET_MATCH_SAMPLES)[:, None] * d[None, :]
    delta = samples[:, None, :] - pa[None, :, :]
    t_raw = np.sum(delta * v[None, :, :], axis=2) / v2[None, :]
    on_segment = (t_raw >= -1e-4) & (t_raw <= 1.0 + 1e-4)
    t = np.clip(t_raw, 0.0, 1.0)
    nearest = pa[None, :, :] + t[:, :, None] * v[None, :, :]
    dist = dnp.hypot(samples[:, None, 0] - nearest[:, :, 0],
                    samples[:, None, 1] - nearest[:, :, 1])
    parallel = np.abs(dnp.matmul(unit, tangent)) >= PARAPET_PARALLEL_DOT
    matches = (dist <= distance_limit) & parallel[None, :] & on_segment
    if level is not None:
        parapet_z = segments["za"][box][None, :] + t * (segments["zb"][box] - segments["za"][box])[None, :]
        matches &= np.isfinite(parapet_z) & (np.abs(parapet_z - float(level)) <= PARAPET_LEVEL_TOLERANCE_M)
    return float(matches.any(axis=1).mean()) >= PARAPET_MATCH_SHARE


def _overlaps_bridge_approach(a, b, run):
    """Whether a mapped rail continues along a deck-edge line just beyond a real run end.

    Approach rails are evidence for the adjoining bridge edge too; they are not finite-overlap
    matches because their modules begin outside the parapet run. Direction and lateral distance
    checks avoid treating a crossing road's rail as a bridge approach.
    """
    line = np.asarray(run.get("line", ()), np.float64).reshape(-1, 2)
    if len(line) >= 2:
        # (a module far from both of the run's ends has no sample near either: no answer to compute. A sample is
        # within hypot(JOIN_LENGTH_M, JOIN_LATERAL_M) of the end it is near; its distance to that end is at least the
        # module's start's largest coordinate difference less the module's length (L1). A NaN compares false: the
        # whole test then. Called per module per parapet run, ~2.5 s of a Montreal rail tile in numpy, 2026-11-21)
        ax, ay, bx, by = float(a[0]), float(a[1]), float(b[0]), float(b[1])
        reach = abs(bx - ax) + abs(by - ay) + JOIN_LENGTH_M + JOIN_LATERAL_M + SPAN_TOL_M + 1.0
        far = 0
        for e in (line[0], line[-1]):
            ex, ey = float(e[0]), float(e[1])
            if max(abs(ex - ax), abs(ey - ay)) > reach:
                far += 1
        if far == 2:
            return False
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    d = b - a
    length = float(dnp.hypot(d[0], d[1]))
    if len(line) < 2 or length < 1e-6:
        return False
    tangent = d / length
    samples = a[None, :] + np.linspace(0.1, 0.9, PARAPET_MATCH_SAMPLES)[:, None] * d[None, :]
    for at, inside in ((0, 1), (-1, -2)):
        edge = line[at]
        outward = edge - line[inside]
        edge_length = float(dnp.hypot(outward[0], outward[1]))
        if edge_length < 1e-6:
            continue
        outward /= edge_length
        if abs(float(dnp.dot(tangent, outward))) < PARAPET_PARALLEL_DOT:
            continue
        delta = samples - edge
        along = dnp.matmul(delta, outward)
        lateral = np.abs(delta[:, 0] * outward[1] - delta[:, 1] * outward[0])
        near = ((along >= -SPAN_TOL_M) & (along <= JOIN_LENGTH_M) &
                (lateral <= JOIN_LATERAL_M))
        if float(near.mean()) >= PARAPET_MATCH_SHARE:
            return True
    return False


# --- Rails around a bridge -------------------------------------------------------------------------------
# A mapped rail near a deck is one of: a centre rail (on the deck, inside its edges: kept, at deck height), an
# edge rail (duplicate of the rail the bridge builds on its own edge: dropped), a median between two decks (kept,
# at deck height), a rail beside the deck (kept unless it hangs far under the deck: that is the bridge's own
# rail, mapped a little outside), or an approach rail beyond a deck end (kept and joined to the bridge's rail).
BRIDGE_EDGE_OFFSET_M = 0.225    # m: the bridge rail's line outside the road edge (roadmesh.PARAPET_W / 2)
INTERIOR_MARGIN_M = 1.0         # m: a rail this far inside the road edge, or deeper, is a centre rail
ALONGSIDE_REACH_M = 4.0         # m beyond BRIDGE_SIDE_CLEARANCE_M: rails here are checked against the ground
HANGING_DROP_M = 1.0            # m: ground this far under the deck there: not a ground rail
MEDIAN_REACH_M = 12.0           # m: another deck this near, on the other side of the rail: a median
SPAN_TOL_M = 0.5                # m past a deck end along the road still counted as beside the deck
JOIN_LENGTH_M = 24.0            # m an approach rail takes to leave the bridge rail's line / height
JOIN_LATERAL_M = 2.5            # m: only rails this near the bridge rail's line are drawn onto it
JOIN_MAX_GRADE = 0.08           # the deck's grade carried on past its end (while the ground takes over)
JOIN_AXIS_TOL_M = 2.0           # m: the road's height beyond the end (ground on the deck's axis) is trusted this near the deck's own
END_JOIN_SKIP_M = 2.5           # a deck end this near another deck's end is a joint, not an end
GAP_CLOSE_ON = os.environ.get("BNE_RAIL_GAP", "on") != "off"
GAP_CLOSE_M = 10.0              # m: a mapped approach rail that stops this far (or less) short of a deck's end is run on to it
GAP_LATERAL_M = 3.5             # m: ... when its end stands this near (or less) the bridge rail's line


def deck_lines(parts, shift_of=None):
    """forest_rows' decks of bridges.parts: the mapped line ("n"), the width, the road and, moved by shift_of
    (roads.deck_shift_fn), the line as it is drawn at a fork or merge ("drawn")."""
    import roads as roadsmod
    parts = list(parts)
    return [{"n": np.column_stack((xy, z)), "drawn": np.column_stack((dxy, z)), "w": spec.width, "spec": spec}
            for (_f, spec, xy, z, _l), (_g, _s, dxy, _z, _m) in zip(parts, roadsmod.shifted_parts(parts, shift_of))]


def _deck_segments(decks):
    """Deck centre-line segments of all decks with the deck index, half width, unit, length."""
    cols = {"a": [], "unit": [], "len": [], "half": [], "idx": []}
    for k, deck in enumerate(decks or ()):
        line = np.asarray(deck.get("n", ()), np.float64)
        if line.ndim != 2 or len(line) < 2 or line.shape[1] < 2:
            continue
        a, b = line[:-1, :2], line[1:, :2]
        d = b - a
        length = dnp.hypot(d[:, 0], d[:, 1])
        keep = length > 1e-6
        if not keep.any():
            continue
        width = float(deck.get("w", 0.0))
        if not np.isfinite(width):
            width = 0.0
        n = int(keep.sum())
        cols["a"].append(a[keep])
        cols["unit"].append(d[keep] / length[keep, None])
        cols["len"].append(length[keep])
        cols["half"].append(np.full(n, max(0.0, width) / 2.0, np.float64))
        cols["idx"].append(np.full(n, k, np.int64))
    if not cols["a"]:
        return None
    return {key: np.concatenate(val) for key, val in cols.items()}


# A rail placed on the ground never stands across a ground road's lanes (GitHub #463): a bridge's rail mapped farther
# off its deck than the deck as drawn (Stanley Street over CT 9 in New Britain: barrier=guard_rail, layer=1, 7-9 m
# past the 8 m deck's edge, the bridge wider than its carriageway), or by a bridge not drawn at all (the CTfastrak
# busway's), was related to no deck and laid on the ground, a wall across the motorway under it (rebuilt offline
# 2026-10-30: 242 of 794 modules round downtown, none left). Real rails cross no carriageway. The whole module is
# checked (CROSS_SAMPLES points along it, against the carriageway's outline round its bends): its middle alone left the
# ends of 65 modules up to 1.5 m and more in the lanes. No rail across a road's end is kept either: where a road is
# split at a bridge (CT 72 under High Street, its lower part layer=-1 and not among the ground roads) its piece's end
# looks like a dead end, and two modules stood in its lanes.
RAIL_CLEAR_M = 0.25             # m a rail across a road's line keeps clear of its carriageway's edge
GAP_PUSH = 2.0                  # a median barrier d m on a lane goes 2 d m out of it, at most to the gap's middle: the
                                # middle for one well on the lane (#1025), and no jump where two ramps part and it
                                # leaves the lane bit by bit (the I-70 loop at Washington, PA, 2026-11-18)
LANE_CENTER_M = 1.5             # m of the centre line that stays put: a median, not a side rail drawn in the lane
CROSS_SAMPLES = 7               # points along a module checked
# Nor across a deck's lanes at its own height (a stacked interchange, tq337: rails mapped 34-90 deg across a
# motorway deck, related to a nearer aligned deck, stood at the crossed deck's height, 38 modules in its lanes at one
# junction). The test is made at the height a row is given, against every deck at that level, so the deck it is
# related to and the one whose height it took need not be the same, and it holds whichever that is.
LANE_PARALLEL_DOT = 0.97        # |cos| of 14 deg: a module this well aligned with a deck runs along it
LANE_INSET_M = 0.3              # m inside a deck's drawn outline (its uncertainty) a skewed module may reach
OPEN_EDGE_M = 0.9               # m: a road this near a deck's edge leaves no room for a parapet there (0.45 m each)
LANE_LEVEL_TOL_M = 2.5          # m: a deck this near a module's height is its level (stacked decks: 5 m and more)
# Known gaps of this test (reviewed residuals, not done):
#  - It does not cover rails crossing at 14 deg or less (treated as aligned), nor rails crossing a road at ground
#    level (the ground mode is unchanged: only deck and median rows are tested).
#  - The deck height is taken on the deck's own line, and the module's height is linear between its ends (a flat-z
#    test), not a height sampled across the carriageway, so a banked or sloping deck can differ a little.
#  - The lane test uses the drawn pavement width; a shoulder-only flare inside that width, outside the travel lanes,
#    is judged the same as a rail across the lanes.


def _deck_level_segments(decks):
    """Deck centre-line segments with their end heights: start, unit, length, half width, z0, z1. Decks and segments
    without a finite height are left out (no level: never tested against)."""
    cols = {"a": [], "unit": [], "len": [], "half": [], "z0": [], "z1": []}
    for deck in decks or ():
        line = np.asarray(deck.get("n", ()), np.float64)
        if line.ndim != 2 or len(line) < 2 or line.shape[1] < 3:
            continue
        d = np.diff(line[:, :2], axis=0)
        length = dnp.hypot(d[:, 0], d[:, 1])
        width = float(deck.get("w", 0.0))
        keep = (length > 1e-6) & np.isfinite(line[:-1, 2]) & np.isfinite(line[1:, 2])
        if not keep.any():
            continue
        cols["a"].append(line[:-1, :2][keep])
        cols["unit"].append(d[keep] / length[keep, None])
        cols["len"].append(length[keep])
        cols["half"].append(np.full(int(keep.sum()), max(0.0, width if np.isfinite(width) else 0.0) / 2.0))
        cols["z0"].append(line[:-1, 2][keep])
        cols["z1"].append(line[1:, 2][keep])
    if not cols["a"]:
        return None
    return {key: np.concatenate(val) for key, val in cols.items()}


def _carriageway_lanes(roads, decks):
    """The roads and decks as segments: start, end heights, unit, length, half width, whether it is a deck, traffic's
    direction along the segment (0: both ways) and the right and left edges of its driving lanes (shoulders and parking
    strips left out: laneclear.ways; signed from the centre line, left positive). A two-way road has no lanes here: a
    barrier along it may be the one between its directions. A deck counts where it is drawn (deck_lines)."""
    import roads as roadsmod
    cols = {k: [] for k in ("a", "unit", "len", "z0", "z1", "right", "left", "half", "dir", "deck")}
    for spec, line, deck in ([(r[1], r[2], 0.0) for r in roads or ()] +
                             [(d.get("spec"), d.get("drawn", d.get("n", ())), 1.0) for d in decks or ()]):
        line = np.asarray(line, np.float64)
        if spec is None or line.ndim != 2 or len(line) < 2 or line.shape[1] < 3:
            continue
        d = np.diff(line[:, :2], axis=0)
        length = dnp.hypot(d[:, 0], d[:, 1])
        keep = (length > 1e-6) & np.isfinite(line[:-1, 2]) & np.isfinite(line[1:, 2])
        half, park, run = spec.width / 2, roadsmod.parking_width(spec) / 2, 0.0
        right, left = np.inf, -np.inf
        if getattr(spec, "oneway", False):
            run = getattr(spec, "dir", 1) or 1
            right = -half + park + roadsmod.edge_margin(spec, -1)
            left = half - park - roadsmod.edge_margin(spec, 1)
        for key, val in (("a", line[:-1, :2]), ("unit", d / np.maximum(length, 1e-6)[:, None]), ("len", length),
                         ("z0", line[:-1, 2]), ("z1", line[1:, 2])):
            cols[key].append(val[keep])
        for key, val in (("right", right), ("left", left), ("half", half), ("dir", run), ("deck", deck)):
            cols[key].append(np.full(int(keep.sum()), float(val)))
    return {key: np.concatenate(val) for key, val in cols.items()} if cols["a"] else None


def _lanes_near(a, b, za, zb, lanes):
    """A module (a to b, at heights za to zb) against the segments of _carriageway_lanes near it: (those segments, per
    sample and segment the signed offset from its line, left positive, whether the sample is beside it at its level, per
    segment the m the module's deepest sample is inside its lanes)."""
    reach = lanes["half"] + 2 * MEDIAN_REACH_M
    end = lanes["a"] + lanes["unit"] * lanes["len"][:, None]
    mid = 0.5 * (a + b)
    box = ((np.minimum(lanes["a"], end) <= mid + reach[:, None]) &
           (np.maximum(lanes["a"], end) >= mid - reach[:, None])).all(axis=1)
    lanes = {key: val[box] for key, val in lanes.items()}
    s = np.linspace(0.0, 1.0, CROSS_SAMPLES)
    zs = float(za) + s * (float(zb) - float(za))
    v, u = (a + s[:, None] * (b - a))[:, None, :] - lanes["a"][None], lanes["unit"]
    along = np.sum(v * u[None], axis=2)
    z = lanes["z0"] + (lanes["z1"] - lanes["z0"]) * np.clip(along / lanes["len"], 0.0, 1.0)
    on = (along >= -SPAN_TOL_M) & (along <= lanes["len"] + SPAN_TOL_M) & (np.abs(z - zs[:, None]) <= LANE_LEVEL_TOL_M)
    off = u[None, :, 0] * v[:, :, 1] - u[None, :, 1] * v[:, :, 0]
    return lanes, off, on, np.where(on, np.minimum(off - lanes["right"], lanes["left"] - off), -np.inf).max(axis=0)


def _off_deck_lanes(a, b, za, zb, lanes, parapets, joined=False):
    """Where a deck's centre rail (a, b, at heights za to zb) goes that stands in the driving lanes of a one-way road or
    deck (of all together: a module half on a deck and half on the road that goes on from it is judged whole): None
    where the bridge's own rail stands on the edge it belongs to; moved out to that edge where a road or deck lies
    against it, so that no parapet is there. In doubt (a, b) as it is: where the edge is in other lanes, or its rail is
    not known here (another tile's), and always with opposite traffic on its two sides. joined: a rail tagged a
    bridge's, whose pieces past the deck's end leave its line only slowly (_join_module): the one on the end stays in
    line with them."""
    if lanes is None:
        return a, b
    lanes, off, on, depth = _lanes_near(a, b, za, zb, lanes)
    if not depth.max(initial=0.0) > LANE_INSET_M:
        return a, b
    k = int(np.argmax(depth))
    run = dnp.matmul(lanes["unit"], b - a) * lanes["dir"]
    near = (on & (np.abs(off) <= lanes["half"] + MEDIAN_REACH_M) &
            (np.abs(run) >= PARAPET_PARALLEL_DOT * dnp.hypot(*(b - a))))
    for side in (off * lanes["dir"] > 0.0, off * lanes["dir"] < 0.0):       # (it is on the same hand of both)
        if (near & side & (run > 0.0)).any() and (near & side & (run < 0.0)).any():
            return a, b
    hand = math.copysign(1.0, off[CROSS_SAMPLES // 2, k])
    na, nb = _moved(a, b, -hand * lanes["half"][k], lanes["a"][k], lanes["unit"][k])    # (its offsets: right positive)
    level = 0.5 * (za + zb)
    if _overlaps_bridge_parapet(na, nb, parapets, level=level):
        return None
    there = lanes["unit"][k]
    lanes, off, on, depth = _lanes_near(na, nb, za, zb, lanes)
    if depth.max(initial=0.0) > LANE_INSET_M:
        return a, b
    against = on & (np.abs(off) <= lanes["half"] + OPEN_EDGE_M)
    if (against & (dnp.matmul(lanes["unit"], there) * off * hand < 0.0)).any():
        return na, nb                   # (a road or deck beside the edge)
    if (against & (lanes["deck"] == 0.0)).any():
        return (a, b) if joined else (na, nb)       # (the road that goes on from the deck)
    nm = 0.5 * (na + nb)                # (half of it on the bridge's own rail: the piece where that ends)
    half = any(_overlaps_bridge_parapet(p, q, parapets, level=level) for p, q in ((na, nm), (nm, nb)))
    return None if half else (a, b)


def _across_deck_lanes(a, b, za, zb, lsegs):
    """Whether a module (a to b, at heights za to zb) stands across a deck's lanes at its own height: one of
    CROSS_SAMPLES points along it is more than LANE_INSET_M inside the drawn half width of a deck segment it is not
    aligned with (|dot| < LANE_PARALLEL_DOT) whose height there is within LANE_LEVEL_TOL_M of its own, and inside the
    outline (half + RAIL_CLEAR_M) of no aligned segment at that level (the deck it runs along: its centre or median
    rail, a ramp's rail where outlines overlap). Order-free (any over all segments). A function of the module's line
    and heights only: a cap, on its module's line, gets the module's decision."""
    if lsegs is None:
        return False
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    direction = b - a
    length = float(dnp.hypot(direction[0], direction[1]))
    if length < 1e-6:
        return False
    s = np.linspace(0.0, 1.0, CROSS_SAMPLES)
    pts = a + s[:, None] * direction
    zr = float(za) + s * (float(zb) - float(za))
    su, sl, sh = lsegs["unit"], lsegs["len"], lsegs["half"]
    par = np.abs(dnp.matmul(su, direction / length)) >= LANE_PARALLEL_DOT
    v = pts[:, None, :] - lsegs["a"][None]
    along = np.clip(np.sum(v * su[None], axis=2), 0.0, sl[None])
    d = dnp.hypot(*(v - along[..., None] * su[None]).transpose(2, 0, 1))
    zs = lsegs["z0"][None] + (lsegs["z1"] - lsegs["z0"])[None] * (along / sl[None])
    level = np.abs(zs - zr[:, None]) <= LANE_LEVEL_TOL_M
    deep = ((d < sh[None] - LANE_INSET_M) & level & ~par[None]).any(axis=1)
    owned = ((d < sh[None] + RAIL_CLEAR_M) & level & par[None]).any(axis=1)
    return bool(np.any(deep & ~owned))


def _road_segments(roads):
    """Ground carriageway segments (build_tile roads_out: (fid, spec, centreline (k, >= 2), ...)): start, unit,
    length, half width."""
    cols = {"a": [], "unit": [], "len": [], "half": []}
    for item in roads or ():
        spec, line = item[1], np.asarray(item[2], np.float64)
        if spec is None or line.ndim != 2 or len(line) < 2:
            continue
        a, d = line[:-1, :2], np.diff(line[:, :2], axis=0)
        length = dnp.hypot(d[:, 0], d[:, 1])
        keep = length > 1e-6
        if not keep.any():
            continue
        cols["a"].append(a[keep])
        cols["unit"].append(d[keep] / length[keep, None])
        cols["len"].append(length[keep])
        cols["half"].append(np.full(int(keep.sum()), float(spec.width) / 2.0))
    if not cols["a"]:
        return None
    return {key: np.concatenate(val) for key, val in cols.items()}


def _across_road(a, b, rsegs):
    """Whether a rail module (from a to b) reaches across a ground carriageway's lanes: any of CROSS_SAMPLES points
    along it within the carriageway's half width + RAIL_CLEAR_M of a segment it is not parallel to."""
    if rsegs is None:
        return False
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    direction = b - a
    tangent_len = float(dnp.hypot(direction[0], direction[1]))
    if tangent_len < 1e-6:
        return False
    across = np.abs(dnp.matmul(rsegs["unit"], direction / tangent_len)) < PARAPET_PARALLEL_DOT
    if not across.any():
        return False
    sa, su, sl, sh = rsegs["a"][across], rsegs["unit"][across], rsegs["len"][across], rsegs["half"][across]
    pts = a + np.linspace(0.0, 1.0, CROSS_SAMPLES)[:, None] * direction           # (s, 2)
    v = pts[:, None, :] - sa[None]                                              # (s, m, 2)
    along = np.clip(np.sum(v * su[None], axis=2), 0.0, sl[None])               # (on the segment: round its ends)
    d = dnp.hypot(*(v - along[..., None] * su[None]).transpose(2, 0, 1))
    return bool(np.any(d < sh[None] + RAIL_CLEAR_M))


def _along_road(a, b, rsegs):
    """The ground carriageway a module runs along, or None.

    A side rail mapped inside the generated width still follows that road (GitHub #680). The match is the
    segment it is parallel to and beside. `median` is the deck test: the rail sits between two carriageways,
    so it is not pushed out to either edge. `dot` is compared with a deck's alignment; the closer one owns
    the rail, which keeps a lower road's rail off a bridge it only crosses at a shallow angle.
    """
    if rsegs is None:
        return None
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    direction = b - a
    tangent_len = float(dnp.hypot(direction[0], direction[1]))
    if tangent_len < 1e-6:
        return None
    tangent = direction / tangent_len
    mid = 0.5 * (a + b)
    dots = np.abs(dnp.matmul(rsegs["unit"], tangent))
    aligned = dots >= PARAPET_PARALLEL_DOT
    if not aligned.any():
        return None
    v = mid - rsegs["a"]
    along = np.sum(v * rsegs["unit"], axis=1)
    lateral = v[:, 0] * rsegs["unit"][:, 1] - v[:, 1] * rsegs["unit"][:, 0]
    span = (along >= -1e-4) & (along <= rsegs["len"] + 1e-4)
    near = aligned & span & (np.abs(lateral) <= rsegs["half"] + ALONGSIDE_REACH_M)
    if not near.any():
        return None
    cand = np.flatnonzero(near)
    best = float(dots[cand].max())
    tied = cand[dots[cand] >= best - 1e-6]
    k = int(tied[np.argmin(np.abs(lateral[tied]))])
    unit = rsegs["unit"][k]
    other = aligned & (np.arange(len(dots)) != k)
    median, gap = False, None
    if other.any():
        # The other carriageway is the nearest aligned segment on the far side of the rail. Segments on this side
        # are this carriageway's own (its next segment on a bend is often nearer than the road across the rail:
        # two one-lane ramps side by side, the I-70 loop at Washington, PA, 2026-11-18).
        t1 = float(np.clip(along[k], 0.0, rsegs["len"][k]))
        n1 = rsegs["a"][k] + t1 * unit
        a2, u2, l2 = rsegs["a"][other], rsegs["unit"][other], rsegs["len"][other]
        t2 = np.clip(np.sum((mid - a2) * u2, axis=1), 0.0, l2)
        n2 = a2 + t2[:, None] * u2
        d2 = dnp.hypot(*(mid - n2).T) - rsegs["half"][other]
        across = dnp.matmul(mid - n2, mid - n1) < 0.0
        if across.any():
            j = int(np.flatnonzero(across)[np.argmin(d2[across])])
            if float(d2[j]) <= MEDIAN_REACH_M:
                median = True
                # (the gap between the two carriageways' edges, from this one's line toward the other: its middle,
                # or the middle of their overlap; a mapped median barrier inside either goes there, _shift_to_edge)
                v2 = n2[j] - n1
                sep = abs(float(v2[0] * unit[1] - v2[1] * unit[0]))
                h1, h2 = float(rsegs["half"][k]), float(rsegs["half"][other][j])
                gap = (h1, sep - h2, d2[j])
    return {"dot": float(dots[k]), "lat": float(lateral[k]), "half": float(rsegs["half"][k]),
            "origin": np.asarray(rsegs["a"][k], np.float64), "unit": np.asarray(unit, np.float64),
            "median": median, "gap": gap}


def _shift_to_edge(a, b, road):
    """Move both ends of a side rail out to its carriageway edge. A centre barrier, and a rail already outside the
    edge stay where they were mapped; a median barrier too, unless it stands on either carriageway's lanes: then
    it goes to the middle of the gap between their edges (the S7 at Gdansk: a mapped median's jersey barrier
    1.2-1.6 m into the left lane, GitHub #1025)."""
    if road is None:
        return a, b
    if road["median"]:
        return _to_gap(a, b, road["gap"], road["lat"], road["origin"], road["unit"])
    if abs(road["lat"]) <= LANE_CENTER_M or abs(road["lat"]) >= road["half"] - 0.05:
        return a, b
    target = math.copysign(road["half"] + RAIL_CLEAR_M, road["lat"])
    return _moved(a, b, target, road["origin"], road["unit"])


def _segments_near(rsegs, xy, reach):
    """The road segments (rsegs' layout) within reach of xy plus their own half width (a probe's candidates)."""
    v = xy - rsegs["a"]
    t = np.clip(np.sum(v * rsegs["unit"], axis=1), 0.0, rsegs["len"])
    d = dnp.hypot(*(v - t[:, None] * rsegs["unit"]).T) - rsegs["half"]
    keep = d <= reach
    return {key: val[keep] for key, val in rsegs.items()}


def _shift_ends(a, b, road, rsegs):
    """_shift_to_edge with each end of a median moved as far as a module centred on it would be: where the move changes
    along the run (a median leaving a lane as two ramps part) the modules follow it as one line instead of stepping
    from one to the next. A module that is not moved, and a side rail, move as before."""
    na, nb = _shift_to_edge(a, b, road)
    if road is None or not road["median"] or (np.array_equal(na, a) and np.array_equal(nb, b)):
        return na, nb               # (a side rail goes to a fixed offset from its road's edge: the modules meet as they are)
    half = 0.5 * (b - a)
    near = _segments_near(rsegs, 0.5 * (a + b), float(dnp.hypot(half[0], half[1])) * 2.0 + MEDIAN_REACH_M)
    out = []
    for p, moved in ((a, na), (b, nb)):
        probe = _along_road(p - half, p + half, near)
        if probe is None:
            out.append(moved)
            continue
        pa, pb = _shift_to_edge(p - half, p + half, probe)
        out.append(p + 0.5 * ((pa - (p - half)) + (pb - (p + half))))
    return out[0], out[1]


def _to_gap(a, b, gap, lat, origin, unit):
    """A median barrier (a, b) on either carriageway's lanes moved out of them by GAP_PUSH times as far as it was on
    them, at most to the middle of the gap between their edges (to the middle of their overlap where they overlap)
    (gap: (this one's half width, the other's edge from this one's line, the barrier's distance past the other's
    edge); lat: its signed offset from this one's line). One between them already stays."""
    if gap is None:
        return a, b
    e1, e2, d_other = gap
    x, half_gap = abs(lat), 0.5 * (e2 - e1)
    if e1 - x > 0.05:                   # on this one's lanes
        target = e1 + min(half_gap, GAP_PUSH * (e1 - x))
    elif d_other < -0.05:               # on the other's
        target = e2 - min(half_gap, GAP_PUSH * -d_other)
    else:
        return a, b
    return _moved(a, b, math.copysign(target, lat), origin, unit)


def _moved(a, b, target, origin, unit):
    """(a, b) moved across the line (origin, unit) to the signed offset target."""
    right = np.array([unit[1], -unit[0]], np.float64)

    def move(p):
        v = np.asarray(p, np.float64) - origin
        cur = float(v[0] * unit[1] - v[1] * unit[0])
        return np.asarray(p, np.float64) + (target - cur) * right

    return move(a), move(b)


def _relate(mid, segs, direction=None):
    """Relate a rail module to a nearby deck only when it runs along that deck.

    A point-only test misclassifies a guardrail on a lower road crossing under a bridge as a
    centre/median rail on the bridge. Direction alignment prevents perpendicular roads from
    borrowing the bridge's height or being shifted onto its edge.
    """
    v = mid - segs["a"]
    along = np.sum(v * segs["unit"], axis=1)
    lateral = v[:, 0] * segs["unit"][:, 1] - v[:, 1] * segs["unit"][:, 0]
    span = (along >= -1e-4) & (along <= segs["len"] + SPAN_TOL_M)
    past = np.abs(lateral) - segs["half"]
    tangent = None
    aligned = np.ones(len(segs["unit"]), bool)
    if direction is not None:
        tangent = np.asarray(direction, np.float64)
        tangent_len = float(dnp.hypot(tangent[0], tangent[1]))
        if tangent_len < 1e-6:
            return None
        tangent = tangent / tangent_len
        aligned = np.abs(dnp.matmul(segs["unit"], tangent)) >= PARAPET_PARALLEL_DOT
    near = span & aligned & (past <= BRIDGE_SIDE_CLEARANCE_M + ALONGSIDE_REACH_M)
    if not near.any():
        return None
    cand = np.flatnonzero(near)
    k = int(cand[np.argmin(past[cand])])
    deck = int(segs["idx"][k])
    dot = 1.0 if tangent is None else float(abs(dnp.matmul(segs["unit"][k], tangent)))
    rel = {"past": float(past[k]), "lat": float(abs(lateral[k])), "half": float(segs["half"][k]),
           "deck": deck, "median": False, "dot": dot, "gap": None,
           "slat": float(lateral[k]), "origin": np.asarray(segs["a"][k], np.float64),
           "unit": np.asarray(segs["unit"][k], np.float64)}
    other = (segs["idx"] != deck) & aligned
    if other.any():
        a2, u2, l2 = segs["a"][other], segs["unit"][other], segs["len"][other]
        t2 = np.clip(np.sum((mid - a2) * u2, axis=1), 0.0, l2)
        n2 = a2 + t2[:, None] * u2
        d2 = dnp.hypot(*(mid - n2).T) - segs["half"][other]
        j = int(np.argmin(d2))
        if d2[j] <= MEDIAN_REACH_M:
            t1 = float(np.clip(along[k], 0.0, segs["len"][k]))
            n1 = segs["a"][k] + t1 * segs["unit"][k]
            rel["median"] = float(dnp.dot(mid - n1, mid - n2[j])) < 0.0
            if rel["median"]:               # (the gap between the decks' edges: _to_gap)
                v2 = n2[j] - n1
                u = segs["unit"][k]
                sep = abs(float(v2[0] * u[1] - v2[1] * u[0]))
                rel["gap"] = (float(segs["half"][k]), sep - float(segs["half"][other][j]), float(d2[j]))
    return rel


def _deck_ends(decks):
    """Real ends of the decks: XY point, outward unit tangent and normal, height, grade outward, half width.
    A deck end that meets another deck's end (a chain's joint) is no end."""
    ends, all_points = [], []
    for k, deck in enumerate(decks or ()):
        line = np.asarray(deck.get("n", ()), np.float64)
        if line.ndim != 2 or len(line) < 2 or line.shape[1] < 3:
            continue
        all_points.append((k, line[0, :2]))
        all_points.append((k, line[-1, :2]))
    for k, deck in enumerate(decks or ()):
        line = np.asarray(deck.get("n", ()), np.float64)
        if line.ndim != 2 or len(line) < 2 or line.shape[1] < 3:
            continue
        arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line[:, :2], axis=0).T))]
        if arc[-1] < 3.0:
            continue
        width = float(deck.get("w", 0.0))
        half = max(0.0, width if np.isfinite(width) else 0.0) / 2.0
        for at_start in (True, False):
            pts = line if at_start else line[::-1]
            dist = arc if at_start else arc[-1] - arc[::-1]
            e = pts[0]
            if any(j != k and float(dnp.hypot(*(e[:2] - q))) < END_JOIN_SKIP_M for j, q in all_points):
                continue
            i = min(int(np.searchsorted(dist, 3.0)), len(pts) - 1)
            inward = pts[i, :2] - e[:2]
            length = float(dnp.hypot(*inward))
            if length < 1e-6:
                continue
            t = -inward / length
            grade = float(np.clip((e[2] - pts[i, 2]) / length, -JOIN_MAX_GRADE, JOIN_MAX_GRADE))
            ends.append({"e": e[:2].copy(), "t": t, "n": np.array([-t[1], t[0]]),
                         "z": float(e[2]), "g": grade, "half": half})
    if not ends:
        return None
    return {key: np.array([x[key] for x in ends], np.float64) for key in ("e", "t", "n", "z", "g", "half")}


def _smooth_weight(s):
    t = np.clip(np.asarray(s, np.float64) / JOIN_LENGTH_M, 0.0, 1.0)
    return 1.0 - t * t * (3.0 - 2.0 * t)


def _join_module(sa, sb, ends, direction=None):
    """Join a rail module that lies beyond a deck end to the bridge: returns None, or
    [(shift, w, ze, axis_xy)] for a / b / the middle: XY shift, the pull toward the road's height (1 at the end,
    0 JOIN_LENGTH_M out), the deck's height carried on past the end, and the point on the deck's axis at the same
    distance (the road's graded ground there tells the road's height; the rail's own ground is the verge's).

    The module's middle picks the end (its distance beyond the end, 0 up to JOIN_LENGTH_M). A rail near the
    bridge rail's line is drawn onto it at the end and leaves it smoothly over JOIN_LENGTH_M; its height is
    the road's at the end (a rail on a fill stands at the road's level, not on the slope under it) and the
    ground's further out. A centre rail keeps its place and only takes the height.
    """
    if ends is None:
        return None
    mid = (sa + sb) * 0.5
    d = mid[None, :] - ends["e"]
    s = np.sum(d * ends["t"], axis=1)
    lat = np.sum(d * ends["n"], axis=1)
    zone = (s >= 0.0) & (s <= JOIN_LENGTH_M) & (np.abs(lat) <= ends["half"] + BRIDGE_SIDE_CLEARANCE_M + JOIN_LATERAL_M)
    if direction is not None:
        tangent = np.asarray(direction, np.float64)
        tangent_len = float(dnp.hypot(tangent[0], tangent[1]))
        if tangent_len < 1e-6:
            return None
        aligned = np.abs(dnp.matmul(ends["t"], tangent / tangent_len)) >= PARAPET_PARALLEL_DOT
        zone &= aligned
    if not zone.any():
        return None
    k = int(np.flatnonzero(zone)[np.argmin(s[zone])])
    half = float(ends["half"][k])
    sign = 1.0 if lat[k] >= 0.0 else -1.0
    target = sign * (half + BRIDGE_EDGE_OFFSET_M)
    edge_type = abs(lat[k]) >= half - INTERIOR_MARGIN_M and abs(lat[k] - target) <= JOIN_LATERAL_M
    out = []
    for q in (sa, sb, mid):
        dq = q - ends["e"][k]
        sq = float(dnp.dot(dq, ends["t"][k]))
        lq = float(dnp.dot(dq, ends["n"][k]))
        w = float(_smooth_weight(max(sq, 0.0)))
        shift = ends["n"][k] * ((target - lq) * w) if edge_type else np.zeros(2, np.float64)
        ze = float(ends["z"][k] + ends["g"][k] * max(sq, 0.0))
        axis = ends["e"][k] + ends["t"][k] * max(sq, 0.0)
        out.append((shift, w, ze, axis))
    return out


def _close_gap_to_deck(line, ends):
    """(line, run on at its start, run on at its end): a mapped approach rail (line (k, 2)) that ends short of a deck,
    run on to the bridge rail's line at the deck's end.
    OpenStreetMap's approach rails end a few metres before the bridge, where the real ones meet its parapet, so the
    modules stopped there and the bridge's own rail began further on, on a line up to 2 m inside theirs (Jüri's overpass
    over Tallinna ringtee: 7 m of nothing between them). Only an end that points at the deck (within PARAPET_PARALLEL_DOT
    of its axis), stands GAP_CLOSE_M or less short of the end and GAP_LATERAL_M or less from the bridge rail's line
    gets the point; the modules then lie along it, and _join_module draws them onto the deck's height. Pure."""
    if ends is None or not GAP_CLOSE_ON or len(line) < 2:
        return line, False, False
    line = np.asarray(line, np.float64)
    out, closed = line, [False, False]
    for at_start in (True, False):
        p, q = (line[0], line[1]) if at_start else (line[-1], line[-2])
        v = p - q
        vl = float(dnp.hypot(*v))
        if vl < 1e-6:
            continue
        v = v / vl
        d = p[None, :] - ends["e"]
        s = np.sum(d * ends["t"], axis=1)
        lat = np.sum(d * ends["n"], axis=1)
        sign = np.where(lat >= 0.0, 1.0, -1.0)
        target = sign * (ends["half"] + BRIDGE_EDGE_OFFSET_M)
        ok = ((s > 0.5) & (s <= GAP_CLOSE_M) & (np.abs(lat) >= ends["half"])
              & (np.abs(lat - target) <= GAP_LATERAL_M) & (-(dnp.matmul(ends["t"], v)) >= PARAPET_PARALLEL_DOT))
        if not ok.any():
            continue
        k = int(np.flatnonzero(ok)[np.argmin(s[ok])])
        meet = ends["e"][k] + ends["n"][k] * target[k]
        out = np.vstack((meet[None, :], out)) if at_start else np.vstack((out, meet[None, :]))
        line = out
        closed[0 if at_start else 1] = True
    return out, closed[0], closed[1]


def _drop_doubles(rows, reference, dist=0.9, dot=0.8, dz=1.5):
    """Rows of `rows` that do not lie on a row of `reference` (same place, same direction, same height)."""
    if not reference:
        return rows
    cell = 1.0
    grid = {}
    for r in reference:
        grid.setdefault((int(math.floor(r[1] / cell)), int(math.floor(r[2] / cell))), []).append(r)
    kept = []
    for r in rows:
        cx, cy = int(math.floor(r[1] / cell)), int(math.floor(r[2] / cell))
        double = False
        for gx in (cx - 1, cx, cx + 1):
            for gy in (cy - 1, cy, cy + 1):
                for q in grid.get((gx, gy), ()):
                    if (math.hypot(r[1] - q[1], r[2] - q[2]) <= dist and abs(r[3] - q[3]) <= dz and
                            abs(r[8] * q[8] + r[9] * q[9]) >= dot):
                        double = True
                        break
                if double:
                    break
            if double:
                break
        if not double:
            kept.append(r)
    return kept


def _self_doubles(rows, dist=0.9, dot=0.8, dz=1.5):
    """rows without the later of any two that lie on each other."""
    kept = []
    for r in rows:
        if not _drop_doubles([r], kept, dist, dot, dz):
            continue
        kept.append(r)
    return kept



JOIN_M = 1.0         # m: a mapped barrier line's end this near another's end (of the same kind) may go on into it
JOIN_NODE_M = 0.05   # m: ends this near are one mapped node (whatever the two ways' levels: an approach and its bridge)
JOIN_SIDE_M = 0.3    # m: ... others are one line only when neither lies farther beside the other's axis than this
JOIN_DOT = 0.5       # cos: ... and it goes on within 60 degrees of straight ahead (two rails side by side both just end)


def _barrier_lines(feats):
    """([(kind, id, part, bridge hint, level, lon/lat (n, 2)), ...], their first and last points (k, 2, 2)) of a layer's
    mapped barrier lines, found once per layer: the decoded cells serve many tiles, and each tile went through every
    feature of the cells around its lines' ends again (5-15 ms a cell at Chicago's Circle Interchange, 2026-12-04).
    Shared, not to be changed."""
    got = feats.__dict__.get("_barrier_lines")
    if got is not None:
        return got
    lines, pts = [], []
    if feats.attrs.get("class") is not None or feats.attrs.get("tags") is not None:
        levels = feats.attrs.get("level")
        for i in np.flatnonzero(feats.kind == mapgeom.LINE):
            kind = _barrier_kind(feats, i)
            if kind is None:
                continue
            level = float(levels[i]) if levels is not None and np.isfinite(levels[i]) else 0.0
            for part_no, part in enumerate(feats.parts(i)):
                if not part or len(part[0]) < 2:
                    continue
                lonlat = np.asarray(part[0], np.float64)
                pts.append(lonlat[[0, -1]])
                lines.append((kind, str(feats.ids[i]), part_no, _deck_level_hint(feats, i), level, lonlat))
    got = feats.__dict__["_barrier_lines"] = (lines, np.stack(pts) if pts else np.zeros((0, 2, 2)))
    return got


def _no_repeats(line):
    """A polyline (k, 2) without its repeated points."""
    return line[np.r_[True, dnp.hypot(*np.diff(line, axis=0).T) > 1e-4]]


def _length(line):
    return float(np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))[-1]) if len(line) > 1 else 0.0


class _Joins:
    """Where mapped barrier lines go on into another of the same kind (one barrier mapped as a chain of ways): two ends
    that are each other's nearest continuation meet at one point, the middle between them. The other lines' ends are
    looked up in the cells around an end, so every tile decides the same. A line is one of _barrier_lines' tuples, an
    end (line, 0 or 1)."""

    def __init__(self, frame, infra_fn):
        self.frame, self.infra_fn = frame, infra_fn
        self.cells, self.lines, self.best, self.met = {}, {}, {}, {}

    def _cell(self, key):
        got = self.cells.get(key)
        if got is not None:
            return got
        got = ([], np.zeros((0, 2, 2)))
        try:
            feats = self.infra_fn(key)
        except Exception as ex:
            # (a cell that failed to load: its ends are not known, so this build is not kept (revisit.fault) and the
            # tile is built again next visit. The empty one lasts only this build's _Joins)
            log.debug("guardrails: joins: infrastructure cell %s unavailable: %s", key, ex)
            import revisit
            revisit.fault()
            feats = None
        if feats is not None and len(feats):
            lines, lonlat = _barrier_lines(feats)
            if lines:
                e, n, _ = self.frame.geodetic_to_enu(lonlat[:, :, 1].ravel(), lonlat[:, :, 0].ravel(), 0.0)
                got = (lines, np.column_stack((e, n)).reshape(-1, 2, 2))
        self.cells[key] = got
        return got

    def _xy(self, line):
        """The line's points in the frame."""
        key = line[1:3]
        got = self.lines.get(key)
        if got is None:
            e, n, _ = self.frame.geodetic_to_enu(line[5][:, 1], line[5][:, 0], 0.0)
            got = self.lines[key] = _no_repeats(np.column_stack((e, n)))
        return got

    def _end(self, line, side):
        """(an end's point, the unit direction the line runs out of it in or None)."""
        xy = self._xy(line)
        if len(xy) < 2:
            return xy[0], None
        p, q = (xy[-1], xy[-2]) if side else (xy[0], xy[1])
        return p, (p - q) / float(dnp.hypot(*(p - q)))

    def _nearest(self, line, side):
        """The end of another line that continues this one best, or None."""
        key = (*line[1:3], side)
        if key in self.best:
            return self.best[key]
        self.best[key] = best = None
        p, out = self._end(line, side)
        if out is None:
            return None
        la, lo, _ = self.frame.enu_to_geodetic(p[:1], p[1:], np.zeros(1, np.float64))
        try:
            cells = mapcells.cells_for_points(la, lo, pad_lat=0.00002, pad_lon=0.00005, max_cells=4)
        except (ValueError, OverflowError):
            return None
        for cell in cells:
            lines, ends = self._cell(cell)
            for j, s2 in np.argwhere(np.max(np.abs(ends - p), axis=2) <= JOIN_M).tolist() if lines else ():
                other = lines[j]
                if other[0] != line[0] or other[1] == line[1]:
                    continue
                q, out2 = self._end(other, s2)
                gap = q - p
                d = float(dnp.hypot(*gap))
                if out2 is None or d > JOIN_M:
                    continue
                turn = float(out[0] * out2[0] + out[1] * out2[1])        # (-1: straight on)
                if turn > -JOIN_DOT:
                    continue
                if d > JOIN_NODE_M and (abs(float(out[0] * gap[1] - out[1] * gap[0])) > JOIN_SIDE_M
                                        or other[3:5] != line[3:5]):
                    continue
                rank = (round(d, 6), round(turn, 6), other[1], other[2], s2)
                if best is None or rank < best[0]:
                    best = (rank, (other, s2))
        if best is not None:
            self.best[key] = best[1]
        return self.best[key]

    def partner(self, line, side):
        """The end (line, side) of another line this end goes on into, or None: each the other's best."""
        got = self._nearest(line, side)
        if got is None:
            return None
        back = self._nearest(*got)
        return got if back is not None and (*back[0][1:3], back[1]) == (*line[1:3], side) else None

    def joined(self, line):
        """(the line's points with its joined ends on the points they share, its length, the two partners)."""
        key = line[1:3]
        got = self.met.get(key)
        if got is None:
            ends = self.partner(line, 0), self.partner(line, 1)
            xy = self._xy(line).copy()
            for side, other in enumerate(ends):
                if other is not None:
                    xy[-side] = 0.5 * (self._end(line, side)[0] + self._end(*other)[0])
            xy = _no_repeats(xy)
            got = self.met[key] = (xy, _length(xy), ends)
        return got

    def _short(self, line):
        """Is it joined at both ends and a little longer than one module: two would stand almost in one place?"""
        _, total, ends = self.joined(line)
        return None not in ends and MODULE_LENGTH_M < total <= MODULE_LENGTH_M + 0.5 * MODULE_STEP_M

    def one_module(self, line):
        """Does a _short line take one module in its middle, its neighbours run on into it for the rest? Not beside
        another short one (which does not run on) or one too short to stand (_mapped_forest_rows)."""
        return self._short(line) and all(not self._short(o) and self.joined(o)[1] >= 1.0
                                         for o, _ in self.joined(line)[2])

    def run(self, line, xy, skip=(False, False)):
        """(the points to lay line's modules along, joined at its start, at its end). xy: its points; skip: the ends
        that go elsewhere (a deck's rail)."""
        joined = [False, False]
        xy = xy.copy()
        for side in (0, 1):
            other = None if skip[side] else self.partner(line, side)
            if other is None:
                continue
            joined[side] = True
            xy[-side] = 0.5 * (self._end(line, side)[0] + self._end(*other)[0])
            if self.one_module(other[0]):
                on, total, _ = self.joined(other[0])
                on = on[::-1] if other[1] else on
                arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(on, axis=0).T))]
                more = 0.5 * (total - MODULE_LENGTH_M)
                on = np.vstack((on[(arc > 0.0) & (arc < more)], _at(on, arc, more)[0]))
                xy = np.vstack((xy, on)) if side else np.vstack((on[::-1], xy))
        return _no_repeats(xy), joined[0], joined[1]


def _mapped_forest_rows(frame, infra_fn, exact, elev, decks=(), parapets=(), bridge_rails=False,
                supported_decks_out=None, roads=()):
    """Return Forest-item rows for the stock Italy guardrail model.

    Row layout matches trees.lua:
      [group, x, y, z, yaw, unused, height, rank, forwardXYZ, backXYZ, upXYZ]
    The three basis vectors are stored consecutively and installed as MatrixF columns. This lets
    each 3 m module follow the surface's pitch rather than looking like stairs on a grade.
    Groups: rail, start/end caps, then their reverse-facing equivalents for two_sided=yes.

    Near bridges (decks: [{"n": (k, 3) XYZ, "w": road width}]): mapped edge rails are replaced by generated
    bridge rails only when mapped guardrails support that deck (on an edge or approach). Centre rails and medians
    aligned with the bridge deck stay at deck height. Explicit lower-level/tunnel tags keep underpass rails at
    ground level, and perpendicular crossings are not treated as bridge rails. Rails hanging far under a deck
    are dropped, and aligned approach rails join the bridge over JOIN_LENGTH_M.
    When supplied, supported_decks_out receives the indices of decks supported by mapped rails.
    roads: the ground carriageways near the tile (build_tile roads_out): no rail on the ground stands across their lanes.
    A rail that follows a ground road more closely than a deck stays on that road. A side rail standing in that
    road's lanes is shifted out to the carriageway edge; a centre barrier and a median stay where they were mapped.
    A deck's centre rail in the driving lanes of a one-way road or deck (decks: deck_lines) is left out where the bridge
    has its own rail, or moves to an open edge (_off_deck_lanes); the barrier between two directions stays.
    """
    if supported_decks_out is not None:
        supported_decks_out.clear()
    # Bridge rails must be supported by mapped guardrail evidence on the corresponding deck edge;
    # never infer that every bridge needs railings just because a bridge mesh exists.
    rails = []
    if infra_fn is None:
        return []
    segs = _deck_segments(decks)
    rsegs = _road_segments(roads)
    ends = _deck_ends(decks)
    parapet_segments = _parapet_segments(parapets, decks)
    support_segments = [_parapet_segments([run], decks) for run in parapets] if bridge_rails else []
    support_hits = [set() for _ in support_segments]
    x0, y0, x1, y1 = map(float, exact)
    corners_x = np.array([x0, x0, x1, x1], np.float64)
    corners_y = np.array([y0, y1, y0, y1], np.float64)
    la, lo, _ = frame.enu_to_geodetic(corners_x, corners_y, np.zeros(4, np.float64))
    try:
        keys = mapcells.cells_for_points(la, lo, pad_lat=0.00005, pad_lon=0.00005, max_cells=64)
    except (ValueError, OverflowError):
        return rails

    bands = getattr(elev, "content_bands", None)
    seen = set()
    placements = []
    joins = _Joins(frame, infra_fn)
    for key in keys:
        try:
            feats = infra_fn(key)
        except Exception as ex:
            log.debug("guardrails: infrastructure cell %s unavailable: %s", key, ex)
            continue
        if feats is None or not len(feats):
            continue
        if feats.attrs.get("class") is None and feats.attrs.get("tags") is None:
            continue
        for i in mapgeom.rows_near(feats.boxes(frame), (x0, y0, x1, y1), BBOX_PAD_M):
            fid = str(feats.ids[i])
            if fid in seen or int(feats.kind[i]) != mapgeom.LINE:
                continue
            kind = _barrier_kind(feats, i)
            if kind is None:
                continue
            module = KINDS[kind]
            rail = kind == "guard_rail"
            seen.add(fid)
            two_sided = rail and _is_two_sided(feats, i)
            deck_hint = _deck_level_hint(feats, i)
            level = feats.attrs.get("level")
            level = float(level[i]) if level is not None and np.isfinite(level[i]) else 0.0
            for part_no, part in enumerate(feats.parts(i)):
                if not part:
                    continue
                lonlat = np.asarray(part[0], np.float64)
                if len(lonlat) < 2:
                    continue
                e, n = mapgeom.enu_xy(feats, frame, lonlat)
                line = np.column_stack((e, n))
                seglen = dnp.hypot(*np.diff(line, axis=0).T)
                line = line[np.r_[True, seglen > 1e-4]]
                if len(line) < 2:
                    continue
                closed_a = closed_b = False         # (an end run on to a deck: it joins the bridge's rail, no cap)
                to_deck, this = line, (kind, fid, part_no, deck_hint, level, lonlat)
                if rail and deck_hint is not False:
                    to_deck, closed_a, closed_b = _close_gap_to_deck(line, ends)
                line, join_a, join_b = joins.run(this, line, (closed_a, closed_b))
                line = np.vstack((to_deck[:closed_a], line, to_deck[len(to_deck) - closed_b:]))
                if len(line) < 2:
                    continue
                arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
                total = float(arc[-1])
                if total < 1.0:
                    continue

                # Fit all modules inside the mapped line. Neighbouring 3 m shapes overlap by 0.2 m;
                # the unused margins are shared between the two ends, avoiding gaps at either cap.
                # An end where another mapped line of this kind goes on (one barrier mapped as a chain of
                # ways) gets a module ending exactly on it, so the two lines' modules meet there; a line between
                # two others and little longer than a module is one module, which they run on to (_Joins.run).
                step = MODULE_STEP_M
                count = max(1, int(math.floor((total - MODULE_LENGTH_M) / MODULE_STEP_M)) + 1)
                if join_a and join_b and total > MODULE_LENGTH_M and not joins.one_module(this):
                    count = int(math.ceil((total - MODULE_LENGTH_M) / MODULE_STEP_M - 1e-9)) + 1
                    step = (total - MODULE_LENGTH_M) / (count - 1) if count > 1 else 0.0
                covered = MODULE_LENGTH_M + (count - 1) * step
                start = 0.5 * (total - covered)
                if join_a != join_b and total > MODULE_LENGTH_M:
                    start = 0.0 if join_a else total - covered
                closed_a, closed_b = closed_a or join_a, closed_b or join_b

                spans = []
                for k in range(count):
                    sa = start + k * step
                    sb = sa + MODULE_LENGTH_M
                    a, _ = _at(line, arc, float(sa))
                    b, _ = _at(line, arc, float(sb))
                    if float(dnp.hypot(*(b - a))) < 0.05:
                        continue
                    p = 0.5 * (a + b)
                    rank_bytes = hashlib.blake2b(f"{fid}:{part_no}:{k}".encode("utf-8"), digest_size=4).digest()
                    rank = int.from_bytes(rank_bytes, "big") / 4294967296.0
                    spans.append((k, a, b, p, rank))

                if not spans:
                    continue
                # (the modules at a bridge's end, whose ground follows the anchor; the rest of the line stands, #1650)
                banded = set()
                if bands and deck_hint is not True:
                    here = [s for s in spans if any(geotiles.box_owns(exact, *map(float, q)) for q in s[1:4])]
                    hits = bands.modules([s[3] for s in here], 0.5 * MODULE_LENGTH_M)
                    banded = {s[0] for s, hit in zip(here, hits) if hit}
                first_k, last_k = spans[0][0], spans[-1][0]
                _, first_a, first_b, _, first_rank = spans[0]
                _, last_a, last_b, _, last_rank = spans[-1]
                candidates = []
                for k, a, b, p, rank in spans:
                    # Record only mapped rails that actually run beside this concrete deck edge.
                    # A bridge is not given generated rails merely because another road has barriers nearby.
                    # Explicitly lower-level rails are never evidence for a bridge edge.
                    if bridge_rails and rail and deck_hint is not False:
                        for run_no, run_segments in enumerate(support_segments):
                            if run_segments is None:
                                continue
                            supports = _overlaps_bridge_parapet(a, b, run_segments)
                            if not supports:
                                supports = _overlaps_bridge_parapet(
                                    a, b, run_segments,
                                    distance_limit=OUTER_PARAPET_DUPLICATE_M, outer_only=True)
                            if not supports:
                                supports = _overlaps_bridge_approach(a, b, parapets[run_no])
                            if supports:
                                support_hits[run_no].add((fid, part_no, k))
                    if k not in banded and geotiles.box_owns(exact, p[0], p[1]):
                        candidates.append((module, p, a, b, rank, False))
                        if two_sided:
                            candidates.append((3, p, a, b, rank, True))
                # Caps extend outwards from the ends. Reverse-facing cap types are swapped so they
                # also flare outwards rather than into the run. (A rail's only: a jersey barrier or a
                # cable barrier ends with its last module.)
                if not rail:
                    pass
                elif not closed_a and first_k not in banded and geotiles.box_owns(exact, first_a[0], first_a[1]):
                    candidates.append((1, first_a, first_a, first_b, first_rank, False))
                    if two_sided:
                        candidates.append((4, first_a, first_a, first_b, first_rank, True))
                if rail and not closed_b and last_k not in banded and geotiles.box_owns(exact, last_b[0], last_b[1]):
                    candidates.append((2, last_b, last_a, last_b, last_rank, False))
                    if two_sided:
                        candidates.append((5, last_b, last_a, last_b, last_rank, True))

                for group, p, a, b, rank, reverse in candidates:
                    # Everything below works on the mapped line itself, before the offsets of two-sided
                    # models: a central separator near the inner parapets must not be shifted onto the match band.
                    source_a, source_b = np.asarray(a, np.float64), np.asarray(b, np.float64)
                    mid = 0.5 * (source_a + source_b)
                    mode, shifts = "ground", None
                    road = _along_road(source_a, source_b, rsegs)
                    if deck_hint is not False:
                        direction = source_b - source_a
                        rel = _relate(mid, segs, direction) if segs is not None else None
                        # An untagged rail belongs to the carriageway it actually follows. A shallow angle
                        # still clears the deck's parallel test; the closer alignment keeps the rail on that road.
                        road_claims = (road is not None and deck_hint is not True and
                                       (rel is None or road["dot"] > rel["dot"]))
                        if rel is not None and not road_claims:
                            edge_band = rel["lat"] > rel["half"] - INTERIOR_MARGIN_M
                            if rel["median"]:
                                mode = "median"                # between two aligned decks: stays at deck height
                            elif not edge_band:
                                mode = "deck"                  # a centre rail on the deck
                            elif rel["past"] <= BRIDGE_SIDE_CLEARANCE_M:
                                continue                       # on the deck's edge: the bridge's own rail is there
                            else:
                                mode = "beside"                # beside the deck: ground rail unless it hangs
                        elif not road_claims:
                            shifts = _join_module(source_a, source_b, ends, direction)
                            if shifts is not None:
                                mode = "join"
                    if mode == "ground":
                        source_a, source_b = _shift_ends(source_a, source_b, road, rsegs)
                    elif mode == "median":                 # (off either deck's lanes, #1025)
                        source_a, source_b = _to_gap(source_a, source_b, rel["gap"], rel["slat"], rel["origin"],
                                                     rel["unit"])
                    if mode not in ("deck", "median") and _across_road(source_a, source_b, rsegs):
                        continue                               # across a road's lanes: no real rail stands there
                    # The span of a bridge is a deck, not a ground road, so a rail that cuts across it
                    # and follows no carriageway is never caught above. Where the bank is at the road's
                    # height that piece stands in the lane. A rail that does follow a road stays.
                    if (mode not in ("deck", "median") and road is None and
                            _across_road(source_a, source_b, segs)):
                        continue
                    parapet_xy_match = _overlaps_bridge_parapet(source_a, source_b, parapet_segments)
                    if not parapet_xy_match:
                        parapet_xy_match = _overlaps_bridge_parapet(
                            source_a, source_b, parapet_segments,
                            distance_limit=OUTER_PARAPET_DUPLICATE_M, outer_only=True)
                    placements.append({"group": group, "a": source_a, "b": source_b, "rank": rank,
                                       "reverse": reverse, "two_sided": two_sided, "hint": deck_hint,
                                       "mode": mode, "join": shifts, "match": parapet_xy_match, "fid": fid})

    # Build rails only for parapet runs supported by at least two mapped modules (about 5.8 m
    # of mapped guardrail). This filters out incidental crossings and bridges with no mapped rail data.
    supported_decks = set()
    if bridge_rails:
        # A mapped rail on either edge or its approach supports the whole deck: roads commonly
        # have two physical sides even when OSM only mapped one of them. Do not enable unrelated decks.
        supported_decks = {
            run.get("deck", i)
            for i, (run, hits) in enumerate(zip(parapets, support_hits))
            if len(hits) >= 2
        }
        supported = [run for i, run in enumerate(parapets)
                     if run.get("deck", i) in supported_decks]
        rails = _self_doubles(bridge_rows(supported, frame)) if supported else []

    if not placements:
        if supported_decks_out is not None:
            supported_decks_out.update(supported_decks)
        return rails

    # Join first (moves the module's ends), then the two-sided offset on the moved line.
    for pl in placements:
        a, b = pl["a"], pl["b"]
        if pl["join"] is not None:
            (sh_a, _, _, _), (sh_b, _, _, _), _ = pl["join"]
            a, b = a + sh_a, b + sh_b
        p = 0.5 * (a + b)
        if pl["two_sided"]:
            # The model's visible side is opposite its back axis. Keep the backs toward the centre
            # gap and the visible faces outward on both sides.
            tangent = b - a
            tangent_len = float(dnp.hypot(tangent[0], tangent[1]))
            if tangent_len >= 1e-6:
                normal = np.array([-tangent[1], tangent[0]], np.float64) / tangent_len
                side = 1.0 if pl["reverse"] else -1.0
                offset = normal * (0.5 * TWO_SIDED_SPACING_M * side)
                p, a, b = p + offset, a + offset, b + offset
        if pl["group"] in (1, 4):       # a cap sits on its end point
            p = a
        elif pl["group"] in (2, 5):
            p = b
        pl["p"], pl["ma"], pl["mb"] = p, a, b

    # One batched terrain/deck query for all module origins and their grade endpoints.
    sample_points, sample_deck_hints = [], []
    for pl in placements:
        sample_points.extend((pl["p"], pl["ma"], pl["mb"]))
        hint = True if pl["mode"] in ("deck", "median") else pl["hint"]
        sample_deck_hints.extend((hint, hint, hint))
    for pl in placements:       # joined rails also sample the ground on the deck's axis (the road's height)
        if pl["mode"] == "join":
            pl["axis_at"] = len(sample_points)
            for _, _, _, axis in pl["join"]:
                sample_points.append(axis)
                sample_deck_hints.append(None)
    heights, ground_z, deck_z = _surface_info(frame, np.asarray(sample_points, np.float64), elev, decks,
                                              deck_preference=sample_deck_hints)
    lsegs = _deck_level_segments(decks)
    lanes = _carriageway_lanes(roads, decks)
    rows, moved = [], []
    for i, pl in enumerate(placements):
        j = slice(3 * i, 3 * i + 3)
        z, za, zb = (float(heights[3 * i]), float(heights[3 * i + 1]), float(heights[3 * i + 2]))
        mode = pl["mode"]
        if mode == "beside":
            # Beside a deck: a rail mapped a little outside the bridge's edge hangs far under the deck.
            if pl["hint"] is True:
                continue
            gz, dz = ground_z[j], deck_z[j]
            if np.isfinite(dz).any() and float(np.nanmax(dz - gz)) > HANGING_DROP_M:
                continue
        elif mode in ("deck", "median"):
            dz = deck_z[j]
            # Direction and deck position already classified this as a centre/median rail.
            # Do not override that classification with terrain height: the terrain under a bridge
            # can be many metres below the actual rail. Explicit lower-level tags bypass this mode.
            z, za, zb = (float(dz[0]) if np.isfinite(dz[0]) else z,
                         float(dz[1]) if np.isfinite(dz[1]) else za,
                         float(dz[2]) if np.isfinite(dz[2]) else zb)
            if _across_deck_lanes(pl["ma"], pl["mb"], za, zb, lsegs):
                continue                # across the lanes of a deck at the height it stands at: no rail stands there
        elif mode == "join":
            gz = ground_z[j]
            at = pl["axis_at"]
            zs = []
            for n, (_, w, ze, _axis) in enumerate(pl["join"]):
                own = float(gz[(1, 2, 0)[n]])                    # a, b, middle: the order of the join tuple
                road = float(ground_z[at + n])
                if not np.isfinite(road) or abs(road - ze) > JOIN_AXIS_TOL_M:
                    road = ze                                    # the axis left the road (a bend): the deck's height
                zs.append(own + (road - own) * w)
            za, zb, z = zs
            if pl["group"] in (1, 4):      # a cap stands on its end point, not the module's middle
                z = za
            elif pl["group"] in (2, 5):
                z = zb
        if pl["match"] and mode == "ground" and (
                _overlaps_bridge_parapet(pl["a"], pl["b"], parapet_segments, level=z) or
                _overlaps_bridge_parapet(pl["a"], pl["b"], parapet_segments, level=z,
                                         distance_limit=OUTER_PARAPET_DUPLICATE_M, outer_only=True)):
            continue
        p, a, b = pl["p"], pl["ma"], pl["mb"]
        if mode == "deck":
            edge = _off_deck_lanes(pl["a"], pl["b"], za, zb, lanes, parapet_segments, pl["hint"] is True)
            if edge is None:
                continue
            if edge[0] is not pl["a"]:          # (moved; a sum's rounding would make "not at all" look like it)
                shift = 0.5 * (edge[0] + edge[1] - pl["a"] - pl["b"])   # (both faces of a two-sided rail alike)
                at = 0.5 * (edge[0] + edge[1])
                if any(way != pl["fid"] and float(dnp.hypot(*(at - q))) < 0.5 * MODULE_LENGTH_M for way, q in moved):
                    continue            # (two barriers mapped side by side: one of them on the edge)
                moved.append((pl["fid"], at))
                a, b, p = edge[0] + a - pl["a"], edge[1] + b - pl["b"], p + shift
        forward = np.array([float(b[0] - a[0]), float(b[1] - a[1]), zb - za], np.float64)
        length = float(dnp.norm(forward))
        if length < 1e-6:
            continue
        forward /= length
        up = np.array([0.0, 0.0, 1.0], np.float64) - forward[2] * forward
        up_len = float(dnp.norm(up))
        if up_len < 1e-6:
            up = np.array([0.0, 1.0, 0.0], np.float64)
        else:
            up /= up_len
        back = np.cross(up, forward)
        back_len = float(dnp.norm(back))
        if back_len < 1e-6:
            continue
        back /= back_len
        if pl["reverse"]:
            forward, back = -forward, -back
        yaw = math.degrees(dmath.atan2(float(forward[1]), float(forward[0])))
        c0, c1 = forward, back
        if pl["group"] in (G_JERSEY, G_JERSEY_END):     # (the jersey model runs along its y axis)
            c0, c1 = -back, forward
        rows.append([pl["group"], float(p[0]), float(p[1]), z, yaw, 0.0,
                     HEIGHTS.get(pl["group"], MODULE_HEIGHT_M), pl["rank"],
                     float(c0[0]), float(c0[1]), float(c0[2]),
                     float(c1[0]), float(c1[1]), float(c1[2]),
                     float(up[0]), float(up[1]), float(up[2])])
    # Whatever still lies on a rail the bridge built itself is a double.
    result = rails + _drop_doubles(rows, rails)
    if supported_decks_out is not None:
        supported_decks_out.update(supported_decks)
    return result


def bridge_rows(parapets, frame=None):
    """Forest rows (same layout as forest_rows) for the rails a bridge builds along its own deck edges.

    `parapets` are roadmesh.parapet_runs(): per free deck edge the strip centre line ("line"), the deck's
    heights ("z") and the unit normal pointing away from the deck ("out"). Heights come from the deck itself,
    so nothing is guessed from terrain or matched against mapped data (the cause of the doubled and missing
    rails before). The rail's visible face is opposite its back axis, i.e. on the right of its travel
    direction, so each run is walked with its outside on the left and the face looks onto the road.

    Modules are spread over the whole run (step at most MODULE_STEP_M) so they reach both ends of the run;
    runs are clipped at the tile box, so neighbouring tiles meet without a gap. No end caps: the rail goes
    on into the approach's mapped rail. frame: the tile's (its modules' ranks hashed from their lat / lon: the same
    module the same rank whatever frame or tile builds it); None: from x, y.
    """
    rows = []
    for run in parapets or ():
        if not isinstance(run, dict):
            continue
        line = np.asarray(run.get("line", ()), np.float64).reshape(-1, 2)
        z = np.asarray(run.get("z", ()), np.float64).reshape(-1)
        out = np.asarray(run.get("out", ()), np.float64).reshape(-1, 2)
        if len(line) < 2 or len(z) != len(line) or len(out) != len(line) or not np.isfinite(z).all():
            continue
        keep = np.r_[True, dnp.hypot(*np.diff(line, axis=0).T) > 1e-4]
        line, z, out = line[keep], z[keep], out[keep]
        if len(line) < 2:
            continue
        tang = np.diff(line, axis=0)
        left = np.column_stack((-tang[:, 1], tang[:, 0]))
        if float(np.sum(left * (out[:-1] + out[1:]) * 0.5)) < 0.0:
            line, z, out = line[::-1], z[::-1], out[::-1]
        arc = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
        total = float(arc[-1])
        if total < 1.0:
            continue
        if total <= MODULE_LENGTH_M:
            count, step = 1, 0.0
            length = total
        else:
            count = int(math.ceil((total - MODULE_LENGTH_M) / MODULE_STEP_M)) + 1
            step = (total - MODULE_LENGTH_M) / (count - 1) if count > 1 else 0.0
            length = MODULE_LENGTH_M
        for k in range(count):
            sa = k * step
            sb = sa + length
            a, _ = _at(line, arc, sa)
            b, _ = _at(line, arc, sb)
            if float(dnp.hypot(*(b - a))) < 0.05:
                continue
            za, zb = float(dnp.interp(sa, arc, z)), float(dnp.interp(sb, arc, z))
            p = 0.5 * (a + b)
            zp = float(dnp.interp(0.5 * (sa + sb), arc, z))
            if frame is not None:
                pla, plo, _ = frame.enu_to_geodetic(float(p[0]), float(p[1]), 0.0)
                key = f"bridge:{float(pla):.6f}:{float(plo):.6f}"
            else:
                key = f"bridge:{p[0]:.1f}:{p[1]:.1f}"
            rank = int.from_bytes(hashlib.blake2b(key.encode("utf-8"), digest_size=4).digest(), "big") / 4294967296.0
            forward = np.array([float(b[0] - a[0]), float(b[1] - a[1]), zb - za], np.float64)
            norm = float(dnp.norm(forward))
            if norm < 1e-6:
                continue
            forward /= norm
            up = np.array([0.0, 0.0, 1.0], np.float64) - forward[2] * forward
            up_len = float(dnp.norm(up))
            if up_len < 1e-6:
                continue
            up /= up_len
            back = np.cross(up, forward)
            back_len = float(dnp.norm(back))
            if back_len < 1e-6:
                continue
            back /= back_len
            yaw = math.degrees(dmath.atan2(float(forward[1]), float(forward[0])))
            rows.append([0, float(p[0]), float(p[1]), zp, yaw, 0.0, MODULE_HEIGHT_M, rank,
                         float(forward[0]), float(forward[1]), float(forward[2]),
                         float(back[0]), float(back[1]), float(back[2]),
                         float(up[0]), float(up[1]), float(up[2])])
    return rows


def forest_rows(frame, infra_fn, exact, elev, decks=(), parapets=(), bridge_rails=False,
                supported_decks_out=None, roads=()):
    enabled = euguardrails.enabled()
    context_box = exact
    if enabled and any(euguardrails.is_motorway_mainline(spec) for _, spec, *_ in roads):
        # Inspect mapped verges and terminals across the tile seam. Ownership
        # remains local, even when the neighbouring rail suppresses a fallback.
        pad = euguardrails.VERGE_CONTEXT_M
        x0, y0, x1, y1 = exact
        context_box = x0 - pad, y0 - pad, x1 + pad, y1 + pad
    context = _mapped_forest_rows(frame, infra_fn, context_box, elev, decks, parapets, bridge_rails,
                                  supported_decks_out, roads)
    if not enabled:
        return context
    rows = context if context_box is exact else [r for r in context if geotiles.box_owns(exact, *r[1:3])]
    return euguardrails.extend(frame, roads, exact, elev, rows, decks, context=context)
