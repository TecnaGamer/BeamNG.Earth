"""The names, colours and marks of the storefronts (server/data/storefront_catalog.json, from PR #1512).

Nothing here comes from a real chain: a mapped chain gets the catalogue's made-up name, any other business the word for
its kind (GENERIC_LABELS, "Bank", "Bookshop"). identity_for is the one place a sign's lettering comes from, and it never
returns a mapped name. The paints are our own twelve, kept away from the chain's own hues by tools/storefront_paints.py;
the marks are plain shapes picked by the identity's key."""
import hashlib
import json
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple


@dataclass(frozen=True)
class Identity:
    key: str
    label: str
    style: str
    paint: str
    ink: str
    mark: str = ""
    variants: tuple = ()
    layout: str = "plain"


PAINTS = {
    "brick": "#7A4038", "rust": "#7D5230", "ochre": "#6E5A22", "olive": "#5A6130", "moss": "#3F6440", "pine": "#2F6457",
    "teal": "#2A6269", "slate": "#3B5F78", "denim": "#46587F", "plum": "#64507A", "mulberry": "#77466A",
    "rosewood": "#7E4354",
}
INK = "#F4EFE3"             # every sign's lettering
GENERIC_PAINT = "#35484b"   # a business of no catalogued chain
# 5 by 5 shapes, none of them a letter
MARKS = (
    "..#../.###./#####/.###./..#..", "#..../##.../###../####./#####", "#####/...../#####/...../#####",
    "#####/#...#/#...#/#...#/#####", "..#../.#.#./#...#/..#../.#.#.", "#.#.#/.#.#./#.#.#/.#.#./#.#.#",
    ".###./#####/#####/#####/.###.", "##.##/##.##/...../##.##/##.##", "#.#.#/#.#.#/#.#.#/#.#.#/#.#.#",
    "...##/..##./.##../##.../#....", "#####/.###./..#../.###./#####", "..#../..#../#####/..#../..#..",
)


def mark_for(key):
    return max(MARKS, key=lambda mark: hashlib.sha256(f"{key}/{mark}".encode()).digest())


WINDOW_TRIMS = {"awning", "counter", "lintel", "pilaster", "rail", "timber", "transom"}
FORMS = {
    "wing", "shed_lobby", "drive_in", "streamline", "porch", "arcade", "hip", "market",
    "glazed_shed", "timber_portal", "masonry_hall", "step", "grid_showroom", "screen_showroom",
    "glass", "cinema_lobby", "outfitter",
}


class LocalSign(NamedTuple):
    name: str
    style: str


def category_index(rules, styles):
    index = {}
    for family, rule in rules.items():
        if family not in styles or not rule["label"].strip() or not rule["categories"]:
            raise ValueError(f"Invalid category family {family}")
        for tag in rule["categories"]:
            if not tag or tag in index:
                raise ValueError(f"Duplicate or empty storefront category {tag}")
            index[tag] = family
    return index


def category_family(categories):
    families = {CATEGORY_INDEX[tag] for tag in categories if tag in CATEGORY_INDEX}
    # A general food classification often accompanies a more specific place category.
    if len(families) > 1 and families <= DINING_STYLES:
        families.discard("dining_room")
        if len(families) > 1:
            families.discard("counter")
    return next(iter(families)) if len(families) == 1 else None


def normalized_name(value):
    return " ".join(str(value or "").casefold().replace("\u2019", "'").replace("-", " ").split())


def parse_catalog(data):
    styles = data["styles"]
    sources = {}
    groups = {group: [] for group in data["match_groups"]}
    labels = set()
    normalized_sources = set()
    for key, style in styles.items():
        if not all(math.isfinite(style[k]) and style[k] > 0 for k in ("height", "span")):
            raise ValueError(f"Invalid dimensions for {key}")
        if style.get("wall_finish") not in {None, "ribbed_metal", "timber_siding", "metal_panels", "stone_courses"}:
            raise ValueError(f"Invalid wall finish for {key}")
        windows = style["windows"]
        if (not all(math.isfinite(windows[k]) for k in ("span", "spacing", "sill", "head"))
                or not 1 <= windows["span"] < windows["spacing"]
                or not 0 <= windows["sill"] < windows["head"] < style["height"]
                or windows["trim"] not in WINDOW_TRIMS):
            raise ValueError(f"Invalid window profile for {key}")
        forms = style["variants"]
        if not forms or len(set(forms)) != len(forms) or not set(forms) <= FORMS:
            raise ValueError(f"Invalid entrance variants for {key}")
    for key, row in data["identities"].items():
        label = row["label"]
        if (not re.fullmatch(r"[a-z][a-z0-9_]*", key) or key.startswith("generic_")
                or not label.strip() or len(label) > 64 or normalized_name(label) in labels
                or row["style"] not in styles or not row["matches"]):
            raise ValueError(f"Invalid fictional identity {key}")
        labels.add(normalized_name(label))
        if row["paint"] not in PAINTS:
            raise ValueError(f"Invalid paint for {key}")
        variants = tuple(row.get("variants", styles[row["style"]]["variants"]))
        if not variants or len(set(variants)) != len(variants) or not set(variants) <= set(styles[row["style"]]["variants"]):
            raise ValueError(f"Invalid identity variants for {key}")
        layout = row.get("layout", "plain")
        if layout not in {"plain", "frame", "rail", "split", "cap"}:
            raise ValueError(f"Invalid sign layout for {key}")
        identity = Identity(key, label, row["style"], PAINTS[row["paint"]], INK, mark_for(key), variants, layout)
        for group, names in row["matches"].items():
            if group not in groups or not isinstance(names, list) or not names:
                raise ValueError(f"Invalid source group {group} in {key}")
            for name in names:
                source = name.strip().casefold()
                normalized = normalized_name(name)
                if not normalized or normalized in normalized_sources:
                    raise ValueError(f"Duplicate or empty source in {key}: {source}")
                normalized_sources.add(normalized)
                sources[source] = identity
                groups[group].append(name)
    if labels.intersection(normalized_sources):
        raise ValueError("Fictional labels must differ from mapped source names")
    chain_groups = []
    for group, tags in data["match_groups"].items():
        for tag, values in tags.items():
            if tag not in {"shop", "amenity", "leisure"} or not values:
                raise ValueError(f"Invalid map tags in {group}")
            chain_groups.append(((tag, set(values)), groups[group]))
    return styles, sources, chain_groups


catalog = (Path(__file__).resolve().parent / "data" / "storefront_catalog.json").read_bytes()


def catalog_digest(raw):
    """The catalogue's identity in every storefront cache key. CRLF is read as LF, as revisit.py does for the server
    code: a Windows checkout can convert line endings, and the same catalogue must not give another store id there."""
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()[:16]


CATALOG_DIGEST = catalog_digest(catalog)
STOREFRONT_VERSION = 73     # bump when a storefront's shape or picture changes: in the models' names and the tiles' keys
DATA_FILES = ("storefront_entrances.csv", "storefront_totems.csv")


def data_digest(folder):
    """The bundled indexes' fingerprint (CRLF read as LF; a missing file is not an empty one)."""
    h = hashlib.sha256()
    for name in DATA_FILES:
        h.update(name.encode("ascii") + b"\0")
        try:
            content = (folder / name).read_bytes().replace(b"\r\n", b"\n")
        except OSError:
            h.update(b"-")
        else:
            h.update(b"+" + len(content).to_bytes(8, "big") + content)
    return h.hexdigest()


@lru_cache(maxsize=1)
def signature():
    """What the storefronts are made with, for the road tiles' keys (threedmr.local_signature; only with them on)."""
    return "storefronts", STOREFRONT_VERSION, CATALOG_DIGEST, data_digest(Path(__file__).resolve().parent / "data")
data = json.loads(catalog)
STYLES, SOURCES, CHAIN_GROUPS = parse_catalog(data)
CATEGORY_RULES = data["category_rules"]
CATEGORY_INDEX = category_index(CATEGORY_RULES, STYLES)
DINING_STYLES = {key for key, style in STYLES.items() if style.get("dining")}

GENERIC_LABELS = {
    "bank": "Bank", "atm": "ATM", "market": "Neighborhood Market", "venue": "Music & Nightlife",
    "cafe": "Café", "convenience": "Neighborhood Market", "wash": "Car Wash", "fuel": "Fuel Station", "tobacco": "Tobacco Shop",
    "mall_entrance": "Shopping Center", "shop": "Shop",
    **{key: rule["label"] for key, rule in CATEGORY_RULES.items()},
}


SHOP_WORDS = {
    "books": "Bookshop", "bookshop": "Bookshop", "shoes": "Footwear", "footwear": "Footwear",
    "kitchen": "Restaurant", "restaurant": "Restaurant", "bakery": "Bakery",
    "pharmacy": "Pharmacy", "bank": "Bank", "market": "Market", "gallery": "Gallery",
}


def source_key(name):
    return hashlib.sha256(name.casefold().encode()).hexdigest()[:24]


def identity_for(name, panel="shop"):
    """The identity a sign is drawn with: the catalogue's for a chain, else the word for the business's kind. The mapped
    name itself is never a label, so a real name cannot reach a sign from any caller."""
    if panel not in {"mall_entrance", "atm"}:
        known = SOURCES.get(name.casefold())
        if known is not None:
            return known
    kind = panel if panel == "mall_entrance" else panel.removeprefix("mall_")
    style = kind if kind in CATEGORY_RULES else "shopfront"
    if kind in {"shop", "shopfront", "brand", "banner"}:
        words = set(re.findall("[a-z]+", name.casefold()))
        for token, category in SHOP_WORDS.items():
            if token in words:
                return Identity("generic_" + token, category, "shopfront", GENERIC_PAINT, INK)
    if kind not in GENERIC_LABELS:
        kind = "shop"
    return Identity("generic_" + kind, GENERIC_LABELS[kind], style, GENERIC_PAINT, INK)


def variant_for(identity, center, *, site_key=None):
    variants = identity.variants or STYLES[identity.style]["variants"]
    site = f"{site_key or identity.key}/{float(center[0]):.5f}/{float(center[1]):.5f}"
    # Rendezvous hashing keeps previous choices wherever an added variant does not win.
    return max(variants, key=lambda form: hashlib.sha256(f"{site}/{form}".encode()).digest())


# The shops of a town street (buildings.shop_sign: New Zealand's verandahs and boards, PR #1883): which of the
# catalogue's businesses stand on one, and which fill a building of their own, by its class in the map (None: any).
STREET_STYLES = {"cafe", "corner_shop", "counter", "dessert_stand", "electronics", "fashion", "outfitter", "pizzeria",
                 "sandwich_shop", "shopfront", "value_store"}
OWN_BUILDING_STYLES = {
    "supermarket": {"market"},
    "restaurant": {"counter", "diner", "dining_room", "pizzeria", "roadhouse"},
    None: {"department_store", "electronics", "hardware", "large_retail", "showroom", "value_store", "warehouse"},
}


@lru_cache(maxsize=1)
def _made_up():
    """The catalogue's identities, each once, in the order of their keys."""
    return tuple(sorted(set(SOURCES.values()), key=lambda identity: identity.key))


@lru_cache(maxsize=4096)
def street_shops(site, styles):
    """The made-up businesses of styles (a frozenset) in site's own order: the shops along one wall take them from the
    first on, so no two of a wall are the same. No mapped name is asked for. Rendezvous hashing, as variant_for: an
    identity added to the catalogue moves only the shops it wins."""
    rank = lambda identity: hashlib.sha256(f"{site}/{identity.key}".encode()).digest()
    return tuple(sorted((i for i in _made_up() if i.style in styles), key=rank, reverse=True))
