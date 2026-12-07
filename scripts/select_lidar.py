#!/usr/bin/env python3
"""Helper for download_lidar.bat: list remaining Geoportal.lt LiDAR sheets and resolve selections."""
import argparse
import csv
import glob
import os
import sys

ROOT = r"K:\SteamLibrary\steamapps\common\BeamNG.drive.earth"
CSV_PATH = os.path.join(ROOT, "data", "lithuania", "raw", "LiDAR_lapai_URL.csv")
DONE_PATH = os.path.join(ROOT, "data", "lithuania", "terrarium", ".done_sheets.txt")
PARTS_DIR = os.path.join(ROOT, "data", "lithuania", "terrarium_parts")


def load_status():
    done = set()
    if os.path.isfile(DONE_PATH):
        with open(DONE_PATH, encoding="utf-8") as f:
            done = {line.strip() for line in f if line.strip()}
    in_parts = set()
    for p in glob.glob(os.path.join(PARTS_DIR, "*", ".done_sheets.txt")):
        with open(p, encoding="utf-8") as f:
            in_parts.update(line.strip() for line in f if line.strip())
    with open(CSV_PATH, encoding="utf-8-sig", newline="") as f:
        rows = [
            {"index": r["INDEKSAS"].strip(), "name": r["PAVAD"].strip()}
            for r in csv.DictReader(f)
        ]
    remaining = [r for r in rows if r["index"] not in done]
    return rows, done, in_parts, remaining


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--resolve", nargs="*")
    args = ap.parse_args()

    rows, done, in_parts, remaining = load_status()
    if args.list:
        print(f"Completed in terrarium : {len(done)} / {len(rows)} sheets")
        print(f"Remaining not merged   : {len(remaining)} sheets\n")
        if not remaining:
            print("  All 23 sheets are already merged into data\\lithuania\\terrarium!")
            return
        for i, r in enumerate(remaining, 1):
            tag = " [converted in terrarium_parts]" if r["index"] in in_parts else ""
            print(f"  [{i:2d}] {r['index']:5s} | {r['name']}{tag}")
        return

    if args.resolve is not None:
        valid_ids = {r["index"] for r in rows}
        out = []
        tokens = " ".join(args.resolve).replace(",", " ").split()
        for tok in tokens:
            if "-" in tok:
                parts = tok.split("-", 1)
                if parts[0].isdigit() and parts[1].isdigit():
                    a, b = int(parts[0]), int(parts[1])
                    if 1 <= a <= b <= len(remaining):
                        out.extend(r["index"] for r in remaining[a - 1 : b])
                        continue
            if tok.isdigit():
                idx = int(tok)
                if 1 <= idx <= len(remaining):
                    out.append(remaining[idx - 1]["index"])
                    continue
            norm = tok.replace("_", "/")
            if norm in valid_ids:
                out.append(norm)
        print(" ".join(dict.fromkeys(out)))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
