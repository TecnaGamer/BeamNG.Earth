"""Corrections to New Zealand map outlines, measured by hand (Waipukurau, 2026-12-20).

Many of the town's OpenStreetMap buildings are drawn some 4 m west and north of where they stand, which put the main
street's shops in the parking bays. Measured against Land Information New Zealand's aerial photos (LINZ, CC BY 4.0:
central-hawkes-bay_2017-2018_0.1m). The same photos show the shopping street's outlines include their verandahs (the
parked cars are against the roof's edge), so those buildings' walls stand VERANDAH_M back from the outline's front.

Keyed by the map's source record (OSM way @ version): a way since edited in OpenStreetMap has a new version and is
taken as it comes, so a fix made there is not applied twice. Bump roadwidth.WALLS_VERSION when the lists change.
"""
import numpy as np

VERANDAH_M = 2.5
# metres of a degree at Waipukurau (-39.996): east, north (constants: no platform maths)
M_PER_DEG = (85400.0, 111040.0)

# ((metres east, metres north), records)
_MOVES = (
    ((3.8, -4.4), """
        w303929470@5 w303929531@4 w373841178@2 w373841180@1 w373841182@1 w373841187@1 w373841188@1 w373841189@1
        w373841193@1 w373841195@1 w373841199@1 w373841203@1 w373841204@1 w373841207@1 w373841208@1 w373841209@1
        w373841211@1 w373841213@1 w373841216@1 w373841219@1 w373841225@1 w373841236@1 w373841238@1 w373841242@1
        w373841243@1 w373841256@1 w373841257@1 w373841261@1 w373841263@1 w373841265@1 w373841267@1 w373841270@1
        w373841275@1 w373841278@2 w373841279@1 w373841281@1 w373841283@1 w373841284@1 w373841288@1 w373841289@1
        w373841292@1 w373841295@1 w373841297@1 w373841298@2 w373841302@1 w373841303@1 w373841305@1 w373841309@1
        w373841310@1 w373841312@1 w373841315@1 w373841321@1 w373841324@1 w373841325@1 w373841327@1 w373841336@1
        w373841338@1 w373841342@1 w373841343@1 w373841344@1 w373841346@1 w373841347@1 w373841349@2 w373841350@1
        w373841351@1 w373841352@1 w373841354@1 w373841355@1 w373841356@1 w373841357@1 w373841358@1 w373841359@1
        w373841360@1 w373841361@1 w373841362@1 w373841363@1 w373841365@1 w373841366@1 w373841368@1 w373841369@1
        w373841371@1 w373841373@1 w373841376@1 w373841377@1 w373841378@1 w373841380@1 w373841381@1 w373841384@1
        w373841385@1 w373841387@1 w373841389@1 w373841390@1 w373841391@1 w373841392@1 w373841393@1 w373841394@1
        w373841397@1 w373841399@1 w373841401@1 w373841402@1 w373841403@1 w373841406@1 w373841408@1 w373841411@1
        w373842298@1 w373842300@1 w373842301@1 w373842302@1 w373842303@1 w373842304@1 w373842305@1 w373842306@1
        w373842307@1 w373842309@1 w373842310@1 w373842311@1 w373842312@1 w373842313@1 w373842314@1"""),
    ((3.6, -2.8), """
        w373841179@1 w373841258@1"""),
    ((4.4, -2.4), """
        w373841249@1 w373841322@1"""),
    ((3.2, -2.0), """
        w373841230@1"""),
    ((3.6, -2.4), """
        w373841286@1"""),
    ((0.8, -2.8), """
        w303929465@1"""),
    ((2.8, -4.8), """
        w373841372@1"""),
    ((3.6, -2.0), """
        w373841335@1"""),
    ((2.8, -1.2), """
        w373841276@1"""),
    ((4.8, -3.6), """
        w373841386@1"""),
    ((5.2, -4.8), """
        w373841404@1"""),
    ((4.0, -2.4), """
        w373841190@1"""),
    ((4.4, -3.2), """
        w373841250@1"""),
    ((2.4, -4.4), """
        w373841407@1"""),
    ((2.8, -2.8), """
        w303929579@2"""),
    ((1.6, -2.4), """
        w303929544@1"""),
    ((5.2, -0.4), """
        w373841308@1"""),
    ((3.2, -2.8), """
        w373841186@2"""),
    ((1.2, -4.0), """
        w303929515@1"""),
)
# ((east, north: the unit vector from the building to its street), records): the shopping stretch of Ruataniwha Street
_FRONTS = (
    ((-0.265, -0.964), """
        w373841352@1"""),
    ((-0.242, -0.97), """
        w373841317@3"""),
    ((-0.241, -0.97), """
        w373841277@2"""),
    ((-0.22, -0.975), """
        w373841343@1 w373841399@1"""),
    ((-0.213, -0.977), """
        w373841178@2 w373841201@2 w373841207@1 w373841267@1 w373841283@1 w373841350@1 w373841351@1 w373841359@1
        w373841391@1"""),
    ((-0.208, -0.978), """
        w373841288@1 w373841346@1 w373841358@1 w373841390@1 w373841401@1"""),
    ((-0.094, -0.996), """
        w373841355@1"""),
    ((0.208, 0.978), """
        w373841394@1"""),
    ((0.213, 0.977), """
        w373841187@1 w373841204@1 w373841292@1 w373841303@1 w373841336@1 w373841344@1 w373841347@1 w373841354@1
        w373841357@1 w373841366@1 w373841368@1 w373841377@1 w373841384@1 w373841387@1 w373841389@1"""),
    ((0.22, 0.975), """
        w373841327@1 w373841356@1 w373841360@1 w373841363@1 w373841373@1 w373841378@1 w373841411@1"""),
    ((0.238, 0.971), """
        w303929568@1"""),
    ((0.265, 0.964), """
        w373841208@1 w373841397@1"""),
    ((0.557, 0.831), """
        w373841186@2"""),
)
MOVES = {rec: off for off, recs in _MOVES for rec in recs.split()}
FRONTS = {rec: n for n, recs in _FRONTS for rec in recs.split()}


def apply(f):
    """The buildings layer f with its listed outlines moved (in place: a layer just decoded, not yet shared)."""
    records = f.attrs.get("src_record") if f is not None and len(f) else None
    if records is None:
        return f
    rows = [(i, MOVES[r]) for i, r in enumerate(records.tolist()) if r in MOVES]
    if not rows:
        return f
    f.lonlat = np.array(f.lonlat, np.float64)
    f.en = None if f.en is None else np.array(f.en, np.float64)
    centres = [c for c in ("cx", "cy") if c in f.attrs]
    for c in centres:
        f.attrs[c] = np.array(f.attrs[c])
    for i, (east, north) in rows:
        a, b = (int(f.coord_off[f.ring_off[f.part_off[k]]]) for k in (i, i + 1))
        deg = (east / M_PER_DEG[0], north / M_PER_DEG[1])
        f.lonlat[a:b] += deg
        if f.en is not None:
            f.en[a:b] += (east, north)
        for c in centres:
            f.attrs[c][i] += deg[c == "cy"]
    f.__dict__.pop("_xy_in", None)
    return f


def set_back(ring, n):
    """ring ((k, 2) metres, open) with its front, toward n, cut back VERANDAH_M: ring itself when nothing sensible is
    left."""
    ring = np.asarray(ring, np.float64)
    along = ring[:, 0] * n[0] + ring[:, 1] * n[1]
    cut = float(along.max()) - VERANDAH_M
    out = []
    for i in range(len(ring)):
        j = (i + 1) % len(ring)
        a, b = float(along[i]) - cut, float(along[j]) - cut
        if a <= 0.0:
            out.append(ring[i])
        if (a < 0.0 < b) or (b < 0.0 < a):
            out.append(ring[i] + (ring[j] - ring[i]) * (a / (a - b)))
    return np.array(out) if len(out) >= 3 else ring
