"""Line markings on the mapped sports pitches: football, tennis, basketball, volleyball (Robitnik's PR #1156; the
geometry in Rust, native/earthfast/src/pitches.rs).

Overture's land_use has the pitches as polygons (class "pitch"), most with the sport in their OSM tags. A pitch that
fills its smallest enclosing rectangle, has one sport we know and a size that fits it gets that sport's white lines,
as road mesh line chunks (like a car park's stall lines: the road mesh lays them on the ground). Anything else gets
none: wrong markings are worse than none. The ground under them:
- terrain: grass and artificial turf get the fairway's layer, mown grass without 3D blades through the lines, and a
  paved court with lines the asphalt's (surface.paint_golf);
- the generated ground leaves out the outline it paints on every pitch where the real lines are drawn (genground.py).
BNE_PITCHES=off turns all of it off (a build switch: every key that needs it has it, revisit.switches_key).
"""
import logging
import os

import numpy as np

import fast
import mapcells

log = logging.getLogger("earthd.pitches")

ON = (os.environ.get("BNE_PITCHES") or "on").strip().lower() not in ("off", "0", "no", "false")
NEED = 704                  # earthfast pitch_tags / pitch_lines / pitch_within / pitch_chunks
TURF, HARD = 1, 2           # pitch_tags' grounds
REACH_M = 80.0              # a pitch's centre is at most this far from its lines (130 x 90 m)


def _text(col, i):
    v = col[i] if col is not None else None
    return v if isinstance(v, str) else ""


def rows(f):
    """{row: (sport, ground)} (earthfast.pitch_tags) of the pitches in a land_use Features, read once for each layer."""
    got = f.__dict__.get("_pitch_rows")
    if got is None:
        got = {}
        cls = f.attrs.get("class")
        if cls is not None and len(f):
            ef = fast.native(NEED, "sports pitches")
            tags, surf = f.attrs.get("tags"), f.attrs.get("surface")
            for i in np.flatnonzero((np.asarray(cls) == "pitch") & (np.asarray(f.kind) == 3)).tolist():
                got[i] = ef.pitch_tags(_text(tags, i), _text(surf, i))
        f.__dict__["_pitch_rows"] = got
    return got


def _rings(f, i):
    return [np.ascontiguousarray(part[0], np.float64) for part in f.parts(i) if part and len(part[0]) >= 3]


def _pieces(f, i, key, more):
    """The outer rings (lon, lat) of a pitch the map cells cut, from every cell it is in, in the cells' order: the same
    whichever piece it is asked for. None while a cell is missing: half a football pitch passes for a small one."""
    fid, got, todo = str(f.ids[i]), {}, [(key, f)]
    asked = {(key.x, key.y)}
    while todo:
        k, g = todo.pop()
        if g is None:
            return None
        j = g.index(fid) if len(g) else -1
        if j < 0:                   # (it touches this cell's border and has no area in it)
            continue
        rings = got[(k.x, k.y)] = _rings(g, j)
        if not rings:
            continue
        p = np.concatenate(rings)
        lon0, lat0, lon1, lat1 = k.bounds()
        for col, edge, dx, dy in ((0, lon0, -1, 0), (0, lon1, 1, 0), (1, lat1, 0, -1), (1, lat0, 0, 1)):
            at = (k.x + dx, k.y + dy)
            if at not in asked and (np.abs(p[:, col] - edge) <= 1e-9).any():
                asked.add(at)
                k2 = mapcells.CellKey(k.z, *at)
                todo.append((k2, more(k2)))
    return [r for at in sorted(got) for r in got[at]]


def lines_of(f, i, key=None, more=None):
    """(lon / lat (2 n, 2), widths (n,), centre) of row i's lines (earthfast.pitch_lines), or None: no lines. key: f's map
    cell, more(cell): another cell's land_use Features or None (for a pitch the cells cut)."""
    sport = rows(f).get(i, (0, 0))[0]
    if not ON or not sport:
        return None
    ef = fast.native(NEED, "sports pitches")
    if f.clipped is not None and bool(f.clipped[i]):
        rings = _pieces(f, i, key, more) if key is not None and more is not None else None
        return ef.pitch_lines(sport, rings) if rings else None
    memo = f.__dict__.setdefault("_pitch_lines", {})
    if i not in memo:
        memo[i] = ef.pitch_lines(sport, _rings(f, i))
    return memo[i]


def ground_mask(f, ground):
    """Which rows of a land_use Features take this ground (bool (n,)), or None: TURF every grass pitch, HARD the paved
    courts of the sports with lines."""
    if not ON or f is None or not len(f):
        return None
    sel = [i for i, (sport, g) in rows(f).items() if g == ground and (sport or g == TURF)]
    if not sel:
        return None
    out = np.zeros(len(f), bool)
    out[sel] = True
    return out


def marked(items):
    """Per polygon of items [(class is pitch, its lines (lines_of) or None, its rings)], in one frame: whether its painted
    outline gives way to real lines: its own, or those of a pitch its middle lies in (the hockey field on a football
    pitch's turf)."""
    ef = fast.native(NEED, "sports pitches")
    own = [rings[0] for _p, lines, rings in items if lines is not None]
    out = []
    for pitch, lines, rings in items:
        if lines is None and pitch and own:
            mid = (rings[0].min(0) + rings[0].max(0)) / 2.0
            out.append(ef.pitch_within((float(mid[0]), float(mid[1])), own))
        else:
            out.append(lines is not None)
    return out


def chunks(frame, tx, ty, md):
    """The road mesh line chunks of the pitches in road tile (tx, ty) (blockworker, earthd)."""
    if not ON or md is None:
        return []
    import roads
    box = tuple(float(v) for v in roads.tile_bbox(tx, ty))

    def land(k):
        return md.cell(k, layers=("land_use",), kind="demand").layers.get("land_use")
    found = {}
    for k in roads.cells_of_tile(frame, tx, ty, margin=0.0):
        f = land(k)
        if f is None or not len(f):
            continue
        todo = [i for i, (sport, _) in rows(f).items() if sport]
        if not todo:
            continue
        b = f.boxes(frame)
        for i in todo:
            fid = str(f.ids[i])
            if fid in found or b[i, 0] > box[2] or b[i, 2] < box[0] or b[i, 1] > box[3] or b[i, 3] < box[1]:
                continue
            found[fid] = lines_of(f, i, k, land)
    found = [found[fid] for fid in sorted(found) if found[fid] is not None]
    if not found:
        return []
    import buildings
    ef = fast.native(NEED, "sports pitches")
    halls = [np.ascontiguousarray(r, np.float64) for r in buildings.near_rings(frame, tx, ty, md, margin=REACH_M)]
    out = []
    for lonlat, widths, centre in found:
        e, n, _ = frame.geodetic_to_enu(np.r_[lonlat[:, 1], centre[1]], np.r_[lonlat[:, 0], centre[0]], 0.0)
        if ef.pitch_within((float(e[-1]), float(n[-1])), halls):
            continue
        out += ef.pitch_chunks(np.column_stack([e[:-1], n[:-1]]), widths, box)
    return out
