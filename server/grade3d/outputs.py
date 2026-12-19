"""Step 8 of the 3D solve: the heights as the build reads them.

    profiles(network, samples, z) -> {fid: [(xy (k, 2), z (k,), mode)]}

The grader's _Planner._shape_region form, read by every consumer of the interchange solve today (_shape_at): the decks
(roads.DECK_Z_HOOK), the tunnels' floors (roads.TUNNEL_Z_HOOK), the tracks' beds (railways.TRACK_Z_HOOK), the road plans
and through them the terrain's fills and cuts (grading._apply_shapes). One piece per member, from its own start to its
own end (the path's samples on it, its two ends' heights interpolated along the path: _shape_at drops a point more than
0.5 m past a piece's end):

- a deck: "deck" under its road's feature id;
- a tunnel: "cut" (the tube's floor);
- a road on the ground: "set" (the plan takes the solve's height: the solve is the road's profile, its fill and cut);
- a track and a track's deck: "track" under "rail:<way>", the bed the railways draw on.

The heights are the solve's, in the frame the ground was read in (the planner's)."""
import numpy as np

from . import network as _network

MODE = {"deck": "deck", "tunnel": "cut", "ground": "set", "rail": "track", "rail_deck": "track"}


def fid_of(m):
    """The feature id the build asks member m's heights under: a road's (its lane section's) id, "rail:<way>" for a
    track."""
    fam, way = _network.way_of(m)
    if fam == "rail":
        return "rail:" + way
    return str(m.key[0] if isinstance(m.key, tuple) else m.key)


def pieces(network, samples, z):
    """[(member, xy (k, 2), z (k,))]: each member's stretch of its path, its own ends included, in its own direction."""
    return [(i, xy, zz) for i, xy, zz, _p, _s in pieces_on_paths(network, samples, z)]


def pieces_on_paths(network, samples, z):
    """pieces' [(member, xy, z, path, s (k,))]: with the path each is on and its points' arc lengths along it."""
    out = []
    net = network.net
    for p, path in enumerate(network.paths):
        sl = samples.of(p)
        s, zp, xyp = samples.s[sl], np.asarray(z[sl], np.float64), samples.xy[sl]
        for k, (i, forward) in enumerate(path.parts):
            line = net.lines[i]
            if len(line) < 2:
                continue
            a, b = float(path.start[k]), float(path.start[k] + net.L[i])
            inner = (s > a + 1e-6) & (s < b - 1e-6)
            ends = (line[0], line[-1]) if forward else (line[-1], line[0])
            xy = np.concatenate([ends[0][None], xyp[inner], ends[1][None]])
            zz = np.concatenate([[np.interp(a, s, zp)], zp[inner], [np.interp(b, s, zp)]])
            ss = np.concatenate([[a], s[inner], [b]])
            if not forward:
                xy, zz, ss = xy[::-1], zz[::-1], ss[::-1]
            out.append((i, np.ascontiguousarray(xy), np.ascontiguousarray(zz), p, np.ascontiguousarray(ss)))
    return out


def profiles(network, samples, z):
    """{fid: [(xy, z, mode)]} of the solve's heights z (step 7's, per sample)."""
    prof = {}
    for i, xy, zz in pieces(network, samples, z):
        m = network.members[i]
        prof.setdefault(fid_of(m), []).append((xy, zz, MODE[m.kind]))
    return prof


def ceilings(network, samples, problem, z):
    """{fid: [(xy (k, 2), ceiling (k,), "ceil")]} of every road tunnel member a deck or a track passes over: per point
    of its piece (pieces'), the underside of the deck or track the solve holds over it there, the lowest (its road or
    bed less its own structure, gradeshapes.structure_depth: a deck's for its span, a track's rail deck's, a road's
    COVER_M where the solve makes it a deck over the tube, decks.spans); NaN where none is. A road on the ground over a
    tube is the tube's lid, not its roof: the tube is fitted under it as under the ground (roads.TunnelProfiles'
    bore fits), and it gives none. The clearances' own pairs ("ge" couplings of problem: each upper sample over its
    lower one), so what the builder lays under the deck or track (roads.TUNNEL_CEIL_HOOK: the tube's vault fitted under
    it, or the stretch left open with it as the roof) is where the solve made room for it: a tube sized from the ground
    roads alone stood through the decks and tracks over it, Suedtiroler Platz's Guertel tube 0.7 m up into a bridge's
    girders, the A25's low boxes at Popoli into the girders of the street deck the solve made over them (#269, #266).
    And in mode "carry" the underside of the tracks on the ground alone: a track at grade rests on the tube's cover (a
    deck is its roof, the stretch under it open under the bridge), roads.TUNNEL_CARRY_HOOK."""
    import gradeshapes as _gsh
    from . import decks as _decks
    net = network.net
    on_deck = np.zeros(len(samples), bool)       # (the ground roads' samples on a deck the solve makes)
    for (p, _fid), arcs in _decks.spans(network, samples, problem, z).items():
        sl = samples.of(p)
        s = samples.s[sl]
        for a, b in arcs:
            on_deck[np.flatnonzero((s >= a - 1e-6) & (s <= b + 1e-6)) + int(samples.off[p])] = True
    low = np.full(len(samples), np.inf)
    track = np.full(len(samples), np.inf)
    for (pu, iu, pl, il, kind, *_v), (what, _k) in zip(problem.couplings, problem.why):
        if kind != "ge" or what != "clear":
            continue
        u, l = int(samples.off[pu]) + iu, int(samples.off[pl]) + il
        if network.members[int(samples.member[l])].kind != "tunnel" or not np.isfinite(z[u]):
            continue
        mu = network.members[int(samples.member[u])]
        if not (mu.kind in ("deck",) + _gsh.RAILS or (mu.kind == "ground" and on_deck[u])):
            continue
        under = float(z[u]) - _gsh.structure_depth(net, int(samples.member[u]), int(samples.member[l]))
        low[l] = min(low[l], under)
        if mu.kind == "rail":
            track[l] = min(track[l], under)
    prof = {}
    for mode, got in (("ceil", low), ("carry", track)):
        if np.isfinite(got).any():
            _on_tunnels(network, samples, np.where(np.isfinite(got), got, np.nan), mode, prof)
    return prof


def _on_tunnels(network, samples, ceil, mode, prof):
    """prof with ceil (per sample, NaN where none) on the tunnel members' pieces as (xy, values, mode) (ceilings')."""
    for i, xy, _zz, p, ss in pieces_on_paths(network, samples, ceil):
        m = network.members[i]
        if m.kind != "tunnel":
            continue
        # (the piece's points: its path's samples on it and its two ends. Each run of points under an upper reaches one
        # point on either side (an end of the piece too), at its end's ceiling, never one interpolated over a gap: the
        # solve couples the samples within the upper's reach, and read between them (segments join finite points only)
        # the footprint of a track over the tube fell short of it, the tube's vault on under the Rome-Pescara line's
        # second track at Popoli, through its span, #269)
        sl = samples.of(p)
        s, c = samples.s[sl], ceil[sl]
        k = np.clip(np.searchsorted(s, ss), 0, len(s) - 1)
        k = np.where((k > 0) & (np.abs(s[np.maximum(k - 1, 0)] - ss) < np.abs(s[k] - ss)), k - 1, k)
        cz = _reach_one(np.where(np.abs(s[k] - ss) <= 1e-6, c[k], np.nan))
        if np.isfinite(cz).any():
            prof.setdefault(fid_of(m), []).append((xy, cz, mode))


def _reach_one(c):
    """c (a path's per-sample ceilings, NaN where none) with every NaN sample beside a finite one given its finite
    neighbour's (the lower of two). Pure."""
    c = np.asarray(c, np.float64)
    out = c.copy()
    fin = np.isfinite(c)
    left = np.r_[False, fin[:-1]]
    right = np.r_[fin[1:], False]
    nb = np.fmin(np.r_[np.nan, c[:-1]], np.r_[c[1:], np.nan])
    fill = ~fin & (left | right)
    out[fill] = nb[fill]
    return out


def summary(prof):
    """Counts of the profiles by mode, and their points."""
    out = {}
    for lst in prof.values():
        for xy, _z, mode in lst:
            out[mode] = out.get(mode, 0) + 1
            out["points"] = out.get("points", 0) + len(xy)
    out["fids"] = len(prof)
    return out
