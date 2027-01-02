#!/usr/bin/env python3
"""Compare terrain blocks: the Python world server against a native host with a Python worker. By hand, not in CI.

All are real processes of this checkout, offline, on copies of one synthetic cache (test_jobworker.make_cache). There
are two hosts, so this needs Rust and the server's Python packages: native/earthfast/world-host/examples/job_worker.rs,
whose worker is also killed and stopped during a job, and the native server itself (earth-launcher --server), asked by
the same messages as the Python server. Every file of each block, its numbers and the server's replies must be equal,
and the messages about progress must have the same fields and types. Then its worker is stopped until the raw block is
there, which shows the two blocks of one request.

    .venv/bin/python tools/native_worker_check.py [--host PROGRAM] [--server PROGRAM] [--keep FOLDER]
"""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SIZE = 2048
# (the second longitude is another number once it is wrapped, 36.900000000000006: that moves heights by a step)
PLACES = ((46.5, 8.0), (0.0123, 36.9))
BLOCKS = ((0.0, 0.0, True), (0.0, 0.0, False), (512.0, 0.0, False))      # centre, provisional: as the server's three
NUMBERS = ("q", "zBase", "maxHeight")
SERVER = ("--port", "0", "--offline", "--imagery", "off", "--airports", "off", "--near-visual", "terrain",
          "--cells", "32", "--block", str(SIZE), "--weather", "off", "--telemetry", "off", "--update-check", "off",
          "--companion-feed", "off", "--sea", "off", "--regional-poles", "off", "--gas-stations", "off")
WAIT_S = 300


def files(folder, stem):
    """{end of the name: digest} of one block's files."""
    return {p.name[len(stem):]: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.glob(stem + "*"))
            if re.fullmatch(r"(\.png|\.ter|_m\d+\.png)", p.name[len(stem):])}


def entry(folder, msg):
    stem = msg["ter"].rsplit("/", 1)[-1][:-4]
    return {"stem": stem, "files": files(folder, stem), "numbers": [msg[k] for k in NUMBERS],
            "layers": [name.rsplit("/", 1)[-1][len(stem):] for name in msg.get("layers", [])]}


class Peer:
    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=WAIT_S)
        self.progress = {}      # {type of a message about progress: the forms it had}
        self.blocks = []        # (type, ticket) of each block, in the order they came

    def send(self, **msg):
        data = json.dumps(msg).encode()
        self.s.sendall(struct.pack("<I", len(data)) + data)

    def exact(self, n):
        data = b""
        while len(data) < n:
            part = self.s.recv(n - len(data))
            if not part:
                raise ConnectionError("the server closed the connection")
            data += part
        return data

    def until(self, kind):
        while True:
            msg = json.loads(self.exact(struct.unpack("<I", self.exact(4))[0]))
            if msg["type"].endswith("_progress"):
                self.progress.setdefault(msg["type"], []).append(form(msg))
            if ticket := (msg.get("terrain") or msg).get("terrainTicket"):
                self.blocks.append((msg["type"], ticket))
            if msg["type"] == kind:
                return msg
            if msg["type"] in ("anchor_error", "terrain_error"):
                raise RuntimeError(msg)


def form(msg):
    """The names of a message's fields in their order, with their types. The numbers are each server's own."""
    return [(k, [type(x).__name__ for x in v] if isinstance(v, list) else type(v).__name__) for k, v in msg.items()]


def compared(msg, stem):
    """A reply as both servers must give it. Not compared: the session's id and the number of the block's name (they
    differ by their meaning)."""
    text = json.dumps(msg).replace(stem, "STEM")
    return json.loads(re.sub(r"/temp/beamngEarth/[^/\"]+/", "/SESSION/", text))


@contextlib.contextmanager
def serve(command, top, env):
    """A server with one player: (peer, the folder of its session, process id)."""
    user = top / "game"
    user.mkdir()
    with open(top / "server.log", "wb") as log:
        p = subprocess.Popen([*command, *SERVER, "--user-dir", str(user),
                              "--cache-dir", str(top / "cache")], env=env, cwd=top, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=log, text=True)
    try:
        port = next((m[1] for m in (re.search(r"listening on 127\.0\.0\.1:(\d+)", line) for line in p.stdout) if m),
                    None)
        if port is None:
            raise RuntimeError(f"the server did not start, see {top / 'server.log'}")
        threading.Thread(target=p.stdout.read, daemon=True).start()
        peer = Peer(int(port))
        peer.send(type="hello", protocol=4, format=3, streamLease=1, terrainFiles=1, geoTiles=17, roadGeo=1,
                  turbineGeo=1)
        yield peer, user / "temp" / "beamngEarth" / peer.until("hello")["sessionId"], p.pid
    finally:
        p.terminate()
        p.wait(60)


def session(command, top, place, env, provisional=False, twice=False):
    """The first block of a server and its next one, the replies, the forms of the messages about progress, and the
    order of the blocks. provisional: the first block is without its roads. twice: it comes again with them."""
    with serve(command, top, env) as (peer, folder, _):
        peer.send(type="prepare_anchor", requestId=1, lat=place[0], lon=place[1])
        first = peer.until("anchor_ready")
        assert first["provisional"] == provisional, first
        out, aid = [entry(folder, first["terrain"])], first["anchorId"]
        replies = [first]
        peer.send(type="commit_anchor", anchorId=aid)
        peer.send(type="commit_terrain", anchorId=aid, cx=0, cy=0)
        if twice:
            replies.append(peer.until("terrain_refresh"))
            out.append(entry(folder, replies[-1]))
        peer.send(type="prepare_terrain", requestId=2, anchorId=aid, cx=512, cy=0)
        replies.append(peer.until("terrain_ready"))
        out.append(entry(folder, replies[-1]))
        peer.send(type="pose", anchorId=aid, x=0, y=0, z=0)
        peer.until("load_progress")
        assert all(f == forms[0] for forms in peer.progress.values() for f in forms), peer.progress
        progress = {kind: forms[0] for kind, forms in peer.progress.items()}
        replies = [compared(msg, block["stem"]) for msg, block in zip(replies, out)]
        return out, replies, progress, peer.blocks


def two_sources(command, top, place, env):
    """The first block and the next one of a native server whose worker stands still until the raw block is there. Each
    as (reply, entry), first the raw one. Then the form of the progress messages, the order of the blocks, and how many
    files were left after the release of the raw blocks and of all."""
    with serve(command, top, env) as (peer, folder, pid):
        children = "".join(p.read_text() for p in Path(f"/proc/{pid}/task").glob("*/children"))
        worker = int(children.split()[0])
        out = []

        def both(kind, **request):
            os.kill(worker, signal.SIGSTOP)
            try:
                peer.send(**request)
                msg = peer.until(kind)
                block = entry(folder, msg.get("terrain", msg))
                out.append((compared(msg, block["stem"]), block))
                if kind == "anchor_ready":
                    peer.send(type="commit_anchor", anchorId=msg["anchorId"])
                    peer.send(type="commit_terrain", anchorId=msg["anchorId"], cx=0, cy=0)
                    peer.send(type="pose", anchorId=msg["anchorId"], x=0, y=0, z=0)
                    assert peer.until("load_progress")["ground"] == [0, 1]
            finally:
                os.kill(worker, signal.SIGCONT)
            again = peer.until("terrain_refresh")
            block = entry(folder, again)
            out.append((compared(again, block["stem"]), block))
            return msg["anchorId"]

        aid = both("anchor_ready", type="prepare_anchor", requestId=1, lat=place[0], lon=place[1])
        both("terrain_ready", type="prepare_terrain", requestId=2, anchorId=aid, cx=512, cy=0)
        left, tickets = [], [ticket for _, ticket in peer.blocks]
        for some in (tickets[::2], tickets[1::2]):
            peer.send(type="terrain_release", tickets=some)
            time.sleep(1)
            left.append(len(list(folder.glob("hm_*"))))
        return out, {kind: forms[0] for kind, forms in peer.progress.items()}, peer.blocks, left


def native_host(program, top, place, env, harm=None):
    """The same blocks from the native host. harm: {block: signal} sent to the worker while it builds."""
    folder = top / "game" / "temp" / "beamngEarth" / "s1"
    folder.mkdir(parents=True)
    request = dict(app=(ROOT / "VERSION").read_text(encoding="utf-8").strip(), user_dir=str(top / "game"),
                   cache_dir=str(top / "cache"), out_dir=str(folder), lat=place[0], lon=place[1], size=SIZE,
                   blocks=BLOCKS, limit_s=6 if harm else None)
    (top / "request.json").write_text(json.dumps(request), encoding="utf-8")
    env = dict(env, BNGEARTH_JOB_WORKER=json.dumps([sys.executable, str(ROOT / "launcher.py")]))
    out, begun = [], 0
    with open(top / "host.log", "wb") as log, \
            subprocess.Popen([str(program), str(top / "request.json")], env=env, cwd=top, stdout=subprocess.PIPE,
                             stderr=log, text=True) as p:
        timer = threading.Timer(WAIT_S, p.kill)
        timer.start()
        try:
            for line in p.stdout:
                got = json.loads(line)
                if "begin" in got:
                    if begun in (harm or {}):
                        time.sleep(0.15)
                        os.kill(got["begin"], harm[begun])
                    begun += 1
                elif "ter" in got:
                    out.append((entry(folder, got), got))
        finally:
            timer.cancel()
    if p.returncode or len(out) != len(BLOCKS):
        raise RuntimeError(f"the host ended with {p.returncode} after {len(out)} blocks, see {top / 'host.log'}")
    return out, {p.name for p in folder.iterdir()}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", help="the built example job_worker; default: build it with cargo")
    ap.add_argument("--server", help="the built earth-launcher with cached-world; default: build it with cargo")
    ap.add_argument("--keep", help="a new folder for the caches, files and logs; default: a temporary one")
    args = ap.parse_args()
    target = Path(os.environ.setdefault("CARGO_TARGET_DIR", str(ROOT / "build" / "native-server"))) / "release"
    exe = ".exe" if os.name == "nt" else ""

    def build(crate, *what):
        subprocess.run(["cargo", "build", "--release", "--locked", *what, "--manifest-path",
                        f"native/{crate}/Cargo.toml"], cwd=ROOT, check=True)

    program, launcher = args.host, args.server
    if program is None:
        build("earthfast/world-host", "--example", "job_worker")
        program = target / "examples" / f"job_worker{exe}"
    if launcher is None:
        build("launcher", "--bin", "earth-launcher", "--features", "cached-world")
        launcher = target / f"earth-launcher{exe}"
    python = [sys.executable, str(ROOT / "server" / "earthd.py")]
    top = Path(args.keep or tempfile.mkdtemp(prefix="earth-worker-check-")).resolve()
    top.mkdir(parents=True, exist_ok=not args.keep)
    sys.path[:0] = [str(ROOT / "server"), str(ROOT / "server" / "tests")]
    import test_jobworker as fixture
    env = dict(fixture.ENV, HOME=str(top), USERPROFILE=str(top))
    bad = 0

    def report(ok, text):
        nonlocal bad
        bad += not ok
        print(("ok    " if ok else "WRONG ") + text, flush=True)

    for k, place in enumerate(PLACES):
        with mock.patch.multiple(fixture, LAT=place[0], LON=place[1]), mock.patch.dict(os.environ, env, clear=True):
            fixture.make_cache(str(top / f"cache{k}"))

        def folder(tag):            # (nobody reads what another run kept)
            shutil.copytree(top / f"cache{k}", top / f"{tag}{k}" / "cache")
            return top / f"{tag}{k}"

        # (on a busy computer its next block could be a provisional one, too)
        never = dict(env, BNGE_PROVISIONAL_FOLLOW_S="0")
        want, replies, _, order = session(python, folder("server"), place, never, True, True)
        refresh = replies[1]
        ground = replies[0]["groundZ"]
        runs = [("native", None)]
        if os.name != "nt":         # (Windows has no way to stop a process like this)
            runs.append(("harmed", {1: signal.SIGKILL, 2: signal.SIGSTOP}))
        for tag, harm in runs:
            got, left = native_host(program, folder(tag), place, env, harm)
            for i, ((mine, record), theirs) in enumerate(zip(got, want)):
                same = all(mine[key] == theirs[key] for key in ("files", "numbers", "layers"))
                report(same and len(theirs["files"]) > 20,
                       f"{tag}: place {place}, block {BLOCKS[i]}: {len(theirs['files'])} files, {mine['stem']} against "
                       f"{theirs['stem']}, {record['seconds']:.2f} s")
            report(got[0][1]["groundZ"] == ground, f"{tag}: ground height {ground}")
            report(all(record["complete"] for _, record in got), f"{tag}: every block is complete")
            known = {got_["stem"] + end for got_, _ in got for end in got_["files"]}
            report(left == known, f"{tag}: no other file is left in the session's folder")
            serials = [int(mine["stem"].rsplit("_", 1)[1]) for mine, _ in got]
            report(serials == ([0, 2, 4] if harm else [0, 1, 2]), f"{tag}: attempts, by the names' numbers: {serials}")

        # Whole sessions of both servers. Without its provisional block, the Python server's first one is finished too.
        want2, replies, progress, _ = session(python, folder("finished"), place, dict(env, BNGE_PROVISIONAL="0"))
        report(want2[0]["files"] == want[1]["files"], "the Python server's first block is the finished one")
        native = folder("whole")
        dem = next(p for p in (native / "cache" / "dem").rglob("14") if p.is_dir()).parent
        mine = dict(env, BNGEARTH_JOB_WORKER=json.dumps([sys.executable, str(ROOT / "launcher.py")]),
                    BNGE_PINNED_DEM=str(dem), BNGE_PROVISIONAL="0")
        for tag, where, more in (("whole", native, []),
                                 ("control: without grading", folder("raw"), ["--grading", "off"])):
            got, answers, seen, _ = session([str(launcher), "--server", *more], where, place, mine)
            same = not more
            report(seen == progress and len(seen) == 2, f"{tag}: the form of {', '.join(sorted(seen))}")
            for i, name in enumerate(("anchor_ready", "terrain_ready")):
                equal = all(got[i][key] == want2[i][key] for key in ("files", "numbers", "layers"))
                report(equal == same, f"{tag}: place {place}, the block of {name}: {len(got[i]['files'])} files, "
                       f"{'equal' if equal else 'different'}")
                if same:
                    report(list(answers[i].items()) == list(replies[i].items()),
                           f"{tag}: the fields of {name}: {', '.join(answers[i])}")
                    if answers[i] != replies[i]:
                        print(answers[i], replies[i], sep="\n")
        if os.name != "nt":
            # The raw blocks are those of a native server without a worker. The finished ones and their messages are
            # those of the Python server's refresh, and of a server with the worker only (above).
            alone = {k: v for k, v in mine.items() if k != "BNGEARTH_JOB_WORKER"}
            rough = session([str(launcher), "--server", "--surface", "off"], folder("alone"), place, alone, True)[0]
            both, seen, came, left = two_sources([str(launcher), "--server"], folder("both"), place,
                                                 dict(mine, BNGE_PROVISIONAL="1"))
            for (msg, block), theirs, name in zip(both, (rough[0], want[1], rough[1], want[2]),
                                                  ("first raw", "first finished", "next raw", "next finished")):
                report(all(block[key] == theirs[key] for key in ("files", "numbers", "layers")),
                       f"two sources: place {place}, the {name} block: {len(block['files'])} files")
            for (msg, _), theirs, name in zip(both[1::2], (refresh, replies[1]), ("first", "next")):
                same = all(msg[k] == v for k, v in theirs.items() if k not in ("type", "requestId", "terrainTicket"))
                report(same and form(msg) == form(refresh),
                       f"two sources: the {name} terrain_refresh: {', '.join(msg)}")
            report(both[0][0]["provisional"] is True and set(both[0][0]) == set(replies[0]),
                   f"two sources: the fields of the raw anchor_ready: {', '.join(both[0][0])}")
            report([kind for kind, _ in came[:2]] == [kind for kind, _ in order[:2]] and
                   [ticket for _, ticket in came] == [1, 2, 3, 4], f"two sources: the order of the blocks: {came}")
            report(seen == progress, f"two sources: the form of {', '.join(sorted(seen))}")
            report(left == [2 * len(both[1][1]["files"]), 0], f"two sources: files after the releases: {left}")
        # The comparison sees a difference: the ground before and after the roads.
        report(want[0]["files"][".ter"] != want[1]["files"][".ter"], "control: provisional and graded ground differ")
    print(f"{bad} of the checks failed; files and logs: {top}" if bad or args.keep else "all checks passed")
    if not bad and not args.keep:
        shutil.rmtree(top, ignore_errors=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
