"""grade3d.outputs: the solve's heights as the build reads them (_Planner._shape_region's form), read back through the
grader's own _shape_at: every member's whole line has its height, decks as decks, tunnels as cuts, tracks as tracks."""
import numpy as np

import geodesy
import grading
import linenet
import railways
from gradeshapes import Member, TRAIN_HALF_M
from grade3d import ground, laws, layers, network, outputs, problem, samples, solve


def _line(x0, y0, x1, y1, n=11):
    return np.stack([np.linspace(x0, x1, n), np.linspace(y0, y1, n)], axis=1)


def _m(key, line, kind="ground", level=0.0, cls="secondary"):
    return Member(key, np.asarray(line, np.float64), kind, "rail" if kind.startswith("rail") else cls, None, level,
                  4.0, None, None, lane=TRAIN_HALF_M if kind.startswith("rail") else 4.0)


def _rail(way, line, kind="rail"):
    line = np.asarray(line, np.float64)
    return Member(("rail", kind, way) + tuple(np.round(line[[0, -1]].ravel())), line, kind, "rail", None,
                  1.0 if kind == "rail_deck" else 0.0, 2.0, None, None, lane=TRAIN_HALF_M)


class _Planner:
    """What _shape_at reads of a planner: its frame and the region's profiles."""

    def __init__(self, prof):
        self.frame = geodesy.EnuFrame(45.0, 7.0)
        self._prof = prof

    def _shape_region(self, _home):
        return self._prof


def setup_function(_f):
    linenet.reset()


def _solved(ms, elev=lambda xy: 10.0 + xy[:, 0] * 0.01):
    net = network.build(ms)
    lay = layers.order(net)
    sm = samples.sample(net, lay)
    g = ground.smooth(sm, ground.read(elev, sm))
    lw = laws.lay(net, sm, g)
    sol = solve.solve(problem.pose(net, sm, lw))
    return net, sm, sol.z, outputs.profiles(net, sm, sol.z)


def _at(prof, line, fid, modes):
    return grading._Planner._shape_at(_Planner(prof), line, line, fid, modes)


def test_every_members_whole_line_reads_its_height_in_its_mode():
    ms = [_m(("r1", "ground", "0"), _line(-400, 0, -100, 0)), _m(("r1", "deck", 1), _line(-100, 0, 100, 0), "deck", 1.0),
          _m(("r1", "ground", "1"), _line(100, 0, 400, 0)), _m(("r2", "ground", "0"), _line(0, -300, 0, 300)),
          _m(("r3", "tunnel", 0), _line(-200, 150, 200, 150, 21), "tunnel", -1.0),
          _rail("w9", _line(-300, -200, 300, -200, 31))]
    net, sm, z, prof = _solved(ms)
    assert set(prof) == {"r1", "r2", "r3", "rail:w9"}
    assert sorted(mode for _xy, _z, mode in prof["r1"]) == ["deck", "set", "set"]
    assert [mode for _xy, _z, mode in prof["r3"]] == ["cut"] and [m for _x, _z, m in prof["rail:w9"]] == ["track"]
    for m in ms:
        fid = outputs.fid_of(m)
        mode = outputs.MODE[m.kind]
        zz, modes = _at(prof, m.line, fid, (mode,))
        assert np.isfinite(zz).all(), (m.key, zz)
        assert set(modes) == {mode}
    # (the deck's height read back is the solve's, and it clears the road under it)
    deck_z, _ = _at(prof, np.array([[0.0, 0.0]]), "r1", ("deck",))
    road_z, _ = _at(prof, np.array([[0.0, 0.0]]), "r2", ("set",))
    assert deck_z[0] - road_z[0] > 4.0


def test_a_piece_runs_its_members_way_and_meets_the_next_at_one_height():
    ms = [_m(("a", "ground", "0"), _line(0, 0, 101, 0)), _m(("a", "deck", 1), _line(161, 0, 101, 0), "deck", 1.0),
          _m(("a", "ground", "1"), _line(161, 0, 301, 0))]
    net, _sm, _z, prof = _solved(ms)
    by = {mode: (xy, zz) for xy, zz, mode in prof["a"] if mode == "deck"}
    xy, _zz = by["deck"]
    assert np.allclose(xy[0], [161, 0]) and np.allclose(xy[-1], [101, 0])    # (the deck's own direction)
    ends = {}
    for xy, zz, _mode in prof["a"]:
        for p, h in ((xy[0], zz[0]), (xy[-1], zz[-1])):
            ends.setdefault(tuple(np.round(p, 6)), []).append(h)
    for hs in ends.values():
        assert np.ptp(hs) < 1e-9


def test_the_hooks_mode_for_each_kind():
    assert outputs.MODE == {"deck": "deck", "tunnel": "cut", "ground": "set", "rail": "track", "rail_deck": "track"}
    assert outputs.fid_of(_rail("w1", _line(0, 0, 10, 0))) == "rail:w1"
    assert outputs.fid_of(_m(("x~lanes1-2", "ground", "0"), _line(0, 0, 10, 0))) == "x~lanes1-2"
    assert railways.TRACK_Z_HOOK is None or callable(railways.TRACK_Z_HOOK)


G_X = 297.0         # (the road on the ground over _ceil_case's tube: 3 m from its east portal)


def _ceil_case():
    # (a tunnel under a deck and a track, each crossing it far from its ends, and a road on the ground crossing it by
    # its east portal, with no room for the opening between them: the solve makes that road a deck over the tube, decks.
    # Far from the portals it would keep its soil, the tube going down, and be the tube's lid, #526)
    ms = [_m(("t", "ground", "0"), _line(-500, 0, -300, 0)), _m(("t", "tunnel", 0), _line(-300, 0, 300, 0, 61), "tunnel", -1.0),
          _m(("t", "ground", "1"), _line(300, 0, 500, 0)),
          _m(("d", "ground", "0"), _line(-150, -300, -150, -100)), _m(("d", "deck", 1), _line(-150, -100, -150, 100), "deck", 1.0),
          _m(("d", "ground", "1"), _line(-150, 100, -150, 300)),
          _rail("w1", _line(0, -300, 0, 300, 31)), _m(("g", "ground", "0"), _line(G_X, -300, G_X, 300))]
    net, sm, z, _prof = _solved(ms)
    pr = problem.pose(net, sm, laws.lay(net, sm, ground.smooth(sm, ground.read(lambda xy: 10.0 + xy[:, 0] * 0.01, sm))))
    return ms, net, sm, z, pr


def test_a_tunnels_ceiling_is_the_underside_of_what_the_solve_holds_over_it():
    import gradeshapes as gsh
    _ms, net, sm, z, pr = _ceil_case()
    got = outputs.ceilings(net, sm, pr, z)
    assert set(got) == {"t"}, "only the tunnel has a ceiling"
    by = {mode: (xy, cz) for xy, cz, mode in got["t"]}
    assert set(by) == {"ceil", "carry"}
    xy, cz = by["ceil"]
    assert len(xy) == len(cz)
    # (what it carries: the track on the ground alone, at its underside; under the deck none, the deck its roof)
    cxy, carry = by["carry"]
    on = np.isfinite(carry)
    assert on.any() and (np.abs(cxy[on, 0]) < 20.0).all(), "under the track only"
    at = int(np.argmin(np.abs(cxy[:, 0])))
    assert abs(carry[at] - cz[int(np.argmin(np.abs(xy[:, 0])))]) < 1e-9
    tunnel_z, _ = _at(outputs.profiles(net, sm, z), xy, "t", ("cut",))
    prof = outputs.profiles(net, sm, z)
    for x, fid, mode, depth in ((-150.0, "d", "deck", gsh.deck_depth(200.0)), (0.0, "rail:w1", "track", gsh.RAIL_DECK_DEPTH_M)):
        at = int(np.argmin(np.abs(xy[:, 0] - x)))
        assert np.isfinite(cz[at]), x
        # (the upper's road less its own structure, and the room under it at least the headroom the solve held)
        assert cz[at] - tunnel_z[at] >= gsh.HEADROOM_M + gsh.HEADROOM_MARGIN_M - 1e-6, (x, cz[at], tunnel_z[at])
        zu, _ = _at(prof, np.array([[x, 0.0]]), fid, (mode,))
        assert abs(cz[at] - (zu[0] - depth)) < 0.3, (x, cz[at], zu[0], depth)
    # (nothing over it away from the three: no ceiling, never one filled in between)
    far = (np.abs(xy[:, 0] + 75.0) < 20.0) | (np.abs(xy[:, 0] - 75.0) < 20.0)
    assert far.any() and not np.isfinite(cz[far]).any()
    # (the road on the ground over it: a ceiling, COVER_M under its road, only where the solve makes it a deck over the
    # tube (decks.spans: here by the portal, no room for the opening))
    from grade3d import decks
    on = any(f == "g" for (_p, f) in decks.spans(net, sm, pr, z))
    at = int(np.argmin(np.abs(xy[:, 0] - G_X)))
    assert on and np.isfinite(cz[at])
    zg, _ = _at(prof, np.array([[G_X, 0.0]]), "g", ("set",))
    assert abs(cz[at] - (zg[0] - gsh.COVER_M)) < 0.3


def test_a_road_on_the_ground_over_a_tube_with_its_soil_is_its_lid_not_its_roof():
    # (the ground road held well over the tube: no deck, no ceiling: the tube is fitted under it as under the ground. A
    # short tube under a high hill: its grade from its ends keeps it 10 m under the road whichever least-cost answer the
    # solve takes (#373's rule draws a long tube up to the road's clearance over it, a lid then))
    ms = [_m(("t", "ground", "0"), _line(-500, 0, -100, 0)), _m(("t", "tunnel", 0), _line(-100, 0, 100, 0, 21), "tunnel", -1.0),
          _m(("t", "ground", "1"), _line(100, 0, 500, 0)), _m(("g", "ground", "0"), _line(0, -300, 0, 300))]
    hill = lambda xy: 10.0 + 30.0 * np.exp(-(xy[:, 0] ** 2 + xy[:, 1] ** 2) / 120.0 ** 2)     # noqa: E731
    net, sm, z, _prof = _solved(ms, hill)
    pr = problem.pose(net, sm, laws.lay(net, sm, ground.smooth(sm, ground.read(hill, sm))))
    from grade3d import decks
    assert not decks.spans(net, sm, pr, z)
    assert outputs.ceilings(net, sm, pr, z) == {}


def test_under_a_deck_or_track_the_tube_goes_on_its_section_of_its_own():
    import roads
    s = np.arange(0.0, 401.0, 2.0)
    floor = np.full(len(s), 100.0)
    kinds = np.full(len(s), 2)
    ceil = np.full(len(s), np.nan)
    low = (s >= 140) & (s <= 152)           # (a deck 4.5 m over the floor: no room for a 5 m box and its soil)
    high = (s >= 300) & (s <= 312)          # (a track whose bed leaves 6 m)
    ceil[low], ceil[high] = 104.5, 106.0
    got, starts = roads.under_ceiling(s, kinds, floor, ceil)
    assert (got > 0).all(), "never opened under them: no cutting in the hill beside the deck"
    assert (got[low] == 1).all() and (got[high] == 1).all(), "the piece under each a section of its own"
    assert (got[(s < 120) | (s > 330)] == 2).all() and (got[(s > 170) & (s < 280)] == 2).all()
    roomy = np.full(len(s), np.nan)
    roomy[low] = 100.0 + 7.0                # (a deck 7 m over the floor: a full tube fits under it, nothing split)
    got, starts = roads.under_ceiling(s, kinds, floor, roomy)
    assert (got == 2).all() and not starts.any()
    # (a low box 60 m long under one deck: the piece under it a section of its own, the rest of the box keeps its own
    # height, never sized whole to the room under the deck)
    box = np.where((s >= 100) & (s <= 160), 1, 0)
    under = np.full(len(s), np.nan)
    under[(s >= 128) & (s <= 132)] = 104.2
    got, starts = roads.under_ceiling(s, box, floor, under)
    assert (got == box).all(), "kinds as they were: the box goes on"
    cut = np.flatnonzero(starts)
    assert len(cut) == 2 and s[cut[0]] < 128 and s[cut[1]] > 132, "the piece under the deck begins and ends a section"
    assert s[cut[1]] - s[cut[0]] >= roads.SECTION_MIN_M - 1e-9


def test_a_track_over_what_passes_under_it_is_a_rail_decks_depth():
    import gradeshapes as gsh
    _ms, net, _sm, _z, _pr = _ceil_case()
    kinds = {net.members[i].kind: gsh.structure_depth(net.net, i) for i in range(len(net.members))}
    assert kinds["rail"] == gsh.RAIL_DECK_DEPTH_M and kinds["ground"] == gsh.COVER_M
