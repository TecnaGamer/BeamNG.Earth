"""Address and place search for the in-game map's search box (the user, 2026-10-14: "look up real addresses and
places as you type, autocomplete style").

One public search service cannot do it alone: photon.komoot.io refuses the app (GitHub #602), and even when it answers
it knows only the exact name in one language ("Ganter Bridge": Kentucky). So several sources are asked at once and their
answers ranked together (search()):
  * Wikipedia and Wikidata, as you type: landmarks in any language, under any of their names, with short answers
  * Photon, as you type: OpenStreetMap's streets and places, while it answers (a refusal: left alone for REFUSED_SKIP_S)
  * Nominatim, on Enter only (full=True): OpenStreetMap's streets and house numbers; its usage policy forbids
    autocomplete, and more than one request a second (netfetch)
  * superlatives_data, the app's own table: "highest bridge in Switzerland", which no search service answers
Google is not used (project rule). The mod sends the typed text and the player's position (a location bias: nearer
results first); requests are debounced by the map (300 ms, 3+ characters) and limited by netfetch. The map credits
OpenStreetMap, Photon, Wikipedia and Wikidata.
Category phrases additionally use bounded Overpass and notable direct Wikidata instances on Enter only;
search_categories.json holds the reviewed aliases, OSM selectors and classes. Results and empty answers are
cached for an hour (rounded origin), concurrent re-asks share work, admission failures cool down for at most 10 seconds, other failures for a minute.
Nominatim resolves a named near/in anchor on Enter; large in-regions use only Wikidata within approximate bounds.
"""
import concurrent.futures
import difflib
import json
import locale
from pathlib import Path
import re
import threading
import time
import unicodedata
import urllib.parse

import fast
import netfetch
import superlatives_data

fast.require(703, "geocoder ranking")
if getattr(fast._ef, "GEOCODE_RANKING_ABI", None) != 1:
    raise fast.NativeMissing("geocoder ranking needs GEOCODE_RANKING_ABI 1: " + fast.REBUILD)
_ranker = fast._ef.GeocodeRanking(unicodedata.normalize, unicodedata.combining)

PHOTON_URL = "https://photon.komoot.io/api/"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
WIKIDATA_URL = "https://www.wikidata.org/w/api.php"
LIMIT = 7
RESULTS = 8                     # at most this many in the map's list
MIN_CHARS = 3
ATTRIBUTION = "Search: © OpenStreetMap contributors (Nominatim, Overpass, Photon by komoot), Wikipedia, Wikidata"
# Names in the language of the country the player is in, where Photon has it (en, de, fr, it; the status bar's
# place names too, placenames.py): Photon's lang="en"
# showed "Cologne", "Switzerland" to players in Cologne (SwissCheese26's PR #275: German names for DACH). By the
# country's main language, from the player's country (earthd: navgraph.country_near, ISO code); English elsewhere.
LANG_OF_COUNTRY = {**dict.fromkeys(("DE", "AT", "CH", "LI"), "de"), **dict.fromkeys(("FR", "MC", "LU"), "fr"),
                   **dict.fromkeys(("IT", "SM", "VA"), "it")}


def lang_for(country):
    """Photon's language for a player in country (ISO 3166 alpha-2; None: unknown): "en" where Photon has none of
    the country's. Pure."""
    return LANG_OF_COUNTRY.get(str(country or "").upper(), "en")


def url(q, lat=None, lon=None, limit=LIMIT, lang="en"):
    """The Photon request for text q, biased toward (lat, lon) when given. Pure."""
    params = [("q", q.strip()), ("limit", str(int(limit))), ("lang", lang)]
    if lat is not None and lon is not None:
        params += [("lat", f"{float(lat):.4f}"), ("lon", f"{float(lon):.4f}")]
    return PHOTON_URL + "?" + urllib.parse.urlencode(params)


def label(props):
    """(name, detail) of one Photon feature's properties: the place or the street address, then the town,
    state and country. Pure."""
    p = props or {}
    street = " ".join(v for v in (p.get("housenumber"), p.get("street")) if v)
    name = p.get("name") or street or p.get("city") or p.get("state") or p.get("country") or "?"
    parts = []
    if street and street != name:
        parts.append(street)
    for k in ("city", "district", "county", "state", "country"):
        v = p.get(k)
        if v and v != name and v not in parts:
            parts.append(v)
        if len(parts) >= 3:
            break
    kind = p.get("osm_value") or p.get("type") or ""
    return name, ", ".join(parts), kind


def parse(data):
    """[{name, detail, kind, lat, lon}] of a Photon GeoJSON response. Pure."""
    out = []
    for f in (data or {}).get("features") or []:
        try:
            lon, lat = f["geometry"]["coordinates"][:2]
            lat, lon = float(lat), float(lon)
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        name, detail, kind = label(f.get("properties"))
        out.append({"name": name, "detail": detail, "kind": kind, "lat": round(lat, 6), "lon": round(lon, 6), "country": (f.get("properties") or {}).get("country") or ""})
    return out


# What the map's search box says when the search has no answer (the user's "Address search unavailable (offline?)" for
# every failure: photon.komoot.io answered 403 to the app's User-Agent and the player was told to check their
# connection, GitHub #602). A refusal opens the host's circuit breaker after a few tries, and the requests after it
# fail without a status (HostUnavailable): the last refusal is kept so they still say why.
REFUSED_KEEP_S = 600.0
_refused = {}                   # "status" -> (HTTP status, time.monotonic() it came)


def error_text(e, now=None):
    """The search box's words for e, the exception search() raised (netfetch's errors; anything else: a
    bad answer). Pure but for the last refusal it remembers."""
    import time
    now = time.monotonic() if now is None else now
    status = getattr(e, "status", None)
    if isinstance(e, netfetch.FetchFailed) and status in (401, 403, 451):
        _refused["status"] = (status, now)
    if isinstance(e, netfetch.Offline):
        return "Address search unavailable (offline mode)"
    if isinstance(e, netfetch.RateLimited):
        return "Address search busy (too many requests): try again in a minute"
    if isinstance(e, netfetch.BudgetExceeded):
        return "Address search limit for today reached"
    held = _refused.get("status")
    if isinstance(e, netfetch.HostUnavailable):
        if held is not None and now - held[1] < REFUSED_KEEP_S:
            return f"Address search service refused the request (HTTP {held[0]})"
        return "Address search service not answering: try again in a minute"
    if isinstance(e, netfetch.FetchFailed) and status in (401, 403, 451):
        return f"Address search service refused the request (HTTP {status})"
    if isinstance(e, netfetch.FetchFailed) and status is not None:
        return f"Address search service error (HTTP {status})"
    if isinstance(e, netfetch.FetchError):
        return "Address search unavailable (offline?)"
    return "Address search gave an answer the map cannot read"


# ------------------------------------------------------------------------------------------- the sources
TYPING_DEADLINE_S = 6.0         # a search gives what it has by now (the map waits longer: MAP_WAIT_TRIES, EarthMap.vue)
ENTER_DEADLINE_S = 9.0
REFUSED_SKIP_S = 3600.0         # a service that refused the app is left alone this long
CACHE_S = 3600.0
CACHE_MAX = 512
WEAK = _ranker.WEAK            # the best match below this: look further (variants)
KEEP = _ranker.KEEP            # with a good match in the list, weaker ones than this are left out
NEAR_DEG = 0.75                 # a street's name alone is also looked for this far around the player
WIKI_KINDS = {"wikipedia", "wikidata"}
STREET_WORD = re.compile(r"(?:strasse|gasse|weg|pfad|allee|platz|steig|chaussee|street|road|avenue|lane|drive|rue|via)\b")
FLOOR = _ranker.FLOOR          # less than this has nothing to do with the text (a word deep in an article)

_pool = concurrent.futures.ThreadPoolExecutor(8, thread_name_prefix="place-search")
_lock = threading.Lock()
_cache = {}                     # url -> (time.monotonic(), parsed JSON)
_skip = {}                      # source -> time.monotonic() it may be asked again

# Wikipedia's language for a country (netfetch.WIKIPEDIA_LANGS: its hosts have a policy); en is always asked.
WIKI_LANG_OF_COUNTRY = {
    **LANG_OF_COUNTRY, **dict.fromkeys(("ES", "MX", "AR", "CL", "CO", "PE", "VE", "UY", "BO", "EC"), "es"),
    **dict.fromkeys(("PT", "BR"), "pt"), **dict.fromkeys(("NL", "BE"), "nl"), "PL": "pl", "CZ": "cs", "SK": "sk",
    "SE": "sv", "NO": "no", "DK": "da", "FI": "fi", "HU": "hu", "RO": "ro", "GR": "el", "TR": "tr", "RU": "ru",
    "UA": "uk", "JP": "ja", "KR": "ko", "CN": "zh", "TW": "zh", "HR": "hr", "SI": "sl", "BG": "bg", "RS": "sr"}


def user_lang():
    """The two letters of the computer's language, or ''."""
    try:
        name = locale.getlocale()[0] or ""
    except (ValueError, TypeError):
        return ""
    if name[:2].isalpha() and name[2:3] in ("", "_", "-"):
        return name[:2].lower()
    return {"german": "de", "french": "fr", "italian": "it", "spanish": "es", "dutch": "nl", "polish": "pl",
            "portuguese": "pt", "swedish": "sv", "czech": "cs", "japanese": "ja"}.get(name.split("_")[0].lower(), "")


def wiki_langs(country, user=None):
    """The Wikipedias to ask for a player in country: its language, the computer's, English. Pure given user."""
    user = user_lang() if user is None else user
    out = []
    for lang in (WIKI_LANG_OF_COUNTRY.get(str(country or "").upper()), user, "en"):
        if lang in netfetch.WIKIPEDIA_LANGS and lang not in out:
            out.append(lang)
    return out


def wikipedia_url(q, lang, limit=LIMIT):
    return f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
        "action": "query", "generator": "search", "gsrsearch": q, "gsrlimit": limit, "gsrnamespace": 0,
        "prop": "coordinates|description", "coprimary": "primary", "colimit": "max", "format": "json",
        "formatversion": 2})


def parse_wikipedia(data):
    """The articles of a Wikipedia answer that have a place on Earth, the best first. Pure."""
    out = []
    pages = ((data or {}).get("query") or {}).get("pages") or []
    for p in sorted(pages, key=lambda p: p.get("index", 99)):
        c = (p.get("coordinates") or [None])[0]
        if not c or c.get("globe", "earth") != "earth":
            continue
        try:
            lat, lon = float(c["lat"]), float(c["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"name": p.get("title") or "?", "detail": p.get("description") or "", "kind": "wikipedia",
                    "lat": round(lat, 6), "lon": round(lon, 6), "rank": p.get("index", 9)})
    return out


def wikidata_search_url(q, lang):
    return WIKIDATA_URL + "?" + urllib.parse.urlencode({
        "action": "wbsearchentities", "search": q, "language": lang, "uselang": lang, "type": "item", "limit": 6,
        "format": "json"})


def wikidata_items_url(ids, lang):
    return WIKIDATA_URL + "?" + urllib.parse.urlencode({
        "action": "wbgetentities", "ids": "|".join(ids), "props": "claims|labels|descriptions",
        "languages": lang if lang == "en" else lang + "|en", "format": "json"})


def parse_wikidata(data, ids, lang):
    """The items of a wbgetentities answer that have a place on Earth, in the order of ids. Pure."""
    out = []
    entities = (data or {}).get("entities") or {}
    for rank, qid in enumerate(ids, 1):
        e = entities.get(qid) or {}
        try:
            v = e["claims"]["P625"][0]["mainsnak"]["datavalue"]["value"]
            if not str(v.get("globe", "")).endswith("/Q2"):
                continue
            lat, lon = float(v["latitude"]), float(v["longitude"])
        except (KeyError, IndexError, TypeError, ValueError):
            continue

        def text(field):
            values = e.get(field) or {}
            return (values.get(lang) or values.get("en") or {}).get("value") or ""
        if text("labels"):
            out.append({"name": text("labels"), "detail": text("descriptions"), "kind": "wikidata",
                        "lat": round(lat, 6), "lon": round(lon, 6), "rank": rank})
    return out


def nominatim_url(q, lat=None, lon=None, limit=LIMIT, lang="en", near=False):
    """near: only around (lat, lon); else that area is a bias, not a limit."""
    params = [("q", q), ("format", "jsonv2"), ("limit", int(limit)), ("addressdetails", 1), ("accept-language", lang)]
    if lat is not None and lon is not None:
        la, lo, half = float(lat), float(lon), NEAR_DEG if near else 2.0
        params.append(("viewbox", f"{lo - half:.3f},{la + half:.3f},{lo + half:.3f},{la - half:.3f}"))
        if near:
            params.append(("bounded", 1))
    return NOMINATIM_URL + "?" + urllib.parse.urlencode(params)


def parse_nominatim(data):
    """[{name, detail, kind, lat, lon, rank}] of a Nominatim jsonv2 answer. Pure."""
    out = []
    for rank, r in enumerate(data if isinstance(data, list) else [], 1):
        try:
            lat, lon = float(r["lat"]), float(r["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        a = r.get("address") or {}
        street = " ".join(v for v in (a.get("road"), a.get("house_number")) if v)
        name = r.get("name") or street or str(r.get("display_name") or "?").split(",")[0]
        town = a.get("city") or a.get("town") or a.get("village") or a.get("hamlet") or a.get("municipality")
        parts = [v for v in (street, town, a.get("state"), a.get("country")) if v and v != name]
        out.append({"name": name, "detail": ", ".join(parts[:3]), "kind": r.get("type") or r.get("category") or "",
                    "lat": round(lat, 6), "lon": round(lon, 6), "rank": rank, "importance": r.get("importance"),
                    "country": a.get("country") or "", "where": r.get("display_name") or ""})     # the whole address, for matching: town and district
    return out


def _json(net, url):
    """The JSON at url, from CACHE_S of memory when asked before (a typed word is asked again and again)."""
    now = time.monotonic()
    with _lock:
        hit = _cache.get(url)
    if hit and now - hit[0] < CACHE_S:
        return hit[1]
    data = json.loads(net.get(url, kind="demand").body.decode("utf-8"))
    with _lock:
        if len(_cache) >= CACHE_MAX:
            _cache.clear()
        _cache[url] = (now, data)
    return data


def _photon(net, q, lat, lon, lang):
    return [{**r, "rank": i} for i, r in enumerate(parse(_json(net, url(q, lat, lon, lang=lang))), 1)]


def _wikipedia(net, q, lang):
    return parse_wikipedia(_json(net, wikipedia_url(q, lang)))


def _wikidata(net, q, lang):
    found = (_json(net, wikidata_search_url(q, lang)) or {}).get("search") or []
    ids = [str(x["id"]) for x in found if x.get("id")]
    return parse_wikidata(_json(net, wikidata_items_url(ids, lang)), ids, lang) if ids else []


def _nominatim(net, q, lat, lon, lang, near=False):
    return parse_nominatim(_json(net, nominatim_url(q, lat, lon, lang=lang, near=near)))


# ------------------------------------------------------------------------------------------- matching
fold = _ranker.fold
fits = _ranker.fits
street_like = _ranker.street_like
km = _ranker.km
category_km = _ranker.category_km
variants = _ranker.variants


def match(q, name, detail=""):
    """How well a result fits the typed text, 0..1."""
    return _ranker.match_score(q, name, detail)


def score(q, r, lat=None, lon=None):
    return _ranker.score(q, r, lat, lon)


def _same_place(a, b, d, encyclopedia=False):
    return _ranker.same(a, b, d, encyclopedia)


def merge(q, results, lat=None, lon=None, limit=RESULTS):
    """Results ranked and deduplicated, one line per place."""
    return _ranker.merge(q, results, lat, lon, limit)


# ------------------------------------------------------------------------------------------- superlatives
SUPER_WORDS = {
    "high": ("highest", "tallest", "hochste", "hochster", "hochstes", "hochsten", "plus haut", "plus haute", "piu alto",
             "piu alta", "mas alto", "mas alta", "hoogste", "najwyzszy", "najwyzsza"),
    "long": ("longest", "langste", "langster", "langstes", "langsten", "plus long", "plus longue", "piu lungo",
             "piu lunga", "mas largo", "mas larga", "najdluzszy", "najdluzsza"),
}
NOUN_WORDS = {
    "bridge": ("bridge", "bridges", "brucke", "brucken", "viadukt", "viaduct", "overpass", "uberfuhrung", "talbrucke",
               "pont", "viaduc", "ponte", "viadotto", "puente", "viaducto", "brug", "most"),
    "tunnel": ("tunnel", "tunnels", "strassentunnel", "road tunnel", "galleria", "tunel"),
    "pass": ("pass", "passe", "passstrasse", "mountain pass", "gebirgspass", "bergpass", "alpenpass", "col", "passo",
             "puerto"),
    "dam": ("dam", "dams", "staudamm", "staumauer", "talsperre", "barrage", "diga", "presa", "stuwdam"),
}
SUPER_KIND = {("high", "bridge"): "bridge_height", ("long", "bridge"): "bridge_length", ("long", "tunnel"): "tunnel_length",
              ("high", "pass"): "pass_elevation", ("high", "dam"): "dam_height"}
SUPER_TEXT = {"bridge_height": "m high", "bridge_length": "m long", "tunnel_length": "m long",
              "pass_elevation": "m above sea level (may have no road)", "dam_height": "m high"}
WORLD_WORDS = frozenset("welt world weltweit earth erde".split())
FILLER = WORLD_WORDS | frozenset("der die das den dem des in im am auf von vom of the a an de la le du en al del dans di "
                                 "nel".split())


_COUNTRIES = {fold(name): cc for name, cc in superlatives_data.COUNTRIES.items()}


def _take(text, words):
    """(the word of words found in text, text without it), longest words first. Pure."""
    for w in sorted(words, key=len, reverse=True):
        m = re.search(rf"\b{re.escape(w)}\b", text)
        if m:
            return w, " ".join((text[:m.start()] + " " + text[m.end():]).split())
    return None, text


def superlative(q):
    """(table kind, ISO country) of a question like "highest bridge in Switzerland", or None. The country: None when
    none is named, '' for the world. Pure."""
    text = fold(q)
    for size, words in SUPER_WORDS.items():
        hit, rest = _take(text, words)
        if hit is None:
            continue
        for noun, names in NOUN_WORDS.items():
            found, rest2 = _take(rest, names)
            if found is None or (size, noun) not in SUPER_KIND:
                continue
            world = any(w in WORLD_WORDS for w in rest2.split())
            left = " ".join(w for w in rest2.split() if w not in FILLER)
            country = (_COUNTRIES.get(left) or _COUNTRIES.get(left.rstrip("s"))) if left else None
            if left and country is None:
                return None     # something more was asked ("highest bridge cafe"): not this question
            return SUPER_KIND[(size, noun)], "" if world else country
    return None


def superlative_results(kind, cc, player_cc, lang):
    """The table's places for kind: cc's; no country named: the player's country, then the world's. Pure."""
    table = superlatives_data.TABLE.get(kind) or {}
    areas = [cc] if cc is not None else [str(player_cc or "").upper(), ""]
    out = []
    for a in areas:
        for i, (en, de, v, la, lo) in enumerate(table.get(a) or [], 1):
            if any(abs(o["lat"] - la) < 1e-4 and abs(o["lon"] - lo) < 1e-4 for o in out):
                continue
            where = a or "the world"
            out.append({"name": de if lang == "de" else en, "detail": f"#{i} in {where}: {v} {SUPER_TEXT[kind]}",
                        "kind": kind, "lat": la, "lon": lo, "score": round(2.0 - 0.01 * len(out), 3), "sure": True})
    return out[:RESULTS]


# ------------------------------------------------------------------------------------------- categories
# Data lives beside this module so synonyms and source mappings can be reviewed without changing the search logic.
CATEGORIES = json.loads(Path(__file__).with_name("search_categories.json").read_text(encoding="utf-8"))
CATEGORY_RADIUS_M = 15000
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
SPARQL_URL = "https://query.wikidata.org/sparql"


def _category_words(text):
    # Only whole category phrases qualify; names such as "Forest Hill" keep their ordinary search behavior.
    return " ".join(w[:-3] + "y" if w.endswith("ies") else w[:-2] if w.endswith(("ches", "shes", "sses", "xes")) else w[:-1] if w.endswith("s") and not w.endswith("ss")
                    else w for w in fold(text).split())


_CATEGORY_ALIASES = {_category_words(a): c for c in CATEGORIES for a in c["aliases"]}


def category_query(q):
    """(category data, near/in/None, place text), or None. Conservative whole-phrase typo correction."""
    # "near me", "nearby", "around here": the player's own position, not a place for Nominatim to look up ("me" is Maine)
    q = re.sub(r"\s+(nearby|close by|(near|around|close to)\s+(me|here|my location|my position))$", "", q.strip(), flags=re.I)
    bits = re.split(r"\s+(near|in)\s+", q, maxsplit=1, flags=re.I)
    words = _category_words(bits[0])
    cat = _CATEGORY_ALIASES.get(words)
    if cat is None and len(words) >= 5:
        close = difflib.get_close_matches(words, _CATEGORY_ALIASES, n=2, cutoff=0.88)
        if close and len({_CATEGORY_ALIASES[a]["name"] for a in close}) == 1:
            cat = _CATEGORY_ALIASES[close[0]]
    if cat is None or (len(bits) > 1 and not bits[2].strip()):
        return None
    return cat, bits[1].lower() if len(bits) > 1 else None, bits[2].strip() if len(bits) > 1 else None


def category_overpass_url(cat, lat, lon, bbox=None):
    """One bounded union, centers only, no geometry download. No user text enters Overpass QL."""
    scope = f"(around:{cat.get('radius_m', CATEGORY_RADIUS_M)},{lat:.2f},{lon:.2f})"
    if bbox:
        south, north, west, east = bbox
        scope += f"({south},{west},{north},{east})"
    selectors = "".join("nwr" + tags + scope + ";" for tags in cat["osm"])
    query = "[out:json][timeout:5][maxsize:8388608];(" + selectors + ");out center tags 200;"
    return OVERPASS_URL + "?" + urllib.parse.urlencode({"data": query})


def category_wikidata_url(cat, bbox=None):
    """Reviewed class families, notable first; small Enter-only query, cached independently of position."""
    classes = " ".join("wd:" + c for c in cat["classes"])
    excluded = " ".join("wd:" + c for c in cat.get("exclude_classes", []))
    exclusion = ("FILTER NOT EXISTS { VALUES ?excludedClass { " + excluded +
                 " } ?item wdt:P31/wdt:P279* ?excludedClass. }") if excluded else ""
    region = ""
    if bbox:
        south, north, west, east = bbox
        region = (f"FILTER(geof:latitude(?coord) >= {south} && geof:latitude(?coord) <= {north} && "
                  f"geof:longitude(?coord) >= {west} && geof:longitude(?coord) <= {east})")
    query = '''PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX wikibase: <http://wikiba.se/ontology#>
PREFIX bd: <http://www.bigdata.com/rdf#>
PREFIX geof: <http://www.opengis.net/def/function/geosparql/>
SELECT ?item ?itemLabel ?coord ?countryLabel ?links WHERE {
 { SELECT DISTINCT ?item ?coord ?links WHERE {
 VALUES ?class { %s }
 ?item wdt:P31/wdt:P279* ?class; wdt:P625 ?coord; wikibase:sitelinks ?links.
 FILTER(?links >= 20) %s %s
 } ORDER BY DESC(?links) ?item LIMIT 24 }
 OPTIONAL { ?item wdt:P17 ?country. }
 SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
} ORDER BY DESC(?links) ?item LIMIT 24''' % (classes, region, exclusion)
    return SPARQL_URL + "?" + urllib.parse.urlencode({"query": query, "format": "json"})


def _category_result(name, cat, lat, lon, country="", **extra):
    if not isinstance(name, str) or not name.strip():
        return None
    name = name.strip()
    try:
        lat, lon = float(lat), float(lon)
    except (ValueError, TypeError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return dict(name=name, detail=country, kind=cat["name"], lat=round(lat, 6),
                lon=round(lon, 6), country=country, category=True, unnamed=not bool(name), **extra)


def parse_category_overpass(data, cat):
    # A timeout can carry partial elements: don't cache those as a successful complete answer.
    if data.get("remark"):
        raise ValueError("Overpass did not complete the category search")
    out = []
    for e in data.get("elements", []):
        tags = e.get("tags") or {}
        center = e.get("center") or e
        r = _category_result(tags.get("name:en") or tags.get("name"), cat, center.get("lat"), center.get("lon"),
                             tags.get("addr:country") or tags.get("is_in:country") or "", source="overpass")
        if r:
            out.append(r)
    return out


def parse_category_wikidata(data, cat):
    out = []
    for b in data.get("results", {}).get("bindings", []):
        point = re.fullmatch(r"Point\(([-+\d.eE]+) ([-+\d.eE]+)\)", b.get("coord", {}).get("value", ""))
        if not point:
            continue
        try:
            links = int(b.get("links", {}).get("value", 0))
        except (ValueError, TypeError):
            continue
        name = b.get("itemLabel", {}).get("value", "")
        if not name or re.fullmatch(r"Q\d+", name):
            continue
        r = _category_result(name, cat, point[2], point[1], b.get("countryLabel", {}).get("value", ""),
                             source="wikidata", links=links)
        if r:
            out.append(r)
    return out


_category_lock = threading.Lock()
_category_cache = {}  # key -> (expiry, Future); includes empty answers and short failure cooldowns, coalesces re-asks


def _category_cached(key, fn):
    now = time.monotonic()
    with _category_lock:
        entry = _category_cache.get(key)
        owner = entry is None or entry[0] <= now
        if owner:
            if len(_category_cache) >= CACHE_MAX:
                for old in list(_category_cache):
                    if _category_cache[old][1].done():
                        del _category_cache[old]
            future = concurrent.futures.Future()
            _category_cache[key] = (now + CACHE_S, future)
        else:
            future = entry[1]
    if owner:
        try:
            future.set_result(fn())
        except Exception as e:
            with _category_lock:
                cooldown = 10 if isinstance(e, (netfetch.RateLimited, netfetch.BudgetExceeded,
                                                netfetch.HostUnavailable)) else 60
                _category_cache[key] = (time.monotonic() + cooldown, future)
            future.set_exception(e)
    return future.result()


def _category_anchor(net, place, lat, lon):
    if not place:
        return lat, lon, None, ""
    def resolve():
        data = _json(net, nominatim_url(place, limit=1))
        if not isinstance(data, list) or not data:
            raise ValueError("Category search location was not found")
        p = data[0]
        la, lo = float(p["lat"]), float(p["lon"])
        if not (-90 <= la <= 90 and -180 <= lo <= 180):
            raise ValueError("Invalid category search location")
        bbox = tuple(float(v) for v in p["boundingbox"])
        if len(bbox) != 4 or not (-90 <= bbox[0] <= bbox[1] <= 90 and -180 <= bbox[2] <= bbox[3] <= 180):
            raise ValueError("Invalid category search bounds")
        return la, lo, bbox, (p.get("address") or {}).get("country", "")
    return _category_cached(("anchor", fold(place)), resolve)


def _category_source(net, hit, lat, lon, source):
    cat, mode, place = hit
    # Round only the request/cache origin, never the distance shown to a player.
    player_lat = float(lat) if lat is not None else None
    player_lon = float(lon) if lon is not None else None
    lat = round(player_lat, 2) if player_lat is not None else None
    lon = round(player_lon, 2) if player_lon is not None else None
    def fetch():
        la, lo, bbox, country = _category_anchor(net, place, lat, lon)
        bounds = bbox if mode == "in" else None
        rows = []
        if source == "overpass":
            # Never scan a country-sized OSM area. Small in-regions also stay inside the category's radius.
            if la is not None and lo is not None and not (bounds and
                    (bounds[1] - bounds[0] > 1 or bounds[3] - bounds[2] > 1)):
                request = category_overpass_url(cat, la, lo, bounds)
                rows = _category_cached(("wire", request), lambda: parse_category_overpass(
                    json.loads(net.get(request, kind="demand").body), cat))
        elif cat["classes"]:
            request = category_wikidata_url(cat, bounds)
            rows = _category_cached(("wire", request), lambda: parse_category_wikidata(
                json.loads(net.get(request, kind="demand").body), cat))
        return rows, country if bounds else "", la, lo
    # Cache only candidates and location metadata. Every caller gets fresh distances and copies of rows.
    cached, country, anchor_lat, anchor_lon = _category_cached(
        (cat["name"], mode, fold(place), lat, lon, source), fetch)
    la, lo = (player_lat, player_lon) if player_lat is not None and player_lon is not None else (anchor_lat, anchor_lon)
    rows = []
    for raw in cached:
        r = dict(raw)
        r["distance"] = category_km(la, lo, r["lat"], r["lon"]) if la is not None and lo is not None else float("inf")
        where = r.get("country") or country
        r["country"] = where
        r["distance_mi"] = r["distance"] / 1.609344 if r["distance"] != float("inf") else None
        distance = f"{r['distance_mi']:.1f} mi" if r["distance_mi"] is not None else ""
        r["detail"] = " · ".join(v for v in (cat["name"], distance, where) if v)
        rows.append(r)
    return rows


def merge_categories(q, normal, categories):
    """Strong name matches, nearby places and notable suggestions farther away."""
    return _ranker.merge_categories(q, normal, categories, category_query(q), RESULTS)


# ------------------------------------------------------------------------------------------- the search
def _ask(jobs, deadline):
    """Run jobs ({name: (function, args)}) at once until deadline (time.monotonic()): (results, errors, unanswered)."""
    futures = {_pool.submit(fn, *args): name for name, (fn, args) in jobs.items()}
    done, late = concurrent.futures.wait(futures, timeout=max(0.0, deadline - time.monotonic()))
    results, errors = [], []
    for f in sorted(done, key=lambda f: list(jobs).index(futures[f])):
        try:
            results += f.result()
        except Exception as e:
            if futures[f] == "photon" and getattr(e, "status", None) in (401, 403, 451):
                with _lock:
                    _skip["photon"] = time.monotonic() + REFUSED_SKIP_S
            errors.append(e)
    return results, errors, len(late)


def search(q, lat=None, lon=None, net=None, country=None, full=False):
    """Results for q (blocking; [] for a short query), best first: [{name, detail, kind, lat, lon, score}]. full: the
    player pressed Enter, so the sources that may not be asked while typing are asked too. Raises what the sources
    raised (netfetch.FetchError) only when every one of them failed and there is nothing to show."""
    q = (q or "").strip()
    if len(q) < MIN_CHARS:
        return []
    lang = lang_for(country)
    langs = wiki_langs(country)
    shown = user_lang() if user_lang() in netfetch.WIKIPEDIA_LANGS else langs[0]   # the player's language, not Peru's
    hit = superlative(q)
    if hit:
        found = superlative_results(hit[0], hit[1], country, shown)
        if found:
            return found
    net = net if net is not None else netfetch.default_fetcher()
    deadline = time.monotonic() + (ENTER_DEADLINE_S if full else TYPING_DEADLINE_S)
    category = category_query(q)
    jobs = {}
    if full and category:
        for source in ("overpass", "wikidata"):
            jobs["category " + source] = (_category_source, (net, category, lat, lon, source))
    if time.monotonic() >= _skip.get("photon", 0.0):
        jobs["photon"] = (_photon, (net, q, lat, lon, lang))
    if full:
        jobs["nominatim"] = (_nominatim, (net, q, lat, lon, shown))
        if lat is not None and lon is not None and street_like(q):
            jobs["nominatim near"] = (_nominatim, (net, q, lat, lon, shown, True))
    jobs["wikidata"] = (_wikidata, (net, q, shown))
    for w in langs:
        jobs["wikipedia " + w] = (_wikipedia, (net, q, w))
    results, errors, late = _ask(jobs, deadline)
    asked = len(jobs)
    if not category and not any(fits(q, r) >= WEAK for r in results):
        more = {}
        for v in variants(q):
            more["wikidata " + v] = (_wikidata, (net, v, shown))
            for w in langs[:2]:
                more[f"wikipedia {w} {v}"] = (_wikipedia, (net, v, w))
        if " " not in q:        # one word, nothing like it: a typing mistake?
            for w in langs[:2]:
                more[f"wikipedia {w} ~"] = (_wikipedia, (net, q + "~", w))
        if full:
            for v in variants(q)[:1]:
                more["nominatim " + v] = (_nominatim, (net, v, lat, lon, shown))
        r2, e2, late2 = _ask(more, deadline)
        results += r2
        errors += e2
        late += late2
        asked += len(more)
    if not results and errors and len(errors) + late >= asked:
        raise errors[0]
    normal = merge(q, [r for r in results if not r.get("category")], lat, lon)
    if category:
        for r in normal:
            r.pop("sure", None)  # Enter must discover places rather than teleport to a generic category article.
        if full:
            return merge_categories(q, normal, [r for r in results if r.get("category")])
    return normal


# ------------------------------------------------------------------------------------------- where am I
# The status bar (the user, 2026-10-15: "location info like street, city, country"): the street from our own map data
# (nearest_street); the town, state and country from our own copy of Overture's divisions (placenames.py). Photon's
# reverse geocoding is no longer asked (GitHub #602: komoot refused the app's requests; the user, 2026-11-03: the
# status bar's names come from local data, the search box keeps Photon).
STREET_M = 40.0                 # the nearest named road within this is "the street"


# The route number a road is known by (overture "road_routes": its memberships "network|ref|from|to;..."): an Interstate
# or a US freeway has a number and often no name (I-94 across Montana: the status bar said only "Montana, United
# States", Tann2019 2026-11-05). On the fast classes the number comes first, as drivers call them.
ROUTE_FIRST_CLASSES = {"motorway", "trunk"}


def route_label(network, ref):
    return _ranker.route_label(network, ref)


road_route = _ranker.road_route


def nearest_street(roads_layers, lat, lon, max_m=STREET_M, routes=None):
    """Nearest named or numbered road within max_m. Motorway and trunk numbers take precedence."""
    return _ranker.nearest_street(roads_layers, lat, lon, max_m, routes)
