"""Compare Windows/Linux bakes. Change the fixture in test_storefront_export_bytes.py.

Regenerate each manifest from server/ using:
    python -m tests.test_storefront_export_bytes --manifest <output>
The two outputs must match; there is no platform-specific golden to update.
"""
import argparse
import json
from pathlib import Path
import re


def read_manifest(path):
    with path.open(encoding="utf-8") as stream:
        result = json.load(stream)
    if not isinstance(result, dict) or not result:
        raise ValueError(f"{path}: expected nonempty path to SHA-256 mapping")
    if {Path(name).suffix for name in result} != {".glb", ".cdae"}:
        raise ValueError(f"{path}: need both a generated GLB and a baked CDAE")
    if any(not isinstance(h, str) or not re.fullmatch(r"[0-9a-f]{64}", h) for h in result.values()):
        raise ValueError(f"{path}: invalid storefront artifact digest")
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("linux", type=Path)
    cli.add_argument("windows", type=Path)
    args = cli.parse_args()
    try:
        linux = read_manifest(args.linux)
        windows = read_manifest(args.windows)
    except (OSError, ValueError) as exc:
        cli.exit(1, f"Storefront byte parity unavailable: {exc}\n")
    differences = [f"{key}: Linux={linux.get(key, 'missing')} Windows={windows.get(key, 'missing')}"
                   for key in sorted(linux.keys() | windows.keys()) if linux.get(key) != windows.get(key)]
    if differences:
        cli.exit(1, "Storefront byte parity failed:\n" + "\n".join(differences) + "\n")
    print(f"Storefront byte parity verified: {len(linux)} matching GLB/CDAE files")


if __name__ == "__main__":
    main()
