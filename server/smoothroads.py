"""Smooth roads: bridges in their real places and high enough, and roads without humps, for every road Earth builds. OFF by default
(the settings page's Experimental "Smooth roads", setting smoothRoads).

Each module of HOOKS calls attach() at its end; with the switch on a few of its functions are wrapped there, with it off nothing
is touched. A part that cannot be put in is left out, with a warning (REPORT). General rules only: no place, road or map id is
named in here (places in the comments are where a rule was measured).

1. cells: a map cell keeps only a piece of a long road, while its bridge ranges are fractions of the whole one. The whole road is
   read once, cut into parts that are the same in every cell, and each cell gets its parts with their own ranges.
2. copies: a bridge near a cell border is read twice, 0.1 mm apart, and taken for two bridges in a row: never raised. And a road
   going on in a part of its own past an overpass counted as another road beside the ramp, which kept the ramp down. Of two roads
   that begin at one crossing one was lost, and two bridges that begin at one point on the ground were one bridge's joint: no height
   was asked for them.
3. joint: with BNE_INTERCHANGE an overpass is raised from the raw ground, not from the motorway's own profile under it. One measured by
   a survey was not raised at all, with the motorway under it 3 m higher than in life. And a street under a motorway's bridge was dug
   down to the mean of the ground before and behind, room or not.
4. trenches: a short tunnel with little ground over it was graded as an open road, a trench across the motorway above. (The piece
   where a motorway goes into its own tunnel is none.)
5. walls: a small road beside a ramp kept the whole overpass down; the ramp gets a steeper side there. And a ramp brought down by one
   rose again behind it.
6. alone: a bridge no road leads to (an unfinished one) lay across the motorway.
7. digs: the motorway was dug down under a slip road's bridge, which can rise instead.
8. solver: the solve of a motorway's profile stops on rounding where a long bridge has no ground under it for kilometres, and each
   part then followed the ground at the abutments: a hump at the bridge's end. The same problem in other units solves.
   One ramp too short for its bridge left the whole region unsolved, the motorway with it: only that ramp goes by the ordinary rules,
   or stays with the rest as high as it gets if a metre or two is all it lacks. Where no one ramp is to blame, the bridges in each
   other's way are built lower, all alike and those beside them too, down to what a truck passes under; if that is not enough, the
   fewest of the shortest give way. A road over another right past their fork has no room for a bridge's whole height: the two part as
   far as they can, the others keep theirs. Where a motorway's or trunk's road ends among the streets the ground holds it: what makes
   its line flat lifted or dug that end 2.5 m on a slope of 6 %. One that climbs a hill steeper than its class allows is as steep as
   the hill, where the heights are measured finely enough to show it: held to 5 % the A8 at Drackenstein and the I-5 at the Grapevine
   lay in a trench 7 m deep all the way up. Roads that have nothing to do with each other are solved apart, and each question once: a
   big interchange was solved whole a thousand times.
9. banks: a motorway bridge is solved with the roads round its middle. The ends of one longer than that were held by nothing.
   And its middle was the middle one of its points: another place for the drawn deck than for the mapped line, another height.
   A bridge cut where its lanes change was cut in other places by the next cell, and its end is drawn a lane aside of the mapped one.
   One drawn aside whole found no height of its motorway's and lay in the cutting under it. And two roads that meet at a tunnel's mouth
   and both lead back were taken for one road over a peak, the ground at their tip cut off.
   A viaduct that begins right at a tunnel's mouth was held by nothing there, 9 m off its floor: the ground at the mouth holds it, and
   the mouth is as high as it.
   Between two low banks the smooth line lies on the water: a long deck keeps over the ground and the sea under it.
10. a short tunnel under a road on flat ground was made open ground, and every road over it a bridge 8 m high (BUILD turns that
   off). dives: the street goes down to its tunnel instead (both its carriageways or neither), the roads over it stay. Lanes close
   beside it go down with it; those that stay keep their height, a bed of their own and room for it, and so do the rails. Where it
   stays level, the road it crosses holds its lanes. A highway does too, on gentler ramps and no deeper than the roads over it need.
   mouths: a tunnel mapped from edge to edge of the road above starts where there is room for its portal; on flat ground with none, the
   road above running on beside it, the two cross on the ground. gates: such a mouth is no junction with the lanes above it, nor is a
   street that passes under a bridge just past the end of its ramp. floors: in one mapped in pieces the floor rose to the ground at each
   joint. covers: the ground over a curved one had holes at its bends, a road over one jumped to the raw relief there (one cut at its map
   cell's border too, the tunnel past it; one a little too low over it; one along it at the height of the road beside; one over a tunnel
   whose mouth is in another cell), and the ground kept over one lay in the mouth of another beside it.
No bridge lies on the road under it:
11. the bridges of a motorway and of its slip roads were raised over other motorways only: the streets under them count too, on the
   ground and on bridges, and those that climb to a bridge of their own near by count as high as they are there. An interchange is solved
   level by level: a motorway under a bridge, or a bridge that goes on from it, that is solved later counts from the start (a bridge lay
   low and the motorway was dug 7 m down to pass), and so does one soon after a joint on the ground: the road begins to climb before it.
   So does a road the map has in a short tunnel under the bridge; over a longer one the bridge keeps off the ground.
   Where a motorway's road goes on as a street's bridge, its end rises to it. Bridges that meet in the air right over a motorway were
   joined to it, the motorway pulled up and they down: no junction, they keep over it. And a joint from which the next storey's bridge
   goes on over a lower one is as high over that as the bridge needs. Two of these roads that cross on the ground, no way down to the
   tunnel the map has there, were 1.7 m apart: they are solved again, at one height where they cross if no bridge needs them apart.
12. rises: a side road beside a ramp, or a crossing on it, kept the whole bridge down. In life a wall stands there. The room beside a
   ramp is looked at every 4 m, not only where the map has a point. beyond: a ramp cut at its map cell's border came down to its
   crossing in the one cell and not in the other, a step of 3 m (a motorway's slip road, and a ramp's top by its bridge, have theirs).
13. nears, passes: a street under a bridge's first 12 m was taken for a crossing on the ground, though the two do not meet on the map.
   And only what lies on the ground asked for a bridge's height: one over the first metres of another bridge lay on it.
14. keeps: a slip road's bridge was laid down beside its lane, onto the streets it had cleared. The last look at every bridge: one with
   less room than a truck needs rises there as far as its length lets it, and with it the other half of its road and the slip roads
   that run beside it at its height. One the map has in pieces rises as one. A street's bridge that goes on from a motorway's, or
   begins on it, begins at its height, and so do all whose ends meet. Of two bridges the map's upper one may lie under the other: that
   one rises.
15. rails: where the heights are coarse Earth lifts a railway over the road under it by itself, with 3.1 m left under the deck: room for
   a car. Now a truck's. Where they are fine it took the ground at a bridge's ends for the track's, and a viaduct through a town lay on
   the streets, 1.2 m up: it rises too, and no street is dug down under it.
16. roofs: a short tunnel under a ramp that rises by all this was an open road to Earth, the ramp a wall across it. It gets its arch, and
   so does one under a road wider than the hump it lies on: its fill stood 7 m high across the street.
17. abreast: of three lanes side by side at a ramp each took the height its neighbour had had before: a step where they merge. And a
   road beside a ramp rose with it by up to 3 m, then fell back: it keeps its own height once their lanes are clear of each other.
18. leans: a road's ground is eased onto a bigger one's beside it, and the two branches of a fork are one slope: lanes hung by up to 3 m
   from edge to edge beside a ramp or a cutting. Past where their lanes are clear of each other each has its own, a wall between them.
Big cities (the rules are the same, only now they come to an end there):
19. dumps, waits, wide, spread: the middle of Tokyo was never built. An interchange of hundreds of roads used up the work Earth allows for
   one, had no answer, and all that read it was made again and again. A process died of writing down where its threads were, gave up
   waiting for a cell another one was at, read the same map cells up to five times over, and all waited for one cell with others to do.
   And what is known of the map's lines (which are bridges, of what class) was thrown away as a whole when there were many: motorways
   solved after that lay on the streets' bridges, up to 8 m lower than in the run before.
And the ground stays under a bridge:
20. unders: nothing took it away there. Where a deck lies as low as the road it belongs to, or on a slope, the bare relief stood through
   it. It ends right under the deck, and beside it rises as a cutting's bank does. And before each bridge it sank by 5 cm, as it falls
   away under the deck from its very end: a wheel hit the bridge's edge. It goes straight on under the bridge's first metres now.
21. flush: a motorway's bridge solved with its road had the bare height of that. The ground is raised 4 cm under roads, and a road beside it
   pulls it up or down: a step at either end, half a metre at some. It begins and ends on the road that is there.
"""
import copy
import hashlib
import importlib
import logging
import math
import os
import sys
import threading
import time
import weakref
from collections import OrderedDict, deque


class _Late:
    """A module read at its first use: the launcher asks this file only for the setting (srvrestart, experimental), and loads neither numpy
    nor earthfast for it"""
    def __init__(self, name):
        self._name = name

    def __getattr__(self, what):
        got = getattr(importlib.import_module(self._name), what)
        setattr(self, what, got)
        return got


dmath, dnp = _Late("dmath"), _Late("dnp")

VERSION = "1"                   # of the long roads kept on disk (_Roads)
log = logging.getLogger("earthd.smoothroads")
REPORT = []

PIECE_M = 1200.0        # m: a long road's parts between its bridges
NEAR_M = 60.0           # m round a cell its roads' parts are kept
WHOLE_RINGS = 90        # rings of z14 tiles a long road is followed at most (Earth: 6)
SPAN_TILES = 5          # a road spanning this many tiles is cut short in some cells
TUNNEL_SHORT_M = 100.0  # m: an open 'tunnel' this short under a motorway is no trench across it
COPY_M = 0.05           # m: two copies of one bridge
JOIN_M = 0.5            # m: two pieces of one road meet ...
STRAIGHT_COS = 0.97     # ... going on within 14 degrees
SAME_M = 0.3            # m: a copy lies on the other's line


_who = threading.local()        # .pl: the planner an overpass's end is asked of; .pts: the crossings of the solve running;
                                # .groups: the roads near that end; .asks: a motorway's own solve asks it


KEY = "smoothRoads"             # the player's setting (settings.lua SCHEMA)
ENV = "BNE_SMOOTH_ROADS"        # the build switch it stands for: in every cache key while it is set (revisit.keyed_value)
# The build switches the rules below were measured with, set together with ENV (one set by hand is kept)
BUILD = {"BNE_GRADE_MAJOR": "90",       # m: big roads smoothed over a longer stretch (Earth's 40)
         "BNE_NEIGHBOURS": "1", "BNE_COARSE_EASE": "1", "BNE_INTERCHANGE": "1", "BNE_CW_GROUND": "1",
         "BNE_UNDERPASS_ANY": "off", "BNE_GRADESEP": "off",
         # (roads._open_at_ramps ends a tunnel where a ramp in its lanes is below its roof, asked of the planned ground and of the
         # finished one. With the streets beside it down at the tunnel (10.) the two said otherwise: 34 m of a trunk road's tunnel
         # open under ground nobody took away, a step of 3.9 m (48.8776, 2.2796))
         "BNE_TUNNEL_RAMP_CUTS": "off"}
REVAMP = ("BNE_ROADSYS", "BNE_ROADSHAPE", "BNE_ROADSURF_V3")    # the revamped roads build theirs their own way: no smooth roads with them


def chosen(settings):
    """Whether a settings file's dict asks for smooth roads (experimental.saved_bool's grammar)."""
    import experimental
    return experimental.saved_bool(settings.get(KEY)) is True if isinstance(settings, dict) else False


def env_for(settings):
    """{variable: value} of the switch in a settings file's dict: {} when it is off."""
    return {ENV: "on", **BUILD} if chosen(settings) else {}


def apply(environ, settings):
    """The setting into a server's environment, before it starts (experimental.apply): nothing when it is off, or with the revamped
    roads. A variable already there is kept, and ENV set to off by hand keeps all of it off."""
    if environ.get(ENV) or any(environ.get(k, "off") not in ("", "0", "off") for k in REVAMP):
        return
    for k, v in env_for(settings).items():
        environ.setdefault(k, v)


def _on(value):
    return value.strip().lower() in ("on", "1", "yes", "true")


def in_force(environ):
    return _on(environ.get(ENV, ""))


def on():
    return _on(os.environ.get(ENV, ""))


# ---- 1. long roads ---------------------------------------------------------------------------------------------------------

def _metric(line):
    import numpy as np
    q = line * [111320.0 * dmath.cos(math.radians(float(np.mean(line[:, 1])))), 111320.0]
    return np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(q, axis=0).T))]


def _ring(z, i):
    """feature i's one line, or None"""
    a, b = int(z["part_off"][i]), int(z["part_off"][i + 1])
    if b - a != 1 or z["ring_off"][b] - z["ring_off"][a] != 1:
        return None
    r = int(z["ring_off"][a])
    return z["lonlat"][z["coord_off"][r]:z["coord_off"][r + 1]]


def _long(z, key):
    """[row]: the roads of the cell long enough for Earth to have cut them in some cell. By the road's own span, so that every cell
    says the same of it: cut in one cell and whole in the next, one road lay there twice"""
    import numpy as np
    n = 1 << key.z
    out = []
    sub = z.get("attr.subtype")
    co, ro, po = z["coord_off"], z["ring_off"], z["part_off"]
    if not len(z["ids"]) or not len(z["lonlat"]):
        return out
    x = (z["lonlat"][:, 0] + 180.0) / 360.0 * n
    la = np.radians(z["lonlat"][:, 1])
    y = (1.0 - dnp.log(dnp.tan(la) + 1.0 / dnp.cos(la)) / math.pi) / 2.0 * n
    s = np.asarray(co[ro[po]], np.int64)
    some = np.flatnonzero(s[1:] > s[:-1])
    span = np.zeros(len(s) - 1)
    for v in (x, y):
        span[some] = np.maximum(span[some], np.maximum.reduceat(v, s[:-1][some]) - np.minimum.reduceat(v, s[:-1][some]))
    for i in np.flatnonzero(span >= SPAN_TILES * (1 << max(0, key.z - 14))).tolist():
        if (sub is None or str(sub[i]) == "road") and _ring(z, i) is not None:
            out.append(i)
    return out


def _whole_query(reader, key, kind):
    """{id: (line, {rule: [(value, start, end)]})} of the cell's roads followed to their ends, and the ids still cut"""
    import numpy as np
    import fast
    import overture
    import pmtiles
    spec = overture.LAYERS["roads"]
    theme = spec["theme"]
    tz = pmtiles.THEME_ZOOM[theme]
    arch = reader.archive(theme)
    _t, want = reader.tiles_for("roads", key)
    first = arch.tiles(want, kind)

    def fetch(need):
        got = arch.tiles([tuple(t) for t in need], kind)
        return [got[tuple(t)] for t in need]
    r = fast._ef.pmt_layer("roads", spec["type"], [(z, x, y, b) for (z, x, y), b in sorted(first.items())],
                           (key.z, key.x, key.y), tz, text=list(spec.get("text", ())), float=list(spec.get("float", ())),
                           boolean=list(spec.get("bool", ())), clip=bool(spec["clip"]), road_rules=True, src_own=True,
                           cap=WHOLE_RINGS, fetch=fetch, max_rounds=WHOLE_RINGS,
                           cache_key=f"{reader.release}/{theme}/{arch.head(kind)[2] or ''}")
    f, _src = reader._features("roads", spec, r)
    cut = set(map(str, r["partial_ids"]))
    rules = {}
    for name, t in f.rules.items():
        by = rules[name] = {}
        for a, v, s, e in zip(np.asarray(t.feature).tolist(), t.value, np.asarray(t.start).tolist(), np.asarray(t.end).tolist()):
            by.setdefault(a, []).append((str(v) if isinstance(v, str) else v, s, e))
    out = {}
    for i in range(len(f)):
        p = f.parts(i)
        if len(p) == 1 and len(p[0]) == 1 and len(p[0][0]) > 1:
            out[str(f.ids[i])] = (np.asarray(p[0][0], np.float64), {n: by.get(i, []) for n, by in rules.items()})
    return out, cut


def _pieces(fid, line, rules):
    """[(id, line, rules)] of a whole road: cut at its bridges' ends and every PIECE_M between them, at points it has"""
    import numpy as np
    s = _metric(line)
    L = float(s[-1])
    br = sorted({(round(a * L, 1), round(b * L, 1)) for v, a, b in rules.get("flags", ()) if "is_bridge" in str(v)}
                | {(round(a * L, 1), round(b * L, 1)) for v, a, b in rules.get("level", ()) if float(v) > 0})
    m = []
    for a, b in br:                 # (joined or overlapping ranges are one bridge)
        if m and a - m[-1][1] < 1.5:
            m[-1] = (m[-1][0], max(b, m[-1][1]))
        else:
            m.append((a, b))
    fixed = sorted({x for ab in m for x in ab if 5.0 < x < L - 5.0})
    cuts = list(fixed)
    for a, b in zip([0.0] + fixed, fixed + [L]):
        if any(x <= (a + b) / 2 <= y for x, y in m):
            continue
        n = int(math.ceil((b - a) / PIECE_M))
        for t in range(1, n):
            v = float(s[np.abs(s - (a + (b - a) * t / n)).argmin()])
            if a + 100.0 < v < b - 100.0:
                cuts.append(v)
    e = [0.0] + sorted(set(cuts)) + [L]
    out = []
    pid = lambda n: fid if n == 0 else fid[:-3] + "%03x" % (0x7ff if int(fid[-3:], 16) == n else n & 0x7ff)
    joint = lambda n: fid[:-3] + "%03x" % (0x800 | (n & 0x7ff))
    for n, (a, b) in enumerate(zip(e[:-1], e[1:])):
        x = np.r_[a, s[(s > a + 0.05) & (s < b - 0.05)], b]
        g = np.c_[dnp.interp(x, s, line[:, 0]), dnp.interp(x, s, line[:, 1])]
        rr = {}
        for name, rows in rules.items():
            o = []
            for v, f0, f1 in rows:
                f0, f1 = f0 * L, f1 * L
                if name == "connectors":
                    if a - 0.5 <= f0 <= b + 0.5:
                        o.append((v, (f0 - a) / (b - a), (f1 - a) / (b - a)))
                elif min(f1, b) - max(f0, a) > 0.5:
                    o.append((v, (max(f0, a) - a) / (b - a), (min(f1, b) - a) / (b - a)))
            rr[name] = o
        if "connectors" in rr:
            if n:
                rr["connectors"].insert(0, (joint(n), 0.0, 0.0))
            if n + 2 < len(e):
                rr["connectors"].append((joint(n + 1), 1.0, 1.0))
        out.append((pid(n), g, rr))
    return out


class _Roads:
    """the long roads' parts, kept in memory and in <cache>/smoothroads/<release>"""

    def __init__(self, md):
        self.dir = os.path.join(str(md.cache_dir if hasattr(md, "cache_dir") else md.root), "smoothroads", VERSION, str(md.release))
        self.mem, self.lock, self.making = OrderedDict(), threading.Lock(), threading.Lock()

    def path(self, fid):
        return os.path.join(self.dir, fid[:2], fid + ".json")

    def get(self, fid):
        """parts, [] (cannot be mended: left as Earth has it) or None (not known yet)"""
        import json
        import numpy as np
        with self.lock:
            if fid in self.mem:
                self.mem.move_to_end(fid)
                return self.mem[fid]
        try:
            with open(self.path(fid), encoding="utf-8") as f:
                got = [(i, np.array(g, np.float64), {n: [tuple(t) for t in o] for n, o in rr.items()}) for i, g, rr in json.load(f)]
        except (OSError, ValueError):
            return None
        return self.keep(fid, got)

    def keep(self, fid, got):
        with self.lock:
            self.mem[fid] = got
            while len(self.mem) > 256:
                self.mem.popitem(last=False)
        return got

    def put(self, fid, got):
        import json
        p = self.path(fid)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        t = p + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(t, "w", encoding="utf-8") as f:
            json.dump([(i, g.tolist(), rr) for i, g, rr in got], f, default=float)
        os.replace(t, p)
        return self.keep(fid, got)

    def need(self, md, key, fids, kind):
        """{fid: parts} of the long roads fids of a cell"""
        out = {d: self.get(d) for d in fids}
        if all(v is not None for v in out.values()):
            return out
        with self.making:
            out = {d: self.get(d) for d in fids}
            if any(v is None for v in out.values()):
                whole, cut = _whole_query(md.pmtiles, key, kind)
                for d in fids:
                    if out[d] is None:
                        out[d] = self.put(d, _pieces(d, *whole[d]) if d in whole and d not in cut else [])
        return out


def _touches(g, box):
    import numpy as np
    x0, y0, x1, y1 = box
    d = np.abs(np.diff(g, axis=0))
    n = int(max(1, np.ceil((d / [5e-4, 3e-4]).max())))
    t = np.linspace(0, 1, n + 1)[:, None, None]
    p = (g[:-1] * (1 - t) + g[1:] * t).reshape(-1, 2)
    return bool(((p[:, 0] >= x0) & (p[:, 0] <= x1) & (p[:, 1] >= y0) & (p[:, 1] <= y1)).any())


def _rebuild(z, key, parts):
    """the cell's arrays with the roads in parts replaced by their parts near it"""
    import mapcells
    import numpy as np
    gone = {i: parts[str(d)] for i, d in enumerate(z["ids"]) if parts.get(str(d))}
    if not gone:
        return z
    x0, y0, x1, y1 = key.bounds()
    py = NEAR_M / 111320.0
    px = py / max(0.05, dmath.cos(math.radians((y0 + y1) / 2)))
    box = (x0 - px, y0 - py, x1 + px, y1 + py)
    names = sorted({k.split(".")[1] for k in z if k.startswith("rule.")})
    old = {}
    for n in names:
        by = old[n] = {}
        for t in zip(z[f"rule.{n}.feature"].tolist(), z[f"rule.{n}.value"], z[f"rule.{n}.start"], z[f"rule.{n}.end"]):
            by.setdefault(t[0], []).append(t[1:])
    feats, row, ids, own, cxy, rules = [], [], [], [], [], {n: [] for n in names}
    line = lambda r: z["lonlat"][z["coord_off"][r]:z["coord_off"][r + 1]]
    for i in range(len(z["ids"])):
        if i not in gone:
            for n in names:
                rules[n] += [(len(feats),) + t for t in old[n].get(i, ())]
            feats.append([[line(r) for r in range(z["ring_off"][t], z["ring_off"][t + 1])]
                          for t in range(z["part_off"][i], z["part_off"][i + 1])])
            row.append(i), ids.append(str(z["ids"][i])), own.append(bool(z["own"][i]))
            cxy.append((z["attr.cx"][i], z["attr.cy"][i]))
            continue
        for d, g, rr in gone[i]:
            if not _touches(g, box):
                continue
            for n in names:
                rules[n] += [(len(feats),) + tuple(t) for t in rr.get(n, ())]
            home = mapcells.cell_of(float(g[0, 1]), float(g[0, 0]))
            feats.append([[g]]), row.append(i), ids.append(d), cxy.append(tuple(g[0]))
            own.append(tuple(home) == tuple(key))
    off = lambda v: np.r_[0, np.cumsum(v)].astype(np.int64) if len(v) else np.zeros(1, np.int64)
    rings = [t for f in feats for t in f]
    lines = [q for t in rings for q in t]
    o = {}
    for n, a in z.items():
        if n == "ids":
            o[n] = np.array(ids, "<U%d" % max([1] + [len(d) for d in ids]))
        elif n == "own":
            o[n] = np.array(own, bool)
        elif n == "attr.cx" or n == "attr.cy":
            o[n] = np.array([c[n == "attr.cy"] for c in cxy], np.float64)
        elif n in ("kind", "clipped") or n.startswith("attr."):
            o[n] = a[row]
        elif n == "part_off":
            o[n] = off([len(f) for f in feats])
        elif n == "ring_off":
            o[n] = off([len(t) for t in rings])
        elif n == "coord_off":
            o[n] = off([len(q) for q in lines])
        elif n == "lonlat":
            o[n] = np.concatenate(lines).astype(np.float64) if lines else np.zeros((0, 2))
        elif n.startswith("rule."):
            _r, name, q = n.split(".")
            v = [t[("feature", "value", "start", "end").index(q)] for t in rules[name]]
            if a.dtype.kind == "U":
                o[n] = np.array([str(t) for t in v], "<U%d" % max([1] + [len(str(t)) for t in v]))
            elif q in ("start", "end"):
                o[n] = np.clip(np.array(v, np.float64), 0, 1).astype(a.dtype)
            else:
                o[n] = np.array(v, a.dtype)
        elif not n.startswith("en."):           # (the metres: made again from lonlat)
            o[n] = a
    return o


def _cells():
    import mapdata
    import roadlayercache
    real = mapdata.MapData.layer_arrays

    def layer_arrays(self, key, layer, kind="demand", *a, **k):
        got, hit = real(self, key, layer, kind, *a, **k)
        if layer not in ("roads", "road_routes") or isinstance(got, mapdata.StandIn) or not self._pmt(layer):
            return got, hit
        try:
            key = mapdata._key(key)
            rows = _long(got, key)
            if rows:
                store = self.__dict__.get("_smoothroads")
                if store is None:
                    store = self.__dict__.setdefault("_smoothroads", _Roads(self))
                got = _rebuild(got, key, store.need(self, key, [str(got["ids"][i]) for i in rows], kind))
        except Exception as e:      # (Earth's own cell, and what is built from it is not kept)
            import revisit
            if kind != "predownload":
                revisit.fault()
            log.warning("smoothroads: cell %s %s: %s: %s", key, layer, type(e).__name__, e)
        return got, hit
    mapdata.MapData.layer_arrays = layer_arrays
    rkey = roadlayercache.key
    roadlayercache.key = lambda code, stamp, rails, lanes, switches, osm: rkey(
        code, stamp, rails, lanes, list(switches) + ["smoothroads " + VERSION], osm)
    return True


# ---- 2. two copies of a bridge -------------------------------------------------------------------------------------------

def _within(a, b):
    """every point of line a on line b (within SAME_M)"""
    import numpy as np
    p, q = b[:-1], np.diff(b, axis=0)
    size = np.maximum((q * q).sum(1), 1e-12)

    def on(a):
        t = np.clip(((a[:, None] - p) * q).sum(2) / size, 0.0, 1.0)
        return bool((dnp.hypot(*np.moveaxis(a[:, None] - p - t[..., None] * q, 2, 0)).min(1) < SAME_M).all())
    return on(a[:1]) and on(a)              # (nearly all of them lie apart from their first point on)


_LAID = {}              # {(what, id of a line, of another or None): (the lines, weakly, what was made of them)}: _looked


def _looked(what, a, b, make):
    """make() of one line of a map cell or of two, once: a bridge is looked at again from each of its ends, with the same ones round it"""
    key, lines = (what, id(a), None if b is None else id(b)), (a,) if b is None else (a, b)
    got = _LAID.get(key)
    if got is None or any(w() is not ln for w, ln in zip(got[0], lines)):
        if not all(hasattr(ln, "dtype") for ln in lines):
            return make()
        if len(_LAID) > WHOSE_MOST:
            _LAID.clear()
        got = _LAID[key] = tuple(map(weakref.ref, lines)), make()
    return got[1]


def _once(line, bridges):
    """bridges with one copy of each: line's own where it is one of them, else the longest"""
    import numpy as np
    n = len(bridges)
    if n < 2:
        return bridges
    ls = [np.asarray(b, np.float64)[:, :2] for b in bridges]
    me = np.asarray(line, np.float64)[:, :2]
    box = np.array([_looked("box", b, None, lambda: (*ln.min(0).tolist(), *ln.max(0).tolist())) for b, ln in zip(bridges, ls)], np.float64)
    lo, hi = box[:, :2], box[:, 2:]
    size = (hi - lo).sum(1)
    inside = ((lo[:, None] > lo - SAME_M) & (hi[:, None] < hi + SAME_M)).all(2)    # [i, j]: i's box in j's
    np.fill_diagonal(inside, False)
    drop = set()
    for i, j in zip(*np.nonzero(inside)):
        if i in drop or j in drop or len(ls[i]) < 2 or len(ls[j]) < 2 or not _looked(
                "within", bridges[i], bridges[j], lambda: _within(ls[i], ls[j])):
            continue
        if ls[i].shape == ls[j].shape and np.array_equal(ls[i], ls[j]):
            continue                    # (equal copies: Earth knows them)
        mine = ls[i].shape == me.shape and np.array_equal(ls[i], me)
        drop.add(j if mine or (size[i], -i) > (size[j], -j) else i)
    return [b for k, b in enumerate(bridges) if k not in drop] if drop else bridges


WHOSE_MOST = 200000     # lines known by what they are, before those no longer in use are looked for
HOMES_MOST = 2048       # map cells whose own copies of their bridges are kept


class _Homes:
    """Of the copies of a bridge the one of the map cell that holds the copy's middle counts, whichever cell is read first: what a cell
    comes out as depends on the map alone. real: Earth's _cell_enu_calc."""

    def __init__(self, real):
        self.real, self.kept, self.lock, self.making = real, OrderedDict(), threading.Lock(), {}

    def keep(self, k, c):
        """{(road, part): line} of cell k as Earth reads it: c"""
        import numpy as np
        got = {(f, str(q)): np.array(ln, np.float64) for ln, f, q in zip(c["bridges"], c["bridge_ids"], c["bridge_parts"])}
        with self.lock:
            got = self.kept.setdefault(str(k), got)
            self.kept.move_to_end(str(k))
            while len(self.kept) > HOMES_MOST:
                self.kept.popitem(last=False)
        return got

    def read(self, pl, k, ground):
        """cell k as Earth reads it, and its bridges' lines (kept only when nothing they are made of was missing)"""
        import revisit
        with revisit.scope() as made:
            c = self.real(pl, k, ground)
        if made.n or made.lidar:
            return c, {(f, str(q)): ln for ln, f, q in zip(c["bridges"], c["bridge_ids"], c["bridge_parts"])}
        return c, self.keep(k, c)

    def of(self, pl, k):
        """the lines of cell k's own copies"""
        with self.lock:
            if str(k) in self.kept:
                self.kept.move_to_end(str(k))
                return self.kept[str(k)]
            one = self.making.setdefault(str(k), threading.Lock())
        with one:                       # (each cell read by one thread. It asks for no other cell: nobody waits in a ring)
            with self.lock:
                got = self.kept.get(str(k))
            if got is None:
                got = self.read(pl, k, False)[1]
        with self.lock:
            self.making.pop(str(k), None)
        return got

    def line(self, pl, k, own, name, line):
        """cell k's bridge name (own: its lines) as its home has it, where that is the same line"""
        import grading
        import mapcells
        import numpy as np
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
        la, lo, _ = pl.frame.enu_to_geodetic(*(np.array([dnp.interp(s[-1] / 2, s, line[:, a])]) for a in (0, 1)), 0.0)
        home = mapcells.cell_of(float(la[0]), float(lo[0]))
        if str(home) != str(k):
            try:
                own = self.of(pl, home)
            except Exception as e:      # (the home cannot be read: this cell's copy, and what is built with it is not kept)
                grading._caught(e)
                log.debug("smoothroads: the bridges of %s: %s: %s", home, type(e).__name__, e)
                return line
        got = own.get(name)
        return got if got is not None and got.shape == line.shape and np.abs(got - line).max() < COPY_M else line


def _copies():
    import grading
    import numpy as np
    cls = next(c for c in vars(grading).values() if isinstance(c, type) and "_cell_enu_calc" in vars(c))
    real, held = cls._cell_enu_calc, threading.Lock()

    def _cell_enu_calc(self, k, ground):
        homes = self.__dict__.get("_smoothroads_homes") or self.__dict__.setdefault("_smoothroads_homes", _Homes(real))
        (c, own), rows, names = homes.read(self, k, ground), {}, {}
        for (line, _h, kind), gid, link in zip(c["ground"], c["ground_ids"], c["ground_link"]):
            fid = str(gid[0])[:33]
            rows[id(line)] = weakref.ref(line), names.setdefault(fid, fid), None if link else str(kind)
        whose = self.__dict__.setdefault("_smoothroads_whose", {})
        for i, (line, fid, part) in enumerate(zip(c["bridges"], c["bridge_ids"], c["bridge_parts"])):
            same = homes.line(self, k, own, (fid, str(part)), line)
            if same is not line:
                c["bridges"][i] = same
                for e in np.flatnonzero(np.asarray(c["end_of"]) == i).tolist():
                    c["ends"][e] = same[0 if e % 2 == 0 else -1][:2]
        rows.update((id(line), (weakref.ref(line), str(fid), kind, float(level))) for line, fid, kind, level in zip(
            c["bridges"], c["bridge_ids"], c["bridge_cls"], c["bridge_levels"]))
        with held:
            whose.update(rows)
            # (only the lines of cells put away go. All of them did at 200,000: in the middle of Tokyo a road process no longer knew after
            # its third interchange which lines are bridges, and the motorways solved from then on lay on the streets' bridges under them)
            if len(whose) > self.__dict__.get("_smoothroads_whose_most", WHOSE_MOST):
                for i in [i for i, w in whose.items() if w[0]() is None]:
                    del whose[i]
                self._smoothroads_whose_most = max(WHOSE_MOST, 2 * len(whose))
        return c
    cls._cell_enu_calc = _cell_enu_calc
    # (and where one cell sees more of the road under it, its copy is some metres longer: one of the two only)
    chain, free, lifts = grading.bridge_chain, grading.bridge_chain_ends_free, grading.bridge_lifts
    grading.bridge_chain = lambda line, all_bridges: chain(line, _once(line, all_bridges))
    grading.bridge_chain_ends_free = lambda line, all_bridges, xy: free(line, _once(line, all_bridges), xy)
    grading.bridge_lifts = lambda line, all_bridges, *a, **k: lifts(line, _once(line, all_bridges), *a, **k)
    # (a road crossed under the bridge is that road still where the map goes on with another piece of it: counted as another
    # road beside the ramp it kept the ramp down. roads._crossings_by and _ground_table, for _end_lift_raw_calc only)
    import roads
    cross, table = roads._crossings_by, cls._ground_table

    def _crossings_by(lines, ground_lines):
        got = cross(lines, ground_lines)
        if sys._getframe(1).f_code.co_name != "_end_lift_raw_calc" or not any(got):
            return got
        groups = getattr(_who, "groups", None) or {}
        under = {groups.get(id(ln)) for ln, cr in zip(ground_lines, got) if cr} - {None}
        return [cr or (True if groups.get(id(ln)) in under else cr) for ln, cr in zip(ground_lines, got)]

    # (its table takes two roads that begin at one crossing and have as many points for copies of one: the second, a bridge's own
    # approach, was not in it, and nothing lifted that end)
    def _ground_table(self, keys, cs):
        tab = _more(self, table(self, keys, cs), cs)
        if sys._getframe(1).f_code.co_name != "_end_lift_raw_calc":
            return tab
        memo = self.__dict__.setdefault("_smoothroads_tables", {})
        got = memo.get(id(tab))
        if got is None or got[0] is not tab:
            if len(memo) > 64:
                memo.clear()
            got = memo[id(tab)] = (tab,) + _same_road(tab, self.__dict__.get("_smoothroads_whose", {}))
        _who.groups, _who.beside = got[2], tab
        return got[1]
    roads._crossings_by, cls._ground_table = _crossings_by, _ground_table
    _shared()
    return True


def _shared():
    """Where two bridges begin at one point, Earth takes it for a joint in the middle of a bridge and asks it no height, though a road
    goes on from it on the ground and the deck comes down to it there (roads._ground_pins): the bridge lay on what it crosses. So such
    an end is an abutment for the height asked too (_end_lift_raw_calc only)."""
    import fast
    import grading
    import numpy as np
    import roads
    joined = fast._ef.plan_bridges_joined
    cls = next(c for c in vars(grading).values() if isinstance(c, type) and "_end_lift_raw_calc" in vars(c))
    calc = cls._end_lift_raw_calc

    def plan_bridges_joined(bridges, own, ends, tol, *a):
        got = joined(bridges, own, ends, tol, *a)
        tab = getattr(_who, "beside", None)
        if tab is None or not any(got):
            return got
        out = []
        for hit, e in zip(got, np.asarray(ends, np.float64)):
            if hit:
                at = np.minimum(dnp.hypot(*(tab[4] - e).T), dnp.hypot(*(tab[5] - e).T)) < roads.PIN_M
                hit = not any(_run(np.asarray(tab[0][n], np.float64)[:, :2]) >= roads.PIN_ROAD_M for n in np.flatnonzero(at))
            out.append(bool(hit))
        return out

    def _end_lift_raw_calc(self, *a, **k):
        try:
            return calc(self, *a, **k)
        finally:
            _who.beside = None
    fast._ef.plan_bridges_joined, cls._end_lift_raw_calc = plan_bridges_joined, _end_lift_raw_calc


def _more(self, tab, cs):
    """Earth's table tab of the ground roads of cells cs with those it left out: a second one from a crossing with as many points as the
    first (kept: the same table for the same cells)"""
    import numpy as np
    memo = self.__dict__.setdefault("_smoothroads_more", {})
    got = memo.get(id(tab))
    if got is None or got[0] is not tab:
        twice, seen = {}, {}
        for c in cs:
            for line, h, _cl in c["ground"]:
                k = round(float(line[0, 0]), 1), round(float(line[0, 1]), 1), len(line)
                at = round(float(line[-1, 0]), 1), round(float(line[-1, 1]), 1)
                if seen.setdefault(k, at) != at:
                    twice.setdefault(k + at, (line, h))
        out = tab
        if twice:
            lines, halves = map(list, zip(*twice.values()))
            more = (np.array([ln.min(0) for ln in lines], np.float64), np.array([ln.max(0) for ln in lines], np.float64),
                    np.array([ln[0] for ln in lines], np.float64), np.array([ln[-1] for ln in lines], np.float64))
            out = (list(tab[0]) + lines, list(tab[1]) + halves) + tuple(np.concatenate([a, b]) for a, b in zip(tab[2:], more))
        if len(memo) > 64:
            memo.clear()
        got = memo[id(tab)] = tab, out
    return got[1]


def _same_road(tab, whose):
    """(tab with each line's box its whole road's, {id(line): road}): lines of one map road, or joined end to end going
    straight on, of one class and no links"""
    import numpy as np
    lines = tab[0]
    top = list(range(len(lines)))

    def find(n):
        while top[n] != n:
            top[n] = top[top[n]]
            n = top[n]
        return n
    by, ends = {}, []
    for n, ln in enumerate(lines):
        w = whose.get(id(ln))
        if w is None or w[0]() is not ln or len(ln) < 2:
            continue
        top[find(n)] = find(by.setdefault(w[1], n))
        if w[2] is not None:
            for p, q in ((ln[0], ln[1]), (ln[-1], ln[-2])):
                d = np.asarray(q - p, np.float64)
                ends.append((n, w[2], p[0], p[1], *(d / max(float(dnp.hypot(*d)), 1e-9))))
    if ends:
        at = np.array([t[2:] for t in ends], np.float64)
        near = {}
        for k, (x, y) in enumerate(np.round(at[:, :2] / JOIN_M).astype(int).tolist()):
            near.setdefault((x, y), []).append(k)
        for (x, y), ks in near.items():
            more = [m for dx in (0, 1) for dy in (-1, 0, 1) if (dx, dy) > (0, 0) for m in near.get((x + dx, y + dy), ())]
            for a, k in enumerate(ks):
                for m in ks[a + 1:] + more:
                    if (ends[k][1] == ends[m][1] and dnp.hypot(*(at[k, :2] - at[m, :2])) < JOIN_M
                            and dnp.dot(at[k, 2:], at[m, 2:]) < -STRAIGHT_COS):
                        top[find(ends[k][0])] = find(ends[m][0])
    groups = {}
    for n in range(len(lines)):
        groups.setdefault(find(n), []).append(n)
    lo, hi = tab[2].copy(), tab[3].copy()       # (a line is asked about wherever its road is)
    for ns in groups.values():
        if len(ns) > 1:
            lo[ns], hi[ns] = tab[2][ns].min(0), tab[3][ns].max(0)
    return tab[:2] + (lo, hi) + tab[4:], {id(lines[n]): g for g, ns in groups.items() for n in ns}


def _trenches():
    """a short tunnel with too little ground over it is graded as an open road: under a motorway that is a trench across it"""
    import grading
    import numpy as np
    import roads
    cls = next(c for c in vars(grading).values() if isinstance(c, type) and "_tunnel_sections" in vars(c))
    real = cls._tunnel_sections

    def _tunnel_sections(self, feats, *a, **k):
        got = real(self, feats, *a, **k)
        opens = [n for n, t in enumerate(got) if not t[4] and len(t[2]) > 1]
        kinds = feats.attrs.get("class") if feats is not None and len(feats) else None
        if not opens or kinds is None:
            return got
        fast, whose = [], []
        for i in np.flatnonzero(np.isin(np.asarray(kinds).astype(str), ("motorway", "trunk"))).tolist():
            for ring in roads.quick_ground_parts(feats, i):
                q = np.asarray(ring, np.float64)
                if len(q) > 1:
                    e, n, _ = self.frame.geodetic_to_enu(q[:, 1], q[:, 0], 0.0)
                    fast.append(np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1))
                    whose.append(str(feats.ids[i]))
        if not fast:
            return got
        lines = [np.asarray(got[n][2], np.float64)[:, :2] for n in opens]
        # (across it, not along it or on from its end: there it is the highway's own way into its tunnel)
        gone = {n for n, ln, cr in zip(opens, lines, roads._crossings_by(fast, lines))
                if any(dnp.hypot(*(ln[[0, -1]] - pt).T).min() > JOIN_M and not str(got[n][0]).startswith(whose[m]) for m, _s, pt in cr)
                and dnp.hypot(*np.diff(ln, axis=0).T).sum() <= TUNNEL_SHORT_M}
        return [t for n, t in enumerate(got) if n not in gone]
    cls._tunnel_sections = _tunnel_sections
    return True


# ---- 3. overpasses over a motorway solved as one -------------------------------------------------------------------------


def _parts_at(pl, parts, lo, hi):
    """those of a list of parts (of a region or a map cell) whose line's box touches the box lo-hi, in their order"""
    import numpy as np
    memo = pl.__dict__.setdefault("_smoothroads_corners", {})
    had = memo.get(id(parts))
    if had is None or had[0] is not parts or len(had[1]) != len(parts):
        if len(memo) > 512:
            memo.clear()
        had = memo[id(parts)] = parts, np.array([[*q[1].min(0)[:2], *q[1].max(0)[:2]] for q in parts], np.float64).reshape(-1, 4)
    return [parts[n] for n in np.flatnonzero(~((had[1][:, 2:] < lo) | (had[1][:, :2] > hi)).any(1))]


def _joint_z(pl, pt):
    """m: the joint profile (carriageways.py) of the motorway or trunk at pt, the highest there, or None"""
    import grading
    import mapcells
    import numpy as np
    if not grading.CW_ON or getattr(_who, "asks", False):
        return None
    la, lo, _ = pl.frame.enu_to_geodetic(np.array([float(pt[0])]), np.array([float(pt[1])]), 0.0)
    reg = pl._cw_region(mapcells.cell_of(float(la[0]), float(lo[0])))
    best = None
    for q in _parts_at(pl, reg.get("parts", ()), pt - 2.0, pt + 2.0):
        ln = q[1]
        if q[2] or grading._seg_dist(ln, pt) > 1.0:
            continue                    # (a deck of its own there: not what the overpass stands over)
        z = pl._cw_z_at(ln, np.asarray(pt, np.float64)[None])
        if z is not None and (best is None or z[0] > best):
            best = float(z[0])
    return best


def _deck_end(pl, pt):
    """m: the joint profile's height of a motorway's or trunk's bridge that ends at pt, or None"""
    import carriageways as cw
    import numpy as np
    for k in _cells_at(pl, pt - cw.COUPLE_M, pt + cw.COUPLE_M):
        for q in pl._cw_cell_parts(k):
            if q[2] and min(dnp.hypot(*(q[1][t] - pt)) for t in (0, -1)) <= cw.COUPLE_M:
                z = pl._cw_z_at(q[1], pt[None], q[4])
                if z is not None:
                    return float(z[0])
    return None


def _joint():
    import crossings as xs
    import grading
    import numpy as np
    import roads
    cls = next(c for c in vars(grading).values() if isinstance(c, type) and "_xsolve_calc" in vars(c))
    solve, under, ground, xcalc, raw = (xs.solve, xs.trusted_under, grading.ground_under_deck, cls._xsolve_calc,
                                        cls._end_lift_raw_calc)
    lifts, seen = grading.bridge_lifts, cls._observed_lift

    def trusted_under(pt, u, half_over, z_at):
        # (asked for the road under a motorway's bridge, which was dug down to the mean of the ground 30-90 m before it and behind it,
        # however high the bridge: into the cutting of another motorway past it, Los Angeles. Its own height, less what the bridge needs)
        asks = getattr(z_at, "__qualname__", "")
        if "_lower_underpasses" in asks:
            return None
        if getattr(_who, "pts", None) is not None:
            _who.pts.append(np.asarray(pt, np.float64)[:2])
        if getattr(_who, "region", None) is None or not asks.endswith((".zat", "._z_raw")):
            return under(pt, u, half_over, z_at)
        # (by the bare ground: the same street under the same bridge, asked again in each region it is in)
        return _kept(_who.region[0], "_smooth_trusted", (*map(float, pt[:2]), *map(float, u[:2]), float(half_over)),
                     lambda: under(pt, u, half_over, z_at))

    def solve_(deck, low, *a, **k):
        pts = getattr(_who, "pts", None)
        if pts is not None and len(pts) == len(low):
            for n, pt in enumerate(pts):
                z = _joint_z(_who.pl, pt)
                if z is not None and z > low[n]:
                    low[n] = z          # (the caller's own list: the height it gives the road under, too)
        return solve(deck, low, *a, **k)

    def _xsolve_calc(self, bridge):
        # (only the motorway's own decks are solved with it. An overpass solved so is raised alone: the streets joining it
        # past its ends stay down and keep its ramps down too. By Earth's ordinary rules they rise with it)
        if not self._cw_deck(bridge):
            return None
        was = getattr(_who, "pl", None), getattr(_who, "pts", None)
        _who.pl, _who.pts = self, []
        try:
            return xcalc(self, bridge)
        finally:
            _who.pl, _who.pts = was

    def _cw_deck(self, bridge):
        return (grading.CW_ON and not getattr(_who, "asks", False)
                and self._cw_z_at(bridge, np.asarray(bridge, np.float64)[:1, :2]) is not None)

    def ground_under_deck(deck, half, crossings, z_at):
        z = ground(deck, half, crossings, z_at)
        pl = getattr(_who, "pl", None)
        if pl is not None:
            for n, (pt, _ln) in enumerate(crossings):
                c = _joint_z(pl, np.asarray(pt, np.float64)[:2])
                if c is not None and c > z[n]:
                    if c > z[n] + RISEN_M and getattr(_who, "higher", None) is not None:
                        _who.higher.append((np.asarray(pt, np.float64)[:2], c, c - float(z[n])))
                    z[n] = c
        return z

    def _observed_lift(self, bridge, xy, z_at):
        """(a measured bridge stands where it stands over the road as it is. With its motorway solved higher than that, it is as much
        lower over it: it rises by what is missing of the room it has in life, or of a truck's)"""
        got, risen = seen(self, bridge, xy, z_at), getattr(_who, "higher", None)
        if got is None or not risen:
            return got
        ln = np.asarray(bridge, np.float64)[:, :2]
        clear = ROOM_M + roads.deck_depth(roads.geom_span([ln]))
        at = np.array([_arc(ln, pt) for pt, _c, _up in risen])
        z = np.array([self._measured_corridor(ln, (max(a - 6.0, 0.0), min(a + 6.0, _run(ln)))) or math.nan for a in at], np.float64)
        z = np.where(np.isfinite(z), z, got[1])
        up = max(min(r, clear - (float(d) - c)) for d, (_pt, c, r) in zip(z, risen))
        return got if up <= 0.0 else (got[0] + up, got[1] + up)

    def bridge_lifts(line, bridges, ground_lines, z_at, chain=None, rail_lines=(), under_z=None, half=None, *a, **k):
        # (on the coarse models Earth reads the road under at the crossing itself, not by ground_under_deck)
        pl = getattr(_who, "pl", None)
        if pl is not None and under_z is None and half is None:
            def under_z(pts):
                z = np.array(z_at(pts), np.float64).reshape(-1)
                for n, pt in enumerate(np.asarray(pts, np.float64).reshape(-1, 2)):
                    c = _joint_z(pl, pt)
                    if c is not None and c > z[n]:
                        z[n] = c
                return z
        return lifts(line, bridges, ground_lines, z_at, chain, rail_lines, under_z, half, *a, **k)

    def _end_lift_raw_calc(self, xy):
        was = getattr(_who, "pl", None), getattr(_who, "pts", None), getattr(_who, "higher", None)
        _who.pl, _who.pts, _who.higher = self, None, []
        try:
            return raw(self, xy)
        finally:
            _who.pl, _who.pts, _who.higher = was
    xs.trusted_under, xs.solve, grading.ground_under_deck = trusted_under, solve_, ground_under_deck
    grading.bridge_lifts = bridge_lifts
    cls._xsolve_calc, cls._end_lift_raw_calc, cls._cw_deck = _xsolve_calc, _end_lift_raw_calc, _cw_deck
    cls._observed_lift = _observed_lift
    return True


RISEN_M = 0.3           # m: a motorway solved this much over its bare ground


# ---- a small road beside a ramp keeps the overpass down ------------------------------------------------------------------

def _walls():
    """A ramp's fill may not reach the roads beside it, so a yard's driveway 15 m away kept a whole overpass on the motorway.
    Where the 1:2 slope does not fit, the ramp gets Earth's own steeper side (the one it uses for measured decks).
    And a ramp that came down for a road beside it rose again past that road: a hump on a slip road with nothing under it."""
    import grading
    import numpy as np
    add = grading.approach_add

    def ramp(xy, at_end, lift, half, others, side_run, grade=None, fill_z=None):
        got = add(xy, at_end, lift, half, others, side_run, grade, fill_z)
        if got is None or not len(others):
            return got
        free = add(xy, at_end, lift, half, (), side_run, grade, fill_z)
        if free is None:
            return got
        out = slice(None, None, -1 if at_end else 1)        # from the bridge outwards
        v, z = np.asarray(got, np.float64)[out], None if fill_z is None else np.asarray(fill_z, np.float64)[out]
        up = 0.0 if z is None else np.maximum(z - z[0], 0.0)
        low = np.minimum.accumulate(np.where(v < np.asarray(free, np.float64)[out] - 0.05, v + up, np.inf))
        return np.ascontiguousarray(np.minimum(v, np.maximum(low - up, 0.0))[out])

    def approach_add(xy, at_end, lift, half, others=(), side_run=None, grade=None, fill_z=None):
        got = ramp(xy, at_end, lift, half, others, side_run, grade, fill_z)
        if len(others) and side_run in (None, grading.SLOPE_RUN) and (got is None or float(np.max(got)) < lift - 0.5):
            steep = ramp(xy, at_end, lift, half, others, grading.MEASURED_SIDE_RUN, grade, fill_z)
            if steep is not None and (got is None or float(np.max(steep)) > float(np.max(got))):
                return steep
        return got
    grading.approach_add = approach_add
    return True


# ---- a motorway dug down under a slip road's bridge ------------------------------------------------------------------------

def _digs():
    """BNE_UNDERPASS_ANY=off digs no road down under a bridge that can rise instead, except under a slip road's: M-12 went 2 m down
    under one. Slip roads rise as well, so the name that makes them an exception is taken out of that function. Nor does it dig a street
    a metre or two down under a railway where the heights are fine: that rises too (15)."""
    import grading
    import railways
    if getattr(railways, "FLAT_SEP_ON", False):
        grading.RAIL_UNDER_LIDAR_DROP_M = grading.RAIL_UNDER_SIGNED_DROP_M = 0.0
    cls = next(c for c in vars(grading).values() if isinstance(c, type) and "_lower_underpasses" in vars(c))
    fn = cls._lower_underpasses
    if grading.UNDER_ANY_ON:
        return "Earth's own way: BNE_UNDERPASS_ANY is on"
    if fn.__code__.co_consts.count("_link") != 1:
        raise LookupError("'_link' in _lower_underpasses")
    fn.__code__ = fn.__code__.replace(co_consts=tuple("_link: rises" if c == "_link" else c for c in fn.__code__.co_consts))
    return True


# ---- a bridge no road leads to lies on the motorway -----------------------------------------------------------------------

def _alone():
    """An unfinished overpass is on the map without its approaches. Its ends stay on the ground and the deck lies across the
    carriageway. Such a deck, no road at either end and no other deck joined, is lifted whole to the clearance it needs."""
    import grading
    import numpy as np
    import roads
    cls = next(c for c in vars(roads).values() if isinstance(c, type) and "_solve" in vars(c) and "_landing_ground" in vars(c))
    solve = cls._solve

    def near(line, pt):
        a = np.asarray(line, np.float64)[:, :2]
        ab = a[1:] - a[:-1]
        t = np.clip(((pt - a[:-1]) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0.0, 1.0)
        return float(dnp.hypot(*(a[:-1] + t[:, None] * ab - pt).T).min())

    def _solve(self, comp, pool, ground, *a, **k):
        out = solve(self, comp, pool, ground, *a, **k)
        try:
            if len(comp) != 1 or out is None or out[0] is None:
                return out
            ln = np.asarray(pool[comp[0]][1], np.float64)[:, :2]
            keys = [key for key, v in ground.items() if key[1] == "g" for _g in v]
            gl = [g for key, v in ground.items() if key[1] == "g" for g in v]
            if any(near(g, e) < 6.0 for e in (ln[0], ln[-1]) for g in gl if len(g) > 1) or any(
                    near(v[1], e) < 6.0 for q, v in pool.items() if q != comp[0] and len(v[1]) > 1 for e in (ln[0], ln[-1])):
                return out
            cr = roads._crossings([ln], gl)
            if not cr:
                return out
            depth = self._depth([ln]) if roads.bridge_profile_mode() == "curve" else None
            names = self.__dict__.get("_gcls", {})
            z = np.asarray(out[0], np.float64)
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
            up = 0.0
            for c, zr, g in zip(cr, self._ground(np.array([c[2] for c in cr])), roads.fast_crossing_ground([ln], gl)):
                if names.get(keys[g]) in ("motorway", "trunk", "primary"):
                    up = max(up, float(zr) + float(roads.crossing_clear(depth, names[keys[g]])) - float(dnp.interp(c[1], s, z)))
            if 0.3 < up < 12.0:
                return [z + up]
        except Exception as e:
            grading._caught(e)
            log.warning("smoothroads: a bridge without roads: %s: %s", type(e).__name__, e)
        return out
    cls._solve = _solve
    return True


# ---- 8. the carriageways' solver -------------------------------------------------------------------------------------------

UNITS = (10.0, 3.0, 30.0, 100.0, 0.3)   # heights in these units, one after another (the same problem: the answer is scaled back)


RAMP_M = 800.0                          # m: a road between two joints this short may go by the ordinary rules
GIVE_M = 0.8, 1.6, 2.4  # m the bridges in each other's way are built lower, all alike, before any gives up more
NEXT_M = 12.0           # m between bridges side by side, built lower together
EASED_M = 2.5                           # m: ... with more than this missing over what it must clear (7.6 m from road to road)
ROOM_STEPS = 5                          # how finely what a ramp has room for is found
SHARE_EACH = 12                         # bridges with less room than they need, each given all there is: more of them, as much to all
ROOM_TOL_M = 0.3                        # m: a street's own ramp this much higher asks no other solve
UNDER_RUN_M = 40.0                      # m: a bridge under another one is as high there as over a road this near, lower further on
JOINT_RUN = 0.04                        # the way down from what a bridge must clear to its joint with another one
GROUND_RUN = 0.06       # ... and a road on the ground, to a bridge
GROUND_UP_M = 2.5       # m a joint on the ground is raised for that at most
JOINT_ROUNDS = 6                        # bridges one after another that is followed over
WORK_X = 4                              # times Earth's limit of the work for one region
FITS_M = 1e-6           # m: heights that keep a chain's limits to this keep them
FOUND = 2               # the last heights found of a chain that are tried again
NEXT_ROUNDS = 2         # joints from those that changed to those solved with them, at the most ...
NEXT_SHARE = 0.6        # ... and the share of all of them past which these are asked at once


def _solver():
    import numpy as np
    import carriageways as cw
    kernel = cw.solve
    # (Earth keeps back 150 rounds for a solve that takes 6 to 20: with the roads its bridges go on to, the middle of Tokyo wanted 3.3
    # million, was left without an answer, and all that read it was made again and again)
    cw.REGION_WORK_LIMIT = getattr(cw, "REGION_WORK_LIMIT", 0) * WORK_X
    rounding = ("InsufficientProgress", "NumericalError", "MaxIterations")
    told, held = OrderedDict(), threading.Lock()

    def real(chains, couplings, *a, diagnostics, **k):
        """Earth's solve, asked once: the regions of neighbouring cells overlap, in the middle of Tokyo three questions of four were the same"""
        h = hashlib.blake2b(digest_size=16)
        for c in chains:
            rows = "t", "w", "lo", "hi"
            h.update(repr((len(c["t"]), sorted((n, v) for n, v in c.items() if n not in rows))).encode())
            for b in rows:
                h.update(b"-" if c.get(b) is None else np.asarray(c[b], np.float64).tobytes())
        h.update(repr(([(*map(int, c[:4]), str(c[4]), float(c[5])) for c in couplings], a, sorted(q for q in k.items() if q[0] != "deadline"))).encode())
        key = h.digest()
        with held:
            got = told.get(key)
            if got is not None:
                told.move_to_end(key)
        if got is None:
            info = {}
            try:
                got = kernel(chains, couplings, *a, diagnostics=info, **k), info
            except cw.SolveFailure as e:
                got = e.args, info
            with held:
                told[key] = got
                while len(told) > TOLD:
                    told.popitem(last=False)
        diagnostics.update(got[1])
        if isinstance(got[0], tuple):
            raise cw.SolveFailure(*got[0])
        return got[0]

    def groups(n, couplings):
        """[(chains, their couplings by their numbers there)]: what hangs together of n chains"""
        up = list(range(n))

        def top(i):
            while up[i] != i:
                up[i] = i = up[up[i]]
            return i
        for c in couplings:
            up[top(c[0])] = top(c[2])
        own, by = {}, {}
        for i in range(n):
            own.setdefault(top(i), []).append(i)
        for c in couplings:
            by.setdefault(top(c[0]), []).append(c)
        for t, ns in own.items():
            at = {i: m for m, i in enumerate(ns)}
            yield ns, [(at[c[0]], c[1], at[c[2]], *c[3:]) for c in by.get(t, ())]

    class Unsure(Exception):
        """the solver has no answer where heights were found that keep every limit (it stops on rounding)"""

    def asked(mine, cp):
        """what tells one question about a group of chains from another"""
        return tuple((id(c["t"]), id(c.get("w")), *(None if c.get(b) is None else hash(np.asarray(c[b], np.float64).tobytes())
                                                    for b in ("lo", "hi"))) for c in mine), tuple(cp)

    def exact(chains, couplings, info, a=(), k={}):
        """the solve, each group of chains that hang together by itself and once: most questions about a region change one of them, and
        a big interchange was solved whole a thousand times"""
        memo, out, most = _who.__dict__.get("answers"), [None] * len(chains), 0
        info.clear()
        for ns, cp in groups(len(chains), couplings):
            mine = [chains[n] for n in ns]
            key = asked(mine, cp)
            got = None if memo is None else memo.get(key)
            if got is None:
                one = {}
                try:
                    got = in_units(mine, cp, one, a, k), one, mine
                    found(mine, got[0])
                except cw.SolveFailure as e:
                    if (_who.__dict__.get("told") or {}).get(key):
                        raise Unsure from e
                    got = e.with_traceback(None), one, mine
                if memo is not None:
                    memo[key] = got
            info.update(got[1])
            if isinstance(got[0], cw.SolveFailure):
                raise cw.SolveFailure(*got[0].args)
            most = max(most, got[1].get("rounds", 0))
            for n, z in zip(ns, got[0]):
                out[n] = np.array(z, np.float64)
        info["rounds"] = most
        return out

    def in_units(chains, couplings, info, a, k):
        """the solve, in other units where it stops on rounding"""
        err = None
        for u in (1.0, *UNITS):
            q = chains if u == 1.0 else [
                dict(c, t=np.asarray(c["t"]) * u, grade=c["grade"] * u, K=c["K"] / u,
                     **{b: np.asarray(c[b]) * u for b in ("lo", "hi") if c.get(b) is not None}) for c in chains]
            info.clear()
            try:
                z = real(q, couplings if u == 1.0 else [(*c[:5], c[5] * u) for c in couplings], *a, diagnostics=info, **k)
                return z if u == 1.0 else [v / u for v in z]
            except cw.SolveFailure as e:
                err = err or e
                if info.get("status") not in rounding:
                    break
        raise err

    def floored(c):
        """the chain with its long decks kept over the ground (9), where nothing holds them to a height"""
        floor = getattr(c.get("w"), "floor", None)
        if floor is None or len(floor) != len(c["t"]):
            return c
        lo = np.full(len(floor), -np.inf) if c.get("lo") is None else np.asarray(c["lo"], np.float64)
        hi = np.full(len(floor), np.inf) if c.get("hi") is None else np.asarray(c["hi"], np.float64)
        return dict(c, lo=np.where(floor < hi, np.maximum(lo, floor), lo))

    def settled(c):
        """the chain with one height where it was given two (a slip road held to two roads, or to one and over a street): the one
        nearer the ground. Earth left the whole region unsolved"""
        if c.get("lo") is None or c.get("hi") is None:
            return c
        t, lo, hi = (np.array(c[b], np.float64) for b in ("t", "lo", "hi"))
        m = lo > hi
        if not m.any():
            return c
        v = np.where(np.abs(lo - t) < np.abs(hi - t), lo, hi)
        return dict(c, lo=np.where(m, v, lo), hi=np.where(m, v, hi))

    def loose(c):
        """the chain with nothing to clear, its fixed ends kept"""
        n = len(c["t"])
        lo = np.full(n, -np.inf) if c.get("lo") is None else np.array(c["lo"], np.float64)
        hi = np.full(n, np.inf) if c.get("hi") is None else np.array(c["hi"], np.float64)
        free = hi - lo > 1e-6
        return dict(c, lo=np.where(free, -np.inf, lo), hi=np.where(free, np.inf, hi))

    def found(mine, zs):
        """keeps the heights of chains that were found together, the last few of each"""
        for c, z in zip(mine, zs) if _who.__dict__.get("heights") is not None else ():
            _who.heights.setdefault(id(c["t"]), (c["t"], deque(maxlen=FOUND)))[1].appendleft(np.asarray(z, np.float64))

    def bounds(c):
        """(lo, hi) of a chain as arrays"""
        return (np.full(len(c["t"]), v) if c.get(b) is None else np.asarray(c[b], np.float64) for b, v in (("lo", -np.inf), ("hi", np.inf)))

    def tells(mine, cp):
        """whether a group of chains has an answer, as far as that is seen without solving it: where heights found before still fit, or
        do with those chains that changed and the next ones solved anew between the others as they lie, it has one; where these have none
        by themselves, all of them have none. None: only the solver can tell"""
        had = _who.__dict__.get("heights")
        if not had:
            return None
        zs, free = [], set()
        for n, c in enumerate(mine):
            lo, hi = bounds(c)
            all_ = had.get(id(c["t"]), (None, ()))[1]
            z = next((z for z in all_ if (z >= lo - FITS_M).all() and (z <= hi + FITS_M).all()), None)
            if z is None:
                free.add(n)
            zs.append(z)
        by = {}
        for a, i, b, j, kind, v in cp:
            by.setdefault(a, set()).add(b)
            by.setdefault(b, set()).add(a)
            if zs[a] is not None and zs[b] is not None:
                gap = zs[a][i] - zs[b][j] - v
                if gap < -FITS_M or kind == "eq" and gap > FITS_M:
                    free |= {a, b}
        size, most = [len(c["t"]) for c in mine], NEXT_SHARE * sum(len(c["t"]) for c in mine)
        for _ in range(NEXT_ROUNDS if free else 0):
            free |= {m for n in free for m in by.get(n, ())}
            if sum(size[n] for n in free) > most:
                return None
            ns = sorted(free)
            at, own, tied = {n: m for m, n in enumerate(ns)}, [], {}
            for a, i, b, j, kind, v in cp:
                if a in at and b in at:
                    own.append((at[a], i, at[b], j, kind, v))
                elif a in at:
                    tied.setdefault(a, []).append((i, zs[b][j] + v, True, kind == "eq"))
                elif b in at:
                    tied.setdefault(b, []).append((j, zs[a][i] - v, kind == "eq", True))
            some = [mine[n] for n in ns]
            held = []
            for n, c in zip(ns, some):
                lo, hi = map(np.array, bounds(c))
                for i, z, up, down in tied.get(n, ()):
                    lo[i] = max(lo[i], z) if up else lo[i]
                    hi[i] = min(hi[i], z) if down else hi[i]
                held.append(dict(c, lo=lo, hi=np.where((lo > hi) & (lo < hi + FITS_M), lo, hi)))
            for q in (held, some):
                info = {}
                try:
                    got = real(q, own, diagnostics=info)
                except cw.SolveFailure:
                    if q is some and info.get("infeasible"):
                        return False
                else:
                    if q is held:
                        for n, z in zip(ns, got):
                            zs[n] = z
                        found(mine, zs)
                        return True
        return None if free else True

    def fails(chains, couplings=()):
        """have the chains no answer together? Most of what is asked about a region is only this, and of chains few of which changed
        since the last time (tells): in the middle of Tokyo two of three seconds the solver took went into heights nobody used"""
        said, left = _who.__dict__.get("told"), []
        for ns, cp in groups(len(chains), couplings) if said is not None else ():
            mine = [chains[n] for n in ns]
            key = asked(mine, cp)
            got = _who.answers.get(key)
            if got is None and key not in said:
                said[key] = tells(mine, cp)
            yes = said[key] if got is None else not isinstance(got[0], cw.SolveFailure)
            if yes is False:
                return True
            if yes is None:
                left.append((mine, cp))
        for mine, cp in left if said is not None else ((chains, couplings),):
            try:
                exact(mine, cp, {})
            except cw.SolveFailure:
                return True
        return False

    def eased(c):
        """the chain with each thing it must clear cleared as far as its length lets it, its fixed ends kept; None: not even those"""
        cur = loose(c)
        try:
            z = exact([cur], (), {})[0]
        except cw.SolveFailure:
            return None
        lo, hi = (np.full(len(z), v) if c.get(b) is None else np.array(c[b], np.float64) for b, v in (("lo", -np.inf), ("hi", np.inf)))
        held = (np.isfinite(lo) | np.isfinite(hi)) & (hi - lo > 1e-6)
        e = np.flatnonzero(np.diff(np.r_[0, held.astype(int), 0]))

        def short(g):
            return float(max((lo[g] - z[g]).max(), (z[g] - hi[g]).max(), 0.0))

        def tried(q, g, m):             # (g cleared by m of what it lacks)
            low, high = np.array(q["lo"]), np.array(q["hi"])
            low[g] = np.where(lo[g] > z[g], z[g] + m * np.maximum(lo[g] - z[g], 0.0), lo[g])
            high[g] = np.where(hi[g] < z[g], z[g] + m * np.minimum(hi[g] - z[g], 0.0), hi[g])
            return dict(q, lo=low, hi=high)
        for g in sorted((slice(a, b) for a, b in zip(e[::2], e[1::2])), key=lambda g: (short(g), g.start)):
            q, a, b = tried(cur, g, 1.0), 0.0, 1.0
            if fails([q]):
                for _ in range(ROOM_STEPS):
                    m = (a + b) / 2
                    a, b = (a, m) if fails([tried(cur, g, m)]) else (m, b)
                q = tried(cur, g, a)
            cur = q
        return cur

    def lacks(c, z):
        """m: the most that heights z are short of what the chain must clear, its fixed ends aside"""
        lo, hi = (np.full(len(z), v) if c.get(b) is None else np.asarray(c[b], np.float64) for b, v in (("lo", -np.inf), ("hi", np.inf)))
        free = hi - lo > 1e-6
        return float(np.where(free, np.maximum(lo - z, z - hi), 0.0).max())

    def known(chains):
        """the chains with all that is known of them (9, 11): Earth makes a chain that is all bridge new weights. And with the
        motorways under their bridges that are solved after them, as the streets are: Earth solves an interchange level by level, a
        road with the highest bridge it leads onto, so a lower bridge lay near the ground and the motorway under it was dug 7 m down
        to pass (48.9009, 2.3588)"""
        every = getattr(_who, "chains", None)
        if not every:
            return chains
        out = []
        for c in chains:
            w = c["w"]
            if getattr(w, "xy", None) is None:
                w = next((had for had in every if len(had) == len(c["t"]) and had.br.sum() > len(had) - 2 and
                          _same(bare(had), c["t"])), w)
            out.append(w)
        now = {id(w.xy) for w in out if getattr(w, "xy", None) is not None} | set(_who.solved or ())
        res = []
        for c, w in zip(chains, out):
            if getattr(w, "xy", None) is not None:
                v = np.array(c["w"], np.float64).view(type(w))
                v.floor, v.xy, v.br, v.level = w.floor, w.xy, w.br, w.level
                t = np.array(c["t"], np.float64)
                for at in (0, len(w) - 1):
                    if stops(w, at, every) and (not w.br[at] or bored(w, at)):
                        v[at], t[at] = max(v[at], OPEN_END_W), bare(w)[at] if w.br[at] else t[at]
                v.streets = [*(w.streets or ()), *(r for o, r in below(w, every) if id(o.xy) not in now), *joints(w, every, now), *aloft(w, out)]
                c = dict(c, t=t, w=v, grade=steepest(c, w))
            res.append(c)
        return res

    def stops(w, at, every):
        """does no motorway or trunk road go on from the end of chain w on the ground: there it meets the streets"""
        memo = _who.table.setdefault("stops", {})
        if (id(w.xy), at) not in memo:
            e, d = w.xy[at], way_in(w.xy, at)
            memo[id(w.xy), at] = not any(o.xy is not w.xy and leads_on(o.xy, e, d) for o in round_about(every, e - 3.0, e + 3.0))
        return memo[id(w.xy), at]

    def steepest(c, w):
        """the grade a chain may have: its class's, or that of the ground it climbs. Held to its 5 % a motorway that climbs 7 went 14 m
        under the hill at its upper end (42.4824, 13.6039). Coarse heights do not show the road's own bed: what a new one cuts through
        is a hill in them, and its class's grade holds"""
        t, k = np.asarray(c["t"], np.float64), int(STEEP_RUN_M / cw.STEP_M)
        if len(t) <= k:
            return c["grade"]
        up = np.abs(t[k:] - t[:-k]).max() / k if (~w.br).sum() > 1 else abs(t[-1] - t[0]) / (len(t) - 1)
        up = min(STEEP_OVER * float(up) / cw.STEP_M, STEEP_MOST[c["grade"] > cw.LIMITS["motorway"][0]])
        if up <= c["grade"]:
            return c["grade"]
        pl, e = _who.region[0], w.xy[len(w.xy) // 2][None]
        la, lo, _ = pl.frame.enu_to_geodetic(e[:, 0], e[:, 1], 0.0)
        return c["grade"] if pl._coarse_ll(np.stack([np.asarray(lo), np.asarray(la)], axis=1)) else up

    def bored(w, at):
        """does a tunnel begin where chain w ends: a viaduct held by nothing there passed 9 m over the mouth (43.8856, 8.0092)"""
        memo = _who.table.setdefault("bored", {})
        if (id(w.xy), at) not in memo:
            e = w.xy[at]
            memo[id(w.xy), at] = any(dnp.hypot(*(ln[t] - e)) <= cw.COUPLE_M for line, mapped in _bores(_who.region[0], e - 3.0, e + 3.0)
                                     for ln in (line, *mapped) for t in (0, -1))
        return memo[id(w.xy), at]

    def way_in(xy, at):
        """the direction of a chain's first metres from its end at"""
        k = min(max(int(TURN_M / cw.STEP_M), 1), len(xy) - 1)
        v = xy[k] - xy[0] if at == 0 else xy[-1 - k] - xy[-1]
        return v / max(float(dnp.hypot(*v)), 1e-9)

    def leads_on(xy, e, d):
        """does the road along xy take on at e one that comes from there in the direction d"""
        for at in (0, len(xy) - 1):
            if dnp.hypot(*(xy[at] - e)) <= cw.COUPLE_M:
                return float(dnp.dot(way_in(xy, at), d)) <= TURN_COS
        return float(dnp.hypot(*(xy - e).T).min()) <= dmath.hypot(cw.COUPLE_M, cw.STEP_M / 2)

    def joints(w, every, now):
        """the rows that keep an end of chain w, a bridge from which others go on that are solved after it, as high as those need it for
        what is under them. And one on the ground as far up as a bridge soon after it needs its road to begin: a slip road's end was
        fixed 6 m under a bridge 40 m on (40.3802, -3.6852), a hump there and the bridge low over the motorway"""
        memo = _who.table.setdefault("joints", {})
        if frozenset(now) not in memo:
            late = [o for o in every if id(o.xy) not in now]
            tips = np.array([o.xy[[0, -1]] for o in late]).reshape(-1, 2)
            deck = np.array([o.br[[0, -1]] for o in late], bool).ravel()
            far = np.array([(len(o) - 1) * cw.STEP_M for o in late]) * JOINT_RUN
            least, from_ = np.full(len(tips), -np.inf), np.full(len(tips), -np.inf)
            for n, o in enumerate(late):
                for r in [*(o.streets or ()), *(r for _o, r in below(o, every))]:
                    if len(r["at"]):
                        for t, e, m in ((0, 0, r["at"].min()), (1, len(o) - 1, r["at"].max())):
                            top, d = r["z"] + r["clear"], abs(e - m) * cw.STEP_M
                            least[2 * n + t] = max(least[2 * n + t], top - d * JOINT_RUN)
                            from_[2 * n + t] = max(from_[2 * n + t], top - max(d * GROUND_RUN, float(lies(o)[m] - bare(o)[e])))
            for _ in range(JOINT_ROUNDS if len(late) else 0):
                more = np.maximum(least, least.reshape(-1, 2)[:, ::-1].ravel() - np.repeat(far, 2))
                more = np.array([max(more[deck & (dnp.hypot(*(tips - e).T) <= cw.COUPLE_M)], default=v) if d else v
                                 for e, d, v in zip(tips, deck, more)])
                if (more <= least + 0.01).all():
                    break
                least = more
            memo[frozenset(now)] = tips, deck, np.where(deck, least, from_)
        tips, deck, least = memo[frozenset(now)]
        out = []
        for at in (0, len(w) - 1) if len(tips) else ():
            z = max(least[(deck == bool(w.br[at])) & (dnp.hypot(*(tips - w.xy[at]).T) <= cw.COUPLE_M)], default=-np.inf)
            if not w.br[at]:
                z = min(z, bare(w)[at] + GROUND_UP_M)
            if z > bare(w)[at]:
                out.append(dict(at=np.array([at]), z=float(z), clear=0.0, ends=[]))
        return out

    def aloft(w, chains):
        """the rows that keep an end of chain w where bridges meet over the road right under it, one not solved with it"""
        import crossings as xs
        out = []
        for xy, at, under, m in _who.table.get("aloft", ()):
            if xy is w.xy and not any(getattr(o, "xy", None) is under for o in chains):
                had = (getattr(_who, "solved", None) or {}).get(id(under))
                z = float(had[1][m]) if had is not None else xs.trusted_under(under[m], xs.dir_at(under, under[m]), 8.0, _who.region[0]._z_raw)
                if z is not None and math.isfinite(z):
                    out.append(dict(at=np.array([at]), z=float(z), clear=clear_of(w, at), ends=[]))
        return out

    def hung(chains):
        """as aloft's, over the roads solved with them: the couplings of the two"""
        by = {id(c["w"].xy): n for n, c in enumerate(chains) if getattr(c["w"], "xy", None) is not None}
        return [(by[id(xy)], at, by[id(under)], m, "ge", clear_of(chains[by[id(xy)]]["w"], at))
                for xy, at, under, m in (getattr(_who, "table", None) or {}).get("aloft", ()) if id(xy) in by and id(under) in by]

    def level(couplings, chains):
        """the couplings, those of two roads that cross on the ground (_cw_cluster_solve) only if every bridge has its room with them"""
        by = {id(c["w"].xy): n for n, c in enumerate(chains) if getattr(c.get("w"), "xy", None) is not None}
        flat = {(by.get(id(a)), i, by.get(id(b)), j) for a, i, b, j in (getattr(_who, "table", None) or {}).get("flats", ())}
        rest = [c for c in couplings if tuple(c[:4]) not in flat]
        if len(rest) < len(couplings) and fails([over(c, u) for c, u in zip(chains, raised(chains))],
                                                [*couplings, *onward(chains, ONWARD_LESS[0])]):
            return rest
        return couplings

    def onward(chains, less):
        """the couplings that keep an end of a bridge high enough over another one solved with it for the bridge that goes on from there
        over that one and is solved after them, by less m less: a slip road of the fifth storey began at the height of the motorway on
        the fourth, 52 m before it, and passed 1 m over it (35.6813, 139.7858)"""
        here = [(n, c["w"]) for n, c in enumerate(chains) if getattr(c["w"], "xy", None) is not None]
        now = {id(w.xy) for _n, w in here} | set(getattr(_who, "solved", None) or ())
        late = [o for o in getattr(_who, "chains", None) or () if id(o.xy) not in now and o.br[[0, -1]].any()]
        if not late or not here:
            return []
        tips, out = np.array([o.xy[[0, -1]] for o in late]), []
        for n, w in here:
            for at in (0, len(w.xy) - 1):
                for i, t in zip(*np.nonzero(dnp.hypot(*np.moveaxis(tips - w.xy[at], 2, 0)) <= cw.COUPLE_M)) if w.br[at] else ():
                    o, e = late[i], t * (len(late[i].xy) - 1)
                    out += [(n, at, k, m, "ge", clear - abs(e - j) * cw.STEP_M * JOINT_RUN - less) for k, p in here if k != n and o.br[e]
                            for j, m, clear in passes(o, p) if abs(e - j) * cw.STEP_M < ONWARD_M]
        return out

    def passes(o, p):
        """[(sample of chain o, that of chain p, m from the one road to the other)] where a bridge of o runs over one of p"""
        import grading
        import roads
        memo = _who.table.setdefault("passes", {})
        if (id(o.xy), id(p.xy)) not in memo:
            out = memo[id(o.xy), id(p.xy)] = []
            e = np.flatnonzero(np.diff(np.r_[0, o.br.astype(int), 0]))
            for ln in (o.xy[a:b] for a, b in zip(e[::2], e[1::2]) if b - a > 1):
                for _p, _s, pt in roads._crossings_by([ln], [p.xy])[0]:
                    q = np.asarray(pt, np.float64)[:2]
                    j, m = (int(np.argmin(dnp.hypot(*(x.xy - q).T))) for x in (o, p))
                    if p.br[m] and o.level[j] > p.level[m] and dnp.hypot(*(o.xy[[0, -1]] - q).T).min() > 2.0:
                        out.append((j, m, grading.CW_HEADROOM_M + roads.deck_depth(roads.geom_span([ln])) + grading.ROAD_LIFT))
        return memo[id(o.xy), id(p.xy)]

    def clear_of(w, at):
        """m from a motorway up to the top of the bridge of chain w at its end at"""
        import grading
        import roads
        on = np.flatnonzero(~w.br)
        ln = w.xy[:(on[0] if len(on) else len(w))] if at == 0 else w.xy[(on[-1] + 1 if len(on) else 0):]
        return grading.CW_HEADROOM_M + roads.deck_depth(roads.geom_span([ln if len(ln) > 1 else w.xy])) + grading.ROAD_LIFT

    def bare(w):
        """the bare ground along a chain"""
        memo = _who.table.setdefault("bare", {})
        if id(w.xy) not in memo:
            memo[id(w.xy)] = _who.region[0]._z_raw(w.xy)
        return memo[id(w.xy)]

    def lies(w):
        """about how high a chain lies at each of its bridges' points: as the ground before and past the bridge. Under another bridge the
        elevation has that one (40.3805, -3.6894: 7 m)"""
        memo = _who.table.setdefault("lies", {})
        if id(w.xy) not in memo:
            z, n = bare(w), max(int(round(BESIDE_DECK_M / cw.STEP_M)), 1)
            on = np.flatnonzero(np.asarray(w, np.float64) > 0.5)
            memo[id(w.xy)] = dnp.interp(np.arange(len(z)), on, z[on]) if len(on) else np.array(
                [z[max(i - n, 0):i + n + 1].min() for i in range(len(z))])
        return memo[id(w.xy)]

    def corners(lines):
        """(n, 4) the low and the high corner of each chain's line, looked at once a region"""
        table = getattr(_who, "table", None)
        had = {} if table is None else table.setdefault("corners", {})
        for xy in lines:
            if id(xy) not in had:
                had[id(xy)] = [*xy.min(0).tolist(), *xy.max(0).tolist()]
        return np.array([had[id(xy)] for xy in lines], np.float64).reshape(-1, 4)

    def round_about(every, lo, hi):
        """the chains whose box touches the box lo-hi, in their order"""
        had = _who.table.get("boxes")
        if had is None or had[0] is not every or len(had[1]) != len(every):
            had = _who.table["boxes"] = every, corners([o.xy for o in every])
        on = ((had[1][:, :2] <= hi) & (had[1][:, 2:] >= lo)).all(1)
        return [every[n] for n in np.flatnonzero(on) if len(every[n].xy) > 1]

    def below(w, every):
        """[(another chain, a row as _streets_under's)] where the bridges of chain w pass over another motorway or slip road"""
        import crossings as xs
        import grading
        import roads
        memo = _who.table.setdefault("below", {})
        if id(w.xy) in memo:
            return memo[id(w.xy)]
        out = memo[id(w.xy)] = []
        e = np.flatnonzero(np.diff(np.r_[0, w.br.astype(int), 0]))
        for a, b in zip(e[::2], e[1::2]):
            ln = w.xy[a:b]
            if len(ln) < 3:
                continue
            near = [o for o in round_about(every, ln.min(0), ln.max(0)) if o is not w]
            clear = grading.CW_HEADROOM_M + roads.deck_depth(roads.geom_span([ln])) + grading.ROAD_LIFT
            for o, hits in zip(near, roads._crossings_by([ln], [o.xy for o in near])):
                for _p, _arc_, pt in hits:
                    q = np.asarray(pt, np.float64)[:2]
                    n, m = (int(np.argmin(dnp.hypot(*(x.xy - q).T))) for x in (w, o))
                    if o.level[m] >= w.level[n] or min(
                            dnp.hypot(*(o.xy[[0, -1]] - q).T).min(), dnp.hypot(*(ln[[0, -1]] - q).T).min()) < 2.0:
                        continue
                    if o.br[m]:         # (a bridge too: over what is under it, coming down from there)
                        z = float(lies(o)[m])
                        for r in [*(o.streets or ()), *(r for _o, r in below(o, every))]:
                            k = int(r["at"][np.abs(r["at"] - m).argmin()]) if len(r["at"]) else -1
                            if k >= 0 and o.br[min(k, m):max(k, m) + 1].all():
                                z = max(z, r["z"] + r["clear"] - JOINT_RUN * max(abs(k - m) * cw.STEP_M - UNDER_RUN_M, 0.0))
                    else:
                        z = xs.trusted_under(q, xs.dir_at(o.xy, q), 8.0, _who.region[0]._z_raw)
                        z = float(bare(o)[m]) if z is None else z
                    if np.isfinite(z):
                        d = dnp.hypot(*(ln - q).T)
                        out.append((o, dict(at=a + np.flatnonzero(d <= max(float(d.min()), STREET_HALF_M)), z=float(z), clear=clear, ends=[])))
        return out

    def _same(a, b):
        on = np.isfinite(a)
        return bool(on.any()) and float(np.abs(a - np.asarray(b, np.float64))[on].max()) < 0.01

    def over(c, ups):
        """the chain with its bridges over the streets under them (11), those raised by ups"""
        rows = getattr(c.get("w"), "streets", None)
        if not rows or not ups:
            return c
        lo = np.full(len(c["t"]), -np.inf) if c.get("lo") is None else np.array(c["lo"], np.float64)
        hi = np.inf if c.get("hi") is None else np.asarray(c["hi"], np.float64)
        for r, u in zip(rows, ups):
            lo[r["at"]] = np.maximum(lo[r["at"]], r["z"] + r["clear"] + u)
        return dict(c, lo=np.where(lo > hi, np.maximum(hi, -np.inf if c.get("lo") is None else c["lo"]), lo))

    def raised(chains, zs=()):
        """per chain how much higher than their bare ground its streets lie: on their ramps to the bridges solved already"""
        done, rows = {}, [getattr(c.get("w"), "streets", None) or () for c in chains]
        for xy, z, br in (*(getattr(_who, "solved", None) or {}).values(),
                          *((c["w"].xy, z, c["w"].br) for c, z in zip(chains, zs) if getattr(c["w"], "xy", None) is not None)):
            done.setdefault(id(xy), (xy, []))[1].append((z, br))
        on = leads([r for rs in rows for r in rs if r["ends"]], [xy for xy, _z in done.values()])
        return [[_street_up(r, on.get(id(r), ()), done) for r in rs] for rs in rows]

    def leads(rows, lines):
        """{id of a street's row: [(one of its ends, id of a chain's line, the point of it that end lies on)]}: of all the streets and
        chains of a region at once, the same are asked for at each step of its solve"""
        table = getattr(_who, "table", None)
        had = None if table is None else table.get("leads")
        if had is None or any(id(r) not in had[1] for r in rows) or any(id(xy) not in had[2] for xy in lines):
            every = getattr(_who, "chains", None) or ()
            rows = {id(r): r for r in (*(r for w in every for r in w.streets or () if r["ends"]), *(had[1].values() if had else ()), *rows)}
            lines = {id(xy): xy for xy in (*(w.xy for w in every), *(had[2].values() if had else ()), *lines)}
            whose, at = [(k, n) for k, r in rows.items() for n in range(len(r["ends"]))], list(lines)
            had = {}, rows, lines
            for n, m, j in _lie_on(np.array([e for r in rows.values() for e, _m, _g in r["ends"]]).reshape(-1, 2), list(lines.values()), 3.0):
                had[0].setdefault(whose[n][0], []).append((whose[n][1], at[m], j))
            if table is not None:
                table["leads"] = had
        return had[0]

    def with_streets(base, couplings, info, a, k):
        """(the region with its bridges over the streets, its answer or None)"""
        ups, z, ch = raised(base), None, base
        for _ in range(3):
            ch = [over(c, u) for c, u in zip(base, ups)]
            try:
                z = exact(ch, couplings, info, a, k)
            except cw.SolveFailure:
                if not info.get("infeasible"):
                    raise
                ch = [c if c is q or not fails([c]) else eased(c) or q for c, q in zip(ch, base)]
                try:
                    z = exact(ch, couplings, info, a, k)
                except cw.SolveFailure:
                    if fails(base, couplings):
                        return ch, None
                    # (each of them alone has room, not all of them together: the fewest of the shortest stay lower)
                    ch = shared(fewest(base, ch, couplings), ch, couplings)
                    z = exact(ch, couplings, info, a, k)
            more = raised(base, z)
            if max((abs(p - q) for u, v in zip(ups, more) for p, q in zip(u, v)), default=0.0) < ROOM_TOL_M:
                break
            ups = more
        return ch, z

    def least(them, bad):
        """them without those not needed for bad(them) to stay false, the last of them first, halves at once: in the middle of Tokyo a
        look at each took a minute"""
        out, todo = set(them), [list(them)]
        while todo:
            some = todo.pop()
            if not bad(out - set(some)):
                out -= set(some)
            elif len(some) > 1:
                todo += [some[:len(some) // 2], some[len(some) // 2:]]
        return out

    def fewest(base, ch, couplings):
        order = sorted((n for n, c in enumerate(ch) if c is not base[n]), key=lambda n: (len(ch[n]["t"]), n))

        def left(out):
            return [base[n] if n in out else c for n, c in enumerate(ch)]
        some, all_ = 0, len(order)
        while some < all_:
            m = (some + all_) // 2
            some, all_ = (m + 1, all_) if fails(left(set(order[:m])), couplings) else (some, m)
        return left(least(order[:some], lambda out: fails(left(out), couplings)))

    def shared(ch, full, couplings):
        """the chains with those left lower (not as in full) as high over what is under them as the others leave room for: a bridge with
        2 m less than it should have, not one on the street"""
        low = [n for n, c in enumerate(ch) if c is not full[n]]
        if not low:
            return ch
        z = exact(ch, couplings, {})

        def up(m):
            out = list(ch)
            for n in low:
                lo = np.asarray(full[n]["lo"], np.float64)
                had = np.full(len(lo), -np.inf) if ch[n].get("lo") is None else np.asarray(ch[n]["lo"], np.float64)
                out[n] = dict(ch[n], lo=np.where((lo > had) & (lo > z[n]), z[n] + m.get(n, 0.0) * np.maximum(lo - z[n], 0.0), had))
            return out

        def most(ns, m):
            a, b = 0.0, 1.0
            for _ in range(ROOM_STEPS):
                v = (a + b) / 2
                a, b = (a, v) if fails(up({**m, **dict.fromkeys(ns, v)}), couplings) else (v, b)
            return {**m, **dict.fromkeys(ns, a)}
        m = most(low, {})
        for n in low if len(low) <= SHARE_EACH else ():
            m = {**m, **{n: max(m[n], most([n], m)[n])}}
        return up(m)

    def apart(cp, part):
        """the couplings with the clearance of the pairs part (upper, lower) cut to that share of it, those left with none out"""
        out = []
        for c in cp:
            m = part.get((c[0], c[2]), 1.0) if c[4] == "ge" else 1.0
            if m > 0.0:
                out.append(c if m >= 1.0 else (*c[:5], c[5] * m))
        return out

    def parted(ch, cp):
        """the couplings with each clearance the region has no room for cut to what it has: one road over another right past their fork.
        Those two part as far as they can, the one above up and the one below down, the others keep theirs"""
        pairs = sorted({(c[0], c[2]) for c in cp if c[4] == "ge" and c[0] != c[2]})
        part = {p: room(p, ch, cp) for p in pairs}
        order = sorted(pairs, key=lambda p: (part[p], p))

        def less(n):
            return {**part, **dict.fromkeys(order[:n], 0.0)}
        some, all_ = 0, len(order)
        while some < all_:
            m = (some + all_) // 2
            some, all_ = (m + 1, all_) if fails(ch, apart(cp, less(m))) else (some, m)
        now = less(some)
        for p in reversed(order[:some]):
            for f in (1.0, 0.75, 0.5, 0.25):
                q = {**now, p: part[p] * f}
                if part[p] and not fails(ch, apart(cp, q)):
                    now = q
                    break
        tight = {p: round(m, 2) for p, m in now.items() if m < 1.0}
        if tight:
            log.debug("smoothroads: roads with no room for a clearance between them, the share they get: %s", tight)
        return apart(cp, now)

    def room(p, ch, cp):
        """the share of the clearance between the two chains p that these two alone can keep"""
        two = [ch[p[0]], ch[p[1]]]
        mine = [c for c in cp if {c[0], c[2]} == set(p)]

        def no(m):
            return fails(two, [(int(c[0] != p[0]), c[1], int(c[2] != p[0]), *c[3:]) for c in apart(mine, {p: m})])
        if not no(1.0):
            return 1.0
        a, b = 0.0, 1.0
        for _ in range(ROOM_STEPS):
            m = (a + b) / 2
            a, b = (a, m) if no(m) else (m, b)
        return a

    def without(out, ch, cp):
        """the region with the chains out held to nothing"""
        return ([dict(c, lo=np.full(len(c["t"]), -np.inf), hi=np.full(len(c["t"]), np.inf)) if n in out else c
                 for n, c in enumerate(ch)], [c for c in cp if not {c[0], c[2]} & out])

    def lowered(c, m):
        """the chain with all it must clear m less high, not nearer the ground than its long decks lie"""
        lo, hi = (np.full(len(c["t"]), v) if c.get(b) is None else np.asarray(c[b], np.float64) for b, v in (("lo", -np.inf), ("hi", np.inf)))
        free = hi - lo > 1e-6
        if not (free & (np.isfinite(lo) | np.isfinite(hi))).any():
            return c
        floor = getattr(c.get("w"), "floor", None)
        low = np.maximum(lo - m, -np.inf if floor is None or len(floor) != len(lo) else np.minimum(floor, lo))
        return dict(c, lo=np.where(free, low, lo), hi=np.where(free, hi + m, hi))

    def alike(ch, cp):
        """(chains, couplings) of a region with no room for all its clearances: those in each other's way less high, all by the same and
        by as little as it takes, down to what a truck passes under, and the bridges beside them with them. One had all of its 7.7 m and
        the next 3.7 (40.3804, -3.6865). None: that is not enough"""
        pairs = sorted({(c[0], c[2]) for c in cp if c[4] == "ge"})

        def cut(out, m):
            return [(*c[:5], c[5] - m) if c[4] == "ge" and (c[0], c[2]) in out else c for c in cp]
        for m in GIVE_M:
            low, all_ = [lowered(c, m) for c in ch], cut(set(pairs), m)
            if not fails(low, all_):
                few = fewest(low, ch, all_)
                less = beside({n for n, c in enumerate(few) if c is not ch[n]}, ch)
                ch = [low[n] if n in less else c for n, c in enumerate(ch)]
                out = least(pairs, lambda out: fails(ch, cut(out, m)))
                by = {n: beside({n}, ch) for n in {q[0] for q in out}}
                return ch, cut({p for p in pairs if any(p[0] in by[q[0]] and (p[0] != q[0] or p == q) for q in out)}, m)
        return None

    def beside(some, chains):
        """some of the chains and those with a bridge beside a bridge of theirs"""
        decks = [None if getattr(c.get("w"), "xy", None) is None else c["w"].xy[c["w"].br] for c in chains]
        out = set(some)
        for n in some:
            if decks[n] is None or not len(decks[n]):
                continue
            lo, hi = decks[n].min(0) - NEXT_M, decks[n].max(0) + NEXT_M
            for m, q in enumerate(decks):
                if m not in out and q is not None:
                    q = q[((q >= lo) & (q <= hi)).all(1)]
                    if len(q) and dnp.hypot(*(q[:, None] - decks[n][None]).transpose(2, 0, 1)).min() < NEXT_M:
                        out.add(m)
        return out

    def in_the_way(ch, cp):
        """the chains a region has no answer with: of its shortest, slip roads, as few as it takes, those put back that fit after all"""
        order = sorted(range(len(ch)), key=lambda n: (len(ch[n]["t"]), n))
        some, all_ = 0, len(order)
        while some < all_:
            m = (some + all_) // 2
            some, all_ = (m + 1, all_) if fails(*without(set(order[:m]), ch, cp)) else (some, m)
        return least(order[:some], lambda out: fails(*without(out, ch, cp)))

    def solve(chains, couplings=(), *a, diagnostics=None, **k):
        was = [_who.__dict__.get(what) for what in ("answers", "heights", "told")]
        try:
            for quick in (True, False):
                _who.answers, _who.heights, _who.told = {}, {} if quick else None, {} if quick else None
                try:
                    return answer(chains, couplings, {} if diagnostics is None else diagnostics, a, k)
                except Unsure:          # (all over again then, each question to the solver)
                    log.debug("smoothroads: no answer from the solver where there is one")
        finally:
            _who.answers, _who.heights, _who.told = was

    def answer(chains, couplings, info, a, k):
        chains = [settled(floored(c)) for c in known(chains)]
        couplings = level([*couplings, *hung(chains)], chains)
        for less in ONWARD_LESS if getattr(_who, "table", None) is not None else ():
            more = onward(chains, less)
            if not more:
                break
            try:
                ch, z = with_streets(chains, [*couplings, *more], info, a, k)
            except cw.SolveFailure:
                continue
            if z is not None:
                learn(ch, z)
                return z
        z = None
        if any(getattr(c.get("w"), "streets", None) for c in chains):
            try:
                chains, z = with_streets(chains, couplings, info, a, k)
            except cw.SolveFailure as e:
                log.debug("smoothroads: the streets under a motorway's bridges: %s", e)
        try:
            z = exact(chains, couplings, info, a, k) if z is None else z
            learn(chains, z)
            return z
        except cw.SolveFailure:
            out = getattr(_who, "ordinary", None)
            if out is None or not info.get("infeasible"):
                raise
            bad = {n for n, c in enumerate(chains) if fails([c])}
            room_ = {n: eased(chains[n]) for n in bad}
            ch = [(room_[n] or loose(c)) if n in bad else c for n, c in enumerate(chains)]
            lost = {n for n in bad if fails([ch[n]])}       # (its two ends are too far apart in height for its length)
            ch, cp = without(lost, ch, list(couplings))
            if fails(ch, cp):           # (each has an answer alone, all together none)
                ch, cp = alike(ch, cp) or (ch, cp)
            ties = [c for c in cp if c[4] == "eq"]
            if fails(ch, ties):
                # (first what their bridges have to clear gives way, of the fewest of the shortest, as far as it must)
                low = [dict(c, lo=loose(c)["lo"]) for c in ch]
                if not fails(low, ties):
                    ch = shared(fewest(low, ch, ties), ch, ties)
            if fails(ch, ties):         # (ramps between fixed ends)
                more = in_the_way(ch, ties)
                lost, bad = lost | more, bad | more
                ch, cp = without(more, ch, cp)
            cp = parted(ch, cp)
            z = exact(ch, cp, info, a, k)
            # (a long bridge keeps the smooth line all the same: by the ordinary rules it follows the ground at its ends. And so does a
            # ramp that clears nearly all it must: by those it lay 2.5 m over a motorway for the want of 0.7 m)
            gone = {n for n in bad if n in lost or len(z[n]) * cw.STEP_M < RAMP_M and (room_.get(n) is None or lacks(chains[n], z[n]) > EASED_M)}
            out += [z[n] for n in gone]
            learn(*zip(*((c, v) for n, (c, v) in enumerate(zip(chains, z)) if n not in gone)))
            return z

    def learn(chains=(), zs=()):
        """the heights of solved chains, for those solved after them"""
        done = getattr(_who, "solved", None)
        for c, v in zip(chains, zs) if done is not None else ():
            if getattr(c["w"], "xy", None) is not None:
                done[id(c["w"].xy)] = c["w"].xy, v, c["w"].br
    cw.solve = solve


WIDE_MB = 800.0         # MB of the map a process that solves interchanges keeps decoded at most ...
WIDE_S = 600.0          # s ... of what it read this long ago or later
WIDE_PART = 0.27        # ... and no more of the memory Earth lets a process take before it empties it (3 GB on a PC with 32)
SOLVED_AT = [-1e9]      # s: when this process began its last one


def _wide():
    """An interchange goes with the roads its bridges go on to: in the middle of Tokyo that takes the map of 200 cells. Earth keeps a
    hundred of them decoded, so each was read and worked out up to five times over for one interchange, half of its time. A process that
    solves them keeps what it read in the last ten minutes, up to WIDE_MB. Nothing built depends on it"""
    import budget
    import mapdata
    cls = next(c for c in vars(mapdata).values() if isinstance(c, type) and "_remember" in vars(c))
    remember, lock, read = cls._remember, threading.Lock(), deque()

    class Size(float):
        """Earth's own MEM_MB, and .most where that is more"""
        most = 0.0

        def __mul__(self, by):
            return max(float(self), self.most) * by

    def _remember(self, k, entry):
        now = time.monotonic()
        with lock:
            read.append((now, entry[2] / 1e6))
            while now - read[0][0] > WIDE_S:
                read.popleft()
            size = mapdata.MEM_MB if isinstance(mapdata.MEM_MB, Size) else Size(mapdata.MEM_MB)
            most = min(WIDE_MB, budget.SHED_MB * WIDE_PART or WIDE_MB) if now - SOLVED_AT[0] <= WIDE_S else 0.0
            size.most = min(sum(mb for _t, mb in read), most)
            mapdata.MEM_MB = size
        return remember(self, k, entry)
    cls._remember = _remember


def _dumps():
    """Earth has a process write down where its threads are when a job takes over four minutes, to see what hangs. That reads the threads
    while they run: one of deep calls dies of it, without a word, and all it was at is lost and begun again (each of four tries, Python
    3.12). A slow plan is written down in a safe way too (stackdump)"""
    import pools
    pools.HUNG_DUMP_S = 0.0


WAIT_S = 900.0          # s a process waits for another one at work on a cell's plans before it makes them too (Earth's 240)


def _waits():
    """Several processes build the roads of a place. One that needs a cell another one is at waits for it, but no longer than 4 minutes:
    in the middle of a big city a cell takes more, and was made two and three times over"""
    import plancache
    plancache.LIVE_WAIT_S = max(plancache.LIVE_WAIT_S, WAIT_S)


class _Turn:
    """one of some cells to plan: which one, says pick() when its turn has come"""
    def __init__(self, left, busy):
        self.left, self.busy, self.lock = left, busy, threading.Lock()

    def pick(self):
        with self.lock:
            k = next((k for k in self.left if not self.busy(k)), self.left[0])
            self.left.remove(k)
            return k


def _spread():
    """Processes that need the same cells began with the same one: one made it, the others waited for it with their hands in their laps.
    Each takes those first that no other one is at"""
    import grading
    cls = next(c for c in vars(grading).values() if isinstance(c, type) and "_plan_missing" in vars(c))
    missing, plans = cls._plan_missing, cls._cell_plans

    def _plan_missing(self, keys):
        keys, busy = list(keys), getattr(self.shared, "busy", None)
        with self.lock:
            left = [k for k in keys if k not in self.cells]
        if busy is not None and len(left) > 1:
            keys = [_Turn(left, busy)] * len(left)
        return missing(self, keys)

    def _cell_plans(self, key):
        return plans(self, key.pick() if isinstance(key, _Turn) else key)
    cls._plan_missing, cls._cell_plans = _plan_missing, _cell_plans


# ---- 9. the far ends of long bridges -----------------------------------------------------------------------------------------

BANK_ROUNDS = 6             # bridges one after another a region is followed over
LONG_STEP_M = 300.0         # m: no longer steps between the points of a line (a region takes the roads with a point in it)
OVER_FROM_M = 300.0         # m: a deck this long keeps ...
OVER_M = 2.5                # ... this far over what is under it, from OVER_RUN_M on; at its ends just over the bank
OVER_END_M = 0.7
OVER_RUN_M = 100.0
OVER_BANK_M = 3.0           # m the bank under its first OVER_RUN_M may lift it at most (trees on the shore are in the elevation)
ASIDE_M = 8.0               # m: a point this far beside its road is still on it (the ends are shifted where the lanes change)
JOINT_GRADE = 0.02          # two regions' heights at a joint are eased into one at this grade
OPEN_END_W = 300.0          # the weight of the ground at the end of a motorway or trunk road where it meets the streets (Earth's 5)
STEEP_RUN_M = 300.0         # m: a motorway or trunk road may be as steep as the ground is over this far, ...
STEEP_OVER = 1.1            # ... by this much more, ...
STEEP_MOST = 0.085, 0.14    # ... and no more than that: a motorway, the others
ONWARD_M = 300.0            # m from a joint to what the bridge that goes on from it passes over
ONWARD_LESS = 0.0, 1.6      # m: if it cannot have all of its height there, this much less
FLAT_M = 0.4                # m: two roads that cross on the ground with more than this between them are asked to be at one height there
TURN_M, TURN_COS = 12.0, 0.5   # two roads whose first metres from their joint lie within 60 degrees of each other: no road goes on through it
BANK_SAMPLES = 15000        # profile samples of a region past which only the bridge's own road is added (Earth gives up at 20000)


def _banks():
    import carriageways as cw
    import grading
    import mapcells
    import numpy as np
    import roads
    cls = next(c for c in vars(grading).values() if isinstance(c, type) and "_cw_region_calc" in vars(c))
    calc = cls._cw_region_calc

    def away(line, back):
        """from a line's first point (back: its last one) to TURN_M along it"""
        def make():
            ln = line[::-1] if back else line
            return _at(ln, min(TURN_M, _run(ln))) - ln[0]
        return _looked("back" if back else "on", line, None, make)

    def chains(parts, *a, was=cw.chains, **k):
        """Earth's runs of parts, each cut where it turns back on itself: two roads that meet at a tunnel's mouth, or where they become a
        street, are no one road over a peak there (its ground was smoothed off, the mouth and the streets round it 6 m down, 38.72508,
        -9.15373)"""
        out = []
        for seq in was(parts, *a, **k):
            cut = [0]
            for n, ((i, back), (j, on)) in enumerate(zip(seq, seq[1:]), 1):
                u, v = away(parts[i][1], not back), away(parts[j][1], on)       # (both from where they meet)
                if float(dnp.dot(u, v)) > TURN_COS * float(dnp.hypot(*u) * dnp.hypot(*v)):
                    cut.append(n)
            for a_, b_ in zip(cut, [*cut[1:], len(seq)]):
                run = seq[a_:b_]
                out.append(run if len(cut) == 1 or str(parts[run[0][0]][0]) <= str(parts[run[-1][0]][0]) else [(m, not r) for m, r in run[::-1]])
        return out

    lengths = {}

    def length(q):
        had = lengths.get(id(q[1]))
        if had is None or had[0] is not q[1]:
            if len(lengths) > 4096:
                lengths.clear()
            had = lengths[id(q[1])] = q[1], float(dnp.hypot(*np.diff(q[1], axis=0).T).sum())
        return had[1]

    def middle(ln):
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
        return np.array([dnp.interp(s[-1] / 2, s, ln[:, 0]), dnp.interp(s[-1] / 2, s, ln[:, 1])])

    def round_(pl, pt):
        """the motorway parts Earth would solve with a road at pt"""
        la, lo, _ = pl.frame.enu_to_geodetic(np.array([pt[0]]), np.array([pt[1]]), 0.0)
        la, lo, pad = float(la[0]), float(lo[0]), grading.CW_MARGIN_M / 111320.0
        px = pad / max(0.05, dmath.cos(math.radians(la)))
        out = {}
        for k in sorted(set(mapcells.cells_for_bbox(la - pad, lo - px, la + pad, lo + px)), key=str):
            for q in _parts_at(pl, pl._cw_cell_parts(k), pt - grading.CW_MARGIN_M, pt + grading.CW_MARGIN_M):
                if (np.abs(q[1] - pt) <= grading.CW_MARGIN_M).all(1).any():
                    out.setdefault(q[0], q)
        return out

    def chains_(parts, *a, **k):
        seqs = chains(parts, *a, **k)
        pl, home = getattr(_who, "region", None) or (None, None)
        if pl is None or _who.table.get("own"):
            return seqs
        been = []

        def own(q):
            m = middle(q[1])
            la, lo, _ = pl.frame.enu_to_geodetic(m[:1], m[1:], 0.0)
            return str(mapcells.cell_of(float(la[0]), float(lo[0]))) == str(home)
        for _ in range(BANK_ROUNDS):
            have = {q[0] for q in parts}
            more = _meets(np.array([e for q in parts for e in (q[1][0], q[1][-1])]).reshape(-1, 2), cw.TOUCH_M).reshape(-1, 2)
            new = {}
            for seq in seqs:
                # (a deck's or a long road's height is this region's answer if its middle is here: the roads at both its ends then, as far
                # as the regions of those roads have them. Another's deck only where nothing goes on from it)
                look = {(seq[0][0], 0 if not seq[0][1] else -1), (seq[-1][0], -1 if not seq[-1][1] else 0)}
                mine = {i for i, _r in seq if (parts[i][2] or length(parts[i]) > grading.CW_MARGIN_M) and own(parts[i])}
                look |= {(i, t) for i in mine for t in (0, -1)}
                for i, t in sorted(look):
                    e = parts[i][1][t]
                    if i not in mine and (not parts[i][2] or more[i, t]) or any(dnp.hypot(*(e - b)) < 1.0 for b in been):
                        continue
                    been.append(e)
                    got = {key: q for key, q in round_(pl, e).items() if key not in have}
                    if sum(map(length, [*parts, *new.values(), *got.values()])) / cw.STEP_M > BANK_SAMPLES:
                        got = {key: q for key, q in got.items()
                               if min(dnp.hypot(*(q[1][0] - e)), dnp.hypot(*(q[1][-1] - e))) <= cw.TOUCH_M}
                    new.update(got)
            if not new:
                break
            _who.table["more"] = True
            parts.extend(new.values())
            parts.sort(key=lambda q: str(q[0]))
            seqs = chains(parts, *a, **k)
        return seqs

    class Weights(np.ndarray):
        """a chain's weights with the lowest its decks may lie (.floor), the streets under them (.streets), where it runs (.xy, .br) and
        at what level (.level), which go along with their copies"""
        def __array_finalize__(self, was):
            for what in ("floor", "streets", "xy", "br", "level"):
                setattr(self, what, getattr(was, what, None))

    def floor_of(xy, br):
        """(n,) m or None: the lowest height of the chain's long decks, -inf elsewhere"""
        e = np.flatnonzero(np.diff(np.r_[0, br.astype(int), 0]))
        out = None
        for a, b in zip(e[::2], e[1::2]):
            if (b - a) * cw.STEP_M < OVER_FROM_M:
                continue
            raw = _who.region[0]._z_raw(xy[a:b])
            if not np.isfinite(raw).all():
                continue
            m = b - a

            def opened(r):          # (nothing narrower than 2 r samples: a mast, a tree, a ship)
                w = np.lib.stride_tricks.sliding_window_view
                low = w(np.pad(raw, r, mode="edge"), 2 * r + 1).min(1)
                return w(np.pad(low, r, mode="edge"), 2 * r + 1).max(1)
            d = np.minimum(np.arange(m), np.arange(m)[::-1]) * cw.STEP_M
            bank = dnp.interp(np.arange(m), [0, m - 1], raw[[0, -1]])
            u = np.clip(d / OVER_RUN_M, 0.0, 1.0)
            near = np.minimum(opened(2), bank + OVER_BANK_M) + OVER_END_M
            far = opened(15) + OVER_M
            out = np.full(len(br), -np.inf) if out is None else out
            out[a:b] = np.where(u < 1.0, near + (OVER_M - OVER_END_M) * u, far)
        return out

    def sample_(parts, order, *a, **k):
        """(Neighbouring cells' regions overlap: most of their chains are the same, so what is known of one is looked up once a planner)"""
        reg = getattr(_who, "region", None)
        if not reg:
            _who.floor, _who.along = None, (None,) * 4
            return sample(parts, order, *a, **k)
        h = hashlib.blake2b(repr((order, a, k)).encode(), digest_size=16)
        for q in parts:
            h.update(repr((q[0], *map(str, q[2:]))).encode())
            h.update(np.asarray(q[1], np.float64).tobytes())

        def make():
            got = sample(parts, order, *a, **k)
            br = np.asarray(got[3], bool)
            return got, z_raw(reg[0], got[0]), floor_of(got[0], br), (_streets_under(reg[0], parts, order, got), got[0], br, np.array(
                [grading._cw_level(q) for q in parts], np.float64)[np.asarray(got[2], np.int64)])
        got, raw, _who.floor, _who.along = _kept(reg[0], "_smooth_along", h.digest(), make)
        _who.table.setdefault("raw", {})[id(got[0])] = got[0], raw
        _who.table.setdefault("nodes", {})[id(got[0])] = got[0], np.concatenate(
            [got[0][:0], *(np.asarray(parts[i][1], np.float64)[:, :2] for i, _r in order)])
        return got

    def _z_raw(self, p):
        had = (getattr(_who, "table", None) or {}).get("raw", {}).get(id(p))
        return had[1] if had is not None and had[0] is p else z_raw(self, p)

    def weights_(*a, **k):
        w = np.asarray(weights(*a, **k), np.float64).view(Weights)
        w.floor, _who.floor = getattr(_who, "floor", None), None
        (w.streets, w.xy, w.br, w.level), _who.along = getattr(_who, "along", None) or (None,) * 4, None
        if w.xy is not None and getattr(_who, "chains", None) is not None:
            _who.chains.append(w)
        return w

    def branch_ties_(xys, brs, *a, **k):
        """Earth's [(a chain, its end, another one, its sample there)] where a road's end meets another road. Bridges that meet in the air
        right over a motorway are none (Falcon Street in Sydney, -33.8297, 151.2141: the motorway was pulled up to the bridges, they down
        to it): that point is kept over the road (aloft)"""
        got, nodes = branch_ties(xys, brs, *a, **k), (getattr(_who, "table", None) or {}).get("nodes", {})
        tips = np.array([xy[e] for xy in xys for e in (0, -1)]).reshape(-1, 2)
        deck, out = np.array([bool(br[e]) for br in brs for e in (0, -1)]), []
        for na, ia, nb, jb in got:
            at = dnp.hypot(*(tips - xys[na][ia]).T) < cw.TOUCH_M
            if (deck[at].all() and at.sum() > 1 and not np.asarray(brs[nb], bool)[max(jb - 1, 0):jb + 2].any() and id(xys[nb]) in nodes
                    and dnp.hypot(*(nodes[id(xys[nb])][1] - xys[na][ia]).T).min() > JOIN_M):
                _who.table.setdefault("aloft", []).append((xys[na], ia, xys[nb], jb))
            else:
                out.append((na, ia, nb, jb))
        for na, nb, pt in (getattr(_who, "table", None) or {}).get("flat", ()):
            ia, jb = (int(np.argmin(dnp.hypot(*(xys[n] - pt).T))) for n in (na, nb))
            out.append((na, ia, nb, jb))
            _who.table.setdefault("flats", []).append((xys[na], ia, xys[nb], jb))
        return out

    def _cw_region_calc(self, home):
        """(One the solver has no answer for goes by the ordinary rules, and that is final: the same roads have none the next time. Earth
        takes it for a passing trouble: whatever read it was never kept, the middle of Tokyo was built again and again without an end)"""
        none = {"parts": [], "prof": {}}
        was = [getattr(_who, what, None) for what in ("region", "ordinary", "solved", "table", "pts", "chains")]
        _who.region, _who.ordinary, _who.solved, _who.table, _who.pts, _who.chains = (self, home), [], {}, {}, None, []
        SOLVED_AT[0] = time.monotonic()
        try:
            try:
                got = calc(self, home)
            except cw.SolveFailure as e:        # (its own roads alone then, as Earth has them)
                log.debug("smoothroads: the region of %s with the roads its bridges go on to: %s", home, e)
                if not _who.table.get("more"):
                    return none
                _who.ordinary, _who.solved, _who.table, _who.pts, _who.chains = [], {}, {"own": True}, None, []
                try:
                    got = calc(self, home)
                except cw.SolveFailure:
                    return none
            if _who.ordinary:
                got["prof"] = {q: p for q, p in got["prof"].items() if not any(p[1] is z for z in _who.ordinary)}
            return got
        finally:
            _who.region, _who.ordinary, _who.solved, _who.table, _who.pts, _who.chains = was

    def uneven(chains_, prof):
        """[(chain, another one, where)]: the roads on the ground that cross there without a joint, each at a height of its own"""
        rows = [(n, q) for n, ch in enumerate(chains_) for q in ch[0] if not q[2] and q[0] in prof and len(q[1]) > 1]
        out = []
        for m, hits in enumerate(roads._crossings_by([q[1] for _n, q in rows], [q[1] for _n, q in rows]) if len(rows) > 1 else ()):
            for i, _arc_, pt in hits:
                (a, p), (b, q) = rows[int(i)], rows[m]
                if a >= b:
                    continue
                pt = np.asarray(pt, np.float64)[:2]
                (xa, za), (xb, zb) = prof[p[0]], prof[q[0]]
                if min(dnp.hypot(*(x[e] - pt)) for x in (xa, xb) for e in (0, -1)) <= cw.COUPLE_M:
                    continue
                za, zb = (float(dnp.interp(_arc(x, pt), np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(x, axis=0).T))], z)) for x, z in ((xa, za), (xb, zb)))
                if abs(za - zb) > FLAT_M:
                    out.append((a, b, pt))
        return out

    def _cw_cluster_solve(self, chains_):
        """(Two of its roads that cross on the ground: a short tunnel the map has there with no way down to it, 10. The one on its way up
        to a bridge lay 1.7 m over the other, a step across that one's lanes (55.5910, 37.7265). Where the two are not at one height all
        is solved once more with that asked for)"""
        got = cluster(self, chains_)
        off = uneven(chains_, got) if getattr(_who, "region", None) is not None else ()
        if not off:
            return got
        was = [getattr(_who, what, None) for what in ("ordinary", "solved", "table", "pts", "chains")]
        _who.ordinary, _who.solved, _who.table, _who.pts, _who.chains = [], {}, {"flat": off}, None, []
        try:
            return cluster(self, chains_)
        except cw.SolveFailure:
            _who.ordinary, _who.solved, _who.table, _who.pts, _who.chains = was
            return got

    def _cw_cell_parts(self, k):
        got = cell_parts(self, k)
        memo = self.__dict__.setdefault("_smooth_parts", {})
        was = memo.get(str(k))
        if was is None or was[0] is not got:
            if len(memo) > 512:
                memo.clear()
            was = memo[str(k)] = (got, [(q[0], dense(q[1]), *q[2:]) for q in joined(got)])
        return was[1]

    def joined(parts):
        """the parts with each road's lane sections as one again: one cell sees a road's lanes change, the next one does not, and
        the same deck was two different ones in them"""
        out, rows = [], {}
        for q in parts:
            if "~lanes" in str(q[4]):
                rows.setdefault((road(q[4]), *q[2:4], q[5]), []).append(q)
            else:
                out.append(q)
        for (fid, br, cls_, lv), row in rows.items():
            while row:
                run = [row.pop(0)]
                more = True
                while more:
                    more = False
                    for q in row:
                        if dnp.hypot(*(q[1][0] - run[-1][1][-1])) < 0.05:
                            run.append(q)
                        elif dnp.hypot(*(q[1][-1] - run[0][1][0])) < 0.05:
                            run.insert(0, q)
                        else:
                            continue
                        row = [r for r in row if r is not q]
                        more = True
                        break
                ln = np.concatenate([run[0][1], *(q[1][1:] for q in run[1:])])
                key = (run[0][0][0], *run[0][0][1:3], *run[-1][0][3:5])
                if all(key != q[0] for q in out):
                    out.append((key, ln, br, cls_, fid, lv, max(q[6] for q in run)))
        return out

    def dense(line):
        d = dnp.hypot(*np.diff(line, axis=0).T)
        if d.max() <= LONG_STEP_M:
            return line
        s = np.r_[0.0, np.cumsum(d)]
        u = np.unique(np.concatenate([s, *(np.linspace(a, b, int(math.ceil((b - a) / LONG_STEP_M)) + 1)[1:-1]
                                           for a, b in zip(s[:-1], s[1:]))]))
        return np.stack([dnp.interp(u, s, line[:, 0]), dnp.interp(u, s, line[:, 1])], axis=1)

    def home_z(self, line, pts, fid):
        """(Earth asks the region of the line's middle point, by the road's name: the next cell may call it by its lanes' section)"""
        ln = np.array([line[0], middle(line), line[-1]])
        z = z_at(self, ln, pts, fid)
        if z is None and fid is not None:
            la, lo, _ = self.frame.enu_to_geodetic(ln[1:2, 0], ln[1:2, 1], 0.0)
            for i in sorted({str(q[4]) for q in self._cw_region(mapcells.cell_of(float(la[0]), float(lo[0])))["parts"]
                             if q[4] != fid and road(q[4]) == road(fid)}):
                z = z_at(self, ln, pts, i)
                if z is not None:
                    break
        return z

    def on_line(ln, pts):
        """the points a lane or two beside the line on it: one such end, 4 m aside, and Earth took the whole deck's heights away"""
        pts = np.array(pts, np.float64).reshape(-1, 2)
        a, ab = ln[:-1], np.diff(ln, axis=0)
        L2 = np.maximum((ab * ab).sum(1), 1e-12)
        for n, p in enumerate(pts):
            q = a + np.clip(((p - a) * ab).sum(1) / L2, 0.0, 1.0)[:, None] * ab
            d = dnp.hypot(*(q - p).T)
            j = int(np.argmin(d))
            if 2.0 < d[j] <= ASIDE_M:
                pts[n] = q[j]
        return pts

    def road(fid):
        return str(fid).split("~lanes")[0]

    def at_ends(self, q):
        """[(m, run)]: how far part q's own region is off the height its two joints have, and the metres it is eased out over. A
        joint has the height of one part there, a deck's before a road's: each part asked its own region, up to 5 m apart"""
        def make():
            out, L = [], length(q)
            for t in (0, -1):
                pt, d = q[1][t], 0.0
                la, lo, _ = self.frame.enu_to_geodetic(pt[:1], pt[1:], 0.0)
                by = [p for p in self._cw_cell_parts(mapcells.cell_of(float(la[0]), float(lo[0])))
                      if p[0] == q[0] or min(dnp.hypot(*(p[1][0] - pt)), dnp.hypot(*(p[1][-1] - pt))) <= cw.TOUCH_M]
                for p in sorted(by, key=lambda p: (not p[2], str(p[0]))):
                    if p[0] == q[0]:
                        break
                    theirs, own = home_z(self, p[1], pt[None], p[4]), home_z(self, q[1], pt[None], q[4])
                    if theirs is not None and own is not None:
                        d = float(theirs[0] - own[0])
                        break
                out.append((d, min(max(abs(d) / JOINT_GRADE, 24.0), max(L, 1.0))))
            return out
        return _kept(self, "_smooth_ends", q[0], make)

    def _cw_z_at(self, line, pts, fid=None):
        # (the line may be a piece of its part, cut by a cell: the whole part's region answers, whichever piece is asked. And a deck
        # may be drawn a lane or two beside its road, for its lanes: with no height of the joint solve it lay in the cutting under it)
        ln = np.asarray(line, np.float64)[:, :2]
        mid = middle(ln)
        near, best = 1.0 if fid is None else ASIDE_M, None
        for q in (q for k in _cells_at(self, mid - near, mid + near)
                  for q in _parts_at(self, self._cw_cell_parts(k), mid - near - 1.0, mid + near + 1.0)):
            if fid is not None and road(q[4]) != road(fid):
                continue
            d = grading._seg_dist(q[1], mid)
            if d <= near and (best is None or d < best[0]):
                best = d, q
        if best is None:
            return home_z(self, ln, pts, fid)
        pts = on_line(best[1][1], pts)
        z = home_z(self, best[1][1], pts, best[1][4])
        if z is None:
            return None
        ends = at_ends(self, best[1])
        if max(abs(d) for d, _r in ends) < 0.02:
            return z
        ln, z = best[1][1], np.array(z, np.float64)
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
        ab = np.diff(ln, axis=0)
        L2 = np.maximum((ab * ab).sum(1), 1e-12)
        for n, p in enumerate(np.asarray(pts, np.float64).reshape(-1, 2)):
            t = np.clip(((p - ln[:-1]) * ab).sum(1) / L2, 0.0, 1.0)
            j = int(np.argmin(dnp.hypot(*(ln[:-1] + t[:, None] * ab - p).T)))
            at = s[j] + t[j] * (s[j + 1] - s[j])
            for (d, run), far in zip(ends, (at, s[-1] - at)):
                u = min(max(1.0 - far / run, 0.0), 1.0)
                z[n] += d * u * u * (3.0 - 2.0 * u)
        return z

    def _seg_dist(line, p):
        """(Earth finds the street a bridge crosses at p by its distance from each street of the cells, thousands in Tokyo. That one is at
        no distance: of a street with its box over a metre away the way to the box will do)"""
        table = getattr(_who, "table", None)
        if table is not None and sys._getframe(1).f_code.co_name == "<lambda>":
            had = table.setdefault("streets at", {})
            if id(line) not in had:
                had[id(line)] = line, *line.min(0).tolist(), *line.max(0).tolist()
            _line, x0, y0, x1, y1 = had[id(line)]
            x, y = p.tolist()
            off = max(x0 - x, x - x1, y0 - y, y - y1)
            if off > 1.0:
                return off
        return seg_dist(line, p)
    cell_parts, z_at, cluster, seg_dist, z_raw = cls._cw_cell_parts, cls._cw_z_at, cls._cw_cluster_solve, grading._seg_dist, cls._z_raw
    sample, weights, branch_ties, grading._seg_dist = cw.sample, cw.weights, cw.branch_ties, _seg_dist
    cw.sample, cw.weights, cw.branch_ties = sample_, weights_, branch_ties_
    cls._cw_region_calc, cw.chains = _cw_region_calc, chains_
    cls._cw_cell_parts, cls._cw_z_at, cls._cw_cluster_solve, cls._z_raw = _cw_cell_parts, _cw_z_at, _cw_cluster_solve, _z_raw


# ---- 11. the streets under a motorway's bridges ------------------------------------------------------------------------------

ROOM_M = 5.0            # m of room over a street under a motorway's or a slip road's bridge, at the least (a truck takes 4)


def _streets_under(pl, parts, order, got):
    """[{at: samples, z: the street's bare ground, clear, ends: [(point, m to it, its ground)]}] of the streets a chain's bridges
    cross. Earth solves a motorway with the rails and the other motorways under its bridges and digs the streets down after: with no
    digging (or a street that itself climbs to the next bridge) the bridge lay on the street, Kashirskoye shosse under the ring of its
    interchange with MKAD"""
    import carriageways as cw
    import crossings as xs
    import grading
    import numpy as np
    import roads
    xy, _s, pi, _br, _fe = got
    table, out = _who.table, []

    def streets(k):
        if k not in table:
            c = pl._cell_enu(k)
            if "_smooth_streets" not in c:
                rows = [np.asarray(ln, np.float64)[:, :2] for ln, _h, cl in c["ground"]
                        if len(ln) > 1 and cw.family(cl) is None and cl not in xs.PATHS and cl not in grading.UNGRADED]
                c["_smooth_streets"] = (rows, _corners(rows), np.array([ln[[0, -1]] for ln in rows]).reshape(-1, 2),
                                        np.asarray(c["ends"], np.float64).reshape(-1, 2), c["bridges"])
            table[k] = c["_smooth_streets"]
        return table[k]

    def touching(e):
        """[(points of a street that begins at e, its ends, the far one, its length)]"""
        had = table.setdefault("touching", {})
        if (at := (float(e[0]), float(e[1]))) not in had:
            had[at] = []
            for k in _cells_at(pl, e - 3.0, e + 3.0):
                rows, _box, tips, _ends, _bridges = streets(k)
                for n in sorted(set((_within_m(tips, e, grading.APPROACH_TOUCH_M, True) // 2).tolist())):
                    q = rows[n]
                    had[at].append((len(q), tips[2 * n:2 * n + 2].ravel().tolist(),
                                    q[-1] if dnp.hypot(*(q[0] - e)) < dnp.hypot(*(q[-1] - e)) else q[0], _run(q)))
        return had[at]

    def on_from(ln, at):
        """the ends of the street and of those that go on from it, by the way to them from at m along it"""
        ways, todo, seen = [], [(ln[0], at), (ln[-1], _run(ln) - at)], {len(ln): [ln[[0, -1]].ravel().tolist()]}
        while todo:
            e, d = todo.pop()
            if d > grading.APPROACH_MAX_RUN:
                continue
            ways.append((e, d))
            for size, tip, far, run in touching(e):
                had = seen.setdefault(size, [])
                if not any(all(abs(a - b) < 0.5 for a, b in zip(tip, r)) for r in had):
                    had.append(tip)
                    todo.append((far, d + run))
        return ways

    def passages(lo, hi):
        """[(line, is it a short one with no road on the ground over it)] of the tunnels the box touches"""
        had = table.setdefault("passages", {})
        for line, _m in _bores(pl, lo, hi):
            key = tuple(line[[0, -1]].ravel().tolist())
            if key not in had:
                # (one the map has in pieces is as long as all of them: its first 20 m went down 9)
                alone = _run(line) <= PASSAGE_M and sum(dnp.hypot(*(ln[t] - e)) < JOIN_M * 2 for e in line[[0, -1]]
                                                        for ln, _m in _bores(pl, e - 3.0, e + 3.0) for t in (0, -1)) == 2
                over = [np.asarray(g[0], np.float64)[:, :2] for k in _cells_at(pl, line.min(0), line.max(0)) for g in pl._cell_enu(k)["ground"]
                        if len(g[0]) > 1 and g[2] not in xs.PATHS] if alone else []
                had[key] = line, alone and not any(3.0 < a < _run(line) - 3.0 for hits in (roads._crossings_by([line], over) if over else ())
                                                   for _p, a, _q in hits)
            yield had[key]

    def grounds(ends):
        """the bare ground at each of the points, looked up once"""
        had, keys = table.setdefault("grounds", {}), [(float(e[0]), float(e[1])) for e in ends]
        new = [k for k in dict.fromkeys(keys) if k not in had]
        if new:
            had.update(zip(new, np.asarray(pl._z_raw(np.array(new)), np.float64).ravel().tolist()))
        return [had[k] for k in keys]
    # (a motorway that goes on as a street with a bridge right there: its end rises to that bridge's, as a street's would)
    for at, e in ((0, xy[0]), (len(xy) - 1, xy[-1])):
        lift = _end_asked(pl, np.asarray(e, np.float64)[:2])
        if lift:
            out.append(dict(at=np.array([at]), z=float(pl._z_raw(np.asarray(e, np.float64)[None, :2])[0]), clear=lift, ends=[]))
    for n, (i, back) in enumerate(order):
        if not parts[i][2]:
            continue
        ln, L = np.asarray(parts[i][1], np.float64)[:, :2], _run(parts[i][1])
        # (one from which a street's bridge goes on in the air is there as high as that one needs)
        for e in ln[[0, -1]]:
            z = _air_joint(pl, e)
            if z is not None:
                out.append(dict(at=np.array([int(np.argmin(dnp.hypot(*(xy - e).T)))]), z=z, clear=0.0, ends=[]))
        lo, hi = ln.min(0) - 2.0, ln.max(0) + 2.0
        cells, near = [streets(k) for k in _cells_at(pl, lo, hi)], []
        for rows, box, _tips, _ends, _bridges in cells:
            near += [rows[m] for m in _by(box, lo, hi)]
        # (an end from which another bridge goes on is no abutment: a street there passes under the bridge)
        ends = np.concatenate([c[3] for c in cells])
        free = [(dnp.hypot(*(ends - e).T) < cw.TOUCH_M).sum() == (dnp.hypot(*(ends - e).T) < 0.02).sum() and not (
            0 <= m < len(order) and parts[order[m][0]][2]) for e, m in ((ln[0], n + 1 if back else n - 1), (ln[-1], n - 1 if back else n + 1))]
        clear = ROOM_M + roads.deck_depth(roads.geom_span([ln])) + grading.ROAD_LIFT
        own = np.flatnonzero(np.asarray(pi) == i)
        for street, hits in zip(near, roads._crossings_by([ln], near)):
            for _p, arc, pt in hits:
                q = np.asarray(pt, np.float64)[:2]
                gap = [(d, e) for d, e, f in ((arc, ln[0], free[0]), (L - arc, ln[-1], free[1])) if f]
                if any(d < STREET_END_M or d < 25.0 and dnp.hypot(*(street[[0, -1]] - e).T).min() < 3.0 for d, e in gap):
                    continue                # (it meets the bridge's end: a junction)
                way = xs.dir_at(street, q)
                z = xs.trusted_under(q, way, 8.0, pl._z_raw)
                if z is None:
                    z = float(pl._z_raw(q[None])[0])
                if not np.isfinite(z):
                    continue
                d = dnp.hypot(*(xy[own] - q).T)
                at = own[d <= max(float(d.min()), STREET_HALF_M)]
                rows = on_from(street, _arc(street, q))
                out.append(dict(at=at, z=z, clear=clear, ends=[(e, m, g) for (e, m), g in zip(rows, grounds([e for e, _m in rows]))]))
        # (a road the map has in a tunnel there: a short one is a street under the bridge, over a long one it keeps off the ground)
        for line, short in passages(lo, hi):
            for _p, arc, pt in roads._crossings_by([ln], [line])[0]:
                q = np.asarray(pt, np.float64)[:2]
                s, long = _arc(line, q), _run(line)
                if min(arc, L - arc) < STREET_END_M or min(s, long - s) < STREET_END_M:
                    continue
                z = float(dnp.interp(s, (0.0, long), grounds(line[[0, -1]]))) if short else grounds([q])[0]
                if np.isfinite(z):
                    d = dnp.hypot(*(xy[own] - q).T)
                    out.append(dict(at=own[d <= max(float(d.min()), STREET_HALF_M)], z=z, clear=clear if short else 0.0, ends=[]))
        # (and the bridges of streets under it)
        rows, level = [b for c in cells for b in c[4]], grading._cw_level(parts[i])
        low = [b for b in _levels(pl, rows, rows) if b[2] < level and cw.family(b[1]) is None]
        was, _who.asks = getattr(_who, "asks", False), True
        try:
            for _n, b, _arc_, q in _bridges_under([(ln, None, level)], low):
                z = _bridge_z(pl, b, q)
                if np.isfinite(z):
                    d = dnp.hypot(*(xy[own] - q).T)
                    out.append(dict(at=own[d <= max(float(d.min()), STREET_HALF_M)], z=z, clear=clear, ends=[]))
        finally:
            _who.asks = was
    return out


def _end_asked(pl, e):
    """m the street's bridge that begins at e asks its end to rise, or None: none there, or a motorway's own goes on from it"""
    import carriageways as cw
    import grading
    import mapcells
    import numpy as np
    la, lo, _ = pl.frame.enu_to_geodetic(e[:1], e[1:], 0.0)
    c = pl._cell_enu(mapcells.cell_of(float(la[0]), float(lo[0])))
    if not len(c["ends"]):
        return None
    near = np.flatnonzero(dnp.hypot(*(np.asarray(c["ends"], np.float64) - e).T) <= grading.APPROACH_TOUCH_M)
    if not len(near) or any(cw.family(c["bridge_cls"][c["end_of"][int(n)]]) is not None for n in near):
        return None
    was, _who.asks = getattr(_who, "asks", False), True     # (by the bare ground: the motorways' heights are being solved)
    try:
        got = pl._end_lift_raw_calc(e)
    finally:
        _who.asks = was
    return float(got[0]) if got is not None else None


def _air_joint(pl, e):
    """m: about how high the streets' bridges are that go on from the end e of a motorway's or a slip road's bridge; None: none does"""
    import carriageways as cw
    import numpy as np
    on = []
    for c in (pl._cell_enu(k) for k in _cells_at(pl, e - 1.0, e + 1.0)):
        for n in np.flatnonzero(dnp.hypot(*(np.asarray(c["ends"], np.float64) - e).T) < NODE_M) if len(c["ends"]) else ():
            i = c["end_of"][int(n)]
            if cw.family(c["bridge_cls"][i]) is None:
                on.append(c["bridges"][i])
    if not on:
        return None
    was, _who.asks = getattr(_who, "asks", False), True
    try:
        z = [_bridge_z(pl, b, e, least=True) for b in _levels(pl, on, on)]
    finally:
        _who.asks = was
    return max((v for v in z if math.isfinite(v)), default=None)


AIR_M = 400.0           # m round a bridge those are looked for that it goes on in, and those under them
STREET_END_M = 3.0      # m: a street this near a bridge's end crosses at it, not under it
STREET_HALF_M = 6.0     # m either side of a street's line its room is held
PASSAGE_M = 80.0        # m: a tunnel no longer than this is the street's way under a bridge
STREET_GRADE = 0.06     # the ramp of a street that goes on from a raised motorway's end (Earth eases it: 3.7 % for 8 m on Kashirskoye)


def _lie_on(pts, lines, r):
    """[(n, m, j)]: of the points those that lie within r m of a point of a line, the n-th and the m-th line's j-th, the nearest of
    that line. By squares a little wider than r: each point against those in the nine round it"""
    import numpy as np
    if not len(pts) or not len(lines):
        return []
    at, size = np.concatenate(lines), np.array([len(ln) for ln in lines])
    whose, first = np.repeat(np.arange(len(lines)), size), np.r_[0, np.cumsum(size)[:-1]]

    def square(q, by=0):
        x, y = np.moveaxis(np.floor(q / (r + 0.01)).astype(np.int64) + by, -1, 0)
        return x * 2 ** 32 + y
    keys = square(at)
    order = np.argsort(keys, kind="stable")
    asked = square(pts[:, None], np.array([(x, y) for x in (-1, 0, 1) for y in (-1, 0, 1)])).ravel()
    a, b = (np.searchsorted(keys[order], asked, side=side) for side in ("left", "right"))
    n = np.repeat(np.arange(len(pts)).repeat(9), b - a)
    j = order[np.arange(len(n)) + np.repeat(a - np.r_[0, np.cumsum(b - a)[:-1]], b - a)]
    d = dnp.hypot(*(at[j] - pts[n]).T)
    n, j, d = n[d <= r], j[d <= r], d[d <= r]
    by = np.lexsort((j, d, whose[j], n))
    n, j, m = n[by], j[by], whose[j[by]]
    one = np.r_[True, (n[1:] != n[:-1]) | (m[1:] != m[:-1])] if len(n) else np.zeros(0, bool)
    return list(zip(n[one].tolist(), m[one].tolist(), (j - first[m])[one].tolist()))


def _street_up(row, on, solved):
    """m: how much higher than its bare ground a street lies where the bridge crosses it (row: _streets_under's), climbing to the
    solved ones it leads onto. on: [(one of its ends, the key of a chain, the point of it that end lies on)], solved: {key of a chain:
    (its line, [(z, on a bridge)])}"""
    import grading
    import numpy as np
    up = 0.0
    for n, key, j in on:
        _e, m, ground = row["ends"][n]
        for z, br in solved[key][1] if key in solved else ():
            lift = float(z[j]) - ground
            if lift < grading.APPROACH_MIN_LIFT:
                continue
            if 0 < j < len(br) - 1 and br[j - 1:j + 2].all():
                continue        # (streets that meet under a bridge do not lead onto it: each round it went up by itself, 21 m in Dubai)
            steep = grading.APPROACH_GRADE if br[max(j - 1, 0):j + 2].any() else STREET_GRADE
            run = float(np.clip(lift * math.pi / 2 / steep, grading.JUNCTION_TAPER_M, grading.APPROACH_MAX_RUN))
            if m < run:
                up = max(up, lift / 2 * (1 + dmath.cos(math.pi * m / run)))
    return up


# ---- 12. a road beside a bridge's ramp ---------------------------------------------------------------------------------------

BLOCK_M = 4.0           # m between the lines of a ramp and of a road beside it, at the least: a wall and a lane each side of it
RAMP_STEP_M = 4.0       # m between the points of a ramp


def _rises():
    """A ramp was no higher than its slope had room for beside the other roads, and a side road along it, or a crossing 40 m before
    the bridge, kept the whole bridge down on the street under it. In life the ramp has a retaining wall there, and the crossing lies
    up on the ramp. So only a road within the ramp's own lanes, which does not join it, is in its way; those beside it keep their
    height past a wall, as at a tunnel's cutting (10), and those that join it come up to it."""
    import grading
    import numpy as np
    cls = next(c for c in vars(grading).values() if isinstance(c, type) and "_end_lift_calc" in vars(c))
    calc, lift_ = cls._end_lift_calc, cls._lift_approaches

    def given(xy, lift, others, ramps):
        best = 0.0
        for ln, half in ramps:
            # (in the steps Earth builds it with: on the map's few points a road between two of them was missed)
            ln = np.asarray(ln, np.float64)[:, :2]
            ln = np.concatenate([ln[:1], *(np.linspace(a, b, max(int(math.ceil(dnp.hypot(*(b - a)) / RAMP_STEP_M)), 1) + 1)[1:]
                                           for a, b in zip(ln[:-1], ln[1:]))])
            last = bool(dnp.hypot(*(ln[-1, :2] - xy)) <= dnp.hypot(*(ln[0, :2] - xy)))
            a = grading.approach_add(ln, last, lift, half, others, grading.SLOPE_RUN)
            best = best if a is None else max(best, float(a[-1] if last else a[0]))
        return best

    def laid(xy, lift, ramps):
        """[(a ramp's line from the bridge on, its half width, its points as far as it rises, their box BLOCK_M wider all round)]"""
        out, run = [], min(lift * math.pi / 2 / grading.APPROACH_GRADE, grading.APPROACH_MAX_RUN)
        for ln, own in ramps:
            a = np.asarray(ln, np.float64)[:, :2]
            a = a[::-1] if dnp.hypot(*(a[-1] - xy)) < dnp.hypot(*(a[0] - xy)) else a
            at = np.arange(0.0, min(_run(a), run) + 0.1, 2.0)
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(a, axis=0).T))]
            p = np.stack([dnp.interp(at, s, a[:, 0]), dnp.interp(at, s, a[:, 1])], axis=1)
            out.append((a, own, p, p.min(0) - BLOCK_M - 0.01, p.max(0) + BLOCK_M + 0.01))
        return out

    def blocks(ramps, line):
        """whether a road line lies within the lanes of the ramps and joins none"""
        o = np.asarray(line, np.float64)[:, :2]
        low, high = o.min(0), o.max(0)
        for a, own, p, lo, hi in ramps:
            if (low > hi).any() or (high < lo).any() or _foot(o, p)[0].min() >= BLOCK_M:
                continue
            tips = _foot(a, o[[0, -1]])[0].min(), _foot(o, a[-1:])[0].min()
            if min(tips) > own + grading.JUNCTION_REACH_M and not _meet(a, o):
                return True
        return False

    def _end_lift_calc(self, xy):
        got = calc(self, xy)
        if got is None or not got[1] or not got[2] or len(got) > 4 and got[4] is not None or len(got) > 5 and got[5]:
            return got
        xy, lift = np.asarray(xy, np.float64)[:2], float(got[0])
        if given(xy, lift, got[1], got[2]) > lift - 0.3:
            return got
        ramps = laid(xy, lift, got[2])
        return (got[0], [r for r in got[1] if blocks(ramps, r[0])]) + tuple(got[2:])

    def _lift_approaches(self, key, plans, specs):
        was = [np.asarray(p.z, np.float64) for _f, p in plans]
        lift_(self, key, plans, specs)
        up = [n for n, ((_f, p), z) in enumerate(zip(plans, was)) if len(p.z) == len(z) and (np.asarray(p.z) - z).max(initial=0.0) > 1.0]
        last = _who.__dict__.setdefault("risen", {})
        if len(last) > 16:
            last.clear()
        last[id(plans)] = up
    cls._end_lift_calc, cls._lift_approaches = _end_lift_calc, _lift_approaches
    return True


# ---- 13. a street under a bridge's first metres ----------------------------------------------------------------------------

CARS = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential"}
UNDER_M = 3.0           # m either side of a bridge's line that are taken out of the street under it


def _boxes(owner, lines):
    """(n, 4) the low and the high corner of each line, kept by the line: round a bridge of a big city are thousands, round the next one
    the same ones"""
    import numpy as np
    had, out = owner.__dict__.setdefault("_smoothroads_boxes", {}), []
    if len(had) > 20000:
        had.clear()
    for g in lines:
        got = had.get(id(g))
        if got is None or got[0] is not g:
            q = np.asarray(g, np.float64)[:, :2]
            got = had[id(g)] = g, (*q.min(0).tolist(), *q.max(0).tolist())
        out.append(got[1])
    return np.array(out, np.float64).reshape(-1, 4)


def _passed(line, others, cars):
    """{which of the ground roads others (cars: whether each is a street): where} the bridge line has under it so near its end that
    Earth takes them for a crossing on the ground there: they are none where the map has no point in common for the two"""
    import grading
    import numpy as np
    import roads
    line, out = np.asarray(line, np.float64)[:, :2], {}
    if len(line) < 2 or not any(cars):
        return out
    whole, rows, on = _run(line), [np.asarray(g, np.float64)[:, :2] for g in others], [n for n, car in enumerate(cars) if car]
    for n, hits in zip(on, roads._crossings_by([line], [rows[n] for n in on])):
        for _k, s, p in hits:
            if not grading.APPROACH_MIN_CROSS_M <= min(s, whole - s) <= roads.AT_GRADE_REACH_M:
                continue
            end = line[0] if s < whole / 2 else line[-1]
            mine = rows[n][dnp.hypot(*(rows[n] - p).T) < roads.AT_GRADE_REACH_M + grading.APPROACH_TOUCH_M]
            own = [line] + [g for m, g in enumerate(rows) if m != n and len(g) > 1
                            and dnp.hypot(*(g[[0, -1]] - end).T).min() < grading.APPROACH_TOUCH_M]
            if not len(mine) or min(float(_foot(g, mine)[0].min()) for g in own) > JOIN_M:
                out.setdefault(n, []).append(np.asarray(p, np.float64))
    return out


def _under_out(line, pts):
    """a road cut into (its few metres under a bridge at each of pts, the rest)"""
    import numpy as np
    line = np.asarray(line, np.float64)[:, :2]
    ends, mid = [0.0], []
    for at in sorted(_arc(line, p) for p in pts):
        a, b = max(at - UNDER_M, ends[-1]), min(at + UNDER_M, _run(line))
        mid.append(_cut(line, a, b))
        ends += [a, b]
    ends.append(_run(line))
    return mid, [_cut(line, a, b) for a, b in zip(ends[::2], ends[1::2]) if b - a > JOIN_M]


def _nears():
    """A street under the first 12 m of a bridge, where the ground is no 3 m lower, was a crossing on the ground to Earth, and the bridge
    lay on it: every short bridge on flat ground. It is one only where the two meet on the map. As for a railway, which is under a
    bridge at any distance from its end, the height is asked for it then."""
    import grading
    import numpy as np
    lifts = grading.bridge_lifts

    def bridge_lifts(line, bridges, ground_lines, z_at, chain=None, rail_lines=(), under_z=None, half=None, *a, **k):
        """(asked for each of its ends, and again by the cells next to it: worked out once for the same roads round it)"""
        pl = getattr(_who, "pl", None)
        if pl is None or under_z is not None:
            return asked(pl, line, bridges, ground_lines, z_at, chain, rail_lines, under_z, half, *a, **k)

        def make():
            was, _who.higher = getattr(_who, "higher", None), []
            try:
                return asked(pl, line, bridges, ground_lines, z_at, chain, rail_lines, under_z, half, *a, **k), _who.higher
            finally:
                _who.higher = was
        got, higher = _kept(pl, "_smooth_lifts", _digest(
            line, bridges, ground_lines, chain, rail_lines, half, a, sorted(k.items()), getattr(_who, "asks", False)), make)
        if getattr(_who, "higher", None) is not None:
            _who.higher.extend(higher)
        return got

    def asked(pl, line, bridges, ground_lines, z_at, chain, rail_lines, under_z, half, *a, **k):
        whose = pl.__dict__.get("_smoothroads_whose", {}) if pl is not None else {}
        rows = [whose.get(id(g)) for g in ground_lines]
        go = _passed(line, ground_lines, [w is not None and w[0]() is g and (w[2] is None or w[2] in CARS)
                                          for w, g in zip(rows, ground_lines)])
        if go:
            real, moved = z_at, [m for n, at in sorted(go.items()) for m in _under_out(ground_lines[n], at)[0]]
            rail_lines = [*rail_lines, *moved]

            def z_at(pts):
                z, pts = np.array(real(pts), np.float64).reshape(-1), np.asarray(pts, np.float64).reshape(-1, 2)
                for g in moved:         # (the street's own height, not the bridge's in the elevation)
                    for n in np.flatnonzero(_foot(g, pts)[0] < 0.1):
                        z[n] = grading.ground_under_deck(np.asarray(line, np.float64)[:, :2], half or 4.0, [(pts[n], g)], real)[0]
                return z
        got = lifts(line, bridges, ground_lines, z_at, chain, rail_lines, under_z, half, *a, **k)
        return got if pl is None else _over_bridges(pl, line, bridges, chain or (), z_at, got)
    grading.bridge_lifts = bridge_lifts
    return True


UP_GRADE = 0.08         # a bridge climbs so from its end over another one, before that end is asked to rise ...
UP_FROM_M = 24.0        # ... from this far on (its two curves and the level piece over the other)
BESIDE_DECK_M = 15.0    # m from where two bridges cross to where the upper one is over the lower one no more


def _over_bridges(pl, line, bridges, chain, z_at, got):
    """got, Earth's [(end, lift)] of a bridge: only the roads and the rails on the ground ask for it. A bridge over the first metres of
    another one had its ends on the ground and lay on that. So what it needs over a bridge of a lower level, less what it can climb on
    the way there, is asked of its ends too."""
    import fast
    import grading
    import numpy as np
    import roads
    run = _levels(pl, [line, *chain], bridges)
    top = max((lv for _ln, _kind, lv in run), default=0.0)
    low = [b for b in _levels(pl, bridges, bridges) if b[2] < top]
    if not low:
        return got
    rows = [(n, s, pt, _bridge_z(pl, b, pt)) for n, b, s, pt in _bridges_under(run, low)]
    rows = [r for r in rows if math.isfinite(r[3])]
    if not rows:
        return got
    lines = [ln for ln, _kind, _lv in run]
    clear, whole = ROOM_M + roads.deck_depth(roads.geom_span(lines)), _run(lines[0])
    joined = fast._ef.plan_bridges_joined(grading._f64_lines(bridges), lines[0], np.ascontiguousarray(lines[0][[0, -1]]), 0.75, True)
    out = []
    for end, at, held in zip((lines[0][0], lines[0][-1]), (0.0, whole), joined):
        lift = next((float(m) for e, m in got if dnp.hypot(*(np.asarray(e)[:2] - end)) < 0.01), 0.0)
        if not held:
            d = np.array([abs(s - at) if n == 0 else float(dnp.hypot(*(pt - end))) for n, s, pt, _z in rows])
            need = np.array([z for _n, _s, _pt, z in rows]) + clear - UP_GRADE * np.maximum(d - UP_FROM_M, 0.0)
            lift = max(lift, min(float(need.max() - np.asarray(z_at(end[None]), np.float64).ravel()[0]), grading.APPROACH_MAX_LIFT))
        if lift >= grading.APPROACH_MIN_LIFT:
            out.append((np.array(end), lift))
    return out


def _levels(pl, lines, bridges):
    """[(line, class, level)] of those of the lines that are bridges the planner read (a copy or a piece of its table by its points)"""
    import numpy as np
    whose, by, out = pl.__dict__.get("_smoothroads_whose", {}), {}, []

    def key(ln):
        return len(ln), *(round(float(v), 2) for v in (*ln[0][:2], *ln[-1][:2]))
    for b in bridges:
        w = whose.get(id(b))
        if w is not None and w[0]() is b and len(w) > 3 and len(b) > 1:
            by[key(b)] = w
    for ln in lines:
        w = by.get(key(ln)) if len(ln) > 1 else None
        if w is not None:
            out.append((np.asarray(ln, np.float64)[:, :2], w[2], w[3]))
    return out


def _bridges_under(run, low):
    """[(which of the bridges run, the one of a lower level under it, m along, point)]; not where one goes on from the other"""
    import numpy as np
    import roads
    out, box = [], _corners([b[0] for b in low])
    for n, (ln, _kind, level) in enumerate(run):
        under = [b for b in (low[m] for m in _by(box, ln.min(0), ln.max(0))) if b[2] < level]
        for b, hits in zip(under, roads._crossings_by([ln], [b[0] for b in under]) if under else ()):
            for _k, s, pt in hits:
                pt = np.asarray(pt, np.float64)[:2]
                tips = min(dnp.hypot(*(ln[[0, -1]] - pt).T).min(), dnp.hypot(*(b[0][[0, -1]] - pt).T).min())
                if tips > LOOSE_M:
                    out.append((n, b, float(s), pt))
    return out


def _bridge_z(pl, b, pt, least=False):
    """m: about how high a bridge is at pt, before any is built: over all that it, and those it goes on in, crosses, falling from there
    as Earth builds it, and never under the line between its ends or under the ground. A motorway's: as it was solved. least: no higher
    than it must be there to climb over all that"""
    import carriageways as cw
    import grading
    import numpy as np
    import roads
    ln, kind, level = b
    if grading.CW_ON and cw.family(kind) is not None and not getattr(_who, "asks", False):
        z = pl._cw_z_at(ln, pt[None])
        if z is not None and np.isfinite(z[0]):
            return float(z[0])
    s = _arc(ln, pt)

    def make():
        # (the bridges round it, looked for by itself: with those of whoever asked first, one had two heights 10 m apart in Tokyo, by which of the
        # interchange's pieces was solved first)
        bridges = [q for k in _cells_at(pl, ln.min(0) - AIR_M, ln.max(0) + AIR_M) for q in pl._cell_enu(k)["bridges"]]
        run = [r for r in _levels(pl, [ln, *grading.bridge_chain(ln, bridges)], bridges) if r[2] <= level]
        clear, out = roads.deck_road_clear(roads.deck_depth(roads.geom_span([r[0] for r in run]))) + grading.APPROACH_MARGIN_M, []
        for n, (part, _kind, _lv) in enumerate(run):
            ground, lo, hi = {}, part.min(0) - 2.0, part.max(0) + 2.0
            for k in _cells_at(pl, lo, hi):
                c = pl._cell_enu(k)
                if "_smooth_ground" not in c:
                    rows = [np.asarray(g, np.float64)[:, :2] for g in (
                        *(g for g, _h, cl in c["ground"] if cl not in grading.UNGRADED and len(g) > 1), *c["rail_ground"])]
                    c["_smooth_ground"] = rows, _corners(rows)
                rows, box = c["_smooth_ground"]
                ground.update((_ends_of(rows[m]), rows[m]) for m in _by(box, lo, hi))
            rows, whole = list(ground.values()), _run(part)
            hits = [(float(at), np.asarray(p, np.float64)[:2], g) for g, cr in zip(rows, roads._crossings_by([part], rows) if rows else ())
                    for _k, at, p in cr if min(at, whole - at) >= grading.APPROACH_MIN_CROSS_M]
            under = grading.ground_under_deck(part, 4.0, [(p, g) for _at, p, g in hits], pl._z_raw) if hits else ()
            out += [(n, at, p, float(z) + clear) for (at, p, _g), z in zip(hits, under)]
        out += [(n, at, p, _bridge_z(pl, q, p) + clear) for n, q, at, p in _bridges_under(run, [
            q for q in _levels(pl, bridges, bridges) if q[2] < level])]
        return [r for r in out if math.isfinite(r[3])], [float(v) for v in np.asarray(pl._z_raw(ln[[0, -1]]), np.float64).ravel()]
    was, _who.higher = getattr(_who, "higher", None), None      # (the roads under this one, not under the one that is asked for)
    try:
        needs, ends = _kept(pl, "_smooth_bridge_needs", (_ends_of(ln), level, getattr(_who, "asks", False)), make)
    finally:
        _who.higher = was
    z = dnp.interp(s, [0.0, _run(ln)], ends)
    # (the ground from beside the other bridge too: that one may be in the elevation data)
    bare = np.asarray(pl._z_raw(np.array([_at(ln, min(max(s + m, 0.0), _run(ln))) for m in (-BESIDE_DECK_M, 0.0, BESIDE_DECK_M)])), np.float64)
    if np.isfinite(bare).all():
        z = max(z, float(bare.min()))
    grade, flat = (UP_GRADE, UP_FROM_M) if least else (roads.DECK_GRADE, grading.APPROACH_FLAT_M)
    for n, at, p, top in needs:
        z = max(z, top - grade * max((abs(at - s) if n == 0 else float(dnp.hypot(*(p - pt)))) - flat, 0.0))
    return float(z)


def _ends_of(line):
    """a line's key: its ends to a decimetre, and its points"""
    return len(line), *(round(float(v), 1) for v in (*line[0][:2], *line[-1][:2]))


def _passes():
    """(the same for the bridge's own heights)"""
    import numpy as np
    import roads
    cls = next(c for c in vars(roads).values() if isinstance(c, type) and "_solve" in vars(c) and "_landing_ground" in vars(c))
    solve = cls._solve

    def _solve(self, comp, pool, ground, *a, **k):
        if type(self) is cls:
            names = self.__dict__.get("_gcls", {})
            rows = [(q, n, g) for q, v in ground.items() if q[1] == "g" for n, g in enumerate(v) if len(g) > 1]
            cars, go = [str(names.get(q)).replace("_link", "") in CARS for q, _n, _g in rows], {}
            box = _boxes(self, [g for _q, _n, g in rows])
            for q in comp:
                ln = np.asarray(pool[q][1], np.float64)[:, :2]
                near = np.flatnonzero((box[:, :2] <= ln.max(0) + UNDER_M).all(1) & (box[:, 2:] >= ln.min(0) - UNDER_M).all(1))
                for n, at in _passed(ln, [rows[n][2] for n in near], [cars[n] for n in near]).items():
                    go.setdefault(int(near[n]), []).extend(at)
            if go:
                ground = {q: list(v) for q, v in ground.items()}
                for n in sorted(go, reverse=True):
                    q, at, g = rows[n]
                    under, rest = _under_out(g, go[n])
                    ground.setdefault((q[0], "r"), []).extend(under)
                    ground[q][at:at + 1] = rest
        return solve(self, comp, pool, ground, *a, **k)
    cls._solve = _solve
    return True


def _meet(a, b):
    """whether two lines cross, or one has a point on the other"""
    from roads import _crossings_by
    return bool(_crossings_by([a], [b])[0]) or min(_foot(a, b)[0].min(), _foot(b, a)[0].min()) < JOIN_M


# ---- 14. the last look at a bridge's heights -------------------------------------------------------------------------------

LEAST_M = 4.7           # m of room every bridge gets over what it crosses, where its length lets it
KEEP_GRADES = 0.06, 0.08, 0.10          # a bridge climbs so to it, steeper only where it has no room for less
KEEP_FLAT_M = 8.0       # m either side of the crossing at the full height
KEEP_EASE_M = 8.0       # m either side its climb begins and ends in a curve
LOOSE_M = 3.0           # m: an end with no road and no other bridge this near rises with the bridge
NODE_M = 0.3            # m from where two bridges cross to a point of each: a crossing on the bridge
JOINT_NEAR_M = 12.0     # m from where two bridges join to where they lie side by side
UNLIKE_M = 1.5          # m between two bridges of one level: the higher one is the upper, nearer the longer one is
WAY_UP_M = 60.0         # m from the crossing to an end: a bridge with less has no way to rise over the other one
JOINED_M = 0.1          # m between the ends of two pieces of one bridge ...
ONWARD_COS = 0.5        # ... the one going on from the other within 60 degrees
MET_M = 0.05            # m of a step between two bridges, one going on from the other, that is left
MET_GRADE = 0.04        # such a step is eased out along the street's bridge at this grade


def _keeps():
    """Earth's last step holds a slip road's bridge at the height of the lane beside it: where that lane runs down to the ground, the
    bridge went down with it onto the streets it had been solved to clear. And a motorway's bridge gets its joint height after the
    others round it were solved. So once all of it is done, a bridge too low over a road or another bridge rises there, as far as
    the way to its ends (or to where it lies against another) lets it."""
    import grading
    import numpy as np
    import roads
    cls = next(c for c in vars(roads).values() if isinstance(c, type) and "_solve" in vars(c) and "_landing_ground" in vars(c))
    solve, tie = cls._solve, roads._tie_beside

    def _solve(self, comp, pool, ground, *a, **k):
        _who.crossed = None
        out = solve(self, comp, pool, ground, *a, **k)
        if type(self) is cls and out is not None:
            out = met(self, comp, [pool[q][1] for q in comp], out)
            _who.crossed = self, list(comp), pool, ground
        return out

    def met(self, comp, lines, zs):
        """the heights of a chain's parts, a street's bridge as high as the motorway's where one goes on from the other or begins on it:
        that one was solved with its roads, and between the two was a step in the air (13 m in Dubai)"""
        points = [np.asarray(ln, np.float64)[:, :2] for ln in lines]
        whose, at, tips = np.repeat(np.arange(len(lines)), [len(q) for q in points]), np.concatenate(points), np.concatenate([q[[0, -1]] for q in points])
        z, end = np.concatenate([np.asarray(h, np.float64) for h in zs]), np.array([float(h[e]) for h in zs for e in (0, -1)])
        near = (dnp.hypot(*(tips[:, None] - at[None]).transpose(2, 0, 1)) < NODE_M) & (whose[None] != np.repeat(np.arange(len(lines)), 2)[:, None])
        if roads.DECK_Z_HOOK is None or not (near & (np.abs(end[:, None] - z[None]) > MET_M)).any():
            return zs
        own = roads.DECK_Z_HOOK(self.frame, lines, [q[0] for q in comp])
        if own is None:
            return zs
        solved, out = np.array([h is not None for h in own])[whose], list(zs)
        for n, ln in enumerate(lines):
            for e in (0, 1) if own[n] is None else ():
                on = np.flatnonzero(near[2 * n + e] & solved)
                d = float(z[on].max()) - end[2 * n + e] if len(on) else 0.0
                if abs(d) > MET_M:
                    out[n] = np.asarray(out[n], np.float64) + eased(ln, e, d)
        return out

    def eased(ln, e, d):
        """d at one end of a part (e: the last one), less and less along it, nothing at the other"""
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(np.asarray(ln, np.float64)[:, :2], axis=0).T))]
        u = np.clip(1.0 - (s[-1] - s if e else s) / max(min(max(abs(d) / MET_GRADE, 24.0), float(s[-1])), 1.0), 0.0, 1.0)
        return d * u * u * (3.0 - 2.0 * u)

    def welded(self, comp, lines, zs, measured):
        """the heights of a chain's parts, the ends that meet all as high as the highest, or as a surveyed one or a motorway's there.
        Earth solves a chain that branches piece by piece: two pieces of one road met with a step of 1.2 m (55.7286, 37.3801)"""
        zs, tips = [np.array(z, np.float64) for z in zs], np.concatenate([np.asarray(ln, np.float64)[[0, -1], :2] for ln in lines])
        near, own = dnp.hypot(*(tips[:, None] - tips[None]).transpose(2, 0, 1)) < NODE_M, None
        for a in np.flatnonzero(near.sum(axis=1) > 1):
            by = np.flatnonzero(near[a])
            z = np.array([zs[n // 2][-(n % 2)] for n in by])
            if by[0] != a or not np.ptp(z) > MET_M:
                continue
            if own is None:
                hook = roads.DECK_Z_HOOK
                solved = None if hook is None else hook(self.frame, lines, [q[0] for q in comp])
                own = np.array([solved is not None and solved[n] is not None or measured is not None and bool(measured[n]) for n in range(len(lines))])
            top = z[own[by // 2]].max() if own[by // 2].any() else z.max()
            for n, h in zip(by, z):
                if not own[n // 2] and abs(top - h) > MET_M:
                    zs[n // 2] += eased(lines[n // 2], n % 2, top - h)
        return zs

    def _tie_beside(lines, zs, specs, measured=None, levelled=None):
        got, _who.crossed = getattr(_who, "crossed", None), None
        new = tie(lines, zs, specs, measured, levelled)
        if got is None or len(got[1]) != len(lines):
            return new
        if levelled is not None and any(levelled):      # (a tunnel's arms have their heights beside the others: kept, as surveyed)
            measured = [bool(a or b) for a, b in zip(levelled, measured if measured is not None else [False] * len(lines))]
        try:
            new = welded(*got[:2], lines, new, measured)
            return welded(*got[:2], lines, lifted(got, lines, zs, new, specs, measured), measured)
        except Exception as e:
            grading._caught(e)
            log.debug("smoothroads: a bridge's last look: %s: %s", type(e).__name__, e)
            return new

    def lifted(got, lines, zs, new, specs, measured):
        self, comp, pool, ground = got
        pts = [np.asarray(ln, np.float64)[:, :2] for ln in lines]
        old, new = [np.asarray(z, np.float64) for z in zs], [np.array(z, np.float64) for z in new]
        arcs = [np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(p, axis=0).T))] for p in pts]
        depth = self._depth(lines) if roads.bridge_profile_mode() == "curve" else None
        depth = roads.DECK_FULL_DEPTH if depth is None else float(depth)
        level = [pool[q][3] for q in comp]
        kept = [False] * len(pts) if measured is None else [bool(m) for m in measured]
        if any(kept):                           # (as surveyed: not those solved with their motorway)
            own = roads.DECK_Z_HOOK(self.frame, lines, [q[0] for q in comp]) if roads.DECK_Z_HOOK is not None else None
            kept = [m and (own is None or own[n] is None) for n, m in enumerate(kept)]
        gl = [g for q, v in ground.items() if q[1] in "gr" for g in v]
        runs, place = strung(pts, arcs, kept, ground)

        def on(n, s):                           # (a point of a part on the whole bridge)
            run, start, back = place[n]
            return run, start + (float(arcs[n][-1]) - s if back else s)

        def room(n, s):                         # (m from there to the bridge's nearer end, m of all of it)
            run, at = on(n, s)
            return min(at, runs[run][0][-1] - at), float(runs[run][0][-1])
        rows = []                               # (part, m along it, what is under it: a height, or another part and m along that; order)
        cr = roads._crossings(lines, gl) if gl else []
        apart, box = {}, _boxes(self, gl)
        for c, g, z in zip(cr, roads.fast_crossing_ground(lines, gl) if cr else (), self._ground(np.array([c[2] for c in cr])) if cr else ()):
            i, s = int(c[0]), float(c[1])
            if min(s, arcs[i][-1] - s) <= roads.AT_GRADE_REACH_M:       # (the two meet there on the ground, or do they)
                if i not in apart:
                    near = np.flatnonzero((box[:, :2] <= pts[i].max(0) + UNDER_M).all(1) & (box[:, 2:] >= pts[i].min(0) - UNDER_M).all(1))
                    apart[i] = {int(near[n]) for n in _passed(pts[i], [gl[n] for n in near], [True] * len(near))}
                if g not in apart[i]:
                    continue
            if np.isfinite(z):
                rows.append((i, s, float(z), level[i]))
        crossed = {}                            # (part, another): [(m along it to where they cross, m either side they lie over each other)]
        for i, j, si, sj in roads._deck_crossings(lines) if len(lines) > 1 else ():
            over, sin = level[i] - level[j], across(pts[i], si, pts[j], sj)
            (a, sa), (b, sb) = on(i, si), on(j, sj)
            if not over and not unmet(runs[a][1], sa, runs[b][1], sb):
                continue
            for a, b, m in ((i, j, si), (j, i, sj)):
                crossed.setdefault((a, b), []).append((m, (specs[i].width + specs[j].width) / 2 / max(sin, 0.1) + 4.0))
            if not over and sin > 0.3:          # (the higher one, else the one with the way up to it, else the longer one)
                over = float(dnp.interp(si, arcs[i], new[i]) - dnp.interp(sj, arcs[j], new[j]))
                if abs(over) <= UNLIKE_M:
                    (a, whole), (b, other) = room(i, si), room(j, sj)
                    over = a - b if min(a, b) < WAY_UP_M and abs(a - b) > KEEP_FLAT_M else whole - other
            if over:
                hi, lo, sh, sl = (i, j, si, sj) if over > 0 else (j, i, sj, si)
                order, up, low = level[hi], *(float(dnp.interp(m, arcs[n], new[n])) for n, m in ((hi, sh), (lo, sl)))
                if level[hi] == level[lo]:
                    order += 0.5
                elif up < low - UNLIKE_M and up + KEEP_GRADES[-1] * room(hi, sh)[0] < low + LEAST_M:
                    # (the map's upper one runs under the other and has no way up over it from its joint 47 m off, 25.2292, 55.2908)
                    hi, lo, sh, sl, order = lo, hi, sl, sh, order + 0.5
                rows.append((int(hi), float(sh), (int(lo), float(sl)), order))
        # (from here on by whole bridges, each of its pieces end to end)
        rows = [(*on(i, s), under if isinstance(under, float) else on(*under))
                for i, s, under, _order in sorted(rows, key=lambda r: (r[3], r[0], r[1]))]
        both = {}
        for (a, b), at in crossed.items():
            both.setdefault((place[a][0], place[b][0]), []).extend((on(a, m)[1], half) for m, half in at)
        pieces, crossed, ways_ = list(zip(arcs, new)), both, [r[2] for r in runs]
        old, new = ([along(h, way) for way in ways_] for h in (old, new))
        kept = [kept[way[0][0]] for way in ways_]
        specs = [max((specs[n] for n, _s, _b in way), key=lambda q: q.width) for way in ways_]
        comp = [{comp[n] for n, _s, _b in way} for way in ways_]
        arcs, pts, first = [r[0] for r in runs], [r[1] for r in runs], [np.array(z) for z in new]
        round_ = [(None, g) for q, v in ground.items() if q[1] in "gr" for g in v if len(g) > 1] + [(q, v[1]) for q, v in pool.items()
                                                                                                if len(v[1]) > 1] if rows else []
        round_ = round_, _boxes(self, [g for _q, g in round_])
        for i, s, under in rows:
            z = under if isinstance(under, float) else float(dnp.interp(under[1], arcs[under[0]], new[under[0]]))
            was, now = (float(dnp.interp(s, arcs[i], h[i])) for h in (old, new))
            lack = max(min(was, z + depth + roads.MIN_BRIDGE_HEADROOM_M), z + depth + LEAST_M) - now
            if kept[i] and lack >= 0.05:        # (a surveyed one no more than what is under it was raised)
                lack = min(lack, z - _bare_at(self.frame, _at(pts[i], s)) if isinstance(under, float) else 0.0 if kept[under[0]] else lack)
            if not lack >= 0.05 or now - z < -LEAST_M:       # (that far under what the map has below it: the map's own mistake)
                continue
            # (what lies beside it at one height rises with it: a slip road, and the road's other half unless that has no room to)
            best = now, ()
            for joined in (False, True):
                all_ = [r for r in beside(i, s, pts, arcs, new, specs, crossed, joined) if r[0] == i or not kept[r[0]]]
                ways = []
                for n, at, way in all_:
                    m = free_from(n, at, pts, arcs, new, specs, crossed, [r[0] for r in all_])
                    m = [v + 500.0 if v >= whole - 0.01 and (loose(q, comp[n], *round_) or carried(n, q, all_, pts, specs)) else v
                         for v, whole, q in ((m[0], at, pts[n][0]), (m[1], arcs[n][-1] - at, pts[n][-1]))]
                    if n == i and not isinstance(under, float) and under[0] == i:       # (a loop over itself)
                        e = int(under[1] > s)
                        m[e] = min(m[e], max(abs(under[1] - s) - KEEP_FLAT_M, 0.0))
                    ways.append(m[::way])
                left, right = np.min(ways, axis=0)
                top = now + lack
                for _again in range(2):         # (all of them as high as each can)
                    ups = [humped(arcs[n], new[n], at, top, *(left, right)[::way]) for n, at, way in all_]
                    top = min([top] + [float(dnp.interp(at, arcs[n], new[n] if up is None else new[n] + up)) for (n, at, _w), up in zip(all_, ups)])
                if top > best[0] + 0.3 or not joined:
                    best = top, [(r[0], up) for r, up in zip(all_, ups) if up is not None]
                if top > now + lack - 0.3:
                    break
            for n, up in best[1]:
                new[n] = new[n] + up
        out = []
        for n, (arc, z) in enumerate(pieces):
            run, at, back = place[n]
            out.append(z + dnp.interp(at + (arc[-1] - arc if back else arc), arcs[run], new[run] - first[run]))
        return out

    def strung(pts, arcs, kept, ground):
        """([(arc, points, [(part, m from the start to it, backwards)])], {part: (which of them, m, backwards)}): the bridges, those in
        pieces end to end as one, where only two pieces meet, the one going on from the other, and no road does"""
        ends = np.array([p[e] for p in pts for e in (0, -1)]).reshape(-1, 2)
        ways = np.array([p[e] - p[n] for p in pts for e, n in ((0, 1), (-1, -2))]).reshape(-1, 2)
        ways = ways / np.maximum(dnp.hypot(*ways.T), 1e-9)[:, None]
        roads_ = np.array([np.asarray(g, np.float64)[e, :2] for q, v in ground.items() if q[1] in "gr" for g in v if len(g) > 1
                           for e in (0, -1)]).reshape(-1, 2)
        next_ = {}
        for a in range(len(ends)):
            by = np.flatnonzero(dnp.hypot(*(ends - ends[a]).T) < JOINED_M)
            if (len(by) == 2 and by[0] // 2 != by[1] // 2 and kept[by[0] // 2] == kept[by[1] // 2]
                    and dnp.dot(ways[by[0]], ways[by[1]]) < -ONWARD_COS and not (dnp.hypot(*(roads_ - ends[a]).T) < LOOSE_M).any()):
                next_[a] = int(by[by != a][0])
        runs, place = [], {}
        for first in [2 * n + e for only in (True, False) for n in range(len(pts)) for e in (0, 1)
                      if not only or 2 * n + e not in next_]:      # (from an open end, then the rings)
            if first // 2 in place:
                continue
            way, end, at = [], first, 0.0
            while end is not None and end // 2 not in place:
                n = end // 2
                way.append((n, at, bool(end % 2)))
                place[n] = len(runs), at, bool(end % 2)
                at += float(arcs[n][-1])
                end = next_.get(end ^ 1)
            runs.append((along({n: s + (arcs[n][-1] - arcs[n] if back else arcs[n]) for n, s, back in way}, way), along(pts, way), way))
        return runs, place

    def along(rows, way):
        """what the pieces of a bridge have point by point, along the whole of it"""
        out = [rows[n][::-1] if back else rows[n] for n, _s, back in way]
        return np.concatenate([out[0], *(q[1:] for q in out[1:])])

    def meets(i, j, pts, arcs, specs):
        """[m along part i] where part j joins it: one begins on the other's lanes, as Earth ties them, or both have a point"""
        tips, (far, foot) = _foot(pts[j], pts[i][[0, -1]])[0], _foot(pts[i], pts[j][[0, -1]])
        return ([m for m, d in zip((0.0, float(arcs[i][-1])), tips) if d <= float(specs[j].width) / 2 + 1.0]
                + [float(m) for m, d in zip(foot, far) if d <= float(specs[i].width) / 2 + 1.0]
                + arcs[i][_foot(pts[j], pts[i])[0] < NODE_M].tolist())

    def beside(i, s, pts, arcs, zs, specs, crossed, joined):
        """[(part, m along it, 1 or -1: which way it runs)]: part i at s, and those side by side with it there at one height (joined:
        only those it joins)"""
        out = [(i, s, 1)]
        for i, s, way in out:
            p, u, z = _at(pts[i], s), _at(pts[i], s + 2.0) - _at(pts[i], s - 2.0), dnp.interp(s, arcs[i], zs[i])
            for j, q in enumerate(pts):
                if len(q) < 2 or any(j == r[0] for r in out) or any(abs(s - m) <= run for m, run in crossed.get((i, j), ())):
                    continue
                off, on = (float(v[0]) for v in _foot(q, p[None]))
                if (off < (float(specs[i].width) + float(specs[j].width)) / 2 and 0.5 < on < arcs[j][-1] - 0.5
                        and abs(dnp.interp(on, arcs[j], zs[j]) - z) < 1.0 and (not joined or meets(i, j, pts, arcs, specs))):
                    out.append((j, on, way if float(dnp.dot(u, _at(q, on + 2.0) - _at(q, on - 2.0))) >= 0 else -way))
        return out

    def carried(n, end, all_, pts, specs):
        """whether an end of part n lies on the lanes of another of those that rise: it goes up with that one"""
        return any(j != n and _foot(pts[j], end[None])[0][0] <= float(specs[j].width) / 2 + 1.0 for j, _s, _w in all_)

    def across(a, s, b, t):
        """the sine of the angle two lines cross at, s m along the one and t m along the other"""
        u, v = (_at(ln, m + 2.0) - _at(ln, m - 2.0) for ln, m in ((a, s), (b, t)))
        return abs(float(u[0] * v[1] - u[1] * v[0])) / max(float(dnp.hypot(*u) * dnp.hypot(*v)), 1e-9)

    def unmet(a, s, b, t):
        """whether two bridges of one level (the map's mistake: one lies over the other) cross with no point in common for the two"""
        p = _at(a, s)
        return (min(s, _run(a) - s, t, _run(b) - t) > roads.AT_GRADE_REACH_M
                and max(float(dnp.hypot(*(ln - p).T).min()) for ln in (a, b)) > NODE_M)

    def loose(end, own, lines, box):
        """whether nothing goes on from a bridge's end: no road, no other bridge (lines: all there are, each with its name; box: theirs)"""
        near = (box[:, :2] <= end + LOOSE_M + 0.01).all(1) & (box[:, 2:] >= end - LOOSE_M - 0.01).all(1)
        return all(q in own or float(_foot(np.asarray(g, np.float64)[:, :2], end[None])[0][0]) > LOOSE_M
                   for q, g in (lines[n] for n in np.flatnonzero(near)))

    def humped(arc, z, s, top, left, right):
        """what to add to the heights z along arc for the height top at s, on ramps no longer than left and right; None: nothing"""
        m = np.arange(-math.floor(left), math.floor(right) + 1.0)
        was, out = dnp.interp(s + m, arc, z), np.abs(m) - KEEP_FLAT_M
        free = (m >= -left + KEEP_EASE_M) & (m <= right - KEEP_EASE_M)
        if not free[m == 0].any():
            return None
        for g in KEEP_GRADES:
            add = np.maximum(top - g * np.maximum(out, 0.0) - was, 0.0)
            if add[~free].max(initial=0.0) < 0.01:
                break
        else:                       # (no higher than the way to its ends lets it)
            top = min(top, float((was + KEEP_GRADES[-1] * np.maximum(out, 0.0))[~free].min()))
            add = np.maximum(top - KEEP_GRADES[-1] * np.maximum(out, 0.0) - was, 0.0)
        if add.max() < 0.05:
            return None
        ease = np.bartlett(2 * int(KEEP_EASE_M) + 1)
        add = dnp.convolve(np.pad(np.where(free, add, 0.0), int(KEEP_EASE_M)), ease / ease.sum(), "valid")
        return dnp.interp(arc, s + m, add, left=0.0, right=0.0)

    def free_from(i, s, pts, arcs, zs, specs, crossed, with_):
        """(m back, m on) along part i from s to its ends, or to where it lies against another part it joins, at one height (not where
        they cross, nor against those that rise with_ it)"""
        a, b = 0.0, float(arcs[i][-1])
        at = np.arange(2.0, b, 4.0)
        p = np.stack([dnp.interp(at, arcs[i], pts[i][:, 0]), dnp.interp(at, arcs[i], pts[i][:, 1])], axis=1)
        for j, q in enumerate(pts):
            if j in with_ or len(q) < 2 or not len(at):
                continue
            far = (float(specs[i].width) + float(specs[j].width)) / 2
            if (q.min(0) > p.max(0) + far).any() or (q.max(0) < p.min(0) - far).any():
                continue
            off, on = _foot(q, p)
            level = np.abs(dnp.interp(on, arcs[j], zs[j]) - dnp.interp(at, arcs[i], zs[i])) < 1.0
            beside = [v for v in at[(off < (float(specs[i].width) + float(specs[j].width)) / 2) & level]
                      if all(abs(v - m) > run for m, run in crossed.get((i, j), ()))]
            if not beside:
                continue
            meet = meets(i, j, pts, arcs, specs)
            for run in np.split(beside, np.flatnonzero(np.diff(beside) > 6.0) + 1):
                if any(run[0] - JOINT_NEAR_M <= m <= run[-1] + JOINT_NEAR_M for m in meet):
                    for v in run:
                        a, b = (max(a, v), b) if v < s else (a, min(b, v))
        return s - a, b - s
    cls._solve, roads._tie_beside = _solve, _tie_beside
    return True


def _bare_at(frame, pt):
    """m up in a frame: the bare ground at a point of it, nan: nobody knows"""
    import grading
    import numpy as np
    la, lo, _ = frame.enu_to_geodetic(np.array([float(pt[0])]), np.array([float(pt[1])]), 0.0)
    if grading._ACTIVE_STORE is None:
        return math.nan
    pl = grading._ACTIVE_STORE.planners_of(la, lo)[0][0]
    e, n, _ = pl.frame.geodetic_to_enu(la, lo, 0.0)
    return float(frame.geodetic_to_enu(la, lo, np.asarray(pl._z_raw(np.stack([e, n], axis=1)), np.float64))[2][0])


# ---- 15. a railway's bridge over a road ----------------------------------------------------------------------------------

RAIL_ROOM_M = 5.0       # m from a road to the deck of a railway Earth lifts over it (its own: 3.6, by the road's bare ground)
RAIL_TRUCK_M = 5.4      # m from the road to the track on the elevation data, below which no truck passes: a deck is 1.4 m thick


SEGS_FEW = 65536        # pairs of segments tried at once
TOLD = 2000             # answers of the solver kept, some 10 MB
SQUARE_M = 32.0         # m: two lines that cross run through the same square of this size, or through two side by side


class _Under(tuple):
    """a road under a railway's bridge, of railways.coarse_underpasses"""


def _rails():
    """Where the heights are coarse Earth lifts a railway's bridge over the road under it: 3.1 m were left there (55.6408, 37.6250),
    and a truck is 4 m high. The roads' tunnels under a railway keep the room Earth gives them. Where they are fine it takes the ground
    at the bridge's ends for the track's: of a viaduct through a town, which is not in the data, that is the street, and it lay on it
    (Friedrichstrasse, 52.5202, 13.3883: 1.2 m). Earth can tell those, a switch of its own that is off: with it on, it tries each
    segment of a road against each one of a bridge, half of all the time in the middle of Tokyo, so only those near each other are tried"""
    import numpy as np
    import railways
    pieces, lay, hits, roads_by = (getattr(railways, f, None) for f in ("coarse_underpasses", "profile", "_seg_hits", "crossings"))

    def squares(lines):
        """(the SQUARE_M squares the lines run through, as numbers, which of the lines) at points no further apart than half of one"""
        p = np.concatenate(lines)[:, :2]
        which = np.repeat(np.arange(len(lines)), [len(ln) for ln in lines])
        d = np.diff(p, axis=0) * (which[1:] == which[:-1])[:, None]
        k = np.r_[(dnp.hypot(*d.T) / SQUARE_M * 2).astype(np.int64), 0] + 1
        n, d = np.repeat(np.arange(len(p)), k), np.r_[d, [[0.0, 0.0]]]
        at = p[n] + d[n] * ((np.arange(len(n)) - np.repeat(np.cumsum(k) - k, k)) / k[n])[:, None]
        i, j = np.floor(at / SQUARE_M).astype(np.int64).T
        return i * 4194304 + j, which[n]

    def near(look, b):
        """(line b, the roads of this look that share a square with it or have one beside it, the boxes of its segments)"""
        if id(b) not in look["near"]:
            on = np.unique(np.unique(squares([b])[0])[:, None] + np.array([x * 4194304 + y for x in (-1, 0, 1) for y in (-1, 0, 1)]))
            at, which = look["at"]
            ok = on[np.minimum(np.searchsorted(on, at), len(on) - 1)] == at
            look["near"][id(b)] = b, {look["ids"][n] for n in np.unique(which[ok]).tolist()}, segs(b)
        return look["near"][id(b)]

    def segs(q):
        """the boxes of a line's segments, their least x and y and their greatest, and the one round them all"""
        x, y = np.array(q[:, 0]), np.array(q[:, 1])
        low, high = [np.minimum(v[:-1], v[1:]) for v in (x, y)], [np.maximum(v[:-1], v[1:]) for v in (x, y)]
        return low, high, [float(v.min()) - 1.0 for v in low], [float(v.max()) + 1.0 for v in high]

    def touch(boxes, by):
        """the numbers of the segments (boxes: segs' of their line) that lie within a metre of the box round the line of by"""
        (x0, y0), (x1, y1) = boxes[:2]
        return np.flatnonzero((x0 <= by[3][0]) & (x1 >= by[2][0]) & (y0 <= by[3][1]) & (y1 >= by[2][1]))

    def _seg_hits(a, b):
        n, m, look = len(a) - 1, len(b) - 1, _who.__dict__.get("look")
        if n < 1 or m < 1:
            return []
        boxes = None
        if look and id(a) in look["roads"]:       # (a road of this look and a railway's bridge)
            _b, by, boxes = near(look, b)
            if id(a) not in by:
                return []
        if n * m < SEGS_FEW // 64:
            return hits(a, b)
        mine, boxes = segs(a), boxes or segs(b)
        j = touch(boxes, mine)
        i = touch(mine, boxes) if len(j) else j
        if not len(i):
            return []
        out, s = [], railways._arc(a)
        q, t = b[j], b[j + 1] - b[j]
        few = max(1, SEGS_FEW // len(j))
        for k in range(0, len(i), few):
            on = i[k:k + few]
            p, r = a[on], a[on + 1] - a[on]
            # (as Earth's: the same products, the same order)
            d0, d1 = q[None, :, 0] - p[:, None, 0], q[None, :, 1] - p[:, None, 1]
            with np.errstate(divide="ignore", invalid="ignore"):
                den = r[:, None, 0] * t[None, :, 1] - r[:, None, 1] * t[None, :, 0]
                u, v = (d0 * t[None, :, 1] - d1 * t[None, :, 0]) / den, (d0 * r[:, None, 1] - d1 * r[:, None, 0]) / den
                x, y = np.nonzero((np.abs(den) >= 1e-12) & (u >= 0.0) & (u <= 1.0) & (v >= 0.0) & (v <= 1.0))
            out += [float(w) for w in s[on[x]] + u[x, y] * (s[on[x] + 1] - s[on[x]])]
        return out

    def crossings(*a, **k):
        got = roads_by(*a, **k)
        look, lines = _who.__dict__.get("look"), [ln for ln, _h in got if len(ln) > 1]
        if look is not None and lines:
            ids = [id(ln) for ln in lines]
            look.update(roads=set(ids), ids=ids, lines=lines, at=squares(lines), near={})
        return got
    if hits is not None and roads_by is not None:
        railways._seg_hits, railways.crossings = _seg_hits, crossings
    if hasattr(railways, "FLAT_SEP_ON"):
        railways.FLAT_SEP_ON, railways.FLAT_SEP_M = True, max(RAIL_TRUCK_M, railways.FLAT_SEP_M)
    more = RAIL_ROOM_M - railways.UNDERPASS_CLEAR_M
    if more <= 0.0:
        return False

    def coarse_underpasses(*a, **k):
        was, _who.look = _who.__dict__.get("look"), {}
        try:
            return [_Under(p) for p in pieces(*a, **k)]
        finally:
            _who.look = was

    def profile(rails, ground, underpasses=()):
        underpasses = list(underpasses)
        ends = {tuple(p) for u in underpasses if isinstance(u, _Under) for p in np.asarray(u[0], np.float64)[[0, -1], :2].tolist()}

        def raised(xy):
            z = ground(xy)
            if len(z) > 2 * len(underpasses):       # (not the roads' ends: the deck's height is asked from those)
                return z
            at = [tuple(p) in ends for p in np.asarray(xy, np.float64)[:, :2].tolist()]
            return np.asarray(z, np.float64) + more * np.array(at) if any(at) else z
        return lay(rails, raised if ends else ground, underpasses)
    railways.coarse_underpasses, railways.profile = coarse_underpasses, profile
    return True


# ---- 17. lanes side by side at a ramp -----------------------------------------------------------------------------------

def _abreast():
    """Roads whose lanes lie side by side are brought to one height, all at once, each to the height its neighbour had before. Of three
    the middle one went to the first and the third to where the middle one had been: a step where they merge. The biggest road first,
    the next one to what came of it. And a road beside a ramp that climbs to its bridge rose with it, up to 3 m, and then fell back: a hump
    on the one, a sag on the other, 2 m each (47.2035, 39.7266). Once their lanes are clear of each other the two part"""
    import grading
    import numpy as np
    share, walls = grading.share_corridors, grading._wall_vertices

    def parted(plans, keys):
        """per plan: its points beside a road at another height, clear of its lanes, where the two part for good: further than one follows
        the other; None: none"""
        out, near = [], _near_plans(plans)
        for n, (_f, p) in enumerate(plans):
            by = [plans[m][1] for m in near(n) if keys[m] >= keys[n]] if 0 <= keys[n] < grading.CORRIDOR_THROUGH else []
            most, room, _cos = _steps_beside(p, by, grading.CORRIDOR_GAP_M) if by else (np.zeros(1), None, None)
            if most.max() <= grading.CORRIDOR_MAX_DIFF_M:
                out.append(None)
                continue
            on = np.zeros(len(p.xy), bool)
            for i, j in _runs(most > 0.0):
                on[i:j] = most[i:j].max() > grading.CORRIDOR_MAX_DIFF_M
            out.append(on & (room >= LAP_M))
        return out

    def _wall_vertices(p):
        on = _who.__dict__.get("parted", {}).get(id(p))
        return walls(p) if on is None else walls(p) | on

    def share_corridors(plans, specs, decks=()):
        before = list(plans)
        keys = [grading._corridor_key(p, sp, f) for (f, p), sp in zip(before, specs)]
        try:
            apart = parted(before, keys)
        except Exception as e:
            grading._caught(e)
            log.debug("smoothroads: roads that part: %s: %s", type(e).__name__, e)
            apart = [None] * len(before)

        def real(plans, specs, decks):
            _who.parted = {id(p): on for (_f, p), on in zip(plans, apart) if on is not None}
            try:
                return share(plans, specs, decks)
            finally:
                _who.parted = {}
        n = real(plans, specs, decks)
        if n < 2:
            return n                    # (nobody moved beside another that moved)
        now, first, above = list(before), list(plans), False
        for k in sorted({k for k in keys if k >= 0}, reverse=True):
            own = [i for i, key in enumerate(keys) if key == k]
            for _ in range(ABREAST_ROUNDS):     # (of equal slip roads the lower rises: the third to the second as risen)
                got = list(now)
                if above:
                    real(got, specs, decks)
                else:
                    got = first
                moved = [i for i in own if got[i] is not now[i]]
                for i in moved:
                    now[i] = got[i]
                above = above or bool(moved)
                if not moved:
                    break
        plans[:] = now
        return sum(a is not b for a, b in zip(now, before))
    grading.share_corridors, grading._wall_vertices = share_corridors, _wall_vertices
    return True


ABREAST_ROUNDS = 3      # times the slip roads of one kind side by side are brought to one height


# ---- 16. a passage under a ramp -----------------------------------------------------------------------------------------

def _roofs():
    """How much ground lies over a tunnel was read on the bare relief. Under a ramp raised since, a passage stayed the open road it was
    taken for on flat ground, and the ramp's embankment stood across it: a wall. The ramp counts as the ground over it there; its floor
    lies as it did."""
    import grading
    import numpy as np
    import roads
    cls = roads.TunnelProfiles
    solve, bare, pins, sections, sides = cls._solve, cls._raw_ground, cls._chain_pins, roads.tunnel_sections, roads.tunnel_side_ground

    def ramps(self, comp, pool, ground):
        """[(line, m from it that are under it, m from it its tunnel's mouths keep)] of the roads raised over the tunnels of comp, and
        [(line, m from it)] of those on the ground that a tunnel comes out on: it stays open that far from them"""
        gk = [(k, np.asarray(ln, np.float64)[:, :2]) for k, lines in ground.items() if len(k) == 2 and k[1] == "g"
              for ln in lines if len(ln) > 1]
        tubes = [np.asarray(pool[k][1], np.float64)[:, :2] for k in comp if len(pool[k][1]) > 1]
        tubes = [ln for ln in tubes if _run(ln) <= COVER_MAX_M]
        out, meets = [], []
        if self.raw is None or self.stage is None or not gk or not tubes:
            return None
        for (k, ln), hits in zip(gk, roads._crossings_by(tubes, [ln for _k, ln in gk])):
            hits = [(tubes[t], pt) for t, _arc, pt in hits if dnp.hypot(*(tubes[t][[0, -1]] - pt).T).min() > JOIN_M]
            if not hits:
                continue
            edge = float(self._hw.get(k, 0.0))
            half = max(edge + roads.TUNNEL_ROAD_CLEAR_M, ROOF_HALF_M)
            top = np.asarray(self._stage_ground(np.array([pt for _tube, pt in hits])), np.float64)
            # (the ground along the tunnel as far as the road is wide: a hump under its middle, its edges are fill)
            low = [np.asarray(bare(self, np.array([_at(tube, m) for m in _foot(tube, pt[None])[1][0] + np.array([-half, 0.0, half])])),
                              np.float64).min() for tube, pt in hits]
            if (top - low).max() > ROOF_RISE_M:
                # (its mouths as far out as _mouths' own, for the cutting that goes on into them: beside the ramp's own width it took
                # 0.7 m off the M-12's edge, 17 m deep)
                out.append((ln, half, max(half, edge + PIT_M + roads.PORTAL_CLEAR_M)))
        if not out:
            return None
        lo, hi = np.array([ln.min(0) for _k, ln in gk]) - roads.PORTAL_JOIN_M, np.array([ln.max(0) for _k, ln in gk]) + roads.PORTAL_JOIN_M
        for tip, way in [(_at(tube, a), _at(tube, a) - _at(tube, b)) for tube in tubes
                         for a, b in ((0.0, MOUTH_WAY_M), (_run(tube), _run(tube) - MOUTH_WAY_M))]:
            for n in np.flatnonzero((lo <= tip).all(1) & (hi >= tip).all(1)):
                (k, ln), (off, at) = gk[n], _foot(gk[n][1], tip[None])
                side = _at(ln, at[0] + MOUTH_WAY_M) - _at(ln, at[0] - MOUTH_WAY_M)
                if off[0] < roads.PORTAL_JOIN_M and abs(side[0] * way[1] - side[1] * way[0]) > 0.5 * dnp.hypot(*side) * dnp.hypot(*way):
                    meets.append((ln, max(float(self._hw.get(k, 0.0)) + roads.PORTAL_CLEAR_M, roads.SECTION_MIN_M)))
        return out, meets

    def aside(fn):
        """fn with the bare relief"""
        def run(*a, **k):
            was, _who.roofs = getattr(_who, "roofs", None), None
            try:
                return fn(*a, **k)
            finally:
                _who.roofs = was
        return run

    def _solve(self, comp, pool, ground):
        was = getattr(_who, "roofs", None), getattr(_who, "roof", None)
        _who.roofs = _who.roof = None
        try:
            _who.roofs = ramps(self, comp, pool, ground)
        except Exception as e:
            grading._caught(e)
            log.debug("smoothroads: the ramps over a tunnel: %s: %s", type(e).__name__, e)
        try:
            return solve(self, comp, pool, ground)
        finally:
            _who.roofs, _who.roof = was

    def _raw_ground(self, xy):
        z, roofs = bare(self, xy), getattr(_who, "roofs", None)
        if not roofs:
            return z
        pts, up, under = np.asarray(xy, np.float64)[:, :2], np.zeros(len(xy)), np.zeros(len(xy), bool)

        def close(ln, far):
            """(the points within far m of a line, m from it, m along it)"""
            near = np.flatnonzero((pts >= ln.min(0) - far).all(1) & (pts <= ln.max(0) + far).all(1))
            off, at = _foot(ln, pts[near]) if len(near) else (np.zeros(0), np.zeros(0))
            return near[off <= far], off[off <= far], at[off <= far]
        for ln, half, far in roofs[0]:
            on, off, at = close(ln, far)
            if len(on):
                rise = np.asarray(self._stage_ground(np.array([_at(ln, m) for m in at])), np.float64) - z[on]
                up[on] = np.maximum(up[on], np.where(rise > ROOF_RISE_M, rise, 0.0))
                under[on[off <= half]] = True
        # (a tube starts a point before the first one covered and ends at the last: there the next one too)
        up[1:] = np.where(up[1:] > 0.0, up[1:], up[:-1])
        for ln, far in roofs[1]:
            on = close(ln, far)[0]
            up[on[~under[on]]] = 0.0
        _who.roof = up
        return z + up

    def tunnel_sections(s, g, open_cover=None, full_cover=None, min_m=roads.SECTION_MIN_M, cover_g=None, *a, **k):
        up = getattr(_who, "roof", None) if getattr(_who, "roofs", None) else None
        if up is not None and len(up) == len(g) and up[1:-1].any():
            g, cover_g = np.array(g, np.float64), g if cover_g is None else cover_g
            g[1:-1] -= up[1:-1]
        return sections(s, g, open_cover, full_cover, min_m, cover_g, *a, **k)
    cls._solve, cls._raw_ground, cls._chain_pins = _solve, _raw_ground, aside(pins)
    roads.tunnel_sections, roads.tunnel_side_ground = tunnel_sections, aside(sides)
    return True


ROOF_RISE_M = 1.0       # m: a road raised this much over the ground of a tunnel is ground over it
ROOF_HALF_M = 5.0       # m each side of its line, at the least: no shorter arch is made (roads.SECTION_MIN_M)
MOUTH_WAY_M = 4.0       # m along a tunnel or a road at its mouth that show the way it runs


# ---- 10. a street in a short tunnel under a bigger road ------------------------------------------------------------------

def _mouths():
    """An underpass is mapped from edge to edge of the road above, too short for its portal, and Earth carries its tube on. The
    street's own ground still went on to the mapped end: a strip of asphalt on top of the tunnel. The mapped range grows instead,
    along the street, so that the street ends where the tube begins. Where it never comes clear of a road that runs on beside it, and
    the ground is flat, there is no way down to a tunnel: the two cross on the ground. Left a tunnel, the street kept its own height under
    a slip road coming down from its bridge: a wall of 3 m across it (55.5910, 37.7266)"""
    import numpy as np
    import roads
    real, clear = roads._level_steps, roads._clear_end

    def flat(feats, line):
        """is there too little ground over the tunnel (lon/lat) for one, in the elevation data"""
        import gradesep
        import revisit
        md = getattr(feats.__dict__.get("_bnge_neighbours"), "md", None)
        if md is None:
            return False
        s = _metric(line)
        at = np.linspace(0.0, s[-1], max(int(s[-1] / 4.0), 2) + 1)
        try:
            z = np.asarray(gradesep._dem(md).sample(dnp.interp(at, s, line[:, 1]), dnp.interp(at, s, line[:, 0]), gradesep.DEM_ZOOM), np.float64)
        except Exception as e:      # (as gradesep's own reads: made again with it)
            log.debug("smoothroads: the ground over a tunnel: %s: %s", type(e).__name__, e)
            revisit.fault()
            return False
        return bool(np.isfinite(z).all()) and float((z - dnp.interp(at, at[[0, -1]], z[[0, -1]])).max()) < roads.TUNNEL_OPEN_COVER

    def over(feats, i, lo, hi):
        """[(line, half width, whether a bigger road)] of the roads on the ground in the box lo..hi (lon/lat), of every cell it touches:
        the road above may lie wholly in the next one"""
        import mapcells
        me, hook = feats.__dict__.get("_bnge_cell"), feats.__dict__.get("_bnge_neighbours")
        layers, out = [feats], {}
        if me is not None and hook is not None:
            want = {str(c) for c in mapcells.cells_for_bbox(float(lo[1]), float(lo[0]), float(hi[1]), float(hi[0]))} - {me[0]}
            if want:
                import mapdata
                import revisit
                try:
                    near = [f for f in roads._near_layers(hook, want)
                            if f is not None and (f.__dict__.get("_bnge_cell") or " ")[0] in want]
                    if any("_bnge_fallback" in f.__dict__ or mapdata._layer_stale(f) for f in near):
                        revisit.fault(here=True)
                    layers += sorted(near, key=lambda f: f.__dict__["_bnge_cell"][0])
                except Exception as e:      # (as roads.home_copy: made again with them)
                    log.debug("smoothroads: the cells beside a tunnel: %s: %s", type(e).__name__, e)
                    revisit.fault()
        for f in layers:
            box, specs = roads._feature_boxes(f), roads._road_specs_kept(f)
            for j in np.flatnonzero((box[:, :2] <= hi).all(1) & (box[:, 2:] >= lo).all(1)):
                if specs[j] is None or str(f.ids[j]) == str(feats.ids[i]):
                    continue
                rings = [r for part in f.parts(j) for r in part if len(r) > 1]
                for g in roads.sub_polylines(rings, roads.ground_ranges(roads.raw_level_ranges(f, j))):
                    if len(g) > 1:
                        g = np.asarray(g, np.float64)[:, :2]
                        out.setdefault((str(f.ids[j]), tuple(g[0]), tuple(g[-1])),
                                       (g, specs[j].width / 2, specs[j].cls in roads.PORTAL_CLASSES))
        return list(out.values())

    def longer(feats, i, row, raw):
        """row (feature i's ranges; raw: as mapped) with the ends of its underpasses moved out until their portals are clear"""
        import grading
        import roadmesh
        ring, tube = roads._single_ring(feats, i), roads.tunnel_specs(feats)[i]
        if ring is None or tube is None:
            return row
        k = np.array([111320.0 * dmath.cos(math.radians(float(ring[0, 1]))), 111320.0])
        line, half = (ring - ring[0]) * k, tube.width / 2 + roadmesh.TUNNEL_SHOULDER + roadmesh.PORTAL_FRAME
        pit = max(sp.width / 2 + grading.shoulder(sp) for sp in (tube, roads._road_specs_kept(feats)[i]) if sp is not None)
        long, out, more = _run(line), list(row), np.arange(0.0, roads.PORTAL_EXTEND_MAX_M + 0.1)
        for n, (a, b, kind) in enumerate(row):
            if kind != "tunnel":
                continue
            limit = (row[n - 1][1] if n else 0.0) * long, (row[n + 1][0] if n + 1 < len(row) else 1.0) * long
            # (from its mapped ends: Earth moves one in from a road that runs into it, on an underpass until it is under the one above)
            mapped = [r for r in raw if r[2] == "tunnel" and r[0] < b and r[1] > a]
            ends = [max(limit[0], min([a] + [r[0] for r in mapped]) * long),
                    min(limit[1], max([b] + [r[1] for r in mapped]) * long)]
            if not 1.0 < ends[1] - ends[0] <= DIVE_MAX_M:
                continue
            under = _cut(line, *ends)
            above = [((g - ring[0]) * k, w, big) for g, w, big in over(feats, i, ring[0] + (under.min(0) - 5.0) / k,
                                                                      ring[0] + (under.max(0) + 5.0) / k)]
            if not any(roads._crosses(_cut(line, m[0] * long, m[1] * long), r[0]) for m in mapped for r in above):
                continue                    # (no underpass: an archway, a tunnel through a hill)
            above = [r for r in above if roads._crosses(under, r[0])]
            for e, way in ((0, -1.0), (1, 1.0)):
                at = ends[e] + way * more
                c, back = [np.array([_at(line, s) for s in x]) for x in (at, at - way * PIT_M)]
                side = (c - back)[:, ::-1] * [-1.0, 1.0] / np.maximum(dnp.hypot(*(c - back).T), 1e-9)[:, None]
                there = [r for r in above if _off(r[0], c[0]) >= roads.PORTAL_JOIN_M]
                off = [(_foot(ln, c)[0] - w, np.minimum(_foot(ln, c + side * half)[0], _foot(ln, c - side * half)[0]) - w,
                        np.minimum(_foot(ln, back + side * pit)[0], _foot(ln, back - side * pit)[0]) - w, big)
                       for ln, w, big in there]
                # (as roads._clear_end; else so that its cutting stays off the lanes above, askew to it too; else at least off the
                # road above: beside another that comes back to the street)
                dug = PIT_M + roads.PORTAL_CLEAR_M
                for far, room in ((grading.T_MAX, dug), (dug, dug), (MOUTH_CLEAR_M, MOUTH_CLEAR_M)):
                    good = way * (limit[e] - at) >= np.where(more > 0, MOUTH_LEFT_M, 0.0)
                    for mid, corner, inner, big in off:
                        good &= (mid >= (far if big else room)) & (corner >= roads.PORTAL_CLEAR_M)
                        good &= (inner >= roads.PORTAL_CLEAR_M) | (room < dug)
                    if good.any():
                        ends[e] = float(at[good.argmax()])
                        break
            out[n] = ends[0] / long, ends[1] / long, kind
            # (as _dives: a bigger road over its mouth, or over the cutting that goes on into it)
            if any(big and any(_off(ln, _at(line, ends[e] - way * m)) < w - 0.1 - less for e, way in ((0, -1.0), (1, 1.0))
                               for m, less in ((0.0, 0.0), (PIT_M, grading.SHOULDER_M))) for ln, w, big in above) and flat(
                                   feats, _cut(line, *ends) / k + ring[0]):
                out[n] = None
        out = [r for r in out if r is not None]
        for n in range(len(out) - 1, 0, -1):    # (two underpasses with no street to speak of left between them are one)
            (a, b, kind), (c, d, next_) = out[n - 1:n + 1]
            if kind == next_ == "tunnel" and (c - b) * long < MOUTH_GAP_M and any(r not in row for r in out[n - 1:n + 1]):
                out[n - 1:n + 1] = [(a, d, kind)]
        return out

    def _level_steps(feats, idx, inputs, steps, lidar=None):
        rows = real(feats, idx, inputs, steps, lidar)
        if steps & roads._STEP_SKEW:
            tubes = [n for n, r in enumerate(rows) if any(k == "tunnel" for _a, _b, k in r)]
            if tubes:
                rows = list(rows)
                for n in tubes:
                    rows[n] = longer(feats, idx[n], rows[n], inputs[n])
        return rows

    def _clear_end(feats, i, ring, at_start, half, race_only=False):
        whole = roads._single_ring(feats, i)        # (the street ends with its tunnel: carried on over the next one, as it was)
        if whole is None or dnp.hypot(*((whole[[0, -1]] - ring[0 if at_start else -1]) * 111320.0).T).min() < 1.0:
            return clear(feats, i, ring, at_start, half, race_only)
        return clear(feats, i, ring, at_start, half, True)      # (else moved already, with the street: a race track's band only)
    roads._level_steps, roads._clear_end = _level_steps, _clear_end
    return True


def _asks():
    """a cell's look at those around it keeps the map data it asks, for the ground over a tunnel (_mouths). For itself: gradesep loads
    roads, and where it is the first of the two it is not whole yet when the parts of roads are put in"""
    import gradesep
    hook = gradesep.neighbours_hook

    def neighbours_hook(md, *a, **k):
        run = hook(md, *a, **k)
        run.md = md
        return run
    gradesep.neighbours_hook = neighbours_hook
    return True


def _floors():
    """A tunnel mapped in pieces: where two join, Earth keeps the floor by the ground as it was. In one its street goes down to, the
    floor rose to that joint and fell again: it lies on the line between the mouths now. And a mouth that opens on a motorway's bridge
    is as high as that: on a steep bank the ground there is metres off (46.2071, 14.9020)."""
    import numpy as np
    import roads
    cls = roads.TunnelProfiles
    real, ends_ground = cls._chain_pins, cls._ends_ground

    def _ends_ground(self, xy):
        z = ends_ground(self, xy)
        if self.ends is None:
            return z
        import grading
        store = getattr(grading, "_ACTIVE_STORE", None)
        if store is None or not grading.CW_ON:
            return z
        z, la, lo = np.array(z, np.float64), *(np.asarray(v, np.float64) for v in self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.0)[:2])
        for n in range(len(z)):
            pl = store.planners_of(la[n:n + 1], lo[n:n + 1])[0][0]
            top = _deck_end(pl, np.array([float(np.asarray(v)[0]) for v in pl.frame.geodetic_to_enu(la[n:n + 1], lo[n:n + 1], 0.0)[:2]]))
            if top is not None:
                z[n] = float(np.asarray(self.frame.geodetic_to_enu(la[n:n + 1], lo[n:n + 1], np.array([top]))[2])[0])
        return z
    cls._ends_ground = _ends_ground

    def _chain_pins(self, comp, pool, ground):
        out = real(self, comp, pool, ground)
        keys = [k for k in sorted(comp) if len(pool[k][1]) > 1]
        if self.raw is None or len(keys) < 2:
            return out
        lines = [np.asarray(pool[k][1], np.float64)[:, :2] for k in keys]
        tips = np.concatenate([ln[[0, -1]] for ln in lines])            # (2 n and 2 n + 1: the ends of part n)
        near = dnp.hypot(*np.moveaxis(tips[:, None] - tips, 2, 0)) < roads.CHAIN_JOIN_M
        many = near.sum(1)
        for first in np.flatnonzero(many == 1):
            way = [int(first)]                  # the end each part is entered by, from one mouth to the other
            while many[way[-1] ^ 1] == 2 and len(way) < len(keys):
                way.append(next(int(m) for m in np.flatnonzero(near[way[-1] ^ 1]) if m != way[-1] ^ 1))
            last = way[-1] ^ 1
            at = np.cumsum([_run(lines[m // 2]) for m in way])
            if many[last] != 1 or last < first or len(way) < 2 or at[-1] > DIVE_MAX_M:
                continue
            z = np.asarray(self._ends_ground(tips[[first, last]]), np.float64)
            if not (np.asarray(self._raw_ground(tips[[first, last]]), np.float64) - z).max() > DIVE_MOUTH_M:
                continue
            for a, b, s in zip(way, way[1:], at):
                for m in (a ^ 1, b):
                    pin = list(out.get(keys[m // 2], (math.nan, math.nan)))
                    pin[m % 2] = float(np.fmin(pin[m % 2], z[0] + (z[1] - z[0]) * s / at[-1]))
                    out[keys[m // 2]] = tuple(pin)
        return out
    cls._chain_pins = _chain_pins
    return True


def _covers():
    """The ground kept over a tunnel was looked for segment by segment, without the wedge outside each bend: on a curve the road
    dug down to its portal left pits there. And it was the bare ground, under a road over the tunnel too: one in a cutting, or where the
    elevation has a wall or trees, climbed to it and dropped again at the tunnel's edges. It keeps its own bed if that is clear of the
    tunnel, and so does a street that comes out of its own tunnel beside one that is longer."""
    import grading
    import numpy as np
    import roads
    real, plain = grading._Planner._over_tunnels, grading._Planner._apply_cells

    def floors(self, keys):
        """[(point, height)]: the floor at the mouths of the tunnels of the cells keys"""
        out = []
        for k in self.covers if keys is None else keys:
            for fid, p in self.cells.get(k, ()):
                if grading.TUNNEL_TAG in str(fid) and str(fid)[-2:] in ("m0", "m1"):
                    out.append((p.xy[0 if str(fid).endswith("0") else -1], p.z[0 if str(fid).endswith("0") else -1]))
        return np.array([[q[0], q[1], z] for q, z in out], np.float64).reshape(-1, 3)

    def _over_tunnels(self, e, n, keys=None):
        if getattr(_who, "bare", False):
            return None
        got = real(self, e, n, keys)
        with self.lock:
            zones = grading._Planner._zones_of(self, self.covers, keys)
            mouths = floors(self, keys) if zones and len(e) and hasattr(_who, "over") else np.zeros((0, 3))
        if not zones or not len(e):
            return got
        mask, p = np.zeros(len(e), bool) if got is None else got, np.stack([e, n], axis=1).astype(np.float64)
        least = np.full(len(e), np.inf)
        for xy, half in zones:
            line = np.asarray(xy, np.float64)[:, :2]
            d = np.diff(line, axis=0)
            s = np.r_[0.0, np.cumsum(dnp.hypot(*d.T))]
            near = np.flatnonzero((p >= line.min(0) - half).all(1) & (p <= line.max(0) + half).all(1))
            if not len(near):
                continue
            for v in np.flatnonzero((s > grading.TUNNEL_KEEP_IN_M) & (s < s[-1] - grading.TUNNEL_KEEP_IN_M)):
                q = p[near] - line[v]
                mask[near[~mask[near] & (dnp.dot(q, d[v - 1]) >= 0) & (dnp.dot(q, d[v]) <= 0) & (dnp.hypot(*q.T) <= half)]] = True
            on = near[mask[near]]
            if len(on) and hasattr(_who, "over") and s[-1] <= COVER_MAX_M:
                # (a mouth in a cell nobody asked for: its floor is no higher than the ground there)
                far = dnp.hypot(*np.moveaxis(mouths[:, None, :2] - line[[0, -1]], 2, 0)) if len(mouths) else np.full((1, 2), np.inf)
                z = np.asarray(self._z_raw(line[[0, -1]]), np.float64).ravel() if (far.min(0) >= COVER_END_M).any() else np.zeros(2)
                z = np.where(far.min(0) < COVER_END_M, mouths[far.argmin(0), 2] if len(mouths) else z, z)
                if np.isfinite(z).all():
                    off, at = _foot(line, p[on])
                    top = z[0] + (z[1] - z[0]) * at / s[-1] + DIVE_LEAST_M + COVER_SOIL_M
                    over = on[off <= half + 0.01]
                    least[over] = np.fmax(np.where(np.isfinite(least[over]), least[over], -np.inf), top[off <= half + 0.01])
        if mask.any() and hasattr(_who, "over"):
            _who.over = np.flatnonzero(mask), least[mask], p[mask], keys, zones
        return mask if mask.any() else None

    def beds(self, p, keys, zones, lift):
        """[(how far each of the points p over tunnels is from a road's line, 1 at the edge of its lanes and inf past it, the road's
        height there, whether it runs across the tunnel under that point, its rank, the points on its lanes or right beside them)]"""
        with self.lock:
            plans = [(k, *r) for k in (self.cells if keys is None else keys) for r in self.cells.get(k, ())]

        def here(lo, hi):
            return (np.asarray(lo) <= p.max(0)).all() and (np.asarray(hi) >= p.min(0)).all()
        plans = [(k, str(f), q) for k, f, q in plans if len(q.xy) > 1 and here(q.bbox[:2], q.bbox[2:])]
        tubes = [(np.asarray(xy, np.float64)[:, :2], half) for xy, half in zones]
        tubes = [(ln, half) for ln, half in tubes if here(ln.min(0) - half, ln.max(0) + half)]
        if not plans or not tubes:
            return []
        lines = [ln for ln, _half in tubes]
        roads_ = [np.asarray(q.xy, np.float64)[:, :2] for _k, _f, q in plans]
        name = [f.split(grading.TUNNEL_TAG)[0].split("#")[0] for _k, f, _q in plans]
        # (not a street where its own tunnel begins: the piece of floor in the mouth, and what goes on from there)
        mouth = [grading.TUNNEL_TAG in f and f.endswith(("m0", "m1")) for _k, f, _q in plans]
        long = [past_border(self, k, ln) for (k, _f, _q), ln in zip(plans, roads_)]
        # (by the tunnel: a road counts as one over it for the points of a tunnel it crosses itself, or a point's height hung on which
        # others were asked with it: one road over the next tunnel, 6.7 m apart between two tiles)
        across = {(name[n], t) for t, (ln, cr) in enumerate(zip(lines, roads._crossings_by(long, lines))) for n, _s, pt in cr
                  if not mouth[n] and dnp.hypot(*(ln[[0, -1]] - pt).T).min() > JOIN_M}
        # (each only as far as it counts: the points may be those of a bridge through half a city)
        wides = [q.road_half + max(0.0, float(np.max(w)) if (w := getattr(q, "widen", None)) is not None and len(w) else 0.0) + COVER_BY_M
                 for _k, _f, q in plans]
        feet, out = [_foot_near(ln, p, max(half, *wides) + 0.2) for ln, half in tubes], []
        for f, (_k, _f, q), ln, m, reach in zip(name, plans, roads_, mouth, wides):
            off, at = _foot_near(ln, p, reach)
            if not np.isfinite(off).any():
                continue
            # (how far the nearest tunnel is, for a mouth but the one it is in: there the ground is kept only from a few metres on)
            far, kept = np.full(len(p), np.inf), np.zeros(len(p), bool)
            for (tube, wide), (o, a) in zip(tubes, feet):
                if m and _foot(tube, ln)[0].max() < JOIN_M:
                    kept |= (o <= wide) & (a > grading.TUNNEL_KEEP_IN_M) & (a < _run(tube) - grading.TUNNEL_KEEP_IN_M)
                else:
                    far = np.minimum(far, o)
            over = np.zeros(len(p), bool)
            for t, ((_ln, wide), (o, _a)) in enumerate(zip(tubes, feet)):
                if not m and (f, t) in across:
                    over |= o <= wide + 0.01
            run, wide = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))], getattr(q, "widen", None)
            half = q.road_half + (0.0 if wide is None else dnp.interp(at, run, np.asarray(wide, np.float64)))
            by = (off < half + (0.0 if m else COVER_BY_M)) & ~kept & (over | (off < far - 0.1))
            if by.any():
                out.append((np.where(by & (off < half), off / np.maximum(half, 1e-9), np.inf),
                            dnp.interp(at, run, np.asarray(q.z, np.float64)) + lift, over, q.rank, by))
        return out

    def past_border(self, k, ln):
        """a road's piece cut at the border of its cell k, some metres longer there: the tunnel under it may lie in the next cell"""
        quad = self._clip_quad(k)
        if quad is None:
            return ln
        ring = np.asarray(quad, np.float64)[:, :2]
        cut = _foot(np.concatenate([ring, ring[:1]]), ln[[0, -1]])[0] < 0.1
        for at, q in ((0, ln[1]), (-1, ln[-2])):
            if cut[at]:
                e = ln[at]
                more = (e + (e - q) / max(float(dnp.hypot(*(e - q))), 1e-9) * COVER_PAST_M)[None]
                ln = np.concatenate([more, ln] if at == 0 else [ln, more])
        return ln

    # (not apply: that asks the points of each set of cells by themselves, and _over_tunnels numbers the points of one such set)
    def _apply_cells(self, own_keys, lat, lon, base, lift, roads_only, planned_only, pinned):
        if roads_only or getattr(_who, "bare", False):
            return plain(self, own_keys, lat, lon, base, lift, roads_only, planned_only, pinned)
        _who.over = None
        try:
            out = plain(self, own_keys, lat, lon, base, lift, roads_only, planned_only, pinned)
            over = _who.over
        finally:
            del _who.over
        if over is None:
            return out
        pts, least, p, keys, zones = over
        flat = np.asarray(out, np.float64).ravel()
        _who.bare = True
        try:
            own = np.asarray(plain(self, own_keys, *(np.asarray(v, np.float64).ravel()[pts] for v in (lat, lon, base)), lift, False, planned_only,
                                   pinned), np.float64)
        finally:
            _who.bare = False
        first, bed = (np.full(len(pts), -np.inf) for _ in range(2))
        low, high = np.full(len(pts), np.inf), np.full(len(pts), -np.inf)       # (of the beds that run beside the tunnel there, and next to those)
        lanes = np.zeros(len(pts), bool)
        cuts = np.zeros(len(pts), bool)         # (on the lanes of a road over the tunnel that lies too low for it)
        for off, z, across, rank, by in beds(self, p, keys, zones, lift):
            on = rank - off / 2 > first         # (the biggest road whose lanes a point is on, then the nearest)
            first[on], bed[on] = (rank - off / 2)[on], np.where(across & (z >= least), z, -np.inf)[on]
            cuts[on] = (across & (z < least))[on]
            lanes |= np.isfinite(off) & ~across
            by = by & ~across
            low[by], high[by] = np.minimum(low, z)[by], np.maximum(high, z)[by]
        # (the ground of a street along a tunnel, as high as its own bed or between that and the next road's)
        beside = lanes & (own > low - COVER_SAME_M) & (own < high + COVER_SAME_M)
        # (and no lower than its own height, the whole lanes: over a mouth they sagged towards the pit before it)
        got = np.maximum(np.where((own < flat[pts] - 0.01) & ((own >= least) | beside), own, flat[pts]), bed)
        # (0.1 m too low, it jumped 2.3 m to the bare ground, 52.21905, 21.02537: it rises as much as the tunnel needs)
        got = np.where(cuts & (least < got), least, got)
        if (got == flat[pts]).all():
            return out
        flat = flat.copy()
        flat[pts] = got
        return flat.reshape(np.shape(out))
    for cls in [c for c in vars(grading).values() if isinstance(c, type) and vars(c).get("_over_tunnels") is real]:
        cls._over_tunnels = _over_tunnels
    grading._Planner._apply_cells = _apply_cells
    return True


COVER_MAX_M = 300.0     # m: over a longer tunnel the floor may lie otherwise than on the line between its mouths
COVER_END_M = 8.0       # m from the end of the ground kept over it to its mouth
COVER_SOIL_M = 0.6      # m from its vault to a road over it
COVER_PAST_M = 15.0     # m past its cell's border a road is looked for over a tunnel there
COVER_BY_M = 3.0        # m from a road's lanes the ground still has its height
COVER_SAME_M = 0.6      # m the ground on a road's lanes may be off its height (two cells' plans of it meet at their border)


DIVE_MAX_M = 150.0      # m: tunnels this short; a longer one Earth buries itself, its ramps inside (roads.BURY_RUN_M)
DRAFT_M = 400.0         # m round one of a highway: the roads that matter for the heights of those over it
DIVE_GRADE = 0.06       # the street's ramps at their steepest ...
DIVE_FAST = 0.045       # (a highway's)
DIVE_SIDE = 0.10        # ... and those of the streets that meet it there
DIVE_EASE_M = 8.0       # m over which a side street leaves its joint
DIVE_REACH_M = 220.0    # m of roads round a tunnel its ramps may take
DIVE_TOP = {"motorway", "trunk", "primary", "secondary", "tertiary"}    # what it goes under: a passage in a house has only yards
DIVE_LOW = "long", "a fork or a ring under the ground", "the elevation data has its cutting"   # low without a dive
TWIN_M = 25.0           # m between the two carriageways of one street
DIVE_MORE = 3.0         # times its own two ramps: no more road than this goes down round a tunnel
DIVE_HIGH_M = 4.5       # m of room in the tunnel (Earth's own 5 m on the bigger roads) ...
DIVE_SOIL_M = 1.0       # ... and over its vault, up to the road above
LANES_M = 8.0           # m from a road's line on the map to the line Earth draws it on, at the most
DIVE_MOUTH_M = 1.0      # m a mouth lies under the ground as it was, where its street goes down to it
DIVE_LEAST_M = 4.6      # m: with less over its floor Earth draws no tunnel, or one too low for a van
MOUTH_LEFT_M = 3.0      # m of the street left on the ground before a longer tunnel
MOUTH_CLEAR_M = 3.0     # m between a tunnel's mouth and the lanes over it, at the least ...
PIT_M = 6.0             # ... and more: the cutting before a mouth goes on this far into the tunnel, and keeps a metre from those lanes
MOUTH_GAP_M = 10.0      # m: no shorter pit between two of them on one street
GATE_M = 1.0            # m: lanes beside a mouth this much higher or lower do not meet the street there
BESIDE_M = 5.0          # m between the lines of two streets: nearer, they lie at one height; at two, each needs its own lane
BESIDE_COS = 0.7        # (going the same way: within 45 degrees)
LEVEL_M = 1.5           # m: with more than this between them on the bare ground they are at two already
LEVEL_ROAD_M = 0.5      # m: two roads this near one height are at one
HOLD_RANK = 114         # Earth's grade rank of a primary: from here down the highest road at a point holds its whole carriageway
LANE_M = 1.5            # m: no street is made narrower than this each side of its line
WALL_M = 0.5            # m of a wall between two, on each one's side
KEPT_X = 32             # times as long as it took: the longest that what was made short of something is used before it is made again


def _kept(pl, name, key, make):
    """make(), once for a planner and a key. What it read short is said again to each reader, as Earth does: of the lidar for good, of
    anything else for FACTS_SHORT_S, then it is made again. Short still, it waits twice as long as it took, then four times and so on up
    to KEPT_X: a draft of a whole cell, 20 s of work, was made 129 times over in the middle of Tokyo"""
    import revisit
    from roads import FACTS_SHORT_S
    memo = pl.__dict__.setdefault(name, {})
    got = memo.get(key)
    if got is None or got[2] and time.monotonic() - got[3] > got[4]:
        t = time.monotonic()
        with revisit.scope() as b:
            out = make()
        if b.until is None:
            if len(memo) > 4096:
                memo.clear()
            now, again = time.monotonic(), 0 if got is None else got[5] + 1
            memo[key] = out, bool(b.lidar), b.n, now, max(FACTS_SHORT_S, (now - t) * min(2 ** again, KEPT_X) if again else 0.0), again
        return out
    if got[1]:
        revisit.fault(lidar=True)
    if got[2]:
        revisit.carry(got[2])
    return got[0]


def _digest(*what):
    """a key of lines, names and numbers, and of lists of them, by what they hold"""
    import numpy as np
    h = hashlib.blake2b(digest_size=16)

    def add(q):
        if isinstance(q, (list, tuple)):
            h.update(b"[%d" % len(q))
            for v in q:
                add(v)
        elif isinstance(q, np.ndarray):
            h.update(repr((q.shape, q.dtype.str)).encode())
            h.update(np.ascontiguousarray(q))
        else:
            h.update(repr(q).encode() + b",")
    add(what)
    return h.digest()


def _tunnel_rows(feats):
    """[(road id, part, lon/lat points, spec, as mapped)]: the drawn roads' tunnels of a map cell's layer, read once a layer. As mapped:
    the lines the map has under the ground: Earth's own may go on under the next street (an archway to a yard)"""
    import numpy as np
    import roads
    if feats is None or not len(feats) or "class" not in feats.attrs:
        return []

    def make():
        out = []
        for i in range(len(feats)):
            tag = [(a, b) for a, b, k in roads.tag_level_ranges(feats, i) if k == "tunnel"]
            if not tag or roads.tunnel_specs(feats)[i] is None:
                continue
            rings = [r for part in feats.parts(i) for r in part if len(r) > 1]
            mapped = [np.asarray(m, np.float64)[:, :2] for m in roads.sub_polylines(rings, tag) if len(m) > 1]
            out += [(str(feats.ids[i]), str(j), np.asarray(ring, np.float64), roads.tunnel_specs(feats)[i], mapped)
                    for j, ring in roads._keyed(roads.TunnelProfiles.keys_of, roads.tunnel_parts, feats, i) if len(ring) > 1]
        return out
    return roads._layer_memo(feats, "_smoothroads_tunnels", make)


def _cells_at(pl, lo, hi):
    """the map cells a box of a planner's frame touches"""
    import mapcells
    import numpy as np
    la, lon, _ = pl.frame.enu_to_geodetic(np.array([lo[0], hi[0], lo[0], hi[0]]), np.array([lo[1], lo[1], hi[1], hi[1]]), 0.0)
    la, lon = np.asarray(la), np.asarray(lon)
    return sorted(set(mapcells.cells_for_bbox(float(la.min()), float(lon.min()), float(la.max()), float(lon.max()))), key=str)


def _tunnels(pl, lo, hi):
    """[(key, line, spec, as mapped)] of the drawn tunnels of the cells the box touches, each once: another cell's copy of one may
    have another key, or end where that cell does"""
    import numpy as np
    out = {}

    def here(ll):
        e, n, _ = pl.frame.geodetic_to_enu(ll[:, 1], ll[:, 0], 0.0)
        return np.stack([np.asarray(e, np.float64), np.asarray(n, np.float64)], axis=1)
    for k in _cells_at(pl, lo, hi):
        # (kept as long as Earth keeps the cell's roads: the layer itself is soon thrown out and read again, a second or two each time)
        for fid, j, ll, spec, mapped in _kept(pl, "_smooth_tunnels", (str(k), id(pl._cell_enu(k))), lambda: _tunnel_rows(
                pl.md.cell(k, layers=("roads",), kind="demand").layers.get("roads"))):
            ln = here(ll)
            had = next((k_ for k_, (l_, _s, _m) in out.items() if k_[0] == fid and
                        (_off(l_, _at(ln, _run(ln) / 2)) < 1.0 or _off(ln, _at(l_, _run(l_) / 2)) < 1.0)), None)
            if had is None or _run(ln) > _run(out[had][0]) + 0.01:
                out.pop(had, None)
                out[fid, j] = ln, spec, [here(m) for m in mapped]
    return [(k,) + out[k] for k in sorted(out)]


def _bores(pl, lo, hi):
    """[(line, as mapped)] of the drawn tunnels the box touches, those of the same cells looked up once a region"""
    import numpy as np
    had, key = _who.table.setdefault("bores", {}), tuple(str(k) for k in _cells_at(pl, lo, hi))
    if key not in had:
        had[key] = [(q[1], q[3], *(f(np.concatenate([q[1], *q[3]]), 0) for f in (np.min, np.max))) for q in _tunnels(pl, lo, hi)]
    return [(ln, m) for ln, m, a, b in had[key] if (a <= hi).all() and (b >= lo).all()]


def _gates():
    """A street in an underpass ends at the tunnel's mouth, the lanes that stay above close beside it. Earth takes every end within
    3 m of a carriageway for a junction and pulls it up to that road: a hump of 4 m before the tunnel. An end at a mouth that no road
    touches, with lanes beside it over a metre higher or lower, keeps its height."""
    import grading
    import numpy as np
    cls = next(c for c in vars(grading).values() if isinstance(c, type) and "_make_cell_roads" in vars(c))
    make, junctions, guard = cls._make_cell_roads, grading._Junctions, grading.grade_guard

    def _make_cell_roads(self, key):
        was = getattr(_who, "cell", None)
        _who.cell = self, key, []
        try:
            return make(self, key)
        finally:
            _who.cell = was

    def mouths():
        """(n, 2): the ends of the tunnels round the cell being planned"""
        pl, key, got = getattr(_who, "cell", None) or (None, None, [()])
        if not got:
            box = pl._clip_box(key)
            got.append(() if box is None else np.array([q for t in _tunnels(pl, np.array(box[:2]), np.array(box[2:]))
                                                        for q in t[1][[0, -1]]]))
        return got[0]

    def beside(plans):
        """[(plan, 0 or -1)]: the ends at a mouth with another road's lanes beside them and none that meets them"""
        at, out = mouths(), []
        if not len(at):
            return out
        lines = [np.asarray(p.xy, np.float64)[:, :2] for p in plans]
        for n, p in enumerate(plans):
            for e in (0, -1):
                q = lines[n][e]
                if p.abut[e] or dnp.hypot(*(at - q).T).min() > JOIN_M * 2:
                    continue
                near = []
                for m, o in enumerate(plans):
                    if m != n and len(lines[m]) > 1 and o.bbox[0] <= q[0] <= o.bbox[2] and o.bbox[1] <= q[1] <= o.bbox[3]:
                        (d,), (s,) = _foot(lines[m], q[None])
                        if d <= o.road_half + grading.JUNCTION_REACH_M:
                            run = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(lines[m], axis=0).T))]
                            near.append((d, abs(float(dnp.interp(s, run, o.z)) - float(p.z[e]))))
                if near and min(d for d, _h in near) > grading.UNDER_NODE_M and max(h for _d, h in near) > GATE_M:
                    out.append((n, e))
        return out

    def _Junctions(plans, *a, **k):
        js = junctions(plans, *a, **k)
        try:
            for n, e in beside(plans):
                js.abut[n, e] = 1           # (as a bridge's end: snapped to nothing)
        except Exception as e:
            grading._caught(e)
            log.debug("smoothroads: mouths: %s: %s", type(e).__name__, e)
        try:
            for n, e, m in passing(plans, 0.0):
                js.xy[js.off[n]:js.off[n + 1]] = short(plans[n], e, m)
        except Exception as e:
            grading._caught(e)
            log.debug("smoothroads: past a bridge's end: %s: %s", type(e).__name__, e)
        return js

    def short(p, e, m):
        """plan p's points with its end e m short, those of its last stretch drawn together"""
        ln = np.array(p.xy, np.float64)[:, :2]
        long, s = _run(ln), np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
        way = long - s if e == 0 else s
        reach = min(10 * m, long)
        way = np.minimum(way, long - reach + (way - (long - reach)) * (1 - m / reach))
        return _at(ln, long - way if e == 0 else way)

    def passing(plans, more):
        """[(plan, 0 or -1, m)]: a street under a bridge passes a few metres past the end of its ramp, no more than the ramp's half width
        and more from it: Earth takes it for one that crosses the ramp, or that the ramp runs into, and lifts it up to the bridge. With
        its end m short the ramp is far enough from it"""
        out = []
        boxes = np.array([p.bbox for p in plans], np.float64).reshape(-1, 4)
        for n, p in enumerate(plans):
            for e in (0, -1):
                if not p.abut[e] or len(p.xy) < 2:
                    continue
                ln = np.asarray(p.xy, np.float64)[:, :2]
                q, long, need = ln[e], _run(ln), 0.0
                near = (boxes[:, :2] - 20.0 <= q).all(1) & (boxes[:, 2:] + 20.0 >= q).all(1)
                for m in np.flatnonzero(near).tolist():
                    if m == n or len(plans[m].xy) < 2:
                        continue
                    o = np.asarray(plans[m].xy, np.float64)[:, :2]
                    (d,), (s,) = _foot(o, q[None])
                    # (a street's junctions look for the ramps within their half width, a ramp's end for the streets within theirs)
                    lim = more + (float(p.road_half) if not more else float(plans[m].road_half))
                    if not grading.UNDER_NODE_M < d <= lim or not grading.JUNCTION_END_M < s < _run(o) - grading.JUNCTION_END_M:
                        continue
                    if _foot(ln, _at(o, s)[None])[0][0] < d - 0.05 or _meet(ln, o):
                        continue
                    back = np.arange(0.0, min(long / 2, 2 * lim) + 0.1, 0.25)
                    far = _foot(o, _at(ln, back if e == 0 else long - back))[0] > lim + 0.05
                    if far.any():
                        need = max(need, float(back[far.argmax()]))
                if need:
                    out.append((n, e, need))
        return out

    def grade_guard(plans, specs, bases, skip=()):
        try:
            for n, e in beside(plans):
                bases = list(bases)
                bases[n] = np.array(bases[n], np.float64)
                bases[n][e] = np.nan        # (it ties an end to the roads whose own ground is near its own there: to none)
        except Exception as e:
            grading._caught(e)
            log.debug("smoothroads: mouths: %s: %s", type(e).__name__, e)
        try:
            by = {n: copy.copy(plans[n]) for n, _e, _m in passing(plans, grading.GUARD_REACH_M)}
            for n, e, m in passing(plans, grading.GUARD_REACH_M) if by else ():
                by[n].xy = short(by[n], e, m)
        except Exception as e:
            grading._caught(e)
            by = {}
            log.debug("smoothroads: past a bridge's end: %s: %s", type(e).__name__, e)
        try:
            more = _beyond(*_who.cell[:2], plans, specs, bases)
        except Exception as e:
            grading._caught(e)
            more = []
            log.debug("smoothroads: roads past the cell: %s: %s", type(e).__name__, e)
        got = guard([by.get(n, p) for n, p in enumerate(plans)] + [p for p, _sp in more], list(specs) + [sp for _p, sp in more],
                    list(bases) + [np.array(p.z, np.float64) for p, _sp in more], skip)
        for n, p in by.items():
            plans[n].z = p.z
        return got
    cls._make_cell_roads, grading._Junctions, grading.grade_guard = _make_cell_roads, _Junctions, grade_guard
    return True


BEYOND_M = 1.0          # m: a ramp still this high at its end past the cell's border has the roads that meet it there planned too ...
TOP_M = 30.0            # m: ... unless a bridge ends this near: the ramp's top, what meets it there is as high


def _beyond(pl, key, plans, specs, bases):
    """[(plan, spec)] of the roads that meet a raised ramp at its end in another cell. Each cell brings its ramps down to the crossings it
    knows: of a ramp over the border the one half was brought down to its crossing, the other was not, a step of 3 m between the two.
    Not of a motorway's slip road: it was solved with all it meets, on both sides of the border. Nor of a ramp's top, 6 m from its bridge:
    the roads there, on the bare ground as they are here, bent every road round it (55.5914, 37.7296)"""
    import grading
    import mapcells
    import numpy as np
    solved = ("motorway", "trunk") if grading.CW_ON else ()
    at = [np.asarray(p.xy, np.float64)[e, :2] for p, sp, b in zip(plans, specs, bases) for e in (0, -1)
          if len(b) == len(p.z) and not p.abut[e] and float(p.z[e]) - float(b[e]) > BEYOND_M
          and str(getattr(sp, "cls", "")).removesuffix("_link") not in solved]
    if not at:
        return []
    la, lo, _ = pl.frame.enu_to_geodetic(np.array([q[0] for q in at]), np.array([q[1] for q in at]), 0.0)
    cells = [mapcells.cell_of(float(a), float(b)) for a, b in zip(np.asarray(la), np.asarray(lo))]
    here = {_ends_of(np.asarray(p.xy, np.float64))[1:] for p in plans}
    rows = {}
    for q, k in zip(at, cells):
        if k == key or any(dnp.hypot(*(np.asarray(c["ends"], np.float64).reshape(-1, 2) - q).T).min(initial=TOP_M) < TOP_M
                           for c in (pl._cell_enu(n) for n in _cells_at(pl, q - TOP_M, q + TOP_M))):
            continue
        for xy, _sigma, _rid, ring, spec, fid, _piece in pl._chain_cands(k):
            if dnp.hypot(*(np.asarray(xy)[[0, -1], :2] - q).T).min() < grading.UNDER_NODE_M and _ends_of(xy)[1:] not in here:
                rows[fid, _ends_of(xy)] = ring, spec
    if not rows:
        return []
    names = sorted(rows, key=str)
    parts = [rows[k] for k in names]
    got = grading.plan_roads(pl.frame, parts, pl.elev, None, None, None, coarse=pl._coarse(key))
    got = [(fid, p, sp) for (fid, _e), p, (_ring, sp) in zip(names, got, parts) if p is not None]
    new, specs = [(fid, p) for fid, p, _sp in got], [sp for _f, _p, sp in got]
    if grading.CW_ON:
        pl._apply_carriageways(new, specs)
    return [(p, sp) for (_f, p), sp in zip(new, specs)]


class _Net:
    """The streets that go down to a tunnel. roads [(line, same)]: those that may (same: of the tunnel's own class; another climbs back
    steeper), parts: the tunnel's lines, stays: the lines of what keeps its height. A road is cut where another ends on it or crosses it;
    the pieces meet at joints, tol apart at most, and a joint on what stays, stays. Two that leave one another at a few degrees go down
    together until they are BESIDE_M apart, and one beside what stays keeps its height so long: where the ground (its heights at points)
    has the two at one level"""

    def __init__(self, roads, parts, stays, tol, ground=None, grade=DIVE_GRADE):
        import numpy as np
        from roads import _crossings_by
        self.grade = grade
        lines = [ln for ln, _same in roads]
        tips = np.concatenate([ln[[0, -1]] for ln in lines + parts + stays])
        cuts = []
        for ln in lines:
            off, s = _foot(ln, tips)
            cuts.append(s[off < tol].tolist())
        for g, hits in enumerate(_crossings_by(lines, lines + stays) if lines else ()):
            for n, s, _pt in hits:
                if n != g:
                    cuts[n].append(float(s))
        every = lines + stays
        lo, hi = (np.array([f(ln, axis=0) for ln in every]).reshape(-1, 2) for f in (np.min, np.max))
        near = [(n, s, m, at) for n, ln in enumerate(lines)
                for m in np.flatnonzero((lo <= hi[n] + BESIDE_M).all(1) & (hi >= lo[n] - BESIDE_M).all(1)).tolist() if m != n
                for s, at in _beside(ln, every[m], tol)]
        a, b = (np.array([_at(every[r[k]], r[k + 1]) for r in near]).reshape(-1, 2) for k in (0, 2))
        flat = np.ones(len(near), bool) if ground is None or not near else np.abs(ground(a) - ground(b)) < LEVEL_M
        near = [(r, p, q) for r, p, q, f in zip(near, a, b, flat) if f]
        for (n, s, m, at), _p, _q in near:
            cuts[n].append(s)
            if m < len(lines):
                cuts[m].append(at)
        self.pieces = []                # (its road, from m, line, length); the tunnel's parts last
        for n, ln in enumerate(lines):
            long, at = _run(ln), [0.0]
            for s in sorted(cuts[n]):
                if at[-1] + tol < s < long - tol:
                    at.append(s)
            self.pieces += [(n, a, _cut(ln, a, b), b - a) for a, b in zip(at, at[1:] + [long])]
        # (a lane beside the street climbs as the street does, not as one that leaves it)
        by = {}
        for (n, _s, m, _at_), _p, _q in near:
            if m < len(lines) and roads[m][1]:
                by.setdefault(n, set()).add(m)
        self.first, self.same = len(self.pieces), [roads[n][1] or any(_off(lines[m], _at(ln, long / 2)) < BESIDE_M for m in by.get(n, ()))
                                                   for n, _a, ln, long in self.pieces] + [True] * len(parts)
        self.pieces += [(None, 0.0, ln, _run(ln)) for ln in parts]
        joints, ends = np.empty((0, 2)), []
        for q in np.concatenate([p[2][[0, -1]] for p in self.pieces]):
            d = dnp.hypot(*(joints - q).T)
            if not len(d) or d.min() >= tol:
                joints, d = np.vstack([joints, q]), np.r_[d, 0.0]
            ends.append(int(d.argmin()))
        self.ends = np.array(ends).reshape(-1, 2)

        def joint(q):
            return int(dnp.hypot(*(joints - q).T).argmin())
        self.links = {(joint(p), joint(q)) for r, p, q in near if r[2] < len(lines)}      # (at one height, m apart)
        tube, open_ = np.bincount(self.ends[self.first:].ravel(), minlength=len(joints)), np.zeros(len(joints), bool)
        open_[self.ends[:self.first].ravel()] = True
        self.stay = np.zeros(len(joints), bool)
        for ln in stays:
            self.stay |= _foot(ln, joints)[0] < tol
        self.stay[[joint(p) for r, p, _q in near if r[2] >= len(lines)]] = True
        self.stay &= open_ | (tube == 1)        # (not where two parts of the tunnel meet, under what stays)
        self.down = self._ways(np.flatnonzero(tube == 1), [self._along(n, p[3]) for n, p in enumerate(self.pieces[:self.first])],
                               self.stay)
        self.down[self.stay] = np.inf           # (nor down again beyond it)
        self.up = self._ways(np.flatnonzero(self.stay), [p[3] for p in self.pieces], None)

    def _along(self, n, m):
        """m metres from a joint along piece n, as its ramp counts them"""
        return m if self.same[n] else DIVE_SIDE / self.grade * (dnp.hypot(m, DIVE_EASE_M) - DIVE_EASE_M)

    def _ways(self, start, long, past):
        """the least way to each joint from the joints start, piece n being long[n] m; not on from the joints past"""
        import heapq
        import numpy as np
        by = {}
        for n, m in enumerate(long):
            for a, b in (self.ends[n], self.ends[n][::-1]):
                by.setdefault(int(a), []).append((int(b), m))
        for a, b in self.links:
            by.setdefault(a, []).append((b, 0.0))
            by.setdefault(b, []).append((a, 0.0))
        way, todo = np.full(len(self.stay), np.inf), [(0.0, int(n)) for n in start]
        way[start] = 0.0
        while todo:
            d, a = heapq.heappop(todo)
            if d > way[a] or past is not None and past[a]:
                continue
            for b, m in by.get(a, ()):
                if d + m < way[b]:
                    way[b] = d + m
                    heapq.heappush(todo, (d + m, b))
        return way

    def drop(self, n, s, deep):
        """how much lower piece n goes s m along it (<= 0), the tunnel deep m down"""
        import numpy as np
        from grading import UNDER_FLAT_M
        (a, b), left = self.ends[n], self.pieces[n][3] - s
        way = np.zeros(len(s)) if n >= self.first else np.minimum(self.down[a] + self._along(n, s),
                                                                  self.down[b] + self._along(n, left))
        ramp = deep / 2 * (1 + dnp.cos(np.pi * np.clip((way - UNDER_FLAT_M) * 2 * self.grade / (deep * np.pi), 0.0, 1.0)))
        room = DIVE_SIDE * (dnp.hypot(np.minimum(self.up[a] + s, self.up[b] + left), DIVE_EASE_M) - DIVE_EASE_M)
        low, high = np.minimum(ramp, room), np.maximum(np.maximum(ramp, room), 1e-9)
        return -low * dnp.power(1 + dnp.power(low / high, 8.0), -0.125)         # (the lesser of the two, the corner between them rounded)

    def share(self, deep):
        """how many times the ramps of one street all that goes down is"""
        import numpy as np
        from grading import UNDER_FLAT_M
        down = sum(-self.drop(n, np.linspace(0.0, p[3], 2 + int(p[3] / 5)), deep).mean() * p[3]
                   for n, p in enumerate(self.pieces[:self.first]))
        return down / (2 * deep * (UNDER_FLAT_M + deep * math.pi / (4 * self.grade)))


def _dives():
    """The map has a street in a short tunnel under a highway. Where the elevation data is flat, the tunnel's ends and the highway
    lie at one height: Earth lifted the highway over it (8 m on Kashirskoye shosse) or, told not to, drew the street level across
    it. A real street goes down to its tunnel, so its approaches do here; what is between them is then a tunnel. The roads over it, the
    bigger ones and the rails keep their height, and a street with no room for its ramps between them stays level."""
    import grading
    import mapcells
    import numpy as np
    import railroadseam
    import roads
    import seatiles
    cls = next(c for c in vars(grading).values() if isinstance(c, type) and "_lower_underpasses" in vars(c))
    real, hairpins, rank, pieces = cls._lower_underpasses, grading.hairpin_cores, grading.JUNCTION_RANK, cls._near_cell

    class Drawn(BaseException):
        """a draft is as far as it is needed (no Exception: Earth goes on after each of those)"""

    def around(self, key):
        """[(west, south, east, north)] the only places a cell's draft is for: round the short tunnels of its highways"""
        box, out = self._clip_box(key, DIVE_MAX_M), []
        for _k, ln, sp, _m in _tunnels(self, np.array(box[:2]), np.array(box[2:])) if box is not None else ():
            if str(sp.cls) in ("motorway", "trunk") and _run(ln) <= DIVE_MAX_M:
                (a, b), (c, d) = ln.min(0) - DRAFT_M, ln.max(0) + DRAFT_M
                la, lo, _ = self.frame.enu_to_geodetic(np.array([a, c, c, a]), np.array([b, b, d, d]), 0.0)
                out.append((np.min(lo), np.min(la), np.max(lo), np.max(la)))
        return out

    def _near_cell(self, ring, box):
        only = _who.__dict__.get("only")
        if only is not None and box == only[0]:
            (a, b), (c, d) = ring[:, :2].min(0), ring[:, :2].max(0)
            if not any(a <= e and c >= w and b <= n and d >= s for w, s, e, n in only[1]):
                return []
        return pieces(self, ring, box)

    def plain(self, key):
        """{road: [(line, heights)]} of a cell's roads round the tunnels of its highways as Earth builds them, before any goes down to one"""
        def make():
            was = _who.__dict__.get("plain"), _who.__dict__.get("only")
            _who.plain, _who.only = key, (self._clip_box(key), around(self, key))
            try:
                got = stage(self, key)
            except Drawn as e:
                got = None, e.args[0]
            finally:
                _who.plain, _who.only = was
            out = {}
            for fid, p in got[1] if got is not None else ():
                if len(p.xy) > 1:
                    out.setdefault(fid, []).append((np.array(p.xy, np.float64)[:, :2], np.array(p.z, np.float64)))
            return out
        return _kept(self, "_smooth_plain", key, make)

    def built(self, fid, pt):
        """m: how high Earth builds road fid at pt, or None"""
        la, lo, _ = self.frame.enu_to_geodetic(np.array([float(pt[0])]), np.array([float(pt[1])]), 0.0)
        best, pt = None, np.asarray(pt, np.float64)[:2]
        for xy, z in plain(self, mapcells.cell_of(float(la[0]), float(lo[0]))).get(fid, ()):
            if (xy.min(0) - LANES_M <= pt).all() and (xy.max(0) + LANES_M >= pt).all():
                (off,), (at,) = _foot(xy, pt[None])
                if off < LANES_M and (best is None or off < best[0]):
                    best = off, float(dnp.interp(at, np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))], z))
        return None if best is None else best[1]

    def dive(self, parts):
        """(the net of its streets, their ids, how deep it goes) of one tunnel, parts [(key, line, spec, as mapped)] joined end to end, or
        why it stays"""
        long, tun, kind = [_run(p[1]) for p in parts], [p[1] for p in parts], {str(p[2].cls) for p in parts}
        mapped = [m for p in parts for m in p[3]
                  if _off(m, _at(p[1], _run(p[1]) / 2)) < 1.0 or _off(p[1], _at(m, _run(m) / 2)) < 1.0]
        fast = bool(kind & {"motorway", "trunk"})       # (a highway goes down no more than it must: by the roads over it as built)
        # (as mapped too: Earth takes the ends of one that is long out from under the roads that run into it)
        if max(sum(long), sum(_run(m) for m in mapped)) > DIVE_MAX_M:
            return DIVE_LOW[0]
        pts = np.concatenate(tun)
        lo, hi = pts.min(0) - DIVE_REACH_M, pts.max(0) + DIVE_REACH_M
        ground, rails, decks = {}, [], []       # (decks: the points where bridges end)

        def here(ln):
            return len(ln) > 1 and (ln.max(0) >= lo).all() and (ln.min(0) <= hi).all()
        for k in _cells_at(self, lo, hi):
            c = self._cell_enu(k)
            for (ln, half, cl), (fid, j, how) in zip(c["ground"], c["ground_ids"]):
                ln = np.asarray(ln, np.float64)[:, :2]
                if here(ln) and cl not in grading.UNGRADED and ((fid, j) not in ground or len(ln) > len(ground[fid, j][0])):
                    ground[fid, j] = ln, half, str(cl), how
            rails += [ln for ln in (np.asarray(r, np.float64)[:, :2] for r in c.get("rail_ground", ())) if here(ln)]
            decks += [np.array([q, q], np.float64)[:, :2] for q in c["ends"] if (q[:2] >= lo).all() and (q[:2] <= hi).all()]
        ids = sorted(ground, key=str)
        roads_ = [ground[g] for g in ids]

        def height(n, s):               # of road n's ground, s m along it, or of the highway solved there
            z = built(self, ids[n][0], _at(roads_[n][0], s)) if fast else None
            if z is None and roads_[n][2] in ("motorway", "trunk"):
                z = _joint_z(self, _at(roads_[n][0], s))
            return z if z is not None else float(self._under_ground([roads_[n][0]], [roads_[n][3]], [(0, s, 0.0)])[0])

        def under(pt):                  # does the map itself have a tunnel there
            return any(_off(m, pt) < 1.0 for m in mapped)
        over, tops, big = [], set(), False      # (part, arc m, height over it); the roads over it; is a bigger one, or a railway
        for n, cr in enumerate(roads._crossings_by(tun, [r[0] for r in roads_])):
            for p, arc, pt in cr:
                if 3.0 < arc < long[p] - 3.0:
                    over.append((p, arc, height(n, _arc(roads_[n][0], pt))))
                    tops.add(n)
                    big = big or roads_[n][2] in DIVE_TOP and under(pt)
        for cr in roads._crossings_by(tun, rails):
            for p, arc, pt in cr:
                if 3.0 < arc < long[p] - 3.0:
                    over.append((p, arc, float(self._z_raw(np.asarray(pt, np.float64)[None])[0])))
                    big = big or under(pt)
        if not big:
            return "no bigger road over it"
        # its line from end to end, by the ground of the roads that lead to it
        ends = [(p, e, tun[p][-e]) for p in range(len(tun)) for e in (0, 1)
                if not any(dnp.hypot(*(ln[[0, -1]] - tun[p][-e]).T).min() < JOIN_M * 2 for m, ln in enumerate(tun) if m != p)]
        if len(ends) != 2:
            return DIVE_LOW[1]
        for p, e, q in ends:                    # (its cutting goes on PIT_M into it)
            low = _at(tun[p], long[p] - PIT_M if e else PIT_M)
            if any(_off(roads_[n][0], v) < roads_[n][1] - 0.1 - w for n in tops for v, w in ((q, 0.0), (low, grading.SHOULDER_M))):
                return "a road over its mouth"
        tail = []
        for _p, _e, q in ends:
            on = [(n, s) for n, r in enumerate(roads_) if n not in tops for v, s in ((r[0][0], 0.0), (r[0][-1], _run(r[0])))
                  if dnp.hypot(*(v - q)) < grading.UNDER_NODE_M]
            if not on:
                return "an end with no road"
            tail.append(float(np.median([height(n, s) for n, s in on])))
        (p0, e0, _q), total = ends[0], sum(long)
        # (arc of each part's start from the first end, and whether it runs on from there)
        order, p, at, back, s0 = {}, p0, ends[0][2], bool(e0), 0.0
        while p is not None and p not in order:
            order[p] = s0, back
            s0 += long[p]
            at = tun[p][0 if back else -1]
            nxt = [(m, b) for m, ln in enumerate(tun) if m not in order for b in (False, True)
                   if dnp.hypot(*(ln[-1 if b else 0] - at)) < JOIN_M * 2]
            p, back = nxt[0] if nxt else (None, False)
        own = max(rank.get(c, 0) for c in kind)
        need = (roads.MAJOR_LOW_H if any(c in roads.CONCRETE_WALL_CLASSES for c in kind) and own >= rank["tertiary"] else
                DIVE_HIGH_M) + DIVE_SOIL_M
        rows = []
        for p, arc, z in over:
            if p not in order:
                return "its parts are apart"
            s0, back = order[p]
            rows.append((p, arc, z, tail[0] + (tail[1] - tail[0]) * (s0 + (long[p] - arc if back else arc)) / total))
        deep = max(own_z - (z - need) for _p, _a, z, own_z in rows)
        if deep < 0.3:
            return DIVE_LOW[2]
        # its ramps take the roads that lead to it, none bigger than itself: what is bigger, over it or a bridge's end stays where it is
        may = [n for n, r in enumerate(roads_) if n not in tops and rank.get(r[2], 0) <= own]
        net = _Net([(roads_[n][0], roads_[n][2] in kind) for n in may], tun,
                   [r[0] for n, r in enumerate(roads_) if n not in may] + rails + decks, grading.UNDER_NODE_M, self._z_raw,
                   DIVE_FAST if fast else DIVE_GRADE)
        got = [float(net.drop(net.first + p, np.array([arc]), deep)[0]) for p, arc, _z, _o in rows]
        if any(z - (own_z + g) < DIVE_LEAST_M for (_p, _a, z, own_z), g in zip(rows, got)):
            return "no room for its ramps: %s of %.1f" % ([round(g, 1) for g in got], -deep)
        if grading.UNDER_SEA_ON and any(own_z >= grading.UNDER_POLDER_M and own_z + g < seatiles.SEA_E + grading.UNDER_SEA_M
                                        for (_p, _a, _z, own_z), g in zip(rows, got)):
            return "the sea would stand in it"
        if net.share(deep) > DIVE_MORE:
            return "a whole quarter would go down with it"
        return net, [ids[n][0] for n in may], deep, sorted({str(p[0][0]) for p in parts})

    def dives(self, key):
        """[(the net of its streets, their ids, how deep, its own ids)] of the tunnels round a cell that streets go down to"""
        return _kept(self, "_smooth_cells", key, lambda: near(self, key))

    def near(self, key):
        box = self._clip_box(key, DIVE_REACH_M + DIVE_MAX_M + TWIN_M)
        if box is None:
            return []
        rows, out = _tunnels(self, np.array(box[:2]), np.array(box[2:])), []
        left = list(range(len(rows)))
        while left:
            one, more = [], [left.pop(0)]
            while more:
                n = more.pop()
                one.append(n)
                ends = rows[n][1][[0, -1]]
                for m in [m for m in left if min(dnp.hypot(*(ends - q).T).min() for q in rows[m][1][[0, -1]]) < JOIN_M * 2]:
                    left.remove(m)
                    more.append(m)
            parts = [rows[n] for n in sorted(one)]

            def make():
                got = dive(self, parts)
                log.debug("smoothroads: tunnel %s: %s", parts[0][0], "%.1f m down" % got[2] if isinstance(got, tuple) else got)
                return got
            out.append((parts, _kept(self, "_smooth_dives", tuple((p[0], round(_run(p[1]), 1)) for p in parts), make)))
        # (the two carriageways of a street go down together or not at all)
        level = [parts for parts, got in out if not isinstance(got, tuple) and got not in DIVE_LOW]
        went = [r for r in out if isinstance(r[1], tuple)]
        while level:
            by = [r for r in went if any(_twins(r[0], parts) for parts in level)]
            went, level = [r for r in went if not any(r is q for q in by)], [r[0] for r in by]
        return [got for _parts, got in went]

    def room(plans, which, around=()):
        """The plans [(id, plan)] which and those beside them at another height, each made as narrow as its place: Earth draws two
        streets by their class, wider than there is ground between them, and where one lay over the other they were blended, a pit
        under one's wheels. The wider one gives way, two as wide halve what is between their lines. (around: the other cells' plans,
        looked at only.) Whether any was"""
        lines, every = {}, list(plans) + list(around)

        def line(n):
            if n not in lines:
                xy = np.asarray(every[n][1].xy, np.float64)[:, :2]
                lines[n] = xy, np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(xy, axis=0).T))], np.gradient(xy, axis=0)
            return lines[n]

        def wide(p):
            w = getattr(p, "widen", None)
            return p.road_half + (np.zeros(len(p.xy)) if w is None else np.asarray(w, np.float64))
        slim = {}
        for n in which:
            p = plans[n][1]
            for m, (_fid, o) in enumerate(every):
                if m == n or min(len(p.xy), len(o.xy)) < 2 or o.road_half < LANE_M or not (
                        o.bbox[0] <= p.bbox[2] and p.bbox[0] <= o.bbox[2] and o.bbox[1] <= p.bbox[3] and p.bbox[1] <= o.bbox[3]):
                    continue
                for a, b in ((n, m), (m, n))[:1 + (m < len(plans))]:
                    (xy, _s, way), (on, run, dir_), pa, pb = line(a), line(b), every[a][1], every[b][1]
                    off, at = _foot(on, xy)
                    if off.min() >= wide(pa).max() + wide(pb).max() + 2 * WALL_M:
                        break
                    other = np.stack([dnp.interp(at, run, dir_[:, i]) for i in (0, 1)], axis=1)
                    same = np.abs((way * other).sum(1)) > BESIDE_COS * np.maximum(dnp.hypot(*way.T) * dnp.hypot(*other.T), 1e-9)
                    apart = np.abs(dnp.interp(at, run, np.asarray(pb.z, np.float64)) - np.asarray(pa.z, np.float64)) > GATE_M
                    ha, hb = wide(pa), dnp.interp(at, run, wide(pb))
                    tight = same & apart & (off < ha + hb + 2 * WALL_M) & (at > 0.0) & (at < run[-1])
                    if tight.any() and roads._crossings_by([xy], [on])[0]:      # (not where one runs across the other)
                        tight &= off > 2 * (LANE_M + WALL_M)
                    if tight.any():
                        # (and a point more at either end: between two points a bed is as wide as at the wider one)
                        tight = tight | np.r_[False, tight[:-1]] | np.r_[tight[1:], False]
                        share = np.maximum(np.maximum(off / 2, off - hb - WALL_M) - WALL_M, LANE_M)
                        slim[a] = np.minimum(slim.get(a, ha), np.where(tight, share, ha))
        for n, half in slim.items():
            fid, p = plans[n]
            q = grading._replan(p, p.xy, p.z, cut=True)
            grading.set_widen(q, half - p.road_half)
            plans[n] = fid, q
        return bool(slim)

    def sunk(self, key, plans):
        """{n: m (<= 0) each point of the n-th of a cell's plans [(id, plan)] goes down on its way to a tunnel}"""
        box, low = self._clip_box(key, grading.UNDER_NEAR_M), {}
        for net, ids, deep, _own in dives(self, key) if box is not None else ():
            by = {}
            for k, (n, _a, _ln, _m) in enumerate(net.pieces[:net.first]):
                if net.down[net.ends[k]].min() < DIVE_REACH_M:
                    by.setdefault(ids[n], []).append(k)
            for n, (fid, p) in enumerate(plans):
                xy = np.asarray(p.xy, np.float64)[:, :2]
                near = np.flatnonzero((xy >= box[:2]).all(1) & (xy <= box[2:]).all(1)) if fid in by else ()
                if not len(near):
                    continue
                off, arc = zip(*(_foot(net.pieces[k][2], xy[near]) for k in by[fid]))
                which, at = np.argmin(off, axis=0), low.setdefault(n, np.zeros(len(xy)))
                for m, k in enumerate(by[fid]):
                    on = (which == m) & (off[m] < grading.UNDER_NODE_M)     # (not a piece of the road that stays)
                    # (a street between two tunnels: the deeper of its two dips, not both)
                    at[near[on]] = np.minimum(at[near[on]], net.drop(k, arc[m][on], deep))
        return low

    def lower(self, key, plans):
        """the streets of a cell's plans [(id, plan)] taken down to their tunnels"""
        dug = []
        for n, at in sunk(self, key, plans).items():
            if at.min() > -0.05:
                continue
            dug.append(n)
            fid, p = plans[n]
            z = np.asarray(p.z, np.float64)
            down = z + at
            if grading.UNDER_SEA_ON:        # (as Earth's own dips: not under the sea)
                down = np.where(z >= grading.UNDER_POLDER_M,
                                np.maximum(down, np.minimum(z, seatiles.SEA_E + grading.UNDER_SEA_M)), down)
            q = grading._replan(p, p.xy, down, cut=True)
            plans[n] = fid, q
            _who.level.append((q.z, z))
        room(plans, dug)

    def slim(plans):
        """The plans room() narrowed, as wide everywhere, but with their narrowest width as their own: Earth ends a side road at the
        edge its main road has by its own width, which left a hole between the two where that is narrower"""
        for n, (fid, p) in enumerate(plans):
            less = 0.0 if p.widen is None or not len(p.widen) else float(np.min(p.widen))
            if less < -0.01:
                q = grading._replan(p, p.xy, p.z, cut=True)
                q.half, q.road_half = p.half + less, p.road_half + less
                grading.set_widen(q, np.asarray(p.widen, np.float64) - less)
                plans[n] = fid, q

    def uneven(plans, n, low):
        """of the points of the n-th plan, a street that goes low (m) to a tunnel, those in its cutting or with a road of another class
        at another height beside them"""
        p = plans[n][1]
        out, xy = low < -LEVEL_ROAD_M, np.asarray(p.xy, np.float64)[:, :2]
        for m, (_fid, o) in enumerate(plans):
            if m != n and o.rank not in (p.rank, grading.GRADE_RANK_NONE) and len(o.xy) > 1 and (
                    o.bbox[0] <= p.bbox[2] and p.bbox[0] <= o.bbox[2] and o.bbox[1] <= p.bbox[3] and p.bbox[1] <= o.bbox[3]):
                ln = np.asarray(o.xy, np.float64)[:, :2]
                off, at = _foot(ln, xy)
                z = dnp.interp(at, np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))], np.asarray(o.z, np.float64))
                out = out | (off < p.half + o.half + grading.RANK_SIDE_FADE_M) & (np.abs(z - np.asarray(p.z, np.float64)) > LEVEL_ROAD_M)
        return out

    def _make_cell_roads(self, key):
        """(A street in its cutting is a plan of its own there, without a grade rank. Earth eases the lower of two roads side by side
        onto the ground of the higher one, up to 10 m of height between them: the road along the edge of a cutting hung into it, and a
        small street in one rose to the road above. Its own dips lose their rank too, but over the whole piece in the cell)"""
        got = stage(self, key)
        try:
            low, plans = sunk(self, key, got[1]) if got is not None else {}, []
            for n, (fid, p) in enumerate(got[1] if low else ()):
                deep = uneven(got[1], n, low[n]) if n in low and p.rank != grading.GRADE_RANK_NONE else np.zeros(2, bool)
                if not deep.any():
                    plans.append((fid, p))
                    continue
                plans += [(fid, q) for q in _unranked(p, deep)]
            if plans:
                slim(plans)
                return got[0], plans, got[2]
            if got is not None:
                slim(got[1])
        except Exception as e:
            grading._caught(e)
            log.debug("smoothroads: the cuttings of %s: %s: %s", key, type(e).__name__, e)
        return got

    def yields(p, others):
        """whether p, a street that stays level in its tunnel, crosses a road of its own class at another height: neither held its ground
        there, and the big road had a notch across it. The one mapped on the ground does, the street comes up to it"""
        for _fid, o in others:
            if o.rank == p.rank <= HOLD_RANK and o.bbox[0] <= p.bbox[2] and p.bbox[0] <= o.bbox[2] and (
                    o.bbox[1] <= p.bbox[3] and p.bbox[1] <= o.bbox[3]):
                a, b = (np.asarray(q.xy, np.float64)[:, :2] for q in (p, o))
                for _i, arc, pt in roads._crossings_by([a], [b])[0]:
                    run = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(a, axis=0).T))]
                    on = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(b, axis=0).T))]
                    if abs(dnp.interp(arc, run, np.asarray(p.z, np.float64)) - dnp.interp(_arc(b, pt), on, np.asarray(o.z, np.float64))
                           ) > LEVEL_ROAD_M:
                        return True
        return False

    def _make_cell(self, key):
        got = make(self, key)
        if got is None:
            return got
        tube = [n for n, (fid, _p) in enumerate(got[0]) if grading.TUNNEL_TAG in str(fid)]
        try:
            if tube:
                own = tuple({f for r in dives(self, key) for f in r[3]})
                stage_ = [r for n, r in enumerate(got[0]) if n not in set(tube)] if got[4] is None else got[4]
                # (every cell a tunnel is in has all of it, and only its own piece of the roads beside it: the same in each of them)
                at = np.array([got[0][n][1].bbox for n in tube], np.float64)
                near = {k for a in at for k in _cells_at(self, a[:2], a[2:])} - {key}
                around = [r for k in sorted(near, key=str) for r in self._cell_road_plans(k)]
                over = [r for n, r in enumerate(got[0]) if n not in set(tube)] + around
                for n in tube:
                    fid, p = got[0][n]
                    if str(fid).startswith(own):
                        got[0][n] = fid, _piece(p, 0, len(p.xy) - 1, grading.GRADE_RANK_NONE)
                    elif getattr(p, "open_tunnel", False) and yields(p, over):
                        got[0][n] = fid, _piece(p, 0, len(p.xy) - 1, p.rank - 1)
                room(got[0], tube, around)
                slim(got[0])
                return got[:4] + (stage_,)       # (the tunnels' mouths are still graded by the roads as they were)
        except Exception as e:
            grading._caught(e)
            log.debug("smoothroads: beside the tunnels of %s: %s: %s", key, type(e).__name__, e)
        return got

    def _lower_underpasses(self, key, plans):
        real(self, key, plans)
        last = _who.__dict__.setdefault("low", {})
        if len(last) > 16:
            last.clear()
        last[id(plans)] = self, key, plans

    def hairpin_cores(plans, specs, frame):
        # (the first step after those that level each road with what ends beside it: a street lowered before them took the roads over
        # its tunnel down with it, a whole roundabout in Warsaw)
        got, _who.level, _who.beside = _who.__dict__.get("low", {}).pop(id(plans), None), [], None
        up = _who.__dict__.get("risen", {}).pop(id(plans), None)
        if got is not None and got[1] == _who.__dict__.get("plain"):
            raise Drawn(plans)
        if up:
            try:
                room(plans, up)
            except Exception as e:
                grading._caught(e)
                log.debug("smoothroads: beside the ramps: %s: %s", type(e).__name__, e)
        if got is not None:
            try:
                lower(*got)
            except Exception as e:      # level rather than no grading
                grading._caught(e)
                log.debug("smoothroads: tunnels of %s: %s: %s", got[1], type(e).__name__, e)
        return hairpins(plans, specs, frame)

    def couple(xy, z, half, roads_, *a, **k):
        """(a track beside the cutting stays up: Earth takes one down to the road next to it, in one map cell and not in the next)"""
        level = {id(q): (q, z0) for q, z0 in _who.__dict__.get("level", ())}
        if level:
            had = _who.__dict__.get("beside")
            if had is None or had[0] is not roads_:     # (once for a cell's tracks: Earth packs a list it knows once)
                had = _who.beside = roads_, [(q, level.get(id(h), (h, h))[1], w) for q, h, w in roads_]
            roads_ = had[1]
        return seam(xy, z, half, roads_, *a, **k)
    seam, make, stage = railroadseam.couple, cls._make_cell, cls._make_cell_roads
    railroadseam.couple = couple
    cls._lower_underpasses, cls._make_cell, cls._make_cell_roads = _lower_underpasses, _make_cell, _make_cell_roads
    cls._near_cell = _near_cell
    grading.hairpin_cores = hairpin_cores
    return True


def _beside(line, other, tol):
    """[(m along line, m along other)]: where line comes within BESIDE_M of another going its way and where it leaves it again (not at a
    joint of the two, tol apart at most), and its end if that lies so near the other without meeting it"""
    import numpy as np
    s = np.linspace(0.0, _run(line), 2 + int(_run(line) / 2.0))
    p = _at(line, s)
    off, at = _foot(other, p)
    on = off < BESIDE_M
    if not on.any():
        return []
    end, out = _run(other), []
    a, b = np.gradient(p, axis=0), _at(other, np.minimum(at + 1.0, end)) - _at(other, np.maximum(at - 1.0, 0.0))
    same = np.abs((a * b).sum(1)) / np.maximum(dnp.hypot(*a.T) * dnp.hypot(*b.T), 1e-9)
    edge = np.flatnonzero(np.diff(np.r_[0, on, 0]))
    for i, j in zip(edge[::2], edge[1::2] - 1):
        ends = {i, j} if np.median(same[i:j + 1]) > BESIDE_COS else {i, j} & {0, len(s) - 1} if off[i:j + 1].min() >= tol else ()
        out += [(float(s[k]), float(at[k])) for k in sorted(ends) if off[k] >= tol]
    return out


def _twins(a, b):
    """whether two tunnels [(key, line, spec, as mapped)] are the two carriageways of a street: side by side, of one class"""
    import numpy as np
    (a0, a1), (b0, b1) = ((np.min([p[1].min(0) for p in q], axis=0), np.max([p[1].max(0) for p in q], axis=0)) for q in (a, b))
    if (a0 > b1 + TWIN_M).any() or (b0 > a1 + TWIN_M).any():
        return False
    for p, q in ((a, b), (b, a)):
        for _k, ln, spec, _m in p:
            half = _run(ln) / 2
            pt, way = _at(ln, half), _at(ln, half + 1.0) - _at(ln, half - 1.0)
            for _k, on, other, _m in q:
                s = _arc(on, pt)
                to = _at(on, s + 1.0) - _at(on, s - 1.0)
                if spec.cls == other.cls and 0.0 < s < _run(on) and _off(on, pt) < TWIN_M and (
                        abs(dnp.dot(way, to)) > 0.95 * dnp.hypot(*way) * dnp.hypot(*to)):
                    return True
    return False


def _piece(p, a, b, rank):
    """the piece of plan p from its point a to b, with that grade rank"""
    import grading
    q = grading._replan(p, p.xy[a:b + 1], p.z[a:b + 1], abut=(p.abut[0] and a == 0, p.abut[1] and b == len(p.xy) - 1))
    q.rank, q.cut = rank, None if p.cut is None else p.cut[a:b]
    q.bank = None if p.bank is None else p.bank[a:b + 1]
    grading.set_widen(q, None if p.widen is None else p.widen[a:b + 1])
    return q


def _unranked(p, own):
    """plan p cut into pieces, those at the points marked in own without a grade rank: Earth eases a road's ground onto a higher ranked one's"""
    import grading
    import numpy as np
    seg = own[1:] | own[:-1]
    at = [0, *(np.flatnonzero(np.diff(seg)) + 1).tolist(), len(seg)]
    return [_piece(p, a, b, grading.GRADE_RANK_NONE if seg[a] else p.rank) for a, b in zip(at, at[1:])]


def _within_m(pts, e, r, less=False):
    """which of the points lie within r m of e (less: nearer than that). Of thousands of them the few near it both ways first"""
    import numpy as np
    n = np.flatnonzero((np.abs(pts[:, 0] - e[0]) < r + 0.01) & (np.abs(pts[:, 1] - e[1]) < r + 0.01))
    d = dnp.hypot(*(pts[n] - e).T)
    return n[d < r if less else d <= r]


def _corners(lines):
    """(4, n) the low and the high corner of each of n lines"""
    import numpy as np
    if not lines:
        return np.zeros((4, 0))
    pts, at = np.concatenate(lines), np.r_[0, np.cumsum([len(ln) for ln in lines])[:-1]]
    return np.concatenate([np.minimum.reduceat(pts, at), np.maximum.reduceat(pts, at)], axis=1).T.copy()


def _by(box, lo, hi):
    """the numbers of the lines (_corners) whose box touches the box lo-hi, in their order"""
    import numpy as np
    return np.flatnonzero((box[0] <= hi[0]) & (box[1] <= hi[1]) & (box[2] >= lo[0]) & (box[3] >= lo[1])).tolist()


def _meets(pts, r):
    """whether another one of the points lies within r m of each"""
    import numpy as np
    order = np.argsort(pts[:, 0], kind="stable")
    q, out = pts[order], np.zeros(len(pts), bool)
    for k in range(1, len(q)):          # (each with the k-th after it from west to east, as long as any is near enough)
        by = np.flatnonzero(q[k:, 0] - q[:-k, 0] <= r)
        if not len(by):
            break
        by = by[dnp.hypot(*(q[by + k] - q[by]).T) <= r]
        out[order[by]] = out[order[by + k]] = True
    return out


def _run(line):
    """m along a line"""
    import numpy as np
    return float(dnp.hypot(*np.diff(line, axis=0).T).sum())


def _foot(line, pts):
    """(m from each point to a line, m along it to there)"""
    import numpy as np
    a, ab = line[:-1], np.diff(line, axis=0)
    s = np.r_[0.0, np.cumsum(dnp.hypot(*ab.T))]
    q = pts[:, None] - a
    t = np.clip((q * ab).sum(2) / np.maximum((ab * ab).sum(1), 1e-12), 0.0, 1.0)
    d = dnp.hypot(*np.moveaxis(t[..., None] * ab - q, 2, 0))
    k, r = d.argmin(1), np.arange(len(pts))
    return d[r, k], s[k] + t[r, k] * (s[k + 1] - s[k])


def _foot_near(line, pts, far):
    """_foot of the points within far m of a line, of the others (inf, 0): long lines, a stretch at a time"""
    import numpy as np
    off, at, far = np.full(len(pts), np.inf), np.zeros(len(pts)), far + 0.01
    near = np.flatnonzero(((pts >= line.min(0) - far) & (pts <= line.max(0) + far)).all(1))
    if not len(near):
        return off, at
    a, ab = line[:-1], np.diff(line, axis=0)
    s, lo, hi = np.r_[0.0, np.cumsum(dnp.hypot(*ab.T))], np.minimum(a, line[1:]) - far, np.maximum(a, line[1:]) + far
    for n in range(0, len(near), FOOT_POINTS):
        on = near[n:n + FOOT_POINTS]
        k = np.flatnonzero(((lo <= pts[on].max(0)) & (hi >= pts[on].min(0))).all(1))
        if len(k):
            q = pts[on][:, None] - a[k]
            t = np.clip((q * ab[k]).sum(2) / np.maximum((ab[k] * ab[k]).sum(1), 1e-12), 0.0, 1.0)
            d = dnp.hypot(*np.moveaxis(t[..., None] * ab[k] - q, 2, 0))
            j, r = d.argmin(1), np.arange(len(on))
            off[on], at[on] = d[r, j], s[k[j]] + t[r, j] * (s[k[j] + 1] - s[k[j]])
    return off, at


FOOT_POINTS = 48        # points of a line looked at at once


def _arc(line, pt):
    return float(_foot(line, pt[None])[1][0])


def _off(line, pt):
    return float(_foot(line, pt[None])[0][0])


def _cut(line, a, b):
    """a line from arc a m to arc b m"""
    import numpy as np
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
    return np.concatenate([_at(line, a)[None], line[(s > a + 0.01) & (s < b - 0.01)], _at(line, b)[None]])


def _at(line, arc):
    """the point arc m along a line (an array of them: the points)"""
    import numpy as np
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
    return np.stack([dnp.interp(arc, s, line[:, 0]), dnp.interp(arc, s, line[:, 1])], axis=-1)


# ---- 20. the ground under a bridge ---------------------------------------------------------------------------------------

def _unders():
    """Nobody takes the ground away under a bridge. Earth holds a deck over the ground under its middle line, so its edges may lie lower;
    one that goes on at the height of its road is held by nothing. A hump of earth stood through the M-12's short bridge at 55.5262,
    51.7921, 0.4 m high and as long as the bridge: a car at 150 hit it. The ground ends right under a deck now, and beside it rises as a
    cutting's bank does. The roads and the rails on the ground, and what lies over a tunnel, stay.
    And Earth lets a road's ground fall away at 8 % from the bridge's very end. The game knows the ground every 2 m and draws it straight in
    between, so right before the bridge it was 5 cm down: a knock at the edge of every one. For one square it goes straight on now."""
    import numpy as np
    import roads
    import roadsys
    real, cls = roads._block_ground_cut, roads.BridgeProfiles

    def spans(feats):
        """([(part, its road's number, its first point, half its width, whether another goes on at each end)], the lowest and the highest
        longitude and latitude of each) of the bridges of a map cell"""
        def make():
            specs, out = cls.specs_of(feats), []
            for i in [i for i, s in enumerate(specs) if s is not None]:
                walk = roads.SIDEWALK["w"] if specs[i].cls in roads.SIDEWALK_CLASSES else 0.0
                for part, ring in roads._keyed(cls.keys_of, cls.parts_of, feats, i):
                    out.append(((str(feats.ids[i]), part), i, np.asarray(ring, np.float64)[:, :2], specs[i].width / 2 + walk + UNDER_EDGE_M))
            if not out:
                return [], None, None
            ends = np.array([ring[[0, -1]] for _k, _i, ring, _w in out]).reshape(-1, 2)
            m = np.array([111320.0 * dmath.cos(math.radians(float(ends[0, 1]))), 111320.0])
            on = [bool((dnp.hypot(*((ends - q) * m).T) < JOIN_M).sum() > 1) for q in ends]
            return ([(k, i, ring[0], w, on[2 * n:2 * n + 2]) for n, (k, i, ring, w) in enumerate(out)],
                    np.array([ring.min(0) for _k, _i, ring, _w in out]), np.array([ring.max(0) for _k, _i, ring, _w in out]))
        return roads._layer_memo_keyed(feats, "_smooth_spans", 0, make)

    def deck(st, key, feats, i):
        """(a bridge's line, its top's height along it, the box round it) as it is drawn, in the store's frame, or None"""
        got = st.parts_todo([(key, feats, i)], part_ids=True, retry=False)
        if not got or len(got[0][2]) < 2:
            return None
        xy, memo = got[0][2], st.__dict__.setdefault("_smooth_tops", {})
        hit = memo.get(key)
        if hit is None or hit[0] is not xy:
            line = np.asarray(xy, np.float64)[:, :2]
            la, lo, h = st.frame.enu_to_geodetic(line[:, 0], line[:, 1], np.asarray(got[0][3], np.float64))
            hit = memo[key] = xy, line, np.asarray(h), np.array([[lo.min(), la.min()], [lo.max(), la.max()]])
        return hit[1:]

    def beds(st, cell):
        """([(line, half its width, whether its ground goes on past each end)], their boxes) of the roads and the rails on the ground of a
        map cell: one that ends at a bridge ends there"""
        parts, lines = st._cell_entries(cell)[:2]
        memo = st.__dict__.setdefault("_smooth_beds", {})
        hit = memo.get(str(cell))
        if hit is None or hit[0] is not lines:
            tips = np.array([np.asarray(v[1], np.float64)[[0, -1], :2] for _k, v in parts]).reshape(-1, 2)
            out = []
            for k, lns in lines:
                half = UNDER_RAIL_M if k[1] == "r" else st._ghw.get(k, 0.0) + UNDER_SIDE_M
                for ln in [np.asarray(ln, np.float64)[:, :2] for ln in lns if len(ln) > 1]:
                    out.append((ln, half, [not len(tips) or bool(dnp.hypot(*(tips - q).T).min() > 2 * JOIN_M) for q in ln[[0, -1]]]))
            hit = memo[str(cell)] = lines, out, np.array([ln.min(0) for ln, _w, _o in out]), np.array([ln.max(0) for ln, _w, _o in out])
        return hit[1:]

    def onto(st, key, line, end, elev):
        """m per m the ground before a bridge's end rises towards it, from 6 m to 3 m before it"""
        memo = st.__dict__.setdefault("_smooth_onto", {})
        hit = memo.get((key, end))
        if hit is None or hit[0] is not line:
            tip, way = line[-end], line[-end] - line[-2 if end else 1]
            p = tip + way / max(float(dnp.hypot(*way)), 1e-9) * np.array([[3.0], [6.0]])
            la, lo, _h = st.frame.enu_to_geodetic(p[:, 0], p[:, 1], np.zeros(2))
            near, far = np.asarray(elev(np.asarray(la), np.asarray(lo)), np.float64)
            hit = memo[key, end] = line, float(near - far) / 3.0
        return hit[1]

    def on_band(line, p, half, ends):
        """(which of the points p are within half of a line, not past an end nothing goes on from, how far they are from it, m along it)"""
        off, at = _foot_by(line, p, half)
        return (off <= half) & ((at > 0.0) | ends[0]) & ((at < _run(line) - 1e-6) | ends[1]), off, at

    def under(tunnels, cell_fn, frame, la, lo, z, box, elev):
        import blockworker
        import heightmap
        import mapcells
        import roadmesh
        q = np.stack([np.asarray(lo, np.float64).ravel(), np.asarray(la, np.float64).ravel()], axis=1)
        low, high, cells = q.min(0), q.max(0), mapcells.cells_for_frame_box(frame, box, UNDER_FAR_M)
        pad = UNDER_FAR_M / np.array([111320.0 * max(dmath.cos(math.radians(float(high[1]))), 0.01), 111320.0])
        todo, layers = {}, [cell_fn(c) for c in cells]
        for feats in layers:
            if feats is None or not len(feats):
                continue
            rows, a, b = spans(feats)
            if rows:
                for n in np.flatnonzero(((a <= high + pad) & (b >= low - pad)).all(1)):
                    todo.setdefault(rows[n][0], (feats, rows[n]))
        if not todo or blockworker._st() is None:
            return z
        store = blockworker._chain_store("bridges", cls, elev, blockworker._bridge_setup)
        # (a triangle of the ground reaches from one point to the next: all three of any that comes under a deck, or onto a road, count)
        more, by_deck, tubes, held = heightmap.SQUARE * math.sqrt(2.0), [], None, np.full(len(q), -np.inf)
        for feats, (key, i, first, half, joined) in todo.values():
            st = store.store_at(float(first[1]), float(first[0]))
            got = deck(st, key, feats, i)
            if got is None:
                continue
            line, top, (a, b) = got
            on = np.flatnonzero((q[:, 0] >= a[0] - pad[0]) & (q[:, 0] <= b[0] + pad[0]) & (q[:, 1] >= a[1] - pad[1]) & (q[:, 1] <= b[1] + pad[1]))
            if not len(on):
                continue
            p = np.stack([np.asarray(v, np.float64) for v in st.frame.geodetic_to_enu(q[on, 1], q[on, 0], np.zeros(len(on)))[:2]], axis=1)
            by, off, at = on_band(line, p, half + more + UNDER_BANK_M, joined)
            on, p, off, at = on[by], p[by], off[by], at[by]
            s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
            deck_z, level = dnp.interp(at, s, top), np.full(len(on), -np.inf)
            for end, m in enumerate((at, s[-1] - at)):
                by = (m <= more) & (off <= half + more)
                if not joined[end] and by.any():        # (the road's ground straight on, and under the deck)
                    level[by] = np.maximum(level[by], np.minimum(deck_z[by], top[-end] + onto(st, key, line, end, elev) * m[by]) - UNDER_SEAT_M)
            most = np.maximum(deck_z - roads.DECK_CLEAR + np.maximum(off - half - more, 0.0) * UNDER_SLOPE, level)
            beside = off > half
            held[on] = np.maximum(held[on], np.where(beside, -np.inf, level))
            by_deck.append((st, on, p, most, level, beside))
        was = np.asarray(z, np.float64).ravel()
        out = was
        for fill in (True, False):          # (the ground is brought up to the ends of all, then what stands over any is taken away)
            for st, on, p, most, level, beside in by_deck:
                most = level if fill else most
                # (of two side by side the ground the one is driven onto from is not taken away for the edge of the other)
                hit = ((was[on] < most) & (was[on] > most - UNDER_FILL_M) if fill else
                       (out[on] > most) & ~(beside & (held[on] > most) & (held[on] <= most + UNDER_TWIN_M)))
                if not hit.any():
                    continue
                on, p, most = on[hit], p[hit], most[hit]
                keep = np.zeros(len(on), bool)
                for cell in mapcells.cells_for_points(q[on, 1], q[on, 0], float(pad[1]), float(pad[0])):
                    rows, a, b = beds(st, cell)
                    if rows:
                        for n in np.flatnonzero(((a <= p.max(0) + UNDER_FAR_M) & (b >= p.min(0) - UNDER_FAR_M)).all(1)):
                            keep |= on_band(rows[n][0], p, rows[n][1] + more, rows[n][2])[0]
                if tubes is None:
                    tubes = [(np.asarray(frame.enu_to_geodetic(np.asarray(xy)[:, 0], np.asarray(xy)[:, 1], 0.0)[:2], np.float64),
                              spec.width / 2 + roadmesh.TUNNEL_SHOULDER + UNDER_SIDE_M)
                             for _k, spec, xy, *_r in (tunnels.parts(layers, box) if tunnels is not None else ()) if len(xy) > 1]
                for (a, b), w in tubes:
                    line = np.stack([np.asarray(v, np.float64) for v in st.frame.geodetic_to_enu(a, b, np.zeros(len(a)))[:2]], axis=1)
                    keep |= on_band(line, p, w + more, (True, True))[0]
                if not keep.all():
                    out = was.copy() if out is was else out
                    out[on[~keep]] = (np.maximum if fill else np.minimum)(out[on[~keep]], most[~keep])
        return z if out is was else out.reshape(np.shape(z))

    def _block_ground_cut(tunnels, cell_fn, frame, la, lo, z, box, elev=None):
        z = real(tunnels, cell_fn, frame, la, lo, z, box, elev)
        if elev is None or roadsys.STRUCTURES or not np.size(z):
            return z
        try:
            return under(tunnels, cell_fn, frame, la, lo, z, box, elev)
        except Exception as e:      # (as Earth's own: the ground as it was, made again with it)
            if type(e).__name__ == "Abandoned":
                raise
            import revisit
            (log.debug if isinstance(e, OSError) else log.warning)("smoothroads: the ground under a bridge: %s: %s", type(e).__name__, e)
            revisit.fault()
            return z
    roads._block_ground_cut = _block_ground_cut
    return True


UNDER_EDGE_M = 0.5      # m of a deck past its lanes and sidewalks: its parapet
UNDER_SIDE_M = 0.5      # m past the lanes of a road on the ground that stay as they are
UNDER_RAIL_M = 4.0      # m from a railway's line that do (its ballast)
UNDER_BANK_M = 8.0      # m of bank beside a deck at most ...
UNDER_SLOPE = 1.0       # ... and m it rises per m
UNDER_SEAT_M = 0.02     # m under a deck's top the ground goes on past its end ...
UNDER_FILL_M = 1.0      # ... where it is raised by less than this for it
UNDER_TWIN_M = 0.5      # m over the edge of a bridge beside it that it may
UNDER_FAR_M = 30.0      # m round the points asked for the bridges and roads that count are looked for


def _foot_by(line, pts, far):
    """_foot_near for thousands of points: a few metres of the line at a time"""
    import numpy as np
    off, at, x, y = np.full(len(pts), np.inf), np.zeros(len(pts)), pts[:, 0], pts[:, 1]
    s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(line, axis=0).T))]
    for n in range(0, len(line) - 1, 8):
        part = line[n:n + 9]
        (x0, y0), (x1, y1) = part.min(0) - far, part.max(0) + far
        on = np.flatnonzero((x >= x0) & (x <= x1) & (y >= y0) & (y <= y1))
        if len(on):
            d, a = _foot(part, pts[on])
            near = d < off[on]
            off[on[near]], at[on[near]] = d[near], s[n] + a[near]
    return off, at


# ---- 21. a motorway's bridge as high as its road ---------------------------------------------------------------------------

FLUSH_MOST_M = 1.0      # m the road may lie over or under a bridge's end to be the road that goes onto it


def _flush():
    """With BNE_INTERCHANGE a motorway's bridge took the bare height it was solved at with its road. Earth raises the ground 4 cm under the
    roads (their asphalt lies on it): 4 cm down onto every one, and up again at its end. And two roads side by side pull each other's ground
    up and down, but not their bridges: 45 cm up onto one of a pair and 28 cm down onto the other (33.8920, -84.2596). Each end lies on
    the road that is there now, as those of Earth's own bridges do, and all of the bridge moves with its ends."""
    import threading
    import grading
    import numpy as np
    import roads
    solved, cls = roads.DECK_Z_HOOK, roads.BridgeProfiles
    if solved is None:
        return
    real, now = cls._solve, threading.local()

    def _solve(self, comp, pool, ground, *a, **k):
        was, now.on = getattr(now, "on", None), (self, comp, pool, ground)
        try:
            return real(self, comp, pool, ground, *a, **k)
        finally:
            now.on = was

    def ends(lines):
        """(lines, 2): the height of the ground at each line's start and end, nan where another bridge goes on from there"""
        prof, comp, pool, ground = now.on
        nodes, edges, _ = roads._chain_graph(lines)
        deg = np.bincount([n for e in edges for n in e[:2]], minlength=len(nodes))
        deg = roads._pin(nodes, deg, roads._ground_pins(lines, [g for k, v in ground.items() if k[1] == "g" for g in v]))
        at = np.array([np.asarray(ln, np.float64)[i, :2] for ln in lines for i in (0, -1)])
        free = np.array([deg[n] == 1 for e in edges for n in e[:2]])
        for k, end, *_on in prof._end_ons_of(lines, [pool[c][0].width / 2 for c in comp], [pool[c][3] for c in comp], ground):
            free[2 * k - end] = False       # (a ramp's end on another bridge: Earth lays it on that)
        z = np.full(len(at), np.nan)
        if free.any():
            z[free] = prof._ground(at[free])
        return z.reshape(-1, 2)

    def deck_z(frame, lines, *a, **k):
        got = solved(frame, lines, *a, **k)
        if not got:
            return got
        road = None
        if getattr(now, "on", None) is not None and any(z is not None for z in got):
            try:
                road = ends(lines)
            except Exception as e:
                grading._caught(e)
                log.debug("smoothroads: the roads at bridges' ends: %s: %s", type(e).__name__, e)
        out = []
        for n, z in enumerate(got):
            if z is not None:
                z, ln = np.asarray(z, np.float64), np.asarray(lines[n], np.float64)[:, :2]
                up = np.full(2, np.nan) if road is None else road[n] - z[[0, -1]]
                up = np.where(np.abs(up) <= FLUSH_MOST_M, up, grading.ROAD_LIFT)        # (a joint with another bridge: as its road)
                s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
                z = z + dnp.interp(s, s[[0, -1]], up)
            out.append(z)
        return out
    cls._solve, roads.DECK_Z_HOOK = _solve, deck_z


# ---- into Earth ------------------------------------------------------------------------------------------------------------

# ---- 18. a road beside a higher one -------------------------------------------------------------------------------------

HANG_FROM_M, HANG_M = 0.3, 1.5      # m between two roads side by side from which the smaller one keeps its own ground, where it comes to this much
SIDE_RANKS = 6          # grade ranks (gradebins.rs RANK_SIDE_MAX_DIFF): only a road this near the other's class is eased onto its ground
PART_M = 0.5            # m between their lanes from which on the one that yields is off the other's (grading.YIELD_RAMP_M) ...
PART_LOW_M, PART_EVEN_M = 0.6, 1.75     # ... and of height between them there, at the most, for a smaller or equal road to keep its own from there on
LAP_M = 1.0             # m two carriageways may lie over each other and still be two roads side by side (gradebins.rs OVERLAP_YIELD_M)


def _leans():
    """Of two roads side by side Earth eases the smaller one's ground onto the bigger one's within 8 m of it, up to 10 m of height between
    them. A loop beside a ramp on its way up to a bridge hung on the ramp's side, one edge of its lanes 3 m over the other (55.5917,
    37.7319); a street on the edge of a cutting hung into it. And the two branches of a fork, both straight on, are one road to it, all
    between them one slope: the lanes down to an underpass leaned by 2.4 m towards those that stay up (38.7626, -9.1038). In life a wall
    stands there. Where the two run beside each other and do not come together, the smaller one, the lower of two equal ones, keeps its
    own height: a plan of its own there, without a grade rank"""
    import grading
    import numpy as np
    cls = next(c for c in vars(grading).values() if isinstance(c, type) and "_make_cell_roads" in vars(c))
    real = cls._make_cell_roads

    def hung(plans, n, near):
        """of the points of the n-th plan, those where the ground of a road beside it would pull it up or down: a bigger one's, or one's
        of its size that lies over it (one of the two is enough)"""
        p, out = plans[n][1], None
        by = [o for fid, o in (plans[m] for m in near(n))
              if 0 <= o.rank - p.rank <= SIDE_RANKS and o is not p and grading.TUNNEL_TAG not in str(fid)]
        for others, low in (([o for o in by if o.rank > p.rank], PART_LOW_M), ([o for o in by if o.rank == p.rank], PART_EVEN_M)):
            most, room, cos = _steps_beside(p, others)
            out = np.zeros(len(most), bool) if out is None else out
            for i, j in _runs(most > 0.0):
                if cos[i:j][room[i:j].argmin()] <= BESIDE_COS:
                    continue
                # (where the two come together their ground is one: from where their lanes are clear of each other, if one is not much
                # higher yet: no step across the lanes there)
                parts = [(i, j)] if room[i:j].min() >= -LAP_M else [
                    (i + a, i + b) for a, b in _runs(room[i:j] >= PART_M)
                    if all(k in (i, j) or most[min(k, j - 1)] <= low for k in (i + a, i + b))]
                for a, b in parts:
                    ends = [most[k] for k in (0, len(most) - 1) if a <= k < b]      # (it goes on in another plan: both do the same there)
                    if most[a:b].max() >= HANG_M or max(ends, default=0.0) >= HANG_M / 2.0:
                        out[a:b] = True
        return out

    def _make_cell_roads(self, key):
        got = real(self, key)
        if got is None:
            return got
        try:
            plans, near = [], _near_plans(got[1])
            for n, (fid, p) in enumerate(got[1]):
                if p.rank < grading.GRADE_RANK_BUILT or len(p.xy) < 2 or grading.TUNNEL_TAG in str(fid):
                    plans.append((fid, p))
                    continue
                own = hung(got[1], n, near)
                plans += [(fid, q) for q in _unranked(p, own)] if own.any() else [(fid, p)]
            return (got[0], plans, *got[2:])
        except Exception as e:
            grading._caught(e)
            log.debug("smoothroads: roads side by side in %s: %s: %s", key, type(e).__name__, e)
            return got
    cls._make_cell_roads = _make_cell_roads
    return True


def _lanes_half(p):
    """half the width of a plan's lanes, m, where it is widest"""
    import numpy as np
    wide = getattr(p, "widen", None)
    return p.road_half + (max(float(np.max(wide)), 0.0) if wide is not None and len(wide) else 0.0)


def _near_plans(plans):
    """a function: the numbers of a cell's plans that lie at the n-th one at another height, in their order"""
    import numpy as np
    x0, y0, x1, y1 = np.array([p.bbox for _f, p in plans], np.float64).reshape(-1, 4).T.copy()
    low, high = (np.array([float(fn(p.z)) if len(p.z) else 0.0 for _f, p in plans]) for fn in (np.min, np.max))

    def near(n):
        on = (x0 <= x1[n]) & (x1 >= x0[n]) & (y0 <= y1[n]) & (y1 >= y0[n]) & (np.maximum(high[n] - low, high - low[n]) > HANG_FROM_M)
        on[n] = False
        return np.flatnonzero(on).tolist()
    return near


def _steps_beside(p, others, gap=None):
    """(m of height between plan p and the roads beside it, the most; m between their lanes and its own, the least; the cosine of the angle
    to the nearest) at each of its points, of those more than HANG_FROM_M over or under it there: 0, inf, 0 where there is none. gap: m from
    lanes to lanes they are beside it, None: as far as Earth eases one's ground onto the other's, and a road of its own rank only where
    that lies over it"""
    import grading
    import numpy as np
    xy, z = np.asarray(p.xy, np.float64)[:, :2], np.asarray(p.z, np.float64)
    most, room, cos, way = np.zeros(len(xy)), np.full(len(xy), np.inf), np.zeros(len(xy)), None
    for o in others:
        if len(o.xy) < 2 or len(xy) < 2 or max(z.max() - np.min(o.z), np.max(o.z) - z.min()) <= HANG_FROM_M or (
                o.bbox[0] > p.bbox[2] or p.bbox[0] > o.bbox[2] or o.bbox[1] > p.bbox[3] or p.bbox[1] > o.bbox[3]):
            continue
        ln, own, its = np.asarray(o.xy, np.float64)[:, :2], _lanes_half(p), _lanes_half(o)
        off, at = _foot_near(ln, xy, p.half + o.half + grading.RANK_SIDE_FADE_M if gap is None else gap + own + its)
        s = np.r_[0.0, np.cumsum(dnp.hypot(*np.diff(ln, axis=0).T))]
        up = dnp.interp(at, s, np.asarray(o.z, np.float64)) - z
        up = np.maximum(up, 0.0) if gap is None and o.rank == p.rank else np.abs(up)
        free = off - own - its
        by = (up > HANG_FROM_M) & (off < p.half + o.half + grading.RANK_SIDE_FADE_M if gap is None else free <= gap)
        if not by.any():
            continue
        way = np.gradient(xy, axis=0) if way is None else way
        to = _at(ln, np.minimum(at + 1.0, s[-1])) - _at(ln, np.maximum(at - 1.0, 0.0))
        nearer = by & (free < room) & (at > 0.0) & (at < s[-1])     # (not past its end: the road that goes on from it)
        room = np.where(nearer, free, room)
        cos = np.where(nearer, np.abs((way * to).sum(1)) / np.maximum(dnp.hypot(*way.T) * dnp.hypot(*to.T), 1e-9), cos)
        most = np.where(by, np.maximum(most, up), most)
    return most, room, cos


def _runs(on):
    """[(first, one past the last)] of the stretches of an array of flags that are set"""
    import numpy as np
    edge = np.flatnonzero(np.diff(np.r_[0, on, 0]))
    return list(zip(edge[::2].tolist(), edge[1::2].tolist()))


HOOKS = {"pools": [("dumps", _dumps)],
         "plancache": [("waits", _waits)],
         "mapdata": [("cells", _cells), ("wide", _wide)],
         "carriageways": [("solver", _solver)],
         "roads": [("passes", _passes), ("alone", _alone), ("keeps", _keeps), ("mouths", _mouths), ("floors", _floors),
                   ("roofs", _roofs), ("unders", _unders)],
         "gradesep": [("asks", _asks)],
         "grading": [("copies", _copies), ("joint", _joint), ("walls", _walls), ("trenches", _trenches), ("digs", _digs),
                     ("banks", _banks), ("rises", _rises), ("nears", _nears), ("covers", _covers), ("gates", _gates), ("dives", _dives),
                     ("abreast", _abreast), ("leans", _leans), ("spread", _spread), ("flush", _flush)],
         "railways": [("rails", _rails)]}


def attach(name):
    """Called by each module of HOOKS once its own code has run."""
    if not on():
        return
    for what, fn in HOOKS.pop(name, ()):
        try:
            fn()
            REPORT.append((what, "on"))
        except Exception as e:          # (this part stays as Earth has it)
            REPORT.append((what, f"{type(e).__name__}: {e}"))
            log.warning("smoothroads: %s: %s: %s", what, type(e).__name__, e)
