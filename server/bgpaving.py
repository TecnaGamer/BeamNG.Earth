"""Bulgaria's yellow paving: Sofia's жълти павета, the glazed yellow bricks of Tsar Osvoboditel and the streets round it.

Which streets are yellow comes from OpenStreetMap's colour tags (colour / surface:colour / paving_stones:colour=yellow
on a sett or paving-stone way), read once into bg_yellow_paving.json by tools/build_bg_yellow_paving.py: the server's
road tags (osmtags.py, OSM US's Layercake) have no colour. A road whose OpenStreetMap way (its src_record) is listed and
whose kind is "cobble" gets the surface token SURF; roads.look_of draws it with LOOK, the stock Italy cobblestone (the
stones in straight rows, as the bricks lie) in BeamNG.Earth's yellow copy (paving.materials.json). Its ground type is
still COBBLESTONE. Pure apart from reading the list once.
"""
import json
import os
from functools import lru_cache

import numpy as np

SURF = "yellow_paving"          # (roads.YELLOW_SURF)
MATERIAL = "bne_yellow_paving"  # (roads.YELLOW_PAVING)
PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bg_yellow_paving.json")


@lru_cache(maxsize=1)
def ways():
    """The listed OpenStreetMap way ids (str, as railtags.way_id gives them); empty if the file is missing."""
    try:
        with open(PATH, encoding="utf-8") as f:
            return frozenset(str(w) for w in json.load(f)["ways"])
    except (OSError, ValueError, KeyError):
        return frozenset()


def yellow(feats):
    """Bool array over feats: its OpenStreetMap way is a listed yellow-paved one."""
    import railtags
    out = np.zeros(len(feats), bool)
    rec = feats.attrs.get("src_record") if hasattr(feats, "attrs") else None
    listed = ways()
    if rec is None or not listed:
        return out
    for i in range(len(feats)):
        out[i] = railtags.way_id(str(rec[i])) in listed
    return out


def cell_digest(feats):
    """A short digest of the listed ways among feats ("" when none): roads._facts_key adds it, so a cell's kept facts
    are made again when the list (bg_yellow_paving.json) changes which of its ways are yellow, with no FACTS_FORMAT
    bump, and every cell without one keeps its key (review of PR #1509). Kept on feats per list."""
    listed = ways()
    memo = feats.__dict__.get("_bg_yellow_digest") if hasattr(feats, "__dict__") else None
    if memo is not None and memo[0] is listed:
        return memo[1]
    rec = feats.attrs.get("src_record") if hasattr(feats, "attrs") else None
    out = ""
    if listed and rec is not None and len(feats):
        import hashlib
        import railtags
        hit = sorted({w for w in (railtags.way_id(str(rec[i])) for i in range(len(feats))) if w in listed})
        if hit:
            out = hashlib.sha1(",".join(hit).encode()).hexdigest()[:16]
    if hasattr(feats, "__dict__"):
        feats.__dict__["_bg_yellow_digest"] = (listed, out)
    return out


def apply(feats, specs):
    """specs with SURF on the listed ways' cobble roads (others untouched). Pure."""
    if not len(feats):
        return specs
    hit = yellow(feats)
    if not hit.any():
        return specs
    out = list(specs)
    for j in np.flatnonzero(hit):
        if out[j] is not None and out[j].kind == "cobble":
            out[j] = out[j]._replace(surf=SURF)
    return out
