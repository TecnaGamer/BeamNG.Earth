"""Preserve lane/placement changes hidden inside merged highway features (from PR #880 by DerEifrige-f).

Overture merges the OpenStreetMap ways between two junctions into one segment; a motorway's ways there can hold 3 lanes
and then 4 (an auxiliary lane opening before an exit). The segment had one lane count: one width. split() cuts it
where its ways' lane counts change, into sections with their own counts (their own widths), before any geometry
consumer sees the roads and before the bends are rounded (mapdata: levelways, lane sections, roadsmooth). Sections
retain linear-referenced rules and connector identities; painting, grading, structures and traffic consequently consume
the same physical carriageway centre lines. Each section stays on the map's line, with its own placement=*: where its
lanes stand is the build's, as for any road (roads.road_layout, roads.Placement: a placed section where its placement
says, an unplaced one beside the section of fewer lanes it goes on from, widened toward its added lanes, its median
edge where it was; the width tapers at their joint on that side alone, tapers::joint_sides; GitHub fork #331). A slip
road's mouth at a placed auxiliary lane's end still moves out to the lane here (_ramp_mouths: the placement says where).
No geographic or feature-ID overrides. BNE_LANE_SECTIONS=off: none (as before).
"""
import os
import re

import numpy as np

import fast
import mapgeom
import railtags

ON = os.environ.get("BNE_LANE_SECTIONS", "on").lower() not in ("off", "0", "false")
VERSION = 5                 # (mapdata.versions(): the derived caches are built again when it changes; 2: a link's
                            # mouth on its bridge or tunnel stays on its joint, _structure_mouth; 3: every section
                            # carries its road's most lanes, LANE_MAX; 4: every section on the map's line with its own
                            # placement=*, laid by the build: GitHub fork #331; 5: its profile's "base", the lanes its
                            # road keeps: a divided road's cap leaves its added lanes be, roads._section_bases, #352)
PROFILE = "lane_section_profile"
LANE_MAX = "lane_evidence_max"  # attrs: the most lanes the map's lane data gave the road before it was split
                                # (roads._lane_evidence of the unsplit layer): its mapped width is judged by them
                                # (roads.width_rejected), not by the one section's count
# the joins' state the new layer keeps (_new_layer): the rail / lane tag builds joined and the joined rail / sign nodes
# (points, not lines: without them a split cell lost its level crossings, catenary masts and German sign nodes, tq483).
# Not _road_revision: the new layer is a new object with none of the source's memos, and at 0 it never equals an
# unsplit layer's of the same cell (>= 1: its joins' roadlanes.invalidate) in the memos keyed by cell and revision
# (roadsys._Cells.table, paintlist._cell_key)
# (_bnge_joinev: the joins' evidence, tq557 D3 S3: read by the decision archive only)
KEPT = ("_lanes_built", "_rails_built", "_rail_nodes", "_sign_nodes", "_bnge_joinev")


def _cols(f):
    """Layer f's columns as roadnet::lanesplit reads them."""
    import roads
    a = f.attrs
    return ([str(x) for x in f.ids.tolist()], np.ascontiguousarray(f.kind, np.uint8),
            np.ascontiguousarray(f.part_off, np.int64), np.ascontiguousarray(f.ring_off, np.int64),
            np.ascontiguousarray(f.coord_off, np.int64), np.ascontiguousarray(f.lonlat, np.float64).reshape(-1, 2),
            a.get("class"), f.rules.get("oneway"), f.rules.get("subclass"), a.get("subclass"), a.get("osm_lanes"),
            a.get(railtags.lane_attr("lanes")), a.get(railtags.LANE_PARTS),
            {str(k): float(v) for k, v in roads.LANE_W.items()}, float(roads.LANE_W_DEFAULT),
            (float(roads.SHOULDER_M), float(roads.SHOULDER_WIDE_M), int(roads.SHOULDER_WIDE_LANES)))


def _joint_specs(f):
    """{(lon, lat) rounded to 6 places: [(tangent x, tangent y, target m, tail, class, turning)]}: every lane section's
    auxiliary lane at its own ends where its placement and turn lanes put the lane's edge (a slip road's mouth there
    moves out to it: split). Kept on f (earthfast roadnet::lanesplit::lane_joint_specs)."""
    cached = f.__dict__.get("_lane_section_joints")
    if cached is not None:
        return cached
    fast.require(383, "lane_joint_specs")
    joints = f.__dict__["_lane_section_joints"] = fast._ef.lane_joint_specs(*_cols(f))
    return joints


def _structure_mouth(f, i, end):
    """Whether link i's mouth (its end 0 / -1) is on a bridge or tunnel range the map gives it (roads.tag_level_ranges):
    a deck's (a tube's) end at the joint it leaves its road from. Moved out to its lane, the deck's end left the joint the
    chain solver and the grading join decks and roads at (roads.BridgeProfiles: END_JOIN_*, PIN_M; grading
    APPROACH_TOUCH_M): the exit ramp's deck at the A7's junction with the B 286 at Schweinfurt (2026-11-16) began 4 m off
    the A7's joint, its approach was raised 3.2 m for a deck taken to start on the ground, and the A7's deck beside it
    went up 2 m within 2 m of its abutment, a wall at 116 km/h. Such a mouth stays on its joint, as without the
    sections (BNE_LANE_SECTIONS=off); a mouth on the ground still goes out to its lane."""
    import roads
    at = 0. if end == 0 else 1.
    return any(a - 1e-6 <= at <= b + 1e-6 for a, b, _kind in roads.tag_level_ranges(f, i))


def split(f, frame=None, context=None):
    """New Features where merged highways' lane counts change; identity if none.

    Only explicit per-source counts override the primary count. Missing parts
    keep the primary evidence; two-way roads and ambiguous references stay intact.
    """
    if f is None or not len(f) or PROFILE in f.attrs:
        return f
    # (the sections, their lines and profiles and the slip roads' mouths: earthfast roadnet::lanesplit; None: the
    # layer as it is)
    fast.require(686, "lane_split_jobs (sections on the map's line)")
    jobs = fast._ef.lane_split_jobs(*_cols(f), f, context, _joint_specs, lambda i, end: _structure_mouth(f, i, end))
    if jobs is None:
        return f
    out = _new_layer(f, jobs)
    return out.localize(frame) if frame is not None else out


def _new_layer(f, jobs):
    """The new layer of split's jobs (earthfast roadnet::splitlayer): each job a copy of its feature, or its section's
    (or moved mouth's) line, with its columns (the section's profile, count and lane tags, its placement=* among them;
    every road with its road's
    most lanes before the split clears its lane parts, LANE_MAX; the lane tag columns as objects: a section's tag strings
    may be longer than its road's) and its rule rows (the sections' cut points' connectors after each job's own). The
    joins' state is retained (KEPT); geometry / specification memos intentionally are not (_lane_section_joints: the
    source's lines and features, made while it was split)."""
    import roads
    fast.require(686, "lane_split_layer (a section's placement its own)")
    out = fast._ef.lane_split_layer(
        f, jobs, lambda: roads._lane_evidence(f), PROFILE, LANE_MAX,
        [(k, railtags.lane_attr(k)) for k in railtags.LANE_COLUMNS], railtags.lane_attr("lanes"),
        railtags.LANE_PARTS, mapgeom.Features, mapgeom.RuleTable)
    for key in KEPT:
        if key in f.__dict__:
            out.__dict__[key] = f.__dict__[key]
    if isinstance(out.__dict__.get("_bnge_joinev"), dict):     # (its own lists: entries appended to this layer only)
        out.__dict__["_bnge_joinev"] = {k: list(v) for k, v in out.__dict__["_bnge_joinev"].items()}
    return out


def profile(f, i):
    """Feature i's lane section profile (split), None for any other road."""
    col = f.attrs.get(PROFILE)
    return col[i] if col is not None else None


def replaced_roads(cells):
    """Unsplit IDs fully covered by intact lane sections in these cells.

    Neighbouring cells can have different lane-tag coverage. Keep the original if
    only part of its replacement is available; otherwise it duplicates the sections.
    """
    intervals = {}
    for f in cells:
        if f is None or PROFILE not in f.attrs:
            continue
        for i, fid in enumerate(f.ids):
            if not profile(f, i) or (f.clipped is not None and f.clipped[i]):
                continue
            match = re.fullmatch(r"(.+)~lanes(\d+)-(\d+)", str(fid))
            if match:
                parent, a, b = match.groups()
                intervals.setdefault(parent, set()).add((int(a), int(b)))
    covered = set()
    for parent, spans in intervals.items():
        end = 0
        for a, b in sorted(spans):
            if a > end:
                break
            end = max(end, b)
        if end == 1000000000:
            covered.add(parent)
    return covered


def phase(f, i):
    """m of its road before section i (its broken lines' dashes go on from the road's), 0. for any other road."""
    prof = profile(f, i)
    return prof["phase"] if prof else 0.
