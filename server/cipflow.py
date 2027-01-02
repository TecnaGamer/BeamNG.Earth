"""Optional lane counts for the provisional terrain worker.

The final classifier, paint, junction smoothing and flattening all run as usual.
Only the two roadnet lane solves are shared. No data from this module is needed
to interpret existing packs or to build a block on a miss.
"""
import hashlib
import json
import logging
import struct

import cipfacts
import mapcells
import revisit
import roads

log = logging.getLogger("earthd.cipflow")
_HEADER = struct.Struct("<HH32s")
_REPAIR = struct.Struct("<HH32s")
_MAX_REPAIRS = 16
_MAX_CONTEXT = 256


def identity(md, cell):
    build = getattr(getattr(md, "cip", None), "build", None)
    if not build or getattr(md, "MEASURING", False):
        return None
    parts = ("lane-flow1", revisit.code_key(), roads.FACTS_FORMAT, roads.RAMP_LANE_RULE,
             build, str(cell), md.versions())
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def halo(cell):
    # The home solve can move one cell, its local solve reads one ring
    # and the width rule can ask for a home copy one ring farther out.
    cells = {cell}
    for _ in range(3):
        cells.update({n for c in cells for n in c.neighbours()})
    return cells


def sources(md, cells, repairs):
    """Reject local overrides except explicitly pinned repairs in the preparation run."""
    build = md.cip.build
    for cell in cells:
        if not cipfacts.allowed(cell):
            return False
        stamp = md.roads_stamp(str(cell))
        if cell not in repairs:
            if stamp != f"cip {build} {cell}":
                return False
        else:
            if not stamp or stamp.startswith("cip "):
                return False
            path = md.path(cell, "roads")
            try:
                if stamp != md._stamp(path):
                    return False
                with open(path, "rb") as f:
                    if hashlib.file_digest(f, "sha256").digest() != repairs[cell]:
                        return False
                if stamp != md._stamp(path):
                    return False
            except OSError:
                return False
    return True


def _order(feats):
    # A count indexes the joined layer, including the split lane sections.
    return hashlib.sha256(json.dumps(list(map(str, feats.ids)), separators=(",", ":")).encode()).digest()


def clean(md, cell, feats, repairs):
    if feats is None or not len(feats):
        return False
    cid = roads._fact_cell(vars(feats))
    return (cid == (str(cell), "roads", json.dumps(md.versions(), sort_keys=True))
            and (cell in repairs or getattr(feats, "_bnge_cip_stamp", None) == f"cip {md.cip.build} {cell}"))


def encode(feats, counts, context, repairs):
    if len(repairs) > _MAX_REPAIRS or any(len(h) != 32 for h in repairs.values()):
        raise ValueError("invalid repair list")
    if len(context) > _MAX_CONTEXT or len(counts) != 2 or any(len(v) != len(feats) for v in counts):
        raise ValueError("invalid lane table size")
    if any(n is not None and (type(n) is not int or not 1 <= n <= roads.LANE_FLOW_MAX)
           for row in counts for n in row):
        raise ValueError("invalid lane count")
    # 0 means no inference. Whole counts 1..8 fit in each half-byte.
    values = bytes((a or 0) | ((b or 0) << 4) for a, b in zip(*counts, strict=True))
    extra = b"".join(struct.pack("<HH", c.x, c.y) for c in sorted(context))
    pins = b"".join(_REPAIR.pack(c.x, c.y, h) for c, h in sorted(repairs.items()))
    return _HEADER.pack(len(context), len(repairs), _order(feats)) + extra + pins + values


def decode(cell, data):
    n, count, order = _HEADER.unpack_from(data)
    middle = _HEADER.size + n * 4
    start = middle + count * _REPAIR.size
    if n > _MAX_CONTEXT or count > _MAX_REPAIRS or start >= len(data):
        raise ValueError("invalid lane table")
    other = {mapcells.check(mapcells.CellKey(cell.z, x, y)) for x, y in
             struct.iter_unpack("<HH", data[_HEADER.size:middle])}
    if len(other) != n:
        raise ValueError("duplicate lane context")
    repairs = {mapcells.check(mapcells.CellKey(cell.z, x, y)): digest
               for x, y, digest in _REPAIR.iter_unpack(data[middle:start])}
    if len(repairs) != count or cell in repairs or not repairs.keys() <= (halo(cell) | other):
        raise ValueError("invalid repair cells")
    return other, repairs, order, data[start:]


def prime(md, cell):
    """Seed only this decoded layer's clean memos. Leave live or short results alone."""
    if not revisit.ON or "cellfacts" in revisit.SKIP:
        return False
    key = identity(md, cell)
    data = cipfacts.read(md.cache_dir, key) if key else None
    if data is None:
        return False
    try:
        other, repairs, order, values = decode(cell, data)
    except (ValueError, struct.error):
        return False
    required = halo(cell) | other
    if not sources(md, required, repairs):
        return False
    with revisit.scope(local=True) as reads:
        feats = md.cell(cell, layers=("roads",), kind="background").layers.get("roads")
    if not reads.complete:
        return False
    if not clean(md, cell, feats, repairs) or len(values) != len(feats) or _order(feats) != order:
        return False
    if any((v & 15) > roads.LANE_FLOW_MAX or (v >> 4) > roads.LANE_FLOW_MAX for v in values):
        return False
    if key != identity(md, cell) or not sources(md, required, repairs):
        return False
    # Same (value, lidar rule) pairs as roads._cell_memo. Do not publish
    # into the process-wide memo or carry a layer across an eviction.
    vars(feats).setdefault("_lane_flow_home", ([(v & 15) or None for v in values], False))
    vars(feats).setdefault("_ramp_rule_home", ([(v >> 4) or None for v in values], False))
    return True


def build(aid, lat, lon, zoom, q, cx, cy, size, *args, **options):
    """Warm the cells under a provisional block in the same worker as the build."""
    import blockworker
    import geodesy
    import heightmap
    md = getattr(blockworker._s, "md", None)
    if getattr(md, "cip", None) is not None and revisit.ON and "cellfacts" not in revisit.SKIP:
        try:
            h = heightmap.half_extent(size)
            keys = mapcells.cells_for_frame_box(geodesy.EnuFrame(lat, lon), (cx - h, cy - h, cx + h, cy + h))
        except (ValueError, OverflowError):
            keys = ()
        hits = 0
        for cell in keys:
            try:
                hits += prime(md, cell)
            except Exception as exc:
                log.debug("CIP lane counts unavailable for %s: %s", cell, exc)
        if hits:
            log.info("CIP provisional lane counts: %d of %d cells", hits, len(keys))
    return blockworker.build(aid, lat, lon, zoom, q, cx, cy, size, *args, **options)
