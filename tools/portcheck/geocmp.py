#!/usr/bin/env python3
"""geocmp.py A B [--places a,b]: two builds' served road geotiles (build.py --tiles's OUT/tiles/<place>), tile by tile.

Every file (rg_<key>.json as JSON values, floats exactly; the .cdae shapes and the .skin.pkl byte for byte, a COLLADA
file's first differing line shown) and each tile's index entry. A finding (exit 1): a byte moved, a file or tile on
one side only, a tile complete on one side only or built (no error) on one side only, the skin's surface_until set on
one side only, a temp folder name in a file's bytes, a network attempt in either build, an index that does not match
its files, a place with no tiles index. Flagged, not a finding (FLAG lines): a tile short on both sides (an input the
corpus lacks, e.g. ESA WorldCover: its bytes are still compared) or not built on both sides, and their why_not or
fault counts differing. Exit 0: identical (flags allowed); 1: anything else."""
import argparse
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcommon  # noqa: E402

WINDOW = 50         # (bytes shown round a COLLADA file's first difference)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--places", default="")
    ap.add_argument("--show", type=int, default=20)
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
    """The index's files missing from folder or with other bytes, and rg_ files in folder no tile names."""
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
    extra = sorted(n for n in os.listdir(folder) if n.startswith("rg_") and n not in named)
    if extra:
        errors.append(f"index does not match its files: {len(extra)} unnamed ({', '.join(extra[:3])})")
    return errors


def tile_diff(u, v):
    """(findings, flags) of two index entries of one tile."""
    diffs, flags = [], []
    ea, eb = u.get("error"), v.get("error")
    if (ea is None) != (eb is None):
        diffs.append(f"built on one side only (error A {ea!r}, B {eb!r})")
    elif ea is not None:
        flags.append(f"not built on both sides (A {ea}; B {eb})")
    if u.get("complete") != v.get("complete"):
        diffs.append(f"complete {u.get('complete')} vs {v.get('complete')}")
    elif u.get("complete") is not True and ea is None and eb is None:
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
    return diffs, flags


def compare(a):
    rep = pcommon.Report("tiles", a.show)
    flags = []
    names = [n for n in a.places.split(",") if n] or None
    for name in pcommon.comparison_places(a.a, a.b, "tiles", names):
        folders = [os.path.join(root, "tiles", name) for root in (a.a, a.b)]
        idx = [pcommon.read_json(os.path.join(d, "index.json")) if os.path.isfile(os.path.join(d, "index.json"))
               else None for d in folders]
        if None in idx:
            rep.item(name, [f"no tiles index on {side}" for side, x in zip("AB", idx) if x is None])
            continue
        xa, xb = idx
        for side, x, d in (("A", xa, folders[0]), ("B", xb, folders[1])):
            errors = [f"network attempt(s): {x['network'][:3]}"] if x.get("network") else []
            errors += index_errors(d, x)
            if errors:
                rep.item(f"{name} {side}", errors)
        if xa.get("k") != xb.get("k") or xa.get("order") != xb.get("order"):
            rep.item(name, ["different tile set (k / order)"])
        ta, tb = xa.get("tiles") or {}, xb.get("tiles") or {}
        if not ta and not tb:
            rep.item(name, ["no tiles on either side"])
        for key in sorted(set(ta) | set(tb)):
            if key not in ta or key not in tb:
                rep.item(f"{name} {key}", ["tile on one side only"])
                continue
            diffs, notes = tile_diff(ta[key], tb[key])
            rep.item(f"{name} {key}", diffs)
            flags += [f"FLAG {name} {key}: {n}" for n in notes]
        fa, fb = ({n for n in os.listdir(d) if n.startswith("rg_")} for d in folders)
        for n in sorted(fa & fb):
            pa, pb = (os.path.join(d, n) for d in folders)
            diffs = pcommon.file_diff(pa, pb)
            if diffs and n.endswith(".cdae"):
                diffs += [h for h in (cdae_hint(pa, pb),) if h]
            rep.item(f"{name} {n}", diffs)
        for n in sorted(fa ^ fb):
            rep.item(f"{name} {n}", [f"file on one side only ({'A' if n in fa else 'B'})"])
    for ln in flags:
        print(ln)
    code = rep.finish()
    print(f"flagged: {len(flags)}")
    return 0 if code == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
