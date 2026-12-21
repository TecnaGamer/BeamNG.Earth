"""India's street and roadside trees (the user, 2026-12-21: "use neem and peepal style street trees there ... a large
variety of UP specific or North specific trees").

The canopy map (Meta's CHM) reads an Indian street as dozens of 1-3 m tops (pruned crowns, shrubs, hedges, washing lines),
which the generic groups drew as bushes at true ground level: "trees submerged in the ground", and a town street of
bushes. The generic groups are also the eastern US's oaks and Douglas firs. Over South Asia (INDIA_BOX) this module,
applied after vegetation.regional() has chosen the generic groups (Python: the Rust kernel is not rebuilt), changes:

  - a top under LOW_TOP_M in built-up land (WorldCover 50) or tree cover (10) is kept for LOW_KEEP of them by hash, the
    rest dropped (the clutter that read as bushes);
  - a top of LOW_TOP_M to TREE_MIN_M there becomes a small street tree, raised to about STREET_TOP_M;
  - the broadleaf trees choose an Indian species by their context (vegetation.py passes it in): the street trees of
    built-up land a neem / peepal / gulmohar / mango mix; outside towns beside a motorway, trunk or primary road mostly
    eucalyptus (safeda); cropland mostly mango (orchards) and neem; village groves on the plains a mixed grove; a
    banyan on SOME large tall tops (BANYAN_SHARE, from BANYAN_MIN_M) in any of them.
The choices are by the hashes of the canopy's global pixel (vegetation._hash01), nothing else: the same on every machine
and run. Outside the box nothing changes (vegetation.py calls it only for a cell inside the box).

The groups are trees.lua's CATALOG groups of inTreeAssets.lua (tools/build_india_trees.py); an older mod without them
draws the generic deciduous tree for the unknown name.
"""
import numpy as np

VERSION = 1

# south, west, north, east (degrees): the Indian subcontinent. Not the border data (countrybounds): that file is
# fetched at run time and a cell's trees must not depend on whether it has arrived.
INDIA_BOX = (6.0, 68.0, 36.0, 98.0)
NAMES = ("in_neem", "in_peepal", "in_mango", "in_gulmohar", "in_banyan", "in_eucalyptus")
NEEM, PEEPAL, MANGO, GULMOHAR, BANYAN, EUCALYPTUS = range(6)

BUILT, TREE, CROP = 50, 10, 40          # WorldCover classes (vegetation.WC)
LOW_TOP_M = 2.0
TREE_MIN_M = 3.0
LOW_KEEP = 0.20
STREET_TOP_M = 4.5
STREET_TOP_SPREAD_M = 0.6
BANYAN_SHARE = 0.03
BANYAN_MIN_M = 12.0
GROVE_MAX_LAT = 29.5            # village groves (tree cover with a mixed grove) on the plains, not the Himalayan forest
GROVE_MAX_M = 16.0
# species shares by context, in NAMES' order (neem, peepal, mango, gulmohar, banyan (own rule), eucalyptus)
MIX = {
    "street": (0.36, 0.24, 0.20, 0.14, 0.0, 0.06),
    "highway": (0.20, 0.08, 0.10, 0.07, 0.0, 0.55),
    "crop": (0.35, 0.05, 0.55, 0.00, 0.0, 0.05),
    "grove": (0.30, 0.10, 0.35, 0.05, 0.0, 0.20),
}
MIX_CUM = {k: np.cumsum(v) / sum(v) for k, v in MIX.items()}
# salts of vegetation._hash01 (the canopy pixel's): kept clear of the ones it uses (1-7, 29, 41, 42)
SALT_KEEP, SALT_PICK, SALT_BANYAN, SALT_HEIGHT = 61, 62, 63, 64


def in_box(lat, lon):
    s, w, n, e = INDIA_BOX
    lat, lon = np.asarray(lat, np.float64), np.asarray(lon, np.float64)
    return (lat >= s) & (lat <= n) & (lon >= w) & (lon <= e)


def cell_in_box(lat0, lon0, lat1, lon1):
    """Whether any of a cell's box (degrees) is inside INDIA_BOX."""
    s, w, n, e = INDIA_BOX
    return not (lat1 < s or lat0 > n or lon1 < w or lon0 > e)


def apply(group, th, lat, lon, lcls, near_major, u_keep, u_pick, u_banyan, u_height, base_ids, replace):
    """The Indian rules for a cell's tops (arrays, one per top): returns (keep, th, group, is_tree).

    group: the generic group ids regional() chose; th: the canopy heights (m); lcls: the WorldCover classes;
    near_major: bool, beside a motorway / trunk / primary road (vegetation._mask_major); u_*: hashed [0, 1) per top
    (the pixel's: u_keep for the thinning, u_pick for the species, u_banyan, u_height the street trees' spread);
    base_ids: the group id of NAMES[0] (the others follow); replace: the generic broadleaf group ids a species takes
    the place of. Tops outside INDIA_BOX come out as they went in."""
    group = np.asarray(group).copy()
    th0 = np.asarray(th, np.float64)
    th = th0.copy()
    lcls = np.asarray(lcls)
    ind = in_box(lat, lon)
    urban_or_tree = (lcls == BUILT) | (lcls == TREE)
    low = ind & urban_or_tree & (th < LOW_TOP_M)
    keep = ~(low & (np.asarray(u_keep) >= LOW_KEEP))
    mid = ind & urban_or_tree & (th >= LOW_TOP_M) & (th < TREE_MIN_M)
    th[mid] = STREET_TOP_M + (np.asarray(u_height, np.float64)[mid] - 0.5) * STREET_TOP_SPREAD_M
    is_tree = th >= TREE_MIN_M
    tree = ind & is_tree & keep
    built = tree & (lcls == BUILT)
    major = tree & ~built & np.asarray(near_major, bool) & (lcls != CROP)
    crop = tree & ~built & ~major & (lcls == CROP)
    grove = (tree & ~built & ~major & ~crop & (lcls == TREE) & (np.asarray(lat) <= GROVE_MAX_LAT)
             & (th <= GROVE_MAX_M))
    # (a mid top: whatever group regional() gave the bush it was, a street tree now)
    generic = np.isin(group, list(replace)) | mid
    u = np.asarray(u_pick, np.float64)
    for ctx, sel in (("street", built), ("highway", major), ("crop", crop), ("grove", grove)):
        sel = sel & generic
        if sel.any():
            pick = np.searchsorted(MIX_CUM[ctx], u[sel], side="right").clip(0, len(NAMES) - 1)
            group[sel] = base_ids + pick
    big = (built | major | crop | grove) & generic & (th >= BANYAN_MIN_M) & (np.asarray(u_banyan) < BANYAN_SHARE)
    group[big] = base_ids + BANYAN
    stay = mid & (group < base_ids)       # (a mid top no context gave a species: the bush it was)
    th[stay] = th0[stay]
    return keep, th, group, th >= TREE_MIN_M
