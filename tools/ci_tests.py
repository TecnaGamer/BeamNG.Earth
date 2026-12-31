#!/usr/bin/env python3
"""What GitHub's runs test: the plan of the shards, the verdict over their results, and what a pull request may skip.

    python3 tools/ci_tests.py plan --os linux --shards 4         # the shards, their expected times, what is not run
    python3 tools/ci_tests.py run --os linux --shard 2/4         # one shard, then its verdict (.github/workflows/tests-os.yml)
    python3 tools/ci_tests.py summary --results DIR              # every shard's results against the whole plan
    python3 tools/ci_tests.py times --results DIR                # tools/ci_times.json from a run's result artifacts
    python3 tools/ci_tests.py changes | native-key | depinfo     # the workflow's own questions, see the functions

Linux runs every server/tests/test_*.py, so a new file is picked up by itself. Windows runs quality_gate.MODULES; --all
tries every file there too. tools/ci_tests.txt lists what cannot run on GitHub and the skips and expected failures that
are known. Any other skip or expected failure, a test module without a result and a list entry that names no test fail the
run. Nothing is retried. Each module runs in a process of its own (tools/run_tests.py).
"""
import argparse
import ast
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import quality_gate

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "server" / "tests"
LIST = ROOT / "tools" / "ci_tests.txt"
TIMES = ROOT / "tools" / "ci_times.json"
DEFAULT_S = 20          # a module ci_times.json does not know yet
PAR = 3                 # modules at a time (the runners have 4 cores; the session tests start servers of their own)
KINDS = ("notrun", "skip", "xfail")
SYSTEMS = ("linux", "windows")
Entry = collections.namedtuple("Entry", "kind os id reason")

# The jobs a pull request may leave out: only when the merge changes nothing under these paths.
ALWAYS = (".github/", "tools/ci_tests.")
JOBS = {
    "radio": ("native/radio/", "native/weathersynth/", "tools/build_weathersynth.py"),
    "wxrelay": ("native/wxrelay/",),
}
# What the native module is built from. depinfo compares it with cargo's own list after every build.
MODULE_INPUTS = ("native", "tools/build_native.py")


def entries(text=None):
    found = []
    for n, line in enumerate((LIST.read_text(encoding="utf-8") if text is None else text).splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        head, bar, reason = line.partition(" | ")
        words = head.split()
        if not bar or not reason.strip() or len(words) != 3 or words[0] not in KINDS or words[1] not in (*SYSTEMS, "any"):
            raise ValueError(f"{LIST.name}:{n}: want 'KIND OS TEST | REASON': {line!r}")
        found.append(Entry(*words, reason.strip()))
    return found


def covers(listed, test):
    """Whether a listed module, class or test is this test or holds it."""
    return test == listed or test.startswith(listed + ".")


def of(listed, kind, system):
    return [e for e in listed if e.kind == kind and e.os in (system, "any")]


def all_modules():
    return sorted(p.stem for p in TESTS.glob("test_*.py"))


def source_of(module):
    return (TESTS / f"{module}.py").read_text(encoding="utf-8")


def nothing_left(module, names, source):
    """Whether the classes in names ("module.Class") are all of the module's tests. When in doubt False: the module is
    then started, and one without a test is red."""
    tree = ast.parse(source)
    imported = [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]
    if any(isinstance(n, ast.ImportFrom) and ((n.module or "").split(".")[-1].startswith("test_")
                                             or any(a.name == "*" for a in n.names)) for n in imported):
        return False            # (another file's test classes would run here too)
    if any(isinstance(n, (ast.FunctionDef, ast.Name)) and "load_tests" in (getattr(n, "name", ""), getattr(n, "id", ""))
           for n in ast.walk(tree)):
        return False
    # (a class without a base holds no tests of its own)
    classes = {f"{module}.{n.name}" for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.bases}
    return bool(classes) and classes == set(names)


def not_started(system, listed, present=None, source=source_of):
    """The modules of which every test class has a "notrun" entry of its own."""
    present = set(all_modules() if present is None else present)
    parts = collections.defaultdict(list)
    for e in of(listed, "notrun", system):
        if "." in e.id:
            parts[e.id.split(".")[0]].append(e.id)
    return sorted(m for m, names in parts.items() if m in present and nothing_left(m, names, source(m)))


def modules(system, everything, listed, present=None, source=source_of):
    """The planned modules: those with a "notrun" entry for the whole file, or for each of its classes, are left out."""
    present = all_modules() if present is None else present
    wanted = present if everything or system == "linux" else sorted(set(quality_gate.MODULES))
    if gone := sorted(set(wanted) - set(present)):
        raise ValueError("no such test module: " + ", ".join(gone))
    left_out = {e.id for e in of(listed, "notrun", system)} | set(not_started(system, listed, present, source))
    return [m for m in wanted if m not in left_out]


def shards(mods, times, count):
    """The modules in count lists: longest first, each to the list with the least time (the first of equals)."""
    parts, load = [[] for _ in range(count)], [0] * count
    for m in sorted(mods, key=lambda m: (-times.get(m, DEFAULT_S), m)):
        i = load.index(min(load))
        parts[i].append(m)
        load[i] += times.get(m, DEFAULT_S)
    return parts


def times_of(system):
    return json.loads(TIMES.read_text(encoding="utf-8"))[system]


def test_id(raw):
    """The test (or class, for its setUpClass) in a result's id, without a subtest's values."""
    m = re.match(r"(?:setUpClass|tearDownClass|setUpModule|tearDownModule) \(([\w.]+)\)", raw)
    return m[1] if m else raw.split(" ")[0]


def problems(planned, reports, listed, system):
    """What is wrong with the results: planned modules, the reports of run_tests.py's workers, the list."""
    bad = []
    seen = collections.Counter(r["module"] for r in reports)
    for m in planned:
        if seen[m] != 1:
            bad.append(f"{m}: {'no result (crash, time-out or never started)' if not seen[m] else 'more than one result'}")
    for m in sorted(set(seen) - set(planned)):
        bad.append(f"{m}: a result that was not planned")
    skips, xfails = of(listed, "skip", system), of(listed, "xfail", system)
    for r in reports:
        if not r["ok"]:
            bad.append(f"{r['module']}: failed")
        if not r["ran"]:
            bad.append(f"{r['module']}: no test ran")
        for raw, reason in r["skipped"]:
            if not any(covers(e.id, test_id(raw)) for e in skips):
                bad.append(f"{test_id(raw)}: unexpected skip: {reason}")
        for raw in r["xfailed"]:
            if not any(covers(e.id, test_id(raw)) for e in xfails):
                bad.append(f"{test_id(raw)}: expected failure that is not in {LIST.name}")
        for name in r["stale"]:
            bad.append(f"{name}: in {LIST.name} as not run, but there is no such test")
    return bad


def load(folder):
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(folder).rglob("test_*.json"))]


def cmd_plan(args):
    listed, times = entries(), times_of(args.os)
    parts = shards(modules(args.os, args.all, listed), times, args.shards)
    for i, part in enumerate(parts, 1):
        print(f"shard {i}/{args.shards}: {len(part)} modules, {sum(times.get(m, DEFAULT_S) for m in part)} s of tests, "
              f"longest {part[0] if part else '-'}")
    print_not_run(args.os, args.all, listed, print)
    return 0


def print_not_run(system, everything, listed, say):
    for e in of(listed, "notrun", system):
        say(f"NOT RUN on {system}: {e.id}: {e.reason}")
    for m in not_started(system, listed):
        say(f"NOT RUN on {system}: {m}: not started, all its test classes are listed above")
    if system == "windows" and not everything:
        rest = len(set(all_modules()) - set(quality_gate.MODULES))
        say(f"NOT RUN on windows: {rest} more modules, tested on Linux only (not in quality_gate.MODULES)")


def cmd_run(args):
    listed, times = entries(), times_of(args.os)
    index, count = map(int, args.shard.split("/"))
    if not 1 <= index <= count:
        sys.exit(f"no shard {args.shard}")
    mods = shards(modules(args.os, args.all, listed), times, count)[index - 1]
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        sys.exit(f"{out} is not empty: old results would count")
    if not mods:
        sys.exit("nothing planned for this shard")
    print_not_run(args.os, args.all, listed, print)
    partly = [e.id for e in of(listed, "notrun", args.os) if "." in e.id]
    env = dict(os.environ, BNGE_QUALITY_GATE="1", BNGE_ROADGEO_REAL="0", BNGE_FARGEO_REAL="0", BNE_ROADSURF="off",
               BNGE_TEST_REPORT=str(out), BNGE_TEST_LEAVE_OUT=json.dumps(partly))
    env.pop("BNGE_UPDATE_GOLDEN", None)
    sys.stdout.flush()
    rc = subprocess.run([sys.executable, str(ROOT / "tools" / "run_tests.py"), *mods, "--par", str(PAR), "--timeout", "900",
                         "--logs", str(ROOT / "build" / "quality-tests")], cwd=ROOT, env=env).returncode
    bad = problems(mods, load(out), listed, args.os)
    for line in bad:
        print("FAIL " + line)
    print(f"shard {args.shard} on {args.os}: {len(mods)} modules planned, {len(bad)} problems, run_tests exit {rc}")
    return int(bool(bad or rc))


def job_problems(needs):
    """Every job must have succeeded. One may be skipped only if the plan job's own output said "false" for it."""
    said = needs.get("plan", {}).get("outputs", {})
    return [f"job {name}: {job['result']}" for name, job in sorted(needs.items())
            if job["result"] != "success" and not (job["result"] == "skipped" and said.get(name) == "false")]


def cmd_summary(args):
    listed, lines = entries(), []
    say = lines.append
    needs = json.loads(os.environ["NEEDS"])
    bad = job_problems(needs)
    for name, job in sorted(needs.items()):
        if job["result"] == "skipped":
            say(f"NOT RUN: job {name}: nothing it tests changed" if not bad else f"NOT RUN: job {name}")
    for system in SYSTEMS:
        everything = args.all and system == "windows"
        planned = modules(system, everything, listed)
        reports = [r for p in sorted(Path(args.results).glob(f"results-{system}-*")) for r in load(p)]
        found = problems(planned, reports, listed, system)
        bad += [f"{system}: {line}" for line in found]
        skipped = [(test_id(i), why) for r in reports for i, why in r["skipped"]]
        say(f"{system}: {len(planned)} modules planned, {len(reports)} with a result, {sum(r['ran'] for r in reports)} tests, "
            f"{len(skipped)} skipped, {sum(len(r['xfailed']) for r in reports)} expected failures")
        print_not_run(system, everything, listed, say)
        for i, why in sorted(set(skipped)):
            say(f"SKIPPED on {system}: {i}: {why}")
    say("NOT RUN: the byte guard (tools/codekey_guard.sh), the game, real map data: only on our own machines")
    if os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1":
        say(f"ATTEMPT {os.environ['GITHUB_RUN_ATTEMPT']}: started again by hand, so this is not a first-attempt pass")
    head = "GREEN" if not bad else f"RED: {len(bad)} problems"
    text = "\n".join([head, *("FAIL " + line for line in bad), *lines])
    print(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"## {head}\n\n````text\n{text.replace('````', '')}\n````\n")
    return int(bool(bad))


def cmd_times(args):
    known = json.loads(TIMES.read_text(encoding="utf-8"))
    for system in SYSTEMS:
        for folder in Path(args.results).glob(f"results-{system}-*"):
            # (1 at least: a module is a process, and all those of 0 would land in one shard)
            known[system].update({r["module"]: max(1, round(r["seconds"])) for r in load(folder)})
        known[system] = {m: s for m, s in sorted(known[system].items()) if m in set(all_modules())}
    TIMES.write_text(json.dumps(known, indent=0) + "\n", encoding="utf-8", newline="\n")
    return 0


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def wanted_jobs(changed):
    """{job: run it?} for the changed paths (None: unknown, run everything)."""
    if not changed:
        return dict.fromkeys((*JOBS, "kernels"), True)
    common = any(p.startswith(ALWAYS) for p in changed)
    jobs = {job: common or any(p.startswith(paths) for p in changed) for job, paths in JOBS.items()}
    # (its replay imports server code, and the crate's tests read files of it: left out for documents only)
    jobs["kernels"] = not all(p.startswith("docs/") or ("/" not in p and p.endswith(".md")) for p in changed)
    return jobs


def cmd_changes(_args):
    """GITHUB_OUTPUT lines: which jobs run. A pull request's checkout is its merge into the base (fetch-depth 2), so the
    first parent is the base. For anything else, and when git cannot tell, every job runs."""
    changed = None
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        try:
            if len(git("rev-list", "--parents", "-n", "1", "HEAD").split()) == 3:
                changed = [p for p in git("diff", "--name-only", "--no-renames", "-z", "HEAD^1", "HEAD").split("\0") if p]
        except (OSError, subprocess.CalledProcessError) as e:
            print(f"no list of changes ({e}): every job runs", file=sys.stderr)
    for job, run in wanted_jobs(changed).items():
        print(f"{job}={str(run).lower()}")
    return 0


def cmd_native_key(_args):
    """The native module's cache key: its sources as committed, the build script and the compiler."""
    parts = [git("rev-parse", f"HEAD:{p}").strip() for p in MODULE_INPUTS]
    parts.append(subprocess.run(["rustc", "-Vv"], check=True, capture_output=True, text=True).stdout)
    print("key=" + hashlib.sha256("\n".join(parts).encode()).hexdigest()[:32])
    return 0


def outside_inputs(depinfo, root):
    """The files of this checkout in a cargo .d file that the cache key does not cover."""
    _, _, deps = depinfo.partition(": ")
    root = os.path.normcase(os.path.abspath(root)) + os.sep
    found = set()
    for path in re.split(r"(?<!\\)\s+", deps.strip()):
        path = os.path.normcase(os.path.abspath(path.replace("\\ ", " ")))
        if path.startswith(root):
            rel = path[len(root):].replace(os.sep, "/")
            if not any(rel == p or rel.startswith(p + "/") for p in MODULE_INPUTS):
                found.add(rel)
    return sorted(found)


def cmd_depinfo(_args):
    """After a build: every file cargo read for the module must be in the cache key, or a cached module could be old."""
    release = ROOT / "native" / "earthfast" / "target" / "release"
    path = next(p for p in (release / "libearthfast.d", release / "earthfast.d") if p.is_file())
    if extra := outside_inputs(path.read_text(encoding="utf-8"), ROOT):
        sys.exit("add to MODULE_INPUTS in tools/ci_tests.py, the module is built from them too: " + ", ".join(extra))
    print("every source of the module is in its cache key")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("plan", "run", "summary", "times", "changes", "native-key", "depinfo"):
        p = sub.add_parser(name)
        if name in ("plan", "run"):
            p.add_argument("--os", choices=SYSTEMS, required=True)
        if name in ("plan", "run", "summary"):
            p.add_argument("--all", action="store_true", help="Windows: every test module, not only quality_gate.MODULES")
        if name == "plan":
            p.add_argument("--shards", type=int, default=4)
        if name == "run":
            p.add_argument("--shard", required=True, help="I/N")
            p.add_argument("--out", default="build/ci-results")
        if name in ("summary", "times"):
            p.add_argument("--results", required=True)
    args = ap.parse_args()
    return globals()["cmd_" + args.command.replace("-", "_")](args)


if __name__ == "__main__":
    sys.exit(main())
