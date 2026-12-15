#!/usr/bin/env python3
"""check_spain.py: Spain's buildings checked before starting the game (docs/SPAIN.md, "Checking it in the game").

    python tools/check_spain.py                 # the ten points of beamngEarth_esselftest: each PASS or what is wrong
    python tools/check_spain.py --json out.json # ... and every number, for comparing two runs
    python tools/check_spain.py 41.39 2.165     # one place

Runs with BNE_ES_HOUSES=on whatever the environment says: it checks the code and the data, not the setting (the
in-game check reports the setting). Exits 1 when a point has a problem."""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["BNE_ES_HOUSES"] = "on"
sys.path.insert(0, str(ROOT / "server"))

import spaincheck  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("lat", nargs="?", type=float)
    ap.add_argument("lon", nargs="?", type=float)
    ap.add_argument("--json", help="write every point's status here")
    a = ap.parse_args(argv)
    points = {"here": (a.lat, a.lon)} if a.lat is not None and a.lon is not None else \
        {k: v[:2] for k, v in spaincheck.POINTS.items()}
    out, bad = {}, 0
    data = spaincheck.data()
    for name, value in data.items():
        if value is not True:
            print(f"{'WARN' if name == 'traditional_es.npz' else 'FAIL'} data {name}: {value}")
            bad += name != "traditional_es.npz"
    for name, (lat, lon) in points.items():
        st = spaincheck.status(lat, lon, point=name if name in spaincheck.POINTS else None)
        out[name] = st
        s = st.get("sample") or {}
        where = f"{name:18s} {st['place']['zone'] or '-':16s} {st['place']['city'] or '-':10s}"
        info = (f"{s.get('near_tris', 0) / 1e3:5.1f}k tris {s.get('ms', 0):5.0f} ms  "
                + " ".join(f"{k} {v}" for k, v in sorted(s.get("types", {}).items())))
        problems = st.get("problems", []) + ([st["sample_error"]] if "sample_error" in st and name == "here" else [])
        print(f"{'FAIL' if problems else 'PASS'} {where} {info}")
        for p in problems:
            print(f"     - {p}")
        bad += bool(problems)
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    print("all points pass" if not bad else f"{bad} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
