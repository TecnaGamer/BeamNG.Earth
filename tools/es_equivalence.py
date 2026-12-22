#!/usr/bin/env python3
"""Spain's switches change nothing outside Spain: the road and building tiles of sample places built with them off
and on, compared byte for byte, and the time each build took.

    python tools/es_equivalence.py                      # the default places (Paris, Perpignan, Lisbon, Andorra, NYC)
    python tools/es_equivalence.py 43.30,-1.98 41.38,2.17 # these places (lat,lon); one in Spain differs, as it should

Each build runs in its own process (the switches are read at import) with BNE_REVISIT and BNGE_PLANCACHE off, so
nothing is taken from an earlier build: the cache of downloaded data is shared and must already hold the places (one
visit in the game, or a run of this with the network on). The switches on: BNE_ES_HOUSES, BNE_CATASTRO (its requests
only in Spain) and BNE_RAMP_EXCESS at its default "es". Prints one line per place: same / DIFFERENT (and which
files), the seconds of each build; exits 1 if a place outside Spain differs.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLACES = [("Paris", 48.8566, 2.3522), ("Perpignan", 42.6987, 2.8956), ("Lisbon", 38.7223, -9.1393),
          ("Andorra la Vella", 42.5063, 1.5218), ("New York", 40.7484, -73.9857)]
OFF = {"BNE_ES_HOUSES": "off", "BNE_CATASTRO": "off", "BNE_RAMP_EXCESS": "off"}
ON = {"BNE_ES_HOUSES": "on", "BNE_CATASTRO": "on", "BNE_RAMP_EXCESS": "es"}
CHILD = r'''
import os, queue, sys, time
sys.path.insert(0, os.path.join(sys.argv[1], "server"))
os.chdir(sys.argv[1])
import blockworker, dem
lat, lon, out = float(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
blockworker.init(os.path.expanduser("~/.cache/beamng-earth"), False, True, True, True, True, queue.Queue(), 30,
                 blockworker.AIRPORTS_POINTER, True)
t = time.perf_counter()
blockworker.roads_tile(1, lat, lon, dem.zoom_for(lat, 2.5), 0, 0, out, "/temp/es_equivalence", True, 0.0, True, False,
                       True)
print("SECONDS", time.perf_counter() - t)
'''


def build(lat, lon, env, out):
    e = dict(os.environ, BNE_REVISIT="off", BNGE_PLANCACHE="off", PYTHONIOENCODING="utf8", **env)
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(CHILD)
    try:
        r = subprocess.run([sys.executable, "-I", f.name, ROOT, str(lat), str(lon), out], env=e, capture_output=True,
                           text=True, encoding="utf8", errors="replace", timeout=1800)
    finally:
        os.unlink(f.name)
    secs = [float(ln.split()[1]) for ln in r.stdout.splitlines() if ln.startswith("SECONDS")]
    if r.returncode or not secs:
        raise RuntimeError(f"build at {lat},{lon} failed:\n{r.stderr[-2000:]}")
    files = {}
    for name in sorted(os.listdir(out)):
        with open(os.path.join(out, name), "rb") as fh:
            files[name] = hashlib.sha256(fh.read()).hexdigest()
    return files, secs[0]


def main(argv):
    places = PLACES if not argv else [(a, *map(float, a.split(","))) for a in argv]
    sys.path.insert(0, os.path.join(ROOT, "server"))
    os.environ["BNE_ES_HOUSES"] = "on"
    import spainhouses
    bad = 0
    rows = []
    for name, lat, lon in places:
        spain = bool(spainhouses.in_spain([lat], [lon])[0])
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            fa, ta = build(lat, lon, OFF, a)
            fb, tb = build(lat, lon, ON, b)
        diff = sorted(k for k in set(fa) | set(fb) if fa.get(k) != fb.get(k))
        same = not diff
        if not same and not spain:
            bad += 1
        rows.append({"place": name, "lat": lat, "lon": lon, "in_spain": spain, "same": same, "files": len(fa),
                     "differ": diff, "seconds_off": round(ta, 2), "seconds_on": round(tb, 2)})
        print(f"{name:18s} {'Spain ' if spain else 'abroad'} {'same' if same else 'DIFFERENT ' + ','.join(diff)}"
              f"  ({len(fa)} files; off {ta:.1f} s, on {tb:.1f} s)", flush=True)
    print(json.dumps(rows, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    t0 = time.perf_counter()
    rc = main(sys.argv[1:])
    print(f"{time.perf_counter() - t0:.0f} s in all", file=sys.stderr)
    sys.exit(rc)
