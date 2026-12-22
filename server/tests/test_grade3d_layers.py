"""grade3d.layers: at each crossing which member is over (the kinds, then OSM's levels) and the clearance it needs; no
clearance at one level, between two tunnels at one level, at a merge read as a crossing, or where the map also joins
the two there."""
import numpy as np

import gradeshapes as gsh
import linenet
from gradeshapes import Member, TRAIN_HALF_M
from grade3d import layers, network


def _line(x0, y0, x1, y1, n=11):
    return np.stack([np.linspace(x0, x1, n), np.linspace(y0, y1, n)], axis=1)


def _m(key, line, kind="ground", level=0.0, cls="secondary"):
    return Member(key, np.asarray(line, np.float64), kind, "rail" if kind.startswith("rail") else cls, 50, level, 4.0,
                  None, None, lane=TRAIN_HALF_M if kind.startswith("rail") else 4.0)


def setup_function(_f):
    linenet.reset()


def _one(ms):
    net = network.build(ms)
    (x,) = layers.order(net)
    return net, x


def test_a_deck_over_a_road_needs_headroom_and_its_depth():
    net, x = _one([_m("deck", _line(-60, 0, 60, 0), "deck", 1.0), _m("road", _line(0, -100, 0, 100))])
    u, su, d, sd = x.over()
    assert str(net.members[u].key) == "deck" and x.why == "kinds"
    want = gsh.headroom(net.members[d]) + gsh.deck_depth(120.0)
    assert abs(x.need - want) < 1e-9 and abs(su - 60.0) < 1e-6 and abs(sd - 100.0) < 1e-6


def test_stacked_decks_by_their_levels_and_a_tunnel_under_a_road():
    _net, x = _one([_m("low", _line(-100, 0, 100, 0), "deck", 1.0), _m("high", _line(0, -100, 0, 100), "deck", 2.0)])
    assert x.why == "levels" and str(_net.members[x.over()[0]].key) == "high"
    _net, x = _one([_m("street", _line(-100, 0, 100, 0)), _m("tube", _line(0, -100, 0, 100), "tunnel", -1.0)])
    assert x.why == "kinds" and str(_net.members[x.over()[0]].key) == "street"
    assert abs(x.need - (gsh.headroom(_net.members[x.over()[2]]) + gsh.COVER_M)) < 1e-9


def test_two_at_one_level_have_no_clearance():
    _net, x = _one([_m("a", _line(-100, 0, 100, 0)), _m("t", _line(0, -100, 0, 100), "rail")])
    assert x.upper is None and x.over() is None and x.why == "grade" and x.need == 0.0


def test_an_order_by_the_levels_alone_near_an_end_is_a_merge():
    # (a ramp's deck crossing the viaduct 5 m from its own end, one level apart: a merge read as a crossing)
    ms = [_m("viaduct", _line(-200, 0, 200, 0), "deck", 2.0),
          _m("ramp", np.array([[-3.0, 5.0], [0.0, -5.0], [0.0, -100.0]]), "deck", 1.0)]
    _net, x = _one(ms)
    assert x.upper is None and x.why == "merge"
    assert layers.summary([x]) == {"merge": 1}


def _meeting(road_end, tram_end, tram_level=1.0):
    """A road on its deck (level 1) along x landing on its ground at x = road_end, and a tram along y off its deck (of
    tram_level) onto its ground at y = -tram_end: the two cross at (0, 0), the road's deck over the tram's ground."""
    ms = [_m("rd", _line(-100, 0, road_end, 0), "deck", 1.0), _m("rg", _line(road_end, 0, 200, 0)),
          _m("td", _line(0, -200, 0, -tram_end), "rail_deck", tram_level), _m("tg", _line(0, -tram_end, 0, 200), "rail")]
    net = network.build(ms)
    return net, [x for x in layers.order(net) if {str(net.members[x.a].key), str(net.members[x.b].key)} == {"rd", "tg"}]


def test_an_order_by_the_kinds_where_both_come_off_their_structures_at_one_level_is_a_merge():
    # (a tram in a boulevard's median off the boulevard's bridge 8 m before the crossing, the crossing road's bridge of
    # the same level landing 12 m past it: they meet at grade on one structure, the B branch and Route 2 at the BU
    # Bridge's Commonwealth Ave intersection, #318)
    _net, (x,) = _meeting(12.0, 8.0)
    assert x.upper is None and x.why == "merge"


def test_an_order_by_the_kinds_holds_off_another_level_or_past_the_structures_ends():
    for road_end, tram_end, level in ((12.0, 8.0, 2.0), (40.0, 8.0, 1.0), (12.0, 30.0, 1.0)):
        net, (x,) = _meeting(road_end, tram_end, level)
        u, _su, _d, _sd = x.over()
        assert x.why == "kinds" and str(net.members[u].key) == "rd", (road_end, tram_end, level)


def _off_its_bridge(past, link_end=300.0):
    """A street along y on its bridge (level 2) over a link along x (a deck of level 1, out to x = link_end), the
    bridge landing on its ground at y = -9: the Layer of the street's ground past (m) its bridge's end against the
    link, as where the link's carriageway reaches over it."""
    street_end = 9.0
    ms = [_m("sd", _line(0, 200, 0, -street_end, 41), "deck", 2.0), _m("sg", _line(0, -street_end, 0, -200, 41)),
          _m("link", _line(-300, 0, link_end, 0, 61), "deck", 1.0, "motorway_link")]
    net = network.build(ms)
    idx = {str(m.key): i for i, m in enumerate(net.members)}
    x = layers.layer(net, idx["sg"], past, idx["link"], 300.0, np.array([0.0, -street_end - past]))
    return net, x


def test_a_ground_part_just_past_its_bridge_keeps_the_bridges_order():
    # (Dallas, Montfort Drive's bridge over the LBJ's exit to TX 289 lands 9 m past the link's line: its first metres
    # on the ground, still under the link's carriageway, are over the link as the bridge is, not under it by the kinds,
    # #155's one order per overlap across the bridge's end, #318)
    net, x = _off_its_bridge(1.0)
    u, _su, _d, _sd = x.over()
    assert str(net.members[u].key) == "sg" and x.why == "levels"


def test_a_ground_part_keeps_the_kinds_order_far_past_its_bridge_or_where_its_bridge_does_not_cross():
    # (past NEAR_END_M of the bridge's end, or where the street's bridge never crosses the link (the link ending short
    # of it), a deck is over what is on the ground)
    for past, link_end in ((layers.NEAR_END_M + 5.0, 300.0), (1.0, -40.0)):
        net, x = _off_its_bridge(past, link_end)
        u, _su, _d, _sd = x.over()
        assert str(net.members[u].key) == "link" and x.why == "kinds", (past, link_end)


def test_a_member_end_inside_a_path_is_no_end():
    # (the viaduct split into two members at the crossing: its path goes on, the order by the levels holds)
    ms = [_m("v1", _line(-200, 0, 10, 0), "deck", 2.0), _m("v2", _line(10, 0, 200, 0), "deck", 2.0),
          _m("over", _line(0, -100, 0, 100), "deck", 3.0)]
    net = network.build(ms)
    (x,) = layers.order(net)
    assert x.why == "levels" and x.upper is not None


def test_an_order_by_the_kinds_where_the_map_also_joins_them_there_is_no_clearance():
    # (a street crossing under a deck 16 m from its end, where it meets the deck's own end and ramp: both meet and pass)
    ms = [_m("deck", _line(-200, 0, 0, 0), "deck", 1.0), _m("ramp", _line(0, 0, 100, 0)),
          _m("street", np.array([[-10.0, -100.0], [-10.0, 5.0], [0.0, 0.0]]))]
    net = network.build(ms)
    lay = layers.order(net)
    assert any(y.why == "joined" and y.upper is None for y in lay)
    assert not any(y.upper is not None for y in lay)
    # (the same street going on 200 m past the deck, not joined to it: the deck over it)
    linenet.reset()
    ms[2] = _m("street", _line(-50, -100, -50, 200))
    net = network.build(ms)
    (x,) = layers.order(net)
    assert x.why == "kinds" and x.upper is not None


def test_a_path_coming_back_to_its_own_node_is_joined_there():
    # (Perth's Tonkin Highway: one path out over its deck carriageway, round a loop and back on its ground carriageway to
    # the node it left from, the two crossing 7 m before it: joined there, no clearance)
    deck = _m("deck", np.array([[-400.0, -40.0], [-10.0, -1.0], [-4.0, 1.0], [0.0, 0.0]]), "deck", 1.0, cls="motorway")
    out = _m("out", np.array([[0.0, 0.0], [300.0, 30.0]]), cls="motorway")       # (straight on from the deck)
    loop = _m("loop", np.array([[300.0, 30.0], [300.0, -400.0], [-500.0, -400.0], [-500.0, 0.0]]), cls="motorway")
    ground = _m("ground", _line(-500, 0, 0, 0, 51), cls="motorway")
    net = network.build([deck, out, loop, ground])
    assert len(net.paths) == 1
    (x,) = [y for y in layers.order(net) if {net.members[y.a].key, net.members[y.b].key} == {"deck", "ground"}]
    assert x.upper is None and x.why == "joined"


def _noded(key, line, kind, level, nodes, cls="service"):
    return Member(key, np.asarray(line, np.float64), kind, cls, None, level, 3.0, None,
                  frozenset(c for c, _x, _y in nodes), node_xy=tuple(nodes), lane=3.0)


def test_two_roads_joined_through_a_third_too_near_their_crossing_are_joined_there():
    # (La Defense: a service tunnel starts at a node of a street, and 9 m on passes 5.25 m under the street's junction
    # piece, the two joined only through that street: held there and 5.25 m apart at once, its block had no answer)
    street = _noded("street", _line(-200, 0, 200, 0, 41), "ground", 0.0,
                    [("w", -200.0, 0.0), ("a", 0.0, 0.0), ("b", 10.0, 0.0), ("e", 200.0, 0.0)])
    piece = _noded("piece", _line(10, 0, 10, 60, 7), "ground", 0.0, [("b", 10.0, 0.0), ("pn", 10.0, 60.0)])
    tube = _noded("tube", np.array([[0.0, 0.0], [8.0, 4.0], [12.0, 6.0], [100.0, 6.0]]), "tunnel", -1.0,
                  [("a", 0.0, 0.0), ("tn", 100.0, 6.0)])
    net = network.build([street, piece, tube])
    xs = [y for y in layers.order(net) if {str(net.members[y.a].key), str(net.members[y.b].key)} == {"piece", "tube"}]
    assert xs and all(y.upper is None and y.why == "joined" for y in xs)
    # (the tube starting 400 m along the street instead: its grade parts them, the clearance kept)
    linenet.reset()
    street = _noded("street", _line(-500, 0, 200, 0, 71), "ground", 0.0,
                    [("w", -500.0, 0.0), ("a", -400.0, 0.0), ("b", 10.0, 0.0), ("e", 200.0, 0.0)])
    tube = _noded("tube", np.array([[-400.0, 0.0], [-400.0, -40.0], [8.0, -40.0], [8.0, 4.0], [12.0, 6.0],
                                    [100.0, 6.0]]), "tunnel", -1.0, [("a", -400.0, 0.0), ("tn", 100.0, 6.0)])
    net = network.build([street, piece, tube])
    xs = [y for y in layers.order(net) if {str(net.members[y.a].key), str(net.members[y.b].key)} == {"piece", "tube"}]
    assert xs and all(y.upper is not None for y in xs)


def test_tracks_part_from_their_joins_at_the_grade_the_laws_hold_them_to_where_they_run():
    # (#267, Shanghai: a street mapped under one track 8 m before it crosses the track beside it at grade, the two
    # tracks joined by a crossover: held 5.15 m under the one where at their 2.5 % out of a city the joins let the two
    # part by 4.7 m, read at the city's 3.5 %; its blocks had no answer)
    from grade3d import laws

    def tracks(streets):
        linenet.reset()
        t1 = _noded("t1", _line(-500, 0, 500, 0, 101), "rail", 0.0, [("w1", -500.0, 0.0), ("j1", -100.0, 0.0),
                                                                      ("e1", 500.0, 0.0)], cls="rail")
        t2 = _noded("t2", _line(-500, 8, 500, 8, 101), "rail", 0.0, [("w2", -500.0, 8.0), ("j2", -60.0, 8.0),
                                                                      ("e2", 500.0, 8.0)], cls="rail")
        cross = _noded("cross", _line(-100, 0, -60, 8, 5), "rail", 0.0, [("j1", -100.0, 0.0), ("j2", -60.0, 8.0)],
                       cls="rail")
        net = network.build([t1, t2, cross] + streets)
        keys = [str(m.key) for m in net.members]
        a, b = (net.path_s(keys.index(k), 500.0) for k in ("t1", "t2"))
        return net, a, b
    net, a, b = tracks([])
    reach = layers.Reach(net)
    d = 100.0 + 60.0 + float(np.hypot(40.0, 8.0))           # (t1 at x = 0 to the crossover, along it, on to t2 at x = 0)
    assert not laws.city_in(net, a[0], 0.0, net.paths[a[0]].length)
    assert abs(reach.climb(a[0], a[1] - 100.0, a[1]) - 100.0 * laws.RAIL_GRADE) < 1e-9
    need = d * (laws.RAIL_GRADE + laws.RAIL_CITY_GRADE) / 2.0
    assert not reach.apart(*a, *b, need)
    # (the same tracks among a city's streets: the city's grade parts them)
    net, a, b = tracks([_m("s%d" % k, _line(-600, y, 600, y), cls="residential")
                        for k, y in enumerate(list(range(-230, -20, 25)) + list(range(30, 240, 25)))])
    reach = layers.Reach(net)
    assert abs(reach.climb(a[0], a[1] - 100.0, a[1]) - 100.0 * laws.RAIL_CITY_GRADE) < 1e-9
    assert reach.apart(*a, *b, need)


def test_a_crossing_near_an_end_the_map_joins_to_nothing_driven_is_open():
    # (La Defense's car park spiral: its ramp rises from a node only a footway touches, its car park not mapped, and 2 m
    # on the map has it over a delivery tunnel (here 12 m on): the map says nothing of its height there)
    ramp = _noded("ramp", np.array([[-2.0, 0.0], [0.0, 0.0], [200.0, 0.0]]), "ground", 0.0,
                  [("r0", -2.0, 0.0), ("r1", 200.0, 0.0)])
    walk = _noded("walk", _line(-2, 0, -2, -80, 9), "ground", 0.0, [("r0", -2.0, 0.0), ("w1", -2.0, -80.0)],
                  cls="footway")
    tube = _noded("tube", _line(10, -100, 10, 100, 21), "tunnel", -1.0, [("t0", 10.0, -100.0), ("t1", 10.0, 100.0)])
    street = _noded("street", _line(200, -100, 200, 100, 21), "ground", 0.0, [("r1", 200.0, 0.0), ("s0", 200.0, -100.0),
                                                                                ("s1", 200.0, 100.0)], cls="secondary")
    net = network.build([ramp, walk, tube, street])
    (x,) = [y for y in layers.order(net) if {str(net.members[y.a].key), str(net.members[y.b].key)} == {"ramp", "tube"}]
    assert x.upper is None and x.why == "open"
    # (its end joined to a street: the map's road goes on there, the tunnel under it by its clearance)
    linenet.reset()
    lane = _noded("lane", _line(-2, -100, -2, 100, 21), "ground", 0.0, [("r0", -2.0, 0.0), ("l0", -2.0, -100.0),
                                                                        ("l1", -2.0, 100.0)], cls="residential")
    net = network.build([ramp, lane, tube, street])
    (x,) = [y for y in layers.order(net) if {str(net.members[y.a].key), str(net.members[y.b].key)} == {"ramp", "tube"}]
    assert x.why == "kinds" and str(net.members[x.over()[0]].key) == "ramp"
    # (its end outside the area read: it may go on to what was not read, the clearance kept)
    linenet.reset()
    net = network.build([ramp, walk, tube, street], box=(np.array([0.0, -150.0]), np.array([300.0, 150.0])))
    (x,) = [y for y in layers.order(net) if {str(net.members[y.a].key), str(net.members[y.b].key)} == {"ramp", "tube"}]
    assert x.why == "kinds"


def test_two_tunnels_at_one_level_are_left_apart():
    ms = [_m("road", _line(-200, 0, 200, 0), "tunnel", level=-1.0), _m("track", _line(0, -200, 0, 200), "tunnel", level=-1.0)]
    net = network.build(ms)
    (x,) = layers.order(net)
    assert x.upper is None and x.why == "apart"


def test_a_stretch_climbs_at_the_grade_of_the_members_it_runs_along_not_one_touching_its_end():
    # (#155, Bologna: the trench (9 %) begins at a node of its side street (11 %): the 24 m into it from the node were
    # read at the street's 11 %, 5.55 m of climb where the laws allow 5.02, and a 5.15 m clearance there had no answer)
    ms = [_noded("street", _line(-100, 0, 0, 0), "ground", 0.0, [("w", -100.0, 0.0), ("n", 0.0, 0.0)], cls="tertiary"),
          _noded("trench", _line(0, 0, 100, 0), "ground", 0.0, [("n", 0.0, 0.0), ("e", 100.0, 0.0)], cls="primary")]
    net = network.build(ms)
    (p,) = [k for k, path in enumerate(net.paths) if len(path.parts) == 2]
    path, reach = net.paths[p], layers.Reach(net)
    node = float(path.start[1])
    grade = {"street": 0.11, "trench": 0.09}
    first, second = (grade[str(net.members[i].key)] for i, _f in path.parts)
    assert abs(reach.climb(p, node, node + 24.0) - 24.0 * second) < 1e-9
    assert abs(reach.climb(p, node - 24.0, node) - 24.0 * first) < 1e-9
    # (across it: each its own length at its own grade, not the steeper over the whole, #724; the coordinator's ruling)
    assert abs(reach.climb(p, node - 12.0, node + 12.0) - (12.0 * first + 12.0 * second)) < 1e-9


def test_a_grade_carried_through_joins_going_on_climbs_on_its_vertical_curve():
    # (#806, A5's car wash at Heidelberg: a layer 1 driveway held 6.35 m over the driveway an 18 m link off it joins,
    # the link going on from the one into the other: at each stretch's own grade the joins let the two part by it, but
    # the link leaves the deck at the deck's grade and steepens on its vertical curve, and the block had no answer)
    from grade3d import laws
    a = np.radians(20.0)
    m = (18.0 * np.cos(a), -18.0 * np.sin(a))       # (the link's end: 18 m off the deck at 20 deg)

    def build(deck_line):
        linenet.reset()
        deck = _noded("deck", deck_line, "deck", 1.0,
                      [("w", *deck_line[0]), ("n", 0.0, 0.0), ("e", *deck_line[-1])], cls="motorway")
        link = _noded("link", _line(0, 0, m[0], m[1], 10), "ground", 0.0, [("n", 0.0, 0.0), ("m", *m)],
                      cls="motorway_link")
        road = _noded("road", _line(m[0] - 60, m[1], m[0] + 60, m[1], 31), "ground", 0.0,
                      [("rw", m[0] - 60, m[1]), ("m", *m), ("re", m[0] + 60, m[1])], cls="motorway_link")
        net = network.build([deck, link, road])
        keys = [str(x.key) for x in net.members]
        assert len({net.at[keys.index(k)][0] for k in ("deck", "link", "road")}) == 3
        i = keys.index("deck")
        return (net, net.path_s(i, float(np.hypot(*(np.asarray(deck_line[0]))))),
                net.path_s(keys.index("road"), 78.0))         # (the deck at the link's node; the road 18 m past m)
    net, (p, s), (r, t) = build(_line(-100, 0, 100, 0, 41))
    g = laws.law_of(net.members[[str(x.key) for x in net.members].index("link")], False)[0]
    need = 36.0 * g - 0.2           # (at each stretch's own grade the 36 m route parts them by 36 g)
    assert not layers.Reach(net).apart(p, s, r, t, need)
    assert layers.Reach(net).apart(p, s, r, t, 1.0)
    # (a deck meeting the link square on: no road going on there, the link's grade is free from it, as the solve's)
    net, (p, s), (r, t) = build(_line(0, 100, 0, -100, 41))
    assert layers.Reach(net).apart(p, s, r, t, need)


def test_a_loop_of_roads_going_on_into_each_other_is_read_to_its_end():
    # (#806: round a ring of roads each going on into the next, the grade carried shrinks by the cosines at no climb,
    # each turn a new route; Reach on A5's block never returned)
    import time
    k = 13
    ang = np.linspace(0.0, 2.0 * np.pi, k + 1)
    pts = [(100.0 * np.cos(a), 100.0 * np.sin(a)) for a in ang[:-1]]
    ms = []
    for i in range(k):
        (x0, y0), (x1, y1) = pts[i], pts[(i + 1) % k]
        ms.append(_noded("side%d" % i, _line(x0, y0, x1, y1, 9), "ground", 0.0,
                         [("v%d" % i, x0, y0), ("v%d" % ((i + 1) % k), x1, y1)], cls="motorway_link"))
        ms.append(_noded("stub%d" % i, _line(x0, y0, 1.6 * x0, 1.6 * y0, 9), "ground", 0.0,
                         [("v%d" % i, x0, y0), ("w%d" % i, 1.6 * x0, 1.6 * y0)]))
    ms.append(_noded("far", _line(500, 0, 600, 0, 11), "ground", 0.0, [("f0", 500.0, 0.0), ("f1", 600.0, 0.0)]))
    net = network.build(ms)
    keys = [str(m.key) for m in net.members]
    p, s = net.path_s(keys.index("side0"), 10.0)
    r, t = net.path_s(keys.index("far"), 50.0)         # (no route reaches it: every label is read)
    t0 = time.perf_counter()
    assert layers.Reach(net).apart(p, s, r, t, 1.0e3)
    assert time.perf_counter() - t0 < 5.0


def _layered(m):
    return m._replace(layered=True)


def _crossing_at(net, xy):
    (x,) = [x for x in layers.order(net) if np.hypot(*(np.asarray(x.q)[:2] - xy)) < 1.0]
    return x


def test_a_structure_and_a_ground_road_sharing_a_connector_cross_not_join():
    # (LA Pregerson: the elevated flyover ramp and a ground spur under it share an Overture connector at the overpass;
    # a shared connector is a crossing there, not a height join that ties the ramp to the ground spur)
    deck = _noded("deck", _line(-100, 0, 100, 0, 21), "deck", 1.0,
                  [("w", -100.0, 0.0), ("n", 0.0, 0.0), ("e", 100.0, 0.0)])
    road = _noded("road", _line(0, -100, 0, 100, 21), "ground", 0.0,
                  [("s", 0.0, -100.0), ("n", 0.0, 0.0), ("t", 0.0, 100.0)])
    net = network.build([deck, road])
    assert not net.joins
    (x,) = layers.order(net)
    assert x.why == "kinds" and str(net.members[x.over()[0]].key) == "deck" and x.need > 5.0


def test_shared_connectors_of_ground_roads_or_at_one_level_stay_joins():
    a = _noded("a", _line(-100, 0, 0, 0, 11), "ground", 0.0, [("w", -100.0, 0.0), ("n", 0.0, 0.0)])
    b = _noded("b", _line(0, 0, 100, 0, 11), "ground", 0.0, [("n", 0.0, 0.0), ("e", 100.0, 0.0)])
    net = network.build([a, b])
    assert len(net.paths) == 1 and len(net.paths[0].parts) == 2
    linenet.reset()
    d1 = _noded("d1", _line(-100, 0, 0, 0, 11), "deck", 1.0, [("w", -100.0, 0.0), ("n", 0.0, 0.0)])
    d2 = _noded("d2", _line(0, 0, 100, 0, 11), "deck", 1.0, [("n", 0.0, 0.0), ("e", 100.0, 0.0)])
    net = network.build([d1, d2])
    assert len(net.paths) == 1 and len(net.paths[0].parts) == 2


def test_a_way_of_osm_s_layer_alone_is_no_deck_over_a_road_it_crosses_in_plan():
    # (#878: a way whose only structure evidence is OSM's layer alone, with no bridge or tunnel tag and not a car
    # park's, is never a structure: no clearance at all, shared node or crossing in plan)
    deck = _m("deck", _line(-60, 0, 60, 0), "deck", 1.0)
    _net, x = _one([deck, _m("road", _line(0, -100, 0, 100))])
    assert x.why == "kinds" and x.need > 5.0
    _net, x = _one([_layered(deck), _m("road", _line(0, -100, 0, 100))])
    assert x.upper is None and x.need == 0.0 and x.why == "layer"


def test_a_layer_only_way_classified_as_a_car_park_keeps_its_clearance():
    road = _m("road", _line(0, -100, 0, 100))
    for extra in ({"park": True}, {"ramp": ((0.0, 0.0),)}):
        linenet.reset()
        deck = _m("deck", _line(-60, 0, 60, 0), "deck", 1.0)._replace(layered=True, **extra)
        _net, x = _one([deck, road])
        assert x.why == "kinds" and x.upper is not None and x.need > 0.0


def test_a_way_of_osm_s_layer_alone_is_no_deck_over_a_road_it_shares_a_node_with():
    # (Porte Maillot: the westbound Avenue du General de Gaulle, layer 1 and no bridge tag, held 6.35 m over the
    # eastbound carriageway that leaves it at a node; a bridge tag keeps the clearance, as before)
    node = frozenset({7})
    deck = _m("deck", _line(-100, 0, 100, 0, 21), "deck", 1.0)._replace(nodes=node, node_xy=((7, 100.0, 0.0),))
    road = _m("road", np.r_[_line(0, -100, 0, 100, 21), _line(0, 100, 100, 100, 11)[1:], _line(100, 100, 100, 0, 11)[1:]])
    road = road._replace(nodes=node, node_xy=((7, 100.0, 0.0),))
    x = _crossing_at(network.build([deck, road]), (0.0, 0.0))
    assert x.why == "kinds" and x.need > 5.0
    linenet.reset()
    x = _crossing_at(network.build([_layered(deck), road]), (0.0, 0.0))
    assert x.upper is None and x.why == "layer"


def test_a_way_of_osm_s_layer_alone_is_no_deck_over_a_road_beside_it():
    # (its volume overlapping a road's it runs along, with no crossing: the two side by side, not stacked)
    from grade3d import samples
    deck = _m("deck", _line(-100, 0, 100, 0, 21), "deck", 1.0)
    road = _m("road", _line(-100, 3, 100, 3, 21))
    whys = []
    for d in (deck, _layered(deck)):
        linenet.reset()
        net = network.build([d, road])
        sm = samples.sample(net, layers.order(net))
        whys.append({lay.why for *_x, lay in samples.volumes(net, sm, layers.Reach(net)) if lay.upper is not None})
    assert whys[0] == {"kinds"}
    assert whys[1] == set()


def test_a_route_turning_back_where_a_road_goes_on_into_another_carries_no_grade():
    # (#806, A5: the link goes on into the driveway northward and the route back to the clearance runs south along it:
    # the grade the link brings leads the driveway the other way, so it may fall at its own grade from the join; read as
    # carried, the route seemed to fall less than it can and a pair the laws can part was held joined)
    from grade3d import laws
    w = np.array([np.cos(np.radians(60.0)), np.sin(np.radians(60.0))])     # (the link, off the deck at 60 deg: free)
    u = np.array([np.cos(np.radians(70.0)), np.sin(np.radians(70.0))])     # (the road it goes on into, 10 deg on)
    m = 18.0 * w
    lo, hi = m - 80.0 * u, m + 80.0 * u
    deck = _noded("deck", _line(-100, 0, 0, 0, 21), "deck", 1.0, [("w", -100.0, 0.0), ("n", 0.0, 0.0)], cls="motorway")
    link = _noded("link", _line(0, 0, m[0], m[1], 10), "ground", 0.0, [("n", 0.0, 0.0), ("m", *m)],
                  cls="motorway_link")
    road = _noded("road", _line(lo[0], lo[1], hi[0], hi[1], 41), "ground", 0.0,
                  [("rl", *lo), ("m", *m), ("rh", *hi)], cls="service")
    on = _noded("on", _line(0, 0, 80, 0, 9), "ground", 0.0, [("n", 0.0, 0.0), ("ox", 80.0, 0.0)])  # (the deck goes on)
    net = network.build([deck, link, road, on])
    keys = [str(x.key) for x in net.members]
    assert len({net.at[keys.index(k)][0] for k in ("deck", "link", "road")}) == 3
    p, s = net.path_s(keys.index("deck"), 100.0)
    r, t = net.path_s(keys.index("road"), 50.0)                 # (30 m behind the join, back the way the link came)
    reach = layers.Reach(net)
    free = 18.0 * laws.law_of(net.members[keys.index("link")], False)[0] + \
        30.0 * laws.law_of(net.members[keys.index("road")], False)[0]
    assert reach.apart(p, s, r, t, free - 0.05)
    assert not reach.apart(p, s, r, t, free + 0.05)