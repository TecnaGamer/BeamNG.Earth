"""Spain's province outlines for the regional look (server/spainhouses.py): server/data/es_provinces.bin + .json.

    npm pack es-atlas@0.6.0 && tar xzf es-atlas-0.6.0.tgz
    python3 tools/build_spain_regions.py package/es/provinces.json

es-atlas (MIT) is the IGN's administrative limits (CC BY 4.0, (c) Instituto Geografico Nacional) as TopoJSON,
simplified to a ~200 m grid: good enough to pick an architectural zone, not a legal border. Deterministic.
"""
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_regional_data as brd  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "server/data"


def polygons(topo, layer="provinces"):
    """[(id, name, [rings as [[lon, lat], ...]])] of a quantized TopoJSON's polygons."""
    (sx, sy), (tx, ty) = topo["transform"]["scale"], topo["transform"]["translate"]
    arcs = []
    for arc in topo["arcs"]:
        x = y = 0
        pts = []
        for dx, dy in arc:
            x, y = x + dx, y + dy
            pts.append([x * sx + tx, y * sy + ty])
        arcs.append(pts)

    def ring(ids):
        out = []
        for i in ids:
            a = arcs[i] if i >= 0 else arcs[~i][::-1]
            out += a if not out else a[1:]
        return out
    for g in topo["objects"][layer]["geometries"]:
        for poly in ([g["arcs"]] if g["type"] == "Polygon" else g["arcs"]):
            yield g["id"], g["properties"]["name"], [ring(r) for r in poly]


def main(src, out=OUT):
    raw = Path(src).read_bytes()
    parts, names = [], {}
    for code, name, rings in polygons(json.loads(raw)):
        if code > "52":                 # (Gibraltar is in the IGN's file without a province)
            continue
        names[code] = name
        parts.append((code, [r for r in rings if len(r) >= 4]))
    data = brd.band_file(parts, sorted(names))
    (Path(out) / "es_provinces.bin").write_bytes(data)
    (Path(out) / "es_provinces.json").write_text(json.dumps({
        "source": "es-atlas 0.6.0 (MIT, Martin Gonzalez), from the IGN's administrative limits",
        "licence": "CC BY 4.0, (c) Instituto Geografico Nacional", "source_sha256": hashlib.sha256(raw).hexdigest(),
        "provinces": dict(sorted(names.items()))}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(names), "provinces,", len(parts), "parts,", len(data) // 1000, "kB")


if __name__ == "__main__":
    main(sys.argv[1])
