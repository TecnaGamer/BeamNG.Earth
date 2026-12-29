#!/usr/bin/env python3
"""Build server/nzortho_index.json.gz: which LINZ aerial photo flights have a tile where (nzortho.py reads it).

    python3 tools/build_nzortho_index.py [--out PATH] [--workers N]

LINZ publishes its aerial photos as one STAC collection per flight in the open bucket
https://nz-imagery.s3-ap-southeast-2.amazonaws.com (CC BY 4.0), <region>/<flight>/rgb/2193/<tile>.tiff, Cloud-Optimised
GeoTIFFs in NZTM2000 (EPSG:2193). A tile's name says where it is (nzortho.tile_box), so the index holds no boxes: per flight
its resolution, year and the set of tiles it has, a bitmap per map sheet and tile scale. A flight is kept when it is a
colour urban or rural survey (not the scanned film, the satellite mosaics or the ancillary flood and storm flights, whose
photos show water on the ground), under LICENCE by its own collection, finished, <= MAX_GSD, newer than MIN_YEAR, in a
format cog.py reads (one tile's header is read), and named on the sheet grid. CC BY asks for the licensors' names: when
CREDITS.md (its section "New Zealand aerial photos: licensors") lacks one, or a flight names none, that is printed and no
index is written (exit code 1).
"""
import argparse
import gzip
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))
try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:     # (loaded by its path into another process, a test: that process's entry point guards)
    pass

import cog as cogmod  # noqa: E402
import nzortho  # noqa: E402

BASE = nzortho.BASE_URL.rstrip("/")
LICENCE = "CC-BY-4.0"           # the only licence taken: STAC's "license", as LINZ writes it
CREDITS = os.path.join(os.path.dirname(HERE), "CREDITS.md")
CREDITS_HEAD = "## New Zealand aerial photos: licensors"
KEEP = ("urban-aerial-photos", "rural-aerial-photos")
MAX_GSD = 0.75
MIN_YEAR = 2008
NAME = re.compile(r"^([A-Z]{2}\d{2})_(\d+)_(\d+)$")


def get(url, rng=None, quiet=False):
    for _ in range(4):
        try:
            req = urllib.request.Request(url, headers={"Range": rng} if rng else {})
            return urllib.request.urlopen(req, timeout=60).read()
        except Exception as e:      # noqa: BLE001 (retried, then None)
            err = e
    if not quiet:
        print("  failed", url, err, file=sys.stderr)
    return None


def listing(prefix):
    out, tok = [], None
    while True:
        q = {"list-type": "2", "prefix": prefix, "delimiter": "/"}
        if tok:
            q["continuation-token"] = tok
        body = get(BASE + "/?" + urllib.parse.urlencode(q))
        if body is None:
            raise SystemExit("cannot list " + prefix)
        x = body.decode()
        out += [p for p in re.findall(r"<Prefix>([^<]*)</Prefix>", x) if p != prefix]
        m = re.search(r"<NextContinuationToken>([^<]*)", x)
        if not m:
            return out
        tok = m.group(1)


class Range:
    """A cog.Cog remote over HTTP range requests (one file's header)."""

    def __init__(self, url):
        self.url = url
        self.size = None

    def read(self, start, end, kind="demand"):
        return get(self.url, f"bytes={start}-{end - 1}") or b""


def probe(prefix, name):
    """(compression, bands, overviews) of tile name's file, or None when cog.py cannot read it."""
    r = Range(f"{BASE}/{prefix}rgb/2193/{name}.tiff")
    try:
        c = cogmod.Cog(r)
        levels = 0
        try:
            while True:
                cogmod.Cog(r, level=levels + 1)
                levels += 1
        except cogmod.CogError:
            pass
        if c.epsg not in (None, 2193) or c.bands < 3 or c.sx is None:
            return None
        return c.compression, c.bands, levels
    except (cogmod.CogError, Exception):    # noqa: BLE001
        return None


def licensors(j):
    """The licensors a flight's STAC collection names, sorted."""
    return sorted({" ".join(str(p.get("name") or "").split()) for p in j.get("providers") or []
                   if "licensor" in (p.get("roles") or [])} - {""})


def credited():
    """The licensors CREDITS.md names, in its order."""
    with open(CREDITS, encoding="utf-8") as f:
        part = f.read().partition(CREDITS_HEAD)[2].partition("\n## ")[0]
    return [line[2:].strip() for line in part.splitlines() if line.startswith("- ")]


def credit_gaps(flights):
    """What keeps the flights from being used under CC BY: a line per licensor CREDITS.md does not name and per flight
    that names none."""
    known = set(credited())
    owners = {n for f in flights for n in f["licensors"]}
    return ([f"licensor not in CREDITS.md: {n}" for n in sorted(owners - known)]
            + [f"no licensor named by its collection: {f['p']}" for f in flights if not f["licensors"]])


def flight(prefix):
    body = get(f"{BASE}/{prefix}rgb/2193/collection.json", quiet=True)     # (no rgb/2193 folder: not for us)
    if body is None:
        return None
    j = json.loads(body)
    if j.get("license") != LICENCE:
        print(f"  {prefix}: licence {j.get('license')!r}, not {LICENCE}: left out", file=sys.stderr)
        return None
    if j.get("linz:geospatial_category") not in KEEP or j.get("linz:lifecycle") != "completed":
        return None
    gsd = float(j.get("gsd") or 0)
    start = (j["extent"]["temporal"]["interval"][0] or [""])[0]
    year = int(start[:4]) if start[:4].isdigit() else 0
    end = (j["extent"]["temporal"]["interval"][0] or ["", ""])[1] or start
    if not gsd or gsd > MAX_GSD or year < MIN_YEAR or "draft" in (j.get("title") or "").lower():
        return None
    names = [l["href"].split("/")[-1][:-5] for l in j["links"] if l["rel"] == "item"]
    sheets, odd = {}, 0
    for n in names:
        m = NAME.match(n)
        scale = int(m.group(2)) if m else 0
        if not m or scale not in nzortho.SCALES:
            odd += 1
            continue
        side = nzortho.SCALES[scale]
        digits = len(m.group(3)) // 2
        row, col = int(m.group(3)[:digits]), int(m.group(3)[digits:])
        if not (1 <= row <= side and 1 <= col <= side):
            odd += 1
            continue
        bits = sheets.setdefault(f"{m.group(1)}_{scale}", bytearray((side * side + 7) // 8))
        k = (row - 1) * side + (col - 1)
        bits[k >> 3] |= 1 << (k & 7)
    if not sheets or odd > len(names) // 10:
        print(f"  {prefix}: {odd} of {len(names)} tiles off the sheet grid, left out", file=sys.stderr)
        return None
    fmt = probe(prefix, names[0])
    if fmt is None:
        print(f"  {prefix}: format not readable, left out", file=sys.stderr)
        return None
    return {"p": prefix.rstrip("/"), "t": j.get("title"), "y": year, "e": int(end[:4]) if end[:4].isdigit() else year,
            "r": gsd, "n": len(names) - odd, "c": fmt[0], "b": fmt[1], "o": fmt[2],
            "s": {k: v.hex() for k, v in sorted(sheets.items())}, "licensors": licensors(j)}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=nzortho.INDEX_PATH)
    ap.add_argument("--workers", type=int, default=16)
    a = ap.parse_args()
    prefixes = [c for r in listing("") for c in listing(r)]
    print(len(prefixes), "flights listed")
    with ThreadPoolExecutor(a.workers) as ex:
        found = list(ex.map(flight, prefixes))
    flights = sorted((f for f in found if f), key=lambda f: f["p"])
    gaps = credit_gaps(flights)
    if gaps:
        raise SystemExit("\n".join(gaps + ["no index written"]))
    for f in flights:
        del f["licensors"]          # (for the credit, not in the index)
    doc = {"version": nzortho.INDEX_VERSION, "flights": flights}
    with gzip.open(a.out, "wt", encoding="utf-8", compresslevel=9) as f:
        json.dump(doc, f, separators=(",", ":"))
    comp = {}
    for f in flights:
        comp[f["c"]] = comp.get(f["c"], 0) + 1
    print(f"{len(flights)} flights, {sum(f['n'] for f in flights)} tiles, formats {comp}; {os.path.getsize(a.out) / 1e3:.0f} kB")


if __name__ == "__main__":
    main()
