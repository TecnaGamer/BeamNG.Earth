"""Fetch the public NVDB tunnel inputs for a review area through netfetch."""
import argparse
import hashlib
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import countrybounds
import fast
import netfetch
import nvdb_widths
import regionaldata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lat", type=float)
    parser.add_argument("lon", type=float)
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not (57 <= args.lat <= 72 and 3 <= args.lon <= 33):
        parser.error("enter a tunnel location in Norway")

    fast.require(nvdb_widths.NATIVE, "NVDB tunnel input prefetch")
    fetcher = netfetch.Fetcher()
    regionaldata.configure(str(args.cache_dir), fetcher)
    if countrybounds.bundled().at(args.lat, args.lon) != "NO":
        parser.error("the coordinates must resolve to Norway in the regional border data")

    # The original v025 query radius was 1,250 m around each recorded spot.
    dlat = 1250 / 111_320.0
    dlon = dlat / math.cos(math.radians(args.lat))
    bounds = args.lon - dlon, args.lat - dlat, args.lon + dlon, args.lat + dlat
    for kind in nvdb_widths.TUNNEL_TYPES:
        pages = tuple(nvdb_widths.fetch_pages(fetcher, kind, bounds, fast._ef.nvdb_geometry_page_start))
        name = f"{args.lat:.5f}_{args.lon:.5f}_{kind}.zip"
        target = args.output / name
        nvdb_widths.write_pages(target, pages)
        with target.open("rb") as handle:
            print(f"{hashlib.file_digest(handle, 'sha256').hexdigest()}  {name}")


if __name__ == "__main__":
    main()
