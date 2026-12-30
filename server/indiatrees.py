"""India's street and roadside trees (the user, 2026-12-21: "use neem and peepal style street trees there ... a large
variety of UP specific or North specific trees").

The canopy map (Meta's CHM) reads an Indian street as dozens of 1-3 m tops (pruned crowns, shrubs, hedges, washing lines),
which the generic groups drew as bushes at true ground level: "trees submerged in the ground", and a town street of
bushes. The generic groups are also the eastern US's oaks and Douglas firs. Over South Asia (INDIA_BOX) this module,
applied after the vegetation's species choices (regional(), the species rules, the open twins), changes:

  - a top under LOW_TOP_M in built-up land (WorldCover 50) or tree cover (10) is kept for LOW_KEEP of them by hash, the
    rest dropped (the clutter that read as bushes);
  - a bush of LOW_TOP_M to TREE_MIN_M there becomes a small street tree, raised to about STREET_TOP_M, where one of the
    contexts below then gives it a species (elsewhere, as in the hills' forests, it stays, and none is thinned);
  - the broadleaf trees take an Indian species by their context (vegetation.py passes it in): the street trees of
    built-up land a neem / peepal / gulmohar / mango mix; outside towns beside a motorway, trunk or primary road mostly
    eucalyptus (safeda); cropland mostly mango (orchards) and neem; village groves on the plains a mixed grove (the
    tall ones peepal and eucalyptus), and so the trees of open grass, scrub and bare land there; a
    banyan on SOME large tall tops (BANYAN_SHARE, from BANYAN_MIN_M) in any of them.
The choices are by the hashes of the canopy's global pixel (vegetation._hash01), nothing else: the same on every machine
and run. Outside the box nothing changes (vegetation.py calls it only for a cell inside the box).

The groups are trees.lua's CATALOG groups of inTreeAssets.lua (tools/build_india_trees.py); an older mod without them
draws the generic deciduous tree for the unknown name.
"""
import hashlib
import json
import os

import numpy as np

VERSION = 5                     # 3: the plains' tall groves and open land (PLAINS_MAX_LAT, GROVE_TALL_MAX_M); 4: the
# windows' bounds on the rows' 0.1 m (no tree drawn at its native height), 2-3 m tops thinned only where they become
# trees and only bushes of them, the groups of the species rules (tropical, savanna, open twins), outside India as it was;
# 5: no stock conifer on the plains (no_conifers)
# BNE_IN_TREES: on by default; off gives the stock groups (the generic ones), byte for byte. Keyed with the build switches
# only when off (revisit.KEYED_ONLY_OFF), so a cell built either way is kept apart.
ON = os.environ.get("BNE_IN_TREES", "on").strip().lower() not in {"off", "false", "0", "no"}

# south, west, north, east (degrees): the Indian subcontinent, a prefilter only (a cell outside it is not looked at). A top
# gets the Indian rules only where the border data (countrybounds) says "IN": Pakistan, Nepal, Bhutan, Bangladesh, Sri
# Lanka, Myanmar, Afghanistan and Tibet keep the stock trees, and so does everywhere without border data (not fetched
# yet, offline). The border signature is in the vegetation cells' key (vegetation._ident), so a cell built before the
# data arrived is built again.
INDIA_BOX = (6.0, 68.0, 36.0, 98.0)
NAMES = ("in_neem", "in_peepal", "in_mango", "in_gulmohar", "in_banyan", "in_eucalyptus")
NEEM, PEEPAL, MANGO, GULMOHAR, BANYAN, EUCALYPTUS = range(6)

# the native heights (m) of each group's shapes, in trees.lua's CATALOG order (inTreeAssets.lua; test_india_trees checks)
HEIGHTS = ((8.5, 11.0), (15.0, 17.0), (12.0,), (9.0,), (18.0,), (22.0,))
# a shape is drawn only at WIN_LO .. WIN_HI of its native height (a crowned tree scaled to 0.3 reads as a bonsai); the
# bounds are a little inside the stated 0.65 .. 1.35
WIN_LO, WIN_HI = 0.66, 1.34
BANYAN_MAX_M = 20.0             # a banyan is never drawn taller (a town's banyan is not a 30 m tree)
BANYAN_TOP_MAX_M = 22.0         # the tallest top that becomes one (its window and cap then hold)


def _window(nat):
    """(lo, hi) arrays of a group's shapes' windows on the rows' 0.1 m: the lower bound rounded up, the upper down, so
    a height clamped into them stays in them once written (5.61 written as 5.6 was outside: the neem drawn at 8.5 m)."""
    n = np.asarray(nat, np.float64)
    return np.ceil(WIN_LO * n * 10.0 - 1e-6) / 10.0, np.floor(WIN_HI * n * 10.0 + 1e-6) / 10.0


WINDOWS = tuple(_window(n) for n in HEIGHTS)
TROPIC_LAT, EVERGREEN_MIN_M = 23.5, 12.0     # south of it a tall evergreen (apply's evergreen) is the forest's own
YOUNG_GULMOHAR_SHARE = 0.3      # of the young trees (tops under every big shape's window) that are gulmohar, not neem

BUILT, TREE, CROP = 50, 10, 40          # WorldCover classes (vegetation.WC)
OPEN = (20, 30, 60)                     # shrubland, grassland, bare ground
LOW_TOP_M = 2.0
TREE_MIN_M = 3.0
LOW_KEEP = 0.20
STREET_TOP_M = 4.5
MID_KEEP = 0.65             # of the 2-3 m tops are made trees (the rest dropped by hash): the user's 9-tile area had 65.2k trees
                            # and 14.0k such tops, so +14 % trees, not +21 % (the plants' draw cost, the user: frame drops)
STREET_TOP_SPREAD_M = 0.6
BANYAN_SHARE = 0.03
BANYAN_MIN_M = 12.0
GROVE_MAX_LAT = 29.5            # village groves (tree cover with a mixed grove) on the plains, not the Himalayan forest
GROVE_MAX_M = 16.0
# On the plains proper a grove is one whatever its height, and so is a tree in open land: the stock broadleaves left there
# (measured at Rupaidiha, 25 cells: 2,393 trees of tree cover, all over 16 m, median 19) stood bare in winter among green
# ones. Up to the tallest window's top (eucalyptus, WIN_HI x 22 m); a taller top stays stock. The plains: south of the
# Himalaya's foothills (PLAINS_MAX_LAT), without the eastern hills (Darjeeling, Sikkim, Bhutan's edge, Arunachal)
GROVE_TALL_MAX_M = 29.4
PLAINS_MAX_LAT = 29.0
EAST_HILLS = (26.7, 87.9)       # north of and east of this (lat, lon): no plains
PINE_EAST_LON = 89.5            # east of it the north-east, whose hills (Khasi, Naga, Manipur) do have pines
# species shares by context, in NAMES' order (neem, peepal, mango, gulmohar, banyan (own rule), eucalyptus)
MIX = {
    "street": (0.36, 0.24, 0.20, 0.14, 0.0, 0.06),
    "highway": (0.20, 0.08, 0.10, 0.07, 0.0, 0.55),
    "crop": (0.35, 0.05, 0.55, 0.00, 0.0, 0.05),
    "grove": (0.30, 0.10, 0.35, 0.05, 0.0, 0.20),
    "tall_grove": (0.0, 0.60, 0.0, 0.0, 0.0, 0.40),      # (over GROVE_MAX_M only these two have a shape)
}
MIX_CUM = {k: np.cumsum(v) / sum(v) for k, v in MIX.items()}
# salts of vegetation._hash01 (the canopy pixel's): kept clear of the ones it uses (1-7, 29, 41, 42)
SALT_KEEP, SALT_PICK, SALT_BANYAN, SALT_HEIGHT = 61, 62, 63, 64


def in_box(lat, lon):
    s, w, n, e = INDIA_BOX
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    return (lat >= s) & (lat <= n) & (lon >= w) & (lon <= e)


def in_country(lat, lon):
    """Per point (arrays): inside the box and the bundled borders say India (countrybounds "IN"). No border data, a
    point the data does not place, or a lookup that fails: False (the stock trees; a failed one also faults the build
    asking, germany.codes_at)."""
    lat = np.atleast_1d(np.asarray(lat, np.float64))
    lon = np.atleast_1d(np.asarray(lon, np.float64))
    out = np.zeros(len(lat), bool)
    idx = np.flatnonzero(in_box(lat, lon))
    if len(idx):
        import germany
        codes = germany.codes_at(np.stack([lat[idx], lon[idx]], axis=1))
        out[idx] = np.fromiter((c == "IN" for c in codes), bool, len(idx))
    return out


def border_ident():
    """The part of a cell's identity India's rules add for a cell in the box: the rules' VERSION and the border file's
    own content (not the regional build's stamp: another regional file's republish rebuilds no cell). "" without border
    data (the stock trees whatever the rules: the identity stays what it was, and the data arriving moves it); None when
    the lookup failed (germany._index: the cell is not kept)."""
    import countrybounds
    import germany
    cb = germany._index()
    if cb is None:
        return None
    if isinstance(cb, countrybounds.Absent):
        return ""
    text = json.dumps([VERSION, countrybounds.file_signature()])
    return "-in" + hashlib.sha256(text.encode()).hexdigest()[:12]


def on_plains(lat, lon):
    """Per point (arrays): the plains, where tall groves and open land's trees are Indian too (GROVE_TALL_MAX_M)."""
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    return (lat <= PLAINS_MAX_LAT) & ~((lat >= EAST_HILLS[0]) & (lon >= EAST_HILLS[1]))


def no_conifers(lat, lon):
    """Per point (arrays): the plains and the peninsula, where no pine or fir grows wild (the leaf-type map's conifers
    there are misread mango and eucalyptus): a stock conifer takes an Indian species as the broadleaves do."""
    return on_plains(lat, lon) & (np.asarray(lon, np.float64) < PINE_EAST_LON)


def cell_in_box(lat0, lon0, lat1, lon1):
    """Whether any of a cell's box (degrees) is inside INDIA_BOX."""
    s, w, n, e = INDIA_BOX
    return not (lat1 < s or lat0 > n or lon1 < w or lon0 > e)


def _fits(h):
    """(n, len(NAMES)) bool: whether some shape of the species has h (m, array, on the rows' 0.1 m) in its window
    (WINDOWS). The banyan's column is False (its own rule)."""
    h = np.round(np.asarray(h, np.float64), 1)[:, None]
    out = np.zeros((len(h), len(NAMES)), bool)
    for g, (lo, hi) in enumerate(WINDOWS):
        if g != BANYAN:
            out[:, g] = ((h >= lo[None, :]) & (h <= hi[None, :])).any(axis=1)
    return out


def _pick(ctx, h, u):
    """The species index of each top of height h (m) by its hash u: the context's MIX shares of the species that have a
    shape whose window admits h, renormalised. None fit: -1 for a top below every window (a young tree: neem, gulmohar),
    and the whole mix for one above them (the clamp in _fit brings it down)."""
    h = np.asarray(h, np.float64)
    w = np.asarray(MIX[ctx], np.float64)[None, :] * _fits(h)
    tot = w.sum(axis=1)
    cum = np.cumsum(w, axis=1) / np.maximum(tot, 1e-12)[:, None]
    pick = (np.asarray(u, np.float64)[:, None] >= cum).sum(axis=1).clip(0, len(NAMES) - 1)
    none = tot <= 0
    if none.any():
        above = none & (np.round(h, 1) > max(hi.max() for _, hi in WINDOWS))
        pick[above] = np.searchsorted(MIX_CUM[ctx], np.asarray(u, np.float64)[above], side="right").clip(0, len(NAMES) - 1)
        pick[none & ~above] = -1
    return pick


def apply(group, th, lat, lon, lcls, near_major, u_keep, u_pick, u_banyan, u_height, base_ids, replace, rank=None,
          keep_groups=(), india=None, evergreen=(), hill_forest=(), bushes=(), is_tree=None):
    """The Indian rules for a cell's tops (arrays, one per top): returns (keep, th, group, is_tree).

    group: the group ids chosen so far (regional(), the species rules); th: the canopy heights (m); lcls: the WorldCover
    classes; near_major: bool, beside a motorway / trunk / primary road (vegetation._mask_major); u_*: hashed [0, 1) per
    top (the pixel's: u_keep for the thinning, u_pick for the species, u_banyan, u_height the street trees' spread);
    base_ids: the group id of NAMES[0] (the others follow); replace: the broadleaf group ids a species takes the place
    of; keep_groups: stock groups never replaced or raised, in any context, but on the plains (no_conifers), where they
    are replaced too (the conifers: Himalayan deodar and pine forest beside a road stays); evergreen: groups that south of the tropic, EVERGREEN_MIN_M and taller, stay in tall
    groves and open land (the Western Ghats' forest is no peepal and eucalyptus); hill_forest: groups left alone in tree
    cover and open land (the hills' evergreen forests); bushes: the only groups besides replace a 2-3 m top is made a
    street tree from (a rock, a dead tree or a desert bush is not one); is_tree: bool per top as the vegetation has it
    (None: th >= TREE_MIN_M); india: bool per top, the Indian rules apply (None: in_country(lat, lon)).
    Tops outside India's border come out as they went in."""
    group = np.asarray(group).copy()
    th0 = np.asarray(th, np.float64)
    th = th0.copy()
    lat = np.broadcast_to(np.asarray(lat, np.float64), th.shape)
    lcls = np.asarray(lcls)
    is_tree = (th0 >= TREE_MIN_M) if is_tree is None else np.array(is_tree, bool)
    ind = in_country(lat, lon) if india is None else np.asarray(india, bool)
    kept = np.isin(group, list(keep_groups))
    misread = kept & ind & no_conifers(lat, lon)
    stock = kept & ~misread
    south_forest = np.isin(group, list(evergreen)) & (lat < TROPIC_LAT) & (th0 >= EVERGREEN_MIN_M)
    forest = np.isin(group, list(hill_forest))
    near_major = np.asarray(near_major, bool)
    built = lcls == BUILT
    major = ~built & near_major & (lcls != CROP)
    crop = ~built & ~major & (lcls == CROP)
    rural = ~built & ~major & ~crop

    def groves(h):
        grove = rural & (lcls == TREE) & (lat <= GROVE_MAX_LAT) & (h <= GROVE_MAX_M) & ~forest
        plains = (rural & on_plains(lat, lon) & (h <= GROVE_TALL_MAX_M) & ((lcls == TREE) | np.isin(lcls, OPEN))
                  & ~south_forest & ~forest)
        tall = plains & (h > GROVE_MAX_M)
        return (grove | plains) & ~tall, tall

    urban_or_tree = built | (lcls == TREE)
    low = ind & urban_or_tree & (th < LOW_TOP_M)
    keep = ~(low & (np.asarray(u_keep) >= LOW_KEEP))
    # a 2-3 m top becomes a small tree only where a context then gives it a species: elsewhere it stays, all of them
    raised = STREET_TOP_M + (np.asarray(u_height, np.float64) - 0.5) * STREET_TOP_SPREAD_M
    mid = (ind & urban_or_tree & ~stock & np.isin(group, list(bushes) + list(replace))
           & (th >= LOW_TOP_M) & (th < TREE_MIN_M))
    mid &= built | major | groves(raised)[0]
    keep &= ~(mid & (np.asarray(u_keep) >= MID_KEEP))
    th[mid] = raised[mid]
    is_tree[mid] = True
    tree = ind & is_tree & keep
    built, major, crop = built & tree, major & tree, crop & tree
    grove, tall = groves(th)
    grove, tall = grove & tree, tall & tree
    generic = (np.isin(group, list(replace)) & ~stock) | misread | mid
    u = np.asarray(u_pick, np.float64)
    for ctx, sel in (("street", built), ("highway", major), ("crop", crop), ("grove", grove), ("tall_grove", tall)):
        sel = sel & generic
        if sel.any():
            pick = _pick(ctx, th[sel], u[sel])
            group[sel] = base_ids + np.where(pick < 0, NEEM, pick)       # (a top below every window: a young neem)
    big = ((built | major | crop | grove | tall) & generic & (th >= BANYAN_MIN_M) & (th <= BANYAN_TOP_MAX_M)
           & (np.asarray(u_banyan) < BANYAN_SHARE))
    group[big] = base_ids + BANYAN
    if rank is not None:
        group, th = _fit(group, th, np.asarray(rank, np.float64), tree, base_ids, u)
    return keep, th, group, is_tree


def lua_pick(natives, h, rank):
    """The index into natives (a group's shape heights, catalog order) trees.lua's M.pick takes for items of height h
    (arrays) and rank: those within 0.8 .. 1.25 of h, else 0.6 .. 1.6, picked by floor(rank * 7919) % count, else the
    nearest. h is the row's (0.1 m) and rank its (4 decimals) rounding."""
    n = np.asarray(natives, np.float64)[None, :]
    h = np.asarray(h, np.float64)[:, None]
    pick = np.floor(np.asarray(rank, np.float64) * 7919.0).astype(np.int64)
    r1 = (n >= h * 0.8) & (n <= h * 1.25)
    r2 = (n >= h * 0.6) & (n <= h * 1.6)
    cand = np.where(r1.any(axis=1)[:, None], r1, r2)
    cnt = cand.sum(axis=1)
    ratio = n / np.maximum(h, 0.1)
    nearest = np.maximum(ratio, 1.0 / ratio).argmin(axis=1)         # (|log ratio| smallest, no log)
    want = pick % np.maximum(cnt, 1)
    order = np.cumsum(cand, axis=1) - 1
    hit = (cand & (order == want[:, None])).argmax(axis=1)
    return np.where(cnt > 0, hit, nearest)


def scale_of(group_idx, h, rank):
    """The scale trees.lua draws India items at: h (as written: 0.1 m) over the picked shape's native height."""
    h = np.round(np.asarray(h, np.float64), 1)
    rank = np.round(np.asarray(rank, np.float32).astype(np.float64), 4)
    out = np.ones(len(h))
    for g, nat in enumerate(HEIGHTS):
        m = np.asarray(group_idx) == g
        if m.any():
            k = lua_pick(nat, h[m], rank[m])
            out[m] = h[m] / np.asarray(nat)[k]
    return out


def _fit(group, th, rank, sel, base_ids, u_pick):
    """The India trees of sel with heights in their shapes' windows (WIN_LO .. WIN_HI of the native height the mod will
    pick for them, scale_of), banyans capped at BANYAN_MAX_M: a young tree (shorter than every shape of its species'
    window) is a neem or gulmohar, the group's smallest shapes; a height out of its shape's window is clamped into it."""
    group = group.copy()
    th = th.copy()
    sp = group.astype(np.int64) - base_ids
    sel = sel & (sp >= 0) & (sp < len(HEIGHTS))
    if not sel.any():
        return group, th
    rank = np.round(np.asarray(rank, np.float32).astype(np.float64), 4)     # (the row's: Items holds float32)
    now = np.round(th, 1)
    smallest = np.array([lo.min() for lo, _ in WINDOWS])
    # (a species whose smallest shape's window is above the top: a young tree, a neem or gulmohar)
    young = sel & ~np.isin(sp, (NEEM, GULMOHAR)) & (now < smallest[np.clip(sp, 0, len(HEIGHTS) - 1)])
    gul_ok = now >= smallest[GULMOHAR]
    to_gul = young & gul_ok & (u_pick < YOUNG_GULMOHAR_SHARE)
    group[young] = base_ids + 0
    group[to_gul] = base_ids + 3
    sp = group.astype(np.int64) - base_ids
    for g, nat in enumerate(HEIGHTS):
        m = np.flatnonzero(sel & (sp == g))
        if not len(m):
            continue
        nat = np.asarray(nat, np.float64)
        lo, hi = WINDOWS[g]
        if g == BANYAN:
            hi = np.minimum(hi, BANYAN_MAX_M)
        h = np.round(th[m], 1)
        r = rank[m]
        for _ in range(2):
            k = lua_pick(nat, h, r)
            h = np.clip(h, lo[k], hi[k])
        k = lua_pick(nat, h, r)
        bad = (h < lo[k]) | (h > hi[k])
        if bad.any():           # (the clamp moved the pick: its own height always stays in its window)
            h[bad] = np.minimum(nat[k][bad], BANYAN_MAX_M) if g == BANYAN else nat[k][bad]
        th[m] = h
    return group, th
