"""Indian houses: RCC-frame, flat-roofed, painted-plaster models (BNE_IN_HOUSES, default on).

A house-sized footprint inside India (the building's own position, not the tile's centre: `region_style` gives the
south_asia look to Pakistan, Nepal and Bangladesh too) gets `spec.in_house`, a dict of every per-house decision; the
mesh is drawn from it by server/indiahouse_mesh.py. Everything else keeps the stock model.

The shares are visual presets from photos of north-Indian towns, not measured housing statistics. OSM tags win over
the presets (height, num_floors, facade_colour, facade_material). All randomness is `b._hash01(spec.seed,
"in-house-v1", key)`, no set or dict order reaches the output.
"""
import functools
import math
import os

import re

import numpy as np
import dmath
import dnp

ON = os.environ.get("BNE_IN_HOUSES", "on").lower() not in {"off", "false", "0"}
VERSION = "in-houses-v7"
# (lat_min, lon_min, lat_max, lon_max): a quick reject before the border lookup (India with some margin)
BOX = (6.0, 68.0, 37.5, 97.5)
MATERIALS = tuple("bne_in_house_" + k for k in
                  ("plaster", "cement", "brick", "shutter", "terrace", "grill", "glass", "door", "tank", "concrete",
                   "tiles", "stone", "wood", "window"))
HOUSE_CLASSES = {"house", "detached", "dwelling_house", "semidetached_house", "semi", "bungalow", "terrace",
                 "residential", "apartments"}
UNTYPED = {"", "yes", "building"}
SHOP_CLASSES = {"retail", "commercial", "kiosk", "supermarket", "restaurant"}     # ground floor of rolling shutters
NONHOUSE_NAMES = frozenset((
    "school", "college", "university", "hospital", "clinic", "temple", "mandir", "masjid", "mosque", "gurudwara",
    "gurdwara", "church", "factory", "godown", "warehouse", "bank", "hotel", "office", "vidyalaya", "mahavidyalaya",
    "dharamshala", "dharamsala", "police", "station", "market", "mall", "stadium"))
NONHOUSE_SUBTYPES = frozenset(("civic", "education", "religious", "industrial", "medical", "transportation",
                               "agricultural", "outbuilding"))
_WORD = re.compile(r"[a-z]+")
PARAPET_M = .9              # the parapet wall above the roof slab
FLOOR_M = 3.0               # RCC storey height (10 ft)
PLINTH_M = .45              # the ground floor's level over the ground
AREA_MIN, AREA_MAX = 25., 600.
UNTYPED_AREA_MAX = 250.     # an untyped footprint is a house only when small
MAX_FLOORS, MAX_HEIGHT = 5, 18.
HOUSE_FLOORS = 4            # the most storeys a house gets from a guess (a mapped height or floor count is kept as mapped)
SLENDER_AREA = 100.         # m2: under this a guessed building is no taller than SLENDER_K times its narrow side
SLENDER_K = 2.2

# Distemper / emulsion pastels with their share: cream, white, peach, pink, mint, sky, yellow, grey, a few stronger.
PALETTE = (((.93, .88, .72), 18), ((.93, .93, .90), 14), ((.95, .76, .62), 10), ((.90, .70, .72), 9),
           ((.72, .87, .76), 8), ((.68, .82, .90), 10), ((.95, .86, .50), 9), ((.72, .72, .70), 12),
           ((.86, .62, .45), 5), ((.55, .72, .58), 5))
CEMENT = ((.70, .70, .68), (.64, .64, .62), (.76, .75, .72))
BRICK = ((1., 1., 1.), (.90, .86, .84), (1., .95, .90))   # the brick photo carries its red: tints only vary the burn
TRIM = ((.93, .93, .90), (.82, .82, .80))               # painted frame bands (plaster houses): white / light grey
CONCRETE = (.62, .61, .58)                              # bare RCC
FRAMES = ((.20, .17, .15), (.90, .90, .88), (.16, .24, .20), (.12, .12, .13))   # window frames
DOORS = ((.30, .18, .10), (.16, .30, .40), (.42, .12, .10), (.20, .30, .20))
SHUTTERS = ((.55, .56, .56), (.20, .34, .26), (.22, .32, .46), (.42, .20, .18))
GRILLS = ((.09, .09, .10), (.88, .88, .86), (.20, .17, .15))
TERRACES = ((.88, .86, .81), (.80, .80, .78), (.90, .86, .78))
TANKS = (.07, .07, .075)
FASCIA = ((.85, .20, .16), (.15, .35, .65), (.95, .80, .20), (.93, .93, .90), (.20, .50, .30), (.90, .50, .15))
PALETTE2 = ((.55, .20, .22), (.16, .38, .52), (.22, .45, .30), (.92, .78, .25), (.86, .86, .82), (.42, .27, .20),
            (.62, .28, .50), (.88, .45, .20))                  # the second tone: trim and bands against the wall
MODERN = (((.94, .94, .93), 5), ((.82, .83, .84), 3), ((.70, .71, .72), 1))     # white and greys
MODERN_ACCENT = (.16, .17, .19)
TILES = ((1., 1., 1.), (.96, .94, .92), (.92, .90, .88))      # near white: the photo carries its colour
# Shop houses (a shopfront ground floor: rolling-shutter bays, now and then a glass showroom bay, a painted fascia)
MAIN_ROADS = {"primary", "secondary", "tertiary"}               # (and their _link): the market streets of a town
MINOR_ROADS = {"unclassified", "residential", "living_street"}  # (a dense colony's lanes: some shops among the houses)
SHOP_NEAR_M = 25.           # the front wall's middle this close to the road's centreline
YARD_MIN_M = 6.             # the front wall this far from the road's edge: a yard
YARD_T0_M, YARD_CELL_M, YARD_CELLS_MAX = .35, 2., 6     # yard_ground: the lawn starts this far from the wall, its cells
TREE_ROAD_M = 3.            # a yard tree's trunk this far from the road's edge at least (a compound wall, a footway)
DENSE_RADIUS_M, DENSE_MAIN, DENSE_MINOR = 35., 6, 8     # buildings within the radius that make a place built-up


# Every look decision of a house, per region (name -> profile). Only indo_gangetic (Uttar Pradesh, Delhi, Haryana,
# Bihar) is tuned so far. `families`: weights by town-size tier. `roofs` exists for the regions that will have pitched
# roofs (flat only for now). The tier is `tier_of`.
REGIONS = {
    "indo_gangetic": dict(
        families={"town": (("plain", 30), ("decorated", 55), ("kothi", 10), ("modern", 5)),
                  "metro": (("plain", 20), ("decorated", 30), ("kothi", 15), ("modern", 35))},
        kinds=(("plaster", 72), ("cement", 14), ("brick", 14)),
        palette=PALETTE, palette2=PALETTE2, modern=MODERN, trim=TRIM, cement=CEMENT, brick=BRICK,
        terraces=TERRACES, tiles=TILES, roofs=(("flat", 100),),
        shop=dict(main=.80, main_rural=.35, trunk_urban=.50, minor=.20),
        mumty=(.30, .65, .85, .90, .90), tank=.85, tank_on_mumty=.65, balcony=.55, grills=.85, stubs=.25,
        metro=dict(radii=((1, 30000.), (3, 20000.), (5, 10000.)))),
}


def region_of(lat, lon):
    """The look profile of a place (a key of REGIONS). India is one profile for now; a state band file (the
    house_regions / countrybounds.BandIndex approach France uses) will map states to profiles later. This is the only
    place a region is chosen."""
    return "indo_gangetic"


@functools.lru_cache(maxsize=8192)
def _tier(la, lo, radii):
    import settlements
    idx = settlements.load_index()
    if idx is None:
        return "town"
    la_r = math.radians(la)
    h = dnp.sq(dnp.sin((idx.lat - la_r) / 2.0)) + dmath.cos(la_r) * dnp.cos(idx.lat) * dnp.sq(dnp.sin((idx.lon - math.radians(lo)) / 2.0))
    for max_rank, near_m in radii:
        near = (h <= dnp.sq(dnp.sin(near_m / settlements.EARTH_R_M / 2.0))) & (idx.rank <= max_rank)
        if bool(near.any()):
            return "metro"
    return "town"


def tier_of(lat, lon, profile):
    """"metro" (tier-1 and tier-2 cities) or "town". The bundled Natural Earth gazetteer (settlements) carries a
    scalerank and no population, so: metro when ANY of its places within the radius of a rank band has that scalerank
    or lower: rank <= 5 within 10 km, <= 3 within 20 km, <= 1 within 30 km (a metropolis's satellite cities). Cached
    per 0.01 degree cell."""
    return _tier(round(float(lat), 2), round(float(lon), 2), tuple(profile["metro"]["radii"]))


def _number(value):
    try:
        return float(value) if math.isfinite(float(value)) else None
    except (ValueError, TypeError):
        return None


def in_box(lat, lon):
    """The point is inside BOX (the cheap reject before the border lookup)."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    return BOX[0] <= lat <= BOX[2] and BOX[1] <= lon <= BOX[3]


def in_india(lat, lon):
    """The point is inside India's border (BOX first, then the bundled border bands). Unknown (no border data) is no."""
    if not in_box(lat, lon):
        return False
    import germany              # (a lookup that fails: no, and the build is not kept, as buildings._in_india)
    return germany.code_at(lat, lon) == "IN"


def ring_margin(frame, box, margin):
    """near_rings' margin for the tile box: in India at least DENSE_RADIUS_M + 2, so the shop and yard density counts
    every building of that radius whichever path built the tile (blockworker, earthd). Elsewhere margin unchanged."""
    if not ON:
        return margin
    lat, lon, _ = frame.enu_to_geodetic((box[0] + box[2]) / 2, (box[1] + box[3]) / 2, 0.)
    return max(margin, DENSE_RADIUS_M + 2.) if in_india(lat, lon) else margin


def touched_edges(ring, others, tol=.6):
    """Indices of the ring's edges a neighbouring ring touches (a vertex of it within tol of the edge, or the
    edge's middle within tol of one of its walls): the party walls of row houses."""
    import numpy as np
    import dnp
    ring = np.asarray(ring, np.float64)[:, :2]
    a, e = ring, np.roll(ring, -1, 0) - ring
    length = np.sqrt((e * e).sum(1))
    hit = []
    for i in range(len(ring)):
        if length[i] < .5:
            continue
        u = e[i] / length[i]
        n = np.array([-u[1], u[0]])
        for o in others:
            o = np.asarray(o, np.float64)[:, :2]
            oe = np.roll(o, -1, 0) - o
            ol = np.sqrt((oe * oe).sum(1))
            for j in range(len(o)):
                if ol[j] < .5 or abs(float(dnp.dot(oe[j] / ol[j], n))) > .2:
                    continue                    # (only a wall running along this one touches it)
                p, q = o[j] - a[i], o[j] + oe[j] - a[i]
                if abs(float(dnp.dot(p, n))) > tol or abs(float(dnp.dot(q, n))) > tol:
                    continue
                s0, s1 = sorted((float(dnp.dot(p, u)), float(dnp.dot(q, u))))
                if min(s1, length[i]) - max(s0, 0.) > 1.:
                    hit.append(i)
                    break
            else:
                continue
            break
    return tuple(hit)


def remap_edges(ring, old_ring, edges, tol=.35, parallel=.17):
    """Indices of ring's edges that lie along one of old_ring's edges listed in edges (both ends within tol of that old
    segment, the directions within `parallel` (a sine) of each other): a party wall that survives a cut keeps its
    place under the new indices; an edge the cut made lies along none of them. edges None stays None."""
    if edges is None:
        return None
    ring, old = np.asarray(ring, np.float64)[:, :2], np.asarray(old_ring, np.float64)[:, :2]
    segs = [(old[i], old[(i + 1) % len(old)]) for i in edges if 0 <= i < len(old)]
    hit = []
    for i in range(len(ring)):
        p, q = ring[i], ring[(i + 1) % len(ring)]
        e = q - p
        le = float(dnp.hypot(*e))
        if le < .05:
            continue
        for u0, u1 in segs:
            w = u1 - u0
            lw = float(dnp.hypot(*w))
            if lw < .05 or abs(float(e[0] * w[1] - e[1] * w[0])) / (le * lw) > parallel:
                continue
            if all(float(dnp.hypot(*(x - (u0 + w * min(max(float(dnp.dot(x - u0, w)) / (lw * lw), 0.), 1.))))) <= tol
                   for x in (p, q)):
                hit.append(i)
                break
    return tuple(hit)


def recut(spec, old_ring):
    """road_clearance cut spec's ring (old_ring: the one it had): the house's ring-bound decisions follow the new one.
    spec.in_house is replaced by a copy (the dict may be shared with another spec): shared_edges (indices of the old
    ring) become the new ring's edges along an old party wall (remap_edges; an edge the cut made is never one; None
    stays None), the mumty and the tank are checked against the new ring (roof_spots) and "front" / "yard" (the wall
    doors() chose, its yard) are dropped, doors() makes them again."""
    st = spec.in_house
    if not st:
        return
    st = dict(st)
    st["shared_edges"] = remap_edges(spec.ring, old_ring, st.get("shared_edges"))
    for key in ("front", "yard", "yard_z", "trees"):
        st.pop(key, None)
    st["mumty"], st["tank"] = roof_spots(spec.ring, spec.seed, st["floors"], REGIONS[st["profile"]], (st["mumty"], st["tank"]))
    spec.in_house = st


def mapped_height(attrs):
    """The footprint's height only when a person mapped it (OSM's height tag): a machine-learned footprint's height
    (Microsoft, Google: a footprint average, 25 m on a 6 m wide town house) is not one, and is read as no height."""
    from buildings import ML_HEIGHT_SOURCES
    if str(attrs.get("height_src") or "") in ML_HEIGHT_SOURCES:
        return None
    return _number(attrs.get("height"))


def cap_floors(floors, area, min_width):
    """A guessed storey count kept to what a house of this footprint has: HOUSE_FLOORS at most, and on a small
    footprint a height of at most SLENDER_K times its narrow side (a 5 m wide house is no 8-storey tower)."""
    floors = min(floors, HOUSE_FLOORS)
    if area < SLENDER_AREA:
        floors = min(floors, int((SLENDER_K * min_width - PLINTH_M) / FLOOR_M))
    return max(1, floors)


def named_nonhouse(attrs):
    """A building named or typed as something else than a house: whole words only (a 'Bankim Nagar' house stays one)."""
    words = _WORD.findall(str(attrs.get("name") or "").lower())
    if any(w in NONHOUSE_NAMES for w in words):
        return True
    return str(attrs.get("subtype") or "").lower() in NONHOUSE_SUBTYPES or \
        str(attrs.get("amenity") or "").lower() in NONHOUSE_NAMES


def house_candidate(attrs, area):
    """The cheap class, area and name test eligible() starts with: the footprints the house generator may take (the
    height rules for them apply to no other building)."""
    cls = str(attrs.get("class") or "").lower()
    if cls not in HOUSE_CLASSES | UNTYPED | SHOP_CLASSES or named_nonhouse(attrs):
        return False
    return AREA_MIN <= area <= (UNTYPED_AREA_MAX if cls in UNTYPED else AREA_MAX)


def eligible(spec, attrs):
    """A house-shaped footprint the Indian model may replace (cheap tests only; the border test comes after)."""
    import buildings as b
    cls = str(attrs.get("class") or "").lower()
    if cls not in HOUSE_CLASSES | UNTYPED | SHOP_CLASSES or attrs.get("_in_part") or attrs.get("building_height"):
        return False
    if attrs.get("_retail_front"):
        return False                    # (the Storefronts setting's one-floor shop front: buildings._retail_frontages)
    if attrs.get("_holes"):
        return False                    # (a courtyard: the flat roof is drawn solid)
    if named_nonhouse(attrs):
        return False
    if spec.steeple or spec.deck or (attrs.get("min_height") or 0) > .5 or spec.cls == "toll_booth":
        return False
    if str(attrs.get("roof_shape") or "").lower() not in {"", "flat"}:
        return False
    if str(attrs.get("facade_material") or "").lower() in {"glass", "metal", "steel", "aluminium", "copper"}:
        return False
    area = abs(b._area2(spec.ring)) / 2
    if not AREA_MIN <= area <= (UNTYPED_AREA_MAX if cls in UNTYPED else AREA_MAX):
        return False
    floors, height = _number(attrs.get("num_floors")), mapped_height(attrs)
    if (floors is not None and not 1 <= floors <= MAX_FLOORS + .5) or \
            (height is not None and not 3.2 <= height <= MAX_HEIGHT):
        return False
    _, _, hl, hw = b.oriented_box(spec.ring)
    return hw >= 1.8 and hl <= 40 and area / (4 * hl * hw) >= .72


def _weighted(value, table):
    value *= sum(w for _, w in table)
    for item, w in table:
        value -= w
        if value < 0:
            return item
    return table[-1][0]


def roof_spots(ring, seed, floors, prof, old=None):
    """(mumty, tank) of a house on its ring: the stair headroom's corner (su, sv) or None, and the tank (("mumty",),
    ("stand", su, sv) or None), picked with the house's own draws. old: the (mumty, tank) of the ring before a cut
    (recut): kept where it still fits, else picked again by the same rules (a tank that was wanted stays wanted)."""
    import buildings as b
    import francehouse_mesh
    h = lambda key: b._hash01(seed, "in-house-v1", key)
    c, u, hl, hw = francehouse_mesh.model_box(ring)
    v_ = (-u[1], u[0])

    def fits(su, sv, hx, hy):
        off_u, off_v = hl - .85 - hx, hw - .85 - hy
        if off_u < -.05 or off_v < -.05:
            return False
        cx, cy = c[0] + u[0] * su * off_u + v_[0] * sv * off_v, c[1] + u[1] * su * off_u + v_[1] * sv * off_v
        return all(b._inside(ring, (cx + u[0] * a * hx + v_[0] * d * hy, cy + u[1] * a * hx + v_[1] * d * hy))
                   for a in (-1, 1) for d in (-1, 1))

    corners = ((1, 1), (1, -1), (-1, 1), (-1, -1))
    first = int(h("corner") * 4) % 4
    order = corners[first:] + corners[:first]

    def centre(su, sv, hx, hy):
        return su * (hl - .85 - hx), sv * (hw - .85 - hy)

    def free(mumty, su, sv):            # the stand's deck (.72 half) clear of the mumty's box
        if mumty is None:
            return True
        (mx, my), (tx, ty) = centre(*mumty, 1.5, 1.35), centre(su, sv, .85, .85)
        return abs(mx - tx) >= 1.5 + .72 + .05 or abs(my - ty) >= 1.35 + .72 + .05

    room = hw >= 2.4 and hl >= 3.0
    mumty = None
    if old is None:
        wanted = room and h("mumty") < prof["mumty"][floors - 1]
    else:
        wanted = room and old[0] is not None
        if wanted and fits(*old[0], 1.5, 1.35):
            mumty = tuple(old[0])
            wanted = False
    if wanted:
        mumty = next(((su, sv) for su, sv in order if fits(su, sv, 1.5, 1.35)), None)
    tank = None
    if (h("tank") < prof["tank"]) if old is None else old[1] is not None:
        if old is not None and old[1][0] == "stand" and fits(*old[1][1:], .85, .85) and free(mumty, *old[1][1:]):
            tank = tuple(old[1])
        elif old is not None and old[1][0] == "mumty" and mumty is not None:
            tank = ("mumty",)
        elif mumty is not None and h("tank on mumty") < prof["tank_on_mumty"]:
            tank = ("mumty",)
        else:
            spot = next(((su, sv) for su, sv in order if fits(su, sv, .85, .85) and free(mumty, su, sv)), None)
            tank = ("stand",) + spot if spot is not None else ("mumty",) if mumty is not None else None
    return mumty, tank


def adapt(spec, attrs, lat, lon, neighbours=0):
    """spec with `in_house` set (and its floors, walls and flat roof to match), or the stock spec."""
    if not ON:
        return spec
    lat, lon = attrs.get("_in_location", (lat, lon))
    if not in_box(lat, lon) or not eligible(spec, attrs):
        return spec
    if not in_india(lat, lon):
        return spec
    import buildings as b
    cls = str(attrs.get("class") or "").lower()
    h = lambda key: b._hash01(spec.seed, "in-house-v1", key)
    pick = lambda values, key: values[min(int(h(key) * len(values)), len(values) - 1)]
    region = region_of(lat, lon)
    prof = REGIONS[region]
    tier = tier_of(lat, lon, prof)
    area = abs(b._area2(spec.ring)) / 2
    mapped_floors, height = _number(attrs.get("num_floors")), mapped_height(attrs)
    parapet, plinth = PARAPET_M, PLINTH_M
    if height is not None:
        # (the mapped height wins: the roof slab at height - parapet, floors fitted into it, 2.6 to 3.6 m each)
        if height < 4.4:
            parapet, plinth = .4, .2
        avail = height - parapet - plinth
        floors = int(round(mapped_floors)) if mapped_floors is not None else 0
        if not floors or not 2.6 <= avail / floors <= 3.6:
            floors = int(round(avail / FLOOR_M))
        floors = max(1, min(MAX_FLOORS, floors))
    elif mapped_floors is not None:
        floors = int(round(mapped_floors))
    else:
        v = h("floors")
        floors = (1 if v < .30 else 2 if v < .75 else 3) if area < 50 else \
                 (1 if v < .20 else 2 if v < .60 else 3 if v < .90 else 4) if area < 120 else \
                 (1 if v < .12 else 2 if v < .42 else 3 if v < .78 else 4 if v < .95 else 5)
        if cls == "apartments":
            floors = max(floors, 3)
        _, _, hl_, hw_ = b.oriented_box(spec.ring)
        floors = cap_floors(floors, area, 2 * min(hl_, hw_))
    floors = max(1, min(MAX_FLOORS, floors))
    top = height - parapet if height is not None else floors * FLOOR_M + plinth
    floor_h = (top - plinth) / floors
    # --- walls
    fm = str(attrs.get("facade_material") or "").lower()
    kind = _weighted(h("kind"), prof["kinds"])
    family = _weighted(h("family"), prof["families"][tier])
    if fm in {"brick", "bricks"}:
        kind = "brick"
    elif fm in {"concrete", "cement"}:
        kind = "cement"
    elif fm in {"plaster", "stucco", "render", "painted"}:
        kind = "plaster"
    shop = bool(spec.shop) or cls in SHOP_CLASSES
    if family == "kothi" and (area < 150 or shop):
        family = "decorated"                    # (a bungalow needs the plot; a shop house the street)
    if family == "modern" and kind != "plaster":
        family = "plain"
    color = pick(prof["cement"], "cement") if kind == "cement" else pick(prof["brick"], "brick") if kind == "brick" \
        else _weighted(h("modern wall"), prof["modern"]) if family == "modern" \
        else _weighted(h("wall"), prof["palette"])
    color = b.parse_color(attrs.get("facade_color")) or color
    accent = None
    if kind != "plaster":
        trim, trim_mat = CONCRETE, "bne_in_house_concrete"
    elif family == "modern":
        trim, trim_mat, accent = (.88, .88, .87), "bne_in_house_plaster", MODERN_ACCENT
    elif family == "decorated":                 # two-tone paint: trim and bands in a second colour
        trim, trim_mat = pick(prof["palette2"], "trim2"), "bne_in_house_plaster"
    else:   # the RCC bands painted: white or grey, or a lighter or darker shade of the wall
        v = h("tonal")
        trim = pick(prof["trim"], "trim") if v < .5 else tuple(min(1., c * 1.06) for c in color) if v < .75 \
            else tuple(c * .78 for c in color)
        trim_mat = "bne_in_house_plaster"
    wall = b.custom_look("bne_in_house_" + kind, tuple(round(float(c), 3) for c in color))
    # --- shared walls: the sides (seen from the street) a neighbour's wall touches
    n = int(neighbours or 0)
    shared = () if n <= 0 else (("L",) if h("shared") < .5 else ("R",)) if n == 1 else ("L", "R")
    # --- roof: stair headroom (mumty), tank
    mumty, tank = roof_spots(spec.ring, spec.seed, floors, prof)
    balcony = ()
    if floors > 1 and h("balconies") < prof["balcony"]:
        balcony = tuple(f for f in range(1, floors) if h(("balcony", f)) < .65)
    v = h("window kind")                 # the window atlas cell: 0 MS bars, 2 sliding aluminium, 3 wood and louvred shutters
    win = 2 if h("grills") >= prof["grills"] else \
        (2 if v < .8 else 0) if family == "modern" else \
        (0 if v < .6 else 3 if v < .85 else 2) if family == "decorated" else \
        (0 if v < .7 else 3) if family == "kothi" else (0 if v < .75 else 3 if v < .88 else 2)
    deco = dict(
        window=b.custom_look("bne_in_house_window", (1., 1., 1.)), win_kind=win,
        tiles=b.custom_look("bne_in_house_tiles", pick(prof["tiles"], "tile colour")),
        tiles_mode="band" if h("tile mode") < .4 else "piers",
        arches=tuple(f for f in range(floors) if h(("arch", f)) < .5) if family == "decorated" and h("arches") < .55 else (),
        balustrade=family == "kothi" or (family == "decorated" and h("balustrade") < .6),
        pilasters=family == "kothi" or (family == "decorated" and h("pilasters") < .75),
        balcony_box=family == "decorated" and h("balcony box") < .45, louvre_side=pick((-1, 1), "louvre side"),
        accent=b.custom_look("bne_in_house_plaster", accent) if accent else None,
        stone=b.custom_look("bne_in_house_stone", (1., 1., 1.)),
        wood=b.custom_look("bne_in_house_wood", (1., 1., 1.) if h("wood tone") < .6 else (.92, .90, .88)),
        lawn=b.custom_look(b.ROOF_FLAT, (.28, .42, .18)), path=b.custom_look("bne_in_house_cement", (.80, .79, .76)))
    spec.in_house = dict(
        region="IN", profile=region, tier=tier, family=family, roof="flat", **deco, kind=kind, inferred=cls in UNTYPED, wall=wall, trim=b.custom_look(trim_mat, trim),
        plinth=b.custom_look("bne_in_house_cement", (.42, .41, .39) if kind != "brick" else (.50, .46, .43)),
        terrace=b.custom_look("bne_in_house_terrace", pick(TERRACES, "terrace")),
        frame=b.custom_look("bne_in_house_grill", pick(FRAMES, "frame")),
        grill=b.custom_look("bne_in_house_grill", pick(GRILLS, "grill")),
        glass=b.custom_look("bne_in_house_glass", (.17, .22, .26)),
        door=b.custom_look("bne_in_house_door", pick(DOORS, "door")),
        shutter=b.custom_look("bne_in_house_shutter", pick(SHUTTERS, "shutter")),
        tank_look=b.custom_look("bne_in_house_tank", TANKS),
        steel=b.custom_look("bne_in_house_grill", (.16, .15, .15)),
        rust=b.custom_look("bne_in_house_grill", (.36, .20, .12)),
        concrete=b.custom_look("bne_in_house_concrete", CONCRETE),
        floors=floors, plinth_h=plinth, parapet=parapet,
        shared_edges=attrs.get("_in_edges"), shop=shop, shared=shared,
        mumty=mumty, mumty_door=pick((-1, 1), "mumty door"), tank=tank, balcony=balcony,
        chhajja=family != "modern", mapped_h=height is not None, grills=h("grills") < prof["grills"],
        stubs=(not shop and h("stubs") < prof["stubs"]))
    spec.floors, spec.height, spec.floor_h = floors, top, floor_h
    if shop:
        make_shop(spec)
    spec.roof, spec.pitch = "flat", 0.
    spec.roof_mat = spec.in_house["terrace"]
    spec.facade = spec.wall = wall
    # (plain False: doors() still finds the street-facing wall for spec.door; the model draws its own door)
    spec.band, spec.plain, spec.porch, spec.stoop = None, False, False, None
    return spec


def make_shop(spec, edge=None):
    """Turn an Indian house into a shop house: shutter bays, fascia colour, a 3.3 to 3.6 m ground floor (unless the
    height is mapped), no roof stubs. edge: the wall facing the street."""
    import buildings as b
    st = spec.in_house
    h = lambda key: b._hash01(spec.seed, "in-house-v1", key)
    st["shop"] = True
    st["stubs"] = False
    if st["family"] == "kothi":
        st["family"] = "decorated"
    st["fascia"] = b.custom_look("bne_in_house_plaster", FASCIA[min(int(h("fascia") * len(FASCIA)), len(FASCIA) - 1)])
    st["shop_glass"] = (h("showroom"), h("showroom bay"))
    if edge is not None:
        st["front"] = int(edge)
    if not st.get("mapped_h") and not st.get("ground_extra"):
        gx = max(0., 3.3 + .3 * h("ground height") - spec.floor_h)
        st["ground_extra"] = gx
        spec.height += gx
    spec.shop = True


def wants_shop(spec, road_cls, urban, dist, density):
    """A house in India fronting a road: a shop house? primary/secondary/tertiary (and links) in a place the map flags
    urban: share["main"], dense places the map does not flag: main_rural; a trunk road inside an urban area:
    trunk_urban, outside it none; a dense colony's lanes: minor; motorway and open country never."""
    import buildings as b
    base = str(road_cls or "").lower().removesuffix("_link")
    if dist > SHOP_NEAR_M:
        return False
    share = REGIONS[spec.in_house["profile"]]["shop"]
    v = b._hash01(spec.seed, "in-house-v1", "shopfront")
    if base in MAIN_ROADS:
        if urban and density >= 2:
            return v < share["main"]
        return density >= DENSE_MAIN and v < share["main_rural"]
    if base == "trunk":
        return bool(urban) and density >= 2 and v < share["trunk_urban"]
    if base in MINOR_ROADS and density >= DENSE_MINOR:
        return v < share["minor"]
    return False


class Obstacles:
    """The buildings and roads round a house (rings and the road gap function in the anchor frame): what a yard must
    stay clear of, and the count of neighbours for the density test. rings: every building of the tile and its margin
    (the tile's own and near_rings'), duplicates welcome."""

    def __init__(self, rings, road_gap=None):
        self.rings = [np.asarray(r, np.float64)[:, :2] for r in rings if len(r) >= 3]
        self.gap = road_gap
        if self.rings:
            self.box = np.array([[r[:, 0].min(), r[:, 1].min(), r[:, 0].max(), r[:, 1].max()] for r in self.rings])
            cent = np.array([r.mean(0) for r in self.rings])
            _, first = np.unique(np.round(cent * 2.).astype(np.int64), axis=0, return_index=True)
            self.cent = cent[np.sort(first)]
        else:
            self.box, self.cent = np.zeros((0, 4)), np.zeros((0, 2))

    def count_near(self, c, radius):
        """Buildings (not the house itself at c) with their centre within radius of c."""
        d = dnp.hypot(self.cent[:, 0] - c[0], self.cent[:, 1] - c[1])
        return int(((d < radius) & (d > .5)).sum())

    def free(self, p, clear=.4, own=None):
        """Is p off the road (and its edge) and at least clear m from every building (except the one centred at own)?"""
        import buildings as b
        p = np.asarray(p, np.float64)
        if self.gap is not None and self.gap(p) < max(clear, .5):
            return False
        bx = self.box
        near = np.nonzero((p[0] >= bx[:, 0] - clear) & (p[0] <= bx[:, 2] + clear)
                          & (p[1] >= bx[:, 1] - clear) & (p[1] <= bx[:, 3] + clear))[0]
        for k in near:
            r = self.rings[k]
            if own is not None and float(dnp.hypot(*(r.mean(0) - own))) < 1.:
                continue
            if b._inside(r, (float(p[0]), float(p[1]))):
                return False
            e = np.roll(r, -1, 0) - r
            t = np.clip(((p - r) * e).sum(1) / np.maximum((e * e).sum(1), 1e-12), 0., 1.)
            q = r + t[:, None] * e
            if float(dnp.hypot(q[:, 0] - p[0], q[:, 1] - p[1]).min()) < clear:
                return False
        return True


def front_yard(spec, a, d, length, out, edge, gap, gmin, gmax, obstacles=None, ground=None, own=None):
    """doors(): the street-facing wall of an Indian house (edge; a, d, out, length: its start, direction, outward
    normal and length; gap: from the wall's middle to the road's edge). Fixes the model's front wall, centres a
    kothi's door, and returns the yard's tree rows. A wall under YARD_MIN_M from the road has none (a kothi there is
    a decorated house); the yard's depth is cut back until its lawn, path and gate stand clear of every other
    building and of the road (obstacles: Obstacles), and skipped under 3 m. ground(xs, ys) gives the terrain height
    where known: a lawn on ground that falls more than 0.4 m, or leaves the house's base by more than 0.1 m, is not
    drawn (the trees stay, each on its own ground)."""
    import buildings as b
    st = spec.in_house
    st["front"] = int(edge)
    if st["shop"]:
        return []
    if gap < YARD_MIN_M:
        if st["family"] == "kothi":
            st["family"] = "decorated"
            st["balustrade"] = True
        return []
    if st["family"] == "kothi":
        spec.door = (edge, length / 2)
    if length < 5.:
        return []
    door_s = spec.door[1]
    at = lambda s, t: a + d * s + out * t
    depth = min(gap - 1., 14.)
    spots = sorted({-.8, length + .8, door_s - 1.05, door_s, door_s + 1.05,
                    *(-.8 + (length + 1.6) * k / max(2, int((length + 1.6) / 2.)) for k in range(max(2, int((length + 1.6) / 2.)) + 1))})
    while depth >= 3.:
        pts = [at(s, t) for s in spots for t in (*np.arange(.5, depth, 1.), depth, depth + .3)]
        if obstacles is None or all(obstacles.free(q, .4, own) for q in pts):
            break
        depth -= .5
    else:
        return []
    base = b.base_z(spec, gmin, gmax)
    flat = True
    if ground is not None:
        corners = [at(s, t) for s in (-.8, length + .8) for t in (.35, depth, depth + .3)]
        try:
            zs = np.asarray(ground(np.array([q[0] for q in corners]), np.array([q[1] for q in corners])), np.float64)
            flat = bool(np.isfinite(zs).all() and float(zs.max() - zs.min()) <= .4 and float(np.abs(zs - base).max()) <= .1)
        except Exception:
            flat = False
    if flat:
        st["yard"] = depth
        grid = yard_ground(a, d, out, length, depth, base, ground)
        if grid is not None:
            st["yard_z"] = grid
    return add_yard(spec, a, d, out, length, door_s, depth, base, obstacles, own, ground, gap)


def yard_ground(a, d, out, length, depth, base, ground):
    """The ground under a yard for its mesh (indiahouse_mesh.yard): (depth, rows), rows[j][k] the terrain's height over
    base (to the cm) at length * k / columns along the front wall and from YARD_T0_M to depth out from it, cells of about
    YARD_CELL_M (YARD_CELLS_MAX a side at most). None: no ground known, or none above base and none far under it (the
    flat slab lies right)."""
    if ground is None:
        return None
    cells = lambda m: min(max(int(math.ceil(m / YARD_CELL_M)), 1), YARD_CELLS_MAX)
    nc, nr = cells(length), cells(depth - YARD_T0_M)
    pts = [a + d * (length * k / nc) + out * (YARD_T0_M + (depth - YARD_T0_M) * j / nr)
           for j in range(nr + 1) for k in range(nc + 1)]
    try:
        z = np.asarray(ground(np.array([p[0] for p in pts]), np.array([p[1] for p in pts])), np.float64) - base
    except Exception:
        return None
    if not np.isfinite(z).all() or (float(z.max()) <= .005 and float(z.min()) >= -.05):
        return None
    z = np.round(z, 2).reshape(nr + 1, nc + 1)
    return round(float(depth), 3), tuple(tuple(float(v) for v in row) for row in z)


def add_yard(spec, a, d, out, length, door_s, depth, base, obstacles=None, own=None, ground=None, gap=None):
    """The yard's small trees (rows in the anchor frame): each at least 1.5 m from every building and off the road,
    on the terrain's own height. gap (the front wall to the road's edge): none stands nearer than TREE_ROAD_M to the
    road's edge, where a compound wall (indiascenery) and a footway before it may come; the rows are kept in the
    house's "trees" too, so that wall can take back those a wide footway leaves on its street side."""
    import buildings as b
    h = lambda key: b._hash01(spec.seed, "in-house-v1", key)
    rows = []
    for k in range(1 + int(h("trees") * 3)):
        side = 1 if door_s < length / 2 else -1
        s = door_s + side * (2.4 + 1.9 * k + 1.2 * h(("tree s", k)))
        if not .8 <= s <= length - .8:
            s = door_s - side * (2.4 + 1.9 * k)
        s = min(max(s, .8), length - .8)
        for share in (1., .6, .4):
            t = depth * (.3 + .5 * h(("tree t", k))) * share
            q = a + d * s + out * t
            if (gap is None or t <= gap - TREE_ROAD_M) and (obstacles is None or obstacles.free(q, 1.5, own)):
                break
        else:
            continue
        z = base
        if ground is not None:
            try:
                zz = float(np.asarray(ground(np.array([q[0]]), np.array([q[1]])), np.float64)[0])
                z = zz if np.isfinite(zz) else base
            except Exception:
                z = base
        rows.append(["deciduous", round(float(q[0]), 2), round(float(q[1]), 2), round(z, 2),
                     round(h(("tree r", k)) * 360., 1), 1.0, round(2.2 + 2.0 * h(("tree h", k)), 1),
                     round(h(("tree v", k)), 3)])
    if rows:
        spec.in_house["trees"] = tuple(rows)
    return rows
