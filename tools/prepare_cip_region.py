"""Run the player's road planner offline over an area and its neighbours.

Use a dedicated, populated source cache with pinned map data, LiDAR and a
local CIP archive. Run again after adding missing inputs. Pass the resulting
run directories to build_cip_region.py. This tool never publishes a pack.
"""
import argparse
import json
import logging
import os
from pathlib import Path
import sys

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER))


def configure(args):
    # Apply before importing the planner. The generic bake_area switches turn
    # off local overlays globally, which changes the player's plan identities.
    # Here the CIP exporter's per-cell eligibility checks exclude local inputs.
    os.environ["BNGE_DEM_CDN"] = args.release
    import experimental
    import mtrelease
    if not mtrelease.release_ok(args.release):
        raise ValueError("invalid Mapterhorn release")
    if not args.archive.is_dir() or not args.cache.is_dir():
        raise ValueError("a local archive and an existing pre-generation cache are required")
    experimental.apply_defaults(os.environ)
    os.environ.update(BNE_BRIDGE_PROFILE="curve", BNE_V2_CIP="on", BNE_V2_CIP_URL=str(args.archive.resolve()),
                      BNE_V2_CIP_BUILD=args.build, BNGE_OVERTURE_RELEASE=args.map_release,
                      BNGE_CIP_PLANS="1", BNGE_CIP_ELEVATION="1",
                      BNGE_CIP_DIRECT="1", BNGE_CIP_BATCH="1", BNGE_CIP_PACKS="1",
                      BNE_REVISIT_SKIP="plans,cellfacts,portaldecks", BNE_LIDAR_GAPS_WAIT="120")


def prepare(args):
    configure(args)
    import npyguard  # noqa: F401
    import numpy as np
    import blockworker
    import mapcells
    import pagesdata
    import plancache
    import build_cip_plans

    cells = mapcells.cells_for_bbox(*args.bbox, max_cells=4096)
    if not cells:
        raise ValueError("empty region")
    cache = str(args.cache.resolve())
    plancache.start_run(cache)
    run = Path(cache) / "plans" / os.environ[plancache.RUN_ENV]
    pagesdata.ensure_session(cache)
    blockworker.init(cache, True, True, True, True, True, None, logging.WARNING,
                     blockworker.AIRPORTS_POINTER, True, 0, None, False)
    state = blockworker._s
    if state.dem.cdn_release != args.release:
        raise ValueError("worker and requested elevation releases differ")
    grader, _ = state.anchor(1, *cells[0].center())
    failed = {}
    for key in cells:
        w, s, e, n = key.bounds()
        # As in bake_area, let the actual planner decide the halo to read.
        lat, lon = np.meshgrid(np.linspace(s, n, 3), np.linspace(w, e, 3))
        try:
            grader.prepare(lat.ravel(), lon.ravel())
        except Exception as exc:
            failed[str(key)] = type(exc).__name__
    complete = sorted(p.stem for p in Path(plancache.frames_dir(str(run))).glob("*/*.npz")
                      if build_cip_plans.candidate(p) is not None)
    requested = {"%d_%d_%d" % tuple(k) for k in cells}
    with state.dem._lock:
        gaps = sorted(state.dem._missing_elevation)
    return dict(run=str(run), requested=len(cells), complete=complete, missing=sorted(requested - set(complete)),
                errors=failed, missing_elevation=["%d/%d/%d" % k for k in gaps], capped=len(gaps) == 4096)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--map-release", required=True)
    parser.add_argument("--build", required=True)
    parser.add_argument("--release", required=True, help="pinned Mapterhorn release")
    parser.add_argument("--bbox", type=lambda s: tuple(map(float, s.split(","))), required=True, help="S,W,N,E")
    print(json.dumps(prepare(parser.parse_args()), indent=2))
