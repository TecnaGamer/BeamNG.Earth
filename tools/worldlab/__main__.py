"""worldlab: see, measure and check what the mod loads for a place, without BeamNG.

  python tools/worldlab capture 39.2834 -76.5934 --out build/lab/a      run the real world server, record what it sends
  python tools/worldlab report  build/lab/a                             how it loaded: times, weights, jobs, downloads
  python tools/worldlab check   build/lab/a                             what looks wrong, and where
  python tools/worldlab render  build/lab/a --camera orbit:400,200,35   a picture of it (--mode kind, load, level ...)
  python tools/worldlab pick    build/lab/a 640 400 --camera ...        what is at that pixel of the picture
  python tools/worldlab drive   build/lab/a                             a car and a truck down every road the AI uses
  python tools/worldlab rails   build/lab/a                             a wheelset round every railway switch and crossing
  python tools/worldlab compare build/lab/a build/lab/b                 what a change of the code changed, and which floor, road or headroom
  python tools/worldlab view    build/lab/a                             walk round it in a browser
  python tools/worldlab pack    38.85 -98.2 --out build/lab/kansas.zip  a place's map data in one file, for
  python tools/worldlab capture --pack build/lab/kansas.zip --out ...   ... captures without a network
  python tools/worldlab pr --pack build/lab/kansas.zip --out build/lab/pr      this branch against dev: exit status 0 pass, 1 new fault, 2 not judged

Only `capture`, `pack` and `pr` start a server; the others read the recording. Every command but view has --json. docs/WORLDLAB.md.
"""
import argparse
import contextlib
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import capture as capturemod  # noqa: E402

CAMERA_HELP = """cameras (metres; heights above the ground there; headings from north, clockwise):
  drive[:HEADING]                           the driver's seat
  chase[:HEADING]                           behind and above the car
  orbit:DIST,AZIMUTH,ELEVATION[@LAT,LON]    looking at the car (or a place) from there
  top:HALF[@LAT,LON]                        straight down on a square of 2 x HALF; holes are magenta
  eye:LAT,LON,HEIGHT,HEADING,PITCH          anywhere

modes:
  look      ground photos and flat material colours      load      when each object came (its colour: the time)
  kind      road, building, terrain, tree ...            level     the far tiles' levels of detail
  object    every object its own colour                  height    elevation
  material  the shapes' material names                   normal    which way faces look
"""


def _words(s):
    return [w.strip() for w in s.split(",") if w.strip()]


def _size(s):
    try:
        w, h = (int(v) for v in s.lower().split("x"))
        if not (16 <= w <= 8192 and 16 <= h <= 8192):
            raise ValueError
        return w, h
    except ValueError:
        raise argparse.ArgumentTypeError(f"WIDTHxHEIGHT from 16 to 8192, not {s!r}") from None


def _scene(a):
    import scene
    return scene.Scene(scene.Capture(a.capture), a.at_time)


def _view(a, sc, camera):
    import raster
    import scene
    if sc.origin is None:
        raise SystemExit(f"no world yet at {sc.t:.1f} s of the capture: no anchor was committed")
    eye, target, half = scene.camera_at(sc, camera)
    view = raster.View(eye, target, size=a.size, fov=a.fov, ortho=half)
    return raster.draw_scene(sc, view, only=_words(a.only), hide=_words(a.hide), rows_m=a.trees_m,
                             show=[k for k, opt in raster.NOT_IN_SIGHT.items() if getattr(a, opt[2:])])


def do_capture(a):
    if a.drive_at is not None and not a.drive_s:
        raise SystemExit("--drive-at needs --drive SECONDS")
    if not math.isfinite(a.settle_after_drive) or a.settle_after_drive < 0:
        raise SystemExit("--settle-after-drive needs a finite, nonnegative number of seconds")
    if a.pack:
        if a.repeat_profile:
            raise SystemExit("--repeat-profile needs a persistent cache. A --pack capture uses a temporary cache.")
        import pack
        m = pack.capture(a)
    elif a.lat is None or a.lon is None:
        raise SystemExit("LAT LON, or --pack FILE")
    else:
        m = capturemod.capture(a)
    missing = []
    if a.pack:
        import checks
        import scene
        missing = checks.run(scene.Capture(a.out), only=["pack"])
        m["missing"] = missing
    if a.json:
        print(json.dumps({"capture": a.out, **m}, indent=1))
    else:
        print(f"{a.out}: {m.get('messages', 0)} messages in {m.get('seconds', 0)} s, "
              + ("settled" if m["settled"] else f"NOT settled ({m['error']})" if m.get("error") else "NOT settled (stopped early)"))
        if missing:
            print(checks.text(missing))
        print(f"next: python tools/worldlab check {a.out}")
    return 1 if m.get("error") or missing else 0


def do_pack(a):
    import pack
    m = pack.make(a, say=lambda s: print(s, file=sys.stderr, flush=True))
    if a.json:
        print(json.dumps(m, indent=1))
    else:
        print(f"{m['pack']}: {m['files']} files, {m['bytes'] / 1e6:.1f} MB, proved with two captures without a network\nSHA-256 {m['sha256']}")
        for s in m["before_you_publish"]:
            print(f"before you publish it: {s}")


def do_render(a):
    import raster
    sc = _scene(a)
    os.makedirs(a.out or os.path.join(a.capture, "renders"), exist_ok=True)
    made = []
    for camera in a.camera or ["orbit"]:
        view = _view(a, sc, camera)
        empty = int((view.owner < 0).sum())
        if empty == view.owner.size:
            reason = f"camera {camera} at {sc.t:.1f} s sees no geometry. Check the position, time and selected layers."
            if a.require_visible:
                raise SystemExit(reason)
            print(f"warning: {reason}", file=sys.stderr)
        for mode in _words(a.mode):
            if mode not in raster.MODES:
                raise SystemExit(f"--mode {mode!r}: one of {', '.join(raster.MODES)}")
            img, legend = raster.picture(view, sc, mode, a.wire)
            name = "".join(c if c.isalnum() or c in "-." else "_" for c in camera) + f"_{mode}"
            if a.at_time is not None:
                name += f"_t{a.at_time:g}"
            path = os.path.join(a.out or os.path.join(a.capture, "renders"), name + ".png")
            raster.save(path, img, legend, f"{camera}  {mode}  at {sc.t:.1f} s")
            made.append({"path": path, "camera": camera, "mode": mode, "at_s": round(sc.t, 2),
                         "triangles": sum(len(i.tris) for i in view.items), "empty_pixels": empty})
    if a.json:
        print(json.dumps(made, indent=1))
    else:
        for m in made:
            print(f"{m['path']}  ({m['triangles']} triangles)")


def do_pick(a):
    import raster
    sc = _scene(a)
    got = raster.pick(_view(a, sc, a.camera), sc, a.x, a.y)
    if a.json:
        print(json.dumps(got, indent=1))
    elif got is None:
        print("nothing: the sky, or a hole")
    else:
        for k, v in got.items():
            print(f"{k:<14}{v}")


def do_check(a):
    import checks
    import scene
    only = _words(a.only)
    for n in only:
        if n not in checks.names():
            raise SystemExit(f"--only {n!r}: one of {', '.join(checks.names())}")
    found = checks.run(scene.Capture(a.capture), a.at_time, only)
    print(json.dumps(found, indent=1) if a.json else checks.text(found))
    return 1 if any(f["severity"] == "error" for f in found) else 0


def _near(s):
    try:
        lat, lon, *r = (float(v) for v in s.split(","))
        if len(r) > 1 or not (-90 <= lat <= 90 and -180 <= lon <= 180) or r and not r[0] > 0:
            raise ValueError
        return lat, lon, r[0] if r else 150.0
    except ValueError:
        raise argparse.ArgumentTypeError(f"LAT,LON or LAT,LON,METRES, not {s!r}") from None


def do_drive(a):
    import drive
    import scene
    names = list(drive.VEHICLES) if a.vehicle == "both" else [a.vehicle]
    r = drive.run(scene.Capture(a.capture), a.at_time, names, a.near)
    print(json.dumps(r, indent=1) if a.json else drive.text(r))
    return 1 if any(f["severity"] == "error" for f in r["findings"]) or not drive.judged(r["vehicles"]) else 0


def do_rails(a):
    import railcheck
    import scene
    sc = scene.Scene(scene.Capture(a.capture), a.at_time)
    if sc.origin is None:
        raise SystemExit(f"no world yet at {sc.t:.1f} s of the capture: no anchor was committed")
    lines = None
    if a.lines:
        lines = railcheck.routes(scene.Scene(scene.Capture(a.lines)), sc.origin)
    r = railcheck.check(sc, lines, a.near)
    print(json.dumps(r, indent=1) if a.json else railcheck.text(r))
    return 1 if r["faults"] or not r["track_m"] else 0


def do_report(a):
    import report
    import scene
    r = report.build(scene.Capture(a.capture))
    print(json.dumps(r, indent=1) if a.json else report.text(r))


def do_compare(a):
    import report
    import scene
    import surfaces
    if not a.drive and a.vehicle:
        raise SystemExit("--vehicle is for --drive")
    caps = scene.Capture(a.a), scene.Capture(a.b)
    scenes = [scene.Scene(c) for c in caps]
    d = {**report.compare(*caps, scenes), "surfaces": surfaces.compare(*scenes, a.near)}
    del scenes
    if a.drive:
        import drive
        import faults
        d["drive"] = faults.compare(*caps, list(drive.VEHICLES) if a.vehicle in (None, "both") else [a.vehicle], a.near)
    print(json.dumps(d, indent=1) if a.json else "\n".join([report.compare_text(d), "", surfaces.text(d["surfaces"])] + (["", faults.text(d["drive"])] if a.drive else [])))
    return 1 if a.drive and faults.failed(d["drive"]) else 0


def _told(s, stream):
    """Print for do_pr: whatever comes of it (a reader that has gone, a full disk), the verdict is the exit status."""
    if stream is None:                  # (closed before Python began: print would take stdout)
        return
    with contextlib.suppress(AttributeError, ValueError, OSError):
        stream.reconfigure(errors="backslashreplace")
    try:
        print(s, file=stream, flush=True)
    except (OSError, ValueError):
        with contextlib.suppress(OSError, ValueError):          # (nor does the last flush at the end fail)
            nul = os.open(os.devnull, os.O_WRONLY)
            os.dup2(nul, stream.fileno())
            os.close(nul)


def do_pr(a):
    def say(s):
        _told(s, sys.stderr)
    import signal

    def stop(*_):
        raise KeyboardInterrupt
    before = {}
    for n in filter(None, (getattr(signal, k, None) for k in ("SIGTERM", "SIGHUP"))):       # (a cancelled job and a closed terminal
        if signal.getsignal(n) != signal.SIG_IGN:                                           # clean up as Ctrl+C does; nohup stays)
            with contextlib.suppress(ValueError):               # (not the main thread)
                before[n] = signal.signal(n, stop)
    try:
        import pr
        code, r = pr.run(a, say)
        out = json.dumps(r, indent=1) if a.json else pr.text(r, a.out)
    except KeyboardInterrupt:
        say("stopped")
        return 130
    except SystemExit as e:             # (never 1, which says that the change is at fault)
        say(e)
        return 2
    except Exception:
        import traceback
        say(traceback.format_exc())
        return 2
    finally:
        for n, h in before.items():
            signal.signal(n, h)
    _told(out, sys.stdout)
    return code


def do_view(a):
    import replay
    srv = replay.serve(_scene(a), a.port)
    print(f"http://127.0.0.1:{srv.server_address[1]}/   (Ctrl+C ends it)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


def parser():
    ap = argparse.ArgumentParser(prog="worldlab", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def add(name, fn, text, **kw):
        p = sub.add_parser(name, help=text, description=text, **kw)
        p.set_defaults(fn=fn)
        return p

    def moment(p):
        p.add_argument("--at-time", type=float, metavar="S", help="the world as it was this many s after the teleport (default: the end)")

    def looks(p):
        moment(p)
        p.add_argument("--size", type=_size, default=(1280, 720), metavar="WxH")
        p.add_argument("--fov", type=float, default=60.0, help="vertical, degrees")
        p.add_argument("--only", default="", metavar="A,B", help="draw only these kinds (kind mode's legend) or parts of object ids")
        p.add_argument("--hide", default="", metavar="A,B", help="leave these out")
        p.add_argument("--trees-m", type=float, default=1200.0, help="how far trees and street furniture are drawn")
        p.add_argument("--collision", action="store_true", help="draw the collision shapes too")
        p.add_argument("--wet", action="store_true", help="draw the puddles, which the game shows only on wet roads")

    p = add("capture", do_capture, "Run the world server for one place, play the mod's side, record everything it sends.")
    p.add_argument("lat", type=float, nargs="?")
    p.add_argument("lon", type=float, nargs="?")
    p.add_argument("--pack", metavar="FILE", help="the place of a pack (worldlab pack), from its files alone and with no network; "
                   "exit status 1 when anything was missing")
    p.add_argument("--out", required=True, help="the capture's folder (new, or empty)")
    p.add_argument("--force", action="store_true", help="replace the capture that is there")
    p.add_argument("--cache", default=capturemod.DEFAULT_CACHE, help="the server's cache (default %(default)s; never the player's)")
    p.add_argument("--repeat-profile", action="store_true",
                   help="reuse the same temporary profile path for this cache on each visit, with fresh files each time")
    p.add_argument("--rebuild", action="store_true", help="build road tiles again instead of taking the cache's (BNE_REVISIT=off)")
    p.add_argument("--offline", action="store_true", help="no downloads: only what the cache has")
    p.add_argument("--setting", action="append", default=[], metavar="NAME=VALUE",
                   help="one of the mod's settings, by its name in settings.lua (repeatable; the others: a new player's)")
    p.add_argument("--revamped-roads", action="store_true", help="the Revamped roads switch on (--setting expRoadRevamp=true)")
    p.add_argument("--small", action="store_true", help="--quick, with the server's Max RAM at 4 GB at most, as for a small machine "
                   "(fewer workers, smaller caches, coarser far tiles)")
    p.add_argument("--steady", action="store_true", help="nothing that goes by the day or the weather (season of 15 October, "
                   "no winter, no wet roads): for captures of different days that are to be compared")
    p.add_argument("--quick", action="store_true", help=f"a smaller world: a view distance of {capturemod.QUICK_VIEW_KM} km, not the horizon's (sooner settled)")
    p.add_argument("--timeout", type=float, default=900.0, help="give up settling after this many s (default %(default)s)")
    p.add_argument("--stop-after", type=float, metavar="S", help="end (or start driving) this many s after the teleport, settled or not")
    p.add_argument("--drive", dest="drive_s", type=float, default=0.0, metavar="S", help="then drive straight for S seconds")
    p.add_argument("--settle-after-drive", type=float, default=capturemod.SETTLE_AFTER_DRIVE, metavar="S",
                   help="wait up to S seconds for the world to settle after driving, within --timeout (default %(default)s)")
    p.add_argument("--drive-at", type=float, metavar="S", help="start driving at this time, not when the world has settled")
    p.add_argument("--heading", type=float, default=0.0, help="degrees from north, clockwise")
    p.add_argument("--speed", type=float, default=20.0, help="m/s (default %(default)s)")
    p.add_argument("--env", action="append", default=[], metavar="NAME=VALUE", help="a server setting to try (repeatable)")
    p.add_argument("--server-dir", default=capturemod.SERVER, help="another checkout's server/, to compare with")
    p.add_argument("--extra", action="append", default=[], metavar="ARG", help="one more earthd argument (--extra=--name=value)")

    p = add("pack", do_pack, "Keep the downloads one place is built from in one file, for captures without a network (capture --pack). It runs "
            "the server four times or more.")
    p.add_argument("lat", type=float)
    p.add_argument("lon", type=float)
    p.add_argument("--radius", type=float, default=float(capturemod.QUICK_VIEW_KM), metavar="KM", help="the view distance (default %(default)s)")
    p.add_argument("--out", required=True, metavar="FILE", help="the pack (a new zip file)")
    p.add_argument("--keep", metavar="DIR", help="keep the captures that made and proved it in this folder")
    p.add_argument("--timeout", type=float, default=900.0, help="give up settling after this many s, each capture (default %(default)s)")

    p = add("render", do_render, "Draw a capture.", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=CAMERA_HELP)
    p.add_argument("capture")
    p.add_argument("--camera", action="append", metavar="SPEC", help="repeatable (default: orbit)")
    p.add_argument("--mode", default="look", metavar="A,B", help="how to colour it (default %(default)s)")
    p.add_argument("--require-visible", action="store_true", help="fail if a camera sees no geometry")
    p.add_argument("--wire", action="store_true", help="draw the triangles' edges")
    p.add_argument("--out", help="folder for the pictures (default: CAPTURE/renders)")
    looks(p)

    p = add("pick", do_pick, "Say what one pixel of a render shows: object, material, triangle, place, message.",
            formatter_class=argparse.RawDescriptionHelpFormatter, epilog=CAMERA_HELP)
    p.add_argument("capture")
    p.add_argument("x", type=int)
    p.add_argument("y", type=int)
    p.add_argument("--camera", default="orbit", metavar="SPEC")
    looks(p)

    p = add("check", do_check, "Look for what usually goes wrong; exit status 1 when an error was found.")
    p.add_argument("capture")
    p.add_argument("--only", default="", metavar="A,B", help="just these checks")
    moment(p)

    p = add("drive", do_drive, "Drive a car and a truck down every lane of the AI's roads, on what is solid; exit status 1 when an "
            "error was found or nothing could be judged.")
    p.add_argument("capture")
    p.add_argument("--vehicle", choices=("car", "truck", "both"), default="both")
    p.add_argument("--near", type=_near, metavar="LAT,LON[,M]", help="only the roads this near a place (150 m)")
    moment(p)

    p = add("rails", do_rails, "Push a wheelset round every railway switch and level crossing of a capture made with --setting "
            "expRailCollide=true; exit status 1 when it met a fault or there was nothing to run on.")
    p.add_argument("capture")
    p.add_argument("--lines", metavar="CAPTURE", help="along the routes of this other capture of the place (one of an older server)")
    p.add_argument("--near", type=_near, metavar="LAT,LON[,M]", help="only the routes this near a place (150 m)")
    moment(p)

    p = add("report", do_report, "Load times, weights, the server's jobs and downloads.")
    p.add_argument("capture")

    p = add("compare", do_compare, "What differs between two captures of one place, and where floor, road or headroom was lost, gained or moved.")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--drive", action="store_true", help="also drive both (as `drive` does) and say which road faults are new, worse, "
                   "better or fixed in b; exit status 1 when there is a new or worse error, or nothing could be judged")
    p.add_argument("--vehicle", choices=("car", "truck", "both"), help="with --drive (both)")
    p.add_argument("--near", type=_near, metavar="LAT,LON[,M]", help="surfaces, and the roads of --drive, only this near a place (150 m)")

    p = add("pr", do_pr, "Build a place from the code before and after a change, and say if the roads got worse: exit status 0 pass, 1 a new or worse "
            "error, 2 could not judge. It runs the code of both sides on this computer.")
    p.add_argument("--base", default="dev", metavar="REF", help="what the change is for (default %(default)s, or a remote's); the change is held against the "
                   "commit where it left it")
    p.add_argument("--head", default="HEAD", metavar="REF", help="the change (default %(default)s; . is the checkout as it is, with what is not committed)")
    p.add_argument("--pack", action="append", required=True, metavar="FILE", help="a place's map data (worldlab pack; repeatable)")
    p.add_argument("--out", required=True, metavar="DIR", help="a new folder for report.json, the captures and the pictures, or an earlier run's: "
                   "a capture whose code did not change is used again")
    p.add_argument("--build", action="store_true", help="build the server's Rust kernel of both sides (needed when the change is in it; needs Rust, minutes)")
    p.add_argument("--no-pictures", action="store_true", help="no before and after pictures")
    p.add_argument("--timeout", type=float, default=900.0, help="give up settling after this many s, each capture (default %(default)s)")

    for name, p in sub.choices.items():
        p.add_argument("--json", action="store_true", help="JSON, for scripts and agents")
    p = add("view", do_view, "Serve a capture to the browser viewer (native/viewer/web) on this computer.")
    p.add_argument("capture")
    p.add_argument("--port", type=int, default=0, help="default: any free one")
    moment(p)
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    try:
        return a.fn(a) or 0
    except BrokenPipeError:             # (piped into head)
        sys.stderr.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())
