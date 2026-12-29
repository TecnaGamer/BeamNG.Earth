"""tq474 = tq456 slice C's T0 / T1 (~/bnge-aiops/handoffs/tq456c/design-r1.md sec. 3, design-r2.md sec. 3, design-r3.md
sec. 4 row 1): every shared store a short making can reach, found by running every road entry point on a small map
under each kind of fault and recording what was written where, then compared with a clean run of the same map.

HOW TO RUN (one core, no network, no game; off by default so the normal suite skips it):
  T0, on dev (records, asserts nothing dev is known to fail):
    cd ~/bnge-tests/tq474-t1 && BNGE_CLOSURE=t0 BNGE_CLOSURE_OUT=~/bnge-aiops/handoffs/tq456c \
      BNGE_STORE_TABLE=<store-table.tsv made by gen_table.py at THIS commit> nice python3 server/tests/test_store_closure.py -v
    (gen_table.py writes beside itself: copy it to a scratch dir first and run `python3 -I <copy> <rev>` there; the
    handoff's store-table.tsv is fb61cbd46's, its lines do not match this commit. BNGE_STORE_TABLE is optional.)
  T1, on the fixed code: BNGE_CLOSURE=t1 (asserts); BNGE_CLOSURE_CASES=standin_fresh,dem_standin limits the faults
    (a slice runs the cases it closes). A slice that passes all of them flips DEFAULT_MODE to "t1".
OUTPUT (BNGE_CLOSURE_OUT, default the temp dir; T0 writes, T1 writes the same files and then asserts):
  t0-makers.tsv   site (file:line, repo-relative, as store-table.tsv) | key (role:memo[path], ints as *) |
                  fault kind (case/what moved: ordinary, lidar, scope, scope-lidar, expiry, other-thread) |
                  entry point (role.entry) | FAST_GAP. A row = a write made while a fault count had moved since the
                  entry point began (case "x>reader" / "x>L2": the reads after the fault healed).
  t0-problems.tsv case | FAST_GAP | check | where | detail | last writer: (1) a shared key that differs from the clean
                  run's, (2) a complete-scope read that differs, a _FACTS_MEM entry or cache file that differs or that
                  the clean run did not make, unattributed writes, entry-point errors, and per case the faults fired.
  t0-unreached.tsv (with BNGE_STORE_TABLE) store-table sites (class != OTHER) no recorded write reached.
Roles: far (gradesep_kept's far fixture: a trunk at home here, 300 m into EAST, EAST a whole layer or a stand-in), own
(test_admit's tunnels with its gradesep hook), placed (a placed road onto a bridge), ramp (placed carriageways + an
exit ramp), places (ev / fuel candidates); east* = the neighbour layers (recorded, not compared).
NOT DONE here (skeleton / TODO, said where): the German shard and _lane_context faults, a short loader row x {memory,
cellfacts, run file} (test_ranges_race's 4 cases = T2, land with C1: they fail on dev), the LevelLayer.rules call
discipline and the twin (C2a), the second reader at publication (r2 sec. 3 item 5: C1's commit points), the grading
cell plan and roadz.lidar_inputs entry points, the stage / region / BeamMP / lidar-Lines stores, the mutation checks
(C1's _making, C3's _near). The transient short fit is not a case of its own: on dev gap_answers says it exactly as a
committed rule (None + a lidar fault), so lidar_rule covers both until C2a's roadz.SHORT."""
import ast
import csv
import glob
import os
import shutil
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import _recstore as rs  # noqa: E402
import evchargers as ev  # noqa: E402
import fast  # noqa: E402
import gasstations as gs  # noqa: E402
import gradesep  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import roadz  # noqa: E402
import test_gradesep_kept as gk  # noqa: E402
import test_placement as tp  # noqa: E402
from test_admit import EAST, KEY, Base, Md, own_layer  # noqa: E402
from test_evchargers import places  # noqa: E402

DEFAULT_MODE = "off"            # dev: off (T0 by env). The slices that pass T1 flip it to "t1".
MODE = (os.environ.get("BNGE_CLOSURE") or DEFAULT_MODE).lower()
OUT = os.path.expanduser(os.environ.get("BNGE_CLOSURE_OUT") or os.path.join(tempfile.gettempdir(), "tq456c"))
FAULTS = ["standin_fresh", "standin_held", "neighbour_raises", "dem_standin", "expiry", "lidar_rule", "lidar_raises"]
CASES = [c for c in (os.environ.get("BNGE_CLOSURE_CASES") or ",".join(FAULTS)).split(",") if c]
# keys a faulted run may hold that a clean one does not: the short side and its marks (r3 I2), dev's own marks, and the
# sticky committed lidar rule (by design, adjudication2 P1-2)
ALLOW_KEYS = {"_faulty", "_bnge_short", "_ranges_short_until", "_ranges_owner", "_lidar_rule", "_bnge_fallback"}
PLACE_ROWS = [("pla-ev", (100.0, 100.0), {"basic_category": "ev_charging_station", "name": "ChargePoint"}),
              ("pla-gas", (300.0, 100.0), {"basic_category": "gas_station", "name": "Sunoco"})]
FLAT = SimpleNamespace(sample=lambda la, lo, z: np.zeros(np.shape(la)))


class FakeProv:
    """roadz.PROVIDER as roads._lidar_answers asks it: clean answers, the rule (None + its lidar fault, as gap_answers
    says a session's rule and a short fit alike on dev), or raising."""
    enabled = lidar = True

    def __init__(self):
        self.mode = "clean"

    def gap_answers(self, keys, src="lidar"):
        if self.mode == "lidar_raises":
            raise RuntimeError("tq474: gap answers raised")
        if self.mode == "lidar_rule":
            revisit.fault(lidar=True)
            return {k: None for k in keys}
        return {k: [] for k in keys}

    def observed(self, *a, **k):
        return None


PROV = FakeProv()               # (one object: roads._ranges_mem_key holds its id, the cases' keys must match)


def clean_east():
    return gk.east_layer(["nb_other", "ca1"], {1: [(0.6, 0.62, "bridge")]})


class _Faulting:
    """md.cell with the case's fault where EAST is read."""

    def set_fault(self, fault):
        self.fault, self.dem = fault, FLAT
        if fault == "dem_standin":
            gk.short_dem(self)

    def cell(self, key, layers=(), kind="demand"):
        if key == EAST and self.fault == "neighbour_raises":
            raise RuntimeError("tq474: neighbour read raised")
        if key == EAST and self.fault == "expiry":
            revisit.expires(time.time() + 600.0)
        return super().cell(key, layers, kind)


class FarMd(_Faulting, gk.FarMd):
    def __init__(self, rec, fault):
        gk.FarMd.__init__(self, None)
        self.rec = rec
        self.set_fault(fault)

    def set_fault(self, fault):
        _Faulting.set_fault(self, fault)
        stand = fault in ("standin_fresh", "standin_held")
        east = gk.east_layer(["nb_other"], standin=time.monotonic()) if stand else clean_east()
        self.east = self.rec.wrap(east, "east")


class OwnMd(_Faulting, Md):
    def __init__(self, rec, fault):
        Md.__init__(self)
        for k, f in self.mem.items():
            rec.wrap(f, "east-" + k)
        self.set_fault(fault)

    def set_fault(self, fault):
        _Faulting.set_fault(self, fault)
        self.standin = fault == "standin_fresh"


def build(rec, fault, far_md, own_md):
    """{role: layer} of one case, each __dict__ a RecDict."""
    far = gk.far_layer(far_md)
    own = own_layer()
    own.__dict__["_bnge_gradesep"] = gradesep.hook(own_md, KEY)
    out = {"far": far, "own": own, "placed": tp.east_with_deck(True), "ramp": tp.carriageways(True, ramp=True)[0]}
    for name in ("placed", "ramp"):
        out[name].__dict__.update(_bnge_cell=(str(KEY), "roads", name), _bnge_gradesep=gradesep.hook(far_md, KEY),
                                  _bnge_neighbours=gradesep.neighbours_hook(far_md, KEY))
    pl = places(PLACE_ROWS)
    pl.__dict__["_bnge_cell"] = (str(KEY), "places", "{}")
    if fault == "standin_fresh":
        pl.__dict__["_bnge_fallback"] = time.monotonic()
    out["places"] = pl
    if fault == "standin_held":             # (the stand-in's fault was its first taker's: held, served silently)
        for f in out.values():
            if "_bnge_neighbours" in f.__dict__:
                gk.held(f, str(EAST))
    return {r: rec.wrap(f, r) for r, f in out.items()}


def _each(name):
    return lambda f: [getattr(roads, name)(f, i) for i in range(len(f))]


def _whole(name):
    return lambda f: getattr(roads, name)(f)


def _joints(f):
    pl = roads.placement_context([f])
    return [pl.joints(f, i, str(f.ids[i])) for i in range(len(f))]


ROAD_EPS = ([(n, _each(n)) for n in ("level_ranges", "raw_level_ranges", "rule_level_ranges", "ground_parts",
                                     "bridge_parts", "tunnel_parts")]
            + [("part_keys", lambda f: [roads.part_keys(f, i, w) for i in range(len(f)) for w in ("bridge", "tunnel")])]
            + [(n, _whole(n)) for n in ("road_specs", "road_tapers", "lane_shifts", "lane_flow", "bridge_specs")]
            + [("gradesep_hook", lambda f: f.__dict__["_bnge_gradesep"](f) if "_bnge_gradesep" in f.__dict__ else None),
               ("placement_joints", _joints)])
# TODO(T1 full matrix): ("cell_plan", grading one cell through Grader._plan_cell) and ("lidar_inputs", RoadZ.lidar_inputs)
# need a Grader / RoadZ over a MapData: not built here.
PLACE_EPS = [("ev_candidates", lambda f: ev._ev_candidates(f)), ("fuel_candidates", lambda f: gs._candidates(f))]


def eps(role):
    return PLACE_EPS if role == "places" else ROAD_EPS


def mem_fp():
    """_FACTS_MEM's entries said clean (an entry carrying an `until` is a marked short one: dev's own idiom)."""
    keep = {k: v for k, v in list(roads._FACTS_MEM.items())
            if not (isinstance(v, dict) and v.get("until") is not None)}
    return rs.fingerprint(keep, "_FACTS_MEM:")


def mods_fp():
    """The module memos: _MOUTH_MEMO, and each Placement behind _PLACEMENT_LRU (its _jmemo keys without id(feats))."""
    out = rs.fingerprint(dict(roads._MOUTH_MEMO), "_MOUTH_MEMO:")
    for j, (_k, pl) in enumerate(list(roads._PLACEMENT_LRU)):
        out.update(rs.fingerprint({"on": pl.on, "_index": pl._index,
                                   "_jmemo": {k[1:]: v for k, v in pl._jmemo.items()}}, f"placement{j}:"))
    return out


def _top(path):
    return path.split(":", 1)[-1].split("[")[0].split(".")[0]


@unittest.skipUnless(MODE in ("t0", "t1"), "BNGE_CLOSURE=t0 (record) or t1 (assert): see the file's header")
class StoreClosure(Base):
    def setUp(self):
        super().setUp()
        self.rec = rs.Recorder()
        self.problems, self.fired = [], {}
        real_mem = roads._FACTS_MEM
        self.addCleanup(setattr, roads, "_FACTS_MEM", real_mem)
        self.addCleanup(lambda: [shutil.rmtree(t, ignore_errors=True) for t in self.tmps])
        store, run_store = rs.stores(self.rec, revisit.store, roads._run_facts_store)
        roads.LIDAR_GAPS_ON = True      # (Base's tearDown puts the caller's back; a patch would undo it to Base's)
        patches = [mock.patch.object(roads, "_lidar_cell", lambda c: ["lidar"]),
                   mock.patch.object(roadz, "PROVIDER", PROV), mock.patch.object(revisit, "store", store),
                   mock.patch.object(roads, "_run_facts_store", run_store)]
        if getattr(fast, "_ef", None) is not None:
            patches.append(mock.patch.object(fast, "_ef", rs.EfProxy(fast._ef, self.rec)))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def problem(self, case, fg, check, where, detail, site="-"):
        self.problems.append((case, fg, check, where, detail, site))

    def writer(self, path):
        """The last logged writer of path or of a dict it is in."""
        p = path
        while p:
            if p in self.rec.last:
                return self.rec.last[p]
            cut = max(p.rfind("["), p.rfind("."))
            p = p[:cut] if cut > p.find(":") else ""
        return "unattributed"

    def call(self, case, fg, role, ep, fn, f, watched):
        """(digest of fn(f), its scope saveable), recorded; a change no logged write explains noted."""
        before = {r: rs.fingerprint(x.__dict__, r + ":") for r, x in watched.items()}
        before["mods"] = mods_fp()
        self.rec.begin(case, fg, f"{role}.{ep}")
        mv = ""
        try:
            with revisit.scope() as b:
                self.rec.scope = b
                v = fn(f)
            mv = self.rec.moved()
            out = (rs.digest(v), revisit.saveable(b))
        except Exception as e:      # (a fault may raise legitimately: noted, the matrix goes on)
            mv = self.rec.moved()
            out = (f"error:{type(e).__name__}", False)
            self.problem(case, fg, "error", f"{role}.{ep}", f"{type(e).__name__}: {e}"[:200])
        finally:
            writes = set(self.rec.writes)
            self.rec.end()
        after = {r: rs.fingerprint(x.__dict__, r + ":") for r, x in watched.items()}
        after["mods"] = mods_fp()
        for r in after:
            for p in rs.unattributed(rs.changed(before[r], after[r]), writes):
                self.problem(case, fg, "unattributed write", f"{role}.{ep}", rs.gen(p), mv or "no fault")
                if mv:
                    self.rec.rows.append({"site": "unattributed", "path": p, "moved": mv, "case": case,
                                          "fast_gap": fg, "entry": f"{role}.{ep}"})
        return out

    def run_case(self, fault, fg):
        self.fresh_cache()
        roads._FACTS_MEM = rs.RecOD(self.rec)
        with roads._PLACEMENT_LOCK:
            roads._PLACEMENT_LRU.clear()
        roads._MOUTH_MEMO.clear()
        PROV.mode = fault if fault.startswith("lidar") else "clean"
        far_md, own_md = FarMd(self.rec, fault), OwnMd(self.rec, fault)
        lay = build(self.rec, fault, far_md, own_md)
        watched = dict(lay, east=far_md.east, **{"east-" + k: f for k, f in own_md.mem.items()})
        g0, vals = revisit._faults[0], {}
        for role, f in lay.items():
            for ep, fn in eps(role):
                vals[(role, ep)] = self.call(fault, fg, role, ep, fn, f, watched)
        self.fired[(fault, fg)] = revisit._faults[0] - g0
        st = {"fp": {r: rs.fingerprint(x.__dict__, r + ":") for r, x in watched.items()}, "vals": vals,
              "mem": mem_fp(), "files": rs.files(revisit.CACHE_DIR), "mods": mods_fp()}
        return st, lay, far_md, own_md

    def readers(self, fault, fg, clean, vol, lay, far_md, own_md):
        """(2): the fault healed, a fresh-scope reader of the same layers and a fresh decode L2 (the map data's next
        load of the cells; _FACTS_MEM and the cache kept): a complete read must be the clean run's."""
        for md in (far_md, own_md):
            md.set_fault("clean")
        PROV.mode = "clean"
        for tag, lays in (("reader", lay), ("L2", build(self.rec, "clean", far_md, own_md))):
            watched = dict(lays, east=far_md.east)
            for role, f in lays.items():
                for ep, fn in eps(role):
                    got, ok = self.call(f"{fault}>{tag}", fg, role, ep, fn, f, watched)
                    want = clean["vals"].get((role, ep))
                    if ok and want is not None and (role, ep) not in vol["vals"] and got != want[0]:
                        self.problem(fault, fg, f"(2) {tag}", f"{role}.{ep}", "complete read differs from the clean run's")
        for name, now in (("_FACTS_MEM", mem_fp()), ("cache file", rs.files(revisit.CACHE_DIR))):
            key = {"_FACTS_MEM": "mem", "cache file": "files"}[name]
            for p, d in now.items():
                c = clean[key].get(p)
                if p not in vol[key] and c != d and not (key == "mem" and d == "<dict>" and c is None):
                    self.problem(fault, fg, f"(2) {name}", rs.gen(p), "not made by the clean run" if c is None
                                 else "differs from the clean run's", self.writer(p) if key != "files" else "-")

    def shared(self, fault, fg, clean, vol, st):
        """(1): every shared key of the faulted run absent, short-side, or the clean run's (arrays by content)."""
        for role, fp in st["fp"].items():
            if role.startswith("east"):
                continue
            for p, d in fp.items():
                if _top(p) in ALLOW_KEYS or p in vol["fp"].get(role, ()):
                    continue
                c = clean["fp"].get(role, {}).get(p)
                if c != d:
                    self.problem(fault, fg, "(1) shared", rs.gen(p), "not in the clean run" if c is None
                                 else "differs from the clean run's", self.writer(p))
        for p, d in st["mods"].items():     # (module memos, at the case's end: the readers' L2 adds Placements)
            c = clean["mods"].get(p)
            if p not in vol["mods"] and c != d:
                self.problem(fault, fg, "(1) module memo", rs.gen(p), "not in the clean run" if c is None
                             else "differs from the clean run's", "unattributed")

    def test_matrix(self):
        for fg in (False, True):
            with mock.patch.object(roads, "RANGE_OWNERS", fg):
                clean = self.run_case("clean", fg)[0]
                again = self.run_case("clean", fg)[0]       # (what differs between two clean runs: times, ids)
                vol = {k: set(rs.changed(clean[k], again[k])) for k in ("mem", "files", "mods")}
                vol["fp"] = {r: set(rs.changed(clean["fp"].get(r, {}), again["fp"].get(r, {}))) for r in clean["fp"]}
                vol["vals"] = {k for k in clean["vals"] if clean["vals"][k] != again["vals"].get(k)}
                for fault in CASES:
                    st, lay, far_md, own_md = self.run_case(fault, fg)
                    self.shared(fault, fg, clean, vol, st)
                    self.readers(fault, fg, clean, vol, lay, far_md, own_md)
        for (case, fg), n in sorted(self.fired.items()):
            self.problem(case, fg, "fixture", "-", f"faults fired: {n}" + (" (NOT REACHED)" if n == 0 and case not in (
                "clean", "standin_held", "expiry") else ""))
        makers = [(r["site"], rs.gen(r["path"]), f"{r['case']}/{r['moved']}", r["entry"], r["fast_gap"])
                  for r in self.rec.rows if r["moved"]]
        rs.write_tsv(os.path.join(OUT, "t0-makers.tsv"), ["site", "key", "fault_kind", "entry_point", "fast_gap"], makers)
        rs.write_tsv(os.path.join(OUT, "t0-problems.tsv"), ["case", "fast_gap", "check", "where", "detail", "site"],
                     self.problems)
        unreached = self.static_half()
        if MODE == "t1":
            errs = [p for p in self.problems if p[2] == "error" and p[0] == "clean"]
            real = [p for p in self.problems if p[2] not in ("fixture", "error")
                    and not (p[2] == "unattributed write" and p[5] == "no fault")]
            self.assertEqual(errs + real + unreached, [])

    def static_half(self):
        """(4): store-table sites (gen_table.py at this commit, class != OTHER) minus the reached set; T1: each left
        must be in BNGE_STORE_ALLOW (site<TAB>reason). TODO: the allowlist is not written yet (it comes from T0)."""
        path = os.environ.get("BNGE_STORE_TABLE")
        if not path:
            return []
        reached = {r["site"] for r in self.rec.rows}
        with open(os.path.expanduser(path), encoding="utf-8") as fh:
            rows = [r for r in csv.DictReader(fh, delimiter="\t") if r.get("class") != "OTHER"]
        left = [(r["file:line"], r.get("what", ""), r.get("class", "")) for r in rows if r["file:line"] not in reached]
        rs.write_tsv(os.path.join(OUT, "t0-unreached.tsv"), ["site", "what", "class"], left)
        allow = set()
        if os.environ.get("BNGE_STORE_ALLOW"):
            with open(os.path.expanduser(os.environ["BNGE_STORE_ALLOW"]), encoding="utf-8") as fh:
                allow = {ln.split("\t")[0] for ln in fh if ln.strip() and "\t" in ln}
        return [s for s in left if s[0] not in allow]


@unittest.skipUnless(MODE == "t1", "T1 only: the short side's literals exist from C1 on")
class ShortSideLiterals(unittest.TestCase):
    """r2 2.1 / r3 3.1: "_faulty" is read and written only by the short-side helpers (and popped by roadlanes'
    invalidate); the three old row keys no longer exist on a layer (roadlanes' pop list only)."""
    ALLOWED = {"_faulty": {("roads.py", "_short_get"), ("roads.py", "_short_put"), ("roadlanes.py", "invalidate"),
                           # (the helpers C1+ / C2a / tq487 / tq491 added over the same short side: each one the only
                           # reader / writer of its own entry, none a second path to a clean publish)
                           ("roads.py", "_short_rows_entry"), ("roads.py", "_short_rows_get"),
                           ("roads.py", "_raw_memo"), ("roads.py", "_structure_pair"), ("roads.py", "_level_twin"),
                           ("roadsys.py", "_rails_in"), ("speedsigns.py", "_cell_rows"),
                           # (one lets short values go, one gives a layer's copy a short side of its own)
                           ("roads.py", "_short_drop"), ("roads.py", "_short_copy")},
               "_raw_level_ranges": {("roadlanes.py", "invalidate")},
               "_rule_level_ranges": {("roadlanes.py", "invalidate")},
               "_level_ranges": {("roadlanes.py", "invalidate")}}

    def test_literals(self):
        bad = []
        for fp in sorted(glob.glob(os.path.join(HERE, "..", "*.py"))):
            name = os.path.basename(fp)
            with open(fp, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), fp)
            stack = []

            def visit(node):
                fn = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                if fn:
                    stack.append(node.name)
                if isinstance(node, ast.Constant) and node.value in self.ALLOWED:
                    if not any((name, s) in self.ALLOWED[node.value] for s in stack):
                        bad.append(f"{name}:{node.lineno} {node.value} in {'.'.join(stack) or '<module>'}")
                for ch in ast.iter_child_nodes(node):
                    visit(ch)
                if fn:
                    stack.pop()
            visit(tree)
        self.assertEqual(bad, [])


@unittest.skipUnless(MODE == "t1", "T1 only")
class Mutations(unittest.TestCase):
    """(3): each gate bypassed by a monkeypatch must make StoreClosure's matrix (standin_fresh, dem_standin) fail."""

    def test_gates_bypassed_fail(self):
        # TODO(C1, C3): (a) roads._making forced clean, (b) roads._near without its fault, (c) the rows commit forced;
        # for each: patch, run StoreClosure.test_matrix's body with CASES limited, assert self.problems is not empty.
        # Their signatures are C1's / C3's and are not written yet.
        missing = [n for n in ("_making", "_near") if not hasattr(roads, n)]
        self.skipTest(f"TODO: mutation checks need C1 / C3 (missing: {missing or 'none: write them now'})")


if __name__ == "__main__":
    unittest.main()
