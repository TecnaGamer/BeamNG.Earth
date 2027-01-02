"""Run the player's road planner offline over an area and its neighbours.

Use a dedicated, populated source cache with pinned map data, LiDAR and a
local CIP archive. Run again after adding missing inputs. Pass the resulting
run directories to build_cip_region.py. This tool never publishes a pack.
"""
import argparse
from contextlib import contextmanager, ExitStack
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sys
from unittest.mock import patch

import npyfirst  # noqa: F401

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


@contextmanager
def record_facts(run, md, inputs, *, ranges=None, signs=False):
    """Capture only the normal producers' completed products. Like bake_area,
    run in a dedicated process with no other clients of the patched stores."""
    import cipfacts
    import mapcells
    import numpy as np
    import roadlayercache
    import roads
    import roadwidth
    import cip
    import mapdata
    original = roads._facts_store
    read_arrays = cip.layer_arrays
    sources = {}

    def capture(reader, key, name, *args, **kwargs):
        arrays = read_arrays(reader, key, name, *args, **kwargs)
        if (reader is md.cip and name == md.layer_name("roads") and arrays is not None
                and md._good(key, "roads", arrays)):
            n, rail = mapdata.road_inputs(arrays)
            if n:
                stamp = f"cip {reader.build} {key}"
                raw = {k: v for k, v in arrays.items() if k not in ("en.local", "provenance")}
                h = dict(stamp=stamp, count=n, rail=rail, provenance=json.loads(str(arrays["provenance"])))
                sources[stamp] = h, mapdata._nbytes(raw), set(raw)
        return arrays

    prepare = roadlayercache._prepare
    polygon = roadwidth.polygon_walls
    folder = run / "cip-facts"
    folder.mkdir(parents=True, exist_ok=True)

    kinds = {"ranges", "specs"} if signs else {"ranges"}

    def save(cell, kind, key, data):
        if ranges is not None and (str(cell) not in ranges or kind not in kinds):
            return
        if key and 0 < len(data) <= cipfacts.MAX_FACT:
            # Keep conflicting duplicate identities visible to the exporter.
            name = str(cell).replace("/", "_")
            path = folder / f"{name}.{kind}.{key}.{hashlib.sha256(data).hexdigest()}.bin"
            path.write_bytes(data)

    def store(feats, kind, extra, data):
        if signs and kind == "specs" and extra != roads._specs_facts_extra(feats, None, False):
            return original(feats, kind, extra, data)
        key = cipfacts.identity(feats, roads._facts_key(feats, kind, extra))
        if key:
            save(feats._bnge_cell[0], kind, key, json.dumps(data).encode("utf-8"))
        return original(feats, kind, extra, data)

    def walls(feats, frame):
        result = polygon(feats, frame)
        stamp = getattr(feats, "_bnge_stamp", None)
        if stamp and stamp.startswith("cip ") and "_bnge_fallback" not in feats.__dict__:
            cell = mapcells.parse(feats._bnge_cell[0])
            save(cell, "walls", cipfacts.walls_key(md, cell, stamp), np.asarray(result, "<f4").tobytes())
        return result

    def layer(d, want, f, ctx):
        result = prepare(d, want, f, ctx)
        stamp = json.loads(want)[2]
        if result and stamp.startswith("cip ") and all(s.startswith("cip ") for _, s in ctx):
            cell = mapcells.parse(stamp.split()[-1])
            if cipfacts.allowed(cell):
                if stamp in sources:
                    h, size, names = sources[stamp]
                    size += sum(getattr(v, "nbytes", 0) for c, v in f.attrs.items() if f"attr.{c}" not in names)
                    save(cell, "source", cipfacts.source_key(stamp),
                         json.dumps(dict(h, bytes=size), sort_keys=True, separators=(",", ":")).encode())
                _, _, table, raw, meta = result
                head = json.dumps(dict(arrays=table, size=len(raw), meta=meta)).encode("utf-8")
                save(cell, "layer", cipfacts.layer_key(want), cipfacts.SIZE.pack(len(head)) + head + raw)
        return result

    with ExitStack() as stack:
        stack.enter_context(patch.object(roads, "_facts_store", store))
        if inputs:
            stack.enter_context(patch.object(cip, "layer_arrays", capture))
            stack.enter_context(patch.object(roadwidth, "polygon_walls", walls))
            stack.enter_context(patch.object(roadlayercache, "_prepare", layer))
        yield save


def profile(args):
    """Early release/setting check only. Each reader still checks its own source keys."""
    import plancache
    import revisit
    return dict(build=args.build, map_release=args.map_release, elevation_release=args.release,
                plans=revisit.format_marker("plans", plancache.plans_format()), code=revisit.code_key())


def prepare(args):
    configure(args)
    if getattr(args, "check_manifest", None) is not None:
        with args.check_manifest.open(encoding="utf-8") as f:
            expected = json.load(f).get("profile")
        if not isinstance(expected, dict):
            raise ValueError("manifest lacks a preparation profile")
        current = profile(args)
        mismatch = [k for k in current if expected.get(k) != current[k]]
        if mismatch:
            raise ValueError(f"regional profile mismatch: {', '.join(mismatch)}")
        return dict(profile=current, matches=True)
    if args.bbox is None:
        raise ValueError("--bbox is required for preparation")
    import blockworker
    import build_cip_plans
    import pagesdata
    import plancache
    if len(args.bbox) != 4:
        raise ValueError("expected S,W,N,E")
    cells = build_cip_plans.road_cells(args.bbox, getattr(args, "road_cell", ()))
    flow = getattr(args, "lane_flow_only", False)
    signs = getattr(args, "sign_inputs_only", False)
    pins = getattr(args, "lane_repair", ())
    if pins and not flow:
        raise ValueError("--lane-repair requires --lane-flow-only")
    if flow and (args.road_inputs or args.elevation_zoom or signs or getattr(args, "ranges_only", False)
                 or getattr(args, "shield_bbox", None) is not None):
        raise ValueError("use --lane-flow-only in a separate pass")
    ranges = None
    if signs or getattr(args, "ranges_only", False):
        if args.road_inputs or args.elevation_zoom or getattr(args, "shield_bbox", None) is not None:
            raise ValueError("prepare ranges or sign inputs in a separate pass after full preparation")
        if signs:
            cells = sign_cells(cells)
        ranges = {str(cell) for cell in cells}
    cache = str(args.cache.resolve())
    plancache.start_run(cache)
    run = Path(cache) / "plans" / os.environ[plancache.RUN_ENV]
    pagesdata.ensure_session(cache)
    blockworker.init(cache, True, True, True, True, True, None, logging.WARNING,
                     blockworker.AIRPORTS_POINTER, True, 0, None, False)
    state = blockworker._s
    if state.dem.cdn_release != args.release:
        raise ValueError("worker and requested elevation releases differ")
    with record_facts(run, state.md, args.road_inputs, ranges=ranges, signs=signs) as save:
        if flow:
            result = prepare_flow(state.md, run, cells, save, pins)
        elif ranges is None:
            result = generate(args, state, run, cells)
        else:
            result = prepare_ranges(state.md, run, cells, signs=signs)
        if getattr(args, "shield_bbox", None) is not None:
            result["shields"] = prepare_shields(state.md, args.shield_bbox, save)
            result["facts"] = len(list((run / "cip-facts").glob("*.bin")))
    result["profile"] = profile(args)
    (run / "cip-profile.json").write_text(json.dumps(result["profile"], sort_keys=True), encoding="utf-8")
    return result


def prepare_flow(md, run, cells, save, pins):
    """Capture both lane solves with the original map data and no client state."""
    import cipflow
    import mapcells
    import plancache
    import revisit
    import roadlayercache
    import roads

    Path(plancache.frames_dir(str(run))).mkdir(parents=True, exist_ok=True)
    repairs = {}
    for pin in pins:
        name, _, text = pin.partition("=")
        key = mapcells.parse(name)
        if key.z != mapcells.ZOOM or key in repairs or not re.fullmatch("[a-fA-F0-9]{64}", text):
            raise ValueError("expected one SHA-256 pin per road cell")
        repairs[key] = bytes.fromhex(text)
    if not cipflow.sources(md, repairs, repairs):
        raise ValueError("lane repair does not match pinned source")
    missing, errors = [], {}
    # Read the original joins so every remote lane-section dependency is
    # visible, including slip roads whose mouths lie outside the halo.
    with patch.object(roadlayercache, "ON", False):
        for cell in cells:
            try:
                required = cipflow.halo(cell)
                with revisit.scope(local=True) as reads:
                    layers = {c: md.cell(c, layers=("roads",), kind="demand").layers.get("roads")
                              for c in sorted(required)}
                    if not all(cipflow.clean(md, c, f, repairs) for c, f in layers.items()):
                        missing.append(str(cell))
                        continue
                    context = [pair for f in layers.values() for pair in f._bnge_ctx]
                    if not all(ok for _, ok in context):
                        missing.append(str(cell))
                        continue
                    extra = {mapcells.parse(k) for k, _ in context} - required
                    key = cipflow.identity(md, cell)
                    if cell in repairs or not key or not cipflow.sources(md, required | extra, repairs):
                        missing.append(str(cell))
                        continue
                    f = layers[cell]
                    counts = [roads._lane_flow_home(f, i) for i in range(2)]
                if (not reads.complete or key != cipflow.identity(md, cell)
                        or not cipflow.sources(md, required | extra, repairs)
                        or not all(cipflow.clean(md, c, f, repairs) for c, f in layers.items())):
                    missing.append(str(cell))
                    continue
                used = {k: v for k, v in repairs.items() if k in required or k in extra}
                save(cell, "flow", key, cipflow.encode(f, counts, extra, used))
            except Exception as exc:
                missing.append(str(cell))
                errors[str(cell)] = type(exc).__name__
    return dict(run=str(run), requested=len(cells), missing=missing, errors=errors,
                facts=len(list((run / "cip-facts").glob("*.flow.*.bin"))))


def sign_cells(cells, limit=4096):
    """The same one-ring road neighbourhood used by travelboards.Source._cell."""
    result = dict.fromkeys(cells)
    for cell in list(result):
        result.update(dict.fromkeys(cell.neighbours()))
        if len(result) > limit:
            raise ValueError("too many sign input cells including neighbours")
    return list(result)


def prepare_ranges(md, run, cells, *, signs=False):
    """Retry the preview's grade separations in a fresh worker with warm inputs.
    Only the ordinary producer's clean, persistent results count. A completed
    call can still have used a temporary LiDAR rule or a partial neighbour.
    """
    import plancache
    import roads
    # The multi-run exporter validates the frame directory of every run.
    # This run deliberately contributes zero plans and only road facts.
    Path(plancache.frames_dir(str(run))).mkdir(parents=True, exist_ok=True)
    if signs and getattr(md, "cip", None) is not None:
        md.cip.manifest()  # open the pinned archive before testing the first layer's source stamp
    errors = {}
    for cell in cells:
        try:
            layer = md.cell(cell, layers=("roads",), kind="demand").layers.get("roads")
            if layer is not None:
                if signs:
                    roads.road_specs(layer)
                for i in range(len(layer)):
                    roads.level_ranges(layer, i)
        except Exception as exc:
            errors[str(cell)] = type(exc).__name__
    files = list((run / "cip-facts").glob("*.bin"))

    def missing(kind):
        done = {p.name.split(".", 1)[0] for p in files if f".{kind}." in p.name}
        return [str(c) for c in cells if str(c).replace("/", "_") not in done]

    result = dict(run=str(run), requested=len(cells), missing=missing("ranges"), errors=errors, facts=len(files))
    if signs:
        result["missing_specs"] = missing("specs")
    return result


def prepare_shields(md, bbox, save):
    """Prepare source cells only. The exporter must include competitors
    outside the driving area, so the caller specifies their own margin."""
    import mapcells
    import streamedroutes
    if len(bbox) != 4:
        raise ValueError("expected S,W,N,E for --shield-bbox")
    cells = mapcells.cells_for_bbox(*bbox, max_cells=4096)
    source = streamedroutes.Source(md)
    snapshot = source.relations.prepare(download=False)
    if snapshot.degraded or snapshot.index is None or not snapshot.index.ready:
        raise ValueError("a locally pinned, verified route membership index is required")
    done = set()

    def record(key, kind, identity, data):
        save(key, kind, identity, data)
        done.add(key)

    for key in cells:
        source._prepared(key, snapshot.index, export=record)
    return dict(digest=snapshot.digest, requested=len(cells), prepared=len(done),
                missing=[str(k) for k in cells if k not in done])


def generate(args, state, run, cells):
    import build_cip_plans
    import mapcells
    import numpy as np
    import plancache
    import roads
    grader, _ = state.anchor(1, *cells[0].center())
    failed = {}
    for key in cells:
        w, s, e, n = key.bounds()
        # As in bake_area, let the actual planner decide the halo to read.
        lat, lon = np.meshgrid(np.linspace(s, n, 3), np.linspace(w, e, 3))
        try:
            grader.prepare(lat.ravel(), lon.ravel())
            layer = state.md.cell(key, layers=("roads",), kind="demand").layers.get("roads")
            if layer is not None and len(layer):
                for i in range(len(layer)):
                    roads.level_ranges(layer, i)
                for left in (False, True):
                    roads.road_specs(layer, None, state.widths, left)
                    roads.road_specs(layer, None, None, left)
        except Exception as exc:
            failed[str(key)] = type(exc).__name__
    # Ask for entire grids through the normal decoder. Only the mirror's
    # successful complete results can be exported, including at the edges.
    for zoom in sorted(set(args.elevation_zoom)):
        for xyz in mapcells.cells_for_bbox(*args.bbox, z=zoom, max_cells=4096):
            try:
                state.dem._load_marked(tuple(xyz))
            except Exception as exc:
                failed[f"dem/{xyz}"] = type(exc).__name__
    complete = sorted(p.stem for p in Path(plancache.frames_dir(str(run))).glob("*/*.npz")
                      if build_cip_plans.candidate(p) is not None)
    requested = {"%d_%d_%d" % tuple(k) for k in cells}
    with state.dem._lock:
        gaps = sorted(state.dem._missing_elevation)
    return dict(run=str(run), ground_filter=int(state.dem.ground_filter),
                facts=len(list((run / "cip-facts").glob("*.bin"))),
                requested=len(cells), complete=complete, missing=sorted(requested - set(complete)),
                errors=failed, missing_elevation=["%d/%d/%d" % k for k in gaps], capped=len(gaps) == 4096)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--map-release", required=True)
    parser.add_argument("--build", required=True)
    parser.add_argument("--release", required=True, help="pinned Mapterhorn release")
    parser.add_argument("--bbox", type=lambda s: tuple(map(float, s.split(","))), help="S,W,N,E")
    parser.add_argument("--road-cell", action="append", default=[], metavar="Z/X/Y",
                        help="also request a specific road plan outside the elevation box (repeatable)")
    parser.add_argument("--check-manifest", type=Path,
                        help="check the intended build and settings against this local manifest without preparing")
    parser.add_argument("--shield-bbox", type=lambda s: tuple(map(float, s.split(","))),
                        help="also prepare US route shield candidates over S,W,N,E with a pinned local index")
    parser.add_argument("--lane-repair", action="append", default=[], metavar="Z/X/Y=SHA256",
                        help="allow this exact corrected road input in the lane count halo (repeatable)")
    retry = parser.add_mutually_exclusive_group()
    retry.add_argument("--lane-flow-only", action="store_true",
                       help="prepare provisional road lane counts from complete pinned CIP sources")
    retry.add_argument("--sign-inputs-only", action="store_true",
                       help="prepare ordinary road specs and level ranges over the box and one ring of sign neighbours")
    retry.add_argument("--ranges-only", action="store_true",
                       help="retry road level ranges over the box in a fresh run after full preparation")
    parser.add_argument("--road-inputs", action="store_true",
                        help="also capture newly built joined roads and building walls (use a fresh seed)")
    parser.add_argument("--elevation-zoom", type=int, choices=range(6, 17), action="append", default=[],
                        help="also prepare all elevation grids at this zoom in the box (repeatable)")
    print(json.dumps(prepare(parser.parse_args()), indent=2))
