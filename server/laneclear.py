"""The last check of a road tile's props and barriers: nothing solid in a lane of the roads as they are drawn.

The makers (furniture, railways, busfurniture, guardrails, medians ...) each keep off the road in their own way, some by
the class's width, some not at all (a mapped lamp stands at its mapped point). Here every lamp and level crossing device
inside a carriageway moves beside it or goes, and a barrier module across the lanes goes. The rules are earthfast's
laneclear.rs; this file only gathers the rows and the roads for it."""
import numpy as np

import fast
import furniture
import guardrails
import roads as roadsmod

LAMP_OFF_M = 0.6            # m a moved lamp's foot stands beside the carriageway's edge
DEVICE_OFF_M = 1.2          # m a moved crossing device's (railways.CROSSING_SIGN_OFF_M)
DEVICES = ("rrcross", "rrflash", "rrgate", "rrwalk")
STREET_NEAR_M = 150.0       # m round a road tile the underpasses' ground is asked for (street_tunnels): a lamp moves some metres
#                             and a median's barrier looks 40 m past the tile for roads 50 m off (medians.rs, modules)
CAP_LENGTH_M = 1.5          # m of a cap's line tested (a run's module: guardrails.MODULE_LENGTH_M)


def available():
    """Does the loaded kernel have the check (laneclear.rs)? Without it a tile keeps its rows as they were made."""
    return hasattr(fast._ef, "lane_posts") and hasattr(fast._ef, "lane_barriers")


def ways(roads, decks=()):
    """(points (n, 3), offsets, spec (ways, 4)) for the kernels, of roads (build_tile roads_out: (fid, spec, line
    (k, 3), ...)) and decks (bridges.parts: (fid, spec, xy, z, lon)). spec: half width, the driving lanes' right and
    left edges (signed from the centre line, left positive: the shoulders and parking strips left out), one-way."""
    lines, spec = [], []
    items = [(r[1], np.asarray(r[2], np.float64)) for r in roads]
    items += [(d[1], np.column_stack((d[2], d[3]))) for d in decks]
    for sp, line in items:
        if sp is None or line.ndim != 2 or len(line) < 2 or line.shape[1] < 3 or not np.isfinite(line[:, :3]).all():
            continue
        half, park = sp.width / 2, roadsmod.parking_width(sp) / 2
        lines.append(line[:, :3])
        spec.append((half, -half + park + roadsmod.edge_margin(sp, -1), half - park - roadsmod.edge_margin(sp, 1),
                     float(bool(sp.oneway))))
    if not lines:
        return None
    return (np.ascontiguousarray(np.concatenate(lines)), np.r_[0, np.cumsum([len(ln) for ln in lines])].astype(np.int64),
            np.array(spec, np.float64))


def _near(xy, box):
    """(first, last) point of the line xy (n, 2) between its first and its last segment within STREET_NEAR_M of box
    (x0, y0, x1, y1), None without one. Pure."""
    lo, hi = np.minimum(xy[:-1], xy[1:]), np.maximum(xy[:-1], xy[1:])
    far = ((hi < np.array(box[:2]) - STREET_NEAR_M) | (lo > np.array(box[2:]) + STREET_NEAR_M)).any(1)
    at = np.flatnonzero(~far)
    return (int(at[0]), int(at[-1]) + 1) if len(at) else None


def street_tunnels(parts, ground, box=None):
    """The stretches of the tunnels' open parts ((fid, spec, xy, z, lon): TunnelProfiles.open_parts) drawn as a street on the
    ground, as road rows ((fid, spec, line (k, 3), lon)): a short underpass in ground that shows no cutting crosses the
    road over it at its level, and that road's median barrier stood across it (Portici's A3, GitHub #2141). ground:
    (xy (n, 2)) -> z. box: the road tile's, only a line's stretch near it is looked at (a tunnel's far end lay on an
    airport, whose ground was smoothed for it: 4 s in one tile of Baltimore's harbour)."""
    if not hasattr(fast._ef, "tunnel_street_runs"):     # (a kernel before it: as before)
        return []
    out = []
    for fid, spec, xy, z, lon in parts:
        xy, z = np.asarray(xy, np.float64)[:, :2], np.ascontiguousarray(np.asarray(z, np.float64))
        if len(xy) < 2 or len(z) != len(xy):
            continue
        if box is not None and np.isfinite(xy).all() and np.isfinite(z).all():      # (else whole: ways leaves such a run out)
            near = _near(xy, box)
            if near is None:
                continue
            xy, z = xy[near[0]:near[1] + 1], z[near[0]:near[1] + 1]
        over = np.ascontiguousarray(np.asarray(ground(xy), np.float64).ravel())
        out += [(fid, spec, np.column_stack((xy, z))[a:b + 1], lon) for a, b in fast._ef.tunnel_street_runs(z, over)]
    return out


def crossing_median(under, country=None):
    """street_tunnels' rows a median barrier opens for: all but a divided road's own carriageways (medians.flags_of's
    candidates), which would make a barrier along the underpass, where a road's own underpass has none."""
    import medians
    return [r for r in under if not medians.flags_of(r[1], country=country) & 1]


def _margin(group):
    """m beside the road a post of this group is moved to, None for a row this check leaves alone (a utility pole and
    the lamp on it carry wires: mappedpoles and furniture place them)."""
    if group in furniture.LAMP_HEADS or group in furniture.MAPPED_LAMP_HEADS:
        return None if group == furniture.G_POLELAMP else LAMP_OFF_M
    return DEVICE_OFF_M if str(group).startswith(DEVICES) else None


def corners(walks):
    """(points (m, 3), offsets) for the kernel of the paved corners among a tile's walks (roads.py: the junction's
    middle, then the kerb round the corner), None without any."""
    rings = [np.asarray(w["corner"]["fill"], np.float64)[:, :3] for w in walks or ()
             if "corner" in w and w["corner"].get("fill") is not None]
    rings = [r for r in rings if len(r) >= 4 and np.isfinite(r).all()]
    if not rings:
        return None
    return np.ascontiguousarray(np.concatenate(rings)), np.r_[0, np.cumsum([len(r) for r in rings])].astype(np.int64)


def clear_posts(props, ways_, ground, corners_=None):
    """props with the lamps and crossing devices inside a carriageway moved beside it (at the ground's height there:
    ground(xy (n, 2)) -> z) or left out, those on a junction's paved corner (corners') moved behind its kerb, a lamp's
    lenses and glows with it: (rows, moved, dropped)."""
    if not props or ways_ is None:
        return props, 0, 0
    at = [(i, m) for i, m in ((i, _margin(r[0])) for i, r in enumerate(props)) if m is not None]
    if not at:
        return props, 0, 0
    posts = np.array([(props[i][1], props[i][2], props[i][3], m) for i, m in at], np.float64)
    x, y, verdict = fast._ef.lane_posts(posts, *ways_)
    if corners_ is not None and hasattr(fast._ef, "corner_posts"):      # (a kernel before it: as before)
        x, y, behind = fast._ef.corner_posts(np.column_stack((x, y, posts[:, 2:])), *corners_, *ways_)
        verdict = np.where(behind & (verdict != 2), 1, verdict)
    hit = np.flatnonzero(verdict)
    if not len(hit):
        return props, 0, 0
    old = np.asarray(ground(posts[hit, :2]), np.float64).ravel()
    new = np.asarray(ground(np.c_[x[hit], y[hit]]), np.float64).ravel()
    out, heads = list(props), {}
    for k, z0, z1 in zip(hit, old, new):
        i = at[k][0]
        row = props[i]
        shift = None if verdict[k] == 2 else (float(x[k] - posts[k, 0]), float(y[k] - posts[k, 1]), float(z1 - z0))
        if len(row) >= 8:
            for lens in furniture.lamp_lenses([row]):
                heads[_key(lens)] = shift
        out[i] = _shifted(row, shift)
    if heads:
        out = [_shifted(r, heads[_key(r)]) if r is not None and _key(r) in heads else r for r in out]
    dropped = int((verdict == 2).sum())
    return [r for r in out if r is not None], len(hit) - dropped, dropped


def _key(row):
    return (row[0],) + tuple(round(float(v), 2) for v in row[1:4])


def _shifted(row, shift):
    if shift is None:
        return None
    moved = [round(float(v) + d, 2) for v, d in zip(row[1:4], shift)]
    return type(row)([row[0], *moved, *row[4:]])


def clear_barriers(rows, ways_):
    """The barrier rows (guardrails.forest_rows' layout) without the modules in the lanes: (rows, dropped). Posts and
    signs among them pass."""
    at = [i for i, r in enumerate(rows) if len(r) >= 17 and _barrier(int(r[0]))] if ways_ is not None else []
    if not at:
        return rows, 0
    r = np.array([rows[i][:14] for i in at], np.float64)
    jersey = np.isin(r[:, 0], (guardrails.G_JERSEY, guardrails.G_JERSEY_END))
    axis = np.where(jersey[:, None], r[:, 11:14], r[:, 8:11])       # (the jersey model runs along its y axis)
    axis /= np.maximum(np.sqrt((axis * axis).sum(1)), 1e-9)[:, None]
    half = np.array([CAP_LENGTH_M if _cap(int(g)) else guardrails.MODULE_LENGTH_M for g in r[:, 0]])[:, None] / 2
    bad = fast._ef.lane_barriers(np.ascontiguousarray(np.hstack([r[:, 1:4] - axis * half, r[:, 1:4] + axis * half])), *ways_)
    gone = {at[k] for k in np.flatnonzero(bad)}
    return [q for i, q in enumerate(rows) if i not in gone] if gone else rows, len(gone)


def _barrier(group):
    """A module of a barrier (the stock rail, its caps and back faces, the jersey and cable barriers, the European
    rails), not a post or a sign."""
    return 0 <= group <= guardrails.G_CABLE or group >= len(guardrails.STOCK_GROUPS)


def _cap(group):
    if group >= len(guardrails.STOCK_GROUPS):
        return (group - len(guardrails.STOCK_GROUPS)) % 3 != 0      # (euguardrails.GROUPS: run, start, end per family)
    return group in (1, 2, 4, 5, guardrails.G_JERSEY_END)
