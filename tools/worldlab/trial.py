"""One place, two commits, online: the trial of worldlab on GitHub Actions (.github/workflows/worldlab-trial.yml).

  python tools/worldlab/trial.py run LAT LON --base DIR --head DIR --work DIR --out DIR [--known LAT,LON]
  python tools/worldlab/trial.py summary --out DIR        the table; exit status 0 pass, 1 new fault, 2 could not judge

`worldlab pr` has no online captures and no switches such as Revamped roads, so this does its steps one by one:
  warm      a capture of the base only for its downloads (thrown away: a first visit makes plans short of data)
  base/head a capture each, from a cache of its own that holds nothing but the raw downloads (pack.py RULES): no plan, tile
            or height the other commit made
  judge     drive, check, compare --drive, the pictures and picks, all with this checkout's worldlab
--out gets JSON, text, logs and PNGs only. state.json there is written after every step: a run that is stopped says where."""
import argparse
import collections
import json
import os
import resource
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import capture as capturemod  # noqa: E402
import checks  # noqa: E402
import drive  # noqa: E402
import pack  # noqa: E402
import pr  # noqa: E402
import scene as scenemod  # noqa: E402

WARM_S, SETTLE_S = 900, 2100    # the warm-up ends then, settled or not; the other two have so long to settle
JUDGE_S = 900                   # the most one command that reads a capture may take
MOST = 6                        # faults that are drawn and picked, errors that are new before those that are worse
KNOWN_M = 60                    # this near the known hole, drive has to find one
SIZE = (960, 540)
HOLE = ("hole", "drop")
SIDES = pr.SIDES


class State(dict):
    def __init__(self, out):
        super().__init__(step="start", minutes={}, notes=[], sides={n: {} for n in SIDES})
        self.path = os.path.join(out, "state.json")

    def save(self):
        with open(self.path + ".new", "w", encoding="utf-8") as f:
            json.dump(self, f, indent=1)
        os.replace(self.path + ".new", self.path)

    def step(self, name, fn, *a, **kw):
        self["step"] = name
        self.save()
        print(f"::group::{name}", flush=True)
        t = time.monotonic()
        try:
            return fn(*a, **kw)
        finally:
            self["minutes"][name] = round((time.monotonic() - t) / 60, 1)
            self.save()
            print("::endgroup::", flush=True)
            free = shutil.disk_usage(os.path.dirname(self.path)).free / 1e9
            peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 2 ** 20
            print(f"{name}: {self['minutes'][name]} min, {free:.1f} GB of disk free, the largest process so far {peak:.1f} GB", flush=True)


def lab(cmd, log, limit_s, to=None):
    """One worldlab command: its exit status (None: stopped after limit_s); its answer into the file `to`, what else it says into log."""
    with open(log, "a", encoding="utf-8") as err, open(to or os.devnull, "w", encoding="utf-8") as out:
        err.write(f"$ worldlab {' '.join(cmd)}\n")
        err.flush()
        try:
            status = subprocess.run([sys.executable, HERE, *cmd], stdout=out, stderr=err, env=pr.theirs(), timeout=limit_s).returncode
        except subprocess.TimeoutExpired:
            status = None
        err.write(f"exit status {status}\n")
    print(f"worldlab {' '.join(cmd[:2])}: exit status {status}", flush=True)
    return status


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def raw_files(cache):
    """[the raw downloads in a cache], Counter of the folders of what no rule knows (not shared, each side gets its own)."""
    raw, other = [], collections.Counter()
    for p in pack.files_in(cache):
        source = pack.source_of(p)
        if source:
            raw.append(p)
        elif source is False:
            other["/".join(p.split("/")[:2])] += 1
    return raw, other


def seed(src, dst, st):
    """A new cache with the raw downloads of another."""
    raw, other = raw_files(src)
    for p in raw:
        os.makedirs(os.path.dirname(os.path.join(dst, p)), exist_ok=True)
        shutil.copy2(os.path.join(src, p), os.path.join(dst, p))
    if other:
        st["not_shared"] = dict(other.most_common(20))
    return set(raw)


def capture(a, st, side, tree, cache, env, more):
    """One capture into WORK/side; what may be kept of it goes to --out."""
    out, kept = os.path.join(a.work, side), os.path.join(a.out, side)
    cmd = ["capture", str(a.lat), str(a.lon), "--out", out, "--cache", cache, "--server-dir", os.path.join(tree, "server"),
           "--quick", "--steady", *([] if a.standard else ["--revamped-roads"]), "--setting", "models3dmr=false", "--json",
           *(f"--extra={x}" for x in (*pack.EXTRA, "--pin=off")),       # (--pin: it keeps cores free for the game, and there is none)
           *(x for k, v in {**pack.ENV, **env}.items() for x in ("--env", f"{k}={v}")), *more]
    lab(cmd, kept + "-tool.log", WARM_S + SETTLE_S)
    meta = read(os.path.join(out, "meta.json"))
    if meta:
        meta.pop("switches", None)
        with open(kept + "-meta.json", "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=1)
    if os.path.isfile(os.path.join(out, "server.log")):
        shutil.copyfile(os.path.join(out, "server.log"), kept + "-server.log")
    return meta or {"settled": False, "error": "no capture"}


def whole(path):
    """([why a capture is not the whole world of its server], [hosts that failed], the errors of `check`). A host that failed is
    told, but is no reason by itself: an online capture nearly always has one, and what the roads lacked for it is `short_of_data`'s."""
    cap = scenemod.Capture(path)
    m, sc = cap.meta, scenemod.Scene(cap)
    out = [f"the session failed: {m['error']}"] if m.get("error") else [] if m.get("settled") else ["DID NOT SETTLE"]
    if sc.block is None or not sc.block.graded:
        out.append("the terrain block is not shaped for the roads")
    if lost := checks.trace_lost(cap):
        out.append(f"job trace not whole ({lost})")
    if sc.missing:
        out.append(f"{len(sc.missing)} files missing")
    out += [f"{f['title']} ({f['count']})" for f in checks.short_of_data(cap)]
    if (poor := sum(bool(checks.POORER.search(ln)) for ln in checks._log(cap))):
        out.append(f"poorer source used ({poor} lines of the log)")
    hosts = [f"{e['host']}: {e['failed']} of {e['requests']} requests failed" for f in checks.check_data_sources(cap, sc)
             for e in f.get("examples", ()) if "host" in e]
    return out, hosts, checks.run(cap, whole=True)


def pictures(a, st, caps, faults):
    """The place, the known hole and each new or worse road error, from the same camera in both worlds, and what its middle is."""
    here = f"{a.lat},{a.lon}"
    shots = [("place-top", f"top:120@{here}"), ("place-orbit", f"orbit:150,200,35@{here}")]
    if a.known:
        shots.append(("known-top", f"top:40@{a.known}"))
        shots += [(f"known-{n}", f["examples"][0]["camera"]) for n in SIDES
                  for f in (read(os.path.join(a.out, f"{n}-known.json")) or {}).get("findings", ())[:1] if f.get("examples")]
    shots += [(f"{state}-{i + 1}-{p['check']}", p["camera"]) for i, (state, p) in enumerate(faults[:MOST])]
    st["pictures_left_out"] = max(0, len(faults) - MOST)
    pics, log, size = os.path.join(a.out, "pictures"), os.path.join(a.out, "pictures.log"), "x".join(map(str, SIZE))
    os.makedirs(pics, exist_ok=True)
    picks = []
    for side, cap in caps.items():
        made = os.path.join(a.work, f"{side}-made.json")
        cams = [x for _, spec in shots for x in ("--camera", spec)]
        lab(["render", cap, *cams, "--size", size, "--out", os.path.join(a.work, f"{side}-pictures"), "--json"], log, JUDGE_S, made)
        for (name, _), m in zip(shots, read(made) or []):
            shutil.copyfile(m["path"], os.path.join(pics, f"{name}-{side}.png"))
        for name, spec in shots:
            to = os.path.join(a.work, "pick.json")
            status = lab(["pick", cap, str(SIZE[0] // 2), str(SIZE[1] // 2), "--camera", spec, "--size", size, "--json"], log, JUDGE_S, to)
            picks.append({"picture": f"{name}-{side}", "camera": spec, "middle": read(to) if status == 0 else "failed"})
            with open(os.path.join(a.out, "picks.json"), "w", encoding="utf-8") as f:
                json.dump(picks, f, indent=1)


def judge(a, st, caps):
    """drive, check, report and compare --drive of the captures, and the verdict as `worldlab pr` has it."""
    log, why, found = os.path.join(a.out, "judge.log"), [], []
    for n, cap in caps.items():
        for name, more in (("check", []), ("drive", []), ("report", []), *([("known", ["--near", f"{a.known},{KNOWN_M}"])] if a.known else [])):
            lab(["drive" if name == "known" else name, cap, *more, "--json"], log, JUDGE_S, os.path.join(a.out, f"{n}-{name}.json"))
        missing, hosts, all_checks = whole(cap)
        found.append(all_checks)
        st["sides"][n]["missing"] = missing + hosts
        why += [f"{n}: {w}" for w in missing]
        path = os.path.join(a.out, f"{n}-report.json")
        r = read(path) or {}
        r.pop("switches", None)                         # (the server's variables: not for an artifact)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(r, f, indent=1)
        r = r.get("server") or {}
        st["sides"][n].update(peak_gb=round((r.get("peak_mb") or 0) / 1024, 1), cpu_s=r.get("cpu_s"))
        if a.known:
            k = read(os.path.join(a.out, f"{n}-known.json")) or {}
            st["sides"][n]["known"] = {"judged": drive.judged(k.get("vehicles") or {}),
                                       "found": {f["check"]: f["count"] for f in k.get("findings", ())}}
        st.save()
    to = os.path.join(a.out, "compare.json")
    lab(["compare", *caps.values(), "--drive", "--json"], log, JUDGE_S, to)
    d = (read(to) or {}).get("drive")
    if not d:
        why.append("compare --drive gave no answer")
        st.update(code=pr.UNSURE, why=why)
        return []
    code, more = pr.judge(d, pr.new_errors(*found))
    # (what was seen is told all the same, but a world that is not whole can be no pass and proves no fault)
    st.update(code=pr.UNSURE if why else code, why=why + more, counts={s: d["counts"][s]["error"] for s in ("new", "worse", "fixed", "same", "only_b")},
              driven_km={n: {v: x["driven_km"] for v, x in d["vehicles"][k].items()} for n, k in zip(SIDES, "ab")})
    st.save()
    return [(s, p) for s in ("new", "worse") for p in d["faults"][s] if p["severity"] == "error"]


def run(a):
    for k in ("work", "out", "base", "head"):
        setattr(a, k, os.path.abspath(getattr(a, k)))
    for d in (a.work, a.out):
        os.makedirs(d, exist_ok=True)
    st, trees = State(a.out), {"base": a.base, "head": a.head}
    st.update(place=[a.lat, a.lon], known=a.known)
    cache = {n: os.path.join(a.work, "cache-" + n) for n in ("warm", *SIDES)}
    st.step("warm", capture, a, st, "warm", a.base, cache["warm"], {}, ["--stop-after", str(WARM_S), "--timeout", str(WARM_S + 300)])
    try:                                                                # (both worlds from the same builds of the map)
        env = pack.pins(*pack.builds(raw_files(cache["warm"])[0]))
    except SystemExit as e:
        env = {}
        st["notes"].append(f"the map release is not pinned: {e}")
    last, caps = "warm", {}
    for n in SIDES:
        had = seed(cache[last], cache[n], st)
        shutil.rmtree(cache[last])                                      # (the disk is small)
        shutil.rmtree(os.path.join(a.work, "warm"), ignore_errors=True)
        try:                                                            # (or which plans see the land cover is a race: pack.py)
            pack.decode(cache[n], {"lat": a.lat, "lon": a.lon, "radius_km": capturemod.QUICK_VIEW_KM}, os.path.join(trees[n], "server"), env)
        except (SystemExit, subprocess.TimeoutExpired) as e:
            st["notes"].append(f"{n}: land cover not decoded before: {e}")
        meta = st.step(n, capture, a, st, n, trees[n], cache[n], env, ["--timeout", str(SETTLE_S)])
        st["sides"][n].update(settled=bool(meta.get("settled")), error=meta.get("error"), seconds=meta.get("seconds"),
                              commit=(meta.get("server") or {}).get("commit"), map_release=meta.get("map_release"),
                              raw_had=len(had), raw_new=len(set(raw_files(cache[n])[0]) - had))
        st.save()
        caps[n], last = os.path.join(a.work, n), n
    shutil.rmtree(cache[last])
    faults = st.step("judge", judge, a, st, caps)
    st.step("pictures", pictures, a, st, caps, faults)
    st["step"] = "done"
    st.save()


def table(st):
    """(the summary's lines, exit status) of a state.json, None for none."""
    if not st:
        return ["**COULD NOT JUDGE**: the run left no state.json"], pr.UNSURE
    code, why = st.get("code", pr.UNSURE), list(st.get("why") or [])
    if "code" not in st:
        why.insert(0, f"stopped or failed during `{st['step']}`")
    elif st["step"] != "done":
        why.insert(0, f"the verdict is there, but `{st['step']}` did not end")
    c = st.get("counts") or {}
    L = [f"### {pr.SAYS[code].upper()} (exit status {code})", "", f"{st.get('place')}", "", "| | base | head |", "|---|---|---|"]
    side = [st["sides"][n] for n in SIDES]

    def row(name, fn):
        L.append(f"| {name} | " + " | ".join(str(fn(s)) if s else "not made" for s in side) + " |")
    row("commit", lambda s: (s.get("commit") or "?")[:9])
    row("settled", lambda s: f"yes, {s.get('seconds')} s" if s.get("settled") else f"**NO** ({s.get('error') or 'time was up'})")
    row("missing data", lambda s: "not looked at" if "missing" not in s else "; ".join(s["missing"]).replace("|", "/") or "none")
    row("raw files shared / fetched anew", lambda s: f"{s.get('raw_had')} / {s.get('raw_new')}")
    row("server's peak memory, CPU", lambda s: f"{s.get('peak_gb')} GB, {s.get('cpu_s')} s")
    if st.get("known"):
        row(f"known hole {st['known']}", lambda s: "not looked at" if "known" not in s else ("" if s["known"]["judged"] else "**not driven** ") + (
            ", ".join(f"{k} {n}" for k, n in s["known"]["found"].items()) or "nothing found"))
    L += ["", "| road errors new | worse | gone | same | base not driven there |", "|---|---|---|---|---|",
          "| " + " | ".join(str(c.get(k, "?")) for k in ("new", "worse", "fixed", "same", "only_b")) + " |", "",
          "Minutes: " + ", ".join(f"{k} {v}" for k, v in st["minutes"].items()), ""]
    if st.get("known") and "code" in st and not any(k in (s.get("known") or {}).get("found", {}) for s in side for k in HOLE):
        L += ["**THE KNOWN HOLE WAS NOT FOUND in either world: the trial fails here, whatever the verdict.**", ""]
        code = code or pr.UNSURE
    L += [f"- {w}" for w in why[:20]] + [f"- note: {n}" for n in st["notes"]]
    for state in ("new", "worse", "fixed"):             # (each by itself: an artifact is not always at hand)
        for p in (((st.get("compare") or {}).get("faults") or {}).get(state) or [])[:12]:
            L.append(f"- {state}: `{json.dumps(p, sort_keys=True)[:900]}`")
    if st.get("pictures_left_out"):
        L.append(f"- {st['pictures_left_out']} more faults have no picture (compare.json has all)")
    return L, code


def main():
    ap = argparse.ArgumentParser(prog="trial", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("lat", type=float)
    p.add_argument("lon", type=float)
    for k in ("base", "head", "work", "out"):
        p.add_argument(f"--{k}", required=True)
    p.add_argument("--known", default="", metavar="LAT,LON", help="a hole that is there")
    p.add_argument("--standard", action="store_true", help="standard roads (Revamped roads off)")
    p = sub.add_parser("summary")
    p.add_argument("--out", required=True)
    a = ap.parse_args()
    if a.cmd == "run":
        return run(a)
    st = read(os.path.join(a.out, "state.json"))
    if st:
        drove = (read(os.path.join(a.out, "compare.json")) or {}).get("drive") or {}
        st["compare"] = {"faults": {k: [p for p in v if p.get("severity") == "error"] for k, v in (drove.get("faults") or {}).items()}}
    lines, code = table(st)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
