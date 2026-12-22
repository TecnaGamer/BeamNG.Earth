"""Direction signs before junctions (the user, 2026-11-02: advance direction boards with the road numbers, the places
ahead in the local language and in English for the cities, and their distances; on by default, BNE_DIRSIGNS=on or the settings
page's Direction signs).

The glue of the native kernels earthfast.dirsign_place (where the boards stand, which way each arm of the junction
goes, which places lie ahead of it), dirsign_face (the board's picture: PNG, drawn in the kernel) and dirsign_mesh
(panel and posts). The rules are there (native/earthfast/src/dirsigns.rs); here the data they need and what they
say: the places (server/data/places_<release>.json.gz, tools/build_places.py), the roads' route numbers (the map layer
road_routes, Overture's segment `routes`), and the styles by country (server/data/dirsigns_styles.json: colours, number
plates, which route network is which plate).

Queensland: on an Australian board an arm that is a motorway / trunk / primary link with posted text in
OpenStreetMap (server/data/dests_au_<date>.json.gz, tools/build_dests_au.py) says its `destination`s (at most 3) and
`destination:ref` markers; any other arm keeps the places and road numbers above.

Built in the sign tiles (signstream.py, field "dirs"), render-only. The faces are PNGs in the session folder named by
the hash of what they show (one Material a distinct board, made by the mod: dirsigns.lua).
"""
from functools import lru_cache
import gzip
import hashlib
import json
import logging
import math
import os
import re

import numpy as np

import dmath
import dnp
import exitsigns
import fast
import mapcells
import overture
import roads
import speedsigns
import staging

log = logging.getLogger("earthd.dirsigns")

ON = os.environ.get("BNE_DIRSIGNS", "off") == "on"
KERNEL = 163                    # earthfast VERSION with dirsign_place / dirsign_face / dirsign_mesh
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
PLACES_FILE = os.path.join(DATA, "places_2026-11-18.0.json.gz")
PLACES_SHA256 = "40b3f23fd1f955e7249aad81b0f36cff3fd7551368af05c9fd9a8c9a2963be89"
# the snapshot above has no Australian places; this is tools/build_places_au.py's output (Overture AU localities,
# populations filled from Wikidata, release 2026-10-21.0), its own checksum, so the upstream snapshot stays byte-identical
PLACES_EXTRA = ((os.path.join(DATA, "places_au_2026-10-21.0.json.gz"),
                 "329af5a95766b5d3cc9e514b19f4ac2a70994e6f7d46cc0dbeb705830089e0bc"),)
# the posted text of Australian link roads (OpenStreetMap destination / destination:ref / destination:street),
# tools/build_dests_au.py's output (Queensland, ODbL), its own checksum: a board at a junction whose arm is such a link
# says what the real board says (DESTS_FILE; a missing or wrong file is the place guess as before)
DESTS_FILE = os.path.join(DATA, "dests_au_2026-11-07.json.gz")
DESTS_SHA256 = "fa5292bc893a69c503ef0d91cdfd6cf55bc24e0af1caf6e37ade03a3eafe1edb"
DESTS_NEAR_M = 40.0             # a link starts this near the kernel's junction point (the two come from other sources)
DESTS_MAX_DIFF = 50.0           # deg: the arm's bearing and the link's differ by at most this much
DESTS_STRAIGHT_DEG = 12.0       # a row this near the approach heading is the road going on: not a link's
MAX_DESTS = 3                   # destinations on a row from the posted text, as real AU boards have
STYLES_FILE = os.path.join(DATA, "dirsigns_styles.json")
FONTS = (os.path.join(DATA, "fonts", "Overpass-Bold.ttf"), os.path.join(DATA, "fonts", "FiraSansCondensed-Medium.ttf"))
FACE_VERSION = 1                # (in every face's hash: a changed drawing is another file)
MAX_FACES = 24                  # distinct boards a tile makes at most
METAL = "bne_dir_metal"
CLASS = {"village": 0, "hamlet": 0, "town": 1, "city": 2}
CITY_POP = 5000                 # a place without a class is a city from this many people on
MAX_PLATES = 3
REPEAT_MARGIN_M = 600.0         # m beyond a repeat cell the roads are read (a board stands before its junction)
_FONTS_SET = False


class Places:
    """The place snapshot as the kernel wants it: (p, 4) [lon, lat, population, class] and the names."""

    def __init__(self, doc):
        rows = doc["places"]
        self.names = [r["name"] for r in rows]
        self.en = [r.get("en", "") for r in rows]
        self.cc = [r["cc"] for r in rows]
        self.array = np.ascontiguousarray(
            [[r["lon"], r["lat"], r.get("pop", 0), CLASS.get(r.get("class"), 1 if r.get("pop", 0) >= CITY_POP else 0)]
             for r in rows], np.float64).reshape(-1, 4)


@lru_cache(maxsize=1)
def places():
    rows = []
    release = None
    for k, (path, sha) in enumerate(((PLACES_FILE, PLACES_SHA256), *PLACES_EXTRA)):     # + the extra snapshots
        with open(path, "rb") as f:
            raw = f.read()
        if hashlib.sha256(raw).hexdigest() != sha:
            raise ValueError("place snapshot checksum mismatch")
        doc = json.loads(gzip.decompress(raw))
        if k == 0:
            release = doc.get("release")
        rows += doc["places"]
    # (the switch file may name a newer Overture release than the snapshot's, overture.effective: the signs keep the
    # bundled snapshot, one list for the whole world and pinned by this build (PLACES_SHA256, in the tiles' code key),
    # so no two neighbouring boards read different lists; a town founded or renamed since waits for the next build)
    if release != overture.effective():
        log.info("dirsigns: place snapshot of Overture %s (the map data: %s)", release, overture.effective())
    return Places({"places": rows, "release": release})


@lru_cache(maxsize=1)
def styles():
    with open(STYLES_FILE, encoding="utf-8") as f:
        doc = json.load(f)
    for c in doc["countries"].values():
        for rule in c["networks"]:
            rule["_ref"] = re.compile(rule["ref"]) if rule.get("ref") else None
    return doc


class Dests:
    """the link roads' posted text by grid cell: rows [way, lat, lon, bearing 0, bearing 1, destinations, refs,
    streets] (tools/build_dests_au.py; bearings in compass degrees)."""

    def __init__(self, doc):
        self.grid = float(doc["grid_deg"])
        self.cells = {tuple(int(v) for v in k.split(",")): rows for k, rows in doc["cells"].items()}

    def near(self, lon, lat, radius_m):
        """The rows whose first node is within radius_m of (lon, lat), nearest first."""
        cy, cx = math.floor(lat / self.grid), math.floor(lon / self.grid)
        kx = dmath.cos(math.radians(lat))
        out = []
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for r in self.cells.get((cy + dy, cx + dx), ()):
                    d = 111320.0 * math.hypot((r[2] - lon) * kx, r[1] - lat)
                    if d <= radius_m:
                        out.append((d, r[0], r))
        return [r for _, _, r in sorted(out)]


_NO_DESTS = Dests({"grid_deg": 1.0, "cells": {}})


@lru_cache(maxsize=1)
def dests():
    """the AU link-text shard, or an empty one (logged once) when the file is missing or is not the one that was
    checked: the boards then keep the place guess."""
    try:
        with open(DESTS_FILE, "rb") as f:
            raw = f.read()
        if hashlib.sha256(raw).hexdigest() != DESTS_SHA256:
            raise ValueError("checksum mismatch")
        return Dests(json.loads(gzip.decompress(raw)))
    except (OSError, ValueError) as error:
        log.warning("AU link destinations unavailable (%s): boards keep the place names", error)
        return _NO_DESTS


def _set_fonts():
    global _FONTS_SET
    if not _FONTS_SET:
        with open(FONTS[0], "rb") as a, open(FONTS[1], "rb") as b:
            fast._ef.dirsign_set_fonts(a.read(), b.read())
        _FONTS_SET = True


def enabled(server):
    """Whether the sign tiles carry direction boards: BNE_DIRSIGNS=on, or the settings page's Direction signs."""
    return ON or bool(getattr(server, "dirs_on", False))


def parse_routes(text):
    """[(network, ref, from, to)] of a road_routes row's "network|ref|from|to;..." (the layer's routes_txt)."""
    out = []
    for part in str(text).split(";"):
        bits = part.split("|")
        if len(bits) == 4 and bits[1]:
            try:
                out.append((bits[0], bits[1], float(bits[2]), float(bits[3])))
            except ValueError:
                continue
    return out


class RouteTable:
    """Route numbers as small integers for the kernel: (network, ref) <-> id."""

    def __init__(self):
        self.ids = {}
        self.items = []

    def id(self, network, ref):
        key = (network, ref)
        if key not in self.ids:
            self.ids[key] = len(self.items)
            self.items.append(key)
        return self.ids[key]


def plate_for(style, network, ref):
    """(order, plate key) of a route in a country's style, or None (a route that has no plate there)."""
    for i, rule in enumerate(style["networks"]):
        if rule["network"] != network:
            continue
        if rule["_ref"] is not None and not rule["_ref"].search(ref):
            continue
        return i, rule["plate"]
    return None


def km_text(metres, factor, rounding):
    """The distance a board shows: the straight distance times the road factor, whole km, to 5 from 20 km."""
    km = metres * factor / 1000.0
    for limit, step in rounding:
        if km < limit:
            return str(max(1, int(round(km / step) * step)))
    return str(int(round(km)))


def _arrays(rows, box, margin, table, routes_of):
    """dirsign_place's road arrays of the speed-signs' rows ({fid: (line, pts, meta, cons, limits, skips, zone)}:
    speedsigns._cell_rows'; their zone column unread) near box."""
    x0, y0, x1, y1 = box
    ll, xy, off, meta = [], [], [0], []
    con_at, con_id, con_off = [], [], [0]
    rt_id, rt_from, rt_to, rt_off = [], [], [], [0]
    skip, skip_off = [], [0]
    ids = {}
    for fid, (line, pts, m, cons, _limits, skips, *_) in sorted(rows.items()):
        if (pts[:, 0].max() < x0 - margin or pts[:, 0].min() > x1 + margin or
                pts[:, 1].max() < y0 - margin or pts[:, 1].min() > y1 + margin):
            continue
        ll.append(line)
        xy.append(pts)
        off.append(off[-1] + len(pts))
        meta.append(m)
        for f, c in cons:
            con_at.append(f)
            con_id.append(ids.setdefault(c, len(ids)))
        con_off.append(len(con_at))
        for network, ref, a, b in routes_of.get(fid, ()):
            rt_id.append(table.id(network, ref))
            rt_from.append(a)
            rt_to.append(b)
        rt_off.append(len(rt_id))
        skip.extend(skips)
        skip_off.append(len(skip))
    if not xy:
        return None
    f64 = lambda a, *shape: np.ascontiguousarray(np.asarray(a, np.float64).reshape(*shape))    # noqa: E731
    i64 = lambda a: np.ascontiguousarray(np.asarray(a, np.int64))                              # noqa: E731
    return (f64(np.concatenate(xy), -1, 2), f64(np.concatenate(ll), -1, 2), i64(off), f64(meta, -1, 5),
            f64(con_at, -1), i64(con_id), i64(con_off), i64(rt_id), f64(rt_from, -1), f64(rt_to, -1), i64(rt_off),
            f64(skip, -1, 2), i64(skip_off))


def _route_rows(md, keys, rows):
    """{fid: [(network, ref, from, to)]} of the road_routes layers of the cells (joined by the segment's id)."""
    out = {}
    for key in keys:
        try:
            layer = md.cell(key, layers=("road_routes",), kind="demand").layers.get("road_routes")
        except Exception as error:      # (optional scenery: the boards go without numbers, the roads go on)
            log.debug("road routes of %s: %s", key, error)
            continue
        if layer is None or not len(layer):
            continue
        txt = layer.attrs.get("routes_txt")
        for i, fid in enumerate(layer.ids):
            fid = str(fid)
            if fid in rows and fid not in out and txt is not None:
                out[fid] = parse_routes(txt[i])
    return out


def _params(p):
    return [p["advance_urban_m"], p["advance_rural_m"], p["advance_freeway_m"], p["lateral_urban_m"],
            p["lateral_rural_m"], p["lateral_freeway_m"], p["panel_w_m"], p["cone_deg"], p["near_min_m"],
            p["near_max_m"], p["far_max_m"], float(p["near_min_pop"]), float(p["far_min_pop"]), p["mount_m"],
            p["repeat_m"]]


def best_plates(marks):
    """The plates a row shows of its sorted (order, plate key, ref) memberships: the best class of the road (the roads
    that share a carriageway have several; a board names the highest) and the European road, at most MAX_PLATES."""
    own = [m for m in marks if m[1] != "e"]
    if own:
        own = [m for m in own if m[1] == own[0][1]]
    return (own + [m for m in marks if m[1] == "e"])[:MAX_PLATES]


def _signed(a, b):
    """the signed difference of two angles in degrees, -180 to 180."""
    return (a - b + 540.0) % 360.0 - 180.0


def link_rows(shard, lon, lat, heading, rows):
    """{row index: shard row} of the kernel rows (the arms of the junction at lon / lat, bearing in column 1: degrees
    counter-clockwise from east) that are a link of the shard: one that starts at the junction and whose own bearing (the
    first 30 m or the chord to its end) is within DESTS_MAX_DIFF of the arm's. The best pairs first, a link and an arm once;
    the arm that goes straight on (the road's own) is a link's only when the link is straight on too (an exit ramp
    leaves at an angle; where the arm of the ramp has no row, the road must not take its text). heading: the approach's
    direction in the same angles."""
    cands = shard.near(lon, lat, DESTS_NEAR_M)
    pairs = []
    for ci, c in enumerate(cands):
        b0, b1 = (90.0 - c[3]) % 360.0, (90.0 - c[4]) % 360.0
        straight_link = abs(_signed(b0, heading)) < DESTS_STRAIGHT_DEG and abs(_signed(b1, heading)) < DESTS_STRAIGHT_DEG
        for ri, r in enumerate(rows):
            rb = float(r[1])
            if abs(_signed(rb, heading)) < DESTS_STRAIGHT_DEG and not straight_link:
                continue
            d = min(abs(_signed(b1, rb)), abs(_signed(b0, rb)))
            if d <= DESTS_MAX_DIFF:
                pairs.append((d, ci, ri))
    out, used = {}, set()
    for d, ci, ri in sorted(pairs):
        if ri not in out and ci not in used:
            out[ri] = cands[ci]
            used.add(ci)
    return out


def posted_marks(style, refs):
    """[(order, plate key, ref)] of the route refs a link's board says (destination:ref): M1, A3, B1 ... are the
    alphanumeric routes, a bare number a State Route / Metroad (the National Route numbers are no longer posted)."""
    out = []
    for ref in refs:
        network = "au:qld" if re.match(r"[MAB]\d", ref) else "au:qld:s" if ref.isdigit() else None
        hit = plate_for(style, network, ref) if network else None
        if hit is not None:
            out.append((hit[0], hit[1], ref))
    return out


def is_town(board):
    """Is a dirsign_place row a town board (urban approach, size class 0)."""
    return board[6] > 0.5 and board[7] < 0.5


def _row_content(style, row, table, pl, factor, rounding, show_en, plates=True, link=None):
    """(turn, [(plate index, text)], [(local, English, km)]) of one kernel row, or None (nothing to say).
    link is the shard row (Dests) of the link this arm is: its posted route refs and destinations (at most MAX_DESTS,
    no distances: the real boards have none) are said instead of the road numbers and places the kernel found."""
    turn = int(row[0])
    marks = []
    for k in range(2, 5):
        if row[k] >= 0:
            network, ref = table.items[int(row[k])]
            hit = plate_for(style, network, ref)
            if hit is not None:
                marks.append((hit[0], hit[1], ref))
    marks = best_plates(sorted(set(marks))) if plates else []     # (a town board has no road number plates)
    if link is not None:                                        # the posted text, else the guess
        posted = posted_marks(style, link[6])
        if posted:
            marks = best_plates(sorted(set(posted)))
        names = link[5] or link[7]
        if names:
            return turn, marks, [(n, "", "") for n in names[:MAX_DESTS]]
    dests = []
    for idx_col, d_col in ((5, 6), (7, 8)):
        i = int(row[idx_col])
        if i < 0:
            continue
        # a city or a town has its English name under the local one, a village only the local (the user, 2026-11-02)
        city = pl.array[i, 3] >= 1
        en = pl.en[i] if (show_en and city) else ""
        dests.append((pl.names[i], en, km_text(row[d_col], factor, rounding)))
    if not dests:
        return None
    return turn, marks, dests


def _face(out_dir, vfs_dir, style, plate_keys, kind, content, face):
    """(material name, vfs texture path, width m, height m) of a board's face: drawn once (by its hash)."""
    plates = [style["plates"][k] for k in plate_keys]
    board = style["board"][kind]
    flat = [*board["bg"], *board["ink"], *board["trim"], face["cap_m"], face["en_share"], face["min_w_m"],
            face["max_w_m"], face["inset_m"], face["trim_w_m"], 0.0, 0.0, 0.0]
    rows = [(t, [(plate_keys.index(k), txt) for k, txt in marks], dests) for t, marks, dests in content]
    h = hashlib.sha1(json.dumps([FACE_VERSION, flat, plates, rows, face["px_per_m"]], sort_keys=True,
                                ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
    name = f"bne_dir_{h}"
    dds = os.path.join(out_dir, name + ".dds")
    spec = [[float(p[0]), *map(float, p[1]), *map(float, p[2]), *map(float, p[3])] for p in plates]
    # (drawn every time, written once: the board's size in m is the drawing's, the picture a power-of-two stretch of it)
    data, w_m, h_m = fast._ef.dirsign_face(rows, flat, spec, float(face["px_per_m"]))
    if not os.path.exists(dds):
        # a DDS (DXT1 with its mips, imagery.write_dds), as every other texture the server writes: a PNG in the session
        # folder went through the engine's texture cooker at run time, and the game crashed as it started importing
        # ("TextureCooker| Texture[] started importing", twice at Heide on a 100 mph drive, 2026-11-05)
        import io
        import imagery
        from PIL import Image
        with Image.open(io.BytesIO(bytes(data))) as im:
            rgb = np.asarray(im.convert("RGB"), np.uint8)
        imagery.write_dds(dds, rgb)
    return name, f"{vfs_dir}/{name}.dds", w_m, h_m



def steps_back(boards, rows, frame):
    """Which boards step back for the German Autobahn signs (deautobahn.py builds the motorway's own there): those whose
    road point (b[4:6]) lies on a motorway, not a link, in Germany (real borders). The kernel's freeway kind also
    covers rural one-way trunks: their boards stay, as Autobahn-like Bundesstrassen get no German Autobahn signs yet."""
    out = np.zeros(len(boards), bool)
    if not len(boards):
        return out
    motorway = speedsigns.RANK["motorway"]
    lines = [(np.asarray(r[1], np.float64)[:, :2], r[2]) for r in rows.values() if len(r[1]) >= 2]
    cand = []
    for i, b in enumerate(boards):
        q = np.asarray(b[4:6], np.float64)
        best, meta = np.inf, None
        for xy, m in lines:
            ab = np.diff(xy, axis=0)
            t = np.clip(((q - xy[:-1]) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0.0, 1.0)
            d = float(dnp.norm(xy[:-1] + t[:, None] * ab - q, axis=1).min())
            if d < best:
                best, meta = d, m
        if meta is not None and best <= 5.0 and int(meta[2]) == motorway and not meta[4]:
            cand.append(i)
    if not cand:
        return out
    import deautobahn
    if deautobahn.ENV == "on":
        out[cand] = True
        return out
    import germany
    pts = np.asarray(boards, np.float64)[cand][:, 0:2]
    la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
    out[cand] = germany.contains(lo, la)
    return out

def build_tile(md, frame, tx, ty, elev, context, decks, left_hand, mph, out_dir, vfs_dir, show_en=True, aid=None, *,
               autobahn=False):
    """(mesh, faces) of road tile (tx, ty)'s direction boards: the mesh as signstream.write_tile takes it
    (vertices, triangles, uv, materials, material per triangle) and {material: vfs path of its picture}; (None, {})
    where there is none. autobahn: the tile has the German Autobahn signs (signstream), so the boards on its German
    motorways step back (steps_back)."""
    fast.require(KERNEL, "direction signs")
    _set_fonts()
    st = styles()
    pl = places()
    box = roads.tile_bbox(tx, ty)
    x0, y0, x1, y1 = box
    # (the repeats of a board are thinned over a cell of a grid: the roads of every cell the tile's boards could share)
    m = max(speedsigns.MARGIN_M, st["placement"]["repeat_m"] + REPEAT_MARGIN_M)
    la, lo, _ = frame.enu_to_geodetic(np.array([x0 - m, x1 + m]), np.array([y0 - m, y1 + m]), 0.0)
    rows, seen, keys = {}, set(), []
    for key in mapcells.cells_for_bbox(float(la.min()), float(lo.min()), float(la.max()), float(lo.max())):
        feats = context.cell(key)
        if feats is None or not len(feats):
            continue
        keys.append(key)
        for fid, row in speedsigns._cell_rows(feats, frame, context.urban, context.widths, left_hand, mph).items():
            if fid not in seen:
                seen.add(fid)
                rows[fid] = row
    table = RouteTable()
    arrays = _arrays(rows, box, m, table, _route_rows(md, keys, rows))
    if arrays is None:
        return None, {}
    cla, clo, _ = frame.enu_to_geodetic(np.array([x0, x1, x0, x1]), np.array([y0, y0, y1, y1]), 0.0)
    poly, poly_off = speedsigns._outlines(context.pavements(frame, np.c_[clo, cla], left_hand))
    boards, krows = fast._ef.dirsign_place(*arrays, poly, poly_off, pl.array, [float(v) for v in box], bool(left_hand),
                                           _params(st["placement"]))
    if not len(boards):
        return None, {}
    face_cfg = st["face"]
    town_cfg = {**face_cfg, **st.get("face_town", {})}
    factor, rounding = st["placement"]["detour_factor"], st["distance_round"]
    kinds = ("urban", "road", "freeway")
    keep, signs, faces, materials, mats_of = [], [], {}, [METAL], {}
    back = steps_back(boards, rows, frame) if autobahn else np.zeros(len(boards), bool)
    for b, gone in zip(boards, back):
        if gone or exitsigns._on_deck(b[0:2], decks, 1.5):
            continue
        first, n = int(b[10]), int(b[11])
        mine = krows[first:first + n]
        # the country's style: where the board's first place is
        cc = next((pl.cc[int(r[i])] for r in mine for i in (5, 7) if r[i] >= 0), None)
        style = st["countries"].get(cc)
        if style is None:
            continue
        # an AU board's arm that is a link with posted text says it (rows keyed by their index on the board)
        links = link_rows(dests(), b[8], b[9], math.degrees(dmath.atan2(b[3], b[2])) % 360.0, mine) if cc == "AU" else {}
        town = is_town(b)       # (a small board: the local name only, no plates, on a pole or a stand of its own)
        content = [c for c in (_row_content(style, r, table, pl, factor, rounding, show_en and not town, not town, links.get(i))
                               for i, r in enumerate(mine)) if c]
        if not content:
            continue
        plate_keys = sorted({k for _, marks, _ in content for _, k, _ in marks})
        flat = [(t, [(k, txt) for _, k, txt in marks], dests) for t, marks, dests in content]
        if len(faces) >= MAX_FACES:
            break
        kind = kinds[int(b[7])]
        name, tex, w, h = _face(out_dir, vfs_dir, style, plate_keys, kind, flat, town_cfg if town else face_cfg)
        if name not in mats_of:
            mats_of[name] = len(materials)
            materials.append(name)
            faces[name] = tex
        keep.append((b, mats_of[name], w, h))
    if not keep:
        return None, {}
    pts = np.vstack([np.array([k[0][0:2] for k in keep]), np.array([k[0][4:6] for k in keep])])
    la, lo, _ = frame.enu_to_geodetic(pts[:, 0], pts[:, 1], 0.0)
    hz = np.asarray(elev(la, lo), np.float64).ravel()
    z = np.asarray(frame.geodetic_to_enu(la, lo, hz)[2], np.float64).ravel()
    n = len(keep)
    import citysigns
    poles = None
    if any(is_town(k[0]) for k in keep):
        parts = [citysigns.geo_poles_near(out_dir, frame, box)]
        if aid is not None:
            parts.append(citysigns.poles_near(out_dir, aid, tx, ty))
        poles = citysigns._sorted([p for p in parts if len(p)])
    side = -1.0 if left_hand else 1.0
    for i, (b, mat, w, h) in enumerate(keep):
        x, y, zg, zr, mount, mode = b[0], b[1], z[i], z[n + i], st["placement"]["mount_m"], -1.0
        if is_town(b):
            # a town board hangs on the nearest pole of the roadside (its ground is the pole's own), else stands alone
            jx, jy, _ = frame.geodetic_to_enu(b[9], b[8], 0.0)
            hit = citysigns.pick(poles, b, (float(jx), float(jy)), left_hand)
            mount, mode = st["placement"]["town_mount_m"], 1.0
            if hit is not None:
                x, y, zg = hit
                zr, mode = zg, 0.0
        signs.append([x, y, zg, zr, b[2], b[3], w, h, mat, mount, mode, side])
    p, t, uv, mi = fast._ef.dirsign_mesh(np.ascontiguousarray(signs, np.float64), [float(box[0]), float(box[1]), 0.0])
    if not len(t):
        return None, {}
    return (p, t, uv, materials, mi), faces
