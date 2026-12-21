"""Indian houses: RCC-frame, flat-roofed, painted-plaster models (BNE_IN_HOUSES, default on).

A house-sized footprint inside India (the building's own position, not the tile's centre: `region_style` gives the
south_asia look to Pakistan, Nepal and Bangladesh too) gets `spec.in_house`, a dict of every per-house decision; the
mesh is drawn from it by server/indiahouse_mesh.py. Everything else keeps the stock model.

The shares are visual presets from photos of north-Indian towns, not measured housing statistics. OSM tags win over
the presets (height, num_floors, facade_colour, facade_material). All randomness is `b._hash01(spec.seed,
"in-house-v1", key)`, no set or dict order reaches the output.
"""
import math
import os

ON = os.environ.get("BNE_IN_HOUSES", "on").lower() not in {"off", "false", "0"}
VERSION = "in-houses-v1"
# (lat_min, lon_min, lat_max, lon_max): a quick reject before the border lookup (India with some margin)
BOX = (6.0, 68.0, 37.5, 97.5)
MATERIALS = tuple("bne_in_house_" + k for k in
                  ("plaster", "cement", "brick", "shutter", "terrace", "grill", "glass", "door", "tank", "concrete"))
HOUSE_CLASSES = {"house", "detached", "dwelling_house", "semidetached_house", "semi", "bungalow", "terrace",
                 "residential", "apartments"}
UNTYPED = {"", "yes", "building"}
SHOP_CLASSES = {"retail", "commercial", "kiosk", "supermarket", "restaurant"}     # ground floor of rolling shutters
NONHOUSE_NAMES = ("school", "college", "university", "hospital", "clinic", "temple", "mandir", "masjid", "mosque",
                  "gurudwara", "gurdwara", "church", "factory", "godown", "warehouse", "bank", "hotel", "office",
                  "vidyalaya", "mahavidyalaya", "dharamshala", "police", "station", "market", "mall", "stadium")
PARAPET_M = .9              # the parapet wall above the roof slab
FLOOR_M = 3.0               # RCC storey height (10 ft)
PLINTH_M = .45              # the ground floor's level over the ground
AREA_MIN, AREA_MAX = 25., 600.
UNTYPED_AREA_MAX = 250.     # an untyped footprint is a house only when small
MAX_FLOORS, MAX_HEIGHT = 5, 18.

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
# Shop houses (a shopfront ground floor: rolling-shutter bays, now and then a glass showroom bay, a painted fascia)
MAIN_ROADS = {"primary", "secondary", "tertiary"}               # (and their _link): the market streets of a town
MINOR_ROADS = {"unclassified", "residential", "living_street"}  # (a dense colony's lanes: some shops among the houses)
SHOP_NEAR_M = 25.           # the front wall's middle this close to the road's centreline
SHOP_MAIN_SHARE, SHOP_MINOR_SHARE = .80, .20
DENSE_RADIUS_M, DENSE_MAIN, DENSE_MINOR = 35., 6, 8     # buildings within the radius that make a place built-up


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
    import countrybounds
    return countrybounds.bundled().at(float(lat), float(lon)) == "IN"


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


def eligible(spec, attrs):
    """A house-shaped footprint the Indian model may replace (cheap tests only; the border test comes after)."""
    import buildings as b
    cls = str(attrs.get("class") or "").lower()
    if cls not in HOUSE_CLASSES | UNTYPED | SHOP_CLASSES or attrs.get("_in_part") or attrs.get("building_height"):
        return False
    if attrs.get("_holes"):
        return False                    # (a courtyard: the flat roof is drawn solid)
    if any(k in str(attrs.get("name") or "").lower() for k in NONHOUSE_NAMES):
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
    floors, height = _number(attrs.get("num_floors")), _number(attrs.get("height"))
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
    import francehouse_mesh
    cls = str(attrs.get("class") or "").lower()
    h = lambda key: b._hash01(spec.seed, "in-house-v1", key)
    pick = lambda values, key: values[min(int(h(key) * len(values)), len(values) - 1)]
    area = abs(b._area2(spec.ring)) / 2
    mapped_floors, height = _number(attrs.get("num_floors")), _number(attrs.get("height"))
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
    floors = max(1, min(MAX_FLOORS, floors))
    top = height - parapet if height is not None else floors * FLOOR_M + plinth
    floor_h = (top - plinth) / floors
    # --- walls
    fm = str(attrs.get("facade_material") or "").lower()
    v = h("kind")
    kind = "plaster" if v < .72 else "cement" if v < .86 else "brick"
    if fm in {"brick", "bricks"}:
        kind = "brick"
    elif fm in {"concrete", "cement"}:
        kind = "cement"
    elif fm in {"plaster", "stucco", "render", "painted"}:
        kind = "plaster"
    color = pick(CEMENT, "cement") if kind == "cement" else pick(BRICK, "brick") if kind == "brick" \
        else _weighted(h("wall"), PALETTE)
    color = b.parse_color(attrs.get("facade_color")) or color
    if kind != "plaster":
        trim, trim_mat = CONCRETE, "bne_in_house_concrete"
    else:   # the RCC bands painted: white or grey, or a lighter or darker shade of the wall
        v = h("tonal")
        trim = pick(TRIM, "trim") if v < .5 else tuple(min(1., c * 1.06) for c in color) if v < .75 \
            else tuple(c * .78 for c in color)
        trim_mat = "bne_in_house_plaster"
    wall = b.custom_look("bne_in_house_" + kind, color)
    # --- shared walls: the sides (seen from the street) a neighbour's wall touches
    n = int(neighbours or 0)
    shared = () if n <= 0 else (("L",) if h("shared") < .5 else ("R",)) if n == 1 else ("L", "R")
    # --- roof: stair headroom (mumty), tank, unfinished next floor
    c, u, hl, hw = francehouse_mesh.model_box(spec.ring)
    v_ = (-u[1], u[0])

    def fits(su, sv, hx, hy):
        off_u, off_v = hl - .85 - hx, hw - .85 - hy
        if off_u < -.05 or off_v < -.05:
            return False
        cx, cy = c[0] + u[0] * su * off_u + v_[0] * sv * off_v, c[1] + u[1] * su * off_u + v_[1] * sv * off_v
        return all(b._inside(spec.ring, (cx + u[0] * a * hx + v_[0] * d * hy, cy + u[1] * a * hx + v_[1] * d * hy))
                   for a in (-1, 1) for d in (-1, 1))

    corners = ((1, 1), (1, -1), (-1, 1), (-1, -1))
    first = int(h("corner") * 4) % 4
    order = corners[first:] + corners[:first]
    def centre(su, sv, hx, hy):
        return su * (hl - .85 - hx), sv * (hw - .85 - hy)

    mumty = None
    if hw >= 2.4 and hl >= 3.0 and h("mumty") < (.30, .65, .85, .90, .90)[floors - 1]:
        mumty = next(((su, sv) for su, sv in order if fits(su, sv, 1.5, 1.35)), None)
    tank = None
    if h("tank") < .85:
        if mumty is not None and h("tank on mumty") < .65:
            tank = ("mumty",)
        else:
            def free(su, sv):           # the stand's deck (.72 half) clear of the mumty's box
                if mumty is None:
                    return True
                (mx, my), (tx, ty) = centre(*mumty, 1.5, 1.35), centre(su, sv, .85, .85)
                return abs(mx - tx) >= 1.5 + .72 + .05 or abs(my - ty) >= 1.35 + .72 + .05
            spot = next(((su, sv) for su, sv in order if fits(su, sv, .85, .85) and free(su, sv)), None)
            tank = ("stand",) + spot if spot is not None else ("mumty",) if mumty is not None else None
    balcony = ()
    if floors > 1 and h("balconies") < .55:
        balcony = tuple(f for f in range(1, floors) if h(("balcony", f)) < .65)
    shop = bool(spec.shop) or cls in SHOP_CLASSES
    spec.in_house = dict(
        region="IN", kind=kind, inferred=cls in UNTYPED, wall=wall, trim=b.custom_look(trim_mat, trim),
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
        chhajja=True, mapped_h=height is not None, grills=h("grills") < .85, stubs=(not shop and h("stubs") < .25))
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
    """A house in India fronting a road: a shop house? Main roads (primary, secondary, tertiary, and their links) of a
    built-up place mostly, a dense colony's lanes some; trunk and motorway never, an isolated house never."""
    import buildings as b
    base = str(road_cls or "").lower().removesuffix("_link")
    if dist > SHOP_NEAR_M:
        return False
    v = b._hash01(spec.seed, "in-house-v1", "shopfront")
    if base in MAIN_ROADS and density >= 2 and (urban or density >= DENSE_MAIN):
        return v < SHOP_MAIN_SHARE
    if base in MINOR_ROADS and density >= DENSE_MINOR:
        return v < SHOP_MINOR_SHARE
    return False
