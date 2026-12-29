"""One command for a pull request: is the world the server builds from this change worse to drive in than before it?

Both sides are checked out into folders of their own, each builds the place of a map data pack (pack.py: the same files, no
network), and the two captures are held against each other: drive.py's road faults (faults.py), checks.py's errors and the
surfaces (surfaces.py). The side before the change is where its branch left the base, so what others did on the base since is
not taken for the change's. The pictures are taken from the same points in both worlds.

A verdict is PASS, FAULT (a new or a worse error) or UNSURE: whatever keeps one of the two worlds from being built whole, or a
part of the change from reaching it, is told and is never a pass."""
import collections
import contextlib
import copy
import errno
import glob
import hashlib
import importlib.metadata
import itertools
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

import numpy as np

import capture as capturemod
import checks
import drive
import faults
import pack as packmod
import raster
import report as reportmod
import scene as scenemod
import surfaces

PASS, FAULT, UNSURE = 0, 1, 2
SAYS = {PASS: "pass", FAULT: "new fault", UNSURE: "could not judge"}
ROOT = capturemod.ROOT
HERE = os.path.dirname(os.path.abspath(__file__))
FORMAT = 1                  # of report.json
SIDES = ("base", "head")
# the crates the server's checked-in module is made of (native/earthfast/Cargo.toml): the module is not rebuilt in a pull request
KERNEL = ("native/earthfast/", "native/roadsys/", "native/radio/", "native/wxsky_frames/")
# where cargo and rustup also look for settings, from the crate's folder upwards
KERNEL_SETTINGS = tuple(d + n for d in ("", "native/") for n in (".cargo/", "rust-toolchain", "rust-toolchain.toml"))
KERNEL_CACHE = "~/.cache/beamng-earth-worldlab-kernels"
BUILDER = "tools/build_native.py"
# Terrain is split between the elevation crate and the world server.
# Changes to either must invalidate a cached kernel on both sides.
KERNEL += ("native/elevation/",)
KERNEL_INPUTS = (*KERNEL, "native/world-server/")
CLIENT = "server/tests/netclient.py"        # (a capture talks to its side's server with that side's own)
PACKAGES = "server/requirements.txt"
MOD = "mod/beamng_earth/"
LUA = MOD + "lua/ge/extensions/beamngEarth/"
AREA_M2 = 50.0              # a road material that has so much more or less of itself, and a tenth, is told
OFTEN = 10                  # an error of the log that comes so many times as often as before is told
LESS_M = 20                 # so many metres of lane that could be driven before and cannot now are told,
UNBUILT_M = 5               # and so many in a tunnel that is not built any more are a fault
SAME_HOLE_M = 150.0         # a hole in the ground this near one of the base's is that one
STOP_S = 40                 # a capture that is stopped has this long to end its server
GIT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")     # (set where a git hook runs this)
UNDER_M = (2.0, 40.0)       # a deck so far over a road is looked at from under it,
AHEAD_M = 12.0              # from this far before it
INSIDE_M = 8.0              # a tunnel is looked into from this far behind its mouth
HIGH_M = 3.0                # a deck with no road under it is looked at from the ground where it is this high,
ASIDE_M = 20.0              # from so far beside it
SEAT_M = 1.4                # a driver's eye over the road
SAME_M = {"tunnel": (15.0, 6.0)}        # two cameras of a kind so near each other, along and across, show the same thing
SAME = (15.0, 15.0)         # (of the other kinds)
TOP_M = 150.0               # half the side of the picture from above
MOST = {"fault": 8, "surface": 6, "tunnel": 8, "deck": 8}       # pictures of each at a place
SOLID_TOO = ("fault", "surface", "tunnel")      # these are also drawn with nothing but what is solid
SIZE, GAP = (960, 540), 6
LOCK, KERNEL_LOCK = ".worldlab-pr.lock", ".worldlab-kernels.lock"
OTHER = 8                   # a pixel is another one when a colour of it differs by more


class Unsure(Exception):
    """Why nothing can be said."""


# --- processes ---------------------------------------------------------------------------------------------------------
def environ(more=None):
    return {**{k: v for k, v in os.environ.items() if k not in GIT_ENV}, **(more or {})}


def theirs():
    """The environment for the code of a commit: without the values that may be a key or a login. (It runs with the user's rights
    and could find them elsewhere: they are not handed to it.) A proxy's address stays, cargo needs it, unless a login is in it.
    git's settings by GIT_CONFIG_COUNT go all together: one may be a login, and git refuses to run with a part of them."""
    def kept(k, v):
        if re.match(r"GIT_CONFIG_(COUNT$|KEY_|VALUE_|PARAMETERS$)", k, re.I):
            return False
        return "@" not in v if re.search(r"PROXY$", k, re.I) else not capturemod._secret(k, v)
    return {k: v for k, v in environ().items() if kept(k, v)}


def _end(p):
    """End a command and all it started, now."""
    with contextlib.suppress(OSError):
        if os.name == "posix":
            os.killpg(p.pid, signal.SIGKILL)            # (its own session: child())
        else:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    p.kill()
    p.wait()


def child(cmd, everyone=False, env=None):
    """Run a command to its end: (exit status, what it said on stderr). When this program is stopped the command is told to
    stop too (everyone: with what it started) and has STOP_S to clean up after itself; after that, or when this program is stopped
    once more, it is ended with all it started."""
    posix = os.name == "posix"
    own = {"start_new_session": True, "preexec_fn": lambda: signal.signal(signal.SIGINT, signal.default_int_handler)} if posix else {}
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace",
                         env=environ() if env is None else env, **own)
    try:
        err = p.communicate()[1]
    except BaseException:
        try:
            with contextlib.suppress(OSError):
                if posix:                               # (elsewhere Ctrl+C has reached it)
                    (os.killpg if everyone else os.kill)(p.pid, signal.SIGINT)
            p.communicate(timeout=STOP_S)
        except BaseException:
            _end(p)
        raise
    return p.returncode, err


@contextlib.contextmanager
def alone(folder, wait=None, lock=LOCK):
    """Nobody else works in this folder meanwhile (the system lets go of it when this program ends, however it does). While
    somebody does: wait() is called once and it is this one's turn after them, or without a wait it is refused."""
    with open(os.path.join(folder, lock), "a+") as f:
        waiting = False
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if wait is None:
                    raise SystemExit(f"--out {folder}: another `worldlab pr` is working in it") from None
                if e.errno not in (errno.EAGAIN, errno.EACCES):         # (a drive without locks: it would wait for ever)
                    raise
            if not waiting:
                waiting = True
                wait()
            time.sleep(0.2)
        yield


# --- the two sides --------------------------------------------------------------------------------------------------------
def git(*args, root=ROOT, env=None, ok=True):
    r = subprocess.run(["git", "-C", root, "-c", "core.hooksPath=" + os.devnull, *args], capture_output=True, text=True,
                       env=environ(env))
    if r.returncode and ok:
        raise Unsure(f"git {' '.join(args[:2])}: {(r.stderr.strip() or 'failed').splitlines()[-1]}")
    return r.stdout.strip() if not r.returncode else None


def commit_of(ref, root=ROOT):
    return git("rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}", root=root, ok=False)


def working_tree(root=ROOT):
    """(a commit of the checkout as it is, with what is not committed; the files in it that git does not know; those that are not in
    it). Neither its index nor its branch is touched, and the same files give the same commit."""
    head = commit_of("HEAD", root)
    top = git("rev-parse", "--show-toplevel", root=root)
    with tempfile.TemporaryDirectory(prefix="worldlab-index-") as tmp:
        env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
        when = git("show", "-s", "--format=%cI", head, root=top)
        for who in ("AUTHOR", "COMMITTER"):
            env.update({f"GIT_{who}_NAME": "worldlab", f"GIT_{who}_EMAIL": "worldlab@localhost", f"GIT_{who}_DATE": when})
        own = git("rev-parse", "--path-format=absolute", "--git-path", "index", root=top)
        if os.path.isfile(own):                         # (what is staged is in it)
            shutil.copy2(own, env["GIT_INDEX_FILE"])    # (with its time: git reads again what changed in the same second)
        else:
            git("read-tree", head, root=top, env=env)
        git("add", "-u", root=top, env=env)

        def unknown():
            return [p for p in git("ls-files", "-z", "--others", "--exclude-standard", root=top, env=env).split("\0") if p]
        new = unknown()
        if (own := [d for d in ("server", "native", "mod") if os.path.isdir(os.path.join(top, d))]):
            git("add", "-A", "--", *own, root=top, env=env)
        out = set(unknown())
        out |= {p for p in new if p.endswith("/")}      # (a repository of its own in there: git adds a link to it, not its files)
        taken, left = [p for p in new if p not in out], [p for p in new if p in out and reach(p) in ("world", "kernel")]
        tree = git("write-tree", root=top, env=env)
        if tree == git("rev-parse", head + "^{tree}", root=top):
            return head, taken, left
        return git("commit-tree", tree, "-p", head, "-m", "worldlab: the working tree", root=top, env=env), taken, left


def _some(names, most=3):
    return ", ".join(names[:most]) + " ..." * (len(names) > most)


def _n(n, what):
    return f"{n} {what}{'s' * (n != 1)}"


def sides(base, head, root=ROOT):
    """{"base": {"asked", "commit", ...}, "head": {...}, "notes"}. The base is where head's branch left it: of the local branch
    and the remotes' ones of that name, the one that head has the most of."""
    notes = []
    h, taken, new = working_tree(root) if head == "." else (commit_of(head, root), [], [])
    if h is None:
        raise Unsure(f"--head {head}: no such commit here (git fetch it first)")
    if taken:
        notes.append(f"{_n(len(taken), 'new file')} not in git and in this: {_some(taken, 20)}")
    if new:
        notes.append(f"{_n(len(new), 'new file')} not in git and not in this either: {_some(new)} (git add them)")
    remote = [r for r in (git("for-each-ref", "--format=%(refname:short)", f"refs/remotes/*/{base}", root=root) or "").splitlines()]
    left = []
    for n in [base] + remote:
        c = commit_of(n, root)
        m = git("merge-base", c, h, root=root, ok=False) if c else None
        if m:
            left.append((int(git("rev-list", "--count", f"{m}..{h}", root=root)), n, m))
    if not left:
        raise Unsure(f"--base {base}: " + ("it and the head have no commit in common here (a shallow clone?)" if any(commit_of(n, root) for n in [base] + remote)
                                           else "no such commit here (git fetch it first)"))
    count, name, b = min(left, key=lambda e: e[0])
    for n, other, _ in left:                            # (a fork's own dev may have part of the change already)
        if other in remote and n > count:
            notes.append(f"held against {name}; since {other} the head has {_n(n - count, 'more commit')}, not looked at (--base {other} takes them in)")
    if head != "." and h == commit_of("HEAD", root) and git("status", "--porcelain", "--", ":/server", ":/native", ":/mod", root=root):
        notes.append("the checkout has changes that are not committed: they are not in this (--head . takes them)")
    return {"base": {"asked": base, "ref": name, "commit": b}, "head": {"asked": head, "commit": h}, "notes": notes}


def _read_of_mod():
    """The mod's files a capture or the server reads (capture.py Settings, session.py mod_hello, server/navgraph.py)."""
    lua = {"settings.lua", "trees.lua", "rebase.lua", "core.lua"} | {name for _, name, _ in capturemod.session_tool().CAPS}
    return {LUA + n for n in lua} | {MOD + "ui/ui-vue/mods/beamngEarth/maplayers.js"}


def reach(path):
    """How a changed file gets into a capture: "world", "kernel" (the server's compiled module), "packages" (the Python
    ones: both sides run with those installed here), "game" (only the game runs it) or None. What is not known here counts as the world's."""
    if path.startswith(KERNEL_INPUTS):
        return None if path.startswith("native/earthfast/tests/") or path.endswith(".md") else "kernel"
    if path.startswith(KERNEL_SETTINGS):
        return "kernel"
    if path in (PACKAGES, CLIENT):
        return "packages" if path == PACKAGES else "world"
    if path.startswith("mod/"):
        if path in _read_of_mod():
            return "world"
        if path.startswith("mod/tests/"):
            return None
        return "game" if path.endswith((".lua", ".js", ".vue", ".css", ".html")) else "world"
    if path.startswith(("server/tests/", "docs/", "tools/", ".github/", ".claude/", ".agents/", "native/")) or path.endswith(".md") and "/" not in path:
        return None
    return "world"


def changed(a, b, root=ROOT):
    """{reach: [the files that differ between two commits]}."""
    out = collections.defaultdict(list)
    for p in filter(None, git("diff", "--name-only", "--no-renames", "-z", a, b, root=root).split("\0")):
        out[reach(p) or "none"].append(p)
    return dict(out)


def code_of(commit, root=ROOT):
    """What a commit's captures hang on: the files of it that get into one."""
    rows = [e for e in git("ls-tree", "-r", "-z", commit, root=root).split("\0") if e and reach(e.partition("\t")[2]) in ("world", "kernel")]
    return hashlib.sha256("\0".join(rows).encode()).hexdigest()


@contextlib.contextmanager
def checkouts(commits, folder, root=ROOT):
    """{side: its checkout}, gone again at the end (and those of a run that was killed at the start)."""
    trees = {n: os.path.join(folder, "checkouts", n) for n in commits}

    def clear():
        for t in trees.values():
            if os.path.isdir(t):
                git("worktree", "remove", "--force", "--force", t, root=root, ok=False)         # (twice: one that git was stopped in is locked)
                shutil.rmtree(t, ignore_errors=True)
        with contextlib.suppress(OSError):
            os.rmdir(os.path.join(folder, "checkouts"))
    clear()
    try:
        for n, c in commits.items():
            status, err = child(["git", "-C", root, "-c", "core.hooksPath=" + os.devnull, "worktree", "add", "--quiet", "--force", "--force",
                                 "--detach", trees[n], c], everyone=True)
            if status:
                raise Unsure(f"git worktree add: {(err.strip() or 'failed').splitlines()[-1]}")
        yield trees
    finally:
        clear()


def _build(tree, commit, kept, say):
    """The kernel of a checkout, compiled and put at `kept`."""
    say(f"building the kernel of {commit[:9]} (minutes the first time)")
    crate = os.path.join(tree, "native", "earthfast")
    shared = os.path.join(os.path.dirname(os.path.dirname(kept)), "target")          # (what the two sides have in common is compiled once)
    os.makedirs(shared, exist_ok=True)
    with contextlib.suppress(OSError, NotImplementedError):         # (Windows without the right to make links: built apart)
        os.symlink(shared, os.path.join(crate, "target"), target_is_directory=True)
    # cargo goes by the files' times, and takes a crate kept in the repository for the same one in both checkouts: this side's are
    # older than what the other side's build of them left in the shared folder
    for p in Path(crate, "vendor").rglob("*"):
        if p.is_file() and not p.is_symlink():
            os.utime(p)
    # the builder takes the module from target/fast. Where cargo is set to build into another folder, an older one would lie there
    for p in Path(shared, "fast").glob("*earthfast.*"):
        p.unlink()
    env = {k: v for k, v in theirs().items() if k.upper() != "CARGO_BUILD_TARGET"}
    status, err = child([sys.executable, os.path.join(tree, "tools", "build_native.py"), "--fast"], everyone=True,
                        env={**env, "CARGO_TARGET_DIR": os.path.join(crate, "target")})
    if status:
        raise Unsure(f"the kernel of {commit[:9]} does not build: " + " / ".join(err.strip().splitlines()[-4:]))
    os.makedirs(os.path.dirname(kept), exist_ok=True)
    shutil.copyfile(os.path.join(tree, "server", os.path.basename(kept)), kept + ".new")
    os.replace(kept + ".new", kept)


def build_kernel(tree, commit, say):
    """The server's module of a checkout from its own Rust source (tools/build_native.py --fast), or as an earlier run built it.
    -> which one it is"""
    cache = os.path.expanduser(KERNEL_CACHE)
    ids = [git("rev-parse", "--quiet", "--verify", f"{commit}:{k.rstrip('/')}", root=tree, ok=False) or "" for k in (*KERNEL_INPUTS, *KERNEL_SETTINGS, BUILDER)]
    ids.append(subprocess.run(["rustc", "--version"], capture_output=True, text=True, env=theirs(),
                              cwd=os.path.join(tree, "native", "earthfast")).stdout if shutil.which("rustc") else "")
    name = "earthfast.pyd" if sys.platform == "win32" else "earthfast.abi3.so"
    key = hashlib.sha256("\n".join(ids).encode()).hexdigest()[:24]
    kept = os.path.join(cache, key, name)
    if not os.path.isfile(kept):
        if not shutil.which("cargo"):
            raise Unsure("--build needs Rust (cargo): https://rustup.rs")
        os.makedirs(cache, exist_ok=True)
        with alone(cache, lambda: say("waiting for another `worldlab pr` that is building a kernel"), KERNEL_LOCK):          # (they share its folder)
            if not os.path.isfile(kept):
                _build(tree, commit, kept, say)
    shutil.copyfile(kept, os.path.join(tree, "server", name + ".new"))
    os.replace(os.path.join(tree, "server", name + ".new"), os.path.join(tree, "server", name))
    return key


# --- the captures ---------------------------------------------------------------------------------------------------------
def _tool():
    """What makes a capture what it is, on the tool's side."""
    h = hashlib.sha256()
    for p in ("capture.py", "pack.py", os.path.join("..", "portcheck", "session.py")):
        with open(os.path.join(HERE, p), "rb") as f:
            h.update(f.read())
    return h.hexdigest()


def _installed():
    """A hash of the Python and the packages the server runs with."""
    return hashlib.sha256("\n".join([sys.version, *sorted({f"{d.name} {d.version}" for d in importlib.metadata.distributions()})]).encode()).hexdigest()


def _switches():
    """A hash of the environment's own settings for the server (a value can be a key: none is written down)."""
    return hashlib.sha256(json.dumps(sorted((k, v) for k, v in theirs().items() if k.startswith(("BNE_", "BNGE", "ROADSYS_", "ROADSHAPE_")))).encode()).hexdigest()


def capture(pack, sha, tree, side, out, timeout, say):
    """One side's capture of a pack's place, by a process of its own (each has its own server's Python modules). An earlier one
    of the same code, packages, map data pack and tool is taken again if it is whole. -> seconds, 0 for one that was there"""
    made = {"code": side["code"], "kernel": side["kernel"], "pack": sha, "tool": _tool(), "switches": _switches(), "installed": _installed()}
    note = out + ".json"
    with contextlib.suppress(Exception, SystemExit):    # (whatever is wrong with it: it is made anew)
        with open(note, encoding="utf-8") as f:
            if json.load(f) == made and not unwhole(scenemod.Capture(out)):
                return 0.0
    with contextlib.suppress(OSError):
        os.remove(note)
    shutil.rmtree(out, ignore_errors=True)              # (whatever is there after this is what the capture made)
    if os.path.exists(out):
        raise Unsure(f"{out} cannot be removed")
    say(f"building the world of {side['commit'][:9]} into {out}")
    status, err = child([sys.executable, HERE, "capture", "--pack", pack, "--out", out, "--server-dir", os.path.join(tree, "server"),
                         "--timeout", str(timeout), "--json"], env=theirs())
    try:
        meta = scenemod.Capture(out).meta
    except (SystemExit, Exception):
        meta = {}
    if status not in (0, 1) or "pack" not in meta:      # (which is written last)
        raise Unsure(f"no capture: {(err.strip() or 'it ended early').splitlines()[-1]}")
    if not meta["server"]["commit"]:
        raise Unsure(f"git does not say in {tree} which commit it is")
    if meta["server"]["commit"] != side["commit"] or meta["pack"]["sha256"] != sha:
        raise Unsure(f"the capture is of {meta['server']['commit'][:9]}, or of another pack")
    with open(note, "w", encoding="utf-8") as f:
        json.dump(made, f, indent=1)
    return float(meta.get("seconds") or 0.0)


def unwhole(cap):
    """What keeps a capture from being the whole world of its server, in words."""
    m = cap.meta
    out = [f"the session failed: {m['error']}"] if m.get("error") else [] if m.get("settled") else ["the world did not settle (--timeout)"]
    return out + [f"{f['title']}" + (f" ({f['count']})" if f.get("count") else "") for f in checks.run(cap, only=["pack"]) if f["severity"] == "error"
                  and "did not settle" not in f["title"]]


# --- the verdict ----------------------------------------------------------------------------------------------------------
def _about(f, e):
    """What an example of an error is about: the same in both captures if it is the same error."""
    if f["check"] == "missing-files":
        return checks.plain(f"{e.get('type')} {e.get('path')}")
    if f["check"] == "session":
        return checks.plain(f"{e.get('message')} {e.get('error')}", paths=True)
    return e.get("about") or e.get("id") or e.get("key") or checks.plain(str(e))


def new_errors(before, after):
    """checks.py's errors of the head (all examples: whole=True) that the base has not. A line of the log that comes more often
    is the same one."""
    out = []
    for f in after:
        if f["severity"] != "error" or f["check"] == "pack":
            continue
        had = [g for g in before if g["severity"] == "error" and (g["check"], checks.plain(g["title"])) == (f["check"], checks.plain(f["title"]))]
        old, ex = [e for g in had for e in g.get("examples", ())], f.get("examples", [])
        if not had:
            fresh = ex
        elif f["check"] == "ground":                    # (its examples are places, its count the points without ground)
            fresh = [e for e in ex if not any(_apart(e, o) < SAME_HOLE_M for o in old)]
            if not fresh and f["count"] > 1.1 * had[0]["count"] + 2:
                fresh = ex
        else:
            seen, fresh = collections.Counter(_about(f, e) for e in old), []
            for e in ex:
                k = _about(f, e)
                if not seen[k]:
                    fresh.append(e)
                elif f["check"] == "missing-files":
                    seen[k] -= 1
        if fresh or not had:
            out.append({**f, "examples": [{k: v for k, v in e.items() if k != "about"} for e in fresh[:8]], "count": f.get("count", 1) if not had or f["check"] == "ground" else len(fresh)})
    return out


def _apart(p, q):
    """Metres between two examples with a lat and a lon."""
    return math.hypot(p["lat"] - q["lat"], (p["lon"] - q["lon"]) * math.cos(math.radians(p["lat"]))) * 111_195.0


def judge(driven, errors):
    """(verdict, [why]) of faults.compare's answer and new_errors'."""
    bad, unsure = [], []
    for s in ("new", "worse"):
        if (n := driven["counts"][s]["error"]):
            kinds = collections.Counter(p["check"] for p in driven["faults"][s] if p["severity"] == "error")
            bad.append(f"{_n(n, f'{s} road error')}: " + ", ".join(f"{k} {v}" for k, v in kinds.items()))
    bad += [f"new error of `check`: {e['check']}: {e['title']}" for e in errors]
    for v, g in driven["gone"].items():
        if g["floor_m"] > LESS_M:
            bad.append("{} m of lanes the {} drove in the base have no floor any more, for one near {}, {}".format(g["floor_m"], v, *g["at"]))
        if g["tunnel_m"] >= UNBUILT_M:
            bad.append(f"{g['tunnel_m']} m of tunnel lanes the {v} drove in the base are not built any more")
        if (n := g["road_m"] - g["floor_m"] - g["tunnel_m"]) > LESS_M:
            unsure.append(f"{n} m of lanes the {v} drove in the base have no road it could drive near by in the head, "
                          "for one at {}, {}: taken out, or lost?".format(*g["at"]))
        if g["undrawn_m"] > LESS_M:
            unsure.append("{} m of lanes the {} drives in both worlds had a drawn road or its markings under the wheels in the base and have none to be "
                          "seen in the head, for one at {}, {}: gone, moved or under the ground".format(g["undrawn_m"], v, *g["undrawn_at"]))
        if g["unpaved_m"] > LESS_M:
            unsure.append("{} m of lanes the {} drives in both worlds are on paved ground in the base and on other ground in the head, for one at {}, {}"
                          .format(g["unpaved_m"], v, *g["unpaved_at"]))
    for n, side in zip("ab", SIDES):
        if not drive.judged(driven["vehicles"][n]):
            unsure.append(f"{side}: no road could be driven")
    if (n := driven["counts"]["only_b"]["error"]):
        unsure.append(f"{_n(n, 'road error')} where the base could not be driven: new or old, nobody knows")
    return FAULT if bad else UNSURE if unsure else PASS, bad + unsure


def less(sa, sb):
    """[what the head has less or more of], in words: no part of the verdict, but not to be passed over either."""
    out = []
    kinds = [{str(r["m"].get("type")) for r in sc.cap.records if r["d"] == "in"} - {"hello", "status", "load_progress", "anchor_progress"} for sc in (sa, sb)]
    if (none := sorted(kinds[0] - kinds[1])):
        out.append("the head's server sent nothing of these kinds any more: " + ", ".join(none))
    blocks = [sc.block for sc in (sa, sb)]
    if all(b is not None and b.ground is not None for b in blocks):
        was, now = (float(np.isin(b.ground, [i for i, m in enumerate(b.materials) if m in faults.PAVED]).sum()) * b.s ** 2 for b in blocks)
        if abs(was - now) > max(AREA_M2, 0.01 * was):
            out.append(f"m2 of paved ground: {was:.0f} -> {now:.0f}")
    area = [collections.Counter(), collections.Counter()]
    for sc, m2 in zip((sa, sb), area):
        for o in sc.objs:
            s = sc.cap.shape(o.blob)
            if o.what != "road" or isinstance(s, str) or not len(s.tris):
                continue
            p = s.pos[s.tris].astype(np.float64)
            size = np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1) / 2
            for i, n in enumerate(np.bincount(s.tri_mat + 1, size, len(s.materials) + 1)):          # (-1: no material)
                m2[str(s.materials[i - 1]) if i else "no material"] += float(n)
    told = [f"{m} {area[0][m]:.0f} -> {area[1][m]:.0f}" for m in sorted(set(area[0]) | set(area[1]))
            if abs(area[0][m] - area[1][m]) > max(AREA_M2, 0.1 * area[0][m])]
    if told:
        out.append("m2 of the drawn roads by material: " + ", ".join(told))
    return out


def oftener(before, after):
    """[the errors of the log both have, that the head has far more often], in words (new_errors() takes them for the same)."""
    was, now = ({e["about"]: e for f in fs if (f["check"], f["severity"]) == ("log", "error") for e in f["examples"]} for fs in (before, after))
    return [f"an error of the server's log came {was[k]['times']} -> {e['times']} times: {e['text']}" for k, e in now.items()
            if k in was and e["times"] >= OFTEN * was[k]["times"]]


def worst(verdicts):
    return FAULT if FAULT in verdicts else UNSURE if UNSURE in verdicts or not verdicts else PASS


# --- the pictures ---------------------------------------------------------------------------------------------------------
def _ahead(ln, i, way, m):
    """The sample m metres on from i."""
    return int(np.clip(i + way * round(m / drive.DS), 0, len(ln["x"]) - 1))


def _look(ln, mid, i, j, up=0.0):
    """A driver's eye at sample i, looking at one at j."""
    eye = np.array([ln["x"][i], ln["y"][i], mid[i] + SEAT_M])
    to = np.array([ln["x"][j], ln["y"][j], mid[j] + SEAT_M + up])
    return eye, to


def _heights(ln):
    """The lane's road height, over a gap too (None: it has none)."""
    k = np.nonzero(np.isfinite(ln["mid"]))[0]
    return np.interp(np.arange(len(ln["x"])), k, ln["mid"][k]) if len(k) else None


def _alike(v, w):
    """Do two views show the same thing?"""
    (kind, _, eye, to), (kind2, _, eye2, to2) = v, w
    d = (to - eye) / np.linalg.norm(to - eye)
    along = float((eye2 - eye) @ d)
    across = float(np.linalg.norm(eye2 - eye - along * d))
    far, wide = SAME_M.get(kind, SAME)
    return kind == kind2 and abs(along) < far and across < wide and float(d @ (to2 - eye2)) > 0


class Wheels(drive.Run):
    """A car down every lane for the road's height alone."""

    def _motion(self):
        pass

    _body = _drawn_only = _motion


def views(sc):
    """[(kind, name, eye, target)] of a world, the nearest to the car first: from the car's place along the road both ways, behind
    each tunnel mouth, under each deck."""
    try:
        sc, graph = drive.world(sc.cap)
    except SystemExit:
        return []
    lanes = Wheels(sc, graph, drive.CAR).lanes
    lanes = [(ln, mid) for ln in lanes if (mid := _heights(ln)) is not None]
    p = sc.pose or {}
    car = np.array([float(p.get("x") or 0.0), float(p.get("y") or 0.0)])
    out = []

    def add(kind, name, eye, to):
        if np.linalg.norm(to - eye) > 0.5 and not any(_alike((kind, name, eye, to), v) for v in out):
            out.append((kind, name, eye, to))
    # the road next to the car
    best = None
    for ln, mid in lanes:
        d = np.where(ln["ok"] & np.isfinite(ln["mid"]) & ~ln["bore"], np.hypot(ln["x"] - car[0], ln["y"] - car[1]), np.inf)
        if np.isfinite(d.min()) and (best is None or d.min() < best[0]):
            best = float(d.min()), ln, mid, int(d.argmin())
    if best:
        _, ln, mid, i = best
        for name, way in (("driver", 1), ("driver_back", -1)):
            eye = np.array([ln["x"][i], ln["y"][i], mid[i] + SEAT_M])
            add(name, name, eye, eye + way * 100.0 * np.array([ln["tx"][i], ln["ty"][i], 0.0]))
    decks = [o for o in drive.solids(sc) if o.id.rpartition(":")[2].startswith("deck")]
    on_deck, under = [], []
    for ln, mid in lanes:
        for a, b in drive._runs(ln["bore"]):
            for i, way in ((a, 1), (b - 1, -1)):
                j = np.arange(i, int(np.clip(_ahead(ln, i, way, drive.PORTAL_M), a, b - 1)) + way, way)
                own = np.isfinite(ln["floor_z"][j])     # (from where its own floor and roof begin, if they do)
                j = j[ln["known"][j] & (own if own.any() else ln["floor"][j] & ~ln["hill"][j])]
                if len(j):                              # (else it is not built there, or not loaded)
                    k = int(np.clip(_ahead(ln, j[0], way, INSIDE_M), a, b - 1))
                    add("tunnel", "tunnel_mouth", *_look(ln, mid, k, _ahead(ln, k, way, 25.0)))
        if not decks:
            continue
        s = np.arange(0, len(ln["x"]), 4)               # (every metre)
        pt, z, _, up = drive.Solid(sc, ln["x"][s], ln["y"][s], decks).over(ln["x"][s], ln["y"][s])
        own = drive.terrain_height(sc.block, ln["x"][s], ln["y"][s])
        rel = z - mid[s[pt]]
        ground = np.abs(z - own[pt]) < 1e-6
        there = ln["ok"][s] & np.isfinite(ln["mid"][s]) & ~ln["bore"][s]
        over, on = np.zeros(len(s), bool), np.zeros(len(s), bool)
        over[pt[~ground & (rel > UNDER_M[0]) & (rel < UNDER_M[1])]] = True
        on[pt[~ground & up & (np.abs(rel) < drive.REACH_M)]] = True
        for a, b in drive._runs(over & there):
            i = int(s[a])
            k = _ahead(ln, i, -1, AHEAD_M)
            under.append((ln["x"][i:s[b - 1] + 1], ln["y"][i:s[b - 1] + 1]))
            add("deck", "under_deck", *_look(ln, mid, k, _ahead(ln, i, 1, 5.0), up=0.6))
        on_deck += [(ln, mid, s[a], s[b - 1], own[a:b]) for a, b in drive._runs(on & there & (mid[s] - np.nan_to_num(own, nan=-np.inf) > HIGH_M)) if b - a > 10]
    for ln, mid, a, b, own in on_deck:                  # a deck over no road: from the ground beside it
        i = (a + b) // 2
        x, y = float(ln["x"][i]), float(ln["y"][i])
        if any(np.hypot(u - x, v - y).min() < max(40.0, (b - a) * drive.DS / 2) for u, v in under):
            continue
        for way in (1, -1):
            ex, ey = x - way * ASIDE_M * float(ln["ty"][i]), y + way * ASIDE_M * float(ln["tx"][i])
            g = float(sc.ground(ex, ey)[0])
            if math.isfinite(g) and g + 2.0 < mid[i]:
                add("deck", "beside_deck", np.array([ex, ey, g + 2.0]), np.array([x, y, mid[i] - 1.0]))
                break
    return sorted(out, key=lambda v: (not v[0].startswith("driver"), np.hypot(*(v[2][:2] - car))))


def _spec(sc, eye, to):
    """The --camera of a view in one capture."""
    g = float(sc.ground(eye[0], eye[1])[0])
    lat, lon = sc.latlon_of(eye[0], eye[1])
    d = to - eye
    return (f"eye:{lat:.6f},{lon:.6f},{eye[2] - (g if math.isfinite(g) else float(sc.ground_z or 0.0)):.2f},"
            f"{math.degrees(math.atan2(d[0], d[1])) % 360:.1f},{math.degrees(math.atan2(d[2], math.hypot(d[0], d[1]))):.1f}")


def _solid_only(sc):
    """The scene without what is only drawn: a road surface hides that the floor under it is gone."""
    out = copy.copy(sc)
    out.objs = drive.solids(sc)
    return out


def _draw(sc, eye, target, half, show=()):
    return raster.picture(raster.draw_scene(sc, raster.View(eye, target, size=SIZE, ortho=half), show=show), sc)[0]


def pictures(sa, sb, driven, surf, folder, same=False):
    """Before and after, side by side, from the same points: -> ([{"path", "what", "changed", "camera_base", "camera_head"}], {kind:
    how many were left out}). Points are kept in the base's world."""
    def mover(src, dst):
        r, t = scenemod.placement(src.origin, dst.origin)
        return lambda p: p @ r.T + t
    to_a, to_b = mover(sb, sa), mover(sa, sb)
    eye, target, half = scenemod.camera_at(sa, f"top:{TOP_M:g}")
    todo, left = [("top", "top", eye, target, half)], collections.Counter()

    def of_spec(kind, name, spec):
        e, t, h = scenemod.camera_at(sb, spec)
        todo.append((kind, name, to_a(e), to_a(t), h))
    car = eye
    here = views(sa)                                    # (what only the head has is looked at too)
    fixed = here + [(k, n, e, t) for k, n, e, t in ((k, n, to_a(e), to_a(t)) for k, n, e, t in ([] if same else views(sb)))
                    if not any(_alike((k, n, e, t), v) for v in here)]
    fixed.sort(key=lambda v: float(np.hypot(*(v[2] - car)[:2])))
    todo += [(*v, None) for v in sorted(fixed, key=lambda v: v[1]) if v[0].startswith("driver")]
    lat, lon = sa.latlon_of(car[0], car[1])
    bad = sorted((p for s in ("new", "worse", "only_b") for p in driven["faults"][s]),
                 key=lambda p: (checks.ORDER[p["severity"]], _apart(p, {"lat": lat, "lon": lon})))
    bad = [(p["check"], p["camera"]) for p in bad]
    # (the largest of each kind in turn: surfaces.compare has them by kind, then by size)
    lost = [[(p["change"], p["camera"]) for p in surf["places"] if p.get("road_m2") and p["change"] == c] for c in ("floor_lost", "headroom_lost", "road_lost")]
    lost = [e for some in itertools.zip_longest(*lost) for e in some if e]
    for kind, some in (("fault", bad), ("surface", lost)):
        left[kind] += max(len(some) - MOST[kind], 0)
        for name, spec in some[:MOST[kind]]:
            of_spec(kind, name, spec)
    for kind in ("tunnel", "deck"):
        some = [v for v in fixed if v[0] == kind]
        left[kind] += max(len(some) - MOST[kind], 0)
        todo += [(*v, None) for v in some[:MOST[kind]]]
    os.makedirs(folder, exist_ok=True)
    out, bare = [], [_solid_only(sc) for sc in (sa, sb)]
    for n, (kind, name, eye, target, half) in enumerate(todo):
        rows = []
        for a, b, show in [(sa, sb, ())] + [(*bare, raster.NOT_IN_SIGHT)] * (kind in SOLID_TOO):
            before = _draw(a, eye, target, half, show)
            rows.append(np.concatenate([before, np.full((SIZE[1], GAP, 3), 255, np.uint8), before if same else _draw(b, to_b(eye), to_b(target), half, show)], 1))
        img = np.concatenate(rows)
        w = SIZE[0]
        other = float((np.abs(img[:, :w].astype(int) - img[:, w + GAP:]).max(2) > OTHER).mean())
        path = os.path.join(folder, f"{n:02d}_{name}.png")
        raster.save(path, img, title=f"{name}: base | head, {other:.1%} differs" + "; below: only what is solid" * (len(rows) > 1))
        cams = {f"camera_{n}": "top:{:g}@{:.6f},{:.6f}".format(half, *sc.latlon_of(*e[:2])) if half else _spec(sc, e, t)
                for n, sc, e, t in ((SIDES[0], sa, eye, target), (SIDES[1], sb, to_b(eye), to_b(target)))}
        out.append({"path": path, "what": name, "changed": round(other, 4), **cams})
    return out, {k: v for k, v in left.items() if v}


# --- the command ----------------------------------------------------------------------------------------------------------
def _name(pack):
    return re.sub(r"[^\w.-]+", "_", os.path.splitext(os.path.basename(pack))[0]).strip("._") or "place"


def place(pack, folder, trees, two, a, say):
    """One pack: both captures, held against each other. -> its part of the report."""
    out = {"pack": os.path.abspath(pack), "verdict": SAYS[UNSURE], "why": [], "captures": {}, "seconds": {}}
    try:
        out["sha256"] = sha = packmod.sha256(pack)
        caps = []
        for n in SIDES:
            path = out["captures"][n] = os.path.join(folder, n)
            try:
                out["seconds"][n] = capture(pack, sha, trees[n], two[n], path, a.timeout, say)
                caps.append(scenemod.Capture(path))
            except Unsure as e:
                raise Unsure(f"{n}: {e}") from None
        out.update(lat=caps[0].meta["lat"], lon=caps[0].meta["lon"])
        out["why"] = [f"{n}: {w}" for n, c in zip(SIDES, caps) for w in unwhole(c)]
        if out["why"]:
            return UNSURE, out
        say("comparing")
        found = [checks.run(c, whole=True) for c in caps]
        errors = new_errors(*found)
        driven = faults.compare(*caps)
        sa, sb = scenemod.Scene(caps[0]), scenemod.Scene(caps[1])
        surf = surfaces.compare(sa, sb)
        code, out["why"] = judge(driven, errors)
        raw = [n for n, sc in zip(SIDES, (sa, sb)) if not sc.block.graded]
        if raw:                                         # (its steps are the raw ground's, not the change's)
            code, out["why"] = UNSURE, [f"{n}: the terrain block is the first one, not yet shaped for the roads" for n in raw] + out["why"]
        out.update(verdict=SAYS[code], same_world=(same := not reportmod.differences(*caps)), checks=errors, drive=driven, surfaces=surf,
                   notes=([] if same else less(sa, sb)) + oftener(*found))
        if not a.no_pictures:
            say("drawing")
            pics = os.path.join(folder, "pictures")
            shutil.rmtree(pics, ignore_errors=True)
            try:
                out["pictures"], out["pictures_left_out"] = pictures(sa, sb, driven, surf, pics, same)
            except (Exception, SystemExit) as e:        # (they are no part of the verdict)
                say(traceback.format_exc())
                out["notes"].append(f"the pictures could not be drawn: {type(e).__name__}: {e}")
        return code, out
    except (Unsure, SystemExit) as e:
        out["why"].append(str(e))
    except Exception as e:                              # (a fault of the tool's says nothing of the change)
        say(traceback.format_exc())
        out["why"].append(f"the tool failed: {type(e).__name__}: {e}")
    out["verdict"] = SAYS[UNSURE]
    return UNSURE, out


def run(a, say=lambda s: None, root=ROOT):
    """The whole of it. -> (verdict, the report, which is also in OUT/report.json)."""
    a.out = os.path.abspath(os.path.expanduser(a.out))
    mine = os.path.join(a.out, "report.json")
    r = {"format": FORMAT, "verdict": SAYS[UNSURE], "exit": UNSURE, "why": [], "notes": [], "places": []}
    if os.path.isdir(a.out) and set(os.listdir(a.out)) - {LOCK} and not _ours(mine):
        raise SystemExit(f"--out {a.out}: not empty, and not an earlier `worldlab pr`")
    os.makedirs(a.out, exist_ok=True)
    with alone(a.out):
        return _run(a, say, root, mine, r)


def _run(a, say, root, mine, r):
    _write(mine, r)
    for d in glob.glob(os.path.join(glob.escape(a.out), "places", "*", "wl-*")):       # (an unpacked pack of a run that was killed)
        shutil.rmtree(d, ignore_errors=True)
    code = UNSURE
    try:
        names = [_name(p) for p in a.pack]
        for p in a.pack:
            if not os.path.isfile(p):
                raise Unsure(f"--pack {p}: no such file")
        if len(set(names)) < len(names):
            raise Unsure("--pack: two packs of one name")
        two = sides(a.base, a.head, root)
        r.update(base=two["base"], head=two["head"])
        r["notes"] += two["notes"]
        files = changed(two["base"]["commit"], two["head"]["commit"], root)
        r["changed"] = {k: len(v) for k, v in files.items()}
        if (lua := files.get("game")):
            r["notes"].append(f"{_n(len(lua), 'changed file')} only the game runs: not judged here ({_some(lua)})")
        kernel, packages = files.get("kernel"), files.get("packages")
        if packages:
            r["why"].append(f"{PACKAGES} changed: both sides run with the packages installed here, so what others do to the world is not seen")
        if packages and not files.get("world") and not kernel:
            raise Unsure("nothing else in this change gets into the world the server builds")
        if not files.get("world") and not kernel:
            raise Unsure("nothing in this change gets into the world the server builds: there is nothing to judge here")
        if kernel and not a.build:
            raise Unsure(f"{_n(len(kernel), 'changed file')} of the server's kernel ({_some(kernel)}): the checked-in module does not have "
                         "them (--build makes both sides' own, and needs Rust)")
        with checkouts({n: two[n]["commit"] for n in SIDES}, a.out, root) as trees:
            for n in SIDES:
                two[n]["code"] = code_of(two[n]["commit"], root)
                two[n]["kernel"] = "built " + build_kernel(trees[n], two[n]["commit"], say) if a.build else "checked in"
            verdicts = []
            for p, name in zip(a.pack, names):
                v, one = place(p, os.path.join(a.out, "places", name), trees, two, a, lambda s, name=name: say(f"{name}: {s}"))
                verdicts.append(v)
                r["places"].append(one)
                _write(mine, r)
        code = worst(verdicts + [UNSURE] * bool(packages))
    except Unsure as e:
        r["why"].append(str(e))
    r.update(verdict=SAYS[code], exit=code)
    _write(mine, r)
    return code, r


def _ours(path):
    try:
        with open(path, encoding="utf-8") as f:
            return "places" in json.load(f)
    except (OSError, ValueError, TypeError):
        return False


def _write(path, r):
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump(r, f, indent=1)
    os.replace(path + ".new", path)


def text(r, out):
    L = []
    if "head" in r:
        L.append(f"base {r['base']['commit'][:9]} (where the change left {r['base']['ref']}), head {r['head']['commit'][:9]} ({r['head']['asked']})")
    L += [f"note: {n}" for n in r["notes"]]
    for p in r["places"]:
        L += ["", f"{os.path.basename(p['pack'])}: {p['verdict'].upper()}"] + [f"  {w}" for w in p["why"]]
        if "drive" not in p:
            continue
        if p["same_world"]:
            L.append("  the two worlds are the same: the change does nothing here, so this place says nothing about what it does elsewhere")
        for v in p["drive"]["vehicles"]["a"]:
            x, y = (p["drive"]["vehicles"][n][v] for n in "ab")
            L.append(f"  {v}, base -> head: {x['driven_km']} -> {y['driven_km']} km of lanes driven, {x['not_there_km']} -> {y['not_there_km']} km not judged")
        L += [f"  note: {n}" for n in p["notes"] + p["drive"]["notes"]]
        L.append("  (below, a is the base and b the head)")
        c = p["drive"]["counts"]
        L.append("  road faults (errors + warnings): " + ", ".join(f"{c[s]['error']}+{c[s]['warning']} {s.replace('_', ' ')}" for s in faults.STATES))
        for s in ("new", "worse", "only_b"):
            for f in p["drive"]["faults"][s][:faults.MOST]:
                if f["severity"] == "error":
                    L.append(f"    {s.replace('_', ' ')}: " + "  ".join(f"{k}={v}" for k, v in f.items() if k != "severity"))
        L += ["  " + x for x in surfaces.text(p["surfaces"]).splitlines()]
        if "pictures" in p:
            L.append(f"  pictures (base | head) in {os.path.join(os.path.dirname(p['captures']['base']), 'pictures')}")
            L += [f"    {os.path.basename(x['path'])}  {x['changed']:.1%} differs" for x in p["pictures"]]
            if p["pictures_left_out"]:
                L.append("    left out: " + ", ".join(f"{v} more of {k}" for k, v in p["pictures_left_out"].items()))
    L += ["", f"{r['verdict'].upper()} (exit status {r['exit']})"] + [f"  {w}" for w in r["why"]] + [f"report: {os.path.join(out, 'report.json')}"]
    return "\n".join(L)
