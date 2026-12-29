"""The paint of every made-up storefront (server/data/storefront_catalog.json), chosen so that none looks like the chain
it stands for: each identity lists the hues (CIELAB degrees) of that chain's own colours under "avoid", the paints within
KEEP_AWAY degrees of one are out, and of the rest the identity's key alone picks one.

  python3 tools/storefront_paints.py            check the catalogue (exit 1: a paint breaks the rule)
  python3 tools/storefront_paints.py --write    write every paint anew (after a name is added or its hues change)"""
import hashlib
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "server" / "data" / "storefront_catalog.json"
sys.path.insert(0, str(ROOT / "server"))
KEEP_AWAY = 45.0


def hue(colour):
    """The CIELAB hue (degrees) of an sRGB #rrggbb."""
    c = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    xyz = ((0.4124 * c[0] + 0.3576 * c[1] + 0.1805 * c[2]) / 0.95047, 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2],
           (0.0193 * c[0] + 0.1192 * c[1] + 0.9505 * c[2]) / 1.08883)
    f = [v ** (1 / 3) if v > 0.008856 else 7.787 * v + 16 / 116 for v in xyz]
    return math.degrees(math.atan2(200 * (f[1] - f[2]), 500 * (f[0] - f[1]))) % 360


def allowed(paints, avoid):
    return [name for name, colour in paints.items()
            if all(abs((hue(colour) - h + 180) % 360 - 180) >= KEEP_AWAY for h in avoid)]


def pick(paints, key, avoid):
    return max(allowed(paints, avoid), key=lambda name: hashlib.sha256(f"{key}/{name}".encode()).digest())


def main():
    from storeidentity import PAINTS
    data = json.loads(CATALOG.read_text(encoding="utf-8"))
    wrong = []
    for key, row in data["identities"].items():
        paint = pick(PAINTS, key, row["avoid"])
        if row["paint"] != paint:
            wrong.append(key)
            row["paint"] = paint
    if "--write" in sys.argv[1:]:
        text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
        CATALOG.write_text(text, encoding="utf-8", newline="\n")
        print(f"{len(wrong)} paints written")
        return 0
    print("\n".join(f"wrong paint: {key}" for key in wrong) or "every paint follows the rule")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
