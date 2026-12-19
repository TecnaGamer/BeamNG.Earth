"""Step 10 of the 3D solve: the shoulders that fit, rebuilt from the solved heights (#161).

    edges(network, pieces, lids) -> [(left (k,), right (k,))]   per piece (outputs.pieces_on_paths' with their heights),
                                                                 the half width it is built to on each side of its line
    narrowing(network, pieces, lids) -> the same, m less than its whole band (built): what the build takes off each
                                        side (lids: a road on the ground's points the build makes a deck of, edges)

The builders read the narrowing and take it off the width they build (grading._Planner._shape_narrow_at): a road
whose cells disagree on its width (two copies of one way, 8.6 and 10 m at Torbole) loses only what another road takes,
not the difference between the copies.

A road is its travel lanes (Member.lane, the volume the solve keeps clear, #155) and, outside them on each side, a band
out to the half width it is built to (built: Member.core, else Member.half: a paved shoulder or edge strip, parking, the
flat verge, a sidewalk; a road on the ground's graded core; a track's ballast). The user (#161): "reconstruct where a
shoulder is even possible, and skip adding shoulder where it isn't", after the solve, each side its own. A band fits as
far out from its travel edge as nothing else holds that place at its height:

- going out from its travel edge square to its line, it meets another road's or track's travel lanes (_ray_capsule);
- there the two hold the same height (_clash): a deck holds its slab under its road and its headroom over it, a tunnel
  its headroom and its roof, a road or a track on the ground the earth under it too (a tunnel under it, below its roof,
  excepted). A deck that clears the road beside it does not hold it: a road's band under a deck, or a deck's over a road,
  stays whole;
- the room between the two travel edges is then shared by the two bands in proportion to each one's own width (a band
  that fits whole at its share leaves the other its own). Two roads on the ground more than grading.WALL_CUT_M apart in
  height meet at a wall (grading.level_boundary): its band behind the face (wall_band: the ground flat at the lower
  one's level, then its climb to the higher one's) is the lower one's, kept whole, and the two bands share the rest of
  the room; with less room than that, neither has a band and the wall stands over their lanes alike. The user's choice
  on #169: "Wall in lower road's band", the shortfall shared in proportion, neither road's lanes taking it while room
  exists (the higher road's asphalt had run over the wall's top, a 15 cm ledge before a 2 m drop, at Bowker).

A road's own path (network.Path: its chain through its decks and tunnels and the ways that go on from it) does not cut
its band where it goes on (within the two half widths of the point, along the path): only another path, or the same
path further along (a hairpin's other leg), does. Where a height is not known (the solve's NaN) the band is whole, as
before.

Left is the left of the piece's own direction (the member's line's), as its points are."""
import hashlib
import itertools

import numpy as np
from scipy.spatial import cKDTree

import gradeshapes as _gsh

UNIT_EPS = 1e-9


def _ray_capsule(p, d, a, b, r):
    """The first distance u >= 0 along the rays p + u d (n, 2; d unit) at which each meets the capsule of its segment
    a..b (n, 2) of radius r (n,): inf where it never does, 0 where p lies in it. Pure."""
    e = b - a
    L = np.hypot(e[:, 0], e[:, 1])
    ok = L > UNIT_EPS
    eh = e / np.where(ok, L, 1.0)[:, None]
    m = np.stack([-eh[:, 1], eh[:, 0]], axis=1)
    w = p - a
    h0, dm = (w * m).sum(1), (d * m).sum(1)
    t0, de = (w * eh).sum(1), (d * eh).sum(1)
    big = np.inf

    def slab(x0, dx, lo, hi):
        """The u interval where lo <= x0 + u dx <= hi."""
        flat = np.abs(dx) <= UNIT_EPS
        sd = np.where(flat, 1.0, dx)
        u1, u2 = (lo - x0) / sd, (hi - x0) / sd
        a_ = np.where(flat, np.where((x0 >= lo) & (x0 <= hi), -big, big), np.minimum(u1, u2))
        b_ = np.where(flat, np.where((x0 >= lo) & (x0 <= hi), big, -big), np.maximum(u1, u2))
        return a_, b_

    a1, b1 = slab(h0, dm, -r, r)
    a2, b2 = slab(t0, de, 0.0, np.where(ok, L, 0.0))
    lo, hi = np.maximum(a1, a2), np.minimum(b1, b2)
    best = np.where((lo <= hi) & (hi >= 0.0) & ok, np.maximum(lo, 0.0), big)
    for c in (a, b):
        q = p - c
        bq = (q * d).sum(1)
        cq = (q * q).sum(1) - r * r
        disc = bq * bq - cq
        s = np.sqrt(np.maximum(disc, 0.0))
        u1, u2 = -bq - s, -bq + s
        hit = (disc >= 0.0) & (u2 >= 0.0)
        best = np.minimum(best, np.where(hit, np.maximum(u1, 0.0), big))
    return best


def _depth(network, i):
    """m of structure under member i's road where something passes under it (gradeshapes.structure_depth's)."""
    return _gsh.part_depth(network.members[i], float(network.net.L[i]))


def _span(deck, tunnel, z, head, depth, other_tunnel, lid=False):
    """(bottom, top) of what members hold at their places (arrays: deck / tunnel their kinds', other_tunnel whether the
    one beside is a tunnel, lid where a road on the ground is the deck the build makes of it over a tube: decks.find):
    a deck its slab under its road and its headroom over it, a tunnel its headroom and its roof, a road or track on the
    ground the earth under it too, but a tube bored under it below its roof; a lid its roof (depth) and no earth."""
    bottom = np.where(deck, z - depth, np.where(tunnel | other_tunnel, z, np.where(lid, z - depth, -np.inf)))
    top = np.where(tunnel, z + head + _gsh.COVER_M, z + head)
    return bottom, top


def _clash(deck_a, tunnel_a, za, ha, da, deck_b, tunnel_b, zb, hb, db, lid_a=False, lid_b=False):
    """Whether two members (arrays of each one's kind, height, headroom and depth, and where it is a lid: _span) hold
    the same place: their spans meet."""
    a0, a1 = _span(deck_a, tunnel_a, za, ha, da, tunnel_b, lid_a)
    b0, b1 = _span(deck_b, tunnel_b, zb, hb, db, tunnel_a, lid_b)
    return (a0 < b1) & (b0 < a1)


def wall_band():
    """m behind a wall's face that is the lower road's where two roads on the ground at other levels meet: the ground
    flat at its level, then its climb (grading.WALL_FLAT_M + WALL_T_M: the grading kernel's band behind the face)."""
    import grading
    return float(grading.WALL_FLAT_M + grading.WALL_T_M)


def built(m):
    """The half width member m is built to where its band fits whole: its core's (Member.core, else Member.half), never
    less than its lanes'."""
    lane = float(m.lane if m.lane is not None else m.half)
    return max(float(m.core if m.core is not None else m.half), lane)


def slab(m):
    """The half width member m is built to where the build makes a deck of it (a lid: decks.find): its own half width
    (its carriageway and paved shoulder: the slab), never less than its lanes'; not its core, the ground graded beside
    a road that stands on it."""
    return max(float(m.half), float(m.lane if m.lane is not None else m.half))


def narrowing(network, pieces, lids=None):
    """[(left (k,), right (k,))] per piece of pieces (as edges): m each side's band is narrowed by, built less the
    edge. A member's band is one along its whole line: a road on the ground's is its core where the build makes a deck
    of it too (lids), so its whole slab there is its core less its slab narrower, which the deck's builder takes back
    (roads.cut_fn)."""
    return [(built(network.members[pc[0]]) - left, built(network.members[pc[0]]) - right)
            for pc, (left, right) in zip(pieces, edges(network, pieces, lids))]


def edges(network, pieces, lids=None):
    """[(left (k,), right (k,))] per piece of pieces [(member, xy (k, 2), z (k,), path, s (k,))]: the half width it is
    built to on each side, its lanes' and its band's that fits (the module's rule). lids [(k,) bool] per piece: its
    points the build makes a deck of over a tube (decks.find; None: none). There the road is its slab, as wide as the
    road, over the roof the solve held (COVER_M): it holds no earth, so the road in the open beside the tube, which it
    clears, does not cut its band, nor it that road's. (As a road on the ground still, the SR17's deck over Via Aldo
    Moro at Popoli lost its band on the street's side at each end: with what its core lost taken off its slab, 0.8 m
    of deck left of its line at one end and right of it at the other, the user's "still all bendy", #193.)"""
    if not pieces:
        return []
    c = contacts(network, pieces, lids)
    fit = np.repeat(c.band_p[:, None], 2, axis=1)            # (left, right) of every point
    for col, h in enumerate(c.sides):
        # (a wall between two on the ground at other levels: its band, the lower one's, kept whole first, the rest
        # of the room the two bands'; less room than the wall: no band, the wall over their lanes alike,
        # grading.level_boundary)
        room = np.maximum(h.gap - np.where(h.walled, c.wall, 0.0), 0.0)
        na, nb = c.band_p[h.k], h.band_b
        share = np.where(na + nb > 0.0, room * na / np.where(na + nb > 0.0, na + nb, 1.0), 0.0)
        np.minimum.at(fit[:, col], h.k, share)
    return _split(fit, c.M, c.lane, c.off)


class _Side:
    """The clashes found on one side of every point (contacts): k (n,) the point, a / b (n,) the other's segment
    (its points' indices), t (n,) where along it the ray meets its lanes, mb (n,) its member, gap (n,) travel edge to
    travel edge along the ray (m, < 0 where their lanes overlap), dz (n,) the other's height less the point's there,
    band_b (n,) the other's band there, ground (n,) both on the ground, walled (n,) both on the ground at other levels
    (a wall between them)."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Contacts:
    """What contacts gives: the pieces' points flattened (P, Z, S, M, PA, T, N, off), each point's lane (lane[M]),
    band (band_p) and kind (ground_p: a road or track on the ground, not a lid), the wall's band (wall) and
    grading.WALL_CUT_M (wall_cut); sides: [left, right] _Side each."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


KEPT_CONTACTS = 2       # the contacts of this many different pieces are kept on a network


def contacts(network, pieces, lids=None):
    """_Contacts of pieces [(member, xy (k, 2), z (k,), path, s (k,))] (lids as edges'): for every point and side,
    where the ray square to its line from its travel edge meets another path's (or its own further along) travel lanes
    within its band, the other's band and the wall's of it, and the two hold the same place there (_clash). Edges
    shares the room so found out among the bands; the plan step (grade3d.plan) moves a road on the ground aside where
    there is less room than the wall between two of them needs. Read-only: the last KEPT_CONTACTS pieces' (their
    members, points, heights, paths, arc lengths and lids, to the bit) are kept on the network, and a caller that asks
    again gets the same object (the approaches of the solved heights and the moves ask the same pieces)."""
    import grading
    h = hashlib.md5(repr((wall_band(), float(grading.WALL_CUT_M), len(pieces))).encode())
    for i, xy, z, p, s in pieces:
        h.update(repr((int(i), int(p), len(xy))).encode())
        for a in (xy, z, s):
            h.update(np.ascontiguousarray(a, np.float64).tobytes())
    lid = np.concatenate([np.asarray(v, bool) for v in lids]) if lids is not None and len(lids) else np.zeros(0, bool)
    h.update(lid.tobytes() if lid.any() else b"-")          # (no lid, as None or as all False, is one thing)
    key = h.digest()
    kept = network.__dict__.setdefault("_contacts_kept", [])
    for k, got in kept:
        if k == key:
            return got
    got = _contacts_of(network, pieces, lids)
    kept.append((key, got))
    del kept[:-KEPT_CONTACTS]
    return got


def _contacts_of(network, pieces, lids):
    """contacts, made."""
    mem = network.members
    lane = np.array([float(m.lane if m.lane is not None else m.half) for m in mem], np.float64)
    half = np.array([built(m) for m in mem], np.float64)
    band = half - lane
    head = np.array([_gsh.headroom(m) for m in mem], np.float64)
    depth = np.array([_depth(network, i) for i in range(len(mem))], np.float64)
    deck = np.array([m.kind in ("deck", "rail_deck") for m in mem], bool)
    tunnel = np.array([m.kind == "tunnel" for m in mem], bool)
    ground = np.array([m.kind == "ground" for m in mem], bool)
    import grading
    wall, wall_cut = wall_band(), float(grading.WALL_CUT_M)
    # every piece's points, and its segments (each point to the next of its piece)
    P = np.concatenate([xy for _i, xy, _z, _p, _s in pieces])
    Z = np.concatenate([np.asarray(z, np.float64) for _i, _xy, z, _p, _s in pieces])
    S = np.concatenate([s for _i, _xy, _z, _p, s in pieces])
    M = np.concatenate([np.full(len(xy), i) for i, xy, _z, _p, _s in pieces])
    PA = np.concatenate([np.full(len(xy), p) for _i, xy, _z, p, _s in pieces])
    off = np.r_[0, np.cumsum([len(xy) for _i, xy, _z, _p, _s in pieces])]
    T = np.concatenate([_tangents(xy) for _i, xy, _z, _p, _s in pieces])
    N = np.stack([-T[:, 1], T[:, 0]], axis=1)
    sa = np.concatenate([np.arange(off[k], off[k + 1] - 1) for k in range(len(pieces))]).astype(np.int64)
    sb = sa + 1
    # (per point: a lid's band its slab's, a deck's holding, not a road on the ground's)
    lid = np.concatenate([np.asarray(v, bool) for v in lids]) if lids is not None else np.zeros(len(P), bool)
    lid &= ground[M]
    slab_band = np.array([slab(m) for m in mem], np.float64) - lane
    band_p = np.where(lid, slab_band[M], band[M])
    ground_p = ground[M] & ~lid
    found = [[], []]
    out = _Contacts(P=P, Z=Z, S=S, M=M, PA=PA, T=T, N=N, off=off, lane=lane, band_p=band_p, ground_p=ground_p,
                    wall=wall, wall_cut=wall_cut, sides=[])
    if not len(sa):
        out.sides = [_side([]), _side([])]
        return out
    mid = (P[sa] + P[sb]) / 2
    seg_half = np.hypot(*(P[sb] - P[sa]).T) / 2
    tree = cKDTree(mid)
    reach = lane[M] + band_p + band.max() + lane.max() + seg_half.max() + wall
    known = np.isfinite(Z)
    for c0 in range(0, len(P), 2048):
        rows = np.arange(c0, min(c0 + 2048, len(P)))
        hits = tree.query_ball_point(P[rows], reach[rows])
        n = np.fromiter(map(len, hits), np.int64, len(hits))
        k = np.repeat(rows, n)
        j = np.fromiter(itertools.chain.from_iterable(hits), np.int64, int(n.sum()))
        if not len(k):
            continue
        a_, b_ = sa[j], sb[j]
        mb = M[a_]
        # (its own path where it goes on is not another's: the path's samples within the two half widths along it)
        own = (PA[a_] == PA[k]) & (np.minimum(np.abs(S[a_] - S[k]), np.abs(S[b_] - S[k])) <= half[M[k]] + half[mb])
        keep = ~own & known[k] & known[a_] & known[b_]
        k, a_, b_, mb = k[keep], a_[keep], b_[keep], mb[keep]
        if not len(k):
            continue
        ma = M[k]
        lid_b = lid[a_] & lid[b_]                               # (the other's segment a lid: both its ends)
        band_b = np.where(lid_b, slab_band[mb], band[mb])
        ground_b = ground[mb] & ~lid_b
        # (the kd reach is one worst-case radius: a pair the ray cannot meet within the room (near) is dropped before its
        # ray, by bounds that lose none: the segment within room + the other's lane of the point, and its capsule across
        # the point's tangent and on the ray's side)
        wall_b = np.where(ground_p[k] & ground_b, wall, 0.0)
        room = lane[ma] + band_p[k] + band_b + wall_b
        e = P[b_] - P[a_]
        t = np.clip(((P[k] - P[a_]) * e).sum(1) / np.maximum((e * e).sum(1), 1e-12), 0.0, 1.0)
        d = P[a_] + t[:, None] * e - P[k]
        lb_ = lane[mb] + 1e-6
        close = np.hypot(d[:, 0], d[:, 1]) <= room + lb_
        if not close.all():
            k, a_, b_, mb, ma = k[close], a_[close], b_[close], mb[close], ma[close]
            lid_b, band_b, ground_b, wall_b, lb_ = lid_b[close], band_b[close], ground_b[close], wall_b[close], lb_[close]
            if not len(k):
                continue
        ta, tb_ = ((P[a_] - P[k]) * T[k]).sum(1), ((P[b_] - P[k]) * T[k]).sum(1)
        na, nb2 = ((P[a_] - P[k]) * N[k]).sum(1), ((P[b_] - P[k]) * N[k]).sum(1)
        across = (np.minimum(ta, tb_) <= lb_) & (np.maximum(ta, tb_) >= -lb_)
        for col, side in ((0, 1.0), (1, -1.0)):
            ahead = across & ((np.maximum(na, nb2) if side > 0 else -np.minimum(na, nb2)) >= -lb_)
            u = np.full(len(k), np.inf)
            if ahead.any():
                at = np.flatnonzero(ahead)
                u[at] = _ray_capsule(P[k[at]], side * N[k[at]], P[a_[at]], P[b_[at]], lane[mb[at]])
            gap = u - lane[ma]                                    # (travel edge to travel edge, along the ray)
            near = gap < band_p[k] + band_b + wall_b
            if not near.any():
                continue
            kk, aa, bb, mm, uu, gg = k[near], a_[near], b_[near], mb[near], u[near], gap[near]
            lb, nb_, gb = lid_b[near], band_b[near], ground_b[near]
            # (the other's height where the ray meets it: its segment's, at the nearest point to the hit)
            hit = P[kk] + side * N[kk] * uu[:, None]
            e = P[bb] - P[aa]
            t = np.clip(((hit - P[aa]) * e).sum(1) / np.maximum((e * e).sum(1), 1e-12), 0.0, 1.0)
            zb = Z[aa] + (Z[bb] - Z[aa]) * t
            ia = M[kk]
            clash = _clash(deck[ia], tunnel[ia], Z[kk], head[ia], depth[ia], deck[mm], tunnel[mm], zb, head[mm],
                           depth[mm], lid[kk], lb)
            if not clash.any():
                continue
            dz = (zb - Z[kk])[clash]
            found[col].append(dict(k=kk[clash], a=aa[clash], b=bb[clash], t=t[clash], mb=mm[clash], gap=gg[clash],
                                   dz=dz, band_b=nb_[clash], ground=ground_p[kk[clash]] & gb[clash],
                                   walled=ground_p[kk[clash]] & gb[clash] & (np.abs(dz) > wall_cut)))
    out.sides = [_side(found[0]), _side(found[1])]
    return out


def _side(parts):
    names = ("k", "a", "b", "mb")
    if not parts:
        return _Side(**{n: np.zeros(0, np.int64) for n in names}, **{n: np.zeros(0) for n in ("t", "gap", "dz",
                                                                                             "band_b")},
                     ground=np.zeros(0, bool), walled=np.zeros(0, bool))
    return _Side(**{n: np.concatenate([p[n] for p in parts]) for n in parts[0]})


def _split(fit, M, lane, off):
    w = lane[M][:, None] + fit
    return [(w[off[k]:off[k + 1], 0].copy(), w[off[k]:off[k + 1], 1].copy()) for k in range(len(off) - 1)]


def _tangents(xy):
    xy = np.asarray(xy, np.float64)
    if len(xy) < 2:
        return np.tile([1.0, 0.0], (len(xy), 1))
    d = np.gradient(xy, axis=0)
    n = np.hypot(d[:, 0], d[:, 1])
    return d / np.where(n > 0, n, 1.0)[:, None]
