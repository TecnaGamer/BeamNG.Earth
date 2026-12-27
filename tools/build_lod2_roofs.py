#!/usr/bin/env python3
"""Measured roofs: the shards server/lod2roofs.py reads, from open national and state LoD2 building models.

Each source's tiles are fetched one at a time, reduced to one small row per building and thrown away, so the ~600 GB of
CityGML never lie on disk at once (rows: ~20 bytes; shards: ~7 bytes a building).

  python tools/build_lod2_roofs.py fetch HE [workers]    resumable: <root>/out/HE.i3.done, HE.i3.csv.gz (IMPORTER)
  python tools/build_lod2_roofs.py shards DIR HE BY ...  <DIR>/<x>/<y>.npz and manifest.json; DIR is the
                                                         revision's folder, published as it: .../lod2/r3 (REV); only
                                                         from complete imports (<root>/out/HE.i3.complete) of this
                                                         IMPORTER or an older one as good (ACCEPTED: HE.i2.complete)
  python tools/build_lod2_roofs.py validate URL ...      lod2_classify blind on German tiles vs their roofType

Sources: the German states (two-letter codes: AdV CityGML with its roofType); CH (swissBUILDINGS3D 3.0, Switzerland and
Liechtenstein: swisstopo's File Geodatabase per map sheet); EE (Estonia's LoD2 CityGML per municipality); WIEN
(Vienna's generalised roof model, CityGML per 1:1000 sheet, roofType by name). Where a model has no roofType,
tools/lod2_classify.py reads the shape from the roof faces into the same AdV code. Each country's shards go to a
folder of their own: lod2/ Germany, lod2-ch/, lod2-ee/, lod2-wien/, and in it to the revision the server reads,
lod2/r3/ (REV; server/lod2roofs.SOURCES, namespace()). Shards of another content are published under a new revision (REV
raised, and lod2roofs.BUILD_REV with it), never over a published one: the servers' caches and building tiles are keyed by
it. Finished shards are checked with tools/check_lod2_shards.py before they are published.

The root is BNE_LOD2_ROOT. Niedersachsen's tile list is its index GeoJSON, saved as <root>/ni.geojson.
Needs lxml (reading the models) and pyproj (the shards' coordinates); CH also pyogrio (for the GDAL its wheel bundles).
Licences and credits: CREDITS.md.
"""
import bisect
import csv
import ctypes
import gzip
import hashlib
import html
import io
import json
import math
import multiprocessing as mp
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse as P
import urllib.request as U
import zipfile
import zlib

try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:     # (loaded by its path into another process, a test: that process's entry point guards)
    pass
import numpy as np
try:        # (only reading the models needs lxml (parse), only the shards' coordinates pyproj (to_wgs84): the rest, a
    # state's rows, the ridges' convergence, the import's bookkeeping, runs without them, as the tests do in CI and
    # the server's venv, which have neither (server/requirements.txt; the review of PR #1577, 2026-12-02)
    from lxml import etree
except ImportError:
    etree = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lod2_classify  # noqa: E402

ROOT = os.environ.get("BNE_LOD2_ROOT", "lod2")
TMP = os.path.join(ROOT, "tmp")
ZOOM = 10
CHUNK = 1 << 20
# ridge: the azimuth of the roof's ridge in whole degrees 0..179 from true north (true_ridge()), NO_RIDGE none (a flat
# roof, a pyramid). It was in the rows from the start but left out of the shards, so every roof's ridge followed its
# footprint's long axis (server/lod2roofs.py, buildings.ridge_frame). The rows of IMPORTER 1 have it too, but
# `shards` takes only complete imports of ACCEPTED revisions: a new `fetch` first.
RECORD = np.dtype([("lat", "<i4"), ("lon", "<i4"), ("code", "<i2"), ("height", "<u2"), ("roof", "<u2"),
                   ("ridge", "u1")])
NO_RIDGE = 255
# The roofType codes whose roof has a ridge (or a high eave) that says which way it runs: lean-to (2100, 2200),
# gabled, hipped, half-hipped, mansard (3100..3400), sawtooth (3800) and barrel (3900). Every other code is NO_RIDGE in
# the shards: flat (1000), pyramid, cone, dome, spire (3500..3700, 4000), and mixed (5000), other (9999) or none (0),
# whose shape is predicted. ridge() gives a flat roof the azimuth of its longest level edge, and a flat annex's
# finite azimuth vetoed the main roof's ridge in lod2roofs.Records.ridge_of (the maintainer's review of PR #1577,
# 2026-12-01).
RIDGED = {2100, 2200, 3100, 3200, 3300, 3400, 3800, 3900}
# The rows' ridge is a bearing in the source's grid (ridge(): from the grid's north, UTM 32N / 33N for the German
# states, LV95 for CH, L-EST97 for EE, MGI Gauss-Krueger for Vienna); the server turns it into an east / north vector
# (buildings.ridge_frame), so the shards keep it from true north. The two differ by the grid convergence: up to ~3
# degrees at the edges of a UTM zone in Germany (gamma = atan(tan(lon - lon0) * sin(lat)) on the sphere, Snyder, Map
# Projections - A Working Manual, USGS PP 1395, 1987, ch. 8; 3.0 degrees at 48.6 N 13.0 E in EPSG:25832), enough to
# turn a roof near the 45 degree decision (the maintainer's review of PR #1577, 2026-12-01). It is measured for any of
# the grids: the true azimuth of a step of GRID_STEP_M along grid north at the record, its east and north in metres
# from the WGS84 ellipsoid's radii of curvature (true_ridge).
GRID_STEP_M = 10.0          # m along grid north (the convergence changes by < 1e-4 degrees over it)
WGS84_E2 = 0.00669437999014     # WGS84's first eccentricity squared (NIMA TR8350.2, 2000, table 3.3)


FIELDS = ("x", "y", "epsg", "area", "roof", "height", "z0", "zr", "zt", "ridge", "part")
EPSG = re.compile(r"(?:EPSG[:/]+(?:[\d.]*:)?|ETRS89_UTM|UTM)(\d{2,5})", re.I)


def local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def rings(el):
    """[(n, 3) point lists] of the outer ring of every polygon under el (a hole runs the other way round)."""
    out = []
    for e in el.iter("{*}posList", "{*}LinearRing"):
        if local(e.getparent().tag) == "interior" or local(e.getparent().getparent().tag) == "interior":
            continue
        n = local(e.tag)
        if n == "posList" and e.text:
            v = e.text.split()
            if len(v) >= 9:
                out.append([(float(v[i]), float(v[i + 1]), float(v[i + 2])) for i in range(0, len(v) - 2, 3)])
        elif n == "LinearRing":
            ps = [p.text.split() for p in e if local(p.tag) == "pos" and p.text]
            if len(ps) >= 3:
                out.append([(float(p[0]), float(p[1]), float(p[2])) for p in ps if len(p) >= 3])
    return out


def centroid(rs):
    """(x, y, area) of the rings' outlines added up (the surveyed ground, in plan)."""
    A = cx = cy = 0.0
    for r in rs:
        x0, y0 = r[0][0], r[0][1]
        a = sx = sy = 0.0
        for (x1, y1, _), (x2, y2, _) in zip(r, r[1:] + r[:1]):
            c = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
            a += c
            sx += (x1 + x2 - 2 * x0) * c
            sy += (y1 + y2 - 2 * y0) * c
        if abs(a) < 1e-9:
            continue
        a2 = abs(a) / 2
        A += a2
        cx += (x0 + sx / (3 * a)) * a2
        cy += (y0 + sy / (3 * a)) * a2
    return (cx / A, cy / A, A) if A > 0 else None


def ridge(rs):
    """Azimuth 0..180 (to a tenth) of the longest level edge at the top of the roof, or None (a flat roof has no ridge).
    Among edges equally long to the centimetre (a square top's sides) the lowest azimuth: which face the file has first,
    or which way round it runs, does not matter (our review of PR #1578, 2026-12-13)."""
    top = max((p[2] for r in rs for p in r), default=None)
    if top is None:
        return None
    best = (100, 0.0)                                       # (cm: a ridge is longer than 1 m; -azimuth)
    for r in rs:
        r = list(r)
        for a, b in zip(r, r[1:] + r[:1]):
            if top - a[2] < 0.15 and top - b[2] < 0.15:
                dx, dy = round((b[0] - a[0]) * 1000), round((b[1] - a[1]) * 1000)       # (whole mm: the same both ways)
                if (dy, dx) < (0, 0):
                    dx, dy = -dx, -dy
                best = max(best, (round(math.hypot(dx, dy) / 10), -(round(math.degrees(math.atan2(dx, dy)), 1) % 180.0)))
    return -best[1] if best[0] > 100 else None


NORTH_FIRST = {3301}        # CRSs whose files give the northing first (Estonia's L-EST97)
# roofType given as a name (Vienna's Dachmodell) -> the AdV code
ROOF_NAMES = {"FLACHDACH": 1000, "PULTDACH": 2100, "VERSETZTESPULTDACH": 2200, "SATTELDACH": 3100, "WALMDACH": 3200,
              "KRUEPPELWALMDACH": 3300, "KRÜPPELWALMDACH": 3300, "MANSARDDACH": 3400, "ZELTDACH": 3500,
              "KEGELDACH": 3600, "KUPPELDACH": 3700, "SHEDDACH": 3800, "BOGENDACH": 3900, "TONNENDACH": 3900,
              "TURMDACH": 4000, "SPITZDACH": 4000, "MISCHFORM": 5000, "SONSTIGES": 9999}
SKIP_KINDS = {"30", "40"}   # Estonia's tyyp: a foundation, a ruin (no roof to read)
# roofType codes that name no shape: 5000 (Mischform, mixed) and 9999 (Sonstiges, other). The roof faces are read for
# these too (lod2_classify), as for a model without a roofType: on four LGL tiles in Baden-Wuerttemberg (2026-11-27)
# 994 of 3267 buildings carry one, and the faces of the 826 "mixed" read as 640 gabled and 151 hipped roofs, which
# the game drew as predicted roofs (flat on a large building). The faces' shape against the model's own on the same
# tiles' typed roofs: gabled 1120 of 1121, skillion 631 of 652, flat 468 of 469, hipped 18 of 18. A roof the faces
# say nothing clear about keeps its code (height only, as before).
# A flat reading is not taken from them: a shapeless code with one level roof face is a block the survey gave no roof
# (on the same tiles 155 of the 168 "other" read flat, and 95 % of those have a whole-metre height, 3.0 or 9.0 m,
# against 11 % of all other records; a house there that the game drew with its predicted gable had turned flat, the
# user's in-game look 2026-11-27). Such a roof stays predicted, as before.
SHAPELESS = {"5000", "9999"}
# The revision of the rows `fetch` writes (row(): what a tile's buildings become). The classification runs while a
# tile is turned into rows, and `fetch` skips the tiles in its .done log and appends to the same CSV: a resumed or
# repeated import kept the old rows, or mixed old and new ones (the maintainer's review of PR #1578, 2026-12-01). So
# the log, the rows and the errors are named by it (out_path: HE.i2.csv.gz), and `shards` reads only a state whose
# import of one revision is complete (its .complete mark: every tile of the state's list done, none failed).
# Raised whenever what a tile's rows hold changes: row(), swiss_rows() or tools/lod2_classify.py (classify_rise,
# split_untyped and classify feed both). It is one for every source: a raise fetches each country again, also one whose
# rows would not change (the review of PR #1578's fixes, 2026-12-02). 1: the files without a revision in their name.
# 3: the order of a model's faces and the direction of their outlines change no row (lod2_classify.canonical, ridge()).
# 2: a "mixed" (5000) or "other" (9999) roof takes the shape its faces show (SHAPELESS); the ridge's grid bearing is
# kept to a tenth of a degree (rounded once, in the shards: true_ridge).
IMPORTER = 3
# The revisions whose rows `shards` takes, the one it prefers first. 2 is as good as 3: 3 is 2's own reading of the same
# faces, put in an order of their own first. They part only where 2 took whichever came first in the file and 3 takes
# the lowest coordinates or azimuth: which of two equally long top edges is the ridge (a square mansard's top, a cross
# with two equal wings), and among equally large faces the one a side is counted from. Neither knows which is right, and
# published shards are fixed files, the same for every player: only an import done again comes out the same with 3 alone.
# A state's rows are all of one revision, and the manifest says which (build). Asking for 3 would have fetched ~600 GB
# of German states again for nothing (2026-12-27).
ACCEPTED = (3, 2)
# Sources whose tile list is a guess (every square of a box, every map sheet of Vienna): most squares or some sheets have
# no file, and "not there" (404, 410) is an answer. Everywhere else the source itself lists or names the file, so one that
# is not there is a tile not had: the import stays incomplete (the review of PR #1578, 2026-12-27).
GUESSED = {"BW", "SN", "WIEN"}


def row(el, epsg, part):
    roof = height = None
    ground, roofs, walls, untyped = [], [], [], False
    for e in el.iter():
        n = local(e.tag)
        if n == "BuildingPart" and e is not el:
            continue
        if n == "roofType" and e.text and roof is None:
            roof = e.text.strip()
            roof = str(ROOF_NAMES.get(roof.upper(), roof)) if not roof.isdigit() else roof
        elif n == "measuredHeight" and e.text and height is None:
            try:
                height = float(e.text)
            except ValueError:
                pass
        elif n == "GroundSurface":
            ground += rings(e)
        elif n == "RoofSurface":
            roofs += rings(e)
        elif n == "WallSurface":
            walls += rings(e)
        elif n in ("lod2MultiSurface", "lod2Solid") and local(e.getparent().tag) in ("Building", "BuildingPart"):
            untyped = True
        elif n == "intAttribute" and e.get("name") == "tyyp" and "".join(e.itertext()).strip() in SKIP_KINDS:
            return None
    if not ground and not roofs and untyped:
        # (a model without thematic surfaces, Estonia's: its faces told apart by the way they face)
        ground, walls, roofs = lod2_classify.split_untyped(rings(el))
    if not ground and not roofs:
        return None
    ground, roofs, walls = (lod2_classify.canonical(rs) for rs in (ground, roofs, walls))
    if epsg in NORTH_FIRST:
        ground, roofs, walls = ([[(p[1], p[0], p[2]) for p in r] for r in rs] for rs in (ground, roofs, walls))
    rise = None
    if (not roof or (roof in SHAPELESS and not BLIND)) and roofs:
        kept = roof                 # (validate compares the faces with the model's own shapes: it leaves them be)
        code, rise = lod2_classify.classify_rise(roofs)     # (no roofType, or one with no shape: read from the faces)
        if kept and code == lod2_classify.FLAT:
            code = None                                     # (a shapeless block, not a measured flat roof)
        roof = str(code) if code else kept
        if not code and kept:
            rise = None                                     # (a shapeless code kept: its roof height as before)
    c = centroid(ground or roofs)
    if c is None:
        return None
    zs = [p[2] for r in ground for p in r] or [p[2] for r in walls for p in r]
    rz = [p[2] for r in roofs for p in r]
    az = ridge(roofs)
    zr = (max(rz) - rise if rise is not None else min(rz)) if rz else None    # (the roof height is zt - zr)
    out = {"x": round(c[0], 2), "y": round(c[1], 2), "epsg": epsg, "area": round(c[2], 1), "roof": roof or "",
           "height": "" if height is None else round(height, 2), "z0": round(min(zs), 2) if zs else "",
           "zr": round(zr, 2) if rz else "", "zt": round(max(rz), 2) if rz else "",
           "ridge": "" if az is None else round(az, 1), "part": int(part)}
    if BLIND and roofs:
        out["blind"] = lod2_classify.classify(roofs)      # (validate: the faces' answer beside the model's own)
    return out


BLIND = False


def validate(urls):
    """The roof classifier against German tiles' own roofType: each tile fetched, every building (part) with a
    roofType classified blind from its roof faces, a confusion matrix of the shapes (server/lod2roofs.SHAPES)."""
    global BLIND
    BLIND = True
    os.makedirs(TMP, exist_ok=True)
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))
    from lod2roofs import SHAPES

    def shape(code):
        try:
            return SHAPES.get(int(code), "mixed")
        except (TypeError, ValueError):
            return "mixed"
    tally = {}
    for url in urls:
        p = os.path.join(TMP, "validate.part")
        try:
            with get(url, 300) as r, open(p, "wb") as o:
                while b := r.read(1 << 20):
                    o.write(b)
        except urllib.error.HTTPError as e:
            print(url.rsplit("/", 1)[-1], "http", e.code)
            continue
        try:
            for r in rows_of(p, url):
                if r["roof"] and "blind" in r:
                    k = (shape(r["roof"]), shape(r["blind"]) if r["blind"] else "none")
                    tally[k] = tally.get(k, 0) + 1
        finally:
            os.remove(p)
        print(url.rsplit("/", 1)[-1], sum(tally.values()), flush=True)
    names = ["flat", "skillion", "gabled", "hipped", "half-hipped", "mansard", "pyramidal", "dome", "round", "mixed",
             "none"]
    print("true \\ got".ljust(12) + "".join(n[:7].rjust(8) for n in names) + "       n  recall")
    for t in names:
        n = sum(tally.get((t, g), 0) for g in names)
        if n:
            print(t.ljust(12) + "".join(str(tally.get((t, g), 0)).rjust(8) for g in names) +
                  f"{n:8d}  {tally.get((t, t), 0) / n:6.1%}")


def clear(el):
    el.clear()
    while el.getprevious() is not None:
        del el.getparent()[0]


def parse(f, default_epsg=None):
    """Rows of the CityGML file object f."""
    if etree is None:
        raise SystemExit("reading the LoD2 models needs lxml (pip install lxml)")
    epsg = default_epsg
    for _, el in etree.iterparse(f, events=("end",), huge_tree=True, recover=True):
        n = local(el.tag)
        if n == "Envelope" and epsg is None:
            m = EPSG.search(el.get("srsName") or "")
            if m:
                s = m.group(1)
                epsg = int(s) if len(s) > 2 else 25800 + int(s)
        elif n == "Building":
            parts = [p for p in el.iter() if local(p.tag) == "BuildingPart"]
            if parts:
                for p in parts:
                    r = row(p, epsg, True)
                    if r:
                        yield r
            else:
                r = row(el, epsg, False)
                if r:
                    yield r
            clear(el)


UA = {"User-Agent": "BeamNG.Earth LoD2 roof import (open source, one-off, low rate)"}


def get(url, timeout=120):
    return U.urlopen(U.Request(url, headers=UA), timeout=timeout)


def text(url):
    return get(url).read().decode("utf-8", "replace")


def grid(fmt, e0, e1, es, n0, n1, ns):
    return [(f"{e}_{n}", fmt.format(e=e, n=n)) for e in range(e0, e1 + 1, es) for n in range(n0, n1 + 1, ns)]


def links(url, pattern):
    return sorted({P.urljoin(url, html.unescape(m)) for m in re.findall(pattern, text(url))})


def named(urls):
    return [(re.sub(r"\W+", "_", u[-70:]) if "?" in u else u.rsplit("/", 1)[-1], u) for u in urls]


def hessen():
    base = "https://gds.hessen.de"
    root = "/INTERSHOP/rest/WFS/HLBG-Geodaten-Site/-/downloadcenter?path=" + P.quote(
        "3D-Daten/3D-Gebäudemodelle/3D-Gebäudemodelle LoD2", safe="") + "&navigation=all"
    nav = [x for x in json.loads(text(base + root))["navigation"] if x.get("level") == 4]
    out = []
    for x in nav:
        time.sleep(0.6)
        for p in json.loads(text(base + x["uri"]))["searchresult"].get("packages", []):
            out.append((x["name"], base + P.quote(p["downloadLink"]["uri"], safe="/")))
    return out


SH = "https://geodaten.schleswig-holstein.de/gaialight-sh/_apps/dladownload/"


def schleswig_holstein():
    """Tiles found 10 km at a time, one to a job (the service builds each job's ZIP and allows one file in it)."""
    tiles = {}
    for e in range(420000, 680000, 10000):
        for n in range(5900000, 6110000, 10000):
            time.sleep(0.2)
            q = {"bbox": f"{e},{n},{e + 10000},{n + 10000}", "crs": "EPSG:25832", "type[]": "lod2"}
            d = json.loads(text(SH + "_ajax/overview.php?" + P.urlencode(q)))
            for f in (d.get("result") or {}).get("features", []) if d.get("success") else []:
                tiles[f["properties"]["kachel_n"]] = f["properties"]["ogc_fid"]
    return [(n, "sh:" + json.dumps({n: tiles[n]})) for n in sorted(tiles)]


def sh_order(url):
    """The file of a job: started, waited for."""
    t = json.loads(url[3:])
    q = [("file[]", n + ".xml") for n in t] + [("id[]", i) for i in t.values()]
    q += [("action", "start"), ("type", "lod2"), ("buttonClass", "grau"), ("username", "")]
    d = json.loads(text(SH + "multi.php?" + P.urlencode(q)))
    if not d.get("success"):
        raise IOError("job refused: " + json.dumps(d)[:200])
    job = d["id"]
    for _ in range(120):
        time.sleep(3)
        s = json.loads(text(SH + "multi.php?" + P.urlencode({"action": "status", "job": job})))
        if s.get("finished") or s.get("done") or s.get("status") in ("done", "finished", "ready") or s.get("url") or s.get("download"):
            return SH + "multi.php?" + P.urlencode({"action": "download", "job": job})
    raise IOError("job not finished: " + json.dumps(s)[:200])


def jobs(state):
    if state == "NW":
        b = "https://www.opengeodata.nrw.de/produkte/geobasis/3dg/lod2_gml/lod2_gml/"
        d = json.loads(text(b + "index.json"))
        return [(f["name"], b + f["name"]) for f in d["datasets"][0]["files"] if f["name"].endswith(".gml")]
    if state == "BY":
        s = text("https://geodaten.bayern.de/odd/a/lod2/citygml/meta/metalink/09.meta4")
        return named(sorted(set(re.findall(r"https://download1\.bayernwolke\.de/a/lod2/citygml/[\d_]+\.gml", s))))
    if state == "RP":
        return named(links("https://geobasis-rlp.de/data/geb3dlo/current/gml/", r'href="([^"]+\.gml)"'))
    if state == "NI":
        d = json.load(open(os.path.join(ROOT, "ni.geojson"),
                           encoding="utf-8"))
        return named(f["properties"]["xml"] for f in d["features"])
    if state == "BB":
        return named(links("https://data.geobasis-bb.de/geobasis/daten/3d_gebaeude/lod2_gml/", r'href="([^"]+\.zip)"'))
    if state == "BE":
        return named(links("https://gdi.berlin.de/data/a_lod2/atom/0.atom", r'href="([^"]+\.zip)"'))
    if state == "HE":
        return hessen()
    if state == "HH":
        return [("HH", "https://daten-hamburg.de/opendata/3d_stadtmodell_lod2/LoD2-DE_HH_2026-04-28.zip")]
    if state == "HB":
        return named("https://gdi2.geo.bremen.de/inspire/download/LoD/data/" + n
                     for n in ("LOD2_CITYGML_HB.zip", "LOD2_CITYGML_BHV.zip"))
    if state == "MV":
        return named(links("https://www.geodaten-mv.de/dienste/gebaeude_atom?type=dataset&id=8397b554-5cb9-4274-8be8-c20490d9a6e8",
                           r'href="([^"]+(?:\.zip|format=zip[^"]*))"'))
    if state == "ST":
        ids = re.findall(r'"id":\s*"(\d+)",\s*"label"', text("https://www.lvermgeo.sachsen-anhalt.de/de/gdp-download-lod2.html"))
        return [(i, "https://www.lvermgeo.sachsen-anhalt.de/de/mod/4,1965,501/ajax/1/prepare/?items=" + i + "&format=zip")
                for i in sorted(set(ids))]
    if state == "SH":
        return schleswig_holstein()
    if state == "BW":
        return grid("https://opengeodata.lgl-bw.de/data/lod2/LoD2_32_{e}_{n}_2_bw.zip", 387, 611, 2, 5262, 5518, 2)
    if state == "SN":
        return grid("https://geocloud.landesvermessung.sachsen.de/public.php/dav/files/AyJqXpJAZJXomCb/"
                    "lod2_33{e}_{n}_2_sn_citygml.zip", 276, 502, 2, 5556, 5732, 2)
    if state == "CH":
        return swiss_sheets()
    if state == "WIEN":         # Vienna's generalised roof model (LOD2.1, with roofType), one file per 1:1000 sheet
        d = json.loads(text("https://data.wien.gv.at/daten/geo?service=WFS&request=GetFeature&version=1.1.0"
                            "&typeName=ogdwien:MZKBLATT1000OGD&srsName=EPSG:4326&outputFormat=json"))
        sheets = sorted({f["properties"]["MZK1000"] for f in d["features"] if f["properties"].get("MZK1000")})
        return [(s, f"https://www.wien.gv.at/ma41datenviewer/downloads/geodaten/lod2_gml/{s}_lod2_gml.zip")
                for s in sheets]
    if state == "EE":
        page = "https://geoportaal.maaruum.ee/eng/Download-3D-data-p837.html"
        files = sorted(set(re.findall(r"f=(hooned_lod2-[^&\"']+-citygml\.zip)", text(page))))
        return [(P.unquote(f), f"{EE}?lang_id=2&plugin_act=otsing&andmetyyp=hooned_lod2&dl=1&f={f}&page_id=837")
                for f in files if "eesti" not in f]     # (the municipalities; the national file is all of them again)
    raise SystemExit("unknown state " + state)


EE = "https://geoportaal.maaruum.ee/index.php"
STAC = "https://data.geo.admin.ch/api/stac/v0.9/collections/ch.swisstopo.swissbuildings3d_3_0/items"


def swiss_sheets():
    """swissBUILDINGS3D 3.0: the newest File Geodatabase of each map sheet (1:25k sheet quarters; older years of a
    sheet are kept in the catalogue too). The GDB, not the CityGML: every sheet has one (a CityGML only about half),
    at half the size."""
    newest, url = {}, STAC + "?limit=100"
    while url:
        d = json.loads(text(url))
        for f in d["features"]:
            p = f["id"].split("_")
            gdb = [a["href"] for a in f["assets"].values() if a["href"].endswith(".gdb.zip")]
            if len(p) == 5 and gdb and p[3] >= newest.get(p[4], ("",))[0]:
                newest[p[4]] = (p[3], gdb[0])
        url = next((ln["href"] for ln in d["links"] if ln["rel"] == "next"), None)
        time.sleep(0.2)
    return [(sheet, u) for sheet, (_, u) in sorted(newest.items())]


def _inside(x, y, r):
    """Is (x, y) inside ring r ((n, >=2) array)?"""
    xs, ys = r[:, 0], r[:, 1]
    xj, yj = np.roll(xs, 1), np.roll(ys, 1)
    cross = (ys > y) != (yj > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        xi = (xj - xs) * (y - ys) / (yj - ys) + xs
    return bool(np.count_nonzero(cross & (x < xi)) % 2)


def _point_in(r):
    """A point inside ring r (its centroid when that is inside; else the middle of the widest stretch across it at
    the centroid's northing): the runtime joins a record to the footprint it stands in."""
    c = centroid([[(float(p[0]), float(p[1]), 0.0) for p in r]])
    if c is None:
        return None
    if _inside(c[0], c[1], r):
        return c
    xs, ys = r[:, 0], r[:, 1]
    xj, yj = np.roll(xs, 1), np.roll(ys, 1)
    cut = (ys > c[1]) != (yj > c[1])
    xi = np.sort((xj - xs)[cut] * (c[1] - ys[cut]) / (yj - ys)[cut] + xs[cut])
    if len(xi) < 2:
        return c
    k = int(np.argmax(xi[1::2] - xi[0::2][:len(xi[1::2])]))
    return (float(xi[2 * k] + xi[2 * k + 1]) / 2, c[1], c[2])


def swiss_rows(gdb):
    """Rows of a swissBUILDINGS3D File Geodatabase: one per footprint (layer Floor: a building's solid), with the roof
    elements (layer Roof, top faces with their overhangs) of its building unit that stand over it. The roof shape is
    read from the faces (lod2_classify); the height is from the ground point to the top of the roof."""
    import lod2_ogr
    floors, roofs = {}, {}
    with lod2_ogr.Dataset(gdb) as ds:
        for at, wkb in ds.features("Floor", {"GEBAEUDEEINHEIT", "UUID", "GELAENDEPUNKT", "GESAMTHOEHE"}):
            rs = [np.asarray(r, np.float64) for r in lod2_ogr.rings(wkb) if len(r) >= 3]
            if not rs:
                continue
            big = max(rs, key=lambda r: (centroid([[tuple(p) for p in r]]) or (0, 0, 0))[2])
            floors.setdefault(at.get("GEBAEUDEEINHEIT") or at.get("UUID"), []).append(
                {"ring": big, "rings": rs, "ground": _num(at.get("GELAENDEPUNKT")), "total": _num(at.get("GESAMTHOEHE")),
                 "roofs": []})
        for at, wkb in ds.features("Roof", {"GEBAEUDEEINHEIT", "UUID"}):
            rs = [np.asarray(r, np.float64) for r in lod2_ogr.rings(wkb) if len(r) >= 3]
            if rs:
                roofs.setdefault(at.get("GEBAEUDEEINHEIT") or at.get("UUID"), []).append(rs)
    for unit, fl in floors.items():
        fl.sort(key=lambda f: lod2_classify.canonical([f["ring"]]))     # (a roof over two outlines: not the file's first)
        for rs in roofs.get(unit, ()):
            pts = np.concatenate(rs)
            x, y = float(pts[:, 0].mean()), float(pts[:, 1].mean())
            k = next((i for i, f in enumerate(fl) if _inside(x, y, f["ring"])), None)
            if k is None:
                k = int(np.argmin([np.hypot(*(f["ring"][:, :2].mean(0) - (x, y))) for f in fl]))
            fl[k]["roofs"] += rs
        for f in fl:
            c = _point_in(f["ring"])
            if c is None:
                continue
            area = sum(abs((centroid([[tuple(p) for p in r]]) or (0, 0, 0))[2]) for r in f["rings"])
            # (the ground: swisstopo's terrain point of the building, as its GESAMTHOEHE is measured from; the
            # footprint's own lowest corner on a slope, or with a basement ramp, would add metres)
            z0 = f["ground"]
            if not math.isfinite(z0):
                z0 = float(min(r[:, 2].min() for r in f["rings"]))
            code, rise = lod2_classify.classify_rise(f["roofs"]) if f["roofs"] else (None, 0.0)
            zt = float(max(r[:, 2].max() for r in f["roofs"])) if f["roofs"] else None
            zr = zt - rise if zt is not None else None          # (the roof height is zt - zr: the shape's rise)
            h = zt - z0 if zt is not None and math.isfinite(z0) else f["total"]
            az = ridge([[tuple(p) for p in r] for r in f["roofs"]]) if f["roofs"] else None
            yield {"x": round(c[0], 2), "y": round(c[1], 2), "epsg": 2056, "area": round(area, 1),
                   "roof": str(code) if code else "", "height": round(h, 2) if math.isfinite(h) else "",
                   "z0": round(z0, 2) if math.isfinite(z0) else "", "zr": "" if zr is None else round(zr, 2),
                   "zt": "" if zt is None else round(zt, 2), "ridge": "" if az is None else round(az, 1),
                   "part": int(len(fl) > 1)}


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return float("nan")


def rows_of(path, name, depth=0):
    """Rows of a GML, or of every GML in a ZIP (and in ZIPs inside it)."""
    with open(path, "rb") as f:
        head = f.read(4)
    if head[:2] != b"PK":
        with open(path, "rb") as f:
            yield from parse(f)
        return
    with zipfile.ZipFile(path) as z:
        gdbs = sorted({n.split(".gdb/")[0] + ".gdb" for n in z.namelist() if ".gdb/" in n})
        if gdbs:            # (a File Geodatabase is a folder: unpacked next to the download, read, removed)
            d = tempfile.mkdtemp(dir=TMP)
            try:
                for n in z.namelist():
                    if ".gdb/" in n and not n.endswith("/") and ".." not in n and not n.startswith("/"):
                        z.extract(n, d)
                for g in gdbs:
                    yield from swiss_rows(os.path.join(d, g))
            finally:
                shutil.rmtree(d, ignore_errors=True)
            return
        for n in z.namelist():
            low = n.lower()
            if low.endswith(".zip") and depth < 3:
                fd, p = tempfile.mkstemp(dir=TMP, suffix=".zip")
                with os.fdopen(fd, "wb") as o, z.open(n) as i:
                    while b := i.read(1 << 20):
                        o.write(b)
                try:
                    yield from rows_of(p, n, depth + 1)
                finally:
                    os.remove(p)
            elif low.endswith((".gml", ".xml")) and "meta" not in low:
                with z.open(n) as f:
                    yield from parse(f)


def work(job):
    name, url = job
    p = os.path.join(TMP, f"{os.getpid()}.part")
    for attempt in range(6):
        try:
            real = text(url).strip() if "/prepare/" in url else sh_order(url) if url.startswith("sh:") else url
            with get(real, 300) as r, open(p, "wb") as o:
                while b := r.read(1 << 20):
                    o.write(b)
            break
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                return name, None, 0, "empty"
            err = f"http {e.code}"
        except Exception as e:      # (a dropped connection: the next attempt, later)
            err = repr(e)[:120]
        time.sleep(15 * (attempt + 1))
    else:
        return name, None, 0, err
    try:
        size = os.path.getsize(p)
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        n = 0
        for r in rows_of(p, name):
            w.writerow([r[k] for k in FIELDS])
            n += 1
        return name, gzip.compress(buf.getvalue().encode(), 6), size, n
    except Exception as e:
        return name, None, 0, "parse " + repr(e)[:120]
    finally:
        os.remove(p)


def low():
    try:
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
    except Exception:
        pass


def out_path(state, kind, importer=IMPORTER, root=None):
    """A state's import file of an importer revision (this one's by default): kind "csv.gz" (the rows), "done" (the tiles done), "err" (the
    tiles that failed), "complete" (the mark that every tile is done)."""
    return os.path.join(ROOT if root is None else root, "out", f"{state}.i{importer}.{kind}")


def complete(state):
    """The importer revision of the state's complete import (fetch wrote its mark), the first of ACCEPTED; 0: none."""
    return next((i for i in ACCEPTED if os.path.exists(out_path(state, "complete", i))), 0)


def rows(state, importer=IMPORTER):
    with gzip.open(out_path(state, "csv.gz", importer), "rt", newline="") as f:
        for r in csv.reader(f):
            yield r


def imported(path):
    """Where each tile of an import's rows lies: [(km east, km north) of its middle row, or None: a tile without rows].
    fetch appends one gzip member per tile it had, in the order of its log. The same rows twice are one tile (a run
    stopped between a tile's rows and its line in the log fetched it again): the later ones, which the log has. A tile
    without rows twice cannot be told from two such tiles here (missing)."""
    out, parts, rest, d = {}, [], b"", zlib.decompressobj(31)
    with open(path, "rb") as f:
        while buf := rest or f.read(CHUNK):
            parts.append(d.decompress(buf))
            rest = d.unused_data
            if d.eof:
                t = b"".join(parts)
                parts, d = [], zlib.decompressobj(31)
                key = hashlib.sha256(t).digest() if t else len(out)
                out.pop(key, None)
                lines = t.split(b"\n")[:-1]
                xy = [[float(v) for v in ln.split(b",")[:2]] for ln in lines[::len(lines) // 200 + 1]]
                out[key] = tuple(np.median(xy, 0) / 1000) if xy else None
    return list(out.values())


def missing(names, got, square):
    """How many of the log's tiles (names, in its order) have no rows, not even none, in the import (got: imported()'s,
    in the same order). square: {(km east, km north): the tile's place in names}. The tiles known by where their rows
    lie part both lists into stretches, and each is counted alone: over the whole import a tile without rows fetched
    twice (a stopped run) made up for one that was not there."""
    known = [(i, square[k]) for i, g in enumerate(got) if g and (k := (int(g[0]) % 1000, int(g[1]))) in square]
    # (the longest run of them in the log's order: a tile whose rows lie mostly in the next square is not one)
    ends, at, back = [], [], []
    for j, (_, n) in enumerate(known):
        p = bisect.bisect_left(ends, n)
        ends[p:p + 1], at[p:p + 1] = [n], [j]
        back.append(at[p - 1] if p else -1)
    run, j = [], at[-1] if at else -1
    while j >= 0:
        run.append(known[j])
        j = back[j]
    if len(run) < 0.99 * len(known):    # (the log is not in the import's order: the whole alone)
        run = []
    count, m0, n0 = 0, -1, -1
    for m, n in [*run[::-1], (len(got), len(names))]:
        count += max(0, (n - n0) - (m - m0))
        m0, n0 = m, n
    return count


def doubtful(state, importer=IMPORTER, root=None):
    """(count, names) of the tiles of a state's import that were not there (404, 410) and are in its log as done all the
    same: importer 2 counted them as empty tiles, for the listed sources too (GUESSED), so its .complete mark does not
    say that every file was had. Such a tile is in the log and has no rows, not even none (missing). The names are those it can be among: a tile whose name has its square is ruled out when rows lie in it."""
    if state in GUESSED:
        return 0, []
    with open(out_path(state, "done", importer, root), encoding="utf-8") as f:
        names = list(dict.fromkeys(n for n in f.read().split("\n") if n))
    got = imported(out_path(state, "csv.gz", importer, root))
    had = {(int(g[0]) % 1000, int(g[1])) for g in got if g}       # (km; an easting may have its zone in front)
    at = {n: (int(m[1]), int(m[2])) for n in names if (m := SQUARE.search(n))}
    size = 1                    # (km: the squares' side, their smallest step east or north)
    if at:
        steps = np.concatenate([np.diff(np.unique(v)) for v in zip(*at.values())])
        size = int(steps.min()) if len(steps) else 1
    count = missing(names, got, {((at[n][0] + i) % 1000, at[n][1] + j): k for k, n in enumerate(names) if n in at
                                 for i in range(size) for j in range(size)})
    if not count:
        return 0, []
    among = [n for n in names if n not in at or not any(
        (at[n][0] + i, at[n][1] + j) in had for i in range(size) for j in range(size))]
    return count, among if len(among) >= count else names


# A German tile's square in its file's name: km east (its UTM zone in front or not) and km north (47 to 55 N).
SQUARE = re.compile(r"(?<!\d)(?:3[23]_?)?(\d{3})[_-](5[2-9]\d\d|60\d\d|61[01]\d)(?!\d)")


def num(s):
    return float(s) if s else float("nan")


def read(state, importer=IMPORTER):
    """(epsg, rows) of a state, a chunk at a time: (x, y, code, height, roof height, ridge degrees from grid north or
    NaN: none)."""
    out = {}
    for x, y, epsg, area, roof, height, z0, zr, zt, ridge, part in rows(state, importer):
        try:
            code = int(roof) if roof else 0
        except ValueError:
            code = 0
        h = num(height)
        lo, hi, g = num(zr), num(zt), num(z0)
        if not h > 0.5 and hi > g:         # (none, or a placeholder: Vienna gives some 0.01)
            h = hi - g
        rh = hi - lo if hi >= lo else 0.0
        if not 0.5 < h < 400:
            continue
        v = out.setdefault(int(epsg or 0), [])
        az = num(ridge)
        v.append((float(x), float(y), code, h, rh, az if code in RIDGED else float("nan")))
        if len(v) >= CHUNK:
            yield int(epsg or 0), v
            out[int(epsg or 0)] = []
    yield from out.items()


def tiles(lat, lon):
    n = 1 << ZOOM
    r = np.radians(lat)
    return ((lon + 180) / 360 * n).astype(np.int32), ((1 - np.arcsinh(np.tan(r)) / math.pi) / 2 * n).astype(np.int32)


def to_wgs84(epsg):
    """The transformer of grid epsg to EPSG:4326 (.transform(x, y) -> lon, lat)."""
    from pyproj import Transformer
    return Transformer.from_crs(epsg, 4326, always_xy=True)


def true_ridge(tr, x, y, lon, lat, az):
    """Whole degrees 0..179 from true north of the ridges az (degrees from the grid's north, NaN: none -> NO_RIDGE) of
    records at grid x, y (lon, lat: the same in degrees; tr: the grid -> EPSG:4326 transformer, to_wgs84). The grid
    convergence added: in a conformal grid an angle from grid north is the same angle from the grid north's true
    azimuth, that of a GRID_STEP_M step along it: east N cos(lat) dlon, north M dlat, whose ratio needs only the
    ellipsoid's eccentricity (N / M = (1 - e2 sin^2 lat) / (1 - e2)). Rounded once, here: the rows keep a tenth."""
    out = np.full(len(az), NO_RIDGE, np.uint8)
    k = np.isfinite(az)
    if k.any():
        lon2, lat2 = tr.transform(x[k], y[k] + GRID_STEP_M)
        phi = np.radians(lat[k])
        s = np.sin(phi)
        east = (np.asarray(lon2, np.float64) - lon[k]) * np.cos(phi) * (1.0 - WGS84_E2 * s * s) / (1.0 - WGS84_E2)
        north = np.degrees(np.arctan2(east, np.asarray(lat2, np.float64) - lat[k]))
        out[k] = np.round(np.mod(az[k] + north, 180.0)) % 180
    return out


def spool(tmp, epsg, v):
    """Rows onto the end of their tiles' files: a country does not have to fit in memory. Returns the tiles' names."""
    names = set()
    a = np.array(v, np.float64)
    tr = to_wgs84(epsg)
    lon, lat = tr.transform(a[:, 0], a[:, 1])
    r = np.empty(len(a), RECORD)
    r["lat"], r["lon"] = np.round(lat * 1e6), np.round(lon * 1e6)
    r["code"], r["height"] = a[:, 2], np.round(a[:, 3] * 10)
    r["roof"] = np.round(np.minimum(a[:, 4], 200) * 10)
    r["ridge"] = true_ridge(tr, a[:, 0], a[:, 1], lon, lat, a[:, 5])
    tx, ty = tiles(lat, lon)
    t = tx.astype(np.int64) * (1 << ZOOM) + ty
    order = np.argsort(t, kind="stable")
    r, t = r[order], t[order]
    for sl in np.split(np.arange(len(t)), np.flatnonzero(np.diff(t)) + 1):
        x, y = divmod(int(t[sl[0]]), 1 << ZOOM)
        with open(os.path.join(tmp, f"{x}_{y}.bin"), "ab") as f:
            f.write(r[sl].tobytes())
        names.add(f"{x}/{y}")
    return names


# The revision `shards` makes (server/lod2roofs.BUILD_REV) and each source's folder (its SOURCES; every other code is a
# German state's). DIR is the revision's folder (".../lod2/r3"), published as it, and the manifest names the revision: a
# folder of one revision's content, or of another country's, cannot be published unnoticed (the reviews of PRs #1577 and
# #1578, 2026-12-02 and 2026-12-13).
REV = 3
FOLDERS = {"CH": "lod2-ch", "EE": "lod2-ee", "WIEN": "lod2-wien"}


def one_each(r):
    """The records of a tile, one per half metre or so (a building on the border of two source tiles, or of two states,
    is in both), ordered by position. The record kept is the tallest, then the one with the higher roof, the lower code,
    ridge and position: not the one imported first, as the tiles are imported in the order their downloads finish. So the
    same rows make the same shard, byte for byte."""
    r = r[np.lexsort((r["lon"], r["lat"], r["ridge"], r["code"], -r["roof"].astype(np.int64),
                      -r["height"].astype(np.int64)))]
    key = (r["lat"].astype(np.int64) // 5) * (1 << 32) + (r["lon"].astype(np.int64) // 5)
    return r[np.unique(key, return_index=True)[1]]


def doubt_text(state, count, among, importer):
    """What to do about a state's doubtful() tiles: only they are asked for again."""
    return (f"{state}: {count} tiles were not there (404) and count as done, among these {len(among)}: "
            f"{' '.join(among[:20])}{' ...' if len(among) > 20 else ''}. Take their names out of "
            f"{state}.i{importer}.done and run `fetch {state}` with the version that made it: it asks for them alone")


def build(dest, states):
    folders = {FOLDERS.get(s, "lod2") for s in states}
    parent, name = os.path.split(os.path.normpath(os.path.abspath(dest)))
    if name != f"r{REV}" or folders != {os.path.basename(parent)}:
        raise SystemExit(f"shards: {' '.join(states)} of this revision go to .../{' or '.join(sorted(folders))}/r{REV}, "
                         f"not to {dest} (server/lod2roofs.SOURCES)")
    missing = [s for s in states if not complete(s)]
    if missing:         # (a partial import, or one of another revision, would publish other roofs than the code's)
        raise SystemExit(f"no complete import of revision {' or '.join(map(str, ACCEPTED))} for {' '.join(missing)}: "
                         f"run `fetch` for it until every tile is done ({out_path(missing[0], 'complete')})")
    # (which importer each state's rows are of, the tiles two states share with rows of both, the tiles not had: all said
    # in the manifest, tools/check_lod2_shards.py)
    per, by, of, doubt = {}, {s: complete(s) for s in states}, {}, {}
    total = files = records = 0
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        for s in states:
            t0 = time.time()
            per[s] = 0
            for epsg, v in read(s, by[s]):
                if v:
                    for t in spool(tmp, epsg, v):
                        of.setdefault(t, set()).add(by[s])
                    per[s] += len(v)
            print(s, per[s], "importer", by[s], round(time.time() - t0), "s", flush=True)
            n, among = doubtful(s, by[s])
            if n:
                doubt[s] = n
                print(doubt_text(s, n, among, by[s]), flush=True)
        for name in sorted(os.listdir(tmp)):
            r = np.fromfile(os.path.join(tmp, name), RECORD)
            r = one_each(r)
            x, y = name[:-4].split("_")
            d = os.path.join(dest, x)
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, f"{y}.npz")
            np.savez_compressed(p, **{k: r[k] for k in RECORD.names})
            total += os.path.getsize(p)
            files += 1
            records += len(r)
    with open(os.path.join(dest, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump({"built": time.strftime("%Y-%m-%d"), "rev": REV, "importer": by, "states": per,
                   "records": records, "shards": files, "mixed": sorted(t for t, i in of.items() if len(i) > 1),
                   "doubt": doubt}, fh, indent=1)
    print("records", records, "shards", files, "MB", round(total / 1e6, 1), "bytes/record", round(total / records, 1))


def fetch(state, workers=2):
    """A state's tiles turned into rows of this IMPORTER revision, resumable: the tiles in its .done log are skipped.
    Writes the .complete mark when every tile of the state's list is done (none failed). A file that is not there (404)
    is an empty tile only where the list is a guess (GUESSED); a listed one is tried again by the next run. A state with
    an import of an older revision in ACCEPTED is not fetched again."""
    for i in ACCEPTED:
        if i != IMPORTER and os.path.exists(out_path(state, "complete", i)):
            print(f"{state}: its import of revision {i} is complete and as good (`shards` takes it): nothing fetched. "
                  f"To import it again, move {state}.i{i}.* away", flush=True)
            return
        if i != IMPORTER and os.path.exists(out_path(state, "done", i)):
            raise SystemExit(f"{state}: its import of revision {i} is partway. Finish it with the version that began it "
                             f"(`shards` takes it), or move {state}.i{i}.* away to begin again with revision {IMPORTER}")
    os.makedirs(os.path.join(ROOT, "out"), exist_ok=True)
    os.makedirs(TMP, exist_ok=True)
    low()
    mark = out_path(state, "complete")
    if os.path.exists(mark):
        os.remove(mark)         # (complete again only once this run has every tile of today's list)
    done_p = out_path(state, "done")
    done = set(open(done_p, encoding="utf-8").read().split("\n")) if os.path.exists(done_p) else set()
    every = jobs(state)
    if not every:           # (the source's page or index changed: an import of nothing is not a complete one)
        raise SystemExit(f"{state}: its tile list is empty; nothing fetched")
    todo = [j for j in every if j[0] not in done]
    print(state, "todo", len(todo), "done", len(done), flush=True)
    t0, got, rows_n, errs, none = time.time(), 0, 0, 0, 0
    with mp.Pool(workers, initializer=low) as pool, open(out_path(state, "csv.gz"), "ab") as out, \
            open(done_p, "a", encoding="utf-8") as dl, open(out_path(state, "err"), "a", encoding="utf-8") as el:
        for i, (name, blob, size, res) in enumerate(pool.imap_unordered(work, todo), 1):
            if blob is not None:
                out.write(blob)
                out.flush()
                got += size
                rows_n += res
            empty = blob is None and res == "empty"
            none += empty
            if empty and state not in GUESSED:
                empty, res = False, "http 404: listed, but not there"
            if blob is not None or empty:
                dl.write(name + "\n")
                dl.flush()
                done.add(name)
            else:
                errs += 1
                el.write(f"{name}\t{res}\n")
                el.flush()
            if i % 200 == 0 or i == len(todo):
                print(f"{state} {i}/{len(todo)} rows {rows_n} GB {got / 1e9:.1f} err {errs} "
                      f"min {(time.time() - t0) / 60:.0f}", flush=True)
    print(state, "done: rows", rows_n, "errors", errs, "not there", none, flush=True)
    left = [j[0] for j in every if j[0] not in done]
    if not left:
        with open(mark, "w", encoding="utf-8") as f:
            json.dump({"importer": IMPORTER, "tiles": len(every), "finished": time.strftime("%Y-%m-%d")}, f)
    else:
        print(state, "incomplete:", len(left), "tiles not done; run fetch again:", *left[:20], flush=True)


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "fetch":
        fetch(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 2)
    elif len(sys.argv) >= 4 and sys.argv[1] == "shards":
        build(sys.argv[2], sys.argv[3:])
    elif len(sys.argv) >= 3 and sys.argv[1] == "validate":     # (URLs, or @file of URLs)
        validate([u for a in sys.argv[2:] for u in (open(a[1:]).read().split() if a.startswith("@") else [a])])
    else:
        raise SystemExit(__doc__)
