"""hosting/decisions-builder/run.py (tq557 PLAN-v6 6, 7): runs with an atomic inventory, never-reused attempt folders,
resume from the run folder only, the disk guard, the parent choice, and the publish step: a conditional manifest put
after a preflight of both CAS probes, read back before it counts, never an unconditional manifest put, never a remote
delete. The aws CLI is a fake over a dict with ETags and conditions; no test touches a network or R2."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE.parents[2] / "tools"))

import importlib.util  # noqa: E402

import build_decisions as bd  # noqa: E402
import decisions  # noqa: E402
import fast  # noqa: E402
import test_build_decisions as tbd  # noqa: E402
from test_build_decisions import BX, BY, HAVE_RULE2, SRC, AssembleBase  # noqa: E402
from test_decisions import SEED  # noqa: E402

_spec = importlib.util.spec_from_file_location("bnge_dec_run", HERE.parents[2] / "hosting" / "decisions-builder" /
                                               "run.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)
REAL_TOOL = R.tool     # (RunBase puts FakeTool there; the integration test runs the real one)

PUB = fast._ef.dec_public_key(SEED)
CFG = tbd.EnvTest.CFG
CREDS = {"R2_ACCOUNT_ID": "acct", "R2_ACCESS_KEY_ID": "id", "R2_SECRET_ACCESS_KEY": "secret"}
HELP = "PUT-OBJECT()\n  [--if-match <value>]\n  [--if-none-match <value>]\n  [--cache-control <value>]\n"
P412 = "An error occurred (PreconditionFailed) when calling the PutObject operation: At least one of the " \
       "pre-conditions you specified did not hold"


def _opts(args):
    """{--flag: value} and [positional] of a command line (the boolean flags take no value)."""
    o, pos, i = {}, [], 0
    while i < len(args):
        t = args[i]
        if t in ("--only-show-errors", "--size-only"):
            o[t] = True
            i += 1
        elif t.startswith("--"):
            o[t] = args[i + 1]
            i += 2
        else:
            pos.append(t)
            i += 1
    return o, pos


class FakeAws:
    """The aws CLI over a dict: s3api put-object (If-Match / If-None-Match honoured unless switched off), get-object,
    list-objects-v2, put-object help, and s3 sync. Every command line is kept."""

    def __init__(self):
        self.objs, self.cmds = {}, []
        self.honour_none = self.honour_match = True
        self.help = HELP
        self.lose = []          # per manifest put: "apply" / "drop" / ("other", bytes), then a lost response

    @staticmethod
    def etag(body):
        return '"' + hashlib.md5(body).hexdigest() + '"'

    def store(self, key, body, **meta):
        self.objs[key] = (body, self.etag(body), meta)

    def __call__(self, cmd, env):
        self.cmds.append(list(cmd))
        assert cmd[0] == R.AWS, cmd
        if cmd[1:] == ["s3api", "put-object", "help"]:
            return subprocess.CompletedProcess(cmd, 0, self.help, "")
        o, pos = _opts(cmd[3:] if cmd[1] == "s3api" else cmd[3:])
        if cmd[1] == "s3api" and cmd[2] == "put-object":
            key, body = o["--key"], Path(o["--body"]).read_bytes()
            cur = self.objs.get(key)
            if "--if-none-match" in o and self.honour_none and cur is not None:
                return subprocess.CompletedProcess(cmd, 254, "", P412)
            if "--if-match" in o and self.honour_match and (cur is None or cur[1] != o["--if-match"]):
                return subprocess.CompletedProcess(cmd, 254, "", P412)
            loss = self.lose.pop(0) if key.endswith("manifest.bngm") and self.lose else None
            if loss is None or loss == "apply":
                self.store(key, body, cache=o.get("--cache-control"), ctype=o.get("--content-type"))
            elif isinstance(loss, tuple):
                self.store(key, loss[1], cache="no-cache")
            if loss is not None:
                return subprocess.CompletedProcess(cmd, 255, "", "Connection was closed before we received a "
                                                                 "valid response from endpoint URL")
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"ETag": self.objs[key][1]}), "")
        if cmd[1] == "s3api" and cmd[2] == "get-object":
            cur = self.objs.get(o["--key"])
            if cur is None:
                return subprocess.CompletedProcess(cmd, 254, "", "An error occurred (NoSuchKey) when calling the "
                                                                 "GetObject operation: The specified key does not "
                                                                 "exist.")
            Path(pos[-1]).write_bytes(cur[0])
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"ETag": cur[1], "ContentLength": len(cur[0])}),
                                               "")
        if cmd[1] == "s3api" and cmd[2] == "list-objects-v2":
            got = [{"Key": k, "Size": len(v[0])} for k, v in sorted(self.objs.items())
                   if k.startswith(o["--prefix"])]
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"Contents": got}) if got else "", "")
        if cmd[1] == "s3" and cmd[2] == "sync":
            src, dst = pos
            bucket_prefix = dst[len("s3://"):].split("/", 1)[1]
            for p in Path(src).rglob("*"):
                if p.is_file() and p.name.endswith("." + o["--include"].split(".")[-1]):
                    key = f"{bucket_prefix}/{p.relative_to(src).as_posix()}"
                    if key not in self.objs or len(self.objs[key][0]) != p.stat().st_size:
                        self.store(key, p.read_bytes(), cache=o.get("--cache-control"))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(f"unexpected aws command {cmd}")

    def puts(self):
        return [c for c in self.cmds if c[1:3] == ["s3api", "put-object"] and c[3:] != ["help"]]


class FakeTool:
    """build_decisions.py's commands as run.py calls them: pins / expand / job write what the real ones write (the
    job's blocks by AssembleBase.make_job, signed with SEED), assemble and client-check are the real functions."""

    def __init__(self, t):
        self.t, self.calls, self.fail, self.checked = t, [], {}, []
        self.cc_rc = None

    @staticmethod
    def cip_of(run):
        """The pins' CIP of a run's config, as the pin step records it (its data builds: none in these runs)."""
        cip = json.loads(Path(run, "config.json").read_text())["cip"]
        return dict(cip, data_builds={}) if cip["mode"] == "on" else {"mode": "off"}

    def __call__(self, c, args, env):
        self.calls.append((list(args), dict(env)))
        o, _ = _opts(args[1:])
        cmd = args[0]
        if cmd == "pins":
            sess = os.path.join(self.t.dir, "session")
            os.makedirs(sess, exist_ok=True)
            cfg = json.loads(Path(o["--run"], "config.json").read_text())
            bd.write_atomic(os.path.join(o["--run"], "pins.json"), bd.canonical(self.t.pins_doc(cfg, sess)))
            return 0, ""
        if cmd == "expand":
            run = o["--run"]
            lines = Path(run, "places.txt").read_text().splitlines()
            inv = {"run_id": os.path.basename(run), "created": "2026-12-17T00:00:00Z", "commit": o.get("--commit"),
                   "native": R.native(), "expect_vkey": self.t.vk, "base_manifest_sha256": o.get("--base"),
                   "fingerprint": json.loads(Path(run, "pins.json").read_text())["fingerprint"],
                   "jobs": bd.expand(lines, 6.0)}
            bd.write_atomic(os.path.join(run, "inventory.json"), bd.canonical(inv))
            return 0, ""
        if cmd == "job":
            jid, out = o["--job-id"], o["--out"]
            assert os.path.isdir(out) and not os.listdir(out), "a new, empty attempt folder"
            seq = self.fail.get(jid)
            if seq:
                rc = seq.pop(0)
                if rc:
                    Path(out, "partial").write_text("x")
                    return rc, ""
            inv = json.loads(Path(o["--run"], "inventory.json").read_text())
            job = next(j for j in inv["jobs"] if j["job_id"] == jid)
            os.rmdir(out)
            self.t.make_job(out, jid, hashlib.sha256(bd.canonical(job["cells"])).hexdigest(),
                            {tuple(c): b"npz" for c in job["cells"]}, fp=inv["fingerprint"])
            d = json.loads(Path(out, "job.json").read_text())
            d["attempt"] = os.path.basename(out)
            Path(out, "job.json").write_bytes(bd.canonical(d))
            Path(out, "wit").mkdir()
            return 0, ""
        if cmd == "assemble":
            buf = io.StringIO()
            with mock.patch.object(bd, "release_env"), mock.patch.object(bd, "verify_pins"), \
                    contextlib.redirect_stdout(buf), \
                    contextlib.redirect_stderr(io.StringIO()):
                rc = bd.main(list(args))
            return rc, buf.getvalue()
        if cmd == "client-check":
            if self.cc_rc is not None:
                return self.cc_rc, ""
            run = o["--run"]
            with mock.patch.dict(os.environ, {"BNGE_DECISIONS_PUBKEY": env["BNGE_DECISIONS_PUBKEY"]}):
                try:
                    got = bd.client_check(run, o["--gen"], os.path.join(run, "tmp", f"cc.{uuid.uuid4().hex}"),
                                          sources=SRC)
                except bd.JobFailed:
                    return 5, ""
            bd.record_check(o["--gen"], got)
            self.checked.append(got)
            return 0, json.dumps({"checked": got}) + "\n"
        if cmd == "probe":
            return 0, ""
        raise AssertionError(f"unexpected tool command {args}")

    def of(self, cmd):
        return [(a, e) for a, e in self.calls if a[0] == cmd]


@unittest.skipUnless(HAVE_RULE2, "earthfast slice rule 2 not built")
class RunBase(AssembleBase):
    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.dir, "home")
        self.scr = os.path.join(self.dir, "scr")
        for d in (self.home, self.scr):
            os.makedirs(d)
        Path(self.scr, "test.key").write_text(SEED.hex())
        self.tool = FakeTool(self)
        self.aws = FakeAws()
        self.public = []
        for name, val in (("HOME_DIR", self.home), ("KEY", os.path.join(self.scr, "test.key")), ("AWS", "/nonexistent/aws"), ("tool", self.tool),
                          ("run_cmd", self.aws), ("commit", lambda: "c" * 40), ("public_get", self.fake_public),
                          ("free_gb", lambda p: 500.0), ("du_gb", lambda p: 0.0)):
            p = mock.patch.object(R, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.cfg = os.path.join(self.dir, "release.json")
        self.places = os.path.join(self.dir, "places.txt")
        Path(self.places).write_text(f"block {BX},{BY}\n")
        Path(self.cfg).write_text(json.dumps(dict(CFG, expect_vkey=self.vk, places_file=self.places)))

    def fake_public(self, url):
        if not self.public:
            raise AssertionError("public URL read not expected")
        r = self.public[0]
        if isinstance(r, Exception):
            raise r
        return r

    def main(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = R.main(list(argv))
        self.out = out.getvalue() + err.getvalue()
        return rc

    def scratch(self, *argv):
        return self.main("--scratch", self.scr, *argv)

    def runs(self, root=None):
        d = os.path.join(root or self.scr, "runs")
        return sorted(os.path.join(d, n) for n in os.listdir(d)) if os.path.isdir(d) else []

    def gens_of(self, root=None):
        d = os.path.join(root or self.scr, "gen", self.vk)
        return sorted(n for n in os.listdir(d) if not n.startswith(".")) if os.path.isdir(d) else []


# --- runs, attempts, resume (6.2, 1.7, 1.9) ----------------------------------------------------------------------------
class RunTest(RunBase):
    def test_new_run_builds_a_generation(self):
        self.assertEqual(self.scratch("build", "--config", self.cfg), 0, self.out)
        (run,) = self.runs()
        for name in ("config.json", "places.txt", "pins.json", "inventory.json", "run.json"):
            self.assertTrue(os.path.isfile(os.path.join(run, name)), name)
        self.assertEqual(Path(run, "config.json").read_bytes(), Path(self.cfg).read_bytes(), "the config's bytes")
        self.assertEqual(Path(run, "places.txt").read_bytes(), Path(self.places).read_bytes())
        self.assertEqual(len(self.gens_of()), 1)
        (jid,) = os.listdir(os.path.join(run, "jobs"))
        self.assertEqual(sorted(os.listdir(os.path.join(run, "jobs", jid))), ["12", "job.json"],
                         "a committed job holds its job.json and blocks only")

    def test_commit_never_hashes_the_wrappers_switches(self):
        # (P1-C: run.py runs under the operator's shell, not the release's player switches; commit_job checks the
        # vkey of the job's own vkey_doc, never decisions.vkey() in the wrapper. Only commit_job sees other switches)
        import revisit
        orig = R.commit_job

        def other_switches(*a, **k):
            with mock.patch.object(revisit, "plans_switches_key", return_value="0" * 40):
                self.assertNotEqual(decisions.vkey(tbd.VERSIONS)[0], self.vk, "the wrapper's own vkey differs")
                return orig(*a, **k)
        with mock.patch.object(R, "commit_job", other_switches):
            self.assertEqual(self.scratch("build", "--config", self.cfg), 0, self.out)
        (run,) = self.runs()
        self.assertEqual(len(os.listdir(os.path.join(run, "jobs"))), 1)
        self.assertEqual(len(self.gens_of()), 1)

    def test_commit_job_rejects_a_doc_not_its_vkey_or_versions(self):
        orig = R.commit_job
        bad = {"doc": lambda d: dict(d, vkey_doc=dict(d["vkey_doc"], switches="0" * 40)),
               "versions": lambda d: dict(d, vkey_doc=dict(d["vkey_doc"], versions=dict(
                   d["vkey_doc"]["versions"], pipeline=999))),
               "missing": lambda d: {k: v for k, v in d.items() if k != "vkey_doc"}}
        for name, f in bad.items():
            def tamper(c, run, inv, job, att, f=f):
                p = Path(att, "job.json")
                p.write_bytes(bd.canonical(f(json.loads(p.read_text()))))
                return orig(c, run, inv, job, att)
            with mock.patch.object(R, "commit_job", tamper):
                self.assertEqual(self.scratch("build", "--config", self.cfg), 5, name)
            run = self.runs()[-1]
            self.assertFalse(os.path.isdir(os.path.join(run, "jobs")) and os.listdir(os.path.join(run, "jobs")),
                             name)

    def test_attempt_folder_never_reused(self):
        self.tool.fail = {bd.expand([f"block {BX},{BY}"], 6)[0]["job_id"]: [5]}
        self.assertEqual(self.scratch("build", "--config", self.cfg), 5, self.out)
        (run,) = self.runs()
        first = os.listdir(os.path.join(run, "tmp"))
        self.assertEqual(len(first), 1)
        self.assertEqual(self.scratch("build", "--run", run), 0, self.out)
        att = [a for a, _ in self.tool.of("job")]
        outs = [a[a.index("--out") + 1] for a in att]
        self.assertEqual(len(set(outs)), 2, "a new attempt name every time")
        self.assertTrue(Path(run, "tmp", first[0], "partial").exists(), "the old attempt is left untouched")
        jd = os.path.join(run, "jobs", os.listdir(os.path.join(run, "jobs"))[0])
        self.assertEqual(json.loads(Path(jd, "job.json").read_text())["attempt"], os.path.basename(outs[1]))

    def two_jobs(self):
        Path(self.places).write_text(f"block {BX},{BY}\nblock {BX + 1},{BY}\n")
        return [j["job_id"] for j in bd.expand(Path(self.places).read_text().splitlines(), 6)]

    def test_resume_runs_only_missing_jobs(self):
        a, b = self.two_jobs()
        self.tool.fail = {b: [5]}
        self.assertEqual(self.scratch("build", "--config", self.cfg), 5, self.out)
        self.assertEqual(self.gens_of(), [], "no generation while a job failed")
        (run,) = self.runs()
        self.assertEqual(sorted(os.listdir(os.path.join(run, "jobs"))), [a])
        self.tool.calls.clear()
        self.assertEqual(self.scratch("build", "--run", run), 0, self.out)
        self.assertEqual([x[x.index("--job-id") + 1] for x, _ in self.tool.of("job")], [b])
        self.assertEqual(self.tool.of("pins") + self.tool.of("expand"), [], "a resume makes no pins and no inventory")
        self.assertEqual(sorted(self.tool.checked[-1]), [a, b], "client-check counts per job")
        self.assertTrue(all(v > 0 for v in self.tool.checked[-1].values()))

    def test_job_exit_6_stops_the_run(self):
        a, b = self.two_jobs()
        self.tool.fail = {a: [6]}
        self.assertEqual(self.scratch("build", "--config", self.cfg), 6, self.out)
        self.assertEqual(len(self.tool.of("job")), 1, "drift: no further job")

    def test_bad_job_json_not_committed(self):
        real = self.tool.__call__

        def bad(c, args, env):
            rc, out = real(c, args, env)
            if args[0] == "job":
                o, _ = _opts(args[1:])
                d = json.loads(Path(o["--out"], "job.json").read_text())
                d["fingerprint"] = "0" * 64
                Path(o["--out"], "job.json").write_bytes(bd.canonical(d))
            return rc, out
        with mock.patch.object(R, "tool", bad):
            self.assertEqual(self.scratch("build", "--config", self.cfg), 5, self.out)
        (run,) = self.runs()
        jd = os.path.join(run, "jobs")
        self.assertEqual([n for n in (os.listdir(jd) if os.path.isdir(jd) else []) if not n.startswith(".")], [],
                         "exit 0 with a wrong job.json is not committed")

    def test_resume_reads_no_outside_file(self):
        a, b = self.two_jobs()
        self.tool.fail = {b: [5]}
        self.assertEqual(self.scratch("build", "--config", self.cfg), 5)
        (run,) = self.runs()
        os.remove(self.cfg)
        os.remove(self.places)
        opened = []
        real_open = open

        def spy(path, *a, **k):
            opened.append(os.path.abspath(path))
            return real_open(path, *a, **k)
        with mock.patch.object(R, "open", spy, create=True):
            self.assertEqual(self.scratch("build", "--run", run), 0, self.out)
        allowed = (run + os.sep, os.path.join(self.scr, "gen") + os.sep, os.path.join(self.scr, "test.key"))
        self.assertTrue(opened)
        self.assertEqual([p for p in opened if not p.startswith(allowed)], [], "only the run folder (and gen/, key)")

    def test_pins_one_session(self):
        a, b = self.two_jobs()
        self.tool.fail = {b: [5]}
        self.scratch("build", "--config", self.cfg)
        (run,) = self.runs()
        self.scratch("build", "--run", run)
        sess = json.loads(Path(run, "pins.json").read_text())["session"]
        self.assertEqual(len(self.tool.of("pins")), 1)
        for cmd in ("job", "assemble", "client-check"):
            envs = [e for _, e in self.tool.of(cmd)]
            self.assertTrue(envs, cmd)
            self.assertTrue(all(e.get("BNGE_PAGES_SESSION") == sess for e in envs), cmd)
        for args, env in self.tool.of("job"):
            self.assertEqual(env["BNGE_JOIN_WITNESS"], args[args.index("--out") + 1])
        self.assertNotIn("BNGE_PAGES_SESSION", self.tool.of("pins")[0][1], "pins seeds its own session")

    def test_child_env_has_no_r2_names(self):
        self.main("--scratch", self.scr, "build", "--config", self.cfg, env=dict(CREDS, AWS_ACCESS_KEY_ID="x"))
        for _, env in self.tool.calls:
            self.assertFalse([k for k in env if k.startswith(("R2_", "AWS_"))])

    def test_inventory_kill_before_rename_not_resumable(self):
        self.tool.fail = {bd.expand([f"block {BX},{BY}"], 6)[0]["job_id"]: [5]}
        self.scratch("build", "--config", self.cfg)
        (run,) = self.runs()
        inv = Path(run, "inventory.json")
        body = inv.read_bytes()
        inv.rename(Path(run, "inventory.json.tmp-123"))
        self.tool.calls.clear()
        self.assertEqual(self.scratch("build", "--run", run), 2, self.out)
        self.assertIn("new run", self.out)
        Path(run, "inventory.json").write_bytes(body[: len(body) // 2])
        self.assertEqual(self.scratch("build", "--run", run), 2, "a truncated inventory is not read")
        self.assertEqual(self.tool.calls, [], "nothing run")

    def test_resume_refuses_other_commit(self):
        self.tool.fail = {bd.expand([f"block {BX},{BY}"], 6)[0]["job_id"]: [5]}
        self.scratch("build", "--config", self.cfg)
        (run,) = self.runs()
        with mock.patch.object(R, "commit", lambda: "d" * 40):
            self.assertEqual(self.scratch("build", "--run", run), 6, self.out)
        with mock.patch.object(R, "native", lambda: 1):
            self.assertEqual(self.scratch("build", "--run", run), 6, self.out)

    def test_disk_guard_before_attempt_and_assemble(self):
        jid = bd.expand([f"block {BX},{BY}"], 6)[0]["job_id"]
        self.tool.fail = {jid: [5]}
        self.scratch("build", "--config", self.cfg)
        (run,) = self.runs()
        before = os.listdir(os.path.join(run, "tmp"))
        with mock.patch.object(R, "free_gb", lambda p: 1.0):
            self.assertEqual(self.scratch("build", "--run", run), 5, self.out)
        self.assertIn("disk guard", self.out)
        self.assertEqual(os.listdir(os.path.join(run, "tmp")), before, "no attempt folder made")

        def low_once_jobs_done(p):
            jd = os.path.join(run, "jobs")
            return 1.0 if os.path.isdir(jd) and os.listdir(jd) else 500.0
        with mock.patch.object(R, "free_gb", low_once_jobs_done):
            self.assertEqual(self.scratch("build", "--run", run), 5, self.out)
        self.assertEqual(self.tool.of("assemble"), [])
        self.assertEqual(self.gens_of(), [])
        with mock.patch.object(R, "du_gb", lambda p: 99.0):
            self.assertEqual(self.scratch("build", "--run", run), 5, "the cache cap")
        self.assertEqual(self.scratch("build", "--run", run), 0, self.out)

    def test_generation_fsynced_before_rename(self):
        ev = []
        real_ws, real_fd, real_rename = bd._write_synced, bd._fsync_dir, os.rename

        def ws(path, body):
            ev.append(("file", path))
            return real_ws(path, body)

        def fd(d):
            ev.append(("dir", d))
            return real_fd(d)

        def rn(a, b):
            ev.append(("rename", a, b))
            return real_rename(a, b)
        with mock.patch.object(bd, "_write_synced", ws), mock.patch.object(bd, "_fsync_dir", fd), \
                mock.patch.object(bd.os, "rename", rn):
            self.assertEqual(self.scratch("build", "--config", self.cfg), 0, self.out)
        (i,) = [n for n, e in enumerate(ev) if e[0] == "rename" and f"{os.sep}.tmp-" in e[1]]
        tmp = ev[i][1]
        self.assertTrue([e for e in ev[:i] if e[0] == "file" and e[1].endswith("gen.json") and e[1].startswith(tmp)])
        self.assertIn(("dir", tmp), ev[:i], "the generation folder fsynced before its rename")
        self.assertFalse([e for e in ev[i + 1:] if e[0] == "file"], "nothing written after the rename")
        self.assertIn(("dir", os.path.dirname(tmp)), ev[i + 1:], "gen/<vkey> fsynced after it")

    def test_client_check_fresh_cache_and_hashes(self):
        self.assertEqual(self.scratch("build", "--config", self.cfg), 0, self.out)
        (args, env), = self.tool.of("client-check")
        (gen,) = self.gens_of()
        self.assertEqual(args[args.index("--gen") + 1], os.path.join(self.scr, "gen", self.vk, gen))
        self.assertEqual(env["BNGE_DECISIONS_PUBKEY"], PUB.hex(), "scratch: the test key")
        self.assertEqual(len(self.tool.checked), 1)
        self.assertTrue(all(v > 0 for v in self.tool.checked[0].values()), "a count per job")
        (run,) = self.runs()
        shutil.rmtree(os.path.join(self.scr, "gen", self.vk, gen))
        self.tool.cc_rc = 5
        self.assertEqual(self.scratch("build", "--run", run), 5, "a failed client-check fails the build")

    def test_crash_after_gen_rename_publish_resumes(self):
        self.assertEqual(self.scratch("build", "--config", self.cfg), 0, self.out)
        (run,) = self.runs()
        (gen,) = self.gens_of()
        self.tool.calls.clear()
        self.assertEqual(self.scratch("build", "--run", run), 0, "build --run reuses the equal generation")
        self.assertEqual(self.tool.of("job"), [])
        self.assertEqual(self.gens_of(), [gen])
        g = os.path.join(self.scr, "gen", self.vk, gen)
        with mock.patch.object(R, "pubkeys", lambda c: [PUB]):
            self.public = [(200, Path(g, "manifest.bngm").read_bytes())]
            self.assertEqual(self.main("publish", "--gen", g, env=CREDS), 0, self.out)
        self.assertEqual(self.aws.objs[f"dec/d2/{self.vk}/manifest.bngm"][0], Path(g, "manifest.bngm").read_bytes())

    def test_unchecked_generation_not_publishable(self):
        # (Codex tq557 r1 P2-B: a client-check that failed or never ran (killed after the generation's rename) leaves
        # no record at gen/<vkey>/.checked/<gen_id>.json: publish refuses it (5) before any remote call)
        for rc in (5, -9):
            self.tool.cc_rc = rc
            self.assertEqual(self.scratch("build", "--config", self.cfg), 5, self.out)
            (gen,) = self.gens_of()
            g = os.path.join(self.scr, "gen", self.vk, gen)
            with mock.patch.object(R, "pubkeys", lambda c: [PUB]):
                self.assertEqual(self.main("publish", "--gen", g, env=CREDS), 5, self.out)
            self.assertIn("client-check", self.out)
            self.assertEqual(self.aws.cmds, [], "nothing remote")
            shutil.rmtree(g)
        self.tool.cc_rc = None
        (run,) = self.runs()[-1:]
        self.assertEqual(self.scratch("build", "--run", run), 0, self.out)
        (gen,) = self.gens_of()
        g = os.path.join(self.scr, "gen", self.vk, gen)
        rec = json.loads(Path(self.scr, "gen", self.vk, ".checked", gen + ".json").read_text())
        gj = json.loads(Path(g, "gen.json").read_text())
        self.assertEqual((rec["gen_id"], rec["manifest_sha256"], rec["taken_sha256"]),
                         (gen, gj["manifest_sha256"], gj["taken_sha256"]))
        # (Codex impl r2 P3: the record's per-job counts are gen.json's counts.jobs[jid].taken; other counts refused)
        self.assertEqual(rec["checked"], {j: c["taken"] for j, c in gj["counts"]["jobs"].items()})
        R.checked(g, gj)
        rp = Path(self.scr, "gen", self.vk, ".checked", gen + ".json")
        jid = sorted(rec["checked"])[0]
        for bad in (dict(rec["checked"], **{jid: rec["checked"][jid] - 1}), {}):
            rp.write_bytes(bd.canonical(dict(rec, checked=bad)))
            with mock.patch.object(R, "pubkeys", lambda c: [PUB]):
                self.assertEqual(self.main("publish", "--gen", g, env=CREDS), 5, f"counts {bad}")
        rp.write_bytes(bd.canonical(rec))
        Path(g, "taken.json").write_bytes(Path(g, "taken.json").read_bytes() + b" ")
        with mock.patch.object(R, "pubkeys", lambda c: [PUB]):
            self.assertEqual(self.main("publish", "--gen", g, env=CREDS), 5, "the record is of other taken keys")
        self.assertEqual(self.aws.cmds, [])

    def test_new_folders_parents_fsynced(self):
        # (Codex tq557 r1 P3: a new runs/, run folder, jobs/ and gen/<vkey>/ are entries of their parents: those
        # parents fsynced, not only the renamed folder's)
        got = []
        real, real_bd = R.fsync_dir, bd._fsync_dir

        def rec(d):
            got.append(os.path.abspath(d))
            return real(d)

        def rec_bd(d):
            got.append(os.path.abspath(d))
            return real_bd(d)
        with mock.patch.object(R, "fsync_dir", rec), mock.patch.object(bd, "_fsync_dir", rec_bd):
            self.assertEqual(self.scratch("build", "--config", self.cfg), 0, self.out)
        (run,) = self.runs()
        for d in (self.scr, os.path.join(self.scr, "runs"), run, os.path.join(self.scr, "gen"),
                  os.path.join(self.scr, "gen", self.vk)):
            self.assertIn(d, got, f"{d}: a new entry's parent")

    def test_release_run_needs_commit_identity(self):
        # (Codex tq557 r1 P3: ./COMMIT missing or not a commit: None must never compare equal across resumes)
        for bad in (None, "", "abc", "C" * 40):
            with mock.patch.object(R, "commit", lambda b=bad: b):
                self.assertEqual(self.main("all", "--config", self.cfg, env=CREDS), 2, self.out)
            self.assertIn("COMMIT", self.out)
        self.assertEqual(self.tool.calls, [], "nothing run")
        self.assertFalse(os.path.exists(os.path.join(self.home, "runs")))
        self.assertEqual(self.aws.cmds, [])
        self.tool.fail = {bd.expand([f"block {BX},{BY}"], 6)[0]["job_id"]: [5]}
        self.assertEqual(self.main("build", "--config", self.cfg, env=CREDS), 5, self.out)
        (run,) = self.runs(self.home)
        self.assertEqual(json.loads(Path(run, "inventory.json").read_text())["commit"], "c" * 40,
                         "the inventory holds ./COMMIT (expand --commit)")
        with mock.patch.object(R, "commit", lambda: None):
            self.assertEqual(self.main("build", "--run", run, env=CREDS), 6, self.out)

    def test_all_without_config_refuses(self):
        self.assertEqual(self.main("all"), 2)
        self.assertEqual(self.main("all", "--places-file", self.places), 2, "the old unit line fails closed")
        self.assertEqual(self.tool.calls, [])
        self.assertFalse(os.path.exists(os.path.join(self.home, "runs")))

    def test_lock_held_exits_2(self):
        if os.name == "nt":
            self.skipTest("flock: POSIX only")
        import fcntl
        fd = os.open(os.path.join(self.scr, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.assertEqual(self.scratch("build", "--config", self.cfg), 2, self.out)
        self.assertEqual(self.tool.calls, [])

    def test_scratch_has_no_remote(self):
        self.assertEqual(self.main("--scratch", self.scr, "build", "--config", self.cfg, env=CREDS), 0, self.out)
        (gen,) = self.gens_of()
        g = os.path.join(self.scr, "gen", self.vk, gen)
        self.assertEqual(self.main("--scratch", self.scr, "publish", "--gen", g, env=CREDS), 2)
        self.assertEqual(self.main("--scratch", self.scr, "all", "--config", self.cfg, env=CREDS), 2)
        self.assertEqual(self.aws.cmds, [], "scratch never calls the aws CLI")

    def test_ondemand_rejects_other_vkey(self):
        self.assertEqual(self.scratch("build", "--config", self.cfg), 0, self.out)
        (gen,) = self.gens_of()
        g = os.path.join(self.scr, "gen", self.vk, gen)
        asked = os.path.join(self.dir, "asked.txt")
        Path(asked).write_text(f"{'0' * 32},{BX + 1},{BY}\n{self.vk},{BX + 2},{BY}\n")
        self.tool.calls.clear()
        self.assertEqual(self.scratch("ondemand", "--asked", asked, "--vkey", self.vk, "--parent", g), 0, self.out)
        self.assertIn("REJECTED asked vkey", self.out)
        run = self.runs()[-1]
        self.assertEqual(Path(run, "places.txt").read_text(), f"block {BX + 2},{BY}\n")
        self.assertEqual(json.loads(Path(run, "config.json").read_text()),
                         json.loads(Path(g, "gen.json").read_text())["config"], "the published generation's config")
        Path(asked).write_text(f"{'0' * 32},{BX + 1},{BY}\n")
        self.assertEqual(self.scratch("ondemand", "--asked", asked, "--vkey", self.vk, "--parent", g), 2)

    def test_status_reports_decision_folder_usage(self):
        self.scratch("build", "--config", self.cfg)
        with mock.patch.object(R, "du_gb", lambda p: 1.5):
            self.assertEqual(self.scratch("status"), 0)
        for want in ("runs/", "gen/", "1/1 jobs", self.gens_of()[0], "plans"):
            self.assertIn(want, self.out)
        self.assertEqual(self.aws.cmds, [])


# --- the parent (1.7) --------------------------------------------------------------------------------------------------
class ParentTest(RunBase):
    def fake_gen(self, gid, sha, **over):
        d = os.path.join(self.dir, "pg", self.vk, gid)
        os.makedirs(d)
        gj = dict({"gen_id": gid, "vkey": self.vk, "manifest_sha256": sha, "fingerprint": "f" * 64, "native": 703,
                   "config": {"a": 1}}, **over)
        Path(d, "gen.json").write_text(json.dumps(gj))
        return d

    def test_duplicate_manifest_parents_unequal_config_exits_7(self):
        self.fake_gen("bb", "s" * 64)
        self.fake_gen("aa", "s" * 64, config={"a": 2})
        with self.assertRaises(R.Stop) as e:
            R.choose_parent(os.path.join(self.dir, "pg"), self.vk, "s" * 64)
        self.assertEqual(e.exception.code, 7)
        self.assertIn("ambiguous", str(e.exception))

    def test_duplicate_manifest_parents_equal_config_pick_smallest(self):
        self.fake_gen("bb", "s" * 64)
        a = self.fake_gen("aa", "s" * 64)
        self.fake_gen("00", "t" * 64, config={"a": 3})
        self.assertEqual(R.choose_parent(os.path.join(self.dir, "pg"), self.vk, "s" * 64), a)

    def test_no_match_is_foreign_and_absent_is_none(self):
        self.fake_gen("aa", "s" * 64)
        with self.assertRaises(R.Stop) as e:
            R.choose_parent(os.path.join(self.dir, "pg"), self.vk, "x" * 64)
        self.assertEqual(e.exception.code, 7)
        self.assertIn("foreign", str(e.exception))
        self.assertIsNone(R.choose_parent(os.path.join(self.dir, "pg"), self.vk, None))


# --- publish (7) -------------------------------------------------------------------------------------------------------
class PublishBase(RunBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(R, "pubkeys", lambda c: [PUB])
        p.start()
        self.addCleanup(p.stop)
        run1 = self.make_run([(self.block, {c: b"A" for c in self.block}, {})])
        self.parent = self.assemble(run1)
        self.psha = hashlib.sha256(Path(self.parent, "manifest.bngm").read_bytes()).hexdigest()
        run2 = self.make_run([(self.block, {c: b"B" for c in self.block}, {})], base=self.psha)
        self.gen = self.assemble(run2, parent=self.parent)
        for g in (self.parent, self.gen):       # (client-checked: publish's precondition, P2-B)
            bd.record_check(g, {j: len(v) for j, v in json.loads(Path(g, "taken.json").read_text()).items()})
        self.gbody = Path(self.gen, "manifest.bngm").read_bytes()
        self.prefix = f"dec/d2/{self.vk}"
        self.mkey = f"{self.prefix}/manifest.bngm"
        self.remote(self.parent)

    @property
    def block(self):
        return [tuple(c) for c in bd._block_cells(BX, BY)]

    def remote(self, gen):
        """The remote as a publish of gen left it."""
        for p in Path(gen, "12").rglob("*.bngd"):
            self.aws.store(f"{self.prefix}/{p.relative_to(gen).as_posix()}", p.read_bytes())
        self.aws.store(self.mkey, Path(gen, "manifest.bngm").read_bytes(), cache="no-cache")

    def publish(self, gen=None):
        return self.main("publish", "--gen", gen or self.gen, env=CREDS)

    def live(self):
        return self.aws.objs.get(self.mkey, (None,))[0]

    def block_puts(self):
        return [c for c in self.aws.cmds if c[1:3] == ["s3", "sync"]]


class PublishTest(PublishBase):
    def test_publish_onto_parent(self):
        self.public = [(200, self.gbody)]
        self.assertEqual(self.publish(), 0, self.out)
        self.assertEqual(self.live(), self.gbody)
        for p in Path(self.gen, "12").rglob("*.bngd"):
            self.assertIn(f"{self.prefix}/{p.relative_to(self.gen).as_posix()}", self.aws.objs)
        mput = [c for c in self.aws.puts() if c[c.index("--key") + 1] == self.mkey]
        self.assertEqual(len(mput), 1)
        self.assertIn("--if-match", mput[0])
        gets = [i for i, c in enumerate(self.aws.cmds) if c[1:3] == ["s3api", "get-object"]]
        self.assertGreater(gets[-1], self.aws.cmds.index(mput[0]), "read back after the put")

    def test_first_publish_if_none_match(self):
        del self.aws.objs[self.mkey]
        self.public = [(200, Path(self.parent, "manifest.bngm").read_bytes())]
        self.assertEqual(self.publish(self.parent), 0, self.out)
        (mput,) = [c for c in self.aws.puts() if c[c.index("--key") + 1] == self.mkey]
        self.assertEqual(mput[mput.index("--if-none-match") + 1], "*")
        self.assertEqual(self.main("publish", "--gen", self.gen, env={}), 2, "no credentials")

    def test_preflight_without_conditional_put_exits_2_nothing_uploaded(self):
        self.aws.help = "PUT-OBJECT()\n  [--cache-control <value>]\n"
        self.assertEqual(self.publish(), 2, self.out)
        self.assertEqual(self.aws.puts(), [])
        self.assertEqual(self.block_puts(), [])
        self.assertEqual(self.live(), Path(self.parent, "manifest.bngm").read_bytes())
        with mock.patch.object(R, "run_cmd", side_effect=OSError("no aws")):
            self.assertEqual(self.publish(), 2, "an unknown capability fails closed")

    def test_cas_probe_must_412(self):
        self.aws.honour_none = False
        self.assertEqual(self.publish(), 2, self.out)
        self.assertEqual([c[c.index("--key") + 1] for c in self.aws.puts()], ["dec/_cas/probe"] * 2)
        self.assertEqual(self.block_puts(), [])
        self.assertEqual(self.live(), Path(self.parent, "manifest.bngm").read_bytes())

    def test_cas_probe_if_match_mismatch_must_412(self):
        self.aws.honour_match = False
        self.assertEqual(self.publish(), 2, self.out)
        probes = self.aws.puts()
        self.assertTrue(probes)
        self.assertEqual({c[c.index("--key") + 1] for c in probes}, {"dec/_cas/probe"})
        self.assertIn('"0000"', probes[-1])
        self.assertEqual(self.block_puts(), [])
        self.assertEqual(self.live(), Path(self.parent, "manifest.bngm").read_bytes())

    def test_publish_refuses_foreign_remote(self):
        self.aws.store(self.mkey, b"someone else's manifest")
        self.assertEqual(self.publish(), 7, self.out)
        self.assertIn("stale", self.out)
        self.assertEqual(self.block_puts(), [])
        self.assertEqual(self.live(), b"someone else's manifest")
        self.assertEqual([c for c in self.aws.puts() if c[c.index("--key") + 1] != "dec/_cas/probe"], [])

    def test_lost_put_response_then_other_publish_not_overwritten(self):
        self.aws.lose = [("other", b"X")]
        self.assertEqual(self.publish(), 7, self.out)
        self.assertEqual(self.live(), b"X", "the other publish stays")
        self.assertEqual(len([c for c in self.aws.puts() if c[c.index("--key") + 1] == self.mkey]), 1)

    def test_unknown_outcome_reads_then_retries_conditionally(self):
        self.aws.lose = ["drop"]
        self.public = [(200, self.gbody)]
        self.assertEqual(self.publish(), 0, self.out)
        mputs = [c for c in self.aws.puts() if c[c.index("--key") + 1] == self.mkey]
        self.assertEqual(len(mputs), 2)
        self.assertTrue(all("--if-match" in c for c in mputs))
        self.assertEqual(self.live(), self.gbody)
        self.aws.lose = ["apply"]
        self.remote(self.parent)
        self.aws.cmds.clear()
        self.assertEqual(self.publish(), 0, "applied, response lost: the read-back finds it live")
        self.assertEqual(len([c for c in self.aws.puts() if c[c.index("--key") + 1] == self.mkey]), 1)
        self.aws.lose = ["drop", "drop", "drop"]
        self.remote(self.parent)
        self.assertEqual(self.publish(), 7, "at most three conditional puts")

    def test_412_never_unconditional(self):
        orig = FakeAws.__call__

        def racing(fake, cmd, env):         # (the parent re-put by someone between our read and our put: new ETag)
            if cmd[1:3] == ["s3api", "put-object"] and "--key" in cmd and cmd[cmd.index("--key") + 1] == self.mkey \
                    and not getattr(fake, "raced", False):
                fake.raced = True
                body = fake.objs[self.mkey][0]
                fake.objs[self.mkey] = (body, '"other-etag"', {})
            return orig(fake, cmd, env)
        with mock.patch.object(FakeAws, "__call__", racing):
            # (PLAN-v6 7.6, Codex tq557 r1 P3: a 412 and G not live -> exit 7, not another put)
            self.assertEqual(self.publish(), 7, self.out)
        for c in self.aws.puts():
            self.assertTrue("--if-match" in c or "--if-none-match" in c, c)
        self.assertNotIn("cp", [c[2] for c in self.aws.cmds if c[1] == "s3"])
        self.assertEqual(len([c for c in self.aws.puts() if c[c.index("--key") + 1] == self.mkey]), 1)
        self.assertEqual(self.live(), Path(self.parent, "manifest.bngm").read_bytes())

    def test_already_live_rereads_the_manifest(self):
        # (Codex tq557 r1 P3: another publish while the blocks are checked: the final read decides, exit 7)
        self.remote(self.gen)
        orig = FakeAws.__call__

        def flip(fake, cmd, env):
            if cmd[1:3] == ["s3api", "list-objects-v2"]:
                fake.store(self.mkey, b"newer")
            return orig(fake, cmd, env)
        with mock.patch.object(FakeAws, "__call__", flip):
            self.assertEqual(self.publish(), 7, self.out)
        self.assertEqual(self.live(), b"newer")

    def test_s3_errors_never_print_the_account(self):
        # (Codex tq557 r1 P2-G: the endpoint holds the account id; aws stderr and exception text are redacted)
        acct = "0123456789abcdef0123456789abcdef"
        env = dict(CREDS, R2_ACCOUNT_ID=acct, R2_ACCESS_KEY_ID="KEYID12345678", R2_SECRET_ACCESS_KEY="SECRET87654321")
        orig = FakeAws.__call__

        def fail_get(fake, cmd, env_):
            if cmd[1:3] == ["s3api", "get-object"]:
                return subprocess.CompletedProcess(cmd, 255, "", f"Could not connect to the endpoint URL: "
                                                                 f"\"https://{acct}.r2.cloudflarestorage.com/x\" "
                                                                 f"key KEYID12345678 SECRET87654321")
            return orig(fake, cmd, env_)
        with mock.patch.object(FakeAws, "__call__", fail_get):
            self.assertEqual(self.main("publish", "--gen", self.gen, env=env), 7, self.out)
        self.assertIn("Could not connect", self.out)
        for s in (acct, "KEYID12345678", "SECRET87654321"):
            self.assertNotIn(s, self.out)

        def timeout(cmd, env_):
            raise subprocess.TimeoutExpired(cmd, 900)
        with mock.patch.object(R, "run_cmd", timeout):
            with mock.patch.dict(os.environ, env):
                s3 = R.AwsS3(R.creds(), self.dir)
                with self.assertRaises(R.S3Error) as e:
                    s3.list("dec/")
        self.assertNotIn(acct, str(e.exception))
        self.assertIn("TimeoutExpired", str(e.exception))

    def test_already_live_checks_blocks(self):
        self.remote(self.gen)
        some = sorted(k for k in self.aws.objs if k.endswith(".bngd") and Path(
            self.gen, k[len(self.prefix) + 1:]).exists())[0]
        del self.aws.objs[some]
        self.public = [(200, self.gbody)]
        self.assertEqual(self.publish(), 0, self.out)
        self.assertIn("already live", self.out)
        self.assertIn(some, self.aws.objs, "the missing block uploaded again")
        self.assertEqual([c for c in self.aws.puts() if c[c.index("--key") + 1] == self.mkey], [])

    def test_manifest_no_cache_header(self):
        self.public = [(200, self.gbody)]
        self.assertEqual(self.publish(), 0, self.out)
        (m,) = [c for c in self.aws.puts() if c[c.index("--key") + 1] == self.mkey]
        self.assertEqual(m[m.index("--cache-control") + 1], "no-cache")
        self.assertEqual(m[m.index("--content-type") + 1], "application/octet-stream")
        (s,) = self.block_puts()
        self.assertEqual(s[s.index("--cache-control") + 1], R.BLOCK_CACHE)
        self.assertIn("--size-only", s)

    def test_public_check_four_outcomes(self):
        for answer, want in (((200, self.gbody), "correct"), ((404, b""), "purge needed"),
                             ((200, b"old"), "stale"), (OSError("reset"), "transport error")):
            self.remote(self.parent)
            self.public = [answer]
            self.assertEqual(self.publish(), 0, self.out)
            self.assertIn(want, self.out)
            self.assertEqual("cdn.json flip allowed" in self.out, want == "correct")

    def test_bad_generation_not_published(self):
        Path(self.gen, "manifest.bngm").write_bytes(self.gbody + b"x")
        self.assertEqual(self.publish(), 5, self.out)
        self.assertEqual(self.aws.cmds, [])
        os.remove(Path(self.gen, "gen.json"))
        self.assertEqual(self.publish(), 2, "publish requires a readable gen.json")

    def test_disk_guard_before_sync(self):
        with mock.patch.object(R, "free_gb", lambda p: 1.0):
            self.assertEqual(self.publish(), 5, self.out)
        self.assertEqual(self.block_puts(), [])

    def test_no_delete_call_ever(self):
        self.public = [(200, self.gbody)]
        self.publish()
        self.remote(self.parent)
        self.aws.store(self.mkey, b"foreign")
        self.publish()
        bad = {"rm", "delete-object", "delete-objects", "--delete", "rb"}
        self.assertEqual([c for c in self.aws.cmds if bad & set(c)], [])
        src = Path(R.__file__).read_text()
        for word in ('"rm"', "delete-object", '"--delete"', '"rb"]'):
            self.assertNotIn(word, src, "no remote delete in run.py")


class BuildRemoteTest(PublishBase):
    def test_new_run_base_from_remote_and_all_publishes(self):
        Path(self.cfg).write_text(json.dumps(dict(CFG, expect_vkey=self.vk, places_file=self.places)))
        home_gens = os.path.join(self.home, "gen", self.vk)
        os.makedirs(home_gens)
        shutil.copytree(self.parent, os.path.join(home_gens, os.path.basename(self.parent)))
        self.public = [OSError("not checked here")]
        rc = self.main("all", "--config", self.cfg, env=CREDS)
        self.assertEqual(rc, 0, self.out)
        (run,) = self.runs(self.home)
        inv = json.loads(Path(run, "inventory.json").read_text())
        self.assertEqual(inv["base_manifest_sha256"], self.psha, "the remote manifest at run creation")
        (args, _), = self.tool.of("assemble")
        self.assertEqual(args[args.index("--parent") + 1], os.path.join(home_gens, os.path.basename(self.parent)))
        (new,) = [g for g in self.gens_of(self.home) if g != os.path.basename(self.parent)]
        self.assertEqual(self.live(), Path(home_gens, new, "manifest.bngm").read_bytes())

    def test_lidarz_gets_no_dec_args(self):
        calls = []

        def fake_run(cmd, **kw):
            calls.append((list(cmd), dict(kw.get("env") or {})))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch.object(R.subprocess, "run", fake_run):
            rc = self.main("--product", "lidarz", "build", "--places-file", self.places)
        self.assertEqual(rc, 0, self.out)
        tools = [c for c, _ in calls if any(str(x).endswith("build_lidarz.py") for x in c)]
        self.assertEqual(len(tools), 1)
        for word in ("--run", "--config", "--gens", "--accept", "--parent", "--job-id"):
            self.assertNotIn(word, tools[0])
        for _, env in calls:
            self.assertNotIn("BNGE_JOIN_WITNESS", env)
            self.assertNotIn("BNGE_PAGES_SESSION", env)
        self.assertFalse([c for c, _ in calls if any(str(x).endswith("build_decisions.py") for x in c)])


class LidarzTest(RunBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(R, "PRODUCT", R.PRODUCTS["lidarz"])
        p.start()
        self.addCleanup(p.stop)
        self.vroot = os.path.join(self.home, "out", R.dfmt())
        os.makedirs(os.path.join(self.vroot, "old"))
        Path(self.vroot, "old", "manifest.bnlm").write_bytes(b"old")
        self.calls, self.uploads, self.build = [], [], "fail"

    def fake_run(self, cmd, **kw):
        self.calls.append((list(cmd), dict(kw.get("env") or {})))
        if any(str(x).endswith("build_lidarz.py") for x in cmd):
            if self.build == "fail":
                return subprocess.CompletedProcess(cmd, 1, "", "")
            # ("zero": every cell failed, the old version's manifest written again with no block of this run)
            vk, blocks = ("old", {}) if self.build == "zero" else ("new", {"1/2": 10})
            os.makedirs(os.path.join(self.vroot, vk), exist_ok=True)
            Path(self.vroot, vk, "manifest.bnlm").write_bytes(b"rewritten " + vk.encode())
            st = cmd[cmd.index("--stats") + 1]
            Path(st).write_text(json.dumps([{"place": "p", "lkey": vk, "records": len(blocks), "blocks": blocks}]))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 1 if self.build == "nowarm" else 0, "", "")

    def all(self):
        def upload(a, vks=None):
            self.uploads.append(vks)
            return 0
        env = dict(CREDS, AWS_SESSION_TOKEN="tok", AWS_PROFILE="p", R2_BUCKET="b")
        with mock.patch.object(R.subprocess, "run", self.fake_run), mock.patch.object(R, "lz_upload", upload), \
                mock.patch.object(R.time, "sleep", lambda s: None):
            return self.main("--product", "lidarz", "all", "--places-file", self.places, env=env)

    def test_failed_build_uploads_nothing_old(self):
        # (Codex tq557 r1 P2-F: only output built by this run is uploaded; a failed build, warm-up or guard stop
        # never publishes an older local manifest)
        self.assertNotEqual(self.all(), 0, self.out)
        self.assertEqual(self.uploads, [], "the old version folder is not uploaded")
        self.assertIn("no upload", self.out)
        self.build = "nowarm"
        self.assertEqual(self.all(), 4, self.out)
        self.assertEqual(self.uploads, [])
        self.build = "ok"
        self.assertEqual(self.all(), 0, self.out)
        self.assertEqual(self.uploads, [["new"]], "only the version this run wrote")

    def test_zero_usable_records_uploads_nothing_old(self):
        # (Codex tq557 r2 P2-F: a build whose every cell failed exits 0 and may rewrite an old version's manifest;
        # a version is uploaded only when this run's stats show a block it contributed)
        self.build = "zero"
        self.assertNotEqual(self.all(), 0, self.out)
        self.assertEqual(self.uploads, [], "the old version is not uploaded again")
        self.assertIn("no upload", self.out)

    def test_lidar_children_have_no_credentials(self):
        # (Codex tq557 r1 P2-G: one sanitiser: every R2_* / AWS_* name, the session, witness and key override)
        self.build = "ok"
        self.all()
        self.assertTrue(self.calls)
        for _, env in self.calls:
            self.assertEqual([k for k in env if k.startswith(("R2_", "AWS_"))], [])
            self.assertNotIn("BNGE_PAGES_SESSION", env)

    def test_upload_errors_redacted(self):
        acct = "0123456789abcdef0123456789abcdef"
        Path(self.vroot, "old", "12").mkdir()

        def run_cmd(cmd, env, timeout=None):
            return subprocess.CompletedProcess(cmd, 1, "", f"error at https://{acct}.r2.cloudflarestorage.com")
        out = io.StringIO()
        with mock.patch.object(R, "run_cmd", run_cmd), mock.patch.object(R, "lz_check", lambda vk: (1, 10)), \
                mock.patch.dict(os.environ, dict(CREDS, R2_ACCOUNT_ID=acct)), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            self.assertEqual(R.lz_upload(mock.Mock(vkey=None), ["old"]), 1)
        self.assertIn("block upload failed", out.getvalue())
        self.assertNotIn(acct, out.getvalue())


class UnitTest(unittest.TestCase):
    def test_checked_in_unit_runs_the_release_config(self):
        # (Codex tq557 r1 P2-H: the unit's own ExecStart parses and is not the retired --places-file line)
        unit = (HERE.parents[2] / "hosting" / "systemd" / "bnge-decisions-builder.service").read_text()
        (line,) = [ln for ln in unit.splitlines() if ln.startswith("ExecStart=")]
        argv = line.split("run.py", 1)[1].split()
        a = R.parse(argv)
        self.assertEqual((a.product, a.cmd, a.scratch), ("dec", "all", None))
        self.assertEqual(a.config, "%h/bnge-builder/decisions/release.json")
        self.assertIsNone(a.places_file)


SHIM = """import os, sys
TOOLS, SERVER = %r, %r
sys.path[:0] = [TOOLS, SERVER]          # (before the shim's own folder: the real build_decisions)
import build_decisions as bd

LANES = ("lanes|https://x/lanes", '{"built":"l1"}')
RAILS = ("rails|https://x/rails", '{"built":"r1"}')
OSM = ("osmtags|https://x/osmtags", '{"built":"o1"}')


def install():
    # (after the release's environment, as the real commands import their modules; only the network / planning parts
    # are fakes: the map data's manifests, the planners' passes and the witness the ways pass writes)
    import json
    import decisions
    import fast
    import pagesdata
    import test_decisions as td
    V = dict(td.VERSIONS, overture=os.environ["BNGE_OVERTURE_RELEASE"])     # (the release's, as the map data reads)

    class OsmManifest:
        # (the OSM road tag shards' pagesdata.Manifest: decided in the discovery session, read from the pinned one)
        def __init__(self, cache):
            self.cache = cache

        def ident(self):
            return OSM[0]

        def build(self):
            if pagesdata.session_pinned(self.cache) is None:
                pagesdata.session_put(self.cache, OSM[0], OSM[1], "fake-md")
            return "o1"

    class MD:
        def __init__(self, cache):
            self.lane_tags, self.rail_tags = td.FakeShards(td.lane_shard()), None
            self.osm = type("Shards", (), {"pages": type("Pages", (), {"manifest": OsmManifest(cache)})()})()
            if pagesdata.session_pinned(cache) is None:      # (the discovery session: the weekly manifests decided)
                for ident, body in (LANES, RAILS):
                    pagesdata.session_put(cache, ident, body, "fake-md")

        def versions(self):
            return dict(V)

        def osm_tags_build(self):
            return "o1"

        def _osm_shards(self):
            return self.osm

    def plan_area(cache, cc, procs, out, label, attempt=None, pool_map=None):
        npz = os.path.join(out, "p.npz")
        with open(npz, "wb") as fh:
            fh.write(b"npz")
        w = bd.weekly_of(V)
        recs = [{"plans": list(c[:3]), "sig": "w1s1", "path": npz, "versions": V} for c in cc]
        return recs, [{"pid": 1, "versions": V, "vkey": decisions.vkey(V)[0], "start": w, "end": w,
                       "cip": {"mode": "off"}}], V

    def ways_area(cache, cells, procs, att, pool_map=None):
        src = decisions.weekly_of(MD(cache))
        wb = fast._ef.dec_ways_record(True, [], 0, 0).hex()
        d = os.path.join(att, "wit")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "1.jsonl"), "w") as fh:
            fh.write(json.dumps({"end": 0}) + "\\n")
        with open(os.path.join(d, "2.jsonl"), "w") as fh:
            for c in cells:
                fh.write(json.dumps({"cell": "/".join(str(v) for v in c), "role": "observer", "wb": wb, "reason": None,
                                     "s": decisions.slice_digest(src, tuple(c), [], joinfree=True)},
                                    sort_keys=True) + "\\n")
            fh.write(json.dumps({"end": len(cells)}) + "\\n")
        w = bd.weekly_of(V)
        return [{"pid": 2, "versions": V, "start": w, "end": w, "cip": {"mode": "off"}}]

    bd._md = MD
    bd._dedecks_manifest = lambda: None
    bd.wait_weekly = lambda md, *a, **k: bd.weekly_of(md.versions())
    bd.plan_area, bd.ways_area = plan_area, ways_area


_release_env = bd.release_env


def release_env(cfg, modules=None, **kw):
    _release_env(cfg, modules, **kw)
    sys.path.insert(0, %r)
    install()


bd.release_env = release_env
sys.exit(bd.main(sys.argv[1:]))
"""


@unittest.skipUnless(HAVE_RULE2, "earthfast slice rule 2 not built")
class IntegrationTest(RunBase):
    """One run across the real process boundary (Codex tq557 r1): run.py's real tool() starts build_decisions.py
    (a shim under R.SRC: the real module, only the network / planning parts faked after the release env), so the
    real pin writer (seed_session), verify_pins in every child, the job's release env, commit_job in this process
    under other switches, assemble and client-check all meet. No network, no R2."""

    def test_probe_build_commit_assemble_check(self):
        import revisit
        src = os.path.join(self.dir, "src")
        os.makedirs(os.path.join(src, "tools"))
        Path(src, "tools", "build_decisions.py").write_text(
            SHIM % (str(HERE.parents[2] / "tools"), str(HERE.parents[1]), str(HERE.parent)))
        # (a DEM release mtrelease takes: the client-check holds the effective one to the config's)
        cfg = dict(CFG, cip={"mode": "off"}, places_file=self.places, procs=1, dem_release="0.0.13")
        with mock.patch.object(R, "tool", REAL_TOOL), mock.patch.object(R, "SRC", src), \
                mock.patch.object(R, "commit", bd._commit):
            # (the probe discovers the vkey: a config without expect_vkey prints it, exit 0; a wrong one: 6)
            Path(self.cfg).write_text(json.dumps({k: v for k, v in cfg.items() if k != "expect_vkey"}))
            self.assertEqual(self.scratch("probe", "--config", self.cfg), 0, self.out[-3000:])
            line = [ln for ln in self.out.splitlines() if ln.startswith('{"vkey"')]
            self.assertTrue(line, self.out[-3000:])
            got = json.loads(line[-1])
            vk = got["vkey"]
            self.assertIsNone(got["expect_vkey"])
            Path(self.cfg).write_text(json.dumps(dict(cfg, expect_vkey="0" * 32)))
            self.assertEqual(self.scratch("probe", "--config", self.cfg), 6, self.out[-3000:])
            self.vk = vk                # (the release's player switches: not this process's, so not setUp's vkey)
            Path(self.cfg).write_text(json.dumps(dict(cfg, expect_vkey=vk)))
            # (this process's switches are not the release's: commit_job must not hash them)
            with mock.patch.object(revisit, "plans_switches_key", return_value="0" * 40), mock.patch.dict(os.environ):
                for k in [k for k in os.environ if k.startswith("BNE_")]:
                    del os.environ[k]
                self.assertNotEqual(decisions.vkey(tbd.VERSIONS)[0], vk)
                rc = self.scratch("build", "--config", self.cfg)
        self.assertEqual(rc, 0, self.out[-3000:])
        (run,) = self.runs()
        pins = json.loads(Path(run, "pins.json").read_text())
        sess = pins["session"]
        self.assertTrue(os.path.isfile(os.path.join(sess, "_pins.json")), "a real pinned session")
        for n in os.listdir(sess):
            if n.endswith(".json") and n != "_pins.json":
                self.assertEqual(set(json.loads(Path(sess, n).read_text())), {"ident", "body", "pid", "by", "at"},
                                 "what pagesdata.session_put writes")
        (jid,) = os.listdir(os.path.join(run, "jobs"))
        jd = json.loads(Path(run, "jobs", jid, "job.json").read_text())
        self.assertEqual(hashlib.sha256(decisions.canonical(jd["vkey_doc"])).hexdigest()[:32], vk)
        self.assertEqual(len(self.gens_of()), 1)
        self.assertTrue(Path(self.scr, "gen", vk, ".checked", self.gens_of()[0] + ".json").is_file(),
                        "the real client-check records its success")
        self.assertIn('"checked"', self.out)
        checked = json.loads([ln for ln in self.out.splitlines() if ln.startswith('{"checked"')][-1])["checked"]
        self.assertEqual(sorted(checked), [jid])
        self.assertGreater(checked[jid], 0)


if __name__ == "__main__":
    unittest.main()
