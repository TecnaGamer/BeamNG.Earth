#!/usr/bin/env python3
"""Checks a finished folder of measured roof shards (tools/build_lod2_roofs.py shards) before it is published.

  python tools/check_lod2_shards.py DIR [--published OLD] [--sums FILE]     exit 0: nothing wrong found, 1: problems
  python tools/check_lod2_shards.py DIR --write-sums FILE                   the checksums to hand over with the files

DIR is the revision's folder, .../lod2/r3. The files are treated as untrusted data: nothing in them is executed, and no
array is read before its header says it is one of the six plain number columns in the size its shard may have (a .npz can
otherwise hold pickled objects, which run code when loaded, or unpack to any size). Checked:
- the files: <x>/<y>.npz and manifest.json only, no links, every tile inside its country's box;
- the format: exactly the builder's columns and types, equal lengths, at most MAX_RECORDS a shard;
- the values: each record inside its tile, heights, roof heights, codes and ridges in range, a ridge only on a shape that
  has one, records in the builder's order, no place twice;
- the counts: the manifest's records, shards and states against the files; its revision and importer against the builder's;
  no key it should not have (a "data" address would send every player there);
- the credit: every state in it is named in the credits (server/credits.py, docs/LOD2_LICENCES.md);
- --published OLD: against the shards in use today (<x>/<y>.npz, or <x>_<y>.npz of a player's cache): how many of their
  records are still there with the same height, roof height and shape;
- --sums FILE: every file against its SHA-256 ("<hash>  <path>" lines, the format of sha256sum), none missing or extra.
"""
import argparse
import hashlib
import json
import math
import os
import re
import sys
import zipfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "server")]
import build_lod2_roofs as B  # noqa: E402

MAX_RECORDS = 2_000_000         # a shard's (a ~25 km tile; Germany's mean is ~100 000)
MAX_BYTES = 64 << 20            # ... and its file's
HEADER = 4096                   # an .npy header's bytes at most (these are 128)
KEYS = {"built", "rev", "importer", "states", "records", "shards"}
CODES = {0, 1000, 2100, 2200, 3100, 3200, 3300, 3400, 3500, 3600, 3700, 3800, 3900, 4000, 5000, 9999}
SHARE = {"found": 0.97, "height": 0.97, "roof": 0.95, "shape": 0.98}    # at least this much of the published build
RIDGE_SHARE = 0.9               # of the roofs that can have a ridge (the PR's author and the r2 build: 98 %)
# German state -> what the credits say of it (server/credits.LONG["roof:lod2-de"]; docs/LOD2_LICENCES.md)
CREDITS = {"BW": "www.lgl-bw.de", "BY": "Bayerische Vermessungsverwaltung", "BE": "Geoportal Berlin", "BB": "LGB",
           "HB": "Landesamt GeoInformation Bremen", "HH": "Freie und Hansestadt Hamburg", "HE": "HVBG", "NI": "LGLN",
           "MV": "GeoBasis-DE/M-V", "NW": "Geobasis NRW", "RP": "LVermGeoRP", "SL": "LVGL-SL", "SN": "GeoSN",
           "ST": "LVermGeo ST", "SH": "LVermGeo SH", "TH": "TLBG"}


class Bad(Exception):
    """A shard that is not one."""


def columns(path, want=None):
    """The columns of a shard file as arrays, checked before they are read (want: the builder's; a rev 1 shard's have no
    ridge). Raises Bad."""
    want = want or B.RECORD
    if os.path.getsize(path) > MAX_BYTES:
        raise Bad("file too large")
    out = {}
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            if sorted(i.filename for i in infos) != sorted(f"{k}.npy" for k in want.names):
                raise Bad(f"holds {sorted(i.filename for i in infos)[:8]}")
            for i in infos:
                k = i.filename[:-4]
                dt = want[k]
                if i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise Bad(f"{k}: compression {i.compress_type}")
                limit = MAX_RECORDS * dt.itemsize + HEADER
                if i.file_size > limit:
                    raise Bad(f"{k}: {i.file_size} bytes")
                with z.open(i) as fh:
                    if np.lib.format.read_magic(fh) != (1, 0):
                        raise Bad(f"{k}: .npy version")
                    shape, fortran, got = np.lib.format.read_array_header_1_0(fh)
                    if got != dt or got.hasobject or fortran or len(shape) != 1 or not 0 < shape[0] <= MAX_RECORDS:
                        raise Bad(f"{k}: {got} {shape}, not {dt} (n,)")
                    data = fh.read(limit)               # (to the end: the CRC is checked there)
                if len(data) != shape[0] * dt.itemsize:
                    raise Bad(f"{k}: {len(data)} bytes for {shape[0]} records")
                out[k] = np.frombuffer(data, dt)
    except (zipfile.BadZipFile, ValueError, EOFError, OSError, NotImplementedError, RuntimeError) as e:
        raise Bad(f"{type(e).__name__}: {e}") from None
    if len({len(a) for a in out.values()}) != 1:
        raise Bad("columns of different lengths")
    return out


def bounds(x, y, zoom=B.ZOOM):
    """(south, west, north, east) of a web-mercator tile."""
    n = 1 << zoom

    def lat(j):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * j / n))))
    return lat(y + 1), x / n * 360 - 180, lat(y), (x + 1) / n * 360 - 180


def values(c, x, y):
    """What is wrong with the values of tile (x, y)'s columns c: a list of texts."""
    bad = []

    def none(mask, what):
        if mask.any():
            bad.append(f"{int(mask.sum())} records {what}")
    s, w, n, e = (v * 1e6 for v in bounds(x, y))
    m = 2.0                                             # (µ°: the builder rounds after it picks the tile)
    none((c["lat"] < s - m) | (c["lat"] > n + m) | (c["lon"] < w - m) | (c["lon"] > e + m), "outside their tile")
    none((c["height"] < 5) | (c["height"] > 4000), "with a height out of range")
    none(c["roof"] > 2000, "with a roof height out of range")
    none(~np.isin(c["code"], sorted(CODES)), "with an unknown roof code")
    none((c["ridge"] >= 180) & (c["ridge"] != B.NO_RIDGE), "with a ridge that is no bearing")
    none((c["ridge"] != B.NO_RIDGE) & ~np.isin(c["code"], sorted(B.RIDGED)), "with a ridge on a shape that has none")
    key = (c["lat"].astype(np.int64) // 5) * (1 << 32) + c["lon"].astype(np.int64) // 5
    if (np.diff(key) <= 0).any():
        bad.append("not in the builder's order, or a place twice (built by an older tool?)")
    return bad


def places(c):
    return c["lat"].astype(np.int64) * (1 << 32) + c["lon"].astype(np.int64)


def compare(old, new):
    """Counts of old's records in new: (all, found, same height, same roof height, shapes compared, same shape, old ones
    without a shape, those with one now). A place may differ by its last digit."""
    o, n = places(old), places(new)
    order = np.argsort(n, kind="stable")
    n = n[order]
    at = np.full(len(o), -1)
    for dla in (0, -1, 1):
        for dlo in (0, -1, 1):
            q = o + dla * (1 << 32) + dlo
            j = np.minimum(np.searchsorted(n, q), len(n) - 1)
            hit = (at < 0) & (n[j] == q)
            at[hit] = order[j[hit]]
    f = at >= 0
    at = at[f]
    shapeless = np.isin(old["code"][f], (0, 5000, 9999))

    def near(k):
        return np.abs(old[k][f].astype(int) - new[k][at].astype(int)) <= 1
    same = old["code"][f] == new["code"][at]
    # (a roof read from its faces has the rise of that shape, not the span of all the faces: not compared)
    return np.array([len(o), f.sum(), near("height").sum(), (near("roof") & ~shapeless).sum(), (~shapeless).sum(),
                     (same & ~shapeless).sum(), shapeless.sum(),
                     (shapeless & ~np.isin(new["code"][at], (0, 5000, 9999))).sum()], np.int64)


def published(folder):
    """{(x, y): path} of the shards in use, as on the site or in a player's cache (an empty file: a 404 kept)."""
    out = {}
    for dp, _, names in os.walk(folder):
        rel = os.path.relpath(dp, folder)
        for n in names:
            m = re.fullmatch(r"(\d+)_(\d+)\.npz", n) if rel == "." else re.fullmatch(r"(\d+)/(\d+)\.npz", f"{rel}/{n}")
            if m and os.path.getsize(os.path.join(dp, n)):
                out[int(m[1]), int(m[2])] = os.path.join(dp, n)
    return out


def files(folder):
    """(the folder's files by their path with /, what is wrong with them)."""
    out, bad = [], []
    for dp, dirs, names in os.walk(folder):
        for n in dirs + names:
            p = os.path.join(dp, n)
            rel = os.path.relpath(p, folder).replace(os.sep, "/")
            if os.path.islink(p) or not (os.path.isdir(p) or os.path.isfile(p)):
                bad.append(f"{rel}: not a plain file")
            elif n in names:
                out.append(rel)
                if rel != "manifest.json" and not re.fullmatch(r"(0|[1-9]\d*)/(0|[1-9]\d*)\.npz", rel):
                    bad.append(f"{rel}: does not belong here")
    return sorted(out), bad


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def sums(folder, names):
    """The checksum file's text."""
    return "".join(f"{sha256(os.path.join(folder, *n.split('/')))}  {n}\n" for n in names)


def check_sums(folder, names, text):
    want, bad = {}, []
    for ln in text.splitlines():
        m = re.fullmatch(r"([0-9a-f]{64}) [ *](\S+)", ln.strip())
        if m:
            want[m[2]] = m[1]
        elif ln.strip():
            bad.append(f"checksums: a line that is none: {ln[:60]!r}")
    bad += [f"{n}: no checksum for it" for n in names if n not in want]
    bad += [f"{n}: in the checksums, not in the folder" for n in sorted(want) if n not in names]
    return bad + [f"{n}: another checksum" for n in names if n in want and sha256(os.path.join(folder, *n.split("/"))) != want[n]]


def manifest(folder, folder_name, shards, records):
    """What is wrong with the manifest, given the shards and records found."""
    try:
        with open(os.path.join(folder, "manifest.json"), encoding="utf-8") as fh:
            m = json.loads(fh.read(1 << 20))
        states = m["states"]
        ok = isinstance(states, dict) and all(isinstance(v, int) and v > 0 for v in states.values()) and states
    except (OSError, ValueError, KeyError, TypeError) as e:
        return [f"manifest.json: {type(e).__name__}: {e}"]
    if not ok:
        return ["manifest.json: a state without records"]
    bad = []
    if set(m) != KEYS:
        bad.append(f"manifest.json: keys {sorted(set(m) ^ KEYS)} missing or not known")
    if (m.get("rev"), m.get("importer")) != (B.REV, B.IMPORTER):
        bad.append(f"manifest.json: revision {m.get('rev')} of importer {m.get('importer')}, "
                   f"this code's are {B.REV} and {B.IMPORTER}")
    if not re.fullmatch(r"20\d\d-[01]\d-[0-3]\d", str(m.get("built"))):
        bad.append("manifest.json: built is no date")
    if (m.get("shards"), m.get("records")) != (shards, records):
        bad.append(f"manifest.json: {m.get('records')} records in {m.get('shards')} shards, found {records} in {shards}")
    total = sum(states.values())
    if not 0.9 * total <= records <= total:             # (a building on a border is in both states' rows)
        bad.append(f"manifest.json: the states' rows add up to {total}, the shards hold {records}")
    import credits
    for s in sorted(states):
        if B.FOLDERS.get(s, "lod2") != folder_name:
            bad.append(f"manifest.json: {s} does not belong in {folder_name}")
        elif folder_name == "lod2" and (s not in CREDITS or CREDITS[s] not in credits.LONG["roof:lod2-de"]):
            bad.append(f"manifest.json: {s} is not named in the credits (server/credits.py)")
    return bad


def check(folder, old=None, sums_text=None, log=print):
    """Every problem found in a revision's folder (a list of texts, empty: none)."""
    folder = os.path.abspath(folder)
    name = os.path.basename(os.path.dirname(folder))
    import lod2roofs
    box = next((c.box for c in lod2roofs.SOURCES if c.folder == name), None)
    if box is None or os.path.basename(folder) != f"r{B.REV}":
        return [f"{folder}: not .../<{'|'.join(c.folder for c in lod2roofs.SOURCES)}>/r{B.REV}"]
    names, bad = files(folder)
    if any("not a plain file" in b for b in bad):
        return bad                                      # (nothing is read through a link)
    allowed = set(lod2roofs.tiles_over(-90, -180, 90, 180, box))
    old = published(old) if old else {}
    tot, got, codes = np.zeros(8, np.int64), {}, np.zeros(3, np.int64)
    for n in names:
        m = re.fullmatch(r"(\d+)/(\d+)\.npz", n)
        if not m:
            continue
        xy = int(m[1]), int(m[2])
        if xy not in allowed:
            bad.append(f"{n}: outside {name}'s box")
        try:
            c = columns(os.path.join(folder, m[1], f"{m[2]}.npz"))
        except Bad as e:
            bad.append(f"{n}: {e}")
            continue
        got[xy] = len(c["lat"])
        bad += [f"{n}: {b}" for b in values(c, *xy)]
        pitched = np.isin(c["code"], sorted(B.RIDGED))
        codes += (pitched.sum(), (pitched & (c["ridge"] != B.NO_RIDGE)).sum(), np.isin(c["code"], (0, 5000, 9999)).sum())
        if xy in old:
            try:
                tot += compare(columns(old[xy], np.dtype([(k, B.RECORD[k]) for k in B.RECORD.names if k != "ridge"])), c)
            except Bad as e:
                bad.append(f"the published {xy[0]}/{xy[1]}: {e}")
    records = sum(got.values())
    bad += manifest(folder, name, len(got), records)
    log(f"{records} records in {len(got)} shards; {codes[2]} without a shape; "
        f"{codes[1]} of {codes[0]} pitched roofs have a ridge")
    if codes[1] < RIDGE_SHARE * codes[0]:
        bad.append(f"only {codes[1]} of {codes[0]} pitched roofs have a ridge")
    if old:
        gone = sorted(set(old) - set(got))
        bad += [f"{x}/{y}.npz: published today, missing here" for x, y in gone]
        n, found, height, roof, shaped, same, shapeless, now = tot.tolist()
        log(f"of {n} published records {found} are here: {height} with the same height, {roof} of {shaped} with the same "
            f"roof height, {same} of {shaped} with the same shape; {now} of {shapeless} without a shape have one now")
        for what, a, b in (("found", found, n), ("height", height, found), ("roof", roof, shaped), ("shape", same, shaped)):
            if a < SHARE[what] * b:
                bad.append(f"the published build: {what}: {a} of {b}, at least {SHARE[what]:.0%} expected")
        if not n:
            bad.append("the published build: no record compared")
    if sums_text is not None:
        bad += check_sums(folder, names, sums_text)
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir")
    ap.add_argument("--published")
    ap.add_argument("--sums")
    ap.add_argument("--write-sums")
    a = ap.parse_args(argv)
    if a.write_sums:
        text = sums(a.dir, files(a.dir)[0])
        with open(a.write_sums, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print(f"{text.count(chr(10))} files; the checksum file's own SHA-256: {hashlib.sha256(text.encode()).hexdigest()}")
        return 0
    text = None
    if a.sums:
        with open(a.sums, encoding="utf-8") as fh:
            text = fh.read()
    bad = check(a.dir, a.published, text)
    for b in bad[:40]:
        print("BAD", b)
    print(f"{len(bad)} problems" if bad else "nothing wrong found"
          + ("" if a.sums else " (checksums not compared: --sums)")
          + ("" if a.published else " (not compared with the published build: --published)"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
