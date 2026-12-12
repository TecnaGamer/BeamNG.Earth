#!/usr/bin/env python3
"""How long a teleport takes until the world around the car is there: teleport (the mod's own, kept out of the
recent places), then poll the mod's status every POLL_S and print when each part was first complete.

  python3 tools/teleport_time.py 39.2834,-76.5934 [--timeout 300] [--json out.json]

Milestones (seconds after the teleport call): anchor (the new frame committed: the car is placed), far (the far
field done), roads (every road tile's roads and meshes made, nothing queued), roads9 / roads18 / roads36 (that many
road tiles made), trees (no tree tile pending),
backlog (the server has nothing queued; fresh only with earthd --status-interval 1), all (everything at once).
The game's MCP server must be on and the companion server running. The car is left where it lands.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mcp  # noqa: E402

POLL_S = 0.5
LUA = r'''
local s = loadstring('return ' .. beamngEarth_core.status())() or {}
local rs = require('beamngEarth/roads').status() or {}
local f, t = s.far or {}, s.trees or {}
return jsonEncode({ anchor = s.anchorId, farDone = f.done, farQueued = f.queued, live = f.live,
  roadTiles = rs.tiles, roadQ = rs.queued, walkQ = rs.walksQueued, buildings = rs.buildings, roads = rs.roads,
  treePending = t.pending, backlog = s.serverBacklog, status = s.status })
'''
# (--trace-tail only: the same poll with the governor snapshot and the far group counts; the untraced poll, and so the
# --json output, keeps dev's fields)
LUA_TRACE = LUA.replace("status = s.status })", "status = s.status, gov = s.governor, farGroups = f.groups, farCapWaits = f.capWaits })")

TRACE_LUA = r'''
require('beamngEarth/roads').setTraceTail(true); require('beamngEarth/farfield').setTraceTail(true)
return 'on'
'''
TRACE_OFF_LUA = TRACE_LUA.replace("setTraceTail(true)", "setTraceTail(false)").replace("'on'", "'off'")


def gov_line(s):
    """One log line of a poll's frame-budget state (tq527): refusals per kind ('cdaeTex256:reserve'...), reserve / mid
    give-way counts, engine debt, tokens, the loading / due flags, the road mesh kinds' cost estimates, far groups."""
    g = s.get("gov") or {}
    est = g.get("est") or {}
    no = ",".join(f"{k}={v}" for k, v in sorted((g.get("no") or {}).items()))
    roads = ",".join(f"{k}={est[k]:.1f}" for k in sorted(est) if k.startswith("road") and isinstance(est[k], (int, float)))
    return (f"gov no[{no}] reserveYields={g.get('reserveYields')} midYields={g.get('midYields')} "
            f"debt={g.get('engineDebt')} tokens={g.get('tokens')} loading={g.get('loading')} due={g.get('due')} "
            f"cover={g.get('cover')} est[{roads}] farGroups={s.get('farGroups')} capWaits={s.get('farCapWaits')}")


def poll(trace=False):
    return json.loads(mcp.call("run_lua", {"code": LUA_TRACE if trace else LUA}))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("latlon")
    ap.add_argument("--timeout", "--t", type=float, default=300)  # (--t: --trace-tail would make that abbreviation ambiguous)
    ap.add_argument("--json")
    ap.add_argument("--trace-tail", action="store_true",
                    help="turn the mod's tail trace lines on (roads walks, far groups, refusals) and log gov_line per poll")
    a = ap.parse_args()
    lat, lon = (float(x) for x in a.latlon.split(","))
    try:
        if a.trace_tail:  # (inside the try: an enable the game applied but whose reply was lost still gets its disable)
            mcp.call("run_lua", {"code": TRACE_LUA})
        before = poll(a.trace_tail)
        t0 = time.time()
        mcp.call("run_lua", {"code": f"return tostring(beamngEarth_core.teleport({lat}, {lon}, nil, {{record = false}}))"})
        marks, last = {}, None
        while time.time() - t0 < a.timeout:
            time.sleep(POLL_S)
            try:
                s = poll(a.trace_tail)
            except Exception as e:  # noqa: BLE001 - the game hitches while loading: try again
                print(f"poll: {e}", file=sys.stderr)
                continue
            t = round(time.time() - t0, 1)
            if a.trace_tail:
                print(f"{t:7.1f} s  {gov_line(s)}")
            moved = s.get("anchor") is not None and s.get("anchor") != before.get("anchor")
            done = {
                "anchor": moved,
                "far": moved and bool(s["farDone"]) and not s["farQueued"],
                "roads": moved and (s["roadTiles"] or 0) > 0 and not s["roadQ"] and not s["walkQ"],
                "trees": moved and not s["treePending"],
                "backlog": moved and s["backlog"] == 0,
            }
            done["all"] = all(done.values())
            for n in (9, 18, 36):           # (road tiles made: the first ones' "roads" mark is when the mod's queue first ran dry)
                done[f"roads{n}"] = moved and (s["roadTiles"] or 0) >= n
            for k, v in done.items():
                if v and k not in marks:
                    marks[k] = t
                    print(f"{t:7.1f} s  {k}  ({s['status']}; road tiles {s['roadTiles']}, buildings {s['buildings']})")
            last = s
            if done["all"]:
                # everything once is not settled: the server sends the outer tiles later; wait for 5 s quiet
                quiet_until = time.time() + 5
                while time.time() < quiet_until:
                    time.sleep(POLL_S)
                    s2 = poll(a.trace_tail)
                    if a.trace_tail:  # (late work refills the queues while settling: keep tracing it)
                        print(f"{time.time() - t0:7.1f} s  {gov_line(s2)}")
                    if s2["roadQ"] or s2["walkQ"] or s2["farQueued"] or s2["treePending"] or s2["backlog"]:
                        quiet_until = time.time() + 5
                        marks.pop("settled", None)
                marks["settled"] = round(time.time() - t0 - 5, 1)
                last = s2
                print(f"{marks['settled']:7.1f} s  settled (road tiles {s2['roadTiles']}, buildings {s2['buildings']})")
                break
    finally:
        if a.trace_tail:  # (the flags are module state: a later untraced run must not keep tracing)
            try:
                mcp.call("run_lua", {"code": TRACE_OFF_LUA})
            except (Exception, SystemExit) as e:  # noqa: BLE001 - the finished measurement must still be reported
                print(f"WARNING: trace flags may still be on (disable failed: {e}); run setTraceTail(false) by hand", file=sys.stderr)
    out = {"lat": lat, "lon": lon, "marks": marks, "last": last}
    if a.json:
        with open(a.json, "w") as f:
            json.dump(out, f, indent=1)
    print(json.dumps(marks))


if __name__ == "__main__":
    main()
