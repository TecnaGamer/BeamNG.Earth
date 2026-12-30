"""The launcher's waits after PRs #2428 and #2429 (the loops are Python's, a native call decides one step) against the
native loops they replaced: the same questions in the same order, the same times, words and answers.

FOLLOWED, STARTUPS, STARTED, PIDS, CONNECTED, ALIVE, LOOKS, HANDOFFS, HANDED and SHADERS hold the answers of the old
code: launcher.py and the native module 739 of 1967ddd51 (GAME_LIFECYCLE_ABI, LAUNCH_MONITOR_ABI and STEAM_ECHO_ABI 1,
SHADER_STAMP_ABI 3). To make them again (on Linux), unpack that commit somewhere and give it to this file:
    python3 -B server/tests/test_launchwaits_port.py --golden OLD
It runs the same cases with that folder's launcher and prints the tables. A trace is the list of what the launcher asked,
said and slept; the long made-up runs (an integer generator, no random module) are kept as a digest and their endings.
Nothing here starts a process or asks Steam, the game or the network: every question is answered by the case."""
import collections
import contextlib
import hashlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _plainkernel import PlainKernel, refuse_callbacks  # noqa: E402

OLD = sys.argv[2] if sys.argv[1:2] == ["--golden"] else None      # (the old code's folder)
sys.path.insert(0, OLD or str(Path(__file__).resolve().parents[2]))
import launcher  # noqa: E402

FAST = launcher.apppaths._fast()
WAITS = {"GAME_LIFECYCLE_ABI": 2, "LAUNCH_MONITOR_ABI": 2, "STEAM_ECHO_ABI": 2}
SHADER = {"SHADER_STAMP_ABI": 4}


def has(markers):
    return all(getattr(FAST._ef, name, None) == n for name, n in markers.items())


def needs(markers):
    return unittest.skipUnless(has(markers), "needs the native module 742 with " + ", ".join(
        f"{name} {n}" for name, n in markers.items()))


class Stop(BaseException):
    """The player ends the launcher (as KeyboardInterrupt does)."""


class Dice:
    def __init__(self, seed):
        self.state = seed * 2654435761 + 1

    def __call__(self, n):
        self.state = (self.state * 6364136223846793005 + 1442695040888963407) & 0xffffffffffffffff
        return (self.state >> 33) % n


class Case:
    """One run: the clock and what was asked, said and slept."""

    def __init__(self):
        self.now, self.log = 100.0, []

    def note(self, what):
        self.log.append(what)

    def clock(self):
        self.note("clock")
        return self.now

    def sleep(self, seconds):
        self.note(f"sleep {seconds!r}")
        self.now += seconds
        if len(self.log) > 5000:
            raise AssertionError("a wait without an end")

    def answer(self, name, values):
        """A question answered by one value after the other, then always by the last; an exception is raised."""
        left = list(values)

        def ask(*_a):
            value = left.pop(0) if len(left) > 1 else left[0]
            self.note(name)
            if isinstance(value, BaseException):
                raise value
            return value
        return ask

    def run(self, call):
        """(the answer or the exception, the trace)"""
        try:
            got = call()
        except (Exception, Stop) as e:
            got = f"{type(e).__name__}: {e}"
        return got, " | ".join(self.log)


def patched(**names):
    """The launcher's functions and constants replaced; clock and sleep: time.monotonic and time.sleep."""
    stack = contextlib.ExitStack()
    for name, value in names.items():
        where = {"clock": (launcher.time, "monotonic"), "sleep": (launcher.time, "sleep"),
                 "listdir": (launcher.os, "listdir"), "readlink": (launcher.os, "readlink")}.get(name, (launcher, name))
        stack.enter_context(mock.patch.object(*where, value))
    return stack


def digest(runs):
    return hashlib.sha256(repr(runs).encode()).hexdigest()[:24]


# --- wait_for_game ---------------------------------------------------------------------------------------------------

def follow(windows, alive, dialog=(False,), direct=None, server=None):
    """wait_for_game with the answers of alive and dialog; direct and server: their poll()'s answers (None: no such
    process)."""
    c = Case()
    proc = direct and types.SimpleNamespace(poll=c.answer("process", direct))
    owned = server and types.SimpleNamespace(poll=c.answer("server", server))
    with patched(IS_WIN=windows, clock=c.clock, sleep=c.sleep, say=c.note, game_alive=c.answer("alive", alive),
                 game_launcher_running=c.answer("dialog", dialog),
                 server_stopped_text=lambda _server, code: f"the server stopped ({code})"):
        return c.run(lambda: launcher.wait_for_game(proc, owned))


FOLLOW = {
    "windows, a game that closes": lambda: follow(True, [False, True, None, True] + [False], [False], [None], [None]),
    "linux, Steam's container restarts it": lambda: follow(False, [True, False, False, True, Stop("end")]),
    "the launch window closes": lambda: follow(True, [False], [True, True, False]),
    "the server stops first": lambda: follow(True, [None], server=[None, 3]),
    "a stop inside the launch window's question": lambda: follow(True, [False], [False, Stop("the player")], [None]),
}


def long_follow(windows, owned, seed):
    """A made-up run: answers that hold for a while, queries that take time, a computer that sleeps."""
    c, dice, held, rounds = Case(), Dice(seed), {}, [0]
    begins = dice(12) if dice(3) else 99                # (the round from which a game may be seen)

    def ask(name, values, change):
        def asked():
            if name not in held or not dice(change):
                held[name] = values[dice(len(values))]
            c.note(f"{name} {held[name]}")
            return held[name]
        return asked

    seen, unseen = ask("alive", (True, True, False, None), 5), ask("alive", (False, False, False, None), 2)

    def alive():
        c.now += (0, 0, 0.25, 2)[dice(4)]
        return (seen if rounds[0] >= begins else unseen)()

    def sleep(seconds):
        rounds[0] += 1
        c.sleep(seconds)
        c.now += (0, 0, 0, 0.5, 4, 20)[dice(6)]
        if rounds[0] == 60 and not owned:
            raise Stop("end")

    def server():
        c.note("server")
        return 3 if rounds[0] == 60 else None

    proc = types.SimpleNamespace(poll=ask("process", (None, 0), 6)) if dice(2) else None
    dialog = ask("dialog", (True, False, False) if seed % 2 else (False,), 4)
    with patched(IS_WIN=windows, clock=c.clock, sleep=sleep, say=c.note, game_alive=alive, game_launcher_running=dialog,
                 server_stopped_text=lambda _server, code: f"the server stopped ({code})"):
        return c.run(lambda: launcher.wait_for_game(proc, types.SimpleNamespace(poll=server) if owned else None))


def followed(windows, owned):
    runs = [long_follow(windows, owned, seed) for seed in range(1, 201)]
    ends = collections.Counter()
    for got, trace in runs:
        ends["closed" if got is True else "cancelled" if "launch window closed" in trace else "end"] += 1
        ends["reminded"] += "has not started yet" in trace
    return digest(runs), dict(sorted(ends.items()))


# --- wait_server_ready -----------------------------------------------------------------------------------------------

READY = b"earthd listening on 127.0.0.1:47613 session a\n"


def phase(name):
    return b"2026-12-30 10:00:00 INFO earthd: startup: " + name + b"\n"


def startup(tails, rows=(None,), polls=(None,), timeout=1):
    """wait_server_ready with the log's tails, the console's and the process's answers."""
    c = Case()
    write = c.answer("said", rows)
    with patched(clock=c.clock, sleep=c.sleep, _startup_tail=c.answer("tail", tails),
                 row=lambda _label, text: (c.note(text), write())):
        return c.run(lambda: launcher.wait_server_ready(types.SimpleNamespace(poll=c.answer("poll", polls)), "log",
                                                        47613, timeout))


STARTUP = {
    "the console fails once": lambda: startup([phase(b"roads"), phase(b"roads"), phase(b"roads"), phase(b"roads") + READY],
                                              [OSError("console"), None]),
    "the console fails with the marker there": lambda: startup([phase(b"roads") + READY], [OSError("console"), None]),
    "phase and marker in one tail": lambda: startup([b"", phase(b"roads") + READY]),
    "dead between the marker and the second look": lambda: startup([READY], polls=[None, 1]),
    "dead at once": lambda: startup([READY], polls=[1]),
    "the second look fails": lambda: startup([READY], polls=[None, OSError("poll"), None]),
    "the first look fails": lambda: startup([READY], polls=[OSError("poll")]),
    "the console raises something else": lambda: startup([phase(b"roads")], [ValueError("console")]),
    "never ready": lambda: startup([phase(b"a"), phase(b"b"), phase(b"a"), phase(b""), phase(b"a")], timeout=1.25),
    "no time": lambda: startup([READY], timeout=0),
}


def started():
    """Made-up starts: phases that come and go, a console that fails, a process that ends."""
    runs = []
    for seed in range(1, 301):
        dice = Dice(seed)
        tails = [b"".join((phase(b"abc"[k:k + 1]) if (k := dice(6)) < 3 else b"", b"noise\r\n" * dice(2),
                           READY if not dice(9) else b"")) for _ in range(12)]
        rows = [None if dice(3) else OSError("console") for _ in range(12)]
        polls = [None if dice(20) else dice(3) for _ in range(12)] + [None]
        runs.append(startup(tails, rows, polls, timeout=2))
    return digest(runs), dict(sorted(collections.Counter(str(got) for got, _trace in runs).items()))


# --- the game's processes --------------------------------------------------------------------------------------------

GONE = FileNotFoundError("gone")
LINUX, WINDOWS = b"/lib/BeamNG.drive/BinLinux/BeamNG.drive.x64", b"Z:\\BeamNG.drive\\Bin64\\BeamNG.drive.x64.exe"


def pids(**table):
    """game_pids on Linux with a made-up /proc: name -> (command line, link of the program)."""
    c, table = Case(), {name.lstrip("_"): v for name, v in table.items()}

    def read(which, kind):
        def look(path):
            _, proc, name, last = path.split("/")
            assert (proc, last) == ("proc", kind), path
            c.note(f"{name} {kind}")
            if isinstance(table[name][which], Exception):
                raise table[name][which]
            return table[name][which]
        return look

    with patched(IS_WIN=False, listdir=lambda _path: list(table), _read_game_command=read(0, "cmdline"),
                 readlink=read(1, "exe")):
        return c.run(launcher.game_pids)


PROCESSES = {
    "by the first word: no link read": lambda: pids(_12=(LINUX + b"\0-gfx\0vk\0", GONE), _7=(WINDOWS + b"\0", GONE)),
    "by the link": lambda: pids(_5=(b"/run/ld.so\0game\0", LINUX.decode()), _6=(b"/bin/sh\0", "/usr/bin/bash")),
    "gone before the command line": lambda: pids(_5=(GONE, LINUX.decode()), _6=(LINUX, GONE)),
    "gone before the link": lambda: pids(_5=(b"/bin/sh\0", GONE), _6=(b"sh", PermissionError("no")), _8=(LINUX, GONE)),
    "a folder that is no UTF-8": lambda: pids(_5=(b"ld.so\0", "/home/\udcff\udce9/BeamNG.drive.x64"),
                                              _6=(b"/home/\xff\xe9/BeamNG.drive.x64\0", GONE)),
    "a kernel thread": lambda: pids(_2=(b"", GONE), _3=(b"", "/usr/bin/x"), _4=(b"", LINUX.decode())),
    "a helper of the game": lambda: pids(_5=(LINUX + b"\0--type=renderer\0", GONE),
                                         _6=(b"ld.so\0--type=gpu\0", LINUX.decode())),
    "names that are no numbers": lambda: pids(**{"\u0661\u0662": (LINUX, GONE), "\u00b2": (LINUX, GONE), "self": (LINUX, GONE),
                                                 "1a": (LINUX, GONE), "-5": (LINUX, GONE), "007": (LINUX, GONE)}),
    "another error": lambda: pids(_5=(LINUX, GONE), _6=(ValueError("odd"), GONE), _7=(LINUX, GONE)),
}


def tcp(local, state="01"):
    return ("  sl  local_address rem_address   st tx_queue\n   0: 0100007F:0016 00000000:0000 0A 0\n"
            f"   1: {local} 0100007F:9C40 {state} 0\n")


def connected(tcp4, tcp6="", windows=False):
    c = Case()
    files = {"/proc/net/tcp": tcp4, "/proc/net/tcp6": tcp6}

    def read(path):
        c.note(path)
        if isinstance(files[path], Exception):
            raise files[path]
        return files[path]

    with patched(IS_WIN=windows, SERVER_PORT=47613, _read_game_connections=read):
        return c.run(launcher.game_connected)


OURS = "0100007F:B9FD"
CONNECTIONS = {
    "tcp": lambda: connected(tcp(OURS)),
    "tcp not readable, tcp6 connected": lambda: connected(GONE, tcp("00000000000000000000000001000000:B9FD")),
    "neither readable": lambda: connected(GONE, PermissionError("no")),
    "listening only": lambda: connected(tcp(OURS, "0A"), tcp(OURS, "06")),
    "another port": lambda: connected(tcp("0100007F:B9FE"), tcp("0100007F:1B9FD")),
    "no port": lambda: connected(tcp("0100007F"), tcp(OURS)),
    "no number": lambda: connected(tcp("0100007F:B9FX"), tcp(OURS)),
    "no number, not connected": lambda: connected(tcp("0100007F:B9FX", "0A"), tcp(OURS)),
    "windows": lambda: connected(tcp(OURS), windows=True),
}


def alive(found, connection):
    c = Case()
    with patched(game_pids=c.answer("pids", [found]), game_connected=c.answer("connection", [connection])):
        return c.run(launcher.game_alive)


ALIVES = {f"{found} {connection}": (lambda f=found, k=connection: alive(f, k))
          for found in (None, [], [1]) for connection in (True, False, None)}


def windowless(found, windows):
    c = Case()
    return c.run(lambda: launcher.windowless_game(c.answer("pids", found), c.answer("window", windows), 15.0, c.sleep))


def still_running(answers, wait=4, step=1.5):
    c = Case()
    return c.run(lambda: launcher.game_still_running(c.answer("alive", answers), wait, step, c.sleep))


LOOK = {
    "windowless, no game": lambda: windowless([[]], [False]),
    "windowless, not known": lambda: windowless([None], [False]),
    "windowless, a window": lambda: windowless([[1]], [True]),
    "windowless, a window not known": lambda: windowless([[1]], [None]),
    "windowless twice": lambda: windowless([[1]], [False]),
    "windowless, then a window": lambda: windowless([[1]], [False, True]),
    "windowless, then gone": lambda: windowless([[1], []], [False]),
    "windowless, then not known": lambda: windowless([[1]], [False, None]),
    "still running": lambda: still_running([True]),
    "still running, a whole number of steps": lambda: still_running([True], 2, 1),
    "closing": lambda: still_running([True, True, False]),
    "still running, not known": lambda: still_running([None]),
    "still running, no wait": lambda: still_running([True], 0),
}


# --- steam_handoff ---------------------------------------------------------------------------------------------------

def steam(text):
    return "[2026-11-12 16:34:25] GameAction [AppID 284160, ActionID 3] : " + text


ADDED = "[2026-11-12 16:34:26] Game process added : AppID 284160 \"game\", ProcID 9"
ASKING = steam('LaunchApp waiting for user response to SyncConflict ""')
ANSWERED = steam('LaunchApp continues with user response "SyncConflict"')
UPDATE, CLOUD = (steam(f'LaunchApp changed task to {task} with ""') for task in ("UpdatingApp", "SynchronizingCloud"))
LINES = (ADDED, ASKING, ASKING, ANSWERED, UPDATE, CLOUD, steam("LaunchApp failed with AppError_51"), "nothing of ours",
         steam('LaunchApp waiting for user response to CloudWarning ""'))


def handoff(alive=(False,), lines=((),), ask=None, retry=None, direct="proc", up="absent", meanwhile=True, jumps=(0,)):
    """steam_handoff with the answers of alive, the lines of each reading of Steam's log and what each step returns or
    raises. jumps: s added to each sleep. up: whether Steam runs ("absent": not asked)."""
    c = Case()
    jumps = list(jumps)

    def sleep(seconds):
        c.sleep(seconds)
        c.now += jumps.pop(0) if jumps else 0

    log = types.SimpleNamespace(read=c.answer("log", [list(x) for x in lines] + [[]]))
    with patched(say=c.note):
        return c.run(lambda: launcher.steam_handoff(
            c.answer("ask", [ask]), c.answer("retry", [retry]), c.answer("direct", [direct]), c.answer("alive", alive),
            log, None if up == "absent" else c.answer("steam up", [up]), c.clock, sleep, c.note,
            c.answer("meanwhile", [None]) if meanwhile else None))


QUIET = (0, 11, 0, 17, 0)                               # (jumps to the retry, then to the direct start)
HANDOFF = {
    "the game is there": lambda: handoff([False, True]),
    "Steam not running": lambda: handoff([False], up=False, jumps=(11, 17, 73, 17)),
    "Steam running": lambda: handoff([False], up=True, jumps=QUIET),
    "not known whether Steam runs": lambda: handoff([False], up=None, jumps=QUIET),
    "no direct start": lambda: handoff([False], direct=None, jumps=QUIET, meanwhile=False),
    "started, nothing after it": lambda: handoff([False], [(), (CLOUD, ADDED, ASKING, UPDATE)], jumps=(40,)),
    "steps before it are said": lambda: handoff([False], [(), (CLOUD, UPDATE, ADDED, ASKING)], jumps=(7,)),
    "a question in Steam": lambda: handoff([False], [(ASKING,)], jumps=(2, 2)),
    "a question answered": lambda: handoff([False], [(ASKING,), (ANSWERED,)], jumps=(2, 2)),
    "the asking fails": lambda: handoff(ask=OSError("steam")),
    "the retry fails": lambda: handoff(retry=OSError("steam"), jumps=QUIET),
    "a stop in the direct start": lambda: handoff(direct=Stop("the player"), jumps=(40,)),
}


def handed():
    """Made-up hand-offs: Steam silent or not, a game that comes or not, long and short rounds."""
    runs = []
    for seed in range(1, 401):
        dice = Dice(seed)
        lines = [[LINES[dice(len(LINES))] for _ in range(1 + dice(3))] if seed % 3 and not dice(6) else []
                 for _ in range(30)]
        runs.append(handoff([False] * (1 + dice(60)) + [bool(dice(2))], lines, direct=("proc", None)[dice(2)],
                            up=("absent", True, False, None)[dice(4)], meanwhile=bool(dice(2)),
                            jumps=[(0, 0, 0, 1, 3, 9)[dice(6)] for _ in range(90)]))
    return digest(runs), dict(sorted(collections.Counter(str(got) for got, _trace in runs).items()))


# --- the shader store's question -------------------------------------------------------------------------------------

def shaders(question, userpath="{root}/BeamNG/BeamNG.drive", stamp=True):
    """ShaderStore.may_load in made-up folders: (the answer, why, a record kept, the stamp and the store there after it),
    and the questions, each with the stamp and the store at that moment."""
    import skypatch
    c = Case()
    with tempfile.TemporaryDirectory() as root:
        root = os.path.realpath(root)
        game, user = os.path.join(root, "lib", "BeamNG.drive"), os.path.join(root, "BeamNG", "BeamNG.drive", "current")
        store = os.path.join(user, "temp", "shaders", "shaders.vk.db")
        files = {f"{game}/BinLinux/BeamNG.drive.x64": "program", f"{game}/integrity.json": "{}",
                 f"{user}/settings/settings.json": "{}", store: "the old one"}
        files.update({f"{game}/{rel}": "text\n" for rel in skypatch.PATCHED})
        if stamp:
            files[store + ".bnge-stamp"] = "a record"
        for path, text in files.items():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            Path(path).write_text(text)

        def there():
            return f"stamp {os.path.exists(store + '.bnge-stamp')}, store {os.path.exists(store)}"

        def ask():
            c.note(f"asked: {there()}")
            if isinstance(question, BaseException):
                raise question
            return question

        shader = launcher.ShaderStore(user)
        options = ["-userpath", userpath.format(root=root)] if userpath else []
        with patched(game_alive=ask, SHADER_STAMP=True):
            got, trace = c.run(lambda: shader.may_load([], f"{game}/BinLinux/BeamNG.drive.x64", options))
        return got, (shader.why or "").replace(root, "<root>"), shader._record is not None, there(), trace


SHADER_CASES = {
    "no other game": lambda: shaders(False),
    "no other game, no stamp": lambda: shaders(False, stamp=False),
    "another game": lambda: shaders(True),
    "not known": lambda: shaders(None),
    "the question fails": lambda: shaders(OSError("tasks")),
    "a stop inside the question": lambda: shaders(Stop("the player")),
    "no user folder named: not asked": lambda: shaders(False, None),
    "another user folder: not asked": lambda: shaders(False, "{root}/lib"),
}


# --- the old answers -----------------------------------------------------------------------------------------------

FOLLOWED = {
    'windows, a game that closes':
        (True, 'clock | server | clock | process | alive | dialog | sleep 1 | server | clock | process | alive | sleep 1 | server | clock | process | alive | sleep 1 | server | clock | process | alive | sleep 1 | server | clock | process | alive | sleep 1 | server | clock | process | alive | sleep 1 | server | clock | process | alive | sleep 1 | server | clock | process | alive | sleep 1 | server | clock | process | alive | sleep 1 | server | clock | process | alive | sleep 1 | server | clock | process | alive | sleep 1 | server | clock | process | alive | sleep 1 | server | clock | process | alive'),
    "linux, Steam's container restarts it":
        ('Stop: end', 'clock | clock | alive | sleep 3 | clock | alive | sleep 3 | clock | alive | sleep 3 | clock | alive | sleep 3 | clock | alive'),
    'the launch window closes':
        (False, 'clock | clock | alive | dialog | sleep 1 | clock | alive | dialog | sleep 1 | clock | alive | dialog | sleep 1 | clock | alive | dialog | sleep 1 | clock | alive | dialog | sleep 1 | clock | alive | dialog | sleep 1 | clock | alive | dialog | sleep 1 | clock | alive | dialog | sleep 1 | clock | alive | dialog | sleep 1 | clock | alive | dialog | sleep 1 | clock | alive | dialog | The BeamNG launch window closed without starting the game; stopping the world server.'),
    'the server stops first':
        (False, 'clock | server | clock | alive | sleep 1 | server | the server stopped (3)'),
    "a stop inside the launch window's question":
        ('Stop: the player', 'clock | clock | process | alive | dialog | sleep 1 | clock | process | alive | dialog'),
    'windows, our server':
        ('2925b5ac77e6cd081a9d44ca', {'cancelled': 56, 'closed': 95, 'end': 49, 'reminded': 25}),
    'windows, no server':
        ('e6b46b0f7be3b08373755487', {'cancelled': 56, 'closed': 95, 'end': 49, 'reminded': 25}),
    'linux, our server':
        ('b1e5574045bb333bea8c4f0e', {'cancelled': 22, 'closed': 129, 'end': 49, 'reminded': 36}),
    'linux, no server':
        ('056f1a0da9b48ca3b47dbd9e', {'cancelled': 22, 'closed': 129, 'end': 49, 'reminded': 36}),
}
STARTUPS = {
    'the console fails once':
        (True, 'clock | clock | poll | tail | roads | said | sleep 0.25 | clock | poll | tail | roads | said | sleep 0.25 | clock | poll | tail | sleep 0.25 | clock | poll | tail | poll'),
    'the console fails with the marker there':
        (True, 'clock | clock | poll | tail | roads | said | sleep 0.25 | clock | poll | tail | roads | said | poll'),
    'phase and marker in one tail':
        (True, 'clock | clock | poll | tail | sleep 0.25 | clock | poll | tail | roads | said | poll'),
    'dead between the marker and the second look':
        (False, 'clock | clock | poll | tail | poll'),
    'dead at once':
        (False, 'clock | clock | poll'),
    'the second look fails':
        (True, 'clock | clock | poll | tail | poll | sleep 0.25 | clock | poll | tail | poll'),
    'the first look fails':
        ('OSError: poll', 'clock | clock | poll'),
    'the console raises something else':
        ('ValueError: console', 'clock | clock | poll | tail | roads | said'),
    'never ready':
        (False, 'clock | clock | poll | tail | a | said | sleep 0.25 | clock | poll | tail | b | said | sleep 0.25 | clock | poll | tail | a | said | sleep 0.25 | clock | poll | tail | sleep 0.25 | clock | poll | tail | sleep 0.25 | clock'),
    'no time':
        (False, 'clock | clock'),
}
STARTED = ('ce830ae3bc2bc8d66e5edb4f', {'False': 176, 'True': 124})
PIDS = {
    'by the first word: no link read':
        ([12, 7], '12 cmdline | 7 cmdline'),
    'by the link':
        ([5], '5 cmdline | 5 exe | 6 cmdline | 6 exe'),
    'gone before the command line':
        ([6], '5 cmdline | 6 cmdline'),
    'gone before the link':
        ([8], '5 cmdline | 5 exe | 6 cmdline | 6 exe | 8 cmdline'),
    'a folder that is no UTF-8':
        ([5, 6], '5 cmdline | 5 exe | 6 cmdline'),
    'a kernel thread':
        ([4], '2 cmdline | 2 exe | 3 cmdline | 3 exe | 4 cmdline | 4 exe'),
    'a helper of the game':
        ([], '5 cmdline | 6 cmdline | 6 exe'),
    'names that are no numbers':
        ([7], '007 cmdline'),
    'another error':
        ('ValueError: odd', '5 cmdline | 6 cmdline'),
}
CONNECTED = {
    'tcp':
        (True, '/proc/net/tcp'),
    'tcp not readable, tcp6 connected':
        (True, '/proc/net/tcp | /proc/net/tcp6'),
    'neither readable':
        (False, '/proc/net/tcp | /proc/net/tcp6'),
    'listening only':
        (False, '/proc/net/tcp | /proc/net/tcp6'),
    'another port':
        (False, '/proc/net/tcp | /proc/net/tcp6'),
    'no port':
        ('IndexError: list index out of range', '/proc/net/tcp'),
    'no number':
        ("ValueError: invalid literal for int() with base 16: 'B9FX'", '/proc/net/tcp'),
    'no number, not connected':
        (True, '/proc/net/tcp | /proc/net/tcp6'),
    'windows':
        (False, ''),
}
ALIVE = {
    'None True':
        (True, 'pids | connection'),
    'None False':
        (None, 'pids | connection'),
    'None None':
        (None, 'pids | connection'),
    '[] True':
        (True, 'pids | connection'),
    '[] False':
        (False, 'pids | connection'),
    '[] None':
        (False, 'pids | connection'),
    '[1] True':
        (True, 'pids'),
    '[1] False':
        (True, 'pids'),
    '[1] None':
        (True, 'pids'),
}
LOOKS = {
    'windowless, no game':
        (None, 'pids'),
    'windowless, not known':
        (None, 'pids'),
    'windowless, a window':
        (False, 'pids | window'),
    'windowless, a window not known':
        (False, 'pids | window'),
    'windowless twice':
        (True, 'pids | window | sleep 15.0 | pids | window'),
    'windowless, then a window':
        (False, 'pids | window | sleep 15.0 | pids | window'),
    'windowless, then gone':
        (False, 'pids | window | sleep 15.0 | pids'),
    'windowless, then not known':
        (False, 'pids | window | sleep 15.0 | pids | window'),
    'still running':
        (True, 'alive | sleep 1.5 | alive | sleep 1.5 | alive | sleep 1.5 | alive'),
    'still running, a whole number of steps':
        (True, 'alive | sleep 1 | alive | sleep 1 | alive'),
    'closing':
        (False, 'alive | sleep 1.5 | alive | sleep 1.5 | alive'),
    'still running, not known':
        (False, 'alive'),
    'still running, no wait':
        (True, 'alive'),
}
HANDOFFS = {
    'the game is there':
        (('started', None), 'clock | ask | meanwhile | clock | alive | log | sleep 0.5 | clock | alive'),
    'Steam not running':
        (('direct', 'proc'), "steam up |   (Steam is not running: it starts first, then the game) | clock | ask | meanwhile | clock | alive | log | sleep 0.5 | clock | alive | log | sleep 0.5 | clock | alive | log | sleep 0.5 | clock | alive | log | no word from Steam about the game yet: asking it again | retry | sleep 0.5 | clock | alive | log | Steam did not start the game within 120 s: starting BeamNG.drive directly (without Steam Input and Steam's overlay) | direct"),
    'Steam running':
        (('direct', 'proc'), "steam up | clock | ask | meanwhile | clock | alive | log | sleep 0.5 | clock | alive | log | sleep 0.5 | clock | alive | log | no word from Steam about the game yet: asking it again | retry | sleep 0.5 | clock | alive | log | sleep 0.5 | clock | alive | log | Steam did not start the game within 30 s: starting BeamNG.drive directly (without Steam Input and Steam's overlay) | direct"),
    'not known whether Steam runs':
        (('direct', 'proc'), "steam up | clock | ask | meanwhile | clock | alive | log | sleep 0.5 | clock | alive | log | sleep 0.5 | clock | alive | log | no word from Steam about the game yet: asking it again | retry | sleep 0.5 | clock | alive | log | sleep 0.5 | clock | alive | log | Steam did not start the game within 30 s: starting BeamNG.drive directly (without Steam Input and Steam's overlay) | direct"),
    'no direct start':
        (('none', None), "clock | ask | clock | alive | log | sleep 0.5 | clock | alive | log | sleep 0.5 | clock | alive | log | no word from Steam about the game yet: asking it again | retry | sleep 0.5 | clock | alive | log | sleep 0.5 | clock | alive | log | Steam did not start the game within 30 s: starting BeamNG.drive directly (without Steam Input and Steam's overlay) | direct"),
    'started, nothing after it':
        (('started', None), 'clock | ask | meanwhile | clock | alive | log | sleep 0.5 | clock | alive | log | synchronizing your Steam Cloud saves'),
    'steps before it are said':
        (('started', None), "clock | ask | meanwhile | clock | alive | log | sleep 0.5 | clock | alive | log | synchronizing your Steam Cloud saves | updating BeamNG.drive first (Steam's Downloads page shows how far)"),
    'a question in Steam':
        (('steam', None), "clock | ask | meanwhile | clock | alive | log | sleep 0.5 | clock | alive | log | sleep 0.5 | clock | alive | log | waiting for you in Steam's window (SyncConflict): answer it there and the game starts"),
    'a question answered':
        (('steam', None), 'clock | ask | meanwhile | clock | alive | log | sleep 0.5 | clock | alive | log | sleep 0.5 | clock | alive | log'),
    'the asking fails':
        ('OSError: steam', 'clock | ask'),
    'the retry fails':
        ('OSError: steam', 'clock | ask | meanwhile | clock | alive | log | sleep 0.5 | clock | alive | log | sleep 0.5 | clock | alive | log | no word from Steam about the game yet: asking it again | retry'),
    'a stop in the direct start':
        ('Stop: the player', "clock | ask | meanwhile | clock | alive | log | sleep 0.5 | clock | alive | log | no word from Steam about the game yet: asking it again | retry | Steam did not start the game within 30 s: starting BeamNG.drive directly (without Steam Input and Steam's overlay) | direct"),
}
HANDED = ('642ac39827696d6fa6c53827', {"('direct', 'proc')": 74, "('none', None)": 60, "('started', None)": 100, "('steam', None)": 166})
SHADERS = {
    'no other game':
        (False, "the last start's record is not readable", True, 'stamp False, store True', 'asked: stamp False, store True'),
    'no other game, no stamp':
        (False, 'no earlier start that ended well is on record', True, 'stamp False, store True', 'asked: stamp False, store True'),
    'another game':
        (False, 'another game seems to be running', False, 'stamp False, store True', 'asked: stamp False, store True'),
    'not known':
        (False, 'another game seems to be running', False, 'stamp False, store True', 'asked: stamp False, store True'),
    'the question fails':
        (False, 'the check failed (OSError: tasks)', False, 'stamp False, store True', 'asked: stamp False, store True'),
    'a stop inside the question':
        ('Stop: the player', 'nothing was checked', False, 'stamp False, store True', 'asked: stamp False, store True'),
    'no user folder named: not asked':
        (False, "the shader store's place cannot be used (which user folder the game uses is not known)", False, 'stamp True, store True', ''),
    'another user folder: not asked':
        (False, "the shader store's place cannot be used (the game uses another user folder, <root>/lib/current)", False, 'stamp True, store True', ''),
}


def asked_by_name(cases):
    return {name: case() for name, case in cases.items()}


def tables():
    return {
        "FOLLOWED": {**asked_by_name(FOLLOW), **{
            f"{'windows' if w else 'linux'}, {'our server' if s else 'no server'}": followed(w, s)
            for w in (True, False) for s in (True, False)}},
        "STARTUPS": asked_by_name(STARTUP), "STARTED": started(), "PIDS": asked_by_name(PROCESSES),
        "CONNECTED": asked_by_name(CONNECTIONS), "ALIVE": asked_by_name(ALIVES), "LOOKS": asked_by_name(LOOK),
        "HANDOFFS": asked_by_name(HANDOFF), "HANDED": handed(), "SHADERS": asked_by_name(SHADER_CASES)}


class Guarded:
    """The real native module, or one of its objects, that takes plain values only: with a callback, a wait could run
    under a native call, and a launcher that exits then waits for it (test_exit_guard.py)."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        value = getattr(self._inner, name)
        if not callable(value):
            return value

        def call(*args):
            refuse_callbacks(args)
            got = value(*args)
            return Guarded(got) if type(got).__name__.endswith(("Watch", "Check")) else got
        return call


class PortCase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        real = launcher.apppaths.launcher_kernel
        self.enterContext(mock.patch.object(
            launcher.apppaths, "launcher_kernel",
            lambda abi, *a: Guarded(real(abi, *a)) if abi in (*WAITS, *SHADER) else real(abi, *a)))

    def same(self, cases, want):
        self.assertLessEqual(set(cases), set(want))
        for name, case in cases.items():
            with self.subTest(name):
                self.assertEqual(case(), want[name])


@needs(WAITS)
class WaitsTest(PortCase):
    def test_wait_for_game(self):
        self.same(FOLLOW, FOLLOWED)

    def test_wait_for_game_made_up_runs(self):
        for windows in (True, False):
            for owned in (True, False):
                name = f"{'windows' if windows else 'linux'}, {'our server' if owned else 'no server'}"
                with self.subTest(name):
                    self.assertEqual(followed(windows, owned), FOLLOWED[name])

    def test_the_launch_window_is_not_asked_after_a_game(self):
        for windows in (True, False):
            for seed in range(1, 201):
                _got, trace = long_follow(windows, True, seed)
                self.assertNotIn("dialog", trace.partition("alive True")[2], (windows, seed))

    def test_wait_server_ready(self):
        self.same(STARTUP, STARTUPS)
        self.assertEqual(started(), STARTED)

    def test_game_pids(self):
        self.same(PROCESSES, PIDS)

    def test_game_connected(self):
        self.same(CONNECTIONS, CONNECTED)

    def test_game_alive(self):
        self.same(ALIVES, ALIVE)

    def test_windowless_game_and_game_still_running(self):
        self.same(LOOK, LOOKS)

    def test_steam_handoff(self):
        self.same(HANDOFF, HANDOFFS)
        self.assertEqual(handed(), HANDED)

    def test_the_dialog_request_changes_nothing(self):
        """GameWatch.poll's "dialog" is a request: asked again as often as the caller likes, answered once."""
        watch = FAST._ef.GameWatch(0.0, True, (180, 30, 8, 120, 5))
        self.assertEqual([watch.poll(200.0, False, False, None) for _ in range(3)], ["dialog"] * 3)
        self.assertEqual([watch.poll(200.0, False, False, False) for _ in range(2)], ["remind", "wait"])
        self.assertEqual((watch.poll(201.0, False, True, None), watch.poll(202.0, False, False, None)), ("wait", "wait"))
        self.assertEqual((watch.poll(209.0, False, False, None), watch.poll(210.0, False, False, None)),
                         ("wait", "closed"))


@unittest.skipIf(os.name == "nt", "the shader store's check is native Linux only (shaderstamp.rs is cfg(unix))")
class ShaderQuestionTest(PortCase):
    @needs(SHADER)
    def test_against_the_old_check(self):
        self.same(SHADER_CASES, SHADERS)

    @needs(SHADER)
    def test_a_second_finish_raises(self):
        native = launcher.apppaths.launcher_kernel("SHADER_STAMP_ABI", "the test", 4)
        check = native.shader_stamp_prepare(("/nowhere", "/nowhere", "mod", [], ["x"], []), 5.0)
        self.assertIs(check.needs_probe, False)
        proven, why, record = check.finish(True)
        self.assertEqual((proven, record), (False, None))
        self.assertIn("the shader store's place cannot be used", why)
        with self.assertRaisesRegex(RuntimeError, "already finished"):
            check.finish(True)
        self.assertIs(check.needs_probe, False)


class ShaderBridgeTest(unittest.TestCase):
    """_ShaderCheck alone, its native part a stand-in: any system, any module."""

    def check(self, probe, answer):
        def finish(alone):
            self.told.append(alone)
            return False, "why", None

        self.told = []
        part = PlainKernel(finish=finish)
        part.needs_probe = probe
        kernel = PlainKernel(shader_stamp_prepare=lambda what, seconds: part, shader_stamp_forget=lambda user: None)

        def question():
            self.assertIsNone(kernel.inside)
            part.idle("question")
            if isinstance(answer, BaseException):
                raise answer
            return answer

        with mock.patch.object(launcher.apppaths, "launcher_kernel", return_value=kernel):
            try:
                got = launcher.ShaderStore._native().shader_stamp_begin(("game",), question, 5.0)
            except (OSError, Stop) as e:
                got = type(e)
        return got, kernel.log + part.log, self.told

    def test_the_question_is_asked_once_between_the_parts(self):
        for answer in (True, False):
            self.assertEqual(self.check(True, answer),
                             ((False, "why", None), ["shader_stamp_prepare", "question", "finish"], [answer]))

    def test_an_early_refusal_asks_nothing(self):
        self.assertEqual(self.check(False, True), ((False, "why", None), ["shader_stamp_prepare", "finish"], [False]))

    def test_an_error_or_a_stop_goes_up_before_finish(self):
        for error in (OSError("tasks"), Stop("the player")):
            self.assertEqual(self.check(True, error), (type(error), ["shader_stamp_prepare", "question"], []))


class ModuleTest(unittest.TestCase):
    """The launcher and its native module from different sources."""

    def module(self, **markers):
        """The launcher's kernels asked of a module with these markers."""
        kernel = launcher.apppaths.launcher_kernel
        kernel.cache_clear()                # (it remembers the module it found)
        self.addCleanup(kernel.cache_clear)
        # (the two road_swap names: fast.require asks for them too)
        self.enterContext(mock.patch.object(FAST, "_ef", types.SimpleNamespace(
            VERSION=742, road_swap_snapshot=lambda: None, ROAD_SWAP_SNAPSHOT_VERSION=2, **markers)))

    def test_an_older_module_is_refused_before_anything_is_asked(self):
        self.module(GAME_LIFECYCLE_ABI=1, LAUNCH_MONITOR_ABI=1, STEAM_ECHO_ABI=1, SHADER_STAMP_ABI=3)

        def refused(*_a):
            raise AssertionError("asked")

        process = types.SimpleNamespace(poll=refused)
        for marker, call in (
                ("GAME_LIFECYCLE_ABI 2", lambda: launcher.wait_for_game(process, process)),
                ("GAME_LIFECYCLE_ABI 2", launcher.game_alive),
                ("LAUNCH_MONITOR_ABI 2", lambda: launcher.wait_server_ready(process, "log")),
                ("STEAM_ECHO_ABI 2", lambda: launcher.steam_handoff(*[refused] * 6))):
            with self.subTest(marker), self.assertRaisesRegex(FAST.NativeMissing, marker), \
                    patched(IS_WIN=False, listdir=refused, _startup_tail=refused):
                call()

    def test_an_older_shader_check_passes_the_flag(self):
        self.module(SHADER_STAMP_ABI=3)
        shader = launcher.ShaderStore("nowhere")
        self.assertIs(shader.may_load([], "game", []), False)
        self.assertIn("the check failed (NativeMissing: the shader store check needs SHADER_STAMP_ABI 4", shader.why)

    def test_the_current_module_is_taken(self):
        self.module(**WAITS, **SHADER)
        for getter in (launcher._game_lifecycle, launcher._launch_monitor, launcher._steam_watch_kernel):
            self.assertIs(getter(), FAST._ef)

    @unittest.skipIf(getattr(FAST._ef, "VERSION", 0) < 742, "needs a native module of 742 or newer")
    def test_module_742_has_the_steps(self):
        """A 742 built before these PRs passes the version check: it must not turn the tests above into skips."""
        want = {**WAITS, **({} if os.name == "nt" else SHADER)}
        self.assertEqual({name: getattr(FAST._ef, name, None) for name in want}, want)


if __name__ == "__main__":
    if OLD:
        assert Path(launcher.__file__).parent == Path(OLD).resolve() == Path(FAST._ef.__file__).resolve().parents[1]
        for table, rows in tables().items():
            if isinstance(rows, tuple):
                print(f"{table} = {rows!r}")
                continue
            print(table + " = {")
            for key, row in rows.items():
                print(f"    {key!r}:\n        {row!r},")
            print("}")
    else:
        unittest.main()
