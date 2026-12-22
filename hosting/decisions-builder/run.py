#!/usr/bin/env python3
"""The shared decision-archive builder (systemd user unit bnge-decisions-builder, hosting/systemd/; docs/HOSTING.md;
server/decisions.py, tools/build_decisions.py): a thin wrapper round a pinned server checkout in ./src (the commit in
./COMMIT: `git archive <commit> server tools/build_decisions.py docs/PLACES.md`). tq557 PLAN-v6 sections 6 and 7.

Layout (here, or under --scratch DIR):

  .lock                         one flock for every command but status (and --product lidarz); children inherit it
  cache/                        the builder's own downloads (the cache cap counts this folder only)
  runs/<run_id>/                config.json places.txt run.json pins.json inventory.json (each tmp + fsync + rename)
       jobs/<job_id>/           job.json + 12/<bx>/<by>.<h>.bngd  (appears by one rename, never changed)
       tmp/<job_id>.<uuid>/     one attempt of a job: work files, wit/ (a new name every time, never reused)
  gen/<vkey>/<gen_id>/          manifest.bngm, 12/..., gen.json   (fsynced, one rename, never changed)
  gen/<vkey>/.checked/<gen_id>.json   its client-check passed (publish refuses a generation without it)

runs/ and gen/ are never removed by this code (status prints their sizes). Nothing here removes a remote file.

    run.py probe   --config F                       # the DEM bootstrap / vkey probe (build_decisions.py probe)
    run.py build   --config F [--accept F]          # a new run: pins, inventory, jobs, assemble, client-check
    run.py build   --run RUN  [--accept F]          # resume: only jobs without a folder, then assemble again
    run.py ondemand --asked FILE --vkey V           # asked "vkey,x,y" blocks onto the published generation of V
    run.py publish --gen DIR                        # the only step that writes to R2
    run.py all     --config F [--accept F]          # build, then publish of exactly that generation
    run.py status                                   # from the folders only (no network)
    run.py --scratch DIR <command> [--parent DIR|none]   # everything under DIR, DIR/test.key, never a remote

Exit codes: 0 done; 2 usage, config or preflight (nothing touched); 5 a job, the verdict or the disk guard failed;
6 environment, pin or version drift; 7 publish not completed (stale, foreign or ambiguous parent, unknown outcome).

Publish (PLAN-v6 7): the generation checked locally (manifest sha256 = gen.json's, every block verified), a preflight
before any upload (the aws CLI lists --if-match and --if-none-match for s3api put-object; put-object --if-none-match
'*' on dec/_cas/probe answers 412 on the repeat; put-object --if-match '"0000"' on it answers 412), the remote
manifest read (body and ETag from one answer), the blocks synced (content names, immutable, never removing) and
listed, then the manifest put ONLY conditionally (--if-match <ETag>, or --if-none-match '*' when absent) and read
back: live only when the remote manifest's sha256 is the generation's. The R2 credentials come from the unit's
EnvironmentFile (R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, optional R2_BUCKET), mapped to the aws CLI's
names, never printed, never on a command line, never in a build process's environment.

--product lidarz (before the command: run.py --product lidarz build --places-file FILE) keeps the lidar road heights'
own build / upload / prune-out (server/lidarz.py, tools/build_lidarz.py): ./out/lz<FORMAT>/<lkey>/ here,
s3://<bucket>/lz/lz<FORMAT>/<lkey>/; prune-out removes local files only. The pinned checkout then needs
tools/build_lidarz.py too.
"""
import argparse
import datetime
try:
    import fcntl
except ImportError:             # (Windows: the builder itself runs on the Linux host; the tests only import it)
    fcntl = None
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
HOME_DIR = HERE                         # (the builder's folder: runs/, gen/, cache/, .lock; tests point it elsewhere)
SRC = os.path.join(HERE, "src")
KEY = os.path.expanduser("~/bnge-builder/decisions-signing.key")    # (its path is passed on; read by the children)
AWS = os.path.join(HERE, "venv", "bin", "aws")                       # (this venv's aws CLI, else the aerial builder's)
if not os.path.exists(AWS):
    AWS = os.path.expanduser("~/bnge-builder/aerial/venv/bin/aws")
PY = sys.executable
GRACE_DAYS = 7.0            # (lidarz) a replaced block file stays this long locally
BLOCK_CACHE = "public, max-age=31536000, immutable"     # (a block's name is its content hash: never changes)
MANIFEST_CACHE = "no-cache"
CTYPE = "application/octet-stream"
PROBE_KEY = "dec/_cas/probe"
PUBLIC_BASE = "https://tiles.tgforever.net"
PUT_TRIES = 3
SESSION_ENV = "BNGE_PAGES_SESSION"          # (pagesdata.SESSION_ENV)
WITNESS_ENV = "BNGE_JOIN_WITNESS"           # (joinwit)
PUBKEY_ENV = "BNGE_DECISIONS_PUBKEY"        # (decisions.pubkeys)
sys.path.insert(0, os.path.join(SRC, "server"))

EXIT_OK, EXIT_USAGE, EXIT_FAILED, EXIT_DRIFT, EXIT_PUBLISH = 0, 2, 5, 6, 7
RECOVERY = {
    EXIT_USAGE: "usage, config or preflight: nothing was touched; fix the command or the config",
    EXIT_FAILED: "a job, the verdict or the disk guard: free space if the guard stopped it, then build --run RUN (new "
                 "attempts of the failed jobs only); findings: reviewed --accept entries with build --run RUN --accept "
                 "F, or a new run; items_disagree: a new run",
    EXIT_DRIFT: "environment, pin or version drift: start a new run (build --config F)",
    EXIT_PUBLISH: "publish not completed: stale -> build --run RUN (re-assemble onto the new parent), then publish; "
                  "unknown outcome -> publish again (it reads the remote first); foreign or ambiguous parent -> stop "
                  "and investigate by hand",
}


class Stop(Exception):
    """A command's end with an exit code (2 / 5 / 6 / 7) and the reason."""

    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


class S3Error(Exception):
    """An S3 call that did not answer (or answered with an error other than NoSuchKey / 412)."""


PRODUCTS = {
    # name: (tool, CDN folder, server module, block file extension, manifest name, earthfast domain)
    "dec": ("build_decisions.py", "dec", "decisions", "bngd", "manifest.bngm", "dec"),
    "lidarz": ("build_lidarz.py", "lz", "lidarz", "bnlz", "manifest.bnlm", "lidarz"),
}
PRODUCT = PRODUCTS["dec"]
SECRET_NAMES = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "AWS_ACCESS_KEY_ID",
                "AWS_SECRET_ACCESS_KEY", "R2_ENDPOINT", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN")


# --- small helpers -----------------------------------------------------------------------------------------------------
def canonical(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def free_gb(path):
    return shutil.disk_usage(path).free / 1e9


def du_gb(path):
    n = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                n += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return n / 1e9


def commit():
    try:
        with open(os.path.join(HERE, "COMMIT")) as f:
            return f.read().strip()
    except OSError:
        return None


def commit_ok(v):
    """./COMMIT is a full commit id (40 lowercase hex): a release run's identity (src/ is a git archive: no .git)."""
    return isinstance(v, str) and re.fullmatch(r"[0-9a-f]{40}", v) is not None


def native():
    import fast
    return int(getattr(fast._ef, "VERSION", 0))


def fsync_dir(d):
    if os.name == "nt":         # (Windows refuses to open a folder for fsync)
        return
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def makedirs_synced(path):
    """path's missing folders made top-down, each new one's parent fsynced after it (a new folder is an entry of its
    parent: runs/, the run folder, jobs/; Codex tq557 r1 P3)."""
    path = os.path.abspath(path)
    missing, p = [], path
    while not os.path.isdir(p):
        missing.append(p)
        if os.path.dirname(p) == p:
            break
        p = os.path.dirname(p)
    for d in reversed(missing):
        try:
            os.mkdir(d)
        except FileExistsError:
            pass
        fsync_dir(os.path.dirname(d))


def write_atomic(path, body):
    """body at path: <path>.tmp, fsync, rename, fsync of the folder."""
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    fsync_dir(os.path.dirname(path))


def read_json(path, code, what):
    try:
        with open(path, "rb") as fh:
            return json.loads(fh.read())
    except (OSError, ValueError) as e:
        raise Stop(code, f"{what}: {e}")


def read_bytes(path, what):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError as e:
        raise Stop(EXIT_USAGE, f"{what}: {e}")


class Ctx:
    """The builder's folders (here, or under --scratch DIR) and the held lock's fd."""

    def __init__(self, scratch=None):
        self.scratch = bool(scratch)
        self.root = os.path.abspath(scratch) if scratch else HOME_DIR
        self.cache = os.path.join(self.root, "cache")
        self.runs = os.path.join(self.root, "runs")
        self.gens = os.path.join(self.root, "gen")
        self.key = os.path.join(self.root, "test.key") if scratch else KEY
        self.lock_fd = None

    def lock(self):
        os.makedirs(self.root, exist_ok=True)
        fd = os.open(os.path.join(self.root, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                raise Stop(EXIT_USAGE, f"{self.root}/.lock is held by another command (or its children)")
        self.lock_fd = fd

    def unlock(self):
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None


def pubkeys(c):
    """The keys run.py verifies with: scratch, the test key's (DIR/test.key, a throw-away seed); else None
    (earthfast's compiled keys: run.py never opens the signing key)."""
    if not c.scratch:
        return None
    import fast
    seed = bytes.fromhex(read_bytes(c.key, "the scratch test key").decode("ascii", "replace").strip())
    return [fast._ef.dec_public_key(seed)]


def clean_env(env=None):
    """A child's environment (both products, every child: builds, warm-up): no R2_* / AWS_* name (credentials,
    session tokens, profiles, the endpoint), no inherited session, witness or key override (P2-G)."""
    return {k: v for k, v in (os.environ if env is None else env).items()
            if k not in SECRET_NAMES and not k.startswith(("R2_", "AWS_"))
            and k not in (SESSION_ENV, WITNESS_ENV, PUBKEY_ENV)}


def redact(text, env=None):
    """text without the account id, the endpoint and the credentials' values (aws CLI stderr, exception text: the
    endpoint holds the account id)."""
    text = "" if text is None else str(text)
    env = os.environ if env is None else env
    vals = {env.get(k) for k in SECRET_NAMES}
    for v in sorted((v for v in vals if v and len(v) >= 4), key=len, reverse=True):
        text = text.replace(v, "<redacted>")
    return text


def child_env(c, session=None, witness=None):
    """A build process's environment: clean_env; the run's session and the attempt's witness folder when given;
    scratch: the test key accepted."""
    env = clean_env()
    pubs = pubkeys(c)
    if pubs:
        env[PUBKEY_ENV] = ",".join(p.hex() for p in pubs)
    if session:
        env[SESSION_ENV] = session
    if witness:
        env[WITNESS_ENV] = witness
    return env


def tool(c, args, env):
    """tools/build_decisions.py <args> in the pinned checkout, the lock's fd inherited (an orphan keeps the lock);
    its stdout echoed and returned. (exit code, stdout)."""
    cmd = [PY, os.path.join(SRC, "tools", "build_decisions.py")] + list(args)
    fds = (c.lock_fd,) if c.lock_fd is not None else ()
    p = subprocess.Popen(cmd, env=env, cwd=c.root, stdout=subprocess.PIPE, text=True,
                         **({"pass_fds": fds} if os.name == "posix" else {}))
    out = []
    for line in p.stdout:
        print(line, end="", flush=True)
        out.append(line)
    return p.wait(), "".join(out)


def tool_ok(rc, what):
    if rc != 0:
        raise Stop(rc if rc in (EXIT_USAGE, EXIT_FAILED, EXIT_DRIFT) else EXIT_FAILED, f"{what} exited {rc}")


def guard(c, a):
    """The disk guard (PLAN-v6 1.9): before every attempt, assemble and publish's block sync. Exit 5, nothing
    started."""
    f = free_gb(c.root)
    if f < a.min_free_gb:
        raise Stop(EXIT_FAILED, f"disk guard: {f:.1f} GB free < {a.min_free_gb:.0f} GB: nothing started; free space")
    n = du_gb(c.cache) if os.path.isdir(c.cache) else 0.0
    if n > a.cache_cap_gb:
        raise Stop(EXIT_FAILED, f"cache cap: {n:.1f} GB > {a.cache_cap_gb:.0f} GB in {c.cache} (only downloads: "
                                f"removing it frees it): nothing started")


# --- the remote (the S3 API of R2 through the aws CLI) -----------------------------------------------------------------
def creds():
    need = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    if not all(os.environ.get(k) for k in need):
        return None
    env = dict(os.environ)
    env["AWS_ACCESS_KEY_ID"] = env["R2_ACCESS_KEY_ID"]
    env["AWS_SECRET_ACCESS_KEY"] = env["R2_SECRET_ACCESS_KEY"]
    env.setdefault("AWS_DEFAULT_REGION", "auto")
    env["AWS_PAGER"] = ""
    env["R2_ENDPOINT"] = f"https://{env['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
    return env


def run_cmd(cmd, env, timeout=900):
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)


class AwsS3:
    """The S3 calls publish makes. put() has no unconditional form; there is no removing call."""

    def __init__(self, env, work):
        self.env, self.work = env, work
        self.bucket = env.get("R2_BUCKET") or "bnge-tiles"

    def _run(self, args):
        """The aws CLI's answer, its stderr (and any exception's text: a timeout names the endpoint) redacted."""
        try:
            r = run_cmd([AWS] + args, self.env)
        except (OSError, subprocess.SubprocessError) as e:
            return subprocess.CompletedProcess(args, -1, "", redact(f"{type(e).__name__}: {e}", self.env))
        r.stderr = redact(r.stderr, self.env)
        return r

    def _api(self, op, args):
        return self._run(["s3api", op, "--endpoint-url", self.env["R2_ENDPOINT"], "--bucket", self.bucket] + args)

    def supports_conditional(self):
        """The CLI lists --if-match and --if-none-match for s3api put-object (else, or unknown: False)."""
        try:
            r = run_cmd([AWS, "s3api", "put-object", "help"], dict(self.env, PAGER="cat", MANPAGER="cat"))
        except (OSError, subprocess.SubprocessError):
            return False
        out = r.stdout or ""
        return r.returncode == 0 and "--if-match" in out and "--if-none-match" in out

    def put(self, key, path, cache, if_match=None):
        """A conditional put-object: --if-match ETAG, else --if-none-match '*'. "ok" / "412" / "unknown"."""
        args = ["--key", key, "--body", path, "--content-type", CTYPE, "--cache-control", cache]
        args += ["--if-match", if_match] if if_match is not None else ["--if-none-match", "*"]
        r = self._api("put-object", args)
        if r.returncode == 0:
            return "ok"
        err = r.stderr or ""
        if "PreconditionFailed" in err or "(412)" in err:
            return "412"
        return "unknown"

    def get(self, key):
        """(body, ETag) of the object from one answer, None when it does not exist; S3Error otherwise."""
        fd, out = tempfile.mkstemp(dir=self.work, prefix=".get-")
        os.close(fd)
        try:
            r = self._api("get-object", ["--key", key, out])
            if r.returncode == 0:
                with open(out, "rb") as fh:
                    body = fh.read()
                try:
                    etag = json.loads(r.stdout)["ETag"]
                except (ValueError, KeyError, TypeError):
                    raise S3Error(f"get {key}: no ETag in the answer")
                return body, etag
            if "NoSuchKey" in (r.stderr or ""):
                return None
            raise S3Error(f"get {key}: exit {r.returncode}: {(r.stderr or '').strip()[:200]}")
        finally:
            os.remove(out)

    def list(self, prefix):
        r = self._api("list-objects-v2", ["--prefix", prefix, "--output", "json"])
        if r.returncode != 0:
            raise S3Error(f"list {prefix}: exit {r.returncode}: {(r.stderr or '').strip()[:200]}")
        try:
            got = json.loads(r.stdout) if (r.stdout or "").strip() else {}
        except ValueError:
            raise S3Error(f"list {prefix}: not JSON")
        return {o["Key"]: int(o["Size"]) for o in got.get("Contents") or ()}

    def sync_blocks(self, local, prefix):
        """The generation's block files (content names) up; files there already by name and size are skipped.
        Never removes."""
        r = self._run(["s3", "sync", "--endpoint-url", self.env["R2_ENDPOINT"], "--only-show-errors", "--size-only",
                       local, f"s3://{self.bucket}/{prefix}", "--exclude", "*", "--include", "*.bngd",
                       "--content-type", CTYPE, "--cache-control", BLOCK_CACHE])
        if r.returncode != 0:
            raise S3Error(f"block sync: exit {r.returncode}: {(r.stderr or '').strip()[:200]}")


def s3_for(c):
    if c.scratch:
        raise Stop(EXIT_USAGE, "scratch mode has no remote: publish is refused")
    env = creds()
    if env is None:
        raise Stop(EXIT_USAGE, "R2 credentials missing (run through the unit's EnvironmentFile)")
    return AwsS3(env, c.root)


def dprefix(vk):
    import decisions
    return f"dec/d{decisions.FORMAT}/{vk}"


def remote_sha(c, vk, a, fallback=None):
    """The sha256 of the live manifest of vk (None: absent). Scratch: --parent's manifest (none: None), without
    --parent the fallback (the run's base)."""
    if c.scratch:
        p = getattr(a, "parent", None)
        if p is None:
            return fallback
        if p == "none":
            return None
        return read_json(os.path.join(p, "gen.json"), EXIT_USAGE, f"--parent {p}").get("manifest_sha256")
    s3 = s3_for(c)
    try:
        got = s3.get(f"{dprefix(vk)}/manifest.bngm")
    except S3Error as e:
        raise Stop(EXIT_USAGE, f"the remote manifest could not be read ({e}): nothing done")
    return sha256(got[0]) if got else None


def choose_parent(gens, vk, sha):
    """The local generation whose manifest is the remote's (PLAN-v6 1.7): None when the remote is absent; none ->
    exit 7 (foreign); several -> equal {vkey, fingerprint, native, config} or exit 7 (ambiguous), then the smallest
    gen_id."""
    if sha is None:
        return None
    d = os.path.join(gens, vk)
    cands = []
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else ():
        if n.startswith("."):
            continue
        try:
            with open(os.path.join(d, n, "gen.json"), "rb") as fh:
                gj = json.loads(fh.read())
        except (OSError, ValueError):
            continue
        if gj.get("manifest_sha256") == sha and gj.get("gen_id") == n:
            cands.append((n, gj))
    if not cands:
        raise Stop(EXIT_PUBLISH, f"foreign remote manifest {sha[:16]}: no local generation of {vk} has it")
    ids = {canonical({k: gj.get(k) for k in ("vkey", "fingerprint", "native", "config")}) for _, gj in cands}
    if len(ids) > 1:
        raise Stop(EXIT_PUBLISH, f"ambiguous parent: {len(cands)} local generations hold manifest {sha[:16]} with "
                                 f"other configs ({', '.join(n for n, _ in cands)})")
    return os.path.join(d, cands[0][0])


# --- runs, jobs, resume (PLAN-v6 6.2) ----------------------------------------------------------------------------------
def load_config(body):
    try:
        cfg = json.loads(body)
    except ValueError as e:
        raise Stop(EXIT_USAGE, f"config: {e}")
    if not isinstance(cfg, dict):
        raise Stop(EXIT_USAGE, "config: not a JSON object")
    for k in ("overture", "expect_vkey", "dem_release"):
        if not isinstance(cfg.get(k), str) or not cfg[k]:
            raise Stop(EXIT_USAGE, f"config: {k} missing (a string)")
    if not isinstance(cfg.get("cip"), dict) or cfg["cip"].get("mode") not in ("on", "off"):
        raise Stop(EXIT_USAGE, 'config: cip must be {"mode": "on", "release", "build"} or {"mode": "off"}')
    return cfg


def new_run(c, a, cfg_body, places_body):
    """A run folder: the config's and places' bytes, run.json (this commit and native), pins (build_decisions pins:
    one seeded session), the remote manifest's sha256 as the base, the inventory (build_decisions expand). Its
    folder."""
    cfg = load_config(cfg_body)
    ident = commit()
    if not c.scratch and not commit_ok(ident):
        raise Stop(EXIT_USAGE, f"./COMMIT is {ident!r}, not the pinned checkout's 40-hex commit: a release run needs "
                               f"its identity (write the commit of `git archive` there); nothing started")
    guard(c, a)
    base = remote_sha(c, cfg["expect_vkey"], a)
    makedirs_synced(c.runs)
    makedirs_synced(c.cache)
    run_id = f"{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}_{os.getpid()}"
    run = os.path.join(c.runs, run_id)
    if os.path.exists(run):
        raise Stop(EXIT_USAGE, f"{run} exists")
    makedirs_synced(run)
    write_atomic(os.path.join(run, "config.json"), cfg_body)
    write_atomic(os.path.join(run, "places.txt"), places_body)
    write_atomic(os.path.join(run, "run.json"), canonical({"commit": ident, "native": native()}))
    rc, _ = tool(c, ["pins", "--run", run, "--cache", c.cache], child_env(c))
    tool_ok(rc, "pins")
    pins = read_json(os.path.join(run, "pins.json"), EXIT_DRIFT, "pins.json")
    rc, _ = tool(c, ["expand", "--run", run] + (["--base", base] if base else []) +
                 (["--commit", ident] if commit_ok(ident) else []),
                 child_env(c, session=pins.get("session")))
    tool_ok(rc, "expand")
    print(f"run {run}", flush=True)
    return run


def commit_job(c, run, inv, job, att):
    """A job's attempt committed (PLAN-v6 6.2.5) when its job.json is the inventory's job of this attempt and its
    blocks verify: job.json and its blocks copied into jobs/.commit-*, fsynced, renamed to jobs/<job_id>, jobs/
    fsynced. The attempt folder (work files, witness) stays where it is. Stop 5 otherwise."""
    import decisions
    import fast
    jid = job["job_id"]
    d = read_json(os.path.join(att, "job.json"), EXIT_FAILED, f"job {jid}: job.json")
    want = {"job_id": jid, "cells_sha256": sha256(canonical(sorted(list(x) for x in job["cells"]))),
            "vkey": inv.get("expect_vkey"), "fingerprint": inv.get("fingerprint"), "attempt": os.path.basename(att)}
    bad = sorted(k for k, v in want.items() if not isinstance(d, dict) or d.get(k) != v)
    if bad:
        raise Stop(EXIT_FAILED, f"job {jid}: job.json's {', '.join(bad)} not the inventory's / this attempt's")
    # (the vkey of the doc the job made under the release's switches, hashed here: never decisions.vkey() in this
    # process, whose switches are the operator's shell's, not the player's)
    doc, vers = d.get("vkey_doc"), d.get("versions")
    if not isinstance(doc, dict) or not isinstance(vers, dict) or \
            doc.get("versions") != {k: v for k, v in vers.items() if k not in decisions.WEEKLY}:
        raise Stop(EXIT_FAILED, f"job {jid}: job.json's vkey_doc is missing or not its versions'")
    vkb = hashlib.sha256(decisions.canonical(doc)).digest()
    if vkb.hex()[:32] != inv.get("expect_vkey"):
        raise Stop(EXIT_FAILED, f"job {jid}: its vkey_doc's vkey is not the inventory's")
    pubs = pubkeys(c)
    files = []
    for bkey in sorted(d.get("keys") or {}):
        bx, by = (int(v) for v in bkey.split("/"))
        bdir = os.path.join(att, str(decisions.BLOCK_Z), str(bx))
        names = [n for n in (os.listdir(bdir) if os.path.isdir(bdir) else ()) if n.startswith(f"{by}.")
                 and n.endswith(f".{decisions.Store.EXT}")]
        if len(names) != 1:
            raise Stop(EXIT_FAILED, f"job {jid}: block {bkey}: {len(names)} files")
        with open(os.path.join(bdir, names[0]), "rb") as fh:
            body = fh.read()
        if sha256(body)[:decisions.HASH_HEX] != names[0].split(".")[1]:
            raise Stop(EXIT_FAILED, f"job {jid}: block {bkey}: not the file its name holds")
        try:
            fast._ef.dec_verify_block(body, decisions.BLOCK_Z, bx, by, vkb, pubs)
        except ValueError as e:
            raise Stop(EXIT_FAILED, f"job {jid}: block {bkey}: {e}")
        files.append(os.path.join(str(decisions.BLOCK_Z), str(bx), names[0]))
    jobs = os.path.join(run, "jobs")
    makedirs_synced(jobs)
    stage = os.path.join(jobs, f".commit-{jid}.{uuid.uuid4().hex}")
    dirs = {stage}
    for rel in files + ["job.json"]:
        dst = os.path.join(stage, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(os.path.join(att, rel), "rb") as fh, open(dst, "wb") as out:
            out.write(fh.read())
            out.flush()
            os.fsync(out.fileno())
        p = os.path.dirname(dst)
        while len(p) > len(stage):
            dirs.add(p)
            p = os.path.dirname(p)
    for x in sorted(dirs, key=len, reverse=True):
        fsync_dir(x)
    os.rename(stage, os.path.join(jobs, jid))
    fsync_dir(jobs)


def finish_run(c, a, run, accept=None):
    """Resume / finish a run (PLAN-v6 6.2): only the run folder's files are read; jobs without a folder run under new
    attempt names; then the disk guard, the parent, assemble and client-check. The generation's folder."""
    run = os.path.abspath(run)
    inv_path = os.path.join(run, "inventory.json")
    if not os.path.isfile(inv_path):
        raise Stop(EXIT_USAGE, f"{run} has no inventory.json (killed before it was written): start a new run")
    inv = read_json(inv_path, EXIT_USAGE, "inventory.json (start a new run)")
    if not isinstance(inv, dict) or not isinstance(inv.get("jobs"), list) or not inv.get("expect_vkey"):
        raise Stop(EXIT_USAGE, "inventory.json is not an inventory: start a new run")
    pins = read_json(os.path.join(run, "pins.json"), EXIT_DRIFT, "pins.json")
    rj = read_json(os.path.join(run, "run.json"), EXIT_DRIFT, "run.json")
    if rj.get("commit") != commit() or rj.get("native") != native() or inv.get("native") != native():
        raise Stop(EXIT_DRIFT, f"the run was made by commit {rj.get('commit')} / native {inv.get('native')}, this is "
                               f"{commit()} / {native()}")
    if not c.scratch and not commit_ok(commit()):
        raise Stop(EXIT_DRIFT, f"./COMMIT is {commit()!r}, not a 40-hex commit: a release run is resumed by the "
                               f"checkout that made it")
    if inv.get("commit") not in ((None, commit()) if c.scratch else (commit(),)):
        raise Stop(EXIT_DRIFT, f"the inventory's commit {inv.get('commit')} is not {commit()}")
    session = pins.get("session")
    jobs_dir = os.path.join(run, "jobs")
    done = {n for n in os.listdir(jobs_dir) if not n.startswith(".")} if os.path.isdir(jobs_dir) else set()
    failed = []
    for job in inv["jobs"]:
        jid = job["job_id"]
        if jid in done:
            continue
        guard(c, a)
        att = os.path.join(run, "tmp", f"{jid}.{uuid.uuid4().hex}")
        os.makedirs(att)
        print(f"job {jid} ({job.get('name')}): attempt {os.path.basename(att)}", flush=True)
        rc, _ = tool(c, ["job", "--run", run, "--cache", c.cache, "--job-id", jid, "--out", att, "--key", c.key],
                     child_env(c, session=session, witness=att))
        if rc == EXIT_DRIFT:
            raise Stop(EXIT_DRIFT, f"job {jid}: drift")
        if rc == 0:
            try:
                commit_job(c, run, inv, job, att)
                print(f"job {jid}: committed", flush=True)
                continue
            except Stop as e:
                print(f"job {jid}: not committed: {e}", flush=True)
        else:
            print(f"job {jid}: exit {rc}, not committed", flush=True)
        failed.append(jid)
    if failed:
        raise Stop(EXIT_FAILED, f"{len(failed)} jobs failed ({', '.join(failed)}): build --run {run}")
    guard(c, a)
    vk = inv["expect_vkey"]
    parent = choose_parent(c.gens, vk, remote_sha(c, vk, a, fallback=inv.get("base_manifest_sha256")))
    env = child_env(c, session=session)
    rc, out = tool(c, ["assemble", "--run", run, "--parent", parent or "none", "--gens", c.gens, "--accept",
                       accept or "none", "--key", c.key, "--cache", c.cache], env)
    tool_ok(rc, "assemble")
    try:
        gen = json.loads(out.strip().splitlines()[-1])["gen"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise Stop(EXIT_FAILED, "assemble printed no generation")
    rc, _ = tool(c, ["client-check", "--run", run, "--gen", gen, "--cache", c.cache], env)
    tool_ok(rc, "client-check")
    print(f"generation {gen} (parent {parent or 'none'})", flush=True)
    return gen


def build(c, a):
    if getattr(a, "parent", None) is not None and not c.scratch:
        raise Stop(EXIT_USAGE, "--parent is for --scratch only (the parent is the remote manifest's generation)")
    if getattr(a, "run", None):
        return finish_run(c, a, a.run, a.accept)
    if not a.config:
        raise Stop(EXIT_USAGE, "build needs --config F (a new run) or --run RUN (resume)")
    body = read_bytes(a.config, "config")
    cfg = load_config(body)
    pf = cfg.get("places_file")
    if not isinstance(pf, str) or not pf:
        raise Stop(EXIT_USAGE, "config: places_file missing")
    if not os.path.isabs(pf):
        pf = os.path.join(os.path.dirname(os.path.abspath(a.config)), pf)
    run = new_run(c, a, body, read_bytes(pf, "places_file"))
    return finish_run(c, a, run, a.accept or cfg.get("accept"))


def ondemand(c, a):
    """Asked blocks ("vkey,x,y" lines) onto the published generation of --vkey: its gen.json's config, one
    "block x,y" line per asked block of that vkey (others: REJECTED), fresh pins (a new run). No publish."""
    sha = remote_sha(c, a.vkey, a)
    if sha is None:
        raise Stop(EXIT_USAGE, f"nothing published for {a.vkey}: no generation to build onto")
    parent = choose_parent(c.gens, a.vkey, sha)
    gj = read_json(os.path.join(parent, "gen.json"), EXIT_USAGE, "the parent's gen.json")
    lines, seen = [], set()
    for ln in read_bytes(a.asked, "--asked").decode("utf-8", "replace").splitlines():
        ln = ln.split("#", 1)[0].strip()
        if not ln:
            continue
        parts = [p.strip() for p in ln.split(",")]
        if len(parts) != 3 or not all(p.lstrip("-").isdigit() for p in parts[1:]):
            print(f"REJECTED asked line {ln!r}: not vkey,x,y", flush=True)
            continue
        if parts[0] != a.vkey or gj.get("vkey") != a.vkey:
            print(f"REJECTED asked vkey {parts[0]} (building {a.vkey}): {ln}", flush=True)
            continue
        b = (int(parts[1]), int(parts[2]))
        if b not in seen:
            seen.add(b)
            lines.append(f"block {b[0]},{b[1]}\n")
    if not lines:
        raise Stop(EXIT_USAGE, "no asked block of this vkey")
    cfg = gj.get("config")
    if not isinstance(cfg, dict) or cfg.get("expect_vkey") != a.vkey:
        raise Stop(EXIT_USAGE, "the published generation's config is not of this vkey")
    run = new_run(c, a, canonical(cfg), "".join(lines).encode("utf-8"))
    return finish_run(c, a, run, a.accept)


# --- publish (PLAN-v6 7) -----------------------------------------------------------------------------------------------
def check_gen(gen, vk, pubs):
    """Every block the generation's manifest names (its file's hash = its name) and the manifest verified with the
    accepted keys (None: earthfast's compiled keys, what players accept). {relative block path: size}."""
    import decisions
    import fast
    with open(os.path.join(gen, decisions.Store.MANIFEST), "rb") as f:
        man = json.loads(fast._ef.dec_open_manifest(f.read(), pubs))
    if man.get("vkey") != vk or man.get("format") != decisions.FORMAT:
        raise ValueError(f"manifest of {man.get('vkey')} (format {man.get('format')}), gen.json says {vk}")
    vkb = hashlib.sha256(decisions.canonical(man["doc"])).digest()
    if vkb.hex()[:32] != vk:
        raise ValueError(f"the manifest's doc hashes to {vkb.hex()[:32]}")
    out = {}
    for bx, by, h in man["blocks"]:
        rel = f"{decisions.BLOCK_Z}/{bx}/{by}.{h}.{decisions.Store.EXT}"
        with open(os.path.join(gen, rel), "rb") as f:
            b = f.read()
        if sha256(b)[:decisions.HASH_HEX] != h:
            raise ValueError(f"{rel}: not the file its name holds")
        fast._ef.dec_verify_block(b, decisions.BLOCK_Z, bx, by, vkb, pubs)
        out[rel] = len(b)
    return out


def preflight(s3, work):
    """Before any upload: the CLI's conditional options, If-None-Match '*' answering 412 on an existing key and
    If-Match '"0000"' answering 412 (PLAN-v6 7.0). Exit 2 otherwise (an unknown answer fails closed)."""
    if not s3.supports_conditional():
        raise Stop(EXIT_USAGE, "preflight: the aws CLI does not list --if-match / --if-none-match for s3api put-object "
                               "(or could not be asked): nothing uploaded")
    probe = os.path.join(work, ".cas-probe")
    with open(probe, "wb") as fh:
        fh.write(b"bnge cas probe\n")
    try:
        r = s3.put(PROBE_KEY, probe, MANIFEST_CACHE)
        if r == "ok":                       # (the first time ever: it is there now, the repeat must 412)
            r = s3.put(PROBE_KEY, probe, MANIFEST_CACHE)
        if r != "412":
            raise Stop(EXIT_USAGE, f"preflight: put-object --if-none-match '*' on an existing key answered {r}, not "
                                   f"412: the remote does not honour conditions; nothing uploaded")
        r = s3.put(PROBE_KEY, probe, MANIFEST_CACHE, if_match='"0000"')
        if r != "412":
            raise Stop(EXIT_USAGE, f"preflight: put-object --if-match '\"0000\"' answered {r}, not 412: the remote "
                                   f"does not honour If-Match; nothing uploaded")
    finally:
        os.remove(probe)


def public_get(url):
    """(status, body) of a GET of the public URL; an exception on a transport error."""
    req = urllib.request.Request(url, headers={"User-Agent": "bnge-decisions-builder"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def public_check(vk, sha):
    """The public URL once, classified (PLAN-v6 7.7): correct 200 | 404 (edge-cached) | stale 200 | transport error.
    Only a correct 200 allows the cdn.json flip; publish exits 0 either way."""
    url = f"{PUBLIC_BASE}/{dprefix(vk)}/manifest.bngm"
    try:
        status, body = public_get(url)
    except Exception as e:      # noqa: BLE001  (any transport failure is one outcome)
        print(f"public check {url}: transport error ({type(e).__name__}: {e}); do not flip cdn.json yet", flush=True)
        return "transport"
    if status == 200 and sha256(body) == sha:
        print(f"public check {url}: correct 200: cdn.json flip allowed", flush=True)
        return "correct"
    if status == 404:
        print(f"public check {url}: 404 (edge-cached): purge needed [GO]; do not flip cdn.json yet", flush=True)
        return "404"
    if status == 200:
        print(f"public check {url}: stale 200 (an older manifest); do not flip cdn.json yet", flush=True)
        return "stale"
    print(f"public check {url}: transport error (HTTP {status}); do not flip cdn.json yet", flush=True)
    return "transport"


def ensure_blocks(s3, gen, prefix, blocks):
    """Every block of the generation in the remote with its size; missing ones synced once, then listed again."""
    def missing():
        have = s3.list(f"{prefix}/12/")
        return sorted(rel for rel, n in blocks.items() if have.get(f"{prefix}/{rel}") != n)
    miss = missing()
    if miss:
        s3.sync_blocks(os.path.join(gen, "12"), f"{prefix}/12")
        miss = missing()
    if miss:
        raise Stop(EXIT_PUBLISH, f"{len(miss)} blocks not in the remote with their size (e.g. {miss[0]}): manifest "
                                 f"not put")


def checked(gen, gj):
    """The generation's client-check passed (build_decisions.record_check: gen/<vkey>/.checked/<gen_id>.json holds its
    gen_id, manifest and taken.json hashes). ValueError otherwise (P2-B: a failed or killed check is no record)."""
    name = os.path.basename(gen)
    try:
        with open(os.path.join(os.path.dirname(gen), ".checked", name + ".json"), "rb") as fh:
            rec = json.loads(fh.read())
        with open(os.path.join(gen, "taken.json"), "rb") as fh:
            tsha = sha256(fh.read())
    except (OSError, ValueError) as e:
        raise ValueError(f"not client-checked ({e}): build --run RUN runs its client-check")
    want = {"gen_id": name, "manifest_sha256": gj.get("manifest_sha256"), "taken_sha256": tsha}
    if not isinstance(rec, dict) or gj.get("gen_id") != name or gj.get("taken_sha256") != tsha or \
            any(rec.get(k) != v for k, v in want.items()):
        raise ValueError("its client-check record is not of this generation: build --run RUN runs its client-check")
    jobs = (gj.get("counts") or {}).get("jobs")
    # (Codex impl r2 P3: every job checked as many keys as assemble counted it took)
    if not isinstance(jobs, dict) or not all(isinstance(v, dict) for v in jobs.values()) or \
            rec.get("checked") != {jid: v.get("taken") for jid, v in jobs.items()}:
        raise ValueError("its client-check record's per-job counts are not gen.json's: build --run RUN runs its "
                         "client-check")


def publish(c, a, gen):
    gen = os.path.abspath(gen)
    gj = read_json(os.path.join(gen, "gen.json"), EXIT_USAGE, f"{gen}/gen.json")
    vk, gsha, psha = gj.get("vkey"), gj.get("manifest_sha256"), gj.get("parent_manifest_sha256")
    mpath = os.path.join(gen, "manifest.bngm")
    try:
        with open(mpath, "rb") as fh:
            mb = fh.read()
        if sha256(mb) != gsha:
            raise ValueError("its manifest's sha256 is not gen.json's")
        checked(gen, gj)
        blocks = check_gen(gen, vk, pubkeys(c))
    except (OSError, ValueError) as e:
        raise Stop(EXIT_FAILED, f"generation {gen}: {e}: not published")
    s3 = s3_for(c)
    guard(c, a)
    preflight(s3, c.root)
    prefix = dprefix(vk)
    mkey = f"{prefix}/manifest.bngm"
    t0 = time.time()
    try:
        got = s3.get(mkey)
        rsha = sha256(got[0]) if got else None
        if rsha == gsha:
            print(f"{vk}: generation {gj.get('gen_id')} already live; checking its blocks", flush=True)
            ensure_blocks(s3, gen, prefix, blocks)
            now = s3.get(mkey)              # (the final, authoritative read: another publish meanwhile -> 7)
            nsha = sha256(now[0]) if now else None
            if nsha != gsha:
                raise Stop(EXIT_PUBLISH, f"the remote manifest changed to {nsha and nsha[:16]} while the blocks were "
                                         f"checked: another publish; investigate")
            public_check(vk, gsha)
            return 0
        if rsha != psha:
            raise Stop(EXIT_PUBLISH, f"stale, re-assemble: the remote manifest is {rsha and rsha[:16]}, the "
                                     f"generation's parent {psha and psha[:16]}; nothing changed")
        ensure_blocks(s3, gen, prefix, blocks)
        etag = got[1] if got else None
        for i in range(PUT_TRIES):
            r = s3.put(mkey, mpath, MANIFEST_CACHE, if_match=etag)
            now = s3.get(mkey)              # (decided by reading: a lost answer, a 412 or an ok alike)
            nsha = sha256(now[0]) if now else None
            if nsha == gsha:
                break
            if r == "412":                  # (PLAN-v6 7.6: a 412 and G not live -> 7, never a put again)
                raise Stop(EXIT_PUBLISH, f"the manifest put answered 412 and the remote is {nsha and nsha[:16]} "
                                         f"(not this generation): another publish; build --run RUN, then publish")
            if nsha == psha:                # (not applied ("unknown"): the same conditional put again)
                print(f"{vk}: manifest put {i + 1} answered {r}, the remote is still the parent: again", flush=True)
                etag = now[1] if now else None
                continue
            raise Stop(EXIT_PUBLISH, f"the manifest put answered {r} and the remote is now {nsha and nsha[:16]} "
                                     f"(neither this generation nor its parent): another publish; not overwritten")
        else:
            raise Stop(EXIT_PUBLISH, f"the remote is still the parent after {PUT_TRIES} conditional puts: publish "
                                     f"again")
    except S3Error as e:
        raise Stop(EXIT_PUBLISH, f"outcome unknown ({e}): publish again (it reads the remote first)")
    print(f"published {vk}: generation {gj.get('gen_id')}, {len(blocks)} blocks ({sum(blocks.values()) / 1e6:.2f} "
          f"MB) in {time.time() - t0:.1f} s", flush=True)
    public_check(vk, gsha)
    return 0


# --- status ------------------------------------------------------------------------------------------------------------
def status(c, _a):
    """From the folders only (no network, no lock): free disk, cache, runs/ and gen/ sizes, per run jobs done / total,
    per vkey the newest generation with its findings and per-job / per-block counts."""
    print(f"commit {(commit() or '?')[:12]}; free {free_gb(c.root):.1f} GB; cache {du_gb(c.cache):.2f} GB; "
          f"runs/ {du_gb(c.runs):.2f} GB; gen/ {du_gb(c.gens):.2f} GB (never removed by code)")
    for n in sorted(os.listdir(c.runs)) if os.path.isdir(c.runs) else ():
        run = os.path.join(c.runs, n)
        try:
            with open(os.path.join(run, "inventory.json"), "rb") as fh:
                inv = json.loads(fh.read())
        except (OSError, ValueError):
            print(f"  run {n}: no inventory (not resumable)")
            continue
        jd = os.path.join(run, "jobs")
        done = len([x for x in os.listdir(jd) if not x.startswith(".")]) if os.path.isdir(jd) else 0
        td = os.path.join(run, "tmp")
        att = len(os.listdir(td)) if os.path.isdir(td) else 0
        print(f"  run {n}: {done}/{len(inv.get('jobs') or [])} jobs, {att} attempts, vkey {inv.get('expect_vkey')}")
    for vk in sorted(os.listdir(c.gens)) if os.path.isdir(c.gens) else ():
        gens = []
        for g in os.listdir(os.path.join(c.gens, vk)):
            if g.startswith("."):
                continue
            try:
                with open(os.path.join(c.gens, vk, g, "gen.json"), "rb") as fh:
                    gens.append((os.path.getmtime(os.path.join(c.gens, vk, g)), g, json.loads(fh.read())))
            except (OSError, ValueError):
                continue
        if not gens:
            continue
        _, g, gj = max(gens, key=lambda t: (t[0], t[1]))
        cn = gj.get("counts") or {}
        print(f"  gen/{vk}: {len(gens)} generations; newest {g} (run {gj.get('run_id')}, parent "
              f"{(gj.get('parent_manifest_sha256') or 'none')[:16]}): {cn.get('plans')} plans in {cn.get('blocks_n')} "
              f"blocks, {len(gj.get('findings') or [])} findings")
        for jid, v in sorted((cn.get("jobs") or {}).items()):
            print(f"    job {jid}: {json.dumps(v, sort_keys=True)}")
        for b, v in sorted((cn.get("blocks") or {}).items()):
            print(f"    block {b}: {json.dumps(v, sort_keys=True)}")
    return 0


# --- --product lidarz: the lidar road heights' own build / upload / prune-out ------------------------------------------
def lz_paths():
    return os.path.join(HOME_DIR, "cache"), os.path.join(HOME_DIR, "out"), os.path.join(HOME_DIR, "stats.jsonl")


def _mod():
    import importlib
    return importlib.import_module(PRODUCT[2])


def dfmt():
    return f"lz{_mod().FORMAT}"


def place_lines(path):
    out = []
    with open(path) as f:
        for ln in f:
            ln = ln.split("#", 1)[0].strip()
            if ln:
                out.append(ln)
    return out


def versions():
    root = os.path.join(lz_paths()[1], dfmt())
    if not os.path.isdir(root):
        return []
    return sorted(os.listdir(root), key=lambda v: os.path.getmtime(os.path.join(root, v)))


WARM = r"""
import sys
sys.path.insert(0, sys.argv[2])
import netfetch, railtags
f = netfetch.Fetcher()
got = {}
for name, cls, on in (("rails", railtags.RailTags, railtags.ON), ("lanes", railtags.LaneTags, railtags.LANES_ON),
                      ("stations", railtags.StationTags, railtags.STATIONS_ON)):
    if on:
        got[name] = cls(sys.argv[1], f).version()
print("weekly datasets:", got, flush=True)
sys.exit(0 if all(v is not None for v in got.values()) else 1)
"""


def warm(env):
    """The weekly datasets' manifests in the cache before any planning (2026-11-13). True when every one is known."""
    for _ in range(3):
        if subprocess.run([PY, "-c", WARM, lz_paths()[0], os.path.join(SRC, "server")], env=env,
                          cwd=HOME_DIR).returncode == 0:
            return True
        time.sleep(30)
    return False


def lz_build(a, made=None):
    """Each place line built in turn. made (a set) gets every version a place's stats show a block of (Codex tq557
    r2 P2-F: a place whose every cell failed contributes none)."""
    cache, out, stats = lz_paths()
    lines = place_lines(a.places_file)
    env = clean_env()           # (the decision builds' sanitiser: no R2_* / AWS_* name at all, P2-G)
    os.makedirs(cache, exist_ok=True)
    os.makedirs(out, exist_ok=True)
    if not warm(env):
        print("the weekly datasets' manifests (rails, lanes, stations) could not be had: not building", flush=True)
        return 4
    failed = 0
    for i, place in enumerate(lines, 1):
        f, c = free_gb(HOME_DIR), du_gb(cache)
        if f < a.min_free_gb or c > a.cache_cap_gb:
            print(f"disk guard / cache cap: {f:.1f} GB free, cache {c:.1f} GB: stopping before {place!r}", flush=True)
            return 3
        st_path = os.path.join(HOME_DIR, "work", f"stats_{int(time.time())}_{i}.json")
        os.makedirs(os.path.dirname(st_path), exist_ok=True)
        spec = place
        if place.startswith("block "):          # ("block X,Y": one z12 block, as @asked:FILE)
            x, y = (int(v) for v in place[6:].split(","))
            spec = os.path.join(HOME_DIR, "work", f"block_{x}_{y}.txt")
            with open(spec, "w") as fh:
                fh.write(f"{x},{y}\n")
            spec = "@asked:" + spec
        t0 = time.time()
        r = subprocess.run([PY, os.path.join(SRC, "tools", PRODUCT[0]), "build", "--places", spec,
                            "--km", str(a.km), "--cache", cache, "--out", out, "--key", KEY, "--procs",
                            str(a.procs), "--stats", st_path], env=env, cwd=HOME_DIR)
        if r.returncode != 0:
            failed += 1
            print(f"[{i}/{len(lines)}] {place}: build failed (exit {r.returncode}) after {time.time() - t0:.0f} s",
                  flush=True)
            continue
        try:
            with open(st_path) as fh:
                rows = json.load(fh)
        except (OSError, ValueError):
            rows = []
        with open(stats, "a") as fh:
            for row in rows:
                row = dict(row, line=place, commit=(commit() or "")[:12], at=time.strftime("%Y-%m-%dT%H:%M:%S"),
                           cache_gb=round(du_gb(cache), 2), product=PRODUCT[1])
                row.pop("per_cell", None)
                if made is not None and row.get("blocks") and row.get("lkey"):
                    made.add(row["lkey"])
                fh.write(json.dumps(row, sort_keys=True) + "\n")
                print(f"[{i}/{len(lines)}] {row.get('place')}: {row.get('cells')} cells, {row.get('records')} "
                      f"records, {len(row.get('blocks', {}))} blocks, {row.get('wall_s')} s wall, lkey "
                      f"{row.get('lkey')}", flush=True)
    return 1 if failed else 0


def lz_manifests():
    """{version folder: (mtime_ns, size, inode) of its manifest} (all: what this run's build wrote is what changed)."""
    out = {}
    root = os.path.join(lz_paths()[1], dfmt())
    for vk in versions():
        try:
            st = os.stat(os.path.join(root, vk, PRODUCT[4]))
        except OSError:
            continue
        out[vk] = (st.st_mtime_ns, st.st_size, st.st_ino)
    return out


def lz_check(vk):
    import decisions
    import fast
    root = os.path.join(lz_paths()[1], dfmt(), vk)
    with open(os.path.join(root, PRODUCT[4]), "rb") as f:
        man = json.loads(fast._ef.dec_open_manifest(f.read(), None, domain=PRODUCT[5]))
    if man.get("vkey") != vk or man.get("format") != _mod().FORMAT:
        raise SystemExit(f"manifest of {man.get('vkey')} (format {man.get('format')}) in folder {vk}")
    vkb = hashlib.sha256(decisions.canonical(man["doc"])).digest()
    if vkb.hex()[:32] != vk:
        raise SystemExit(f"{vk}: the manifest's doc hashes to {vkb.hex()[:32]}")
    n = size = 0
    for bx, by, h in man["blocks"]:
        rel = f"{decisions.BLOCK_Z}/{bx}/{by}.{h}.{PRODUCT[3]}"
        with open(os.path.join(root, rel), "rb") as f:
            b = f.read()
        if hashlib.sha256(b).hexdigest()[:decisions.HASH_HEX] != h:
            raise SystemExit(f"{rel}: not the file its name holds")
        fast._ef.dec_verify_block(b, decisions.BLOCK_Z, bx, by, vkb, None, domain=PRODUCT[5])
        n += 1
        size += len(b)
    return n, size


def lz_upload(a, vks=None):
    env = creds()
    if env is None:
        print("R2 credentials missing (run through the unit's EnvironmentFile)", flush=True)
        return 2
    bucket = env.get("R2_BUCKET") or "bnge-tiles"
    vks = vks or ([a.vkey] if getattr(a, "vkey", None) else versions()[-1:])
    if not vks:
        print("nothing built", flush=True)
        return 1
    ep = ["--endpoint-url", env["R2_ENDPOINT"], "--only-show-errors"]
    for vk in vks:
        n, size = lz_check(vk)
        root = os.path.join(lz_paths()[1], dfmt(), vk)
        dst = f"s3://{bucket}/{PRODUCT[1]}/{dfmt()}/{vk}"
        try:        # (output captured and redacted: the aws CLI's errors name the endpoint, P2-G)
            r = run_cmd([AWS, "s3", "sync"] + ep + [os.path.join(root, "12"), f"{dst}/12", "--exclude", "*",
                                                    "--include", f"*.{PRODUCT[3]}", "--content-type", CTYPE,
                                                    "--cache-control", BLOCK_CACHE], env, timeout=None)
        except (OSError, subprocess.SubprocessError) as e:
            r = subprocess.CompletedProcess([], -1, "", f"{type(e).__name__}: {e}")
        if r.returncode != 0:
            print(f"{vk}: block upload failed (exit {r.returncode}): {redact(r.stderr, env).strip()[:300]}; manifest "
                  f"not uploaded", flush=True)
            return 1
        try:
            r = run_cmd([AWS, "s3", "cp"] + ep + [os.path.join(root, PRODUCT[4]), f"{dst}/{PRODUCT[4]}",
                                                  "--content-type", CTYPE, "--cache-control", MANIFEST_CACHE], env,
                        timeout=None)
        except (OSError, subprocess.SubprocessError) as e:
            r = subprocess.CompletedProcess([], -1, "", f"{type(e).__name__}: {e}")
        if r.returncode != 0:
            print(f"{vk}: manifest upload failed (exit {r.returncode}): {redact(r.stderr, env).strip()[:300]}",
                  flush=True)
            return 1
        print(f"uploaded {vk}: manifest of {n} blocks ({size / 1e6:.2f} MB) to {dst}/", flush=True)
    return 0


def lz_status(_a):
    cache, out, _ = lz_paths()
    print(f"commit {(commit() or '?')[:12]}; free {free_gb(HOME_DIR):.1f} GB; cache {du_gb(cache):.2f} GB")
    for vk in versions():
        print(f"  {vk}: {du_gb(os.path.join(out, dfmt(), vk)) * 1e3:.1f} MB")
    return 0


def lz_prune_out(a):
    """Other version folders of ./out removed here; this version's retired block files older than the grace period
    removed here. Nothing remote (the remote keeps every file: no remote removal, the user's decision)."""
    out = lz_paths()[1]
    for vk in versions():
        if vk != a.keep:
            shutil.rmtree(os.path.join(out, dfmt(), vk))
            print(f"removed out/{dfmt()}/{vk} (here only)")
    root = os.path.join(out, dfmt(), a.keep)
    path = os.path.join(root, "retired.json")
    try:
        with open(path) as f:
            ret = json.load(f)
    except (OSError, ValueError):
        return 0
    keep = {}
    for rel, t in ret.items():
        if time.time() - t < a.grace_days * 86400:
            keep[rel] = t
            continue
        try:
            os.remove(os.path.join(root, rel))
        except OSError:
            pass
        print(f"retired {rel} removed (here only)")
    with open(path + ".tmp", "w") as f:
        json.dump(keep, f, sort_keys=True)
    os.replace(path + ".tmp", path)
    return 0


def main_lidarz(a):
    if a.cmd in ("build", "all"):
        if not a.places_file:
            print("--product lidarz build / all needs --places-file", flush=True)
            return 2
        if a.cmd == "build":
            return lz_build(a)
        before = lz_manifests()
        made = set()
        rc = lz_build(a, made)
        after = lz_manifests()
        # (a version this run wrote AND contributed a block to: a failed warm-up, guard stop or build, or one whose
        # every cell failed, never publishes an older local manifest, P2-F)
        built = [vk for vk in after if after[vk] != before.get(vk) and vk in made]
        if not built:
            print(f"nothing new built (exit {rc}): no upload", flush=True)
            return rc or 1
        return lz_upload(a, built) or rc
    if a.cmd == "upload":
        return lz_upload(a)
    if a.cmd == "prune-out":
        return lz_prune_out(a)
    print(f"{a.cmd}: not a --product lidarz command", flush=True)
    return 2


# --- main --------------------------------------------------------------------------------------------------------------
def _guards(p):
    p.add_argument("--min-free-gb", type=float, default=20.0)
    p.add_argument("--cache-cap-gb", type=float, default=15.0)


def parse(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--product", choices=sorted(PRODUCTS), default="dec",
                    help="dec: the decision archives (default); lidarz: the lidar road heights")
    ap.add_argument("--scratch", metavar="DIR", help="everything under DIR, its test.key; never a remote")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("probe")
    p.add_argument("--config", required=True)
    for name in ("build", "all"):
        p = sub.add_parser(name)
        p.add_argument("--config", help="a release config (a new run)")
        if name == "build":
            p.add_argument("--run", help="resume this run folder")
        p.add_argument("--accept", help="reviewed findings (JSON) for assemble")
        p.add_argument("--parent", help="--scratch only: the parent generation's folder, or none")
        p.add_argument("--places-file", help="--product lidarz only")
        p.add_argument("--procs", type=int, default=4, help="--product lidarz only (the decision archives: config)")
        p.add_argument("--km", type=float, default=6.0, help="--product lidarz only (the decision archives: config)")
        _guards(p)
    p = sub.add_parser("ondemand")
    p.add_argument("--asked", required=True, help='asked blocks, "vkey,x,y" a line')
    p.add_argument("--vkey", required=True, help="the vkey being served (other asked vkeys are rejected)")
    p.add_argument("--accept")
    p.add_argument("--parent", help="--scratch only: the published generation's folder")
    _guards(p)
    p = sub.add_parser("publish")
    p.add_argument("--gen", required=True)
    _guards(p)
    sub.add_parser("status")
    p = sub.add_parser("upload", help="--product lidarz only")
    p.add_argument("--vkey")
    p = sub.add_parser("prune-out", help="--product lidarz only (local files only)")
    p.add_argument("--keep", required=True)
    p.add_argument("--grace-days", type=float, default=GRACE_DAYS)
    return ap.parse_args(argv)


def main(argv=None):
    global PRODUCT
    a = parse(argv)
    PRODUCT = PRODUCTS[a.product]
    c = Ctx(a.scratch)
    try:
        if a.product == "lidarz":
            if a.scratch:
                raise Stop(EXIT_USAGE, "--scratch is for the decision archives")
            if a.cmd == "status":
                return lz_status(a)
            c.lock()
            return main_lidarz(a)
        if a.cmd == "status":
            return status(c, a)
        if a.cmd in ("upload", "prune-out"):
            raise Stop(EXIT_USAGE, f"{a.cmd} is --product lidarz only (the decision archives: publish --gen DIR; "
                                   f"nothing remote is ever removed)")
        if a.cmd in ("build", "all") and a.places_file:
            raise Stop(EXIT_USAGE, "--places-file is --product lidarz only: the decision archives take --config F "
                                   "(its places_file)")
        if a.cmd == "all" and not a.config:
            raise Stop(EXIT_USAGE, "all needs --config F")
        if a.cmd == "all" and c.scratch:
            raise Stop(EXIT_USAGE, "scratch mode has no remote: use build")
        if a.cmd == "ondemand" and a.parent is not None and not c.scratch:
            raise Stop(EXIT_USAGE, "--parent is for --scratch only")
        c.lock()
        if a.cmd == "probe":
            rc, _ = tool(c, ["probe", "--config", os.path.abspath(a.config), "--cache", c.cache], child_env(c))
            return rc
        if a.cmd == "build":
            build(c, a)
            return 0
        if a.cmd == "ondemand":
            ondemand(c, a)
            return 0
        if a.cmd == "publish":
            return publish(c, a, a.gen)
        if a.cmd == "all":
            a.run = None
            return publish(c, a, build(c, a))
        raise Stop(EXIT_USAGE, f"unknown command {a.cmd}")
    except Stop as e:
        print(f"{a.cmd}: {e}\n  next: {RECOVERY.get(e.code, '')}", file=sys.stderr, flush=True)
        return e.code
    finally:
        c.unlock()


if __name__ == "__main__":
    sys.exit(main())
