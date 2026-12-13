"""Scratch layout and run identity for the wide road corpus."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

HERE = Path(__file__).resolve().parent
TREE = HERE.parents[1]
# (WIDE_CORPUS_ROOT: another scratch folder under ~/bnge-tests for a separate study, the degradation test's; the
# private places stay the corpus's own list)
ROOT = Path(os.environ.get("WIDE_CORPUS_ROOT") or Path.home() / "bnge-tests/widecorpus")
CACHE = ROOT / "cache"
PRIVATE = Path.home() / "bnge-tests/widecorpus/places_private.json"
RAW = ("dem", "mapdata", "pagesdata", "roadz", "gravity", "cdn", "airports")
def _revamped():
    """The Experimental "Revamped roads" switches, read from the server's own table (server/experimental.py FEATURES),
    so the corpus always tests exactly what players get (2026-11-21: a hard-coded copy kept the surface overlay and
    the new sidewalks after they moved to their own toggles)."""
    import ast
    tree = ast.parse((TREE / "server" / "experimental.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "FEATURES" for t in node.targets):
            for entry in ast.literal_eval(node.value):
                if entry[0] == "expRoadRevamp":
                    return dict(entry[1])
    raise RuntimeError("expRoadRevamp not found in server/experimental.py")


REVAMPED = _revamped()


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def read(path):
    return json.loads(path.read_text())


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(value, sort_keys=True, indent=1, allow_nan=False) + "\n"
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=path.name+".", suffix=".tmp", delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(serialized)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def places(ids=None, public_only=False, extra=()):
    """The catalogue's places, the private ones unless public_only, and those of every extra file (JSON arrays kept
    outside Git, such as the bridge study's sites: tools/widecorpus/run.py --extra)."""
    data = read(HERE / "places.json")
    if not public_only and PRIVATE.exists():
        data += read(PRIVATE)
    for path in extra:
        data += read(Path(path))
    by_id = {}
    for p in data:
        key = p["id"]
        if not re.fullmatch("[a-z0-9-]+", key) or key in by_id or not (
                -85 < p["lat"] < 85 and -180 <= p["lon"] <= 180):
            raise ValueError(f"invalid or duplicate place {key}")
        by_id[key] = p
    return [by_id[i] for i in ids.split(",")] if ids else data


def resolve_dem_cdn(cache, offline):
    """The release string a player's server would run with (earthd.main): the switch file's "dem" -> "bngmt" release, else
    "off". The switch is read from <cache>/cdn (online: fetched and kept there; offline: the copy on disk, however old).
    A launcher resolves it ONCE per seed and hands it to every worker as BNGE_DEM_CDN (tq477, Codex r1), so a warm, the
    offline replays and a baseline tree all read the same DEM release whatever the switch says later."""
    import cdn
    import netfetch
    try:
        rel = cdn.dem_release(netfetch.Fetcher(offline=offline), str(cache))
    except Exception:
        rel = None
    return rel or "off"


def pin_dem_cdn(cache, offline):
    """Mapterhorn's CDN release for this process, as a player's server has it (BNGE_DEM_CDN, else resolve_dem_cdn),
    before blockworker.init makes the Dem. Without it Dem.cdn_release is None and every DEM tile of z12 or lower (the
    anchor survey's z10) comes from the live endpoint as a stand-in kept in memory only: a warm kept nothing and the
    offline build failed with DemUnavailable for 10/239/422 (tq477), and the world was the endpoint's, not the pinned
    release. Returns the release or None (off)."""
    import mtrelease
    if "BNGE_DEM_CDN" not in os.environ:
        os.environ["BNGE_DEM_CDN"] = resolve_dem_cdn(cache, offline)
    env = os.environ["BNGE_DEM_CDN"].strip()
    rel = None if env.lower() in ("", "off", "0", "none") else env
    mtrelease.MT_CDN_RELEASE = rel if rel is not None and mtrelease.release_ok(rel) else None
    return mtrelease.MT_CDN_RELEASE
