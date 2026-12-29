"""Which catalogue chain a mapped name means, and where a sign can stand on a wall or a post (storefronts)."""
import re

import numpy as np
import dmath
import dnp
from storeidentity import CHAIN_GROUPS, normalized_name

MAX_TENANT_FRONTAGE_DEPTH_M = 15.0

ALIASES = {
    "bass pro shops outdoor world": "Bass Pro Shops",
    "cracker barrel old country store": "Cracker Barrel",
    "bojangles'": "Bojangles",
    "freddy's": "Freddy's Frozen Custard & Steakburgers", "church's chicken": "Church's Texas Chicken",
    "hyvee": "Hy-Vee", "fry's food and drug": "Fry's Food Stores", "kingsoopers": "King Soopers",
    "at&t store": "AT&T", "verizon wireless": "Verizon",
    "in-n-out": "In-N-Out Burger", "in n out burger": "In-N-Out Burger",
    "amc": "AMC Theatres", "amc theaters": "AMC Theatres", "regal": "Regal Cinemas",
    "tj maxx": "T.J. Maxx", "t.j.maxx": "T.J. Maxx", "ross": "Ross Dress for Less",
    "harbor freight": "Harbor Freight Tools", "tractor supply company": "Tractor Supply Co.",
    "tractor supply": "Tractor Supply Co.", "dick's": "Dick's Sporting Goods",
    "sprouts": "Sprouts Farmers Market", "chipotle mexican grill": "Chipotle",
    "papa john's": "Papa Johns", "raising cane's chicken fingers": "Raising Cane's",
    "jersey mike's": "Jersey Mike's Subs", "whole foods": "Whole Foods Market",
}

BRANDS = {"Q38076": "McDonald's", "Q153417": "Kroger", "Q483551": "Walmart"}

NAMES = {name.casefold(): name for _, names in CHAIN_GROUPS for name in names}
active_names = set(NAMES.values())
NAMES.update(ALIASES)
NAMES.update({
    "walmart supercenter": "Walmart", "walmart neighborhood market": "Walmart",
    "publix super market": "Publix", "costco wholesale": "Costco",
    "home depot": "The Home Depot", "lowe's home improvement": "Lowe's",
    "cvs pharmacy": "CVS", "walgreens pharmacy": "Walgreens",
    "five guys famous burgers and fries": "Five Guys",
})


NAMES = {normalized_name(key): name for key, name in NAMES.items() if name in active_names}

# A branch number must be explicitly marked. A department can carry a bare
# number, but only for chains known to operate that department.
_STORE_NUMBER = re.compile(r"^(?P<base>.+?) (?:store\s*#?\s*|#\s*)[0-9]{1,8}$")
_DEPARTMENT = re.compile(
    r"^(?P<base>.+?) (?P<dept>pharmacy|photo center|vision center|optical|auto care center)"
    r"(?: (?:store\s*#?\s*|#\s*)?[0-9]{1,8})?$"
)
_DEPARTMENT_CHAINS = {
    "pharmacy": {"Walmart", "CVS", "Walgreens", "Kroger", "Publix", "Costco", "Sam's Club"},
    "photo center": {"Walmart", "CVS", "Walgreens"},
    "vision center": {"Walmart"},
    "optical": {"Costco", "Target", "Sam's Club"},
    "auto care center": {"Walmart"},
}


def qualified_chain(label):
    # Keep the chain base an exact known alias; neither a prefix nor a substring
    # of the business name is sufficient to reclassify an independent merchant.
    if match := _DEPARTMENT.fullmatch(label):
        source = NAMES.get(match["base"])
        if source in _DEPARTMENT_CHAINS[match["dept"]]:
            return source
    if match := _STORE_NUMBER.fullmatch(label):
        return NAMES.get(match["base"])


def chain(value, cinema=False):
    label = normalized_name(value)
    if cinema:
        for prefix in ("amc", "regal", "cinemark"):
            if label.startswith(prefix + " "):
                return NAMES.get(prefix)
    if label == "burlington coat factory" or label.startswith("burlington coat factory "):
        return NAMES.get("burlington")
    return NAMES.get(label) or qualified_chain(label)


def sign_endpoints(location, height, facing, nearby_roads):
    """Return lon/lat panel endpoints. Roads are metre offsets from the mapped sign."""
    if facing is None:
        nearest = 100.
        for road in nearby_roads:
            edges = np.diff(road, axis=0)
            if not len(edges):
                continue
            length2 = np.sum(dnp.sq(edges), axis=1)
            along = np.clip(-np.sum(road[:-1]*edges, axis=1) / np.maximum(length2, 1e-12), 0, 1)
            dist = dnp.norm(road[:-1] + along[:, None]*edges, axis=1)
            dist[length2 == 0] = np.inf
            k = int(dist.argmin())
            if dist[k] < nearest:
                nearest = dist[k]
                facing = dmath.degrees(dmath.atan2(float(edges[k, 0]), float(edges[k, 1])))
    if facing is None or not np.isfinite(facing):
        return None
    angle = dmath.radians(facing)
    scale = np.array([111320*dmath.cos(dmath.radians(location[1])), 111132])
    half = np.array([dmath.cos(angle), -dmath.sin(angle)]) * min(2.5, height*.32) / scale
    return np.array([location-half, location+half])


def parking_frontage(coords, point, parking, *, entrances=(), walks=()):
    """Estimate a short sign panel on a wall supported by both a tenant point and parking in front."""
    if not (len(parking) or len(entrances) or len(walks)):
        return None
    scale = np.array([111320 * dmath.cos(dmath.radians(point[1])), 111132])
    ring = (coords - point) * scale
    edges = np.roll(ring, -1, axis=0) - ring
    widths = dnp.norm(edges, axis=1)
    along = np.clip(-np.sum(ring * edges, axis=1) / np.maximum(dnp.sq(widths), 1e-12), 0, 1)
    closest = ring + along[:, None] * edges
    distances = dnp.norm(closest, axis=1)
    first, second = distances.argsort(kind="stable")[:2]
    if distances[first] > MAX_TENANT_FRONTAGE_DEPTH_M or distances[second] < distances[first] + 5:
        return None
    if widths[first] < 6:
        return None
    axis = edges[first] / widths[first]
    if np.sum(ring[:, 0] * edges[:, 1] - ring[:, 1] * edges[:, 0]) < 0:
        axis = -axis
    normal = np.array([axis[1], -axis[0]])
    def supports(points, minimum, maximum, lateral):
        if not len(points):
            return False
        ahead = (np.asarray(points)-point)*scale-closest[first]
        depth = dnp.matmul(ahead, normal)
        return np.any((depth >= minimum) & (depth <= maximum) & (np.abs(dnp.matmul(ahead, axis)) <= lateral))

    if not (supports(parking,2.,45.,20.) or supports(entrances,-1.5,1.5,4.)
            or supports(walks,1.,16.,8.)):
        return None
    half = min(10., min(along[first], 1-along[first]) * widths[first] - 1)
    if half < 3:
        return None
    return point + np.array([closest[first] - half * axis, closest[first] + half * axis]) / scale
