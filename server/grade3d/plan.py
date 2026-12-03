"""Step 11 of the 3D solve: a road on the ground pushed aside in plan where the wall between it and another has no room
(#319).

    moves(network, samples, problem, pieces, lids, where) -> [(k, 2)]   per piece (outputs.pieces_on_paths' with
                                                                        their heights): each point's move in plan (m)

The user's rules (CLAUDE.local.md): "the solver takes control of road / rail solutions to make overpass / tunnel / roads
driveable; non overpass tunnel stay at ground level but can be pushed around to solve a junction; and earth conform to
where the solver decides road to go not the other way around".

Two roads on the ground at other levels (more than grading.WALL_CUT_M apart in height) meet at a wall, whose band (the
ground flat at the lower one's level, then its climb to the higher one's: shoulders.wall_band) stands between their
travel lanes (shoulders, #169). With less room than that between the lanes, the wall stood over their lanes alike:
at Popoli the SR17 drops into its cutting 6.2-6.4 m beside the residential road 0260f768, and the trucks on the
primary struck the cutting's face. Here the two are pushed apart instead, as little as it takes:

- the shortfall at a point (the wall's band less the room between the travel edges, along the ray square to its line:
  shoulders.contacts) is shared by the two, each taking it in proportion to the other's speed squared (the solve's
  own scale, laws.REF_KMH's: the faster line moves least);
- a road moves square to its line, away from the other. Along its path its move is the largest of its needs there,
  each eased in and out over the length a lane's change of that width takes at the road's speed (earthfast
  tapers::speed_taper, the quintic smootherstep: roads' tapers), and never past where the path is held: its ends, its
  joins with other paths (the map's nodes stay where the map has them) and where it becomes a deck or a tunnel (only a
  road on the ground moves; the stretch the build makes a deck of over a tube, decks.find, a lid, is a deck);
- where one passes over the other (a clearance of the two, problem's "ge") they are no wall's;
- the moves made, the room is measured again and what is still short is added, ROUNDS times at most.

What has no answer raises solve.NotSolved naming the two roads and the shortfall: a need at a place the path is held,
a path pushed both ways at one place, a shortfall left after ROUNDS. Heights are not solved again: each sample keeps
the height the solve gave it and moves with its road; the earth follows the road (grading reads the moved line)."""
import numpy as np

import fast
import gradeshapes as _gsh
from . import outputs, shoulders

ROUNDS = 4                  # times the room is measured again after the moves
TOL_M = 0.02                # m of shortfall left that is none (the rays' sampling of the lines)
HELD_EPS_M = 1e-6           # m: a need this near a held place is at it


def taper(w, kmh):
    """m over which a road at kmh moves w m aside (earthfast tapers::speed_taper, the build's taper rule)."""
    fast.require(685, "speed_taper")
    return float(fast._ef.speed_taper(float(w), float(kmh)))


def _smootherstep(u):
    u = np.clip(u, 0.0, 1.0)
    return u * u * u * (10.0 + u * (-15.0 + 6.0 * u))


def held(network):
    """[sorted (k,) stations] per path where it does not move: its ends, its joins with other paths, and where its
    members change between a road on the ground and anything else."""
    out = [[0.0, float(p.length)] for p in network.paths]
    for a, sa, b, sb in network.joins:
        for i, si in ((a, sa), (b, sb)):
            p, s = network.path_s(i, si)
            out[p].append(s)
    for p, path in enumerate(network.paths):
        kinds = [network.members[i].kind == "ground" for i, _f in path.parts]
        for k in range(1, len(kinds)):
            if kinds[k] != kinds[k - 1]:
                out[p].append(float(path.start[k]))
    return [np.unique(np.asarray(v, np.float64)) for v in out]


def _stacked(problem, samples):
    """{(path a, its sample, path b)}: the samples a clearance holds over or under the other path (problem's "ge")."""
    out = set()
    for pa, ia, pb, ib, kind, *_r in problem.couplings:
        if kind == "ge":
            out.add((pa, ia % (samples.of(pa).stop - samples.of(pa).start), pb))
            out.add((pb, ib % (samples.of(pb).stop - samples.of(pb).start), pa))
    return out


def _needs(network, samples, c, stacked, lids_p):
    """(left (P,), right (P,), other (P,)): m each point of contacts c is to move to its own left and right, and the
    member the larger of them is from (-1: none)."""
    mem = network.members
    w = np.array([float(_gsh.speed(m)) ** 2 for m in mem], np.float64)
    need = np.zeros((len(c.P), 2))
    other = np.full((len(c.P), 2), -1, np.int64)
    for col, h in enumerate(c.sides):
        short = c.wall - h.gap
        m = h.walled & (short > TOL_M)
        if stacked and m.any():
            for n in np.flatnonzero(m):
                k = int(h.k[n])
                pa, pb = int(c.PA[k]), int(c.PA[h.a[n]])
                ss = samples.s[samples.of(pa)]
                ia = int(np.clip(np.searchsorted(ss, c.S[k]), 0, len(ss) - 1))
                if (pa, ia, pb) in stacked or (pa, max(ia - 1, 0), pb) in stacked:
                    m[n] = False
        if not m.any():
            continue
        k, mb = h.k[m], h.mb[m]
        wa, wb = w[c.M[k]], w[mb]
        share = np.where(wa + wb > 0.0, wb / np.where(wa + wb > 0.0, wa + wb, 1.0), 0.5) * short[m]
        # (the other on this side: the point moves to the other side)
        to = 1 - col
        best = need[:, to].copy()
        np.maximum.at(need[:, to], k, share)
        took = need[k, to] > best[k]
        other[k[took], to] = mb[took]
    need[lids_p] = 0.0                  # (a lid is a deck the build makes: it does not move)
    return need[:, 0], need[:, 1], other


class _Short(Exception):
    pass


def _profile(st, at, v, kmh, holds):
    """The move (m, + to the path's left) at stations st of a path with needs v (+ left) at stations at, each eased
    over taper(|v|, kmh) on either side, no farther than the held stations round it. Raises _Short((need index, why))
    where it has no answer."""
    left, right = np.zeros(len(st)), np.zeros(len(st))
    for n in range(len(at)):
        s, a = float(at[n]), abs(float(v[n]))
        lo = holds[holds <= s + HELD_EPS_M]
        hi = holds[holds >= s - HELD_EPS_M]
        lo = float(lo[-1]) if len(lo) else -np.inf
        hi = float(hi[0]) if len(hi) else np.inf
        if s - lo <= HELD_EPS_M or hi - s <= HELD_EPS_M:
            raise _Short((n, "at a place its road is held (a join, an end, a deck or a tunnel)"))
        L = taper(a, kmh[n])
        d = st - s
        span = np.where(d < 0.0, min(L, s - lo), min(L, hi - s))
        g = 1.0 - _smootherstep(np.abs(d) / span)
        g[(st <= lo) | (st >= hi)] = 0.0
        if v[n] > 0:
            np.maximum(left, a * g, out=left)
        else:
            np.maximum(right, a * g, out=right)
    out = left - right
    return out


def moves(network, samples, problem, pieces, lids=None, where=None):
    """[(k, 2) move (m, frame)] per piece of pieces [(member, xy (k, 2), z (k,), path, s (k,))] (the module's rule;
    lids as shoulders.edges'). Raises solve.NotSolved where it has no answer."""
    from .solve import NotSolved
    if not pieces:
        return []
    out = [np.zeros((len(xy), 2)) for _i, xy, _z, _p, _s in pieces]
    holds = held(network)
    stacked = _stacked(problem, samples)
    lids_p = (np.concatenate([np.asarray(v, bool) for v in lids]) if lids is not None
              else np.zeros(sum(len(pc[1]) for pc in pieces), bool))
    of_path = {}
    for n, pc in enumerate(pieces):
        of_path.setdefault(pc[3], []).append(n)
    total = normal = None
    for rnd in range(ROUNDS + 1):
        moved = [(i, xy + mv, z, p, s) for (i, xy, z, p, s), mv in zip(pieces, out)]
        c = shoulders.contacts(network, moved, lids)
        left, right, other = _needs(network, samples, c, stacked, lids_p)
        if not (left > TOL_M).any() and not (right > TOL_M).any():
            return out
        if rnd == ROUNDS:
            k = int(np.argmax(np.maximum(left, right)))
            raise NotSolved("%s: %s still %.2f m short of the wall's room beside %s after %d rounds of moves (#319)" % (
                where or "a 3D block", problem.names[int(c.PA[k])], float(max(left[k], right[k])),
                _name_of(network, other[k].max()), ROUNDS))
        if total is None:
            normal = c.N                # (each point moves square to its line as the map has it)
            total, whom = np.zeros((len(c.P), 2)), np.full((len(c.P), 2), -1, np.int64)
        total[:, 0] += left
        total[:, 1] += right
        whom = np.where(np.stack([left, right], 1) > TOL_M, other, whom)
        for p in np.unique(c.PA[(total > TOL_M).any(1)]).tolist():
            # (a point's needs in its path's own left: a piece runs along its path or against it)
            k_of = of_path[p]
            on = np.concatenate([np.arange(c.off[n], c.off[n + 1]) for n in k_of])
            sign = np.zeros(len(c.P))
            for n in k_of:
                s = np.asarray(pieces[n][4], np.float64)
                sign[c.off[n]:c.off[n + 1]] = 1.0 if len(s) < 2 or s[-1] >= s[0] else -1.0
            sg = sign[on]
            v_left = np.where(sg > 0, total[on, 0], total[on, 1])       # (to the path's left)
            v_right = np.where(sg > 0, total[on, 1], total[on, 0])
            ask = (v_left > TOL_M) | (v_right > TOL_M)
            if not ask.any():
                continue
            if ((v_left > TOL_M) & (v_right > TOL_M)).any():
                k = int(on[np.flatnonzero((v_left > TOL_M) & (v_right > TOL_M))[0]])
                raise NotSolved("%s: %s pushed both ways at once, %.2f m beside %s and %.2f m beside %s (#319)" % (
                    where or "a 3D block", problem.names[p], float(total[k, 0]), _name_of(network, whom[k, 0]),
                    float(total[k, 1]), _name_of(network, whom[k, 1])))
            at = c.S[on][ask]
            v = np.where(v_left[ask] > TOL_M, v_left[ask], -v_right[ask])
            kmh = np.array([float(_gsh.speed(network.members[c.M[k]])) for k in on[ask]])
            st = c.S[on]
            hp = holds[p] if not lids_p[on].any() else np.union1d(holds[p], c.S[on][lids_p[on]])
            try:
                d = _profile(st, at, v, kmh, hp)
            except _Short as e:
                n, why = e.args[0]
                k = int(on[ask][n])
                raise NotSolved("%s: %s is to move %.2f m aside from %s %s (#319)" % (
                    where or "a 3D block", problem.names[p], abs(float(v[n])),
                    _name_of(network, whom[k].max()), why)) from None
            # (each need met whole: a path pushed both ways along its tapers has no answer)
            got = d[np.flatnonzero(ask)]
            bad = np.flatnonzero(np.sign(v) * got < np.abs(v) - TOL_M)
            if len(bad):
                n = int(bad[0])
                k = int(on[ask][n])
                raise NotSolved("%s: %s is to move %.2f m aside from %s, but its moves the other way leave %.2f m "
                                "(#319)" % (where or "a 3D block", problem.names[p], abs(float(v[n])),
                                            _name_of(network, whom[k].max()), float(np.sign(v[n]) * got[n])))
            for n in k_of:
                a, b = c.off[n], c.off[n + 1]
                pos = np.searchsorted(on, np.arange(a, b))
                dd = d[pos] * sign[a:b]
                out[n] = normal[a:b] * dd[:, None]
    return out


def _name_of(network, i):
    """A member's road as a contradiction names it: its key's way, kind and class."""
    if i is None or int(i) < 0:
        return "another road"
    m = network.members[int(i)]
    return "%s %s %s" % (outputs.fid_of(m), m.kind, m.cls)
