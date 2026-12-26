"""grading.lane_surface (#154): under a road's carriageway the ground is that road's solved surface, whatever the
grading round it did there."""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import grading  # noqa: E402


def _plan(y, z0, z1, road_half=3.5, rank=5, bank=None, **flags):
    x = np.linspace(0.0, 100.0, 21)
    p = grading.Plan(np.c_[x, np.full_like(x, y)], np.linspace(z0, z1, len(x)), road_half + 1.5, road_half=road_half)
    p.rank = rank
    if bank is not None:
        p.bank = np.full(len(x), bank)
    for k, v in flags.items():
        setattr(p, k, v)
    return p


def _at(plans, pts, lift=0.0, decks=None):
    """(surface, share) at the points. decks: [(line (k, 3), slab half width)] over them."""
    pts = np.asarray(pts, np.float64)
    got = grading.lane_surface(pts[:, 0], pts[:, 1], grading.PlanPack(plans), lift,
                               None if decks is None else grading.DeckPack(decks))
    return (np.full(len(pts), np.nan), np.zeros(len(pts))) if got is None else got


def _deck(x0, x1, z0, z1, y=0.0, half=4.35):
    x = np.linspace(x0, x1, 24)
    return np.c_[x, np.full_like(x, y), np.linspace(z0, z1, len(x))], half


def test_the_carriageway_is_the_solved_line_its_shoulder_fades_and_its_core_ends_round():
    z, share = _at([_plan(0.0, 10.0, 20.0)], [(50, 0), (50, 3.4), (50, -3.4), (50, 4.25), (50, 5.1), (-3, 0), (-5.1, 0),
                                              (103, 0)], lift=0.04)
    assert np.allclose(z[:3], 15.04) and np.allclose(share[:3], 1.0)
    assert np.isclose(z[3], 15.04) and np.isclose(share[3], 0.5)        # (half way over its 1.5 m shoulder)
    assert share[4] == 0.0
    assert np.isclose(z[5], 10.04) and share[5] == 1.0                   # (past its end, round as the grading's core)
    assert share[6] == 0.0 and np.isclose(z[7], 20.04)


def test_a_banked_road_tilts_across_its_carriageway_toward_its_left():
    z, _share = _at([_plan(0.0, 10.0, 10.0, bank=0.05)], [(50, 2.0), (50, -2.0)])
    assert np.allclose(z, [10.1, 9.9])


def test_overlapping_carriageways_at_one_level_go_from_one_surface_to_the_other_with_no_step():
    # (two roads 4 m apart, 3.5 m half carriageways: the solve left them 1 m apart where their lanes overlap, #155)
    plans = [_plan(0.0, 10.0, 10.0), _plan(4.0, 11.0, 11.0)]
    y = np.linspace(-3.0, 7.0, 101)
    z, share = _at(plans, np.c_[np.full_like(y, 50.0), y])
    assert np.allclose(share, 1.0)
    assert np.isclose(z[np.argmin(abs(y - 2.0))], 10.5)
    # (no ledge anywhere across: each road its own up to the other's carriageway (#317), the 1 m between them leans
    # across the 3 m their carriageways share (y 0.5 to 3.5), nowhere twice as steep as that mean)
    assert np.allclose(z[y <= 0.5 - 1e-9], 10.0) and np.allclose(z[y >= 3.5 + 1e-9], 11.0)
    assert np.abs(np.diff(z)).max() < 2.0 * (1.0 / 3.0) * 0.1
    # (each road's own line keeps its solved height, #230: by its depth in its core alone a road's line lay between
    # its height and its neighbour's, 0.17 m off here; a slip road forking from a trench at Bologna 0.23 m off)
    assert np.isclose(z[np.argmin(abs(y - 0.0))], 10.0, atol=0.01)
    assert np.isclose(z[np.argmin(abs(y - 4.0))], 11.0, atol=0.01)
    between = (y > 0.5 + 1e-9) & (y < 3.5 - 1e-9)   # (and across the overlap it leans from the one to the other)
    assert (np.diff(z[between]) > 0).all()


def test_a_trench_s_end_at_a_covered_section_is_an_end_the_road_crossing_the_cover_its_own():
    # (a trunk's open trench floor goes on into a covered tube section, a plan no lane surface reads (rank -1); a road
    # crosses the cover 5.8 m higher, its carriageway's edge reaching to 9 m past the trench's end. Carried on past its
    # end into the covered section, the floor held the edge of that road's carriageway at its own height: a 5.3 m step
    # on the solved line of Porte Maillot's bb5e4cb6, #546)
    trench = grading.Plan(np.c_[np.linspace(0.0, 60.0, 13), np.zeros(13)], np.full(13, 32.0), 11.6, road_half=8.6)
    trench.rank = 6
    trench.cut = np.tile([10.0, np.nan, np.nan, 10.0, np.nan, np.nan], (12, 1))     # (its cutting's walls, 10 m off)
    cover =grading.Plan(np.array([[-4.0, 0.0], [0.0, 0.0]]), np.full(2, 31.9), 11.6, road_half=8.6)
    cover.rank = -1
    over = grading.Plan(np.c_[np.full(21, -18.0), np.linspace(-50.0, 50.0, 21)], np.full(21, 37.8), 13.9,
                        road_half=10.9)
    over.rank = 5
    x = np.linspace(-14.0, -9.0, 21)
    z, share = _at([trench, cover, over], np.c_[x, np.zeros_like(x)])
    assert np.allclose(share, 1.0)
    assert np.allclose(z, 37.8, atol=0.01), z


def test_a_road_s_carriageway_is_its_own_whatever_a_neighbour_s_core_reaches_over_it():
    # (#317, Porte Maillot: the Peripherique's ground carriageway, 6.55 m half, and a trunk 1.66 m higher, 13.1 m off,
    # its 11.6 m core reaching 6 m over the other's: by depth in the cores the first's right wheel track, 5.8 m off its
    # line, took the trunk's height, 1.1 m over its own centre line)
    x = np.linspace(0.0, 100.0, 21)
    trunk = grading.Plan(np.c_[x, np.full_like(x, 13.1)], np.full_like(x, 33.91), 11.6, road_half=5.0)
    trunk.rank = 5
    plans = [_plan(0.0, 32.25, 32.25, road_half=6.55), trunk]
    y =np.linspace(-6.5, 13.1, 197)
    z, share = _at(plans, np.c_[np.full_like(y, 50.0), y])
    own = np.abs(y) <= 6.55                         # (on its carriageway: its own solved line, across it)
    assert np.allclose(z[own], 32.25, atol=1e-9) and np.allclose(share[own], 1.0)
    other = np.abs(y - 13.1) <= 5.0
    assert np.allclose(z[other], 33.91, atol=1e-9)
    between = ~own & ~other                         # (between them the ground goes from one edge to the other)
    assert (np.diff(z[between]) >= -1e-12).all()
    # (from each carriageway's own surface at its edge: no step there; how the 1.66 m is taken across the 1.55 m
    # between them, a slope or a wall, is the grading's)
    edge, _s = _at(plans, [(50.0, 6.55 + 1e-3), (50.0, 13.1 - 5.0 - 1e-3)])
    assert abs(edge[0] - 32.25) < 0.01 and abs(edge[1] - 33.91) < 0.01


def test_a_road_s_carriageway_is_its_own_whatever_another_level_s_cutting_line_reaches_over_it():
    # (#775, DC's Capitol Crossing: a tertiary 6.7 m over a motorway beside it, 8 m between their lines, its cutting's
    # line 14 m off on the motorway's side. Held by that line, 4.5 m of the motorway's lanes took the tertiary's level
    # and the motorway gave way there as a road at another level: a 6.7 m ramp across its lanes)
    motorway = _plan(0.0, 5.4, 5.4, road_half=7.0)
    tertiary = grading.Plan(np.c_[np.linspace(0.0, 100.0, 21), np.full(21, 8.0)], np.full(21, 12.17), 6.15,
                            road_half=2.0)
    tertiary.rank = 5
    tertiary.cut = np.tile([np.nan, np.nan, np.nan, 14.15, np.nan, np.nan], (20, 1))    # (its right: the motorway's side)
    y = np.linspace(-6.9, 5.9, 65)
    z, share = _at([motorway, tertiary], np.c_[np.full_like(y, 50.0), y])
    assert np.allclose(z, 5.4, atol=1e-9) and np.allclose(share, 1.0)
    z, _share = _at([motorway, tertiary], [(50.0, 8.0), (50.0, 9.9)])     # (and the tertiary keeps its own lanes)
    assert np.allclose(z, 12.17, atol=1e-9)


def test_round_past_its_end_under_the_deck_it_goes_on_into_a_road_has_no_carriageway():
    # (#321, the A61: a motorway's plan stops at its deck's abutment and the deck goes on over a road 6 m lower. Its
    # round end counted as its carriageway, the lower road's core gave way to it there: the ground stood at the
    # motorway's level 2 m further under the deck, 4 cm over it, and the measure read 0.53 g over the deck's 5 m chord)
    x = np.linspace(-50.0, 50.0, 21)
    under = grading.Plan(np.c_[np.full_like(x, 105.0), x], np.full_like(x, 4.0), 8.0, road_half=2.0)
    under.rank = 5
    plans = [_plan(0.0, 10.0, 10.0), under]                     # (the motorway's ends at (100, 0))
    z, _share = _at(plans, [(99.0, 0.0), (102.0, 0.0)], decks=[_deck(100.0, 123.0, 10.0, 10.0)])
    assert np.isclose(z[0], 10.0)                               # (beside its line: its carriageway, its own)
    assert np.isclose(z[1], 4.0)                                # (under its deck: the deepest core's, the road under)


def test_where_two_levels_overlap_the_point_is_the_road_s_it_lies_deepest_in():
    # (A20: a small road 9.4 m under the motorway where the map's bridge ends short of it: the motorway keeps its own)
    z, _share = _at([_plan(0.0, 34.0, 34.0, road_half=7.0), _plan(1.0, 24.6, 24.6, road_half=1.75)], [(50, 0), (50, 1)])
    assert np.allclose(z, 34.0)
    # (two roads 6 m apart at two levels, their 5 m cores overlapping by 4 m: split at its middle, 3 m from each)
    plans = [_plan(0.0, 34.0, 34.0), _plan(6.0, 24.0, 24.0)]
    z, share = _at(plans, [(50, 2.9), (50, 3.1)])
    assert np.allclose(z, [34.0, 24.0]) and np.allclose(share, 1.0)


def test_what_is_no_road_holds_no_surface():
    _z, share = _at([_plan(20.0, 5.0, 5.0, rank=grading.GRADE_RANK_NONE)], [(50, 20)])
    assert np.allclose(share, 0.0)


def test_a_trench_s_floor_holds_its_surface_where_a_ramp_forks_from_it():
    # (#229, Paris's Voie AX at the Porte Maillot: its trench's floor (a covered tunnel's section in the open, Plan.
    # tunnel_section) level into its portal, a ramp forking from it and dropping beside it, their carriageways
    # overlapping 3 m apart: the trench was left out and its floor was the ramp's ground, 10 cm under it at the portal)
    trench = _plan(0.0, 10.0, 10.0, road_half=7.0, tunnel_section=True)
    ramp = _plan(3.0, 10.0, 9.0, road_half=7.0, open_tunnel=True)
    z, share = _at([trench, ramp], [(100, -6.0), (100, 0.0), (100, 1.5), (100, 3.0)])
    assert np.allclose(share, 1.0)
    assert np.isclose(z[0], 10.0)                   # (in the trench's carriageway alone: its floor)
    assert np.isclose(z[1], 10.0, atol=0.01)        # (on its own line: its floor)
    assert 9.0 < z[2] < 10.0                        # (between the two lines: from one to the other)
    assert np.isclose(z[3], 9.0, atol=0.01)         # (on the ramp's line: the ramp's)


def test_a_tunnel_s_floor_gives_way_to_a_street_on_its_cover_however_deep_in_its_core():
    # (#229: held as any road, the trench's floor 6 m under a street beside it on its cover, their cores overlapping,
    # took the street's lanes where they lay deeper in the trench's wide core: a 7 to 14 m step at the Porte Maillot)
    trench = _plan(0.0, 4.0, 4.0, road_half=9.0, tunnel_section=True)
    street = _plan(7.0, 10.0, 10.0, road_half=3.0)
    z, share = _at([trench, street], [(50, 5.0), (50, 7.0), (50, -5.0)])
    assert np.allclose(z[:2], 10.0) and np.allclose(share[:2], 1.0)     # (the street's, over the trench's core)
    assert np.isclose(z[2], 4.0)                    # (the floor where no other road is)


def test_an_open_tunnel_s_floor_gives_way_to_a_road_at_another_level():
    # (Porte Maillot's f222a, Voie BF/17: a primary crossing the Peripherique's open section 2.65 m above its floor.
    # The open section (PLAN_OPEN_TUNNEL) is a trench too: at another level (LANE_UNDER_M) its floor may not take a
    # crossing road's carriageway. Its floor took the road's outer lane at 32.45, a 2.665 m pit: step_m 3.8)
    x = np.linspace(0.0, 100.0, 21)
    y = np.linspace(0.0, 100.0, 21)
    for flag in ("open_tunnel", "tunnel_section"):
        tun = grading.Plan(np.c_[x, np.zeros_like(x)], np.full(len(x), 32.45), 11.0, road_half=9.0)
        tun.rank = 116
        setattr(tun, flag, True)
        road = grading.Plan(np.c_[np.full_like(y, 50.0), y], np.full(len(y), 35.1), 9.6, road_half=7.6)
        road.rank = 112
        # (the road's carriageway over the tunnel, its outer lane 6.6 m off its line; and the tunnel's floor beside it)
        z, share = _at([tun, road], [(56.6, 10.0), (56.6, 20.0), (75.0, 2.0)])
        assert np.allclose(z[:2], 35.1) and np.allclose(share[:2], 1.0)
        assert np.isclose(z[2], 32.45) and np.isclose(share[2], 1.0)


def test_a_trench_s_floor_holds_beside_its_line_not_round_past_its_ends():
    # (#229, Casagranda: the floor's last height, round past its end, stood the ground 0.6 m over the deck its road
    # comes off; any other road's core still rounds past its ends)
    _z, share = _at([_plan(0.0, 5.0, 5.0, tunnel_section=True)], [(-3.0, 0.0), (50.0, 0.0), (103.0, 0.0)])
    assert share[0] == 0.0 and share[1] == 1.0 and share[2] == 0.0
    _z, share = _at([_plan(0.0, 5.0, 5.0)], [(-3.0, 0.0)])
    assert share[0] == 1.0
    # (Casagranda's: its last segment turning, a point past its end lay beside the line of the segment before it
    # (t 2.6, a segment after it): its nearest segment, the last, has none after it)
    bent = grading.Plan(np.array([[-9.3, -30.8], [-8.8, -27.0], [-8.3, -23.3], [-7.7, -21.8]]),
                        np.array([81.37, 81.03, 80.68, 80.54]), 8.0, road_half=8.0)
    bent.rank, bent.tunnel_section = 114, True
    _z, share = _at([bent], [(-6.0, -17.5), (-8.6, -25.0)])
    assert share[0] == 0.0 and share[1] == 1.0


def test_past_its_end_a_road_s_ground_stays_under_the_deck_it_goes_on_into():
    # (#235, Mount Fuji's Subaru Line at 35.39279 N 138.72339 E: an 8 m deck falling at 10 % from the road it comes
    # off. The road ended round under the deck's first 5 m at its own last height: a half circle of earth on the
    # deck's asphalt, 0.42 m over it 4 m in)
    road = _plan(0.0, 10.0, 10.0)                               # (ends at (100, 0), level at 10)
    deck = _deck(100.0, 123.0, 10.0, 7.7)
    pts = [(98.0, 0.0), (100.0, 3.0), (102.0, 0.0), (104.0, 2.0), (103.0, -3.0)]
    z, share = _at([road], pts)
    assert np.allclose(z, 10.0)                                 # (with no deck: its last height, round past its end)
    z2, share2 = _at([road], pts, decks=[deck])
    assert np.array_equal(share2, share)
    assert np.allclose(z2[:2], 10.0)                            # (beside its line, up to its end: its solved surface)
    assert np.allclose(z2[2:], [9.8, 9.6, 9.7])                 # (past it: the deck's top there, no higher)
    # (and no dip at the joint: the road drives on the terrain up to it, and held DECK_UNDER_M under the deck's top
    # past it, as the ground further in, a square of the lattice across the joint went down 0.14 m before the deck)
    # (with the lift: a deck's top is the surface the wheels meet, the road's plan that less the lift, #778)
    x = np.linspace(99.0, 101.0, 41)
    lifted = _deck(100.0, 123.0, 10.04, 7.74)
    zj, _share = _at([road], np.c_[x, np.zeros_like(x)], lift=0.04, decks=[lifted])
    assert np.allclose(zj, 0.04 + np.minimum(10.0, 10.0 - 0.1 * (x - 100.0)))


def test_past_its_end_a_road_s_ground_is_under_the_deck_it_goes_on_into_not_any_deck_over_the_point():
    # (Boston's Bowker Overpass: a ramp's deck climbs from its road's end, a wide deck beside it lies lower, its band
    # over the ramp's end too: by the lowest deck over the point the road's end went 0.14 m down before its own deck.
    # Prague: two decks forking from one point end 6 m apart, 0.6 m apart in height)
    road = _plan(0.0, 10.0, 10.0)
    own = _deck(100.0, 123.0, 10.0, 12.3)
    wide = _deck(60.0, 140.0, 9.0, 9.0, y=10.0, half=18.0)       # (its band reaches over the road's end, 1 m lower)
    z, _share = _at([road], [(102.0, 0.0), (104.0, 2.0)], decks=[own, wide])
    assert np.allclose(z, 10.0)
    z, _share = _at([road], [(102.0, 0.0)], decks=[wide])       # (and a deck the road does not go on into: none)
    assert np.isclose(z[0], 10.0)
    fork = (np.c_[np.linspace(100.0, 123.0, 24), np.linspace(0.0, 6.0, 24), np.linspace(10.0, 8.0, 24)], 4.35)
    z, _share = _at([road], [(102.0, 0.0)], decks=[own, fork])  # (two decks from its end: under the lower of the two)
    assert 9.8 < z[0] < 9.9


def test_a_road_s_end_line_is_its_own_whichever_side_of_it_a_point_s_round_off_falls():
    # (a side road meeting a deck's end square to it (#967's site in Italy): along its end line the deck's line runs
    # back from the node, falling at 10 %. A wheel track's first point lies on that line, and by the round-off of its
    # coordinates it was the road's or past its end, 0.25 m lower)
    road = _plan(0.0, 10.0, 10.0)
    deck = (np.c_[np.full(31, 100.0), np.linspace(-30.0, 0.0, 31), np.linspace(7.0, 10.0, 31)], 4.35)
    z, _share = _at([road], [(100.0 - 1e-7, -2.5), (100.0, -2.5), (100.0 + 1e-7, -2.5), (100.5, -2.5)], decks=[deck])
    assert np.allclose(z[:3], 10.0)
    assert np.isclose(z[3], 9.75)


def test_a_banked_road_s_end_goes_on_under_its_deck_tilted_as_the_road():
    # (the deck's top is its line's: the road's line goes on no higher than that, and tilts as the road did, as the
    # deck it joins does; capped as a whole, the low side stayed at the road's last height over the falling deck)
    z, _share = _at([_plan(0.0, 10.0, 10.0, bank=0.05)], [(102.0, 2.0), (102.0, -2.0)], decks=[_deck(100.0, 123.0, 10.0, 7.7)])
    assert np.allclose(z, [9.8 + 0.1, 9.8 - 0.1])


def test_a_road_s_end_stays_beside_the_deck_and_under_a_deck_that_climbs_from_it():
    wide = _plan(0.0, 10.0, 10.0, road_half=8.0)
    band = 4.35 + grading.DECK_UNDER_PAST_M
    z, _share = _at([wide], [(102.0, band + 0.2), (102.0, band - 0.2)], decks=[_deck(100.0, 123.0, 10.0, 7.7)])
    assert np.isclose(z[0], 10.0)                               # (beside the deck: the abutment's ground)
    assert np.isclose(z[1], 9.8)                                # (under its slab and the lattice's square past it)
    z, _share = _at([_plan(0.0, 10.0, 10.0)], [(102.0, 0.0), (104.0, 2.0)], decks=[_deck(100.0, 123.0, 10.0, 12.3)])
    assert np.allclose(z, 10.0)                                 # (a deck climbing away: the ground is under it already)


def test_beside_its_line_a_road_keeps_its_solved_surface_whatever_deck_is_over_the_point():
    # (the solve laid both: a road on the ground beside its own line is its decision, #154; only round past its end,
    # where it has no solved line, is its last height ground as any other)
    z, share = _at([_plan(0.0, 10.0, 10.0)], [(60.0, 1.0), (70.0, -2.0)], decks=[_deck(50.0, 80.0, 9.0, 9.0, y=3.0)])
    assert np.allclose(z, 10.0) and np.allclose(share, 1.0)


def _at_portals(plans, pts, tubes):
    """(surface, share) at the points with the tunnels' lines tubes [(k, 2)] (their entrances: tunnel_entrances)."""
    pts = np.asarray(pts, np.float64)
    got = grading.lane_surface(pts[:, 0], pts[:, 1], grading.PlanPack(plans), 0.0, None,
                               grading.tunnel_entrances(tubes))
    return (np.full(len(pts), np.nan), np.zeros(len(pts))) if got is None else got


def test_a_tunnel_s_entrances_are_its_ends_on_the_ground_not_its_joints():
    a = np.array([[100.0, 0.0], [150.0, 0.0], [200.0, 0.0]])
    b = np.array([[200.5, 0.0], [260.0, 0.0]])            # (goes on from a's end: a joint inside the tunnel)
    c = np.array([[150.0, 30.0], [150.0, 0.6]])            # (joins a's line inside: a branch tube)
    pts, inward = grading.tunnel_entrances([a, b, c])
    assert np.allclose(pts, [[100.0, 0.0], [260.0, 0.0], [150.0, 30.0]])
    assert np.allclose(inward, [[1.0, 0.0], [-1.0, 0.0], [0.0, -1.0]])
    # (each cell keeps its own copy of a tunnel crossing it: a copy's ends are the same entrances, not joints; taken
    # for joints, the tunnel kept in two cells had none and the road's end cut its cover again, RoadOverTunnelTest. A
    # copy cut at its cell's edge ends along the whole one's length: a joint there)
    pts, inward = grading.tunnel_entrances([a, a.copy(), a[1:].copy()])
    assert np.allclose(np.unique(np.round(pts, 6), axis=0), [[100.0, 0.0], [200.0, 0.0]])


def test_past_its_end_at_the_entrance_it_goes_on_into_a_road_holds_no_ground_over_the_tube():
    # (#368: the road's last height laid round past its end cut the tube's cover; the portal's mouth plan holds it)
    tube = np.array([[100.0, 0.0], [200.0, 0.0]])
    z, share = _at_portals([_plan(0.0, 10.0, 10.0)], [(102.0, 0.0), (98.0, 0.0), (-2.0, 0.0)], [tube])
    assert share[0] == 0.0                                  # (past the portal, over the tube)
    assert share[1] == 1.0 and share[2] == 1.0             # (its own line, and its other end on the ground)


def test_a_road_ending_by_another_tunnel_s_mouth_keeps_its_ground():
    # (a bridge's abutment ending by a trench's mouth at Porte Maillot: the tube goes off sideways or back, not ahead
    # of the road; its round end took the lanes and the ground fell 7.37 m into the trench, #368)
    beside = np.array([[100.0, 0.0], [100.0, -100.0]])      # (the tube leaves at a right angle)
    back = np.array([[100.0, 0.0], [0.0, -1.0]])            # (the tube leaves back along the road)
    for tube in (beside, back):
        _z, share = _at_portals([_plan(0.0, 10.0, 10.0)], [(102.0, 0.0)], [tube])
        assert share[0] == 1.0


def test_a_road_s_end_at_its_portal_is_its_own_whatever_the_order_of_the_roads_by_it():
    # (#321: the pick sorted each point's roads but read "beside a road" in their unsorted order, so a road's end at its
    # portal took another road's flag: Porte Maillot's trunk approaches held their floor round past their start over
    # the tube's cover, a service road crossing there with 12 m steps)
    tube = np.array([[100.0, 0.0], [200.0, 0.0]])

    def by(y, rid):
        x = np.linspace(60.0, 160.0, 21)
        p = grading.Plan(np.c_[x, np.full_like(x, y)], np.full(len(x), 14.0), 5.0, road_half=3.5)
        p.rank, p.rid = 5, rid
        return p

    pts = np.array([[101.0 + i * 0.5, y] for i in range(8) for y in (-2.0, 0.0, 2.0)])
    for y in (5.0, 7.0):
        (z0, s0), (z1, s1) = (_at_portals([_plan(0.0, 10.0, 10.0, rid=ra), by(y, rb)], pts, [tube])
                              for ra, rb in ((5, 1), (1, 5)))
        assert np.allclose(z0, z1, equal_nan=True) and np.array_equal(s0, s1), y
