"""Plan-neutral build switches (revisit.PLAN_NEUTRAL; the user, 2026-11-16, after a tester with 21 Experimental switches
on got no shared plans in New York: "decisions: none built for version ..."): the BNE_* switches that change no road
plan and no cell fact are left out of the plans' own switches key (revisit.plans_switches_key: the "plans" and
"cellfacts" format markers, decisions.vkey_doc, bakepack.switches, the BeamMP share code), every other key keeps them.

A switch is on the list only with both proofs:

  static (StaticGuardTest): the planning closure, every function the plan and cell-facts building can reach from its
  entry points (ROOTS: what tools/portcheck/build.py and tools/build_decisions.py run), never reads the switch: its
  variable's name, the module values made from it (roadsigns.ON, anything assigned from it, to a fixpoint) or a
  function that does. Reach over-approximates Python's calls: every function or class a function names (a class:
  all of its methods), what a module name it reads was assigned (a factory's function, a hook: `mod.X = f`), self /
  cls attributes onto the class's family (bases and subclasses), and any other object's attribute onto the
  same-named methods of every class reached (repeated until nothing is added). Two corpus runs traced with a profile
  hook (986 functions run while build.py planned Fells Point and Laramie, 2026-11-17) all lie inside it but for
  import-time code (module bodies and what they call) and the harness's own call (earthd.raise_open_files).
  The planning's native kernels (native/earthfast and its crates: native_reach.Rust) are followed the same way, kernel
  by kernel: what a planning function names is looked up among the registered kernels and classes, each one's Rust
  calls are followed, and the strings in the code it reaches are what it can ask of Python (getattr, call_method,
  import) or of the environment. A Python function named so in a module the kernel can hold (its callers' own, one it
  imports by name) joins the planning; a listed switch's variable or a value made from it named so is a read
  (native_hits). So a switch whose reader moved to Rust (roadwear.STRIPS_ON: wearplan) still has its reader found and
  still fails the guard when a planning function calls that kernel (NativeGuardTest plants such reads).
  Also: no switch has an import-time effect; the code each switch gates (its tests, what they guard, the locals made
  from it or assigned under its tests) writes only its own function's locals (its values flow out through returns to
  code the planning never runs) and passes nothing made from the switch to a planning function it calls (a consumer of the plans: catenary's
  masts on the graded ground); the planning reads the environment by name only (the keys' own functions aside); the
  native kernels read none of them. The guard is discriminating: every Experimental switch that does change plans or
  facts is seen (PLANS_READ), and a read planted in road_specs is found.

  Not covered by the static guard: state a gated tile function leaves in an object the planning later reads in the
  same process. The dynamic proof's sessions (tools/portcheck/session.py: road tiles, AI graph, blocks and plans in
  one server) found the run's plans identical with every listed switch on (the commit's report).

  dynamic (CorpusTest, opt-in: PLAN_NEUTRAL_CORPUS=1): tools/portcheck/build.py over the frozen corpus with each
  switch on and with none, compared with plancmp.py / factcmp.py: byte-identical plans and facts.
  BNE_GEN_GROUND=off (the Graphics page's Aerial photos, PAGE_SWITCHES; its other values unkeyed, the generated ground
  the default): the portcheck corpus, 2026-11-27: build.py --online over all 8 places (laramie, fells_point,
  manhattan_penn, vienna_s1_rautenweg, stelvio, phoenix_i10, zermatt, tromso) on a filled copy of the corpus cache
  with no roadsurf store, unset against BNE_GEN_GROUND=off, and unset again as the control: plancmp 116 plans and
  factcmp 1243 facts identical both ways. (Online: the frozen corpus lacked the 2026-11-18.0 release's inputs for an
  offline build; the control shows the online inputs held still.)

A change that makes the planning read a listed switch fails the static guard: take the switch off revisit.PLAN_NEUTRAL
in the same commit (its keys then hold it again, as before the list)."""
import ast
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SERVER = HERE.parent
ROOT = SERVER.parent
sys.path.insert(0, str(SERVER))

sys.path.insert(0, str(HERE))
import experimental  # noqa: E402
import native_reach  # noqa: E402
import revisit  # noqa: E402

# The planning's entry points (tools/portcheck/build.py, tools/build_decisions.py): a road process's state
# (blockworker.init: the map data, elevation, measured widths, surfaces, sea, airports), an anchor's grader and plan
# store, a grader's cell plans, a cell's roads layer, its level ranges and road specs (the cell facts)
ROOTS = (("blockworker", "init"), ("blockworker", "_State.anchor"), ("grading", "Grader.prepare"),
         ("mapdata", "MapData.cell"), ("roads", "level_ranges"), ("roads", "road_specs"))
# ... and what must be inside the closure (it is the planning, not a subset of it)
MUST_REACH = (("grading", "_Planner._plan_cell"), ("grading", "PlanStore.planner_of_cell"),
              ("plancache", "PlanCache.store"),
              ("roads", "_facts_store"), ("roads", "_facts_key"), ("roads", "TunnelProfiles.parts_todo"),
              ("railways", "grade_plans"), ("gradesep", "_underpasses"), ("decisions", "vkey_doc"))
# Tables of switch NAMES (keys, settings), not of their values: reading one is not reading a switch
NAME_TABLES = {("revisit", "PLAN_NEUTRAL"), ("revisit", "NOT_SWITCHES"), ("experimental", "FEATURES"),
               ("experimental", "IDS"), ("bakepack", "CELL_SCOPED"),
               # (the keys' own rules: which values of a switch add nothing to them, read by keyed_env alone)
               ("revisit", "UNKEYED_VALUES"), ("revisit", "KEYED_ONLY_OFF"),
               # (the Ground setting's variable NAME, which the launcher writes for the page's choice before the
               # server starts, as experimental.apply does from FEATURES: srvrestart.apply_ground_source)
               ("srvrestart", "GEN_GROUND_ENV")}
# The native twins of NAME_TABLES: a Rust function of texts alone (checked: &str in, nothing of Python or the environment
# in it or below it) that knows switches' names and grammars -> the one unit that reads the environment for it by such a
# name. Reaching the table is a read only together with that unit (test_native_name_tables_read_nothing).
NATIVE_NAME_TABLES = {("earthfast/experiment/core.rs", "rule"): ("earthfast/experiment.rs", "raw")}
# The settings page's switches outside Experimental (the Graphics page's Ground, srvrestart.ground_source: its
# "Aerial photos" is BNE_GEN_GROUND=off); proven plan-neutral like the Experimental ones
PAGE_SWITCHES = {"BNE_GEN_GROUND": {"BNE_GEN_GROUND": "off"}}
# Operator switches with the same tile-only key semantics.
TILE_SWITCHES = {"BNE_DECK_PIECES": {"BNE_DECK_PIECES": "off"}}
# What a listed switch's gated code may write or hand on beyond its locals, with why the planning never sees it; each
# entry is checked (test_allowed_gated_state_is_never_planning_input): a written attribute or module name is never
# loaded by a planning function, a call's callee or item kind never runs or is read in the planning.
#   writes: (switch, unit, the written target as the guard prints it) -> why
#   calls:  (switch, unit, the call's start as the guard prints it) -> (why, check: ("callee", (module, function)) not
#           in the planning, or ("kind", literal) not in any planning function)
GATED_WRITES_OK = {
    ("BNE_GEN_GROUND", ("earthd", "Server._base_in"), "self.base_worker"):
        "the count of base photos made in a block process (the photo pipeline's own bookkeeping)",
    ("BNE_GEN_GROUND", ("earthd", "Server._base_in"), "self.base_stale.add"):
        "the block's photo marked to be made again with the imagery analyses (base_refresh: the photo pipeline's)",
    ("BNE_GEN_GROUND", ("earthd", "Server._base_photo"), "self.base_stale.add"):
        "the block's photo marked to be made again when its snow changed after the job's snapshot (base_refresh: the "
        "photo pipeline's, tq279)",
    ("BNE_GEN_GROUND", ("earthd", "Server._base_in"), "photo.append"):
        "the base photo handed back to its caller (Server._base_photo's photo list: the block's ground texture)",
    ("BNE_GEN_GROUND", ("earthd", "Server._base_in"), "canopy_out.append"):
        "the base photo's canopy version handed back to its caller (Server._base_photo, the revisit cache's)",
    ("BNE_GEN_GROUND", ("earthd", "Server.write_base"), "photo.append"):
        "the base photo handed back to its caller (its rock tint's height grid follows the switch: rockface.block_axes)",
    ("BNE_GEN_GROUND", ("earthd", "Server.write_base"), "canopy_out.append"):
        "the base photo's canopy version handed back to its caller (the revisit cache's)",
    ("BNE_GEN_GROUND", ("earthd", "Server.write_base"), "self.recent_full.append"):
        "the last base photos, for the stand-ins of the blocks after them (write_quick_base: the photo pipeline's)",
    ("BNE_GEN_GROUND", ("earthd", "Server.write_base"), "self.base_stale.add"):
        "a teleport's quick first photo marked to be made again in full (base_refresh: the photo pipeline's)",
    ("BNE_GEN_GROUND", ("blockworker", "_far_tile_"), "_geo_t.v"):
        "this thread's seconds in the tile's geometry, for the BNGE_FARTRACE log line alone (_far_tile), thread-local",
    ("BNE_WATERTIGHT", ("buildings", "_sky_close"), "out.append"):
        "the skyline's meshes, closed or as they are, handed back to its caller (_sky_mesh: the far buildings' shapes)",
    ("BNE_GEN_GROUND", ("earthd", "run"), "args.imagery"):
        "the imagery chain cut to Sentinel-2 (genground.chain) before the Server is made: the photos only",
    ("BNE_GEN_GROUND", ("genground", "write_far_dds"), "_fade_tl.last"):
        "this thread's last far render, consumed by the far texture's mip fade (genground.clear_fade), thread-local",
}
GATED_CALLS_OK = {
    ("BNE_GEN_GROUND", ("earthd", "Server._base_in"), "pool.submit(blockworker.base_photo"):
        ("the base photo's job in a block process (blockworker.base_photo: the photo, never a plan or fact)",
         ("callee", ("blockworker", "base_photo"))),
    ("BNE_GEN_GROUND", ("earthd", "Server.write_base"), "pool.submit(blockworker.base_entry"):
        ("the base photo's packed texture made in a block process (blockworker.base_entry: never a plan or fact)",
         ("callee", ("blockworker", "base_entry"))),
    ("BNE_GEN_GROUND", ("earthd", "Server.base_revisit_key"), "revisitmod.key('basephoto'"):
        ("the base photo's own revisit key (kind 'basephoto': no plan, fact or planning item has that kind)",
         ("kind", "basephoto")),
}
# The Experimental switches the planning does read (each changes plans or facts): the guard must see every one
PLANS_READ = ("BNE_BUMPS", "BNE_DIRT_BANK", "BNE_DIRT_BUMP", "BNE_ENTRANCE_FLARES", "BNE_EU_ROAD_DETAILS",
              "BNE_FR_ROADS", "BNE_GRADE_GUARD", "BNE_HRDEM_NEAR", "BNE_LIDARBC",
              "BNE_RAIL_CURVES", "BNE_RAIL_TUNNELS", "BNE_RAIL_XING", "BNE_TERRAIN_BUMPS",
              "BNE_TUNNEL_LIDS",
              # (grading.FOLLOW_ON: the plans' profiles)
              "BNE_ROAD_FOLLOW",
              # (the Revamped roads setting: tapers, deck K, level spacing, footbridges, rail lifecycle, raceways)
              "BNE_DECK_K_SPEED", "BNE_RACEWAY_DIG", "BNE_FAST_DECK_ENDS", "BNE_FAST_GAP", "BNE_FAST_DECK_GROUND", "BNE_RAIL_LIFECYCLE",
              "BNE_RAIL_SEAM_NATURAL",
              # (railways.END_CLEAR_ON: a rail bridge's end carried on, the rail beds the plans are graded to)
              "BNE_RAIL_END_CLEAR",
              "BNE_SPEED_TAPERS",
              # (grading.RURAL_BANK_ON: the plans' cross slopes)
              "BNE_RURAL_BANK",
              # (grading.ROAD_LIDAR_ON: their heights and cross slopes; in the Revamped roads setting)
              "BNE_ROAD_LIDAR",
              # (road revamp v2 in the Revamped roads setting, 2026-11-19)
              "BNE_BATTER", "BNE_ROADSHAPE", "BNE_SIDEWALK_V2", "BNE_ROADSURF_V3",
              # (the road system rewrite in the Revamped roads setting, 2026-11-24: the plans' format suffix, the
              # areas fit's and cross-sections' lane widths)
              "BNE_ROADSYS", "BNE_ROADSYS_AREAS", "BNE_ROADSYS_XSEC",
              # (the mapped driving features, drivefeat.py: profiles, bulbs, the drive data in the plans' versions)
              "BNE_CALMING", "BNE_ROAD_ENDS", "BNE_NODE_MARKINGS")
# Experimental switches the planning does not read that are still NOT on the list, and why (each keeps its keys)
NOT_LISTED = {
    "BNE_FOOT_CLEAR": "railway tiles only (railways.FOOT_CLEAR: a footbridge that cannot clear drops its walls over the "
                      "road); not yet proven plan-neutral both ways, so it stays keyed with the Revamped roads setting",
    "BNE_PLATFORM_ON_GROUND": "station platforms' meshes only (railstationmesh.ON_GROUND); not proven plan-neutral, so it "
                              "stays keyed with the Revamped roads setting",
    "BNE_STANDALONE_PATHS": "changes path surfaces and vegetation cells",
    "BNE_LOCALPOI": "props and signs of the road and sign tiles only (localpoi); needs more columns of the POI file",
    "BNE_PITCHES": "the ground's paint, the road tiles' lines and the generated ground (pitches.ON); not proven plan-neutral, so "
                   "it stays keyed",
    "BNE_STOREFRONTS": "the road tiles' buildings and models (streamedstores); it reads the places too, so it stays keyed",
    "BNE_ROAD_STATE": "local levels are keyed per road skin, outside generation plans",
    "BNE_SURFACE_V2": "road tiles' surface overlays and marking lift only (roadmesh / roadwear, revamp v2 P1c); comes with the Revamped roads setting, whose other switches the plans read, so it stays keyed with it",
    "BNE_FR_HOUSES": "comes only with BNE_FR_ROADS and BNE_EU_ROAD_DETAILS (the EU scenery setting), which the plans "
                     "read; its gated code also stores into its callers' objects (buildings.tile_buildings)",
    "BNGE_FULL_SPEED": "no build switch at all (not BNE_*): whether Windows may throttle the server's processes "
                       "(budget.full_speed)",
    "BNE_3DMR_LOD": "no build switch at all (revisit.NOT_SWITCHES): the 3dmr models of the road tiles only, in those "
                    "tiles' own keys (threedmr.lod_cache_parts)",
    "BNE_STALE_REVISIT": "no build switch at all (revisit.NOT_SWITCHES)",
    "BNE_WINTER": "no build switch at all (revisit.NOT_SWITCHES): a live snowstate message only (snow.py); the snow "
                  "on the ground photos is keyed by its specs in the items it changes (snowcover.key_parts: far "
                  "textures, base photos), never in plans or facts; nothing the planning reaches imports snowcover",
    "BNE_WET_ROADS": "no build switch at all (revisit.NOT_SWITCHES): a live snowstate message only (snow.py)",
    "BNE_LEAF_CYCLE": "no build switch at all (revisit.NOT_SWITCHES): a field of the anchor_ready message only "
                      "(leafcycle.py); only earthd's anchor reply imports leafcycle, nothing the planning reaches",
    "BNE_PUDDLES": "the puddle plan: R1 only adds the rain history to the live weather message (weather.PUDDLES_V2); "
                   "R2 on will change the skins' puddle geometry (roadwear), so it stays keyed and is not proven "
                   "plan-neutral",
    "BNE_LOCAL_WEATHER": "no build switch at all (revisit.NOT_SWITCHES): local weather (snowfield.py, S1) is live; its "
                         "snow photos are keyed by their S1 tables (snowcover.key_parts), never in plans or facts; "
                         "nothing the planning reaches imports snowfield or snowcover",
    "BNE_TUNNEL_ROAD_OVER": "road tiles' tunnel entrances only (portals.fit: the headwall's top under a road crossing "
                            "over the mouth); not yet proven plan-neutral both ways, so it stays keyed with the "
                            "Revamped roads setting",
    "BNE_RACEWAY_PROPS": "road tiles' props only (furniture.RACEWAY_PROPS: no street poles, wires or lamps along a "
                         "racetrack); comes with the Revamped roads setting, whose other switches the plans read, so "
                         "not proving it plan-neutral costs no shared plans; it stays keyed",
    "BNE_RAIL_ROAD_FIT": "railway tiles and station meshes only (railways.RAIL_ROAD_FIT: buffer stops, the 3D track's "
                         "ends at a level crossing; rails.py's crossing deck; railstations.ROAD_FIT: worked-out "
                         "platforms); not yet proven plan-neutral both ways, so it stays keyed with the Revamped "
                         "roads setting",
}
# Functions of the planning closure that read the environment by a computed name: the keys' own (they hash the
# switches' names and values), the proxy settings (a fixed list of proxy variables)
ENV_BY_COMPUTED_NAME = {("revisit", "_switch_keys"), ("revisit", "code_key"), ("bakepack", "switches"),
                        ("netfetch", "HttpsTransport._resolve_proxy"),
                        ("revisit", "switch_on")}       # (the keys' own reading of an on / off switch, keyed_env's)
# ... and its native units that read os.environ so: the keys' own (None), or by the names in one Python table, which
# may hold no listed switch
NATIVE_ENV_BY_COMPUTED_NAME = {("earthfast/bakepack/policy.rs", "bp_switches"): None,
                               ("earthfast/driveinputs/surface.rs", "df_settings"): ("drivefeat", "SWITCHES"),
                               ("earthfast/pins.rs", "pin_session_dir"): ("pagesdata", "SESSION_ENV")}


class Code:
    """server/*.py as units (top-level functions, methods, class bodies, module code) and what each names."""

    def __init__(self, server):
        self.mods = sorted(f[:-3] for f in os.listdir(server) if f.endswith(".py"))
        mods = set(self.mods)
        self.trees = {m: ast.parse((Path(server) / f"{m}.py").read_text(encoding="utf-8")) for m in self.mods}
        self.units, self.top, self.bases = {}, {}, {}
        self.classmeths = defaultdict(set)
        for m, t in self.trees.items():
            mod_body = []
            for n in t.body:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.top[(m, n.name)] = "f"
                    self.units[(m, n.name)] = [n]
                elif isinstance(n, ast.ClassDef):
                    self.top[(m, n.name)] = "c"
                    rest = []
                    for b in n.body:
                        if isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            q = (m, f"{n.name}.{b.name}")
                            self.units[q] = [b]
                            self.classmeths[(m, n.name)].add(q)
                        else:
                            rest.append(b)
                    self.units[(m, n.name)] = rest + n.bases + n.decorator_list
                else:
                    mod_body.append(n)
                    for x in ast.walk(n):
                        if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store):
                            self.top.setdefault((m, x.id), "v")
            self.units[(m, "<module>")] = mod_body
        self.aliases = {}
        for m, t in self.trees.items():
            al = {}
            for n in ast.walk(t):
                if isinstance(n, ast.Import):
                    for a in n.names:
                        if a.name.split(".")[0] in mods:
                            al[a.asname or a.name.split(".")[0]] = ("mod", a.name.split(".")[0])
                elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0 and n.module.split(".")[0] in mods:
                    for a in n.names:
                        if a.name in mods and (n.module, a.name) not in self.top:
                            al[a.asname or a.name] = ("mod", a.name)
                        else:
                            al[a.asname or a.name] = ("from", n.module, a.name)
            self.aliases[m] = al
        for m, t in self.trees.items():
            for n in t.body:
                if isinstance(n, ast.ClassDef):
                    bs = []
                    for b in n.bases:
                        if isinstance(b, ast.Name):
                            a = self.aliases[m].get(b.id)
                            bs.append((a[1], a[2]) if a and a[0] == "from" else (m, b.id))
                        elif isinstance(b, ast.Attribute) and isinstance(b.value, ast.Name):
                            a = self.aliases[m].get(b.value.id)
                            if a and a[0] == "mod":
                                bs.append((a[1], b.attr))
                    self.bases[(m, n.name)] = bs
        self.info = {q: self.refs(q[0], body) for q, body in self.units.items()}
        # what is assigned to a module name (anywhere: `X = f(...)`, `mod.X = obj.method`, under `global X`): calling
        # the name calls what the value names (a factory's function, a hook)
        self.var_info = defaultdict(lambda: (set(), set()))
        for m, t in self.trees.items():
            for x in ast.walk(t):
                if isinstance(x, (ast.Assign, ast.AnnAssign)) and x.value is not None:
                    for v in self._assigned_names(m, x):
                        refs, sa, oa, _s = self.refs(m, [x.value])
                        self.var_info[v][0].update(refs)
                        self.var_info[v][1].update(sa | oa)
        self._fam = None
        self._assigns = None
        self.native_readers = {}        # switch -> the kernels that read it (Native.readers), read where they are named

    def _assigned_names(self, m, x):
        """The module names (module, name) assignment x of module m stores into: its own module's names, and
        another module's attributes (mod.X = ...)."""
        out = set()
        for t_ in (x.targets if isinstance(x, ast.Assign) else [x.target]):
            for y in ast.walk(t_):
                if isinstance(y, ast.Name) and self.top.get((m, y.id)) == "v":
                    out.add((m, y.id))
                elif isinstance(y, ast.Attribute) and isinstance(y.value, ast.Name):
                    a = self.aliases[m].get(y.value.id)
                    if a and a[0] == "mod":
                        out.add((a[1], y.attr))
        return out

    def refs(self, m, body):
        """(units and module names {(module, name)}, self / cls attributes, other attributes, string constants)."""
        al = self.aliases[m]
        refs, sa, oa, strs = set(), set(), set(), set()
        for st in body:
            for n in ast.walk(st):
                if isinstance(n, ast.Name):
                    a = al.get(n.id)
                    if a and a[0] == "from":
                        refs.add((a[1], a[2]))
                    elif (m, n.id) in self.top:
                        refs.add((m, n.id))
                elif isinstance(n, ast.Attribute):
                    v = n.value
                    a = al.get(v.id) if isinstance(v, ast.Name) else None
                    if a and a[0] == "mod":
                        refs.add((a[1], n.attr))
                    elif isinstance(v, ast.Name) and v.id in ("self", "cls"):
                        sa.add(n.attr)
                    else:
                        oa.add(n.attr)
                elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and \
                        n.func.id in ("getattr", "hasattr", "setattr") and len(n.args) >= 2 and \
                        isinstance(n.args[1], ast.Constant) and isinstance(n.args[1].value, str):
                    v = n.args[0]
                    a = al.get(v.id) if isinstance(v, ast.Name) else None
                    if a and a[0] == "mod":
                        refs.add((a[1], n.args[1].value))
                    elif isinstance(v, ast.Name) and v.id in ("self", "cls"):
                        sa.add(n.args[1].value)
                    else:
                        oa.add(n.args[1].value)
                elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                    strs.add(n.value)
        return refs, sa, oa, strs

    def family(self, c):
        """Class c with every class it shares a base or a subclass with (the classes self.x may dispatch to)."""
        if self._fam is None:
            par = {}

            def find(x):
                while par.get(x, x) != x:
                    x = par[x]
                return x
            for k, bs in self.bases.items():
                for b in bs:
                    ra, rb = find(k), find(b)
                    if ra != rb:
                        par[ra] = rb
            groups = defaultdict(set)
            for k in self.bases:
                groups[find(k)].add(k)
            self._fam = {k: groups[find(k)] for k in self.bases}
        return self._fam.get(c, {c})

    def closure(self, roots):
        """The units reachable from roots (the module docstring's rules)."""
        seen, classes, names_extra = set(), set(), set()
        stack = [r for r in roots if r in self.units and r[1] != "<module>"]
        while True:
            while stack:
                q = stack.pop()
                if q in seen:
                    continue
                seen.add(q)
                if q[0] == "=":         # (a module name's assigned values)
                    refs, attrs = self.var_info[q[1]]
                    names_extra.update(attrs)
                    sa = set()
                else:
                    refs, sa, _oa, _s = self.info[q]
                nxt = set()
                for r in refs:
                    if r in self.var_info and ("=", r) not in seen:
                        nxt.add(("=", r))
                    if self.top.get(r) == "c":
                        nxt.add(r)
                        nxt |= self.classmeths[r]
                        classes.add(r)
                    elif r in self.units and r[1] != "<module>":
                        nxt.add(r)
                if q[0] != "=" and "." in q[1]:
                    for f in self.family((q[0], q[1].split(".")[0])):
                        classes.add(f)
                        nxt |= {(f[0], f"{f[1]}.{a}") for a in sa if (f[0], f"{f[1]}.{a}") in self.units}
                stack.extend(x for x in nxt if x not in seen)
            names = set(names_extra)
            for q in seen:
                if q[0] != "=":
                    names |= self.info[q][2]
            add = {u for c in classes for u in self.classmeths[c] if u not in seen and u[1].split(".")[-1] in names}
            if not add:
                return {q for q in seen if q[0] != "="}
            stack = list(add)

    def flag_vars(self, env):
        """The module-level names holding env's value or anything made from it (assignments, to a fixpoint)."""
        if self._assigns is None:
            self._assigns = []
            for m, t in self.trees.items():
                for x in ast.walk(t):
                    if isinstance(x, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and x.value is not None:
                        refs, sa, oa, s = self.refs(m, [x.value])
                        tg = self._assigned_names(m, x) if not isinstance(x, ast.AugAssign) else {
                            (m, y.id) for y in ast.walk(x.target)
                            if isinstance(y, ast.Name) and self.top.get((m, y.id)) == "v"}
                        if tg:
                            self._assigns.append((refs, s, tg, sa | oa))
        # a kernel that reads the switches named in one table (drivefeat: df_settings reads SWITCHES): what is assigned
        # from it holds each of them
        tables = {t for _refs, s, tg, _a in self._assigns if env in s for t in tg}
        kernels = {k[1] for k, table in NATIVE_ENV_BY_COMPUTED_NAME.items() if table in tables}
        tv = set()
        while True:
            n0 = len(tv)
            for refs, s, tg, attrs in self._assigns:
                if env in s or refs & tv or attrs & kernels:
                    tv |= tg - NAME_TABLES
            if len(tv) == n0:
                return tv

    def readers(self, env):
        """(flag names, the units reading env's name or one of them)."""
        tv = self.flag_vars(env)
        native = self.native_readers.get(env, frozenset())
        return tv, {q for q, (refs, sa, oa, s) in self.info.items()
                    if q[1] != "<module>" and (env in s or refs & tv or (sa | oa) & native)}

    def mentions(self, m, node, tv, env, local=frozenset()):
        refs, sa, oa, s = self.refs(m, [node])
        if refs & tv or env in s or (sa | oa) & self.native_readers.get(env, frozenset()):
            return True
        return bool(local) and any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in local
                                   for n in ast.walk(node))

    def gated(self, q, tv, env, with_locals=False, branches=False):
        """The code of unit q whose running or values depend on the switch: the local names made from it (to a
        fixpoint; branches: also those assigned under a test of it, whatever from: for the writes; the calls'
        arguments are followed by value alone); every simple statement reading it or such a name (whole: its calls
        take the value); every if / while / for testing or iterating one (whole); the whole unit when such a test
        guards a return, raise, continue or break."""
        m, body = q[0], self.units[q]
        local = set()
        while True:
            n0 = len(local)
            for st in body:
                for n in ast.walk(st):
                    if branches and isinstance(n, (ast.If, ast.While, ast.For)) and self.mentions(
                            m, n.iter if isinstance(n, ast.For) else n.test, tv, env, local):
                        local |= {x.id for x in ast.walk(n)
                                  if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)}
                    if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
                        tg, val = (n.targets if isinstance(n, ast.Assign) else [n.target]), n.value
                    elif isinstance(n, (ast.For, ast.comprehension)):
                        tg, val = [n.target], n.iter
                    elif isinstance(n, ast.withitem) and n.optional_vars is not None:
                        tg, val = [n.optional_vars], n.context_expr
                    else:
                        continue
                    if self.mentions(m, val, tv, env, local):
                        local |= {x.id for t in tg for x in ast.walk(t) if isinstance(x, ast.Name)}
            if len(local) == n0:
                break
        out, whole = [], []

        def visit(node):
            if isinstance(node, (ast.If, ast.While)):
                if self.mentions(m, node.test, tv, env, local):
                    out.append(node)
                    if _jumps(node):
                        whole.append(node)
                    return
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                if self.mentions(m, node.iter, tv, env, local):
                    out.append(node)
                    return
            elif isinstance(node, ast.stmt) and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                                       ast.ClassDef, ast.With, ast.AsyncWith, ast.Try)):
                if self.mentions(m, node, tv, env, local):
                    out.append(node)
                    return
            for ch in ast.iter_child_nodes(node):
                visit(ch)
        for st in body:
            visit(st)
        nodes = list(body) if whole else out
        return (nodes, local) if with_locals else nodes


class Native:
    """What the planning runs of the native module (native_reach.Rust), and what that asks of Python."""

    def __init__(self, code, rust):
        self.code, self.rust = code, rust
        self.mods = set(code.mods)
        self.classes = {n for n, ks in rust.kernels.items() if ks & rust.types}
        code.flag_vars("")              # (fills code._assigns)
        self.varstrs = defaultdict(set)
        for _refs, strs, targets, _attrs in code._assigns:
            for v in targets:
                self.varstrs[v] |= strs         # (a table of kernels' names)
        self._names, self._reach = {}, {}

    def named(self, q):
        """The kernels unit q names: as an attribute, an import, a string (getattr) or through a module name's value."""
        if q not in self._names or self._names[q][0] is not self.code.info[q]:
            refs, sa, oa, strs = self.code.info[q]
            names, todo, seen = sa | oa | strs | {n for _m, n in refs}, list(refs), set()
            while todo:
                v = todo.pop()
                if v not in seen:
                    seen.add(v)
                    more, attrs = self.code.var_info[v] if v in self.code.var_info else ((), ())
                    names |= set(attrs) | {n for _m, n in more} | self.varstrs.get(v, set())
                    todo.extend(more)
            self._names[q] = self.code.info[q], names & set(self.rust.kernels)
        return self._names[q][1]

    def asked(self, kernel, units):
        """The methods units can call on a kernel class's object, when it never leaves the function that makes it but
        as the receiver of a call (experimental._rules().saved_bool(...)); None: it does, any attribute may be its."""
        if kernel not in self.classes:
            return None
        makers = {q for q in units if kernel in self.named(q)}
        got = set()
        for q in makers:
            for st in self.code.units[q]:
                made = [n for n in ast.walk(st) if isinstance(n, ast.Attribute) and n.attr == kernel]
                back = [n.value.func for n in ast.walk(st) if isinstance(n, ast.Return) and isinstance(n.value, ast.Call)]
                if not made or any(n not in back for n in made):
                    return None
        for u in units - makers:
            refs = self.code.info[u][0]
            if refs & makers:
                for st in self.code.units[u]:
                    calls = {id(n.value.func): n.attr for n in ast.walk(st)
                             if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Call)}
                    for n in ast.walk(st):
                        leaf = isinstance(n, ast.Name) or isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
                        if leaf and self.code.refs(u[0], [ast.Expr(n)])[0] & makers:
                            if id(n) not in calls:
                                return None
                            got.add(calls[id(n)])
        # (a module name bound to the maker or its object, or another way to it)
        if any(refs & makers for refs, _a in self.code.var_info.values()):
            return None
        return got

    def reach(self, kernel, units, attrs):
        """The Rust units kernel runs for the Python units."""
        asked = self.asked(kernel, units)
        key = kernel, frozenset(attrs if asked is None else asked)
        if key not in self._reach:
            self._reach[key] = self.rust.reach([kernel], key[1])
        return self._reach[key]

    def strings(self, reached):
        return set().union(*(self.rust.units[k].lits for k in reached)) if reached else set()

    def users(self, units):
        """{kernel: the units naming it}, and every attribute they name."""
        users, attrs = defaultdict(set), set()
        for q in units:
            attrs |= self.code.info[q][1] | self.code.info[q][2]
            for k in self.named(q):
                users[k].add(q)
        return users, attrs

    def closure(self, roots):
        """Code.closure with the Python functions the kernels it runs call back."""
        roots = set(roots)
        while True:
            units = self.code.closure(tuple(roots))
            users, attrs = self.users(units)
            add = set()
            for kernel, us in users.items():
                strs = self.strings(self.reach(kernel, units, attrs))
                for m in (strs & self.mods) | {u[0] for u in us}:
                    for v in {(m, n) for n in strs}:
                        add |= {v} | (self.code.var_info[v][0] if v in self.code.var_info else set())
            add = {q for q in add if q in self.code.units and self.code.top.get(q) in ("f", "c")} - units
            if not add:
                return units
            for q in add:
                roots |= {q} | self.code.classmeths.get(q, set())

    def reads(self, reached, users, tv, env):
        """What of the switch the reached Rust units read, called by the Python units users."""
        strs = set()
        have = {(k[0], k[1]) for k in reached}
        for k in reached:
            lits = self.rust.units[k].lits
            reader = NATIVE_NAME_TABLES.get((k[0], k[1]))
            strs |= lits - {env} if reader and reader not in have else lits
        mods = (strs & self.mods) | {u[0] for u in users}
        return {".".join(v) for v in tv if v[1] in strs and v[0] in mods} | ({env} & strs)

    def readers(self, env, tv):
        """{kernel: what it reads of the switch}, over every kernel a server function names."""
        if not hasattr(self, "_all"):
            users, attrs = self.users([q for q in self.code.units if q[1] != "<module>"])
            self._all = {k: (self.rust.reach([k], attrs), us) for k, us in users.items()}
        got = {k: self.reads(r, us, tv, env) for k, (r, us) in self._all.items()}
        return {k: v for k, v in got.items() if v}

    def hits(self, units, env, tv):
        """{kernel: (what it reads of the switch, a unit naming it)} of the kernels the Python units run."""
        users, attrs = self.users(units)
        out = {}
        for k, us in users.items():
            got = self.reads(self.reach(k, units, attrs), us, tv, env)
            if got:
                out[k] = got, sorted(us)[0]
        return out


def _jumps(node):
    """Does node hold a return / raise / continue / break of its own function (not of a nested one)?"""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.Return, ast.Raise, ast.Continue, ast.Break)):
            return True
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(n))
    return False


MUTATORS = {"append", "extend", "update", "setdefault", "add", "insert", "pop", "popitem", "clear", "remove",
            "discard", "move_to_end", "appendleft", "sort", "reverse", "fill", "put", "put_nowait", "write"}


def outside_writes(code, q, nodes):
    """What nodes (code of unit q) write besides the locals q makes itself: names under global / nonlocal, items or
    attributes of parameters, of self or of module names, and mutating calls on them."""
    params, assigned, glob = set(), set(), set()
    for st in code.units[q]:
        for n in ast.walk(st):
            if isinstance(n, ast.arg):
                params.add(n.arg)
            elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                assigned.add(n.id)
            elif isinstance(n, (ast.Global, ast.Nonlocal)):
                glob |= set(n.names)
    fresh = assigned - glob - params

    def base(e):
        while isinstance(e, (ast.Subscript, ast.Attribute, ast.Starred, ast.Call)):
            e = e.func if isinstance(e, ast.Call) else e.value
        return e

    def flat(t):
        if isinstance(t, (ast.Tuple, ast.List)):
            return [x for e in t.elts for x in flat(e)]
        return [t.value] if isinstance(t, ast.Starred) and isinstance(t.value, ast.Name) else [t]
    out = []
    for st in nodes:
        for n in ast.walk(st):
            if isinstance(n, ast.Assign):
                tg = n.targets
            elif isinstance(n, (ast.AugAssign, ast.AnnAssign)):
                tg = [n.target]
            elif isinstance(n, ast.Delete):
                tg = n.targets
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in MUTATORS:
                b = base(n.func.value)
                if not (isinstance(b, ast.Name) and b.id in fresh):
                    out.append(f"{ast.unparse(n.func)} (line {n.lineno})")
                continue
            else:
                continue
            for e in (x for t in tg for x in flat(t)):
                if isinstance(e, ast.Name):
                    if e.id in glob:
                        out.append(f"global {e.id} (line {n.lineno})")
                elif not (isinstance(base(e), ast.Name) and base(e).id in fresh):
                    out.append(f"{ast.unparse(e)} (line {n.lineno})")
    return out


def _fresh_keys():
    with revisit._lock:
        revisit._switches.clear()
        revisit._code.clear()
    import bakepack
    bakepack._switches.clear()


def _clean_env():
    """os.environ without any keyed variable (patch.dict restores it)."""
    p = mock.patch.dict(os.environ, {})
    p.start()
    for k in [k for k in os.environ if revisit.keyed_env(k)]:
        os.environ.pop(k, None)
    return p


EXPERIMENTAL_VARS = sorted({k for _sid, env, _n in experimental.FEATURES for k in env})


def _switch_env(var):
    """The environment the settings page gives for the Experimental switch that sets var (with the switch it needs), or
    for one of PAGE_SWITCHES its non-default choice."""
    if var in TILE_SWITCHES:
        return dict(TILE_SWITCHES[var])
    if var in PAGE_SWITCHES:
        return dict(PAGE_SWITCHES[var])
    for sid, env, needs in experimental.FEATURES:
        if var in env:
            return experimental.env_for({"version": 5, **{d: False for d in experimental.DEFAULT_ON}, sid: True,
                                          **({needs: True} if needs else {})})
    return {var: "on"}


class StaticGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code = Code(SERVER)
        cls.rust = native_reach.Rust(ROOT / "native")
        cls.native = Native(cls.code, cls.rust)
        cls.planning = cls.native.closure(ROOTS)
        cls.flags = {env: cls.code.flag_vars(env) for env in revisit.PLAN_NEUTRAL}
        # (a class's object is asked for the attributes of the whole server: too wide to tell its readers' callers)
        cls.code.native_readers = {
            env: frozenset(k for k in cls.native.readers(env, tv) if k not in cls.native.classes)
            for env, tv in cls.flags.items()}

    def path_to(self, target):
        """A chain of units from ROOTS to target (the failure message: how the planning reaches it)."""
        code = self.code
        par, frontier = {}, [r for r in ROOTS if r in code.units]
        seen = set(frontier)
        while frontier and target not in seen:
            nxt = []
            for q in frontier:
                refs, sa, oa, _s = code.info[q]
                cand = {r for r in refs if r in code.units}
                for r in refs:
                    if code.top.get(r) == "c":
                        cand |= code.classmeths[r]
                cand |= {u for u in self.planning if "." in u[1] and u[1].split(".")[-1] in (sa | oa)}
                for u in cand & self.planning:
                    if u not in seen:
                        seen.add(u)
                        par[u] = q
                        nxt.append(u)
            frontier = nxt
        p = [target]
        while p[-1] in par:
            p.append(par[p[-1]])
        return " <- ".join(":".join(x) for x in p)

    def test_the_closure_is_the_planning(self):
        for q in ROOTS + MUST_REACH:
            self.assertIn(q, self.planning, q)
        self.assertLess(len(self.planning), len(self.code.units) * 0.6, "not everything")

    def test_no_planning_code_reads_a_plan_neutral_switch(self):
        for env in revisit.PLAN_NEUTRAL:
            with self.subTest(env=env):
                tv, readers = self.code.readers(env)
                self.assertTrue(readers or self.native.readers(env, tv), "a listed switch is read somewhere (else the list names a dead variable)")
                hit = sorted(readers & self.planning)
                self.assertEqual(hit, [], f"{env} is read by the planning: {[self.path_to(h) for h in hit][:3]} "
                                          "(take it off revisit.PLAN_NEUTRAL)")

    def test_the_guard_sees_the_switches_that_change_plans(self):
        for env in PLANS_READ:
            with self.subTest(env=env):
                self.assertIn(env, EXPERIMENTAL_VARS)
                _tv, readers = self.code.readers(env)
                self.assertTrue(readers & self.planning, f"{env}: the planning reads it, the guard must see it")

    def test_switches_read_by_one_table_are_followed(self):
        """drivefeat's switches are read together by a kernel (df_settings, by the names in SWITCHES): each one's flag
        is followed to the planning functions that use it, not only to its name in a list."""
        for env, flag in (("BNE_CALMING", "CALMING"), ("BNE_ROAD_ENDS", "ENDS"), ("BNE_NODE_MARKINGS", "MARKINGS")):
            with self.subTest(env=env):
                self.assertIn(("drivefeat", flag), self.code.flag_vars(env))
        _tv, readers = self.code.readers("BNE_ROAD_ENDS")
        self.assertTrue({q for q in readers & self.planning if q[0] in ("grading", "plancache")})
        self.assertNotIn(("drivefeat", "CALMING"), self.code.flag_vars("BNE_BUMPS"))

    def test_every_experimental_switch_is_accounted_for(self):
        listed = set(revisit.PLAN_NEUTRAL)
        switches = set(EXPERIMENTAL_VARS) | set(PAGE_SWITCHES) | set(TILE_SWITCHES)
        self.assertTrue(listed <= switches,
                        "each listed switch needs a tested non-default setting")
        self.assertFalse(listed & set(revisit.NOT_SWITCHES))
        self.assertFalse(listed & set(PLANS_READ))
        self.assertFalse(listed & set(NOT_LISTED))
        self.assertEqual(switches, listed | set(PLANS_READ) | set(NOT_LISTED),
                         "a new Experimental switch: prove it plan-neutral (both ways) or add it to PLANS_READ / "
                         "NOT_LISTED")
        for env, why in revisit.PLAN_NEUTRAL.items():
            self.assertTrue(why.strip(), env)

    def test_no_import_time_effect(self):
        """A listed switch is read at import only to define module values (an assignment from the environment and
        plain conversions: no registration, no file, no other call)."""
        for env in revisit.PLAN_NEUTRAL:
            tv, _readers = self.code.readers(env)
            for m in self.code.mods:
                for st in self.code.units[(m, "<module>")]:
                    if not self.code.mentions(m, st, tv, env):
                        continue
                    with self.subTest(env=env, module=m, line=st.lineno):
                        self.assertIsInstance(st, (ast.Assign, ast.AnnAssign), ast.unparse(st)[:200])
                        calls = [ast.unparse(n.func) for n in ast.walk(st.value) if isinstance(n, ast.Call)]
                        self.assertEqual([c for c in calls if not _plain_call(c)], [], ast.unparse(st)[:200])

    def test_gated_code_writes_only_its_locals(self):
        """What a listed switch changes stays in its function's locals and return value (no store into a parameter,
        self, a module value or a global), so it reaches nothing but the callers, which the planning never runs."""
        for env in revisit.PLAN_NEUTRAL:
            tv, readers = self.code.readers(env)
            for q in sorted(readers):
                with self.subTest(env=env, unit=q):
                    got = outside_writes(self.code, q, self.code.gated(q, tv, env, branches=True))
                    self.assertEqual([w for w in got if (env, q, w.split(" (line")[0]) not in GATED_WRITES_OK], [])

    def test_gated_code_hands_the_planning_nothing_of_it(self):
        """A planning function the gated code calls (a consumer: catenary's masts on the graded ground, the AI graph's
        tunnel floors) gets no argument made from the switch: it plans what it would plan with the switch off."""
        planning_methods = {u[1].split(".")[-1] for u in self.planning if "." in u[1]}
        for env in revisit.PLAN_NEUTRAL:
            tv, readers = self.code.readers(env)
            for q in sorted(readers):
                nodes, local = self.code.gated(q, tv, env, with_locals=True)
                bad = []
                for st in nodes:
                    for n in ast.walk(st):
                        if not isinstance(n, ast.Call):
                            continue
                        f = n.func
                        if ast.unparse(f) == "os.environ.get":
                            continue            # (reading the switch itself)
                        refs = self.code.refs(q[0], [f])[0]
                        named = bool(refs & self.planning) or (
                            isinstance(f, ast.Attribute) and f.attr in planning_methods and not refs)
                        if named and any(self.code.mentions(q[0], a, tv, env, local)
                                         for a in list(n.args) + [k.value for k in n.keywords]):
                            bad.append(f"{ast.unparse(n)[:120]} (line {n.lineno})")
                bad = [b for b in bad if not any((env, q) == (e, u) and b.startswith(c) for e, u, c in GATED_CALLS_OK)]
                with self.subTest(env=env, unit=q):
                    self.assertEqual(bad, [])

    def test_allowed_gated_state_is_never_planning_input(self):
        """Each GATED_WRITES_OK / GATED_CALLS_OK entry: its switch is listed, its unit still writes / calls it (no dead
        entry), and the planning never reads what it writes or runs what it calls."""
        loads_attr, loads_name, kinds = set(), set(), set()
        for q in self.planning:
            for st in self.code.units[q]:
                for n in ast.walk(st):
                    if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load):
                        loads_attr.add(n.attr)
                    elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                        loads_name.add((q[0], n.id))
                    elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                        kinds.add(n.value)
        for (env, q, w), why in GATED_WRITES_OK.items():
            with self.subTest(write=(env, q, w)):
                self.assertTrue(why and env in revisit.PLAN_NEUTRAL)
                tv, _r = self.code.readers(env)
                got = [x.split(" (line")[0] for x in outside_writes(self.code, q, self.code.gated(q, tv, env,
                                                                                                branches=True))]
                self.assertIn(w, got, "a dead entry: take it off")
                self.assertNotIn(q, self.planning)
                head, _, attr = w.rpartition(".")
                name = (head or w).split(".")[0].split("[")[0]
                params = {n.arg for st in self.code.units[q] for n in ast.walk(st) if isinstance(n, ast.arg)}
                if attr in MUTATORS and name in params:
                    # (a parameter's object filled for the caller: no planning function calls this one)
                    callers = sorted(u for u in self.planning if q in self.code.info[u][0]
                                     or q[1].split(".")[-1] in (self.code.info[u][1] | self.code.info[u][2]))
                    self.assertEqual(callers, [], f"{w}: the planning calls {q}")
                    continue
                if attr and head:       # (an attribute: no planning function reads one of that name)
                    self.assertNotIn(attr, loads_attr, f"{w}: the planning reads .{attr}")
                if name not in ("self", "args"):   # (a module name: not read by its module's planning functions)
                    self.assertNotIn((q[0], name), loads_name, f"{w}: the planning reads {name}")
        for (env, q, c), (why, (kind, what)) in GATED_CALLS_OK.items():
            with self.subTest(call=(env, q, c)):
                self.assertTrue(why and env in revisit.PLAN_NEUTRAL)
                self.assertIn(c.split("(")[0].split(".")[-1] + "(", ast.unparse(ast.Module(
                    body=list(self.code.units[q]), type_ignores=[])), "a dead entry: take it off")
                if kind == "callee":
                    self.assertNotIn(what, self.planning, f"{c}: {what} runs in the planning")
                else:
                    self.assertNotIn(what, kinds, f"{c}: the planning names the kind {what!r}")

    def test_the_planning_reads_the_environment_by_name(self):
        """A computed name could be any switch's: only the keys' own functions (and the proxy list) do that."""
        found = set()
        for q in self.planning:
            for st in self.code.units[q]:
                for n in ast.walk(st):
                    if _environ_by_computed_name(n, self.code.aliases[q[0]], q[0], self.code):
                        found.add(q)
        self.assertEqual(found - ENV_BY_COMPUTED_NAME, set())

    def test_no_planning_kernel_reads_a_plan_neutral_switch(self):
        """No native kernel a planning function names can reach a read of a listed switch: its variable's name, or a
        Python value made from it asked of a module the kernel holds."""
        self.assertGreater(len(self.native.users(self.planning)[0]), 300, "the planning's kernels are found")
        for env in revisit.PLAN_NEUTRAL:
            with self.subTest(env=env):
                hit = self.native.hits(self.planning, env, self.flags[env])
                self.assertEqual(hit, {}, f"{env} is read by a kernel of the planning: "
                                          f"{[self.path_to(u) for _r, u in hit.values()][:3]}")

    def test_the_native_readers_are_found(self):
        """The reads that moved to Rust are seen where they are (else the test above passes on nothing)."""
        for env, kernel, what in (("BNE_WEAR_STRIPS", "rw_tile_chunks", "roadwear.STRIPS_ON"),
                                  ("BNE_RAIL_COLLIDE", "rail_tile_mesh", "railways.RAIL_COLLIDE"),
                                  ("BNE_ROADSIGNS", "ExperimentRules", "BNE_ROADSIGNS")):
            with self.subTest(env=env):
                self.assertIn(what, self.native.readers(env, self.flags[env]).get(kernel, ()))

    def test_every_registered_kernel_is_followed(self):
        """Each function and class the module registers is a unit; the crates are those earthfast is built from."""
        self.assertEqual(self.rust.unfound, set())
        cargo = (ROOT / "native" / "earthfast" / "Cargo.toml").read_text(encoding="utf-8")
        self.assertEqual(set(native_reach.CRATES), {"earthfast", *re.findall(r'path\s*=\s*"\.\./(\w+)"', cargo)})

    def test_native_name_tables_read_nothing(self):
        for (file, name), reader in NATIVE_NAME_TABLES.items():
            with self.subTest(table=name):
                (key,) = self.rust.infile[file, name]
                args = re.search(r"\((.*?)\)", self.rust.units[key].body, re.S).group(1)
                self.assertEqual({a.split(":")[1].strip() for a in args.split(",") if a.strip()}, {"&str"})
                self.assertEqual(self.rust.links(key)[0], self.rust._bare(file, "trim"), "it runs nothing else of ours")
                self.assertNotRegex(self.rust.units[key].body, r"\benv\b|getattr|call_method|Py")
                self.assertTrue(self.rust.infile[reader], "the unit that reads for it")

    def test_no_planning_kernel_reads_the_environment_by_a_computed_name(self):
        """... or as a whole: its name could be any switch's. (A Python function handing os.environ on is the other
        way there.)"""
        users, attrs = self.native.users(self.planning)
        found = set()
        for k in users:
            for u in self.native.reach(k, self.planning, attrs):
                if ENV_READ.search(self.rust.units[u].body) or "environ" in self.rust.units[u].lits:
                    found.add(u[:2])
        self.assertEqual(found, set(NATIVE_ENV_BY_COMPUTED_NAME))
        for unit, table in NATIVE_ENV_BY_COMPUTED_NAME.items():
            if table:
                with self.subTest(unit=unit):
                    (key,) = self.rust.infile[unit]
                    self.assertIn(table[1], self.rust.units[key].lits)
                    self.assertTrue(self.native.varstrs[table], "its names are found")
                    self.assertEqual(self.native.varstrs[table] & set(revisit.PLAN_NEUTRAL), set())
        handed = set()
        for q in self.planning:
            for st in self.code.units[q]:
                for n in ast.walk(st):
                    if isinstance(n, ast.Call) and any(isinstance(a, ast.Attribute) and a.attr == "environ"
                                                       for a in [*n.args, *(k.value for k in n.keywords)]):
                        handed.add((q, ast.unparse(n)[:80]))
        self.assertEqual({h for h in handed if h[0] not in ENV_BY_COMPUTED_NAME}, set())

    def test_the_generated_ground_is_not_read_by_the_planning(self):
        """BNE_GEN_GROUND (the generated ground, the default since 2026-11-27; no Experimental switch since) is read by
        no planning function (directly or through genground.ON and what is made from it): the shared decision
        archives, built before the default changed, and the default's plans agree (revisit.KEYED_ONLY_OFF keeps its
        other values out of every key); its "off" (the Ground setting's Aerial photos) is listed in PLAN_NEUTRAL, its
        gated photo-pipeline state allowed and checked (GATED_WRITES_OK, GATED_CALLS_OK)."""
        tv, readers = self.code.readers("BNE_GEN_GROUND")
        self.assertTrue(readers, "the switch is read somewhere")
        self.assertIn(("genground", "ON"), tv)
        hit = sorted(readers & self.planning)
        self.assertEqual(hit, [], [self.path_to(h) for h in hit][:3])
        self.assertIn("BNE_GEN_GROUND", revisit.PLAN_NEUTRAL)
        import srvrestart
        self.assertEqual(PAGE_SWITCHES["BNE_GEN_GROUND"],
                         srvrestart.apply_ground_source({}, {"version": 4, "groundSource": "photos"}))

    def test_the_guard_follows_a_value_chosen_by_a_branch(self):
        """A local assigned under a switch's test from something else (write_base's generated photo or the plain one)
        and written out after it: seen."""
        code = Code(SERVER)
        tv, _r = code.readers("BNE_GEN_GROUND")
        q = ("genground", "write_far_dds")
        code.units[q] = ast.parse("def f(x, out):\n    y = x\n    if ON:\n        y = x + 1\n    out.append(y)\n").body
        self.assertEqual(outside_writes(code, q, code.gated(q, tv, "BNE_GEN_GROUND", branches=True)),
                         ["out.append (line 5)"])

    def test_the_guard_finds_a_planted_read(self):
        """A planted read of a listed switch in a planning function, directly and through a module value: seen."""
        code = Code(SERVER)
        env = sorted(revisit.PLAN_NEUTRAL)[0]
        tv, _r = code.readers(env)
        flag = sorted(tv)[0]
        q = ("roads", "road_specs")
        own = list(code.units[q])
        for planted in (f"os.environ.get({env!r})", f"{flag[0]}.{flag[1]}"):
            code.aliases["roads"].setdefault(flag[0], ("mod", flag[0]))
            code.units[q] = own + ast.parse(f"x = {planted}").body
            code.info[q] = code.refs("roads", code.units[q])
            _tv, readers = code.readers(env)
            self.assertIn(q, readers & code.closure(ROOTS), planted)


class NativeGuardTest(unittest.TestCase):
    """The guard's native half finds a planted read."""

    @classmethod
    def setUpClass(cls):
        cls.code = Code(SERVER)
        cls.rust = native_reach.Rust(ROOT / "native")

    def hits(self, env, rust=None, unit=None, body=""):
        """What the planning's kernels read of env with body added to a planning function."""
        q = unit or ("roads", "road_specs")
        own, info = self.code.units[q], self.code.info[q]
        self.addCleanup(self.code.info.__setitem__, q, info)
        self.addCleanup(self.code.units.__setitem__, q, own)
        self.code.units[q] = own + ast.parse(body).body
        self.code.info[q] = self.code.refs(q[0], self.code.units[q])
        native = Native(self.code, rust or self.rust)
        return native.hits(native.closure(ROOTS), env, self.code.flag_vars(env))

    def test_a_planning_function_calling_a_reading_kernel(self):
        for env, body in (("BNE_WEAR_STRIPS", "import roadwear\nroadwear.tile_chunks(1, 2, 3, 4)"),
                          ("BNE_RAIL_COLLIDE", "fast._ef.rail_tile_mesh()"),
                          ("BNE_RAIL_COLLIDE", "getattr(fast._ef, 'rail_tile_mesh')()"),
                          ("BNE_ROADSIGNS", "import experimental\nexperimental.env_on({}, 'x')")):
            with self.subTest(env=env, body=body):
                self.code.aliases["roads"].setdefault("roadwear", ("mod", "roadwear"))
                self.code.aliases["roads"].setdefault("experimental", ("mod", "experimental"))
                self.assertTrue(self.hits(env, body=body))

    def test_a_read_planted_in_a_planning_kernel(self):
        """In a kernel the planning calls, in a function below it, through a constant, and through a Python function
        the kernel calls back."""
        rel = "earthfast/wearplan/planted.rs"
        call = "fast._ef.planted_kernel(1)"
        for env, text in (
                ("BNE_CATENARY", '#[pyfunction]\nfn planted_kernel() -> bool { std::env::var("BNE_CATENARY").is_ok() }'),
                ("BNE_CATENARY", 'const SWITCH: &str = "BNE_CATENARY";\nfn below() -> bool { std::env::var(SWITCH).is_ok() }\n'
                                 '#[pyfunction]\nfn planted_kernel() -> bool { below() }'),
                ("BNE_CLIFF_WALLS", 'struct T;\nimpl T { fn on(&self, m: &Obj) -> bool { m.getattr("CLIFF_WALLS_ON") } }\n'
                                    '#[pyfunction]\nfn planted_kernel(m: &Obj) -> bool { T.on(m) }')):
            with self.subTest(env=env, text=text):
                rust = native_reach.Rust(ROOT / "native", [(rel, text)])
                self.assertEqual(list(self.hits(env, rust, body=call)), ["planted_kernel"])
        rust = native_reach.Rust(ROOT / "native", [
            (rel, '#[pyfunction]\nfn planted_kernel(py: Python) { py.import("droprails").call_method0("enabled"); }')])
        self.hits("BNE_DROP_RAILS", rust, body=call)
        self.assertIn(("droprails", "enabled"), Native(self.code, rust).closure(ROOTS))
        # (a comment or a test names it: no read)
        rust = native_reach.Rust(ROOT / "native", [
            (rel, '#[pyfunction]\nfn planted_kernel() {} // "BNE_CATENARY"\n#[cfg(test)]\nmod tests { fn planted() '
                  '{ std::env::var("BNE_CATENARY"); } }')])
        self.assertEqual(self.hits("BNE_CATENARY", rust, body=call), {})


# A read of the process's environment whose name is no string (std::env::var(name), vars())
ENV_READ = re.compile(r"\benv::(?:vars(?:_os)?\s*\(|var(?:_os)?\s*\(\s*[^\s\"])")


def _plain_call(func):
    """A call that only reads the environment or converts a value (no effect beyond its result)."""
    return func in ("os.environ.get", "bool", "int", "float", "str", "frozenset", "set", "tuple") or \
        func.endswith((".strip", ".lower", ".upper", ".split")) or func.startswith("os.environ.get(")


def _environ_by_computed_name(n, aliases, m, code):
    """A read of os.environ whose name is neither a string constant nor a module name holding one; or a loop over it."""
    def environ(e):
        return isinstance(e, ast.Attribute) and e.attr == "environ"

    def constant(e):
        if isinstance(e, ast.Constant):
            return True
        if isinstance(e, ast.Name) and code.top.get((m, e.id)) == "v":
            return True                 # (a module constant: the guard's string search covers its value)
        return False
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and environ(n.func.value):
        if n.func.attr in ("items", "keys", "values", "copy"):
            return True
        if n.func.attr in ("get", "pop", "setdefault") and n.args and not constant(n.args[0]):
            return True
    if isinstance(n, ast.Subscript) and environ(n.value) and not constant(n.slice):
        return True
    if isinstance(n, (ast.For, ast.comprehension)):
        it = n.iter
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "sorted" and it.args:
            it = it.args[0]
        if environ(it):
            return True
    return False


class KeysTest(unittest.TestCase):
    """The defaults keep today's keys; only plan-neutral switches on: the plans' keys are the defaults'; a switch off
    the list still keeps them apart; every other key holds every switch."""

    VERSIONS = {"overture": "2026-01-21.0", "source": "overture"}

    def setUp(self):
        self.addCleanup(_fresh_keys)
        self.addCleanup(_clean_env().stop)
        _fresh_keys()

    def keys(self, env):
        import bakepack
        import decisions
        with mock.patch.dict(os.environ, env):
            _fresh_keys()
            return {"plans_switches": revisit.plans_switches_key(),
                    "plans": revisit.format_key("plans", "9.21", "r10", "w1s1", self.VERSIONS, (14, 1, 2)),
                    "cellfacts": revisit.format_key("cellfacts", 21, "specs", ("14/1/2", 0, "{}"), (False,)),
                    "vkey": decisions.vkey(dict(self.VERSIONS))[0],
                    "bake": bakepack.switches(),
                    "switches": revisit.switches_key(), "code": revisit.code_key(),
                    "other_kind": revisit.format_marker("otherkind", 1)}

    def test_defaults_are_todays_keys(self):
        import bakepack
        import decisions
        import roads
        _fresh_keys()
        empty = hashlib.sha1().hexdigest()[:16]
        self.assertEqual(revisit.switches_key(), empty)
        self.assertEqual(revisit.plans_switches_key(), empty, "the same hash of the same (no) variables")
        for kind in ("plans", "cellfacts", "otherkind"):
            self.assertEqual(revisit.format_marker(kind, 7), f"fmt:{kind}:7:{empty}:iso1",
                             "the marker as before, salted (tq557 iso-F)")
        self.assertEqual(decisions.vkey_doc(dict(self.VERSIONS))["switches"], empty)
        old = hashlib.sha1(f"BNE_BRIDGE_PROFILE={roads.bridge_profile_mode()}".encode()).hexdigest()[:16]
        self.assertEqual(bakepack.switches(), old, "the packs' and BeamMP shares' switches as before")
        # (and with a switch off the list set, every key as before: the list takes nothing else out)
        with mock.patch.dict(os.environ, {"BNE_BUMPS": "1", "BNE_DEM_ZOOM": "13"}):
            _fresh_keys()
            h = hashlib.sha1(b"BNE_BUMPS=1BNE_DEM_ZOOM=13").hexdigest()[:16]
            self.assertEqual(revisit.switches_key(), h)
            self.assertEqual(revisit.plans_switches_key(), h)
            self.assertEqual(revisit.format_marker("plans", 7), f"fmt:plans:7:{h}:iso1")

    def test_only_neutral_switches_keep_the_plans_keys(self):
        base = self.keys({})
        plans_kinds = ("plans_switches", "plans", "cellfacts", "vkey", "bake")
        every = {}
        for env in sorted(revisit.PLAN_NEUTRAL):
            on = _switch_env(env)
            every.update(on)
            with self.subTest(env=env):
                got = self.keys(on)
                for k in plans_kinds:
                    self.assertEqual(got[k], base[k], k)
                for k in ("switches", "code", "other_kind"):
                    self.assertNotEqual(got[k], base[k], f"{k}: every other cache keeps it apart")
        got = self.keys(every)
        for k in plans_kinds:
            self.assertEqual(got[k], base[k], f"all of them together: {k}")

    def test_a_switch_off_the_list_still_counts(self):
        base = self.keys({})
        neutral = sorted(revisit.PLAN_NEUTRAL)[0]
        bumps = self.keys({"BNE_BUMPS": "1"})
        both = self.keys({"BNE_BUMPS": "1", neutral: "on"})
        for k in ("plans_switches", "plans", "cellfacts", "vkey", "bake"):
            self.assertNotEqual(bumps[k], base[k], k)
            self.assertEqual(both[k], bumps[k], f"{k}: the neutral one adds nothing to it")
        self.assertNotEqual(both["switches"], bumps["switches"])

    def test_the_generated_ground(self):
        """Its default (unset) and its "on" values: the default's keys, every one (the archives, the packs, the shares,
        the code); its "off" (the settings page's Aerial photos): plan-neutral (the plans' keys, the archives' vkey, the
        packs' and shares' switches the default's), a build switch in every other key (code_key, switches_key)."""
        base = self.keys({})
        for v in ("on", "1", "yes", "true", "", "enabled", " On "):
            with self.subTest(v=v):
                self.assertEqual(self.keys({"BNE_GEN_GROUND": v}), base)
        off = self.keys({"BNE_GEN_GROUND": "off"})
        for v in ("OFF", " off ", "0", "false", "no"):
            with self.subTest(v=v):
                self.assertEqual(self.keys({"BNE_GEN_GROUND": v}), off, "off is keyed as one spelling")
        for k in ("plans_switches", "plans", "cellfacts", "vkey", "bake"):
            self.assertEqual(off[k], base[k], k)
        for k in ("switches", "code", "other_kind"):
            self.assertNotEqual(off[k], base[k], k)

    def test_deck_piece_keys(self):
        base = self.keys({})
        off = self.keys({"BNE_DECK_PIECES": "off"})
        for key in ("plans_switches", "plans", "cellfacts", "vkey", "bake"):
            self.assertEqual(off[key], base[key], key)
        for key in ("switches", "code", "other_kind"):
            self.assertNotEqual(off[key], base[key], key)
        for spelling in ("on", "1", ""):
            self.assertEqual(self.keys({"BNE_DECK_PIECES": spelling}), base)
        for spelling in ("0", " NO ", "false"):
            self.assertEqual(self.keys({"BNE_DECK_PIECES": spelling}), off)

    def test_the_settings_page_neutral_ones(self):
        """The settings page's switches whose variables are all listed keep the archives (the user's tester)."""
        base = self.keys({})
        seen = 0
        for sid, _env, needs in experimental.FEATURES:
            env = experimental.env_for({"version": 5, **{d: False for d in experimental.DEFAULT_ON}, sid: True,
                                          **({needs: True} if needs else {})})
            if not set(env) <= set(revisit.PLAN_NEUTRAL):
                continue
            seen += 1
            with self.subTest(sid=sid):
                self.assertEqual(self.keys(env)["vkey"], base["vkey"])
        self.assertEqual(seen, len({sid for sid, env, _n in experimental.FEATURES
                                    if set(env) <= set(revisit.PLAN_NEUTRAL)}))
        self.assertGreater(seen, 0)


CORPUS = Path(os.environ.get("BNGE_PORTCHECK_CACHE") or os.path.expanduser("~/bnge-tests/portcheck/cache"))


@unittest.skipUnless(os.environ.get("PLAN_NEUTRAL_CORPUS") == "1",
                     "builds the corpus once per listed switch (minutes): set PLAN_NEUTRAL_CORPUS=1")
class CorpusTest(unittest.TestCase):
    """tools/portcheck/build.py with each listed switch on and with none, offline from the frozen corpus cache
    (PLAN_NEUTRAL_PLACES, default laramie: a small place with rails, crossings and gravel; the full corpus run is the
    commit's report; PLAN_NEUTRAL_SWITCHES=a,b: only those): plancmp.py and factcmp.py find every plan and fact
    byte-identical."""

    def build(self, out, env):
        e = {k: v for k, v in os.environ.items() if not revisit.keyed_env(k)}
        e.update(env)
        r = subprocess.run(["nice", "-n", "15", sys.executable, str(ROOT / "tools" / "portcheck" / "build.py"),
                            "--cache", str(CORPUS), "--out", out, "--places", self.places], env=e,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def cmp(self, tool, a, b):
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "portcheck" / tool), a, b, "--places", self.places],
                           capture_output=True, text=True)
        return r.returncode, r.stdout.strip().splitlines()[-1:] if r.stdout.strip() else r.stderr

    def test_plans_and_facts_identical(self):
        self.assertTrue(CORPUS.is_dir(), f"requested corpus cache missing at {CORPUS}")
        self.places = os.environ.get("PLAN_NEUTRAL_PLACES", "laramie")
        with tempfile.TemporaryDirectory(dir=os.path.expanduser("~/bnge-tests") if
                                         os.path.isdir(os.path.expanduser("~/bnge-tests")) else None) as tmp:
            base = os.path.join(tmp, "base")
            self.build(base, {})
            only = [x for x in os.environ.get("PLAN_NEUTRAL_SWITCHES", "").split(",") if x]
            for env in sorted(revisit.PLAN_NEUTRAL):
                if only and env not in only:
                    continue
                on = _switch_env(env)
                with self.subTest(env=env):
                    out = os.path.join(tmp, env)
                    self.build(out, on)
                    for tool in ("plancmp.py", "factcmp.py"):
                        code, last = self.cmp(tool, base, out)
                        self.assertEqual(code, 0, f"{env}: {tool}: {last}")


if __name__ == "__main__":
    unittest.main()
