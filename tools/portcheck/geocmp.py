#!/usr/bin/env python3
"""geocmp.py A B [--places a,b]: two builds' served road geotiles (build.py --tiles's
OUT/tiles/<place>), tile by tile.

Every file in a place's tiles folder (index.json aside; rg_<key>.json as JSON values, floats exactly; the .cdae shapes,
the .skin.pkl and anything else byte for byte, a COLLADA file's first differing line shown) and each tile's index
entry. A finding (exit 1): a byte moved; a file or tile on one side only; a file no tile names; a tile whose build
failed (outcome "failed": a crash, no content, a mandatory file missing), on either side or on both; a tile built on
one side only; a miss on both sides that is not the same allowed miss (ALLOWED_MISSES: a DEM tile the corpus lacks,
same kind and miss_key: the sha1 of the raw reason, so two misses that asked different URLs differ although their
redacted reasons read the same; a miss without a miss_key is a finding); a built tile without its mandatory files
(build.MANDATORY_FILES); a tile inventory that is not K tiles, the same on both sides; a tile complete on one side
only; the skin's surface_until set on one side only; a temp folder name in a file's bytes; a network attempt in either
build; an index that does not match its files; a place with no tiles index; tiles not from the build that published the
OUT's plans (the index's build token vs OUT/plans/<place>/index.json's); the same build token on both sides (one build
copied, not two builds); an index format other than build.py's (v 2 with a build token: an older index, e.g. tq516 r0's,
is refused, never read; make a fresh baseline); anything in a tiles folder that is not a file; a comparison that covered
zero tile bytes. Flagged,
not a finding (FLAG lines): a tile short on both sides (an input the corpus lacks, e.g. ESA WorldCover: its bytes are
still compared), the same allowed miss on both sides (listed), why_not or fault counts differing. The last line says
what was compared: "compared N files / M bytes in T tiles (S short, D allowed-DEM-miss)".
Exit 0: identical (flags allowed); 1: anything else."""
import argparse
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcommon  # noqa: E402

WINDOW = 50         # (bytes shown round a COLLADA file's first difference)
FORMAT = 2          # (build.py's tiles index "v")
ALLOWED_MISSES = ("DemUnavailable",)    # (the one expected no-files tile: a DEM tile the corpus lacks)
MANDATORY_FILES = ("rg_{key}.json", "rg_{key}.skin.pkl")    # (= build.MANDATORY_FILES)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--places", default="")
    ap.add_argument("--show", type=int, default=20)
    ap.add_argument("--require-bytes-per-place", action="store_true",
                    help="a place whose tiles are all allowed misses (zero bytes compared) is a finding; without it "
                         "only a NOTE line is printed (the offline corpus has places without a DEM). USE THIS FLAG if the guard is "
                         "ever a default gate step (tq516 check P3-h: otherwise a place can compare zero bytes unseen)")
    a = ap.parse_args(argv)
    with pcommon.comparing(a.a, a.b):
        return compare(a)


def cdae_hint(pa, pb):
    """The first differing line of two text shapes: "line N col C: A '...' vs B '...'" (None when not text)."""
    try:
        with open(pa, encoding="utf-8") as fa, open(pb, encoding="utf-8") as fb:
            la, lb = fa.read().splitlines(), fb.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for i, (x, y) in enumerate(zip(la, lb)):
        if x != y:
            c = next((j for j, (u, v) in enumerate(zip(x, y)) if u != v), min(len(x), len(y)))
            lo = max(0, c - WINDOW // 2)
            return f"line {i + 1} col {c}: A '{x[lo:lo + WINDOW]}' vs B '{y[lo:lo + WINDOW]}'"
    return f"line {min(len(la), len(lb)) + 1}: {len(la)} vs {len(lb)} lines"


def index_errors(folder, index):
    """The index's files missing from folder or with other bytes, and files in folder (index.json aside) no tile
    names."""
    errors, named = [], set()
    for key, t in sorted((index.get("tiles") or {}).items()):
        for n, digest in sorted((t.get("files") or {}).items()):
            named.add(n)
            p = os.path.join(folder, n)
            if not os.path.isfile(p):
                errors.append(f"index does not match its files: {n} missing")
            else:
                with open(p, "rb") as f:
                    if hashlib.sha1(f.read()).hexdigest() != digest:
                        errors.append(f"index does not match its files: {n} other bytes")
    extra = sorted(n for n in os.listdir(folder) if n != "index.json" and n not in named and os.path.isfile(
        os.path.join(folder, n)))       # (not a file: its own finding in compare)
    if extra:
        errors.append(f"index does not match its files: {len(extra)} unnamed ({', '.join(extra[:3])})")
    return errors


def inventory_errors(index):
    """Why index's tile inventory is not K tiles, each recorded once, in order."""
    order, tiles, k = index.get("order"), index.get("tiles") or {}, index.get("k")
    if not isinstance(order, list) or not isinstance(k, int) or len(order) != k or len(set(order)) != k \
            or set(order) != set(tiles):
        return [f"tile inventory: k {k}, order {len(order) if isinstance(order, list) else order!r}, "
                f"{len(tiles)} recorded"]
    return []


def is_miss_key(x):
    """x is a sha1 hex digest (build.miss_record's miss_key)."""
    return isinstance(x, str) and len(x) == 40 and all(c in "0123456789abcdef" for c in x)


def tile_diff(key, u, v):
    """(findings, flags, kind) of two index entries of tile key; kind: "built" (both built: its files compared),
    "miss" (the same allowed miss on both sides) or None."""
    diffs, flags = [], []
    oa, ob = u.get("outcome"), v.get("outcome")
    for side, t in (("A", u), ("B", v)):
        if t.get("outcome") not in ("built", "miss"):
            diffs.append(f"build failed on {side} ({t.get('outcome')}: {t.get('error')!r})")
        elif t.get("outcome") == "miss" and t.get("files"):
            diffs.append(f"files with a miss on {side}")
        elif t.get("outcome") == "built":
            missing = [m.format(key=key) for m in MANDATORY_FILES if m.format(key=key) not in (t.get("files") or {})]
            if missing:
                diffs.append(f"mandatory file missing: {', '.join(missing)} on {side}")
    if diffs:
        return diffs, flags, None
    if oa != ob:
        return [f"built on one side only (A {oa} {u.get('miss')}, B {ob} {v.get('miss')})"], flags, None
    if oa == "miss":
        ma, mb = u.get("miss"), v.get("miss")
        if not isinstance(ma, dict) or not isinstance(mb, dict):       # (a hand-edited index: a string, a list)
            return [f"miss is not a record: A {ma!r} vs B {mb!r}"], flags, None
        if (ma.get("kind"), ma.get("miss_key"), ma.get("reason")) != \
                (mb.get("kind"), mb.get("miss_key"), mb.get("reason")):   # (identity first; the reason must agree too)
            return [f"miss differs: A {ma} vs B {mb}"], flags, None
        if ma.get("kind") not in ALLOWED_MISSES:
            return [f"not an allowed miss: {ma}"], flags, None
        if not is_miss_key(ma.get("miss_key")):
            return [f"miss without its miss_key (an index from before tq516 r3: rebuild): {ma}"], flags, None
        return [], [f"allowed miss on both sides ({ma.get('kind')}: {ma.get('reason')})"], "miss"
    if u.get("complete") != v.get("complete"):
        diffs.append(f"complete {u.get('complete')} vs {v.get('complete')}")
    elif u.get("complete") is not True:
        flags.append(f"short on both sides, compared (why_not A: {u.get('why_not')!r})")
    if u.get("why_not") != v.get("why_not"):
        flags.append(f"why_not differs: A {u.get('why_not')!r} vs B {v.get('why_not')!r}")
    if u.get("faults") != v.get("faults"):
        flags.append(f"fault count {u.get('faults')} vs {v.get('faults')}")
    if u.get("surface_until") != v.get("surface_until"):
        diffs.append(f"surface_until {u.get('surface_until')} vs {v.get('surface_until')}")
    for side, t in (("A", u), ("B", v)):
        if t.get("leaks"):
            diffs.append(f"temp path in the bytes on {side}: {t['leaks'][:3]}")
    return diffs, flags, "built"


def published_build(root, name):
    """The build token of root's published plans of place name (None: no plans index)."""
    p = os.path.join(root, "plans", name, "index.json")
    return pcommon.read_json(p).get("build") if os.path.isfile(p) else None


def compare(a):
    rep = pcommon.Report("tiles", a.show)
    flags = []
    cov = {"files": 0, "bytes": 0, "tiles": 0, "short": 0, "miss": 0}
    names = [n for n in a.places.split(",") if n] or None
    for name in pcommon.comparison_places(a.a, a.b, "tiles", names):
        bytes_before = cov["bytes"]
        folders = [os.path.join(root, "tiles", name) for root in (a.a, a.b)]
        idx = [pcommon.read_json(os.path.join(d, "index.json")) if os.path.isfile(os.path.join(d, "index.json"))
               else None for d in folders]
        if None in idx:
            rep.item(name, [f"no tiles index on {side}" for side, x in zip("AB", idx) if x is None])
            continue
        for i, (side, root) in enumerate((("A", a.a), ("B", a.b))):
            x, errors = idx[i], []
            if x.get("v") != FORMAT:
                errors.append(f"tiles index format {x.get('v')!r}, not {FORMAT} (an older build's: build both sides "
                              f"with this tree)")
            elif x.get("build") is None or x.get("build") != published_build(root, name):
                errors.append(f"tiles not from the build that published {side}'s plans (tiles {x.get('build')!r}, "
                              f"plans {published_build(root, name)!r})")
            if x.get("network"):
                errors.append(f"network attempt(s): {x['network'][:3]}")
            errors += inventory_errors(x)
            errors += index_errors(folders[i], x)
            if errors:
                rep.item(f"{name} {side}", errors)
        xa, xb = idx
        if xa.get("build") is not None and xa.get("build") == xb.get("build"):
            rep.item(name, [f"the same build token in A and B ({xa.get('build')!r}): one build copied, not two builds"])
        if xa.get("k") != xb.get("k") or xa.get("order") != xb.get("order"):
            rep.item(name, ["different tile set (k / order)"])
        ta, tb = xa.get("tiles") or {}, xb.get("tiles") or {}
        if not ta and not tb:
            rep.item(name, ["no tiles on either side"])
        for key in sorted(set(ta) | set(tb)):
            if key not in ta or key not in tb:
                rep.item(f"{name} {key}", ["tile on one side only"])
                continue
            diffs, notes, kind = tile_diff(key, ta[key], tb[key])
            rep.item(f"{name} {key}", diffs)
            flags += [f"FLAG {name} {key}: {n}" for n in notes]
            if not diffs and kind == "miss":
                cov["miss"] += 1
            elif kind == "built":
                cov["tiles"] += 1
                cov["short"] += ta[key].get("complete") is not True
        fa, fb = ({n for n in os.listdir(d) if n != "index.json"} for d in folders)
        for n in sorted(fa | fb):
            odd = [side for side, d in zip("AB", folders) if os.path.lexists(os.path.join(d, n))
                   and not os.path.isfile(os.path.join(d, n))]
            if odd:
                rep.item(f"{name} {n}", [f"not a file on {', '.join(odd)}"])
                fa.discard(n)
                fb.discard(n)
        for n in sorted(fa & fb):
            pa, pb = (os.path.join(d, n) for d in folders)
            diffs = pcommon.file_diff(pa, pb)
            if diffs and n.endswith(".cdae"):
                diffs += [h for h in (cdae_hint(pa, pb),) if h]
            rep.item(f"{name} {n}", diffs)
            cov["files"] += 1
            cov["bytes"] += os.path.getsize(pa)
        for n in sorted(fa ^ fb):
            rep.item(f"{name} {n}", [f"file on one side only ({'A' if n in fa else 'B'})"])
        if (ta or tb) and cov["bytes"] == bytes_before:     # (tiles requested, none compared: all misses on both sides)
            msg = "this place compared zero tile bytes (its tiles are all allowed misses)"
            if a.require_bytes_per_place:
                rep.item(f"{name} coverage", [msg])
            else:
                flags.append(f"NOTE {name} coverage: {msg}")
    if cov["bytes"] == 0:
        rep.item("coverage", ["the comparison covered zero tile bytes (nothing built on both sides)"])
    for ln in flags:
        print(ln)
    code = rep.finish()
    print(f"flagged: {len(flags)}")
    print(f"compared {cov['files']} files / {cov['bytes']} bytes in {cov['tiles']} tiles ({cov['short']} short, "
          f"{cov['miss']} allowed-DEM-miss)")
    return 0 if code == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
