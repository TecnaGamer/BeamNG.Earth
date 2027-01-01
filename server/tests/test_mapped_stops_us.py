"""The United States' junctions honor OpenStreetMap's mapped stop and give-way nodes.

The fixture is real: the road segments are Overture transportation/segment geometries around six reported Orange
County (CA) junctions (Overture release 2026-11-18.0, map cell 14/2832/6551, fetched 2026-12-18), with the class,
oneway, direction and width roads.road_specs reads from them; the nodes are the base/infrastructure
transportation stop/give_way/traffic_signals features and their OpenStreetMap tags. Yorba Ranch Road and Dominguez
Ranch Road meet Esperanza Road (primary) as tertiary arms with a mapped highway=stop on the approach into
Esperanza; the class rule signs only minor arms meeting a major one and counts tertiary as major, so neither gets a
sign. Hickory Drive, Via Del Cazador, Calle Entrada and Cottonwood Road are the regressions the class rule already
signs (their mapped stop nodes must not duplicate a class-rule sign).

secrossings.nodes reads the mapped nodes; furniture.junction_controls decides the props' and the AI's signs;
furniture.junction_props places the props and navgraph._signals the AI's stop points.
"""
import json
import os
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import geodesy  # noqa: E402
import mapgeom  # noqa: E402
import roads  # noqa: E402
import furniture  # noqa: E402
import secrossings  # noqa: E402
import navgraph  # noqa: E402

FIXTURE = json.loads(r"""{"yorba":{"lat":33.8744599,"lon":-117.7655864,"cell":[14,2832,6551],"junction":[2.704,-10.39],"segments":[{"fid":"9f6a29bc-da2a-4245-808e-43a34b1d382b","cls":"primary","oneway":true,"dir":1,"width":8.6,"ll":[[-117.7654177,33.8743885],[-117.7654177,33.8743885],[-117.7655572,33.8743662]]},{"fid":"af4152ca-1f1a-4061-9def-2e7e770a4536","cls":"tertiary","oneway":true,"dir":1,"width":9.3,"ll":[[-117.7655733,33.8749363],[-117.7655572,33.8744286],[-117.7655572,33.8744286],[-117.7655572,33.8743662]]},{"fid":"ca26146d-21ca-4eef-be36-02a0b3fa7075","cls":"primary","oneway":true,"dir":1,"width":8.6,"ll":[[-117.7655572,33.8743662],[-117.7658282,33.8743139],[-117.7660367,33.8742736],[-117.7658282,33.8743139],[-117.7660367,33.8742736],[-117.7661399,33.8742534],[-117.7662215,33.8742371],[-117.7662928,33.8742225],[-117.7663641,33.8742075]]},{"fid":"f4616467-4160-4e4f-912c-d47b5ea64083","cls":"tertiary","oneway":true,"dir":1,"width":9.3,"ll":[[-117.7655572,33.8743662],[-117.7655518,33.8742549],[-117.7655518,33.8742549]]}],"nodes":[{"class":"stop","subtype":"transportation","id":"026f3e2a-d82e-399c-9175-1912b594c772","ll":[-117.7655588,33.8744442],"tags":{"direction":"forward","highway":"stop","stop":"minor"}}]},"dominguez":{"lat":33.8748174,"lon":-117.7618246,"cell":[14,2832,6551],"junction":[-0.398,-11.016],"segments":[{"fid":"8c6314e5-b5c1-4778-aa94-15b9e4f588f1","cls":"tertiary","oneway":false,"dir":0,"width":6.2,"ll":[[-117.7618289,33.8747181],[-117.7618289,33.8746246],[-117.7618289,33.8746246]]},{"fid":"a7316891-7eee-4e64-a4cd-6e8a11d31e2a","cls":"tertiary","oneway":false,"dir":0,"width":6.2,"ll":[[-117.7617967,33.875983],[-117.7618341,33.8749453],[-117.7618352,33.8748648],[-117.7618348,33.8748201],[-117.7618343,33.8748027],[-117.7618306,33.8747435],[-117.7618295,33.8747265],[-117.7618295,33.8747265],[-117.7618289,33.8747181]]},{"fid":"eb9fb41e-89d2-442b-9602-2962c80d259b","cls":"primary","oneway":true,"dir":1,"width":8.6,"ll":[[-117.7618289,33.8747181],[-117.7632337,33.8745992],[-117.7634482,33.874581],[-117.7632337,33.8745992]]},{"fid":"f9459003-f1c9-4cce-86e1-6316694dc5a2","cls":"primary","oneway":true,"dir":1,"width":8.6,"ll":[[-117.7609789,33.8748065],[-117.7611269,33.8747909],[-117.7612971,33.8747733],[-117.7612971,33.8747733],[-117.7618289,33.8747181]]}],"nodes":[{"class":"stop","subtype":"transportation","id":"b7451c7b-0e3b-3303-956d-7f81810b6d61","ll":[-117.7618334,33.8748064],"tags":{"direction":"forward","highway":"stop","stop":"minor"}}]},"hickory":{"lat":33.8735777,"lon":-117.768832,"cell":[14,2832,6551],"junction":[4.205,-10.848],"segments":[{"fid":"b673f913-ac78-41ac-bc03-a5ff7ded4ec1","cls":"primary","oneway":true,"dir":1,"width":8.6,"ll":[[-117.7686954,33.8735155],[-117.7686954,33.8735155],[-117.7687865,33.8734799]]},{"fid":"e7c16a99-3d16-42a0-a143-5a4f33a5c8c1","cls":"residential","oneway":true,"dir":1,"width":5.0,"ll":[[-117.7687865,33.8734799],[-117.7687329,33.8733864],[-117.7687329,33.8733864]]},{"fid":"ec52d980-804b-4336-b2a2-98c8fe37ca2c","cls":"residential","oneway":true,"dir":1,"width":5.0,"ll":[[-117.7689904,33.8739387],[-117.7689931,33.8739338],[-117.7689976,33.8739244],[-117.7690011,33.8739148],[-117.7690036,33.8739049],[-117.7690043,33.8738999],[-117.7690048,33.8738949],[-117.7690049,33.8738898],[-117.7690042,33.8738798],[-117.7690023,33.8738698],[-117.7689993,33.87386],[-117.7689932,33.8738458],[-117.7689802,33.8738214],[-117.7689576,33.8737812],[-117.7688712,33.8736287],[-117.7688348,33.8735645],[-117.7687997,33.873503],[-117.7687997,33.873503],[-117.7687865,33.8734799]]},{"fid":"f0d0ed91-4bc4-4acd-a860-b4d5a61856d5","cls":"primary","oneway":true,"dir":1,"width":8.6,"ll":[[-117.7687865,33.8734799],[-117.7687958,33.8734761],[-117.7689435,33.8734146],[-117.7687958,33.8734761],[-117.7689435,33.8734146],[-117.7690282,33.8733791],[-117.7691035,33.8733472],[-117.7691786,33.873315],[-117.7692442,33.8732865],[-117.7693096,33.8732578],[-117.7693655,33.8732329],[-117.7694212,33.8732078],[-117.7694767,33.8731823]]}],"nodes":[{"class":"stop","subtype":"transportation","id":"f05d315d-972b-3bb4-9e2c-8d24f1074f00","ll":[-117.7688383,33.8735713],"tags":{"direction":"forward","highway":"stop","stop":"minor"}}]},"via_del_cazador":{"lat":33.8752013,"lon":-117.7591767,"cell":[14,2832,6551],"junction":[6.251,-8.149],"segments":[{"fid":"4d69e6f8-308e-4f74-a565-e355bd76040c","cls":"residential","oneway":false,"dir":0,"width":11.0,"ll":[[-117.7591091,33.8751278],[-117.7591413,33.8751991],[-117.7592379,33.875493],[-117.7591413,33.8751991],[-117.7592379,33.875493]]},{"fid":"8d2a71a1-4bf9-4f83-8c03-131e5d8c46fb","cls":"residential","oneway":false,"dir":0,"width":11.0,"ll":[[-117.7590609,33.8750299],[-117.7590609,33.8750299],[-117.7591091,33.8751278]]},{"fid":"b75b21c5-b9c4-4fb2-996c-45c2f2c0a152","cls":"primary","oneway":true,"dir":1,"width":8.6,"ll":[[-117.7565342,33.8758538],[-117.7565342,33.8758538],[-117.7591091,33.8751278]]},{"fid":"f9459003-f1c9-4cce-86e1-6316694dc5a2","cls":"primary","oneway":true,"dir":1,"width":8.6,"ll":[[-117.7591091,33.8751278],[-117.7591191,33.8751251],[-117.7592091,33.8751003],[-117.7591191,33.8751251],[-117.7592091,33.8751003],[-117.7592697,33.8750839],[-117.759321,33.8750704],[-117.7593725,33.8750571],[-117.7594138,33.8750467],[-117.7594551,33.8750366],[-117.7594966,33.8750267],[-117.7595381,33.8750171],[-117.7595797,33.8750078],[-117.7596214,33.8749988],[-117.7596632,33.87499],[-117.7597051,33.8749814],[-117.759747,33.8749732],[-117.7597891,33.8749652],[-117.7598312,33.8749574],[-117.7598733,33.8749499]]}],"nodes":[{"class":"stop","subtype":"transportation","id":"3a855ea5-e0b4-366a-b284-2b698a5e33f4","ll":[-117.759146,33.875215],"tags":{"direction":"backward","highway":"stop"}}]},"calle_entrada":{"lat":33.8759412,"lon":-117.7565498,"cell":[14,2832,6551],"junction":[1.442,-9.694],"segments":[{"fid":"24a03e77-04a8-4939-b126-1f1ec208fc82","cls":"primary","oneway":true,"dir":1,"width":8.6,"ll":[[-117.7544743,33.8764239],[-117.7544743,33.8764239],[-117.7565342,33.8758538]]},{"fid":"b75b21c5-b9c4-4fb2-996c-45c2f2c0a152","cls":"primary","oneway":true,"dir":1,"width":8.6,"ll":[[-117.7565342,33.8758538],[-117.7591091,33.8751278],[-117.7591091,33.8751278]]},{"fid":"beffeb60-0e6a-424f-9c02-5ecd0355ff28","cls":"residential","oneway":false,"dir":0,"width":8.0,"ll":[[-117.7567434,33.8763794],[-117.7567413,33.8763718],[-117.75673,33.8763341],[-117.7567174,33.8762967],[-117.7567007,33.8762522],[-117.7566669,33.8761697],[-117.7565895,33.8759837],[-117.756561,33.8759162],[-117.7565376,33.8758616],[-117.7565376,33.8758616],[-117.7565342,33.8758538]]},{"fid":"fec62ac1-fba4-4fba-ac98-4d2dd53d9803","cls":"residential","oneway":false,"dir":0,"width":8.0,"ll":[[-117.7565342,33.8758538],[-117.7564913,33.8757514],[-117.7564913,33.8757514]]}],"nodes":[{"class":"stop","subtype":"transportation","id":"37d12d14-6a60-323f-9971-db883cb0ebf9","ll":[-117.7565661,33.8759268],"tags":{"direction":"forward","highway":"stop"}}]},"cottonwood":{"lat":33.8739869,"lon":-117.7690223,"cell":[14,2832,6551],"junction":[1.463,2.553],"segments":[{"fid":"30312821-de25-4c1a-920a-8bdfdb1465e7","cls":"residential","oneway":false,"dir":0,"width":8.0,"ll":[[-117.7697157,33.8738002],[-117.7696983,33.8737947],[-117.7696805,33.8737902],[-117.7696624,33.8737868],[-117.769644,33.8737845],[-117.7696255,33.8737831],[-117.7696069,33.8737829],[-117.7695883,33.8737838],[-117.7695699,33.8737857],[-117.7695516,33.8737887],[-117.7695337,33.8737927],[-117.769516,33.8737976],[-117.7694902,33.8738064],[-117.7694614,33.8738178],[-117.769414,33.8738377],[-117.769414,33.8738377],[-117.7690065,33.8740099]]},{"fid":"3b2d8e5f-98ec-4553-961c-6c1cce81efb3","cls":"residential","oneway":false,"dir":0,"width":8.0,"ll":[[-117.7691352,33.8745355],[-117.769132,33.8745279],[-117.7691198,33.8744975],[-117.7691089,33.8744668],[-117.7690994,33.8744357],[-117.7690912,33.8744044],[-117.7690779,33.8743446],[-117.7690722,33.8743182],[-117.7690722,33.8743182],[-117.7690065,33.8740099]]},{"fid":"41a24ded-baeb-4fa6-86da-3af6ef8cd6aa","cls":"residential","oneway":false,"dir":0,"width":8.0,"ll":[[-117.7683111,33.8742745],[-117.7683253,33.874265],[-117.7683401,33.8742563],[-117.7683556,33.8742483],[-117.7683797,33.8742377],[-117.7684087,33.8742264],[-117.7684576,33.8742085],[-117.7684576,33.8742085],[-117.7690065,33.8740099]]},{"fid":"51a2861d-050a-403f-b926-127714e6c529","cls":"residential","oneway":false,"dir":0,"width":8.0,"ll":[[-117.7690065,33.8740099],[-117.7689904,33.8739387],[-117.7689904,33.8739387]]}],"nodes":[]}}""")

# the Overture ids of the approaches the map signs at the two reported junctions (the stop node's own arm)
YORBA_ARM = "af4152ca-1f1a-4061-9def-2e7e770a4536"
DOMINGUEZ_ARM = "a7316891-7eee-4e64-a4cd-6e8a11d31e2a"
REPORTED = (("yorba", YORBA_ARM), ("dominguez", DOMINGUEZ_ARM))
REGRESSIONS = ("hickory", "via_del_cazador", "calle_entrada", "cottonwood")

# Echo Hill Lane (33.864369,-117.780301): a class-admitted junction of the residential street (its two arms) with a
# mapped-primary road, with no mapped stop/give-way node. The class rule stops both residential arms and the mapped
# fix must leave them and add none, the same controls the base stands. Real Overture segments (release 2026-11-18.0,
# map cell 14/2831/6552, fetched 2026-12-18).
ECHO_HILL = json.loads(r"""{"lat":33.864369,"lon":-117.780301,"cell":[14,2831,6552],"junction":[8.66,-18.04],"segments":[{"fid":"51f84cf1-7b1c-467c-8f0b-5bb5297b1e6e","cls":"residential","oneway":false,"dir":0,"width":7.2,"ll":[[-117.7804381,33.8646429],[-117.7804193,33.8646035],[-117.7803697,33.8644996],[-117.7803411,33.8644427],[-117.7803153,33.8643942],[-117.7802825,33.8643355],[-117.78027,33.8643123],[-117.7802664,33.8643043],[-117.780261,33.864291],[-117.7802573,33.8642829],[-117.7802487,33.8642671],[-117.7802388,33.8642518],[-117.7802228,33.8642291],[-117.7802074,33.8642063]]},{"fid":"90f0c7c2-1296-49f6-b1f7-4f3032613914","cls":"residential","oneway":false,"dir":0,"width":7.2,"ll":[[-117.7802074,33.8642063],[-117.7801484,33.8641039]]},{"fid":"b8347fb2-397f-4267-a72b-ee16572963b6","cls":"primary","oneway":true,"dir":1,"width":8.7,"ll":[[-117.7802074,33.8642063],[-117.7808319,33.8639882],[-117.780931,33.8639536],[-117.7809903,33.8639326],[-117.7810298,33.8639184],[-117.7810593,33.8639075],[-117.7810788,33.8639001],[-117.7810883,33.8638963],[-117.7810978,33.8638924],[-117.7811072,33.8638884],[-117.7811165,33.8638842],[-117.7811257,33.8638799],[-117.7811348,33.8638754],[-117.7811437,33.8638708],[-117.7811526,33.8638659],[-117.7811612,33.8638609],[-117.7811698,33.8638557],[-117.7811781,33.8638503],[-117.7811863,33.8638447],[-117.7811942,33.863839],[-117.781202,33.863833],[-117.7812096,33.8638269],[-117.781217,33.8638206],[-117.7812242,33.8638142],[-117.7812312,33.8638076],[-117.781238,33.8638009],[-117.7812447,33.8637941],[-117.7812512,33.8637871],[-117.7812551,33.8637829],[-117.7812588,33.8637787]]},{"fid":"f1e9d0c8-f68a-4c3e-b774-d951d32a9e4d","cls":"primary","oneway":true,"dir":1,"width":11.9,"ll":[[-117.7789521,33.8648166],[-117.7791062,33.8647339],[-117.7792604,33.8646512],[-117.7793331,33.8646126],[-117.7793835,33.8645861],[-117.7794257,33.8645642],[-117.779468,33.8645426],[-117.7795105,33.8645212],[-117.7795532,33.8645],[-117.7795961,33.8644792],[-117.7796391,33.8644586],[-117.7796824,33.8644382],[-117.7797344,33.864414],[-117.7797867,33.8643902],[-117.7798392,33.8643666],[-117.7799005,33.8643394],[-117.7799721,33.8643081],[-117.780085,33.8642592],[-117.7801886,33.8642145],[-117.7802074,33.8642063]]}],"nodes":[]}""")
ECHO_HILL_ARMS = ("51f84cf1-7b1c-467c-8f0b-5bb5297b1e6e", "90f0c7c2-1296-49f6-b1f7-4f3032613914")


def frame_of(spot):
    return geodesy.EnuFrame(spot["lat"], spot["lon"], 0.0)


def infra_of(spot):
    """mapgeom.Features of the spot's mapped nodes, as secrossings.nodes reads them."""
    nodes = spot["nodes"]
    n = len(nodes)
    return mapgeom.Features(
        layer="infrastructure", ids=np.array([x["id"] for x in nodes]),
        kind=np.full(n, mapgeom.POINT, np.uint8),
        part_off=np.arange(n + 1, dtype=np.int64), ring_off=np.arange(n + 1, dtype=np.int64),
        coord_off=np.arange(n + 1, dtype=np.int64), lonlat=np.array([x["ll"] for x in nodes], np.float64).reshape(-1, 2),
        attrs={"subtype": np.array([x["subtype"] for x in nodes]),
               "class": np.array([x["class"] for x in nodes]),
               "tags": np.array([json.dumps(x["tags"]) for x in nodes])}, rules={})


def priority_of(spot):
    """The map's stop / give-way points (secrossings.nodes), or None where none were read."""
    nodes = secrossings.nodes(frame_of(spot), [infra_of(spot)])
    return None if nodes is None else nodes["priority"]


def roads_of(spot, urban=True):
    frame = frame_of(spot)
    out = []
    for s in spot["segments"]:
        ll = np.asarray(s["ll"], np.float64)
        e, n, _ = frame.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.0)
        spec = roads.Spec(s["width"], "paved", urban, s["cls"], s["oneway"], 2.5, s["dir"])
        out.append((s["fid"], spec, np.c_[e, n, np.zeros(len(e))], float(ll[:, 0].mean())))
    return out


def junction_of(spot, urban=True):
    """(roads list, the target junction's arms) of the spot's real segments (furniture._arms)."""
    roads_list = roads_of(spot, urban)
    jx, jy = spot["junction"]
    arms = min((a for a in furniture._arms(roads_list).values() if len(a) >= 3),
               key=lambda a: (np.mean([x[3][0] for x in a]) - jx) ** 2 + (np.mean([x[3][1] for x in a]) - jy) ** 2)
    return roads_list, arms


def controls_of(spot, priority, signals=None, urban=True, country="US"):
    roads_list, arms = junction_of(spot, urban)
    stop_link = furniture._stop_link_check(furniture._arms(roads_list))
    return furniture.junction_controls(arms, 0, signals=np.zeros((0, 2)) if signals is None else signals,
                                       country=country, priority=priority, stop_link=stop_link)


def signals_at(spot):
    """mapped_signals of the spot's nodes (the traffic signals among them)."""
    return furniture.mapped_signals(frame_of(spot), [infra_of(spot)])


class MappedStopsUsTest(unittest.TestCase):
    def test_before_fix_the_reported_junctions_get_no_control(self):
        """The class rule (MINOR arms meeting a MAJOR one; MAJOR includes tertiary) signs neither reported junction:
        this is the failure the mapped-stop fix repairs, and the assertion the before-fix run must fail on."""
        for name, _fid in REPORTED:
            with self.subTest(name):
                self.assertEqual(controls_of(FIXTURE[name], None), [],
                                 "no mapped priority read: today's class rule signs nothing here")

    def test_reported_junctions_get_one_stop_on_the_mapped_approach(self):
        for name, fid in REPORTED:
            with self.subTest(name):
                spot = FIXTURE[name]
                got = [(a[0], w) for a, w in controls_of(spot, priority_of(spot))]
                self.assertEqual(got, [(fid, furniture.G_STOP)],
                                 "exactly one stop, on the arm the map signs, no other arm")

    def test_the_prop_stands_on_the_mapped_approach(self):
        """furniture.junction_props places the sign the road tiles draw (not only the control decision)."""
        for name, _fid in REPORTED:
            with self.subTest(name):
                spot = FIXTURE[name]
                roads_list, _arms = junction_of(spot)
                rows = furniture.junction_props(roads_list, (-300.0, -300.0, 300.0, 300.0),
                                                signals=np.zeros((0, 2)), country="US", priority=priority_of(spot))
                self.assertEqual([r[0] for r in rows], [furniture.G_STOP])
                before = furniture.junction_props(roads_list, (-300.0, -300.0, 300.0, 300.0),
                                                  signals=np.zeros((0, 2)), country="US", priority=None)
                self.assertEqual(before, [], "no sign without the mapped priority")

    def test_the_ai_stops_on_the_mapped_approach_too(self):
        """navgraph._signals (the AI's stop controllers) agrees with the props at both junctions. Its arms carry the
        navgraph's own convention (a[4]: at the road's end), the reverse of furniture._arms' (at its start)."""
        for name, fid in REPORTED:
            with self.subTest(name):
                spot = FIXTURE[name]
                _roads, arms = junction_of(spot)
                nav = [(a[0], a[1], a[2], a[3], not a[4], a[5]) for a in arms]
                names = {a[0]: f"n{i}" for i, a in enumerate(nav)}
                nodes = {"cJ": [float(spot["junction"][0]), float(spot["junction"][1]), 0.0, 4]}
                approaches = {}
                for a in nav:
                    nb = names[a[0]]
                    nodes[nb] = [float(a[3][0] + a[2][0] * 40.0), float(a[3][1] + a[2][1] * 40.0), 0.0, 2]
                    approaches[("cJ", a[0], bool(a[4]))] = (nb, True)
                out = navgraph._signals({"cJ": nav}, approaches, nodes, signals=np.zeros((0, 2)),
                                        country="US", priority=priority_of(spot))
                self.assertEqual([s["kind"] for s in out], ["stop"])
                self.assertEqual([ap[0] for ap in out[0]["app"]], [names[fid]],
                                 "the AI's stop is on the mapped arm's approach, and only there")

    def test_hickory_sign_line_and_ai_stop_share_the_mapped_station(self):
        """The real Hickory fixture (33.873454,-117.768714): the mapped stop node is 11.21 m from the junction (6.91 m
        from the widest road edge). The sign stands 0.5 m behind that line station (11.71 m), the AI stop point at
        S + 2.7 = 13.91 m, and an existing stop line moves to S itself - on base the sign is at 6.8 m and the AI stop
        at 6.3 m, ahead of the mapped node."""
        spot = FIXTURE["hickory"]
        roads_list, arms = junction_of(spot)
        pri = priority_of(spot)
        jx, jy = spot["junction"]
        p = np.array([jx, jy], float)
        arm = next(a for a in arms if furniture._mapped_along(a, pri[0]) is not None)
        S = float(furniture._mapped_along(arm, pri[0]))
        self.assertAlmostEqual(S, 11.21, delta=0.02, msg="the mapped stop node's station in the fixture")
        u = np.asarray(arm[2], float)[:2]
        rows = furniture.junction_props(roads_list, (-300.0, -300.0, 300.0, 300.0),
                                        signals=np.zeros((0, 2)), country="US", priority=pri)
        signs = [r for r in rows if r[0] == furniture.G_STOP]
        self.assertEqual(len(signs), 1)
        sign_along = float((np.asarray(signs[0][1:3], float) - p) @ u)
        self.assertAlmostEqual(sign_along, S + 0.5, delta=0.02,
                               msg="Hickory stop sign at the mapped station + 0.5 m behind the line (not 6.8 m)")
        self.assertGreater(sign_along, S, "the sign is never in front of the line")
        nav = [(a[0], a[1], a[2], a[3], not a[4], a[5]) for a in arms]
        names = {a[0]: f"n{i}" for i, a in enumerate(nav)}
        nodes = {"cJ": [float(jx), float(jy), 0.0, 4]}
        approaches = {}
        for a in nav:
            nb = names[a[0]]
            nodes[nb] = [float(a[3][0] + a[2][0] * 40.0), float(a[3][1] + a[2][1] * 40.0), 0.0, 2]
            approaches[("cJ", a[0], bool(a[4]))] = (nb, True)
        out = navgraph._signals({"cJ": nav}, approaches, nodes, signals=np.zeros((0, 2)),
                                country="US", priority=pri)
        self.assertEqual([s["kind"] for s in out], ["stop"])
        self.assertTrue(out[0].get("calibrated"), "US stop entry marked calibrated for the Lua driver styles")
        ap = next(a for a in out[0]["app"] if a[0] == names[arm[0]])
        ai_along = float((np.asarray(ap[1:3], float) - p) @ u)
        self.assertAlmostEqual(ai_along, S + 2.7, delta=0.02,
                               msg="Hickory AI stop point at the mapped station + 2.7 m (13.91 m, not 6.3 m)")
        self.assertAlmostEqual(ai_along - sign_along, 2.2, delta=0.02, msg="observed front overrun past the sign")
        # an existing painted stop line on the mapped arm moves to S (no new line where none exists)
        stations = furniture.us_stop_stations(roads_list, np.zeros((0, 2)), "US", pri, [])
        side = np.array([-u[1], u[0]])
        pa = np.asarray(arm[3], float)[:2]
        mid = pa + u * 6.8
        line = {"a": np.r_[mid + side * 1.0, 0.0], "b": np.r_[mid - side * 1.0, 0.0], "w": 0.45, "stop": True}
        aligned, stats = furniture.us_align_stop_lines([line], roads_list, stations)
        self.assertEqual(stats["moved"], 1)
        moved = 0.5 * (np.asarray(aligned[0]["a"], float)[:2] + np.asarray(aligned[0]["b"], float)[:2])
        self.assertAlmostEqual(float((moved - pa) @ u), S, delta=1e-6, msg="Hickory stop line at the mapped station")

    def test_a_mapped_signal_beats_a_mapped_stop(self):
        """A junction with a mapped traffic signal and a mapped stop node: the signal wins, no STOP is added."""
        spot = FIXTURE["dominguez"]
        jx, jy = spot["junction"]
        sig = np.array([[jx + 1.0, jy + 1.0]])      # a mapped signal at the junction (mapped_signals' points)
        got = [(a[0], w) for a, w in controls_of(spot, priority_of(spot), signals=sig)]
        self.assertNotIn(furniture.G_STOP, [w for _a, w in got])
        self.assertEqual({w for _a, w in got}, {furniture.G_SIGNAL})

    def test_a_rural_mapped_junction_is_not_dropped_by_the_urban_gate(self):
        """Out of town (no arm urban), the props' gate would skip a junction with no class sign; a mapped stop passes
        it and stands (junction_props' _controlled_here gate)."""
        spot = FIXTURE["yorba"]
        roads_list, _arms = junction_of(spot, urban=False)
        rows = furniture.junction_props(roads_list, (-300.0, -300.0, 300.0, 300.0),
                                        signals=np.zeros((0, 2)), country="US", priority=priority_of(spot))
        self.assertEqual([r[0] for r in rows], [furniture.G_STOP])
        self.assertEqual(furniture.junction_props(roads_list, (-300.0, -300.0, 300.0, 300.0),
                                                  signals=np.zeros((0, 2)), country="US", priority=None), [],
                         "the same rural junction without the map's sign: nothing, as today")

    def test_a_mapped_stop_does_not_duplicate_a_class_rule_stop(self):
        """Hickory / Via Del Cazador / Calle Entrada already stop by class on the arm the map signs: one sign, not two."""
        for name in ("hickory", "via_del_cazador", "calle_entrada"):
            with self.subTest(name):
                spot = FIXTURE[name]
                base = [(a[0], w) for a, w in controls_of(spot, None)]
                self.assertTrue(base, "the class rule signs it today")
                self.assertEqual([(a[0], w) for a, w in controls_of(spot, priority_of(spot))], base,
                                 "the mapped node adds no second sign on the same approach")

    def test_regression_spots_are_unchanged(self):
        for name in REGRESSIONS:
            with self.subTest(name):
                spot = FIXTURE[name]
                base = [(a[0], w) for a, w in controls_of(spot, None)]
                self.assertEqual([(a[0], w) for a, w in controls_of(spot, priority_of(spot))], base)

    def test_echo_hill_class_rule_controls_match_the_base(self):
        """Echo Hill Lane (33.864369,-117.780301): a class-admitted junction with no mapped stop/give-way node. The
        class rule stops both its residential arms; the mapped fix leaves exactly those and adds none - the same
        controls the base stands (verified by running this fixture on the base worktree)."""
        spot = ECHO_HILL
        base = [(a[0], w) for a, w in controls_of(spot, None)]
        self.assertEqual(sorted(base), sorted((fid, furniture.G_STOP) for fid in ECHO_HILL_ARMS),
                         "the class rule stops both residential arms of Echo Hill, as the base does")
        self.assertEqual([(a[0], w) for a, w in controls_of(spot, priority_of(spot))], base,
                         "the mapped fix leaves the class-rule controls, and adds no sign the map does not have")

    def test_a_mapped_stop_is_us_only(self):
        """The new US rule does not stand a sign in a country without it (the Nordics and Germany keep their own)."""
        spot = FIXTURE["yorba"]
        for country in ("CA", "MX", "AU", "GB", "FR", "DE"):
            with self.subTest(country):
                self.assertEqual(controls_of(spot, priority_of(spot), country=country), [])

    def test_the_nordics_are_unchanged(self):
        """Sweden's own rule still decides: its lower arm gives way (no US class STOP), and a mapped stop node there is
        the map's own sign, as before the US rule."""
        spot = FIXTURE["yorba"]
        base = [(a[0], w) for a, w in controls_of(spot, None, country="SE")]
        self.assertEqual(base, [(YORBA_ARM, furniture.G_YIELD)], "Sweden's give-way rule, as before")
        self.assertEqual([(a[0], w) for a, w in controls_of(spot, priority_of(spot), country="SE")],
                         [(YORBA_ARM, furniture.G_STOP)], "the map's own stop, the Nordic rule as before")


# The arm-count gates: the reported junctions are three-arm ones, but the rules require a
# mapped sign to pass the gate at a two-arm junction too - the map's own vertex where two road ends meet and nothing
# else (a split / divided approach, or a mapped stop with no cross street). The class rule leaves it empty; both the
# props' gate (furniture.junction_props' len(arms) < 3) and the AI's (navgraph._signals' len(a) < 3) must let the
# map's sign through.
TWO_ARM = {"lat": 33.8740, "lon": -117.7660,
           "segments": [{"fid": "two_west", "cls": "tertiary", "oneway": False, "dir": 0, "width": 9.3,
                         "enu": [[-100.0, 0.0], [0.0, 0.0]]},
                        {"fid": "two_east", "cls": "tertiary", "oneway": False, "dir": 0, "width": 9.3,
                         "enu": [[0.0, 0.0], [100.0, 0.0]]}],
           "node": {"class": "stop", "subtype": "transportation", "id": "two_stop", "enu": [10.0, 0.0],
                    "tags": {"direction": "backward", "highway": "stop", "stop": "minor"}}}


def two_arm_setup():
    """(roads list, mapped-node list, frame) of the two-arm junction: two collinear tertiary segments meeting at the
    frame's origin (furniture._arms makes it a junction of two) with a mapped highway=stop 10 m out on the east arm."""
    frame = geodesy.EnuFrame(TWO_ARM["lat"], TWO_ARM["lon"], 0.0)
    roads_list = []
    for s in TWO_ARM["segments"]:
        enu = np.asarray(s["enu"], np.float64)
        la, lo, _ = frame.enu_to_geodetic(enu[:, 0], enu[:, 1], 0.0)
        spec = roads.Spec(s["width"], "paved", True, s["cls"], s["oneway"], 2.5, s["dir"])
        roads_list.append((s["fid"], spec, np.c_[enu, np.zeros(len(enu))], float(np.mean(lo))))
    node = TWO_ARM["node"]
    la, lo, _ = frame.enu_to_geodetic(np.array([node["enu"][0]]), np.array([node["enu"][1]]), 0.0)
    mapped = [{"class": node["class"], "subtype": node["subtype"], "id": node["id"],
               "ll": [float(lo[0]), float(la[0])], "tags": node["tags"]}]
    return roads_list, mapped, frame


def two_arm_arms(roads_list):
    return next(a for a in furniture._arms(roads_list).values() if len(a) == 2)


def two_arm_priority(frame, mapped):
    got = secrossings.nodes(frame, [infra_of({"nodes": mapped})])
    return None if got is None else got["priority"]


class MappedStopSmallJunctionTest(unittest.TestCase):
    """A mapped stop on a two-arm junction is not dropped: the class rule leaves it empty and both the
    props' gate and the AI's gate skip a junction under three arms unless the map signs it."""

    def test_the_class_rule_leaves_a_two_arm_junction_empty(self):
        roads_list, _mapped, _frame = two_arm_setup()
        arms = two_arm_arms(roads_list)
        self.assertEqual(len(arms), 2, "the fixture is a junction of exactly two arms")
        self.assertEqual(furniture.junction_controls(arms, 0, signals=np.zeros((0, 2)), country="US", priority=None),
                         [], "two tertiary arms, no class sign and no map: nothing")

    def test_a_mapped_two_arm_junction_gets_the_control(self):
        roads_list, mapped, frame = two_arm_setup()
        arms = two_arm_arms(roads_list)
        got = [(a[0], w) for a, w in furniture.junction_controls(
            arms, 0, signals=np.zeros((0, 2)), country="US", priority=two_arm_priority(frame, mapped))]
        self.assertEqual(got, [("two_east", furniture.G_STOP)], "the map's stop, on its arm")

    def test_the_prop_stands_at_a_mapped_two_arm_junction(self):
        roads_list, mapped, frame = two_arm_setup()
        box = (-300.0, -300.0, 300.0, 300.0)
        rows = furniture.junction_props(roads_list, box, signals=np.zeros((0, 2)), country="US",
                                        priority=two_arm_priority(frame, mapped))
        self.assertEqual([r[0] for r in rows], [furniture.G_STOP],
                         "the prop gate (len(arms) < 3) lets the mapped two-arm junction through")
        self.assertEqual(furniture.junction_props(roads_list, box, signals=np.zeros((0, 2)), country="US",
                                                  priority=None), [],
                         "and drops it without the map's sign, as today")

    def test_the_lights_of_a_crossing_near_it_are_not_its_own(self):
        """A street split 20 m before a crossing with lights, a mapped stop on it: the stop alone, no signal boom or AI
        signal where there is no junction."""
        roads_list, mapped, frame = two_arm_setup()
        lights, pri = np.array([[-20.0, 0.0]]), two_arm_priority(frame, mapped)
        rows = furniture.junction_props(roads_list, (-300.0, -300.0, 300.0, 300.0), signals=lights, country="US",
                                        priority=pri)
        self.assertEqual([r[0] for r in rows], [furniture.G_STOP])
        nav = [(a[0], a[1], a[2], a[3], not a[4], a[5]) for a in two_arm_arms(roads_list)]
        nodes, approaches = {"cJ": [0.0, 0.0, 0.0, 4]}, {}
        for i, a in enumerate(nav):
            nodes[f"n{i}"] = [float(a[2][0] * 40.0), float(a[2][1] * 40.0), 0.0, 2]
            approaches[("cJ", a[0], bool(a[4]))] = (f"n{i}", True)
        out = navgraph._signals({"cJ": nav}, approaches, nodes, signals=lights, country="US", priority=pri)
        self.assertEqual([(s["kind"], len(s["app"])) for s in out], [("stop", 1)])

    def test_the_ai_places_the_stop_at_a_mapped_two_arm_junction(self):
        """navgraph._signals (the AI's stop controllers); its arms carry navgraph's own convention (a[4]: at the road's
        end), the reverse of furniture._arms' (at its start), so the fixture flips it as the reported-junction test."""
        roads_list, mapped, frame = two_arm_setup()
        arms = two_arm_arms(roads_list)
        nav = [(a[0], a[1], a[2], a[3], not a[4], a[5]) for a in arms]
        names = {a[0]: f"n{i}" for i, a in enumerate(nav)}
        nodes = {"cJ": [0.0, 0.0, 0.0, 4]}
        approaches = {}
        for a in nav:
            nb = names[a[0]]
            nodes[nb] = [float(a[3][0] + a[2][0] * 40.0), float(a[3][1] + a[2][1] * 40.0), 0.0, 2]
            approaches[("cJ", a[0], bool(a[4]))] = (nb, True)
        out = navgraph._signals({"cJ": nav}, approaches, nodes, signals=np.zeros((0, 2)), country="US",
                                priority=two_arm_priority(frame, mapped))
        self.assertEqual([s["kind"] for s in out], ["stop"],
                         "the AI gate (len(a) < 3) lets the mapped two-arm junction through")
        self.assertEqual([ap[0] for ap in out[0]["app"]], [names["two_east"]],
                         "the AI's stop is on the mapped arm's approach, and only there")


class MappedGiveWayAiTest(unittest.TestCase):
    """A mapped US give-way node drives the AI's yielding by edge priority, not only standing a prop.
    navgraph._signals records the junction in its mapped_yields accumulator, and navgraph._mapped_give_way steps the
    giving-way approach's incoming edge below the junction's other arms (as the German 205): the stock AI gives way on
    an incoming edge of lower drivability than another at the node."""

    ARMS = (("w", (-1.0, 0.0)), ("e", (1.0, 0.0)), ("n", (0.0, 1.0)), ("s", (0.0, -1.0)))

    def _ai(self, giving="n", stop=False, country="US", signals=(), ring=None):
        """A four-arm US junction in navgraph's convention, all secondary, the giving arm mapped; returns
        (nav arms, approaches, the junction's edges, the mapped_yields accumulator, navgraph._signals' output)."""
        sp = roads.Spec(10.0, "paved", True, "secondary", False, 2.5, 0)
        nav, nodes, approaches, edges = [], {"cJ": [0.0, 0.0, 0.0, 4]}, {}, []
        for i, (fid, (ux, uy)) in enumerate(self.ARMS):
            u = np.array([ux, uy])
            nav.append((fid, sp, u, np.array([0.0, 0.0, 0.0]), 0, 100.0))
            nb = f"n{i}"
            nodes[nb] = [float(ux * 40.0), float(uy * 40.0), 0.0, 2]
            approaches[("cJ", fid, 0)] = (nb, True)
            edges.append([nb, "cJ", 1, 1, 1, 11.11, 1.0, 3.0])
        ux, uy = dict(self.ARMS)[giving]
        prio = np.array([[ux * 10.0, uy * 10.0, 1.0 if stop else 0.0]])      # 1: a stop, 0: a give-way
        acc = []
        out = navgraph._signals({"cJ": nav}, approaches, nodes, signals=np.array(signals, np.float64).reshape(-1, 2),
                                country=country, priority=prio, mapped_yields=acc, ring=ring)
        return nav, approaches, edges, acc, out

    def test_the_mapped_give_way_is_recorded_and_is_not_a_stop_controller(self):
        _nav, _approaches, _edges, acc, out = self._ai()
        self.assertEqual(out, [], "a give-way stands no stop controller, as before")
        self.assertEqual(len(acc), 1, "the junction is recorded for _mapped_give_way")
        name, _arms, give = acc[0]
        self.assertEqual(name, "cJ")
        self.assertEqual([a[0] for a in give], ["n"], "the mapped give-way arm only")

    def test_the_give_way_approach_edge_comes_in_below_the_others(self):
        _nav, approaches, edges, acc, _out = self._ai()
        navgraph._mapped_give_way(edges, approaches, acc)
        got = {(e[1] if e[0] == "cJ" else e[0]): e[6] for e in edges if "cJ" in e[:2]}
        self.assertEqual(sorted(got.values()), [0.98, 1.0, 1.0, 1.0],
                         "one approach a step below the rest (DE_YIELD_STEP)")
        low = [nm for nm, v in got.items() if v < 1.0]
        self.assertEqual(low, ["n2"], "the map's give-way approach is the north arm's")

    def test_without_the_mapped_give_way_no_approach_is_stepped(self):
        _nav, approaches, edges, acc, _out = self._ai()
        acc.clear()                     # as if the map signed nothing here
        before = [e[6] for e in edges]
        navgraph._mapped_give_way(edges, approaches, acc)
        self.assertEqual([e[6] for e in edges], before)

    def test_a_give_way_under_traffic_lights_steps_nothing(self):
        """A slip lane's give-way node beside the arm of a signalled junction: the lights decide, no sign stands there."""
        _nav, _approaches, _edges, acc, out = self._ai(signals=[(0.0, 0.0)])
        self.assertEqual([s["kind"] for s in out], ["signal"])
        self.assertEqual(acc, [])

    def test_a_give_way_at_a_roundabout_steps_nothing(self):
        """Its entries give way already (navgraph.ENTRY_DRIVABILITY), and its ring never does."""
        for giving in ("n", "w"):
            _nav, _approaches, _edges, acc, _out = self._ai(giving=giving, ring={"w", "e"})
            self.assertEqual(acc, [], giving)

    def test_neighbouring_give_ways_do_not_depend_on_their_order(self):
        """One junction's giving edge is the next one's reference: both steps are from the values before either."""
        sp = roads.Spec(10.0, "paved", True, "secondary", False, 2.5, 0)
        arm = lambda fid, start: (fid, sp, np.zeros(2), np.zeros(3), start, 100.0)      # noqa: E731
        a_arms, b_arms = [arm("m", True), arm("p", True)], [arm("m", False), arm("q", True)]
        approaches = {("cA", "m", 0): ("cB", True), ("cA", "p", 0): ("n1", True),
                      ("cB", "m", -1): ("cA", True), ("cB", "q", 0): ("n2", True)}
        rows = [("cA", a_arms, [a_arms[0]]), ("cB", b_arms, [b_arms[1]])]
        got = []
        for order in (rows, rows[::-1]):
            edges = [["cA", "cB", 0, 1, 1, 11.11, 1.0, 3.0], ["n1", "cA", 0, 1, 1, 11.11, 1.0, 3.0],
                     ["n2", "cB", 0, 1, 1, 11.11, 1.0, 3.0]]
            navgraph._mapped_give_way(edges, approaches, order)
            got.append([e[6] for e in edges])
        self.assertEqual(got, [[0.98, 1.0, 0.98]] * 2)

    def test_a_stop_node_is_not_a_give_way(self):
        """A mapped highway=stop is an AI stop controller, not an edge step; the accumulator stays empty."""
        _nav, _approaches, _edges, acc, out = self._ai(stop=True)
        self.assertEqual([s["kind"] for s in out], ["stop"])
        self.assertEqual(acc, [])

    def test_the_nordics_keep_their_own_rule(self):
        """Country scope: a mapped give-way is the US's alone; elsewhere the accumulator is empty."""
        _nav, _approaches, _edges, acc, _out = self._ai(country="SE")
        self.assertEqual(acc, [])


RULE_FRAME = geodesy.EnuFrame(41.7724, -88.1410, 0.0)       # a fixed frame for the synthetic rule scenes


def _rule_arm(fid, cls, u, start, oneway=False, direction=0, width=7.0, urban=True, length=100.0):
    """A road segment with one end at the frame origin: start=True has the junction at the segment's own first point,
    start=False at its last, so the arm's own OSM way direction (furniture._arms' start) is the one named here."""
    u = np.asarray(u, np.float64)
    near, far = np.array([0.0, 0.0]), u * length
    pts = np.array([near, far]) if start else np.array([far, near])
    spec = roads.Spec(width, "paved", urban, cls, oneway, 2.5, direction)
    return (fid, spec, np.c_[pts, np.zeros(2)], 0.0)


def _rule_ll(enu):
    la, lo, _ = RULE_FRAME.enu_to_geodetic(np.array([float(enu[0])]), np.array([float(enu[1])]), 0.0)
    return [float(lo[0]), float(la[0])]


_rule_seq = [0]


def _rule_node(enu, cls="stop", tags=None):
    _rule_seq[0] += 1
    return {"class": cls, "subtype": "transportation", "id": "rule-%d" % _rule_seq[0],
            "ll": _rule_ll(enu), "tags": tags or {}}


def _rule_scene(arms, nodes, urban=True):
    """(roads list, the junction's arms, the mapped nodes' priority rows) of a synthetic scene at the frame origin."""
    roads_list = []
    for s in arms:
        s = dict(s)
        s.setdefault("urban", urban)
        roads_list.append(_rule_arm(**s))
    pri = secrossings.nodes(RULE_FRAME, [infra_of({"nodes": [_rule_node(**n) for n in nodes]})])["priority"]
    junctions = furniture._arms(roads_list)
    arms_j = min((v for v in junctions.values() if len(v) == len(arms)),
                 key=lambda v: sum(float(np.hypot(*x[3][:2])) for x in v))   # the junction at the frame origin
    return roads_list, arms_j, pri


# a four-arm cross: a secondary road (east / west) crossing a residential street (north / south)
CROSS = (dict(fid="e", cls="secondary", u=(1.0, 0.0), start=False),
         dict(fid="w", cls="secondary", u=(-1.0, 0.0), start=True),
         dict(fid="n", cls="residential", u=(0.0, 1.0), start=True),
         dict(fid="s", cls="residential", u=(0.0, -1.0), start=False))


class MappedNodeArmRulesTest(unittest.TestCase):
    """The mapped-node rules, in isolation (furniture._mapped_node_controls / mapped_priority_arms): a node at the
    junction takes its arms from its own tags, the direction tag picks the travel direction it governs, and the class
    rule's own signs stand only where the class rule admits the junction by itself. These are the rules the real-data
    fixtures above and the scale check (tools/mapped_stops_scale.py) assert too. A stop with no stop tag stops every
    incoming arm, as stop=all (OSM's single-node way to map an all-way stop)."""

    def test_a_junction_stop_all_stops_every_incoming_arm(self):
        _rl, arms, pri = _rule_scene(CROSS, [dict(enu=(0.0, 0.0), tags={"highway": "stop", "stop": "all"})])
        got = [(a[0], w) for a, w in furniture.mapped_priority_arms(arms, pri, "US")]
        self.assertEqual(got, [(a[0], furniture.G_STOP) for a in arms])

    def test_a_junction_stop_minor_stops_only_the_minor_arms(self):
        _rl, arms, pri = _rule_scene(CROSS, [dict(enu=(0.0, 0.0), tags={"highway": "stop", "stop": "minor"})])
        got = [(a[0], w) for a, w in furniture.mapped_priority_arms(arms, pri, "US")]
        self.assertEqual(got, [("n", furniture.G_STOP), ("s", furniture.G_STOP)],
                         "the residential street only, not the secondary road")

    def test_a_junction_stop_with_no_stop_tag_stops_every_incoming_arm(self):
        # (OSM maps a 3-way all-way stop as one highway=stop node on the junction with no stop tag)
        _rl, arms, pri = _rule_scene(CROSS, [dict(enu=(0.0, 0.0), tags={"highway": "stop"})])
        got = [(a[0], w) for a, w in furniture.mapped_priority_arms(arms, pri, "US")]
        self.assertEqual(got, [(a[0], furniture.G_STOP) for a in arms],
                         "the same as stop=all: every incoming arm")

    def test_a_junction_give_way_yields_on_every_incoming_arm(self):
        _rl, arms, pri = _rule_scene(CROSS, [dict(enu=(0.0, 0.0), cls="give_way", tags={"highway": "give_way"})])
        got = [(a[0], w) for a, w in furniture.mapped_priority_arms(arms, pri, "US")]
        self.assertEqual(got, [(a[0], furniture.G_YIELD) for a in arms])

    def test_a_forward_node_stands_on_the_arm_whose_way_runs_into_the_junction(self):
        # the arm's own segment order names forward: it comes in with the arm the junction ends (start=False)
        for start, direction, present in ((False, "forward", True), (True, "forward", False),
                                          (True, "backward", True), (False, "backward", False),
                                          (False, None, True), (True, None, True)):
            with self.subTest(start=start, direction=direction):
                tags = {"highway": "stop"}
                if direction:
                    tags["direction"] = direction
                _rl, arms, pri = _rule_scene([dict(fid="a", cls="residential", u=(1.0, 0.0), start=start)],
                                           [dict(enu=(10.0, 0.0), tags=tags)])
                got = [(a[0], w) for a, w in furniture.mapped_priority_arms(arms, pri, "US")]
                self.assertEqual(got, [("a", furniture.G_STOP)] if present else [],
                                 "forward names the arm the way runs into; the other end is no approach here")

    def test_direction_both_stands_both_approaches_of_that_way(self):
        arms = [dict(fid="a", cls="residential", u=(1.0, 0.0), start=False),
                dict(fid="a2", cls="residential", u=(-1.0, 0.0), start=True),
                dict(fid="b", cls="secondary", u=(0.0, 1.0), start=True)]
        _rl, arms_j, pri = _rule_scene(arms, [dict(enu=(10.0, 0.0), tags={"highway": "stop", "direction": "both"})])
        got = sorted(a[0] for a, _w in furniture.mapped_priority_arms(arms_j, pri, "US"))
        self.assertEqual(got, ["a", "a2"], "the arm and its collinear opposite, not the cross street")

    def test_a_junction_direction_both_is_ignored_the_stop_tag_picks_the_arms(self):
        # A junction-classified node (within MAPPED_JUNCTION_M) with direction=both: both is ignored there, so the
        # stop tag alone picks the arms - with no stop tag, every incoming arm, the unrelated same-class arm "c" and
        # the secondary arm "d" included (a node at the junction lies on too little of any way for both to name one).
        arms = [dict(fid="a", cls="residential", u=(1.0, 0.0), start=False),
                dict(fid="a2", cls="residential", u=(-1.0, 0.0), start=True),
                dict(fid="c", cls="residential", u=(-0.5, 0.866), start=True),
                dict(fid="d", cls="secondary", u=(-0.5, -0.866), start=False)]
        _rl, arms_j, pri = _rule_scene(arms, [dict(enu=(0.5, 0.0), tags={"highway": "stop", "direction": "both"})])
        got = sorted(a[0] for a, _w in furniture.mapped_priority_arms(arms_j, pri, "US"))
        self.assertEqual(got, ["a", "a2", "c", "d"],
                         "both ignored at a junction node: the stop tag alone picks the arms (no tag: every one)")

    def test_a_mapped_only_junction_stands_the_mapped_signs_alone(self):
        node = dict(enu=(0.0, 6.0), tags={"highway": "stop", "stop": "minor"})     # on the north residential arm
        for urban, want in ((True, [("n", furniture.G_STOP), ("s", furniture.G_STOP)]),
                            (False, [("n", furniture.G_STOP)])):
            with self.subTest(urban=urban):
                _rl, arms, pri = _rule_scene(CROSS, [node], urban=urban)
                got = [(a[0], w) for a, w in furniture.junction_controls(
                    arms, 0, signals=np.zeros((0, 2)), country="US", priority=pri)]
                self.assertEqual(got, want,
                                 "in town the class rule keeps its other sign; out of town the mapped sign stands alone")

    def test_a_mapped_signal_still_wins_a_junction_stop_all(self):
        _rl, arms, pri = _rule_scene(CROSS, [dict(enu=(0.0, 0.0), tags={"highway": "stop", "stop": "all"})])
        sig = np.array([[0.5, 0.5]])
        got = furniture.junction_controls(arms, 0, signals=sig, country="US", priority=pri)
        self.assertEqual({w for _a, w in got}, {furniture.G_SIGNAL})
        self.assertNotIn(furniture.G_STOP, [w for _a, w in got])


class MappedStopSplitWayTest(unittest.TestCase):
    """A way split at its stop node (a vertex V of two arms): with no direction tag the sign is for the traffic on its way
    to the nearest junction, not for the traffic that has just left it (review of PR #1790). J, the crossing, is 25 m
    east of V (past the short link guard); the signs (junction_props) and the AI's stops (navgraph._signals) are the same."""

    @staticmethod
    def _road(fid, pts, cls="residential", oneway=False, direction=0):
        pts = np.asarray(pts, np.float64)
        return (fid, roads.Spec(7.0, "paved", True, cls, oneway, 2.5, direction), np.c_[pts, np.zeros(len(pts))], 0.0)

    def _scene(self, cross=(25.0,), drive=False):
        """The residential street along x, cut at V (0, 0) and wherever a cross street (its x) meets it."""
        xs = sorted([-200.0, 0.0, 200.0, *cross, *([-6.0] if drive else [])])
        out = [self._road(f"m{i}", [(a, 0.0), (b, 0.0)] if i % 2 else [(b, 0.0), (a, 0.0)])
               for i, (a, b) in enumerate(zip(xs, xs[1:]))]
        for x in cross:
            out += [self._road(f"n{x}", [(x, 0.0), (x, 90.0)], "secondary"),
                    self._road(f"s{x}", [(x, -90.0), (x, 0.0)], "secondary")]
        if drive:
            out.append(self._road("drive", [(-6.0, 0.0), (-6.0, 30.0)], "service"))
        return out

    def _both(self, roads_list, tags=None):
        """([x of the arm's far side of each stop at V] by the props' controls, the same by the AI's)."""
        pri = secrossings.nodes(RULE_FRAME, [infra_of({"nodes": [
            _rule_node(enu=(0.3, 0.0), tags={"highway": "stop", **(tags or {})})]})])["priority"]
        junctions = furniture._arms(roads_list)
        v = next(a for a in junctions.values() if len(a) == 2 and abs(a[0][3][0]) < 0.1)
        none = np.zeros((0, 2))
        signs = sorted(float(a[2][0]) for a, _w in furniture.junction_controls(
            v, 0, signals=none, country="US", priority=pri, stop_link=furniture._stop_link_check(junctions),
            toward=furniture._toward_check(junctions)))
        rows = [r for r in furniture.junction_props(roads_list, (-8.0, -300.0, 8.0, 300.0), signals=none, country="US",
                                                    priority=pri) if r[0] == furniture.G_STOP]
        self.assertEqual(len(rows), len(signs), "the signs that stand are the controls'")
        names = {k: "c%d" % i for i, k in enumerate(junctions)}
        nodes = {names[k]: [float(a[0][3][0]), float(a[0][3][1]), 0.0, 4] for k, a in junctions.items()}
        nav, approaches, way = {}, {}, {}
        for k, arms in junctions.items():
            nav[names[k]] = [(a[0], a[1], a[2], a[3], 0 if a[4] else -1, a[5]) for a in arms]
            for a in arms:
                nb = f"{names[k]}-{a[0]}"       # (the way's own point 20 m out)
                nodes[nb] = [float(a[3][0] + a[2][0] * 20.0), float(a[3][1] + a[2][1] * 20.0), 0.0, 4]
                approaches[(names[k], a[0], 0 if a[4] else -1)] = (nb, True)
                way[nb] = float(a[2][0])
        at_v = names[next(k for k, a in junctions.items() if a is v)]
        ai = sorted(way[ap[0]] for s in navgraph._signals(nav, approaches, nodes, signals=none, country="US",
                                                          priority=pri)
                    for ap in s["app"] if ap[0].startswith(at_v + "-"))
        return signs, ai

    def test_only_the_traffic_towards_the_junction_stops(self):
        for tags in ({}, {"stop": "all"}, {"stop": "minor"}):
            with self.subTest(tags=tags):
                self.assertEqual(self._both(self._scene(), tags), ([-1.0], [-1.0]))
        west = self._scene(cross=(-25.0,))
        self.assertEqual(self._both(west), ([1.0], [1.0]), "the junction on the other side")

    def test_the_nearer_of_two_junctions_and_a_driveway_is_none(self):
        self.assertEqual(self._both(self._scene(cross=(25.0, -45.0))), ([-1.0], [-1.0]))
        self.assertEqual(self._both(self._scene(drive=True)), ([-1.0], [-1.0]), "a driveway 6 m behind is passed by")

    def test_no_sign_where_it_cannot_be_told(self):
        self.assertEqual(self._both(self._scene(cross=(25.0, -25.0))), ([], []), "one as near each way")
        self.assertEqual(self._both(self._scene(cross=(150.0,))), ([], []), "no junction near")

    def test_a_junction_past_the_tiles_roads_is_never_the_wrong_way(self):
        whole = self._scene(cross=(25.0, -45.0))
        cut = [r for r in whole if float(r[2][:, 0].max()) <= 25.0 and r[0] not in ("n25.0", "s25.0")]
        self.assertEqual(self._both(cut), ([], []), "the street ends 25 m east: not told, not the junction 45 m west")

    def test_the_scale_check_has_the_same_rule(self):
        """tools/mapped_stops_scale.py's own copy of the rule names the same arm (without it, its expected answer had both
        approaches, and the right sign counted as one missing)."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("mapped_stops_scale_t", os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools", "mapped_stops_scale.py"))
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        for cross, want in (((25.0,), [-1.0]), ((-25.0,), [1.0]), ((25.0, -45.0), [-1.0]), ((25.0, -25.0), []),
                            ((150.0,), [])):
            for drive in (False, True):
                with self.subTest(cross=cross, drive=drive):
                    junctions = furniture._arms(self._scene(cross=cross, drive=drive))
                    v = next(a for a in junctions.values() if len(a) == 2 and abs(a[0][3][0]) < 0.1)
                    got, _geom = tool.expected_map(v, [("n", 0.3, 0.0, 1.0, 0, 0)], tool._short_link_check(junctions),
                                                   tool._toward_rule(junctions))
                    self.assertEqual([float(a[2][0]) for a in v if id(a) in got], want)
                    to = furniture._toward_check(junctions)(v)
                    self.assertEqual([] if to is None else [float(to[2][0])], want)

    def test_a_direction_tag_still_decides(self):
        roads_list = self._scene()
        both = self._both(roads_list, {"direction": "both"})
        self.assertEqual(both, ([-1.0, 1.0], [-1.0, 1.0]))
        got = [self._both(roads_list, {"direction": d}) for d in ("forward", "backward")]
        for signs, ai in got:
            self.assertEqual(signs, ai)

    def test_a_one_way_street_has_one_approach(self):
        ways = [self._road("a", [(-200.0, 0.0), (0.0, 0.0)], oneway=True, direction=1),
                self._road("b", [(0.0, 0.0), (200.0, 0.0)], oneway=True, direction=1)]
        self.assertEqual(self._both(ways)[0], [-1.0], "the one way in, with no junction near")


class MappedStopJunctionNodeTest(unittest.TestCase):
    """A junction node's arms do not depend on its exact position: a node is the junction's own within
    MAPPED_JUNCTION_M of it, and there the stop tag alone picks the arms (direction=both ignored), so moving the node
    10 cm in any of 16 directions around the centre stands the same arms. A node farther out belongs to the one arm it
    is closest to sideways, so a node 6 m up an arm that also lies beside a second arm signs only its own."""

    T = (dict(fid="e", cls="secondary", u=(1.0, 0.0), start=False),
         dict(fid="w", cls="secondary", u=(-1.0, 0.0), start=True),
         dict(fid="n", cls="residential", u=(0.0, 1.0), start=True))

    @staticmethod
    def _offsets16(radius=0.10):
        return [(radius * float(np.cos(np.deg2rad(k * 22.5))), radius * float(np.sin(np.deg2rad(k * 22.5))))
                for k in range(16)]

    def _stable_arms(self, shape, tags):
        """The arms of a junction node at 16 positions 10 cm around the centre: all equal, or the test fails."""
        want = None
        for dx, dy in self._offsets16():
            _rl, arms, pri = _rule_scene(shape, [dict(enu=(dx, dy), tags=tags)])
            got = tuple(sorted(a[0] for a, _w in furniture.mapped_priority_arms(arms, pri, "US")))
            if want is None:
                want = got
            else:
                self.assertEqual(got, want, "a 10 cm shift changed the arms: %r (tags %r)" % (got, tags))
        return want

    def test_a_crossing_junction_node_is_stable_under_a_10_cm_shift(self):
        self.assertEqual(self._stable_arms(CROSS, {"highway": "stop", "stop": "all"}), ("e", "n", "s", "w"))
        self.assertEqual(self._stable_arms(CROSS, {"highway": "stop"}), ("e", "n", "s", "w"))
        self.assertEqual(self._stable_arms(CROSS, {"highway": "stop", "stop": "all", "direction": "both"}),
                         ("e", "n", "s", "w"))
        self.assertEqual(self._stable_arms(CROSS, {"highway": "stop", "direction": "both"}), ("e", "n", "s", "w"))

    def test_a_t_junction_node_is_stable_under_a_10_cm_shift(self):
        self.assertEqual(self._stable_arms(self.T, {"highway": "stop", "stop": "all"}), ("e", "n", "w"))
        self.assertEqual(self._stable_arms(self.T, {"highway": "stop"}), ("e", "n", "w"))
        self.assertEqual(self._stable_arms(self.T, {"highway": "stop", "stop": "all", "direction": "both"}),
                         ("e", "n", "w"))
        self.assertEqual(self._stable_arms(self.T, {"highway": "stop", "direction": "both"}), ("e", "n", "w"))

    def test_a_node_up_one_arm_beside_a_second_arm_signs_only_its_own(self):
        # 6 m up the east residential arm, its box also inside the north-east arm's (30 degrees off): the node belongs
        # to the arm it is closest to sideways (east), not the junction, so it signs that arm alone.
        arms = [dict(fid="a", cls="residential", u=(1.0, 0.0), start=False),
                dict(fid="b", cls="residential", u=(0.8660254, 0.5), start=True)]
        _rl, arms_j, pri = _rule_scene(arms, [dict(enu=(6.0, 0.0), tags={"highway": "stop"})])
        got = [(a[0], w) for a, w in furniture.mapped_priority_arms(arms_j, pri, "US")]
        self.assertEqual(got, [("a", furniture.G_STOP)],
                         "only the arm the node lies closest to sideways, not the second arm beside it")


class MappedJunctionStopAiTest(unittest.TestCase):
    """The AI reads the same list as the props: a junction stop=all stands a stop controller on every incoming arm."""

    def test_a_junction_stop_all_stops_every_approach_in_the_ai(self):
        sp = roads.Spec(10.0, "paved", True, "secondary", False, 2.5, 0)
        nav, nodes, approaches = [], {"cJ": [0.0, 0.0, 0.0, 4]}, {}
        for i, (fid, u) in enumerate((("w", (-1.0, 0.0)), ("e", (1.0, 0.0)), ("n", (0.0, 1.0)), ("s", (0.0, -1.0)))):
            u = np.array(u)
            nav.append((fid, sp, u, np.array([0.0, 0.0, 0.0]), False, 100.0))   # (navgraph's own end flag fed to _signals)
            nodes[f"n{i}"] = [float(u[0] * 40.0), float(u[1] * 40.0), 0.0, 2]
            approaches[("cJ", fid, 0)] = (f"n{i}", True)
        pri = np.array([[0.0, 0.0, 1.0, 0.0, 1.0]])                             # the junction's stop=all node
        out = navgraph._signals({"cJ": nav}, approaches, nodes, signals=np.zeros((0, 2)), country="US", priority=pri)
        self.assertEqual([s["kind"] for s in out], ["stop"])
        self.assertEqual(len(out[0]["app"]), 4, "a stop on every incoming arm")

# A divided-road corner (Yorba Ranch Road, tertiary one-way carriageways, crossing a residential street; OpenStreetMap
# maps a highway=stop node on each carriageway junction with no stop tag, its single-node way to map an all-way stop).
# Real Overture data (release 2026-11-18.0, map cell 14/2832/6551, fetched 2026-12-19). The two carriageway junctions
# are joined by the short median link of the divided road (f830700c / a25e2350), which must get no sign: in game an
# extra, backwards sign stood in the median and the carriageways had no sign.
YORBA_VIA_VICENTE = json.loads(r"""{"lat":33.883803,"lon":-117.764334,"segments":[{"fid":"43cf3b3b-64a3-47b4-8c98-0fe9bebbd0df","cls":"residential","oneway":false,"dir":0,"width":7.2,"ll":[[-117.7636367,33.884231],[-117.7636489,33.8842064],[-117.7636736,33.8841573],[-117.7636866,33.8841332],[-117.7637009,33.88411],[-117.7637114,33.8840949],[-117.7637228,33.8840803],[-117.7637351,33.8840662],[-117.7637482,33.8840527],[-117.7637621,33.8840397],[-117.7637843,33.884021],[-117.7638077,33.8840033],[-117.7638321,33.8839866],[-117.7638574,33.8839707],[-117.7638834,33.8839557],[-117.7639104,33.8839411],[-117.7639443,33.8839244],[-117.763979,33.8839087],[-117.7640144,33.8838943],[-117.7640506,33.8838812],[-117.7640873,33.883869],[-117.7641337,33.883855],[-117.76419,33.8838394],[-117.7642566,33.8838224],[-117.7643147,33.8838082],[-117.7643341,33.8838035]]},{"fid":"72246a59-15df-4ab3-9268-eb7520f5ad86","cls":"tertiary","oneway":true,"dir":1,"width":4.0,"ll":[[-117.7644521,33.8837723],[-117.7644498,33.8837636],[-117.7644243,33.8836683],[-117.7644127,33.8836205],[-117.7644047,33.8835823],[-117.7643993,33.8835516],[-117.764396,33.8835264],[-117.7643935,33.8834969],[-117.7643926,33.8834672],[-117.7643933,33.8834376],[-117.7643953,33.8834101],[-117.7644,33.8833673],[-117.764405,33.8833332],[-117.7644097,33.8833078],[-117.7644154,33.8832826],[-117.7644224,33.8832576],[-117.7644308,33.8832329],[-117.76444,33.8832097],[-117.7644505,33.8831865],[-117.7644628,33.8831622],[-117.7644761,33.8831383],[-117.7644904,33.8831148],[-117.7645058,33.8830918],[-117.7645205,33.8830716],[-117.7645363,33.8830513],[-117.7645588,33.883025],[-117.7645825,33.8829995],[-117.7646074,33.8829747],[-117.7646414,33.8829431],[-117.7647131,33.8828791],[-117.7647203,33.8828727]]},{"fid":"a9661a5e-c803-48ba-9a3e-7cb973951f30","cls":"tertiary","oneway":true,"dir":1,"width":4.0,"ll":[[-117.7646399,33.8827925],[-117.7646325,33.8827985],[-117.7645738,33.8828461],[-117.7645391,33.8828758],[-117.7645129,33.8828999],[-117.764494,33.8829186],[-117.764476,33.8829379],[-117.7644587,33.8829576],[-117.7644369,33.8829846],[-117.7644162,33.8830125],[-117.76439,33.8830504],[-117.7643653,33.8830889],[-117.764342,33.8831279],[-117.7643244,33.8831598],[-117.7643125,33.8831838],[-117.7643018,33.8832083],[-117.7642925,33.8832332],[-117.7642847,33.8832584],[-117.7642781,33.883284],[-117.7642709,33.8833183],[-117.7642651,33.8833528],[-117.7642612,33.8833855],[-117.7642596,33.8834095],[-117.764259,33.8834336],[-117.7642595,33.8834576],[-117.7642616,33.8834897],[-117.7642661,33.8835304],[-117.764272,33.8835707],[-117.7642792,33.8836107],[-117.7642879,33.8836505],[-117.764298,33.8836901],[-117.7643096,33.8837295],[-117.7643283,33.8837866],[-117.7643312,33.883795],[-117.7643341,33.8838035]]},{"fid":"b94f7f57-e2a9-4b7d-8179-c9b31c09ab78","cls":"tertiary","oneway":true,"dir":1,"width":6.2,"ll":[[-117.7643341,33.8838035],[-117.7644084,33.8840809],[-117.7644449,33.8842184],[-117.7644556,33.8842629],[-117.7644614,33.8842927],[-117.7644648,33.8843152],[-117.7644677,33.8843453],[-117.7644694,33.8843806],[-117.7644706,33.884442],[-117.7644701,33.8844942],[-117.7644683,33.8845465],[-117.7644643,33.8846074],[-117.7644564,33.8846949],[-117.764453,33.8847299],[-117.7644521,33.8847387]]},{"fid":"b9572027-32f5-491d-ab37-cd61594c9afd","cls":"tertiary","oneway":true,"dir":1,"width":6.2,"ll":[[-117.7645808,33.884752],[-117.7645901,33.8846481],[-117.7645989,33.8845442],[-117.764602,33.8844952],[-117.7646031,33.8844568],[-117.7646029,33.8844185],[-117.7646011,33.8843802],[-117.7645979,33.8843419],[-117.7645926,33.884296],[-117.7645857,33.8842503],[-117.7645778,33.8842074],[-117.7645684,33.8841644],[-117.7645577,33.8841216],[-117.7645435,33.8840705],[-117.7645099,33.8839597],[-117.7645072,33.8839512],[-117.7644521,33.8837723]]},{"fid":"f830700c-452f-437a-9deb-d596a564dc42","cls":"residential","oneway":false,"dir":0,"width":7.2,"ll":[[-117.7643341,33.8838035],[-117.7644521,33.8837723]]}],"nodes":[{"class":"stop","subtype":"transportation","id":"2e826d13-3f08-3a58-8217-600303c02ef2","ll":[-117.7643328,33.8838013],"tags":{"highway":"stop"}},{"class":"stop","subtype":"transportation","id":"4b1fbb22-bfe3-33cf-9a62-7744f490d568","ll":[-117.7644538,33.8837704],"tags":{"highway":"stop"}}]}""")
YORBA_VIA_VICENTE2 = json.loads(r"""{"lat":33.886239,"lon":-117.764125,"segments":[{"fid":"0de56cfe-a148-4ef4-adb4-34015c1e91dc","cls":"tertiary","oneway":true,"dir":1,"width":6.2,"ll":[[-117.7639586,33.8899311],[-117.7640704,33.889777],[-117.7641593,33.8896538],[-117.7642011,33.8895941],[-117.7642364,33.8895413],[-117.7642653,33.8894955],[-117.7642882,33.8894569],[-117.7643097,33.8894176],[-117.7643297,33.8893779],[-117.7643523,33.8893294],[-117.7643889,33.8892457],[-117.7644238,33.8891629],[-117.7644453,33.8891084],[-117.7644624,33.8890613],[-117.7644781,33.8890139],[-117.7644924,33.8889662],[-117.7645053,33.8889182],[-117.7645168,33.8888699],[-117.764527,33.8888215],[-117.7645373,33.8887647],[-117.7645459,33.8887077],[-117.7645525,33.8886529],[-117.7645565,33.8886082],[-117.7645592,33.8885641],[-117.7645608,33.8885148],[-117.7645609,33.8884677],[-117.7645595,33.8884207],[-117.7645568,33.8883737],[-117.7645522,33.8883208],[-117.7645452,33.8882611],[-117.7645365,33.8882016],[-117.7645262,33.8881422],[-117.7645128,33.8880745],[-117.7644979,33.8880071],[-117.7644838,33.8879489],[-117.7644708,33.8879019],[-117.7644587,33.887863],[-117.7644453,33.8878245],[-117.7644307,33.8877862],[-117.7644116,33.8877406],[-117.7643911,33.8876955],[-117.7643659,33.8876433],[-117.7643119,33.8875373],[-117.7642992,33.8875127],[-117.7641979,33.8873158],[-117.7641478,33.8872172],[-117.7641356,33.8871924],[-117.7641096,33.8871375],[-117.764092,33.8870979],[-117.7640787,33.8870652],[-117.7640666,33.8870319],[-117.7640586,33.8870066],[-117.7640516,33.8869811],[-117.7640438,33.8869469],[-117.7640373,33.8869124],[-117.7640306,33.8868689],[-117.7640238,33.8868158],[-117.7640193,33.8867715],[-117.7640169,33.8867375],[-117.764016,33.8867034],[-117.7640165,33.8866779],[-117.764018,33.8866523],[-117.7640207,33.8866269],[-117.7640257,33.886593],[-117.7640335,33.8865528],[-117.7640442,33.8865074],[-117.7640583,33.8864542],[-117.764076,33.8863938],[-117.7641137,33.8862742],[-117.7641221,33.8862481],[-117.7641249,33.8862394]]},{"fid":"4905162c-50bc-4dcb-a226-87eb8d41a528","cls":"tertiary","oneway":true,"dir":1,"width":6.2,"ll":[[-117.7641249,33.8862394],[-117.7642158,33.885991],[-117.7642777,33.8858209],[-117.7643188,33.8857043],[-117.7643583,33.8855873],[-117.7643934,33.8854783],[-117.7644245,33.8853774],[-117.7644516,33.8852846],[-117.7644772,33.8851916],[-117.7645013,33.8850982],[-117.7645239,33.8850046],[-117.7645632,33.8848309],[-117.7645652,33.8848221],[-117.7645808,33.884752]]},{"fid":"6a3c2e30-fe24-49e2-83bc-8322cec73717","cls":"residential","oneway":false,"dir":0,"width":7.2,"ll":[[-117.7647793,33.8863819],[-117.7647702,33.8863801],[-117.764629,33.886352],[-117.7644962,33.886324],[-117.7643638,33.8862948],[-117.7641936,33.8862555],[-117.7641837,33.8862532],[-117.7641249,33.8862394]]},{"fid":"926bb0de-a98a-4466-a50d-4073231f2c81","cls":"tertiary","oneway":true,"dir":1,"width":6.2,"ll":[[-117.7644521,33.8847387],[-117.7644207,33.8848606],[-117.7643756,33.8850348],[-117.7643428,33.8851568],[-117.7643084,33.8852786],[-117.7642726,33.8854001],[-117.7642352,33.8855212],[-117.7641963,33.885642],[-117.76415,33.8857797],[-117.7641085,33.885901],[-117.7640015,33.8862127]]},{"fid":"a25e2350-f61b-4746-8b8f-c83f03c4949b","cls":"residential","oneway":false,"dir":0,"width":7.2,"ll":[[-117.7641249,33.8862394],[-117.7640015,33.8862127]]},{"fid":"efe05da4-cf84-4d54-a7f9-b6c3afa3f53d","cls":"tertiary","oneway":true,"dir":1,"width":6.2,"ll":[[-117.7640015,33.8862127],[-117.7639984,33.8862213],[-117.7639658,33.8863139],[-117.763946,33.8863742],[-117.7639301,33.8864273],[-117.7639175,33.8864746],[-117.7639077,33.8865171],[-117.7638994,33.8865597],[-117.7638942,33.886594],[-117.7638908,33.8866233],[-117.7638884,33.8866553],[-117.7638872,33.8866873],[-117.7638872,33.8867273],[-117.7638889,33.8867754],[-117.7638924,33.8868314],[-117.7638963,33.8868729],[-117.7639003,33.8869034],[-117.7639055,33.8869337],[-117.7639121,33.8869638],[-117.7639201,33.8869937],[-117.7639317,33.8870308],[-117.7639473,33.887075],[-117.7639672,33.8871261],[-117.7639921,33.8871856],[-117.764019,33.8872458],[-117.7640438,33.8872981],[-117.7640736,33.8873573],[-117.7641375,33.8874782],[-117.7641975,33.887592],[-117.7642343,33.8876645],[-117.7642697,33.8877376],[-117.7642949,33.8877929],[-117.7643137,33.8878376],[-117.7643281,33.8878753],[-117.7643412,33.8879133],[-117.7643531,33.8879517],[-117.7643658,33.8879979],[-117.7643772,33.8880445],[-117.7643888,33.8880984],[-117.7643981,33.8881486],[-117.7644058,33.888199],[-117.7644119,33.8882495],[-117.7644172,33.8883093],[-117.7644211,33.8883714],[-117.7644232,33.8884253],[-117.7644238,33.8884793],[-117.7644228,33.8885333],[-117.7644202,33.8885872],[-117.7644157,33.8886493],[-117.7644091,33.8887172],[-117.7644031,33.8887662],[-117.7643969,33.8888066],[-117.7643893,33.8888468],[-117.7643803,33.8888868],[-117.7643699,33.8889266],[-117.7643559,33.888974],[-117.7643379,33.8890291],[-117.7643185,33.8890839],[-117.7642948,33.889146],[-117.7642716,33.8892028],[-117.7642502,33.8892519],[-117.7642274,33.8893005],[-117.7642033,33.8893487],[-117.7641778,33.8893964],[-117.7641508,33.8894436],[-117.7641225,33.8894902],[-117.7640928,33.8895361],[-117.7640566,33.8895891],[-117.7639963,33.8896734],[-117.7639628,33.8897195],[-117.7638513,33.8898732]]}],"nodes":[{"class":"stop","subtype":"transportation","id":"47af8b8b-0f15-39c6-9d0a-1cc24057b927","ll":[-117.7641267,33.8862392],"tags":{"highway":"stop"}},{"class":"stop","subtype":"transportation","id":"ff8e6838-7a5e-3acc-a51d-e29529c2d139","ll":[-117.7640002,33.8862126],"tags":{"highway":"stop"}}]}""")
# the arms the map signs, together: the cross street and each carriageway of Yorba Ranch Road, never the median link
YORBA_VIA_VICENTE_ARMS = ("43cf3b3b-64a3-47b4-8c98-0fe9bebbd0df",     # the cross street (Via Vicente), heading in
                          "a9661a5e-c803-48ba-9a3e-7cb973951f30",     # Yorba Ranch Road, the northbound carriageway
                          "b9572027-32f5-491d-ab37-cd61594c9afd")     # Yorba Ranch Road, the southbound carriageway
YORBA_VIA_VICENTE2_ARMS = ("6a3c2e30-fe24-49e2-83bc-8322cec73717",    # the cross street
                           "0de56cfe-a148-4ef4-adb4-34015c1e91dc",    # a Yorba Ranch carriageway
                           "926bb0de-a98a-4466-a50d-4073231f2c81")    # the other Yorba Ranch carriageway
MEDIAN_LINKS = ("f830700c-452f-437a-9deb-d596a564dc42", "a25e2350-f61b-4746-8b8f-c83f03c4949b")


def ai_signals_for_spot(spot, priority):
    """navgraph._signals' output for every junction of the spot, with its arms in navgraph's own convention (a[4]: at
    the road's end, the reverse of furniture._arms') and one approach node per arm 40 m out. Returns (out, the fid by
    approach node)."""
    roads_list = roads_of(spot)
    junctions = furniture._arms(roads_list)
    nav_arms, nodes, approaches, fid_by = {}, {}, {}, {}
    for jn, arms in enumerate(junctions.values()):
        if len(arms) < 3:
            continue
        c = np.mean([[a[3][0], a[3][1]] for a in arms], axis=0)
        name = "c%d" % jn
        nodes[name] = [float(c[0]), float(c[1]), 0.0, 4]
        nav = [(a[0], a[1], a[2], a[3], not a[4], a[5]) for a in arms]
        nav_arms[name] = nav
        for a in nav:
            nb = "%s_%d" % (name, len(fid_by))
            fid_by[nb] = a[0]
            nodes[nb] = [float(a[3][0] + a[2][0] * 40.0), float(a[3][1] + a[2][1] * 40.0), 0.0, 2]
            approaches[(name, a[0], bool(a[4]))] = (nb, True)
    out = navgraph._signals(nav_arms, approaches, nodes, signals=np.zeros((0, 2)), country="US", priority=priority)
    return out, fid_by


def all_junction_controls(spot, priority, urban=True, country="US"):
    """[(fid, what)] the controls every junction of the spot stands (a divided road's two carriageway junctions
    included): the union over furniture._arms' junctions of three or more arms, sorted by fid."""
    roads_list = roads_of(spot, urban)
    junctions = furniture._arms(roads_list)
    stop_link = furniture._stop_link_check(junctions)
    out = []
    for k, arms in junctions.items():
        if len(arms) < 3:
            continue
        for a, what in furniture.junction_controls(arms, k, signals=np.zeros((0, 2)), country=country,
                                                   priority=priority, stop_link=stop_link):
            out.append((a[0], what))
    return sorted(out)


class MappedStopAllWayJunctionTest(unittest.TestCase):
    """On the two reported divided-road corners: a highway=stop node on the junction with no stop tag stops every
    incoming arm (an all-way stop, OSM's single-node mapping), and a junction node signs no arm of the short median
    link of a divided road. Together the two carriageway junctions stand exactly three stops - the cross street and
    each carriageway of Yorba Ranch Road - and none on the median link."""

    def test_the_reported_corners_get_exactly_three_stops_and_none_on_the_median_link(self):
        for name, spot, want in (("yorba-via-vicente", YORBA_VIA_VICENTE, YORBA_VIA_VICENTE_ARMS),
                                 ("yorba-via-vicente2", YORBA_VIA_VICENTE2, YORBA_VIA_VICENTE2_ARMS)):
            with self.subTest(name):
                got = all_junction_controls(spot, priority_of(spot))
                self.assertEqual(got, sorted((fid, furniture.G_STOP) for fid in want),
                                 "exactly the three all-way arms, no sign on the median link")
                self.assertFalse([fid for fid, _w in got if fid in MEDIAN_LINKS],
                                 "no sign on the short median link of the divided road")

    def test_the_ai_stands_no_stop_on_the_median_link(self):
        """The AI reads the same mapped list (navgraph._signals, the junction node's picks filtered by #1756's guard):
        a stop on the cross street and each Yorba Ranch carriageway, none on the median link."""
        out, fid_by = ai_signals_for_spot(YORBA_VIA_VICENTE, priority_of(YORBA_VIA_VICENTE))
        stops = sorted(fid_by[ap[0]] for s in out if s["kind"] == "stop" for ap in s["app"])
        self.assertEqual(stops, sorted(YORBA_VIA_VICENTE_ARMS), "the three all-way arms, not the median link")
        self.assertFalse([fid for fid in stops if fid in MEDIAN_LINKS], "no AI stop on the short median link")

    def test_the_class_rule_alone_signs_only_the_cross_street(self):
        """Without the map's nodes the class rule signs the minor cross street, not a Yorba Ranch carriageway (the
        missing sign); the short median link gets no class sign either (#1760's guard). The mapped nodes are what stand
        the three all-way signs."""
        got = all_junction_controls(YORBA_VIA_VICENTE, None)
        self.assertEqual(got, [(YORBA_VIA_VICENTE_ARMS[0], furniture.G_STOP)],
                         "the cross street only: no carriageway sign, no median-link sign")

    def test_a_junction_node_does_not_sign_the_short_median_link_of_a_divided_road(self):
        """The short-link guard, in isolation (furniture._stop_link_check through mapped_priority_arms): a divided
        road's two carriageway junctions joined by a short residential link, a highway=stop node on one of them with
        no stop tag. The link is a minor road meeting the higher-ranked carriageways again a few metres on, so the
        node signs the real arms and not the link (GitHub #1756's rule). Without the guard the link is signed too."""
        link_len = 11.0

        def seg(fid, cls, pts):
            pts = np.asarray(pts, np.float64)
            return (fid, roads.Spec(7.0, "paved", True, cls, False, 2.5, 0), np.c_[pts, np.zeros(len(pts))], 0.0)

        roads_list = [seg("an", "secondary", [(0.0, 0.0), (0.0, 100.0)]),
                      seg("as", "secondary", [(0.0, 0.0), (0.0, -100.0)]),
                      seg("bn", "secondary", [(link_len, 0.0), (link_len, 100.0)]),
                      seg("bs", "secondary", [(link_len, 0.0), (link_len, -100.0)]),
                      seg("link", "residential", [(0.0, 0.0), (link_len, 0.0)])]
        junctions = furniture._arms(roads_list)
        stop_link = furniture._stop_link_check(junctions)
        pri = np.array([[0.0, 0.0, 1.0, 0.0, 0.0]])       # a highway=stop node on junction A, no stop tag
        a_arms = next(v for v in junctions.values() if any(a[0] == "an" for a in v))
        got = sorted(a[0] for a, _w in furniture.mapped_priority_arms(a_arms, pri, "US", stop_link))
        self.assertEqual(got, ["an", "as"], "every incoming arm but the short median link")
        without = sorted(a[0] for a, _w in furniture.mapped_priority_arms(a_arms, pri, "US"))
        self.assertEqual(without, ["an", "as", "link"],
                         "without the guard the short link is signed too (the behaviour before the guard)")


class RoundaboutMappedStopTest(unittest.TestCase):
    """A roundabout's entries keep their give-way, except that in the US a mapped stop on an incoming arm that is not
    part of the ring stops there instead (the map's own sign); no sign ever stands on the ring's own arms, and outside
    the US nothing changes. The props (furniture.junction_controls) and the AI (navgraph._signals) read the same list."""

    @staticmethod
    def _arms():
        ring = roads.Spec(7.0, "paved", True, "primary", True, 2.5, 1)
        app = roads.Spec(9.0, "paved", True, "primary", False, 2.5, 0)
        u = lambda x, y: np.array([x, y], float)     # noqa: E731
        return [("r1", ring, u(0, 1), u(0, 0), False, 100.0),      # a ring arm
                ("r2", ring, u(0, -1), u(0, 0), True, 100.0),      # the other ring arm
                ("a", app, u(1, 0), u(0, 0), False, 100.0),        # an incoming entry (east)
                ("b", app, u(-1, 0), u(0, 0), True, 100.0)]        # an incoming entry (west)

    def _controls(self, priority, country="US"):
        return [(a[0], w) for a, w in furniture.junction_controls(
            self._arms(), 0, signals=np.zeros((0, 2)), country=country, ring={"r1", "r2"}, priority=priority)]

    def test_a_mapped_stop_on_an_entry_stops_there(self):
        pri = np.array([[10.0, 0.0, 1.0, 0.0, 0.0]])     # a highway=stop on the east incoming arm, 10 m out
        self.assertEqual(self._controls(pri), [("a", furniture.G_STOP), ("b", furniture.G_YIELD)],
                         "the map's stop on its entry; the other entry keeps its give-way and no ring arm is signed")

    def test_a_mapped_stop_on_a_ring_arm_stands_no_sign(self):
        pri = np.array([[0.0, 10.0, 1.0, 0.0, 0.0]])     # a highway=stop on the ring's own north arm
        self.assertEqual(self._controls(pri), [("a", furniture.G_YIELD), ("b", furniture.G_YIELD)],
                         "no sign on the ring's own arm; both entries give way")

    def test_outside_the_us_the_entries_still_give_way(self):
        pri = np.array([[10.0, 0.0, 1.0, 0.0, 0.0]])
        self.assertEqual(self._controls(pri, country="DE"), [("a", furniture.G_YIELD), ("b", furniture.G_YIELD)],
                         "the US mapped-stop rule does not stand outside the US")

    def test_the_ai_stops_on_the_same_entry(self):
        """navgraph._signals reads the same ring rule (its arms carry navgraph's own end flag, the reverse of
        furniture._arms'): a stop controller on the mapped entry, none on the ring's own arms."""
        nav = [(a[0], a[1], a[2], np.asarray(a[3][:2], np.float64), 0 if a[4] else 1, a[5])
               for a in self._arms()]
        names = {a[0]: "n%d" % i for i, a in enumerate(nav)}
        nodes, approaches = {"cJ": [0.0, 0.0, 0.0, 6]}, {}
        for a in nav:
            nodes[names[a[0]]] = [float(a[3][0] + a[2][0] * 40.0), float(a[3][1] + a[2][1] * 40.0), 0.0, 2]
            approaches[("cJ", a[0], a[4])] = (names[a[0]], True)
        out = navgraph._signals({"cJ": nav}, approaches, nodes, signals=np.zeros((0, 2)), country="US",
                                ring={"r1", "r2"}, priority=np.array([[10.0, 0.0, 1.0, 0.0, 0.0]]))
        self.assertEqual([s["kind"] for s in out], ["stop"])
        self.assertEqual([ap[0] for ap in out[0]["app"]], [names["a"]],
                         "the AI's stop is on the mapped entry's approach, and not on a ring arm")


class MappedPriorityReachTest(unittest.TestCase):
    """mapped_priority_arms cuts its rows to a box round the junctions (its speed fix) without changing the answer: a
    node far from the junction leaves the result alone, and a node at the outer edge of an arm's reach still counts.
    The east arm of CROSS is 100 m, so an approach reaches MAPPED_ARM_M (30 m) along it and, beside it, the smaller
    of half its width + 1 m (7 / 2 + 1 = 4.5 m) and MAPPED_SIDE_M (4 m)."""

    def _result(self, nodes):
        _rl, arms, pri = _rule_scene(CROSS, nodes)
        return arms, [(a[0], w) for a, w in furniture.mapped_priority_arms(arms, pri, "US")]

    def test_a_node_at_the_edge_of_the_reach_still_counts(self):
        for along, want in ((furniture.MAPPED_ARM_M, True), (furniture.MAPPED_ARM_M + 0.5, False)):
            with self.subTest(along=along):
                _arms, got = self._result([dict(enu=(along, 0.0), tags={"highway": "stop"})])
                self.assertEqual(got, [("e", furniture.G_STOP)] if want else [],
                                 "MAPPED_ARM_M along the arm is the edge of the reach")

    def test_a_node_at_the_side_of_the_reach_still_counts(self):
        for side, want in ((3.9, True), (4.1, False)):
            with self.subTest(side=side):
                _arms, got = self._result([dict(enu=(10.0, side), tags={"highway": "stop"})])
                self.assertEqual(got, [("e", furniture.G_STOP)] if want else [],
                                 "the smaller of half the arm's width + 1 m and MAPPED_SIDE_M is the edge of the reach")

    def test_far_nodes_do_not_change_the_result(self):
        _arms, base = self._result([dict(enu=(0.0, 0.0), tags={"highway": "stop", "stop": "minor"})])
        self.assertEqual(base, [("n", furniture.G_STOP), ("s", furniture.G_STOP)], "the class-minor arms")
        _rl, arms, pri = _rule_scene(CROSS, [dict(enu=(0.0, 0.0), tags={"highway": "stop", "stop": "minor"})])
        far = np.vstack([pri, [[500.0, 0.0, 1.0, 0.0, 0.0], [0.0, -500.0, 1.0, 0.0, 0.0],
                               [400.0, 400.0, 0.0, 0.0, 0.0], [-300.0, 250.0, 1.0, 0.0, 0.0]]])
        got = [(a[0], w) for a, w in furniture.mapped_priority_arms(arms, far, "US")]
        self.assertEqual(got, base, "nodes far from the junction leave the answer unchanged")


class MappedWideArmSideTest(unittest.TestCase):
    """A mapped stop 6.5 m to the side of a 16 m wide motorway arm is the side street's, not the motorway's: half
    the freeway's width + 1 m (16 / 2 + 1 = 9 m) is capped at MAPPED_SIDE_M (4 m), so the node stands no sign and no
    AI stop. The motorway is neither a major nor a minor class here, so the class rule stands nothing and the mapped
    node is the only possible source of a sign."""

    # a 16 m motorway (east) meeting two residential side streets (north and west) at the frame origin
    WIDE = (dict(fid="mw", cls="motorway", u=(1.0, 0.0), start=False, width=16.0),
            dict(fid="n", cls="residential", u=(0.0, 1.0), start=True),
            dict(fid="w", cls="residential", u=(-1.0, 0.0), start=True))

    def test_a_stop_65_m_off_a_wide_motorway_arm_gives_no_sign_or_ai_stop(self):
        _rl, arms, pri = _rule_scene(self.WIDE, [dict(enu=(10.0, 6.5), tags={"highway": "stop"})])
        self.assertEqual([(a[0], w) for a, w in furniture.mapped_priority_arms(arms, pri, "US")], [],
                         "6.5 m to the side of a 16 m arm is past MAPPED_SIDE_M: no mapped sign")
        got = [(a[0], w) for a, w in furniture.junction_controls(arms, 0, signals=np.zeros((0, 2)), country="US",
                                                                 priority=pri)]
        self.assertEqual(got, [], "the motorway arm gets no sign from the side street's mapped stop")
        nav = [(a[0], a[1], a[2], a[3], not a[4], a[5]) for a in arms]
        nodes, approaches = {"cJ": [0.0, 0.0, 0.0, 4]}, {}
        for i, a in enumerate(nav):
            nb = "n%d" % i
            nodes[nb] = [float(a[3][0] + a[2][0] * 40.0), float(a[3][1] + a[2][1] * 40.0), 0.0, 2]
            approaches[("cJ", a[0], bool(a[4]))] = (nb, True)
        out = navgraph._signals({"cJ": nav}, approaches, nodes, signals=np.zeros((0, 2)), country="US", priority=pri)
        self.assertEqual(out, [], "the AI stands no stop for the side street's mapped stop on the motorway arm")


if __name__ == "__main__":
    unittest.main()
