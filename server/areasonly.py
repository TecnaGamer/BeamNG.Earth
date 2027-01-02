"""The saved areas made without a game (launcher.py --cache-areas: BNGEARTH_CACHE_AREAS=full or half in the server's
environment): the server downloads and builds every saved area that is not done (areas.py), each in fast mode, says how
far it is in a small file the launcher's window reads (status_path, watch), and is stopped by the launcher when all is
done.

What the game tells a server at its hello and is part of a road tile's key (town signs, German junction signs, the
roads' wear) comes from the settings file instead: built under other keys the tiles would never be found in play, so
nothing is built when it cannot be read. A game that connects meanwhile is served as ever: fast mode ends, so that its
physics are not paused, the areas held until the game is closed wait, and the others go on in the background.

Without an internet connection (no server reached in a pass, which then builds nothing either), or with nothing made for IDLE_S, the run ends and says
that it goes on the next time.

Without it nothing here runs."""
import json
import logging
import os
import sys
import threading
import time

log = logging.getLogger("earthd.areasonly")

START_S = 20.0          # the server's own start (pools, the data builds' manifests) goes first
TICK_S = 5.0
CALM_S = 60.0           # nothing left to do for this long: done
RECHECK_S = 900.0       # the done areas' stamps (Areas.recheck) are waited for at most this long
IDLE_S = 7200.0         # nothing made for this long (offline, a host's day used up): the run ends
SAY_S = 60.0            # watch: the progress at most this often
SILENT_S = 600.0        # watch: no word from the server for this long is said
RUNNING_S = 60.0        # running: a status older than this is an earlier run's
ENV = "BNGEARTH_CACHE_AREAS"
MODES = ("full", "half")        # half: half the processes (a cooler, quieter PC; about twice as long)
# the settings of the road tiles' keys: (setting, Server method, its values)
SETTINGS = (("townSigns", "set_towns", (True, False)), ("germanJunctionSigns", "set_dej", (True, False)),
            ("roadDetail", "set_road_wear", ("off", "basic", "full")))


PHASES = {"world": "building the world", "trees": "adding trees", "far": "adding the skyline"}


HELD = "held:"                  # before the mode: a run the launcher started for held areas, not the player


def mode():
    """"full", "half" or None: a server with a game."""
    v = os.environ.get(ENV, "").removeprefix(HELD)
    return v if v in MODES else None


def asked():
    """Did the player ask for this run (--cache-areas)?"""
    return mode() is not None and not os.environ.get(ENV, "").startswith(HELD)


def status_path():
    sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    import apppaths
    return os.path.join(apppaths.data_dir(), "cache_areas.json")


def forget(status=None):
    """The status file of an earlier run gone, before a server is started."""
    try:
        os.remove(status or status_path())
    except OSError:
        pass


def running(status=None):
    """Is a run without the game going on now (its status file, written every TICK_S)?"""
    try:
        with open(status or status_path(), encoding="utf-8") as f:
            d = json.load(f)
        return not d["done"] and abs(time.time() - float(d["at"])) < RUNNING_S
    except (OSError, ValueError, KeyError, TypeError):
        return False


def take_settings(server, d):
    """The settings file d ({setting: value}) given to the server as the mod would. None, or why it cannot be used."""
    if not d:
        return "the game's settings file cannot be read"
    for name, method, values in SETTINGS:
        v = d.get(name)
        if v is None:
            continue                    # (never saved: the server starts with the mod's default)
        if not any(type(v) is type(x) and v == x for x in values):
            return f"the setting {name} is not understood"
        getattr(server, method)(v)
    return None


class Runner:
    """One server's run: areas._next asks take() for each area it is about to start."""

    def __init__(self, areas, user_dir, status=None):
        self.areas, self.s, self.user_dir = areas, areas.s, user_dir
        self.status = status or status_path()
        self.asked = asked()
        self.t0, self.began = time.monotonic(), time.time()
        self.ready = threading.Event()
        self.why = None                 # why nothing is built
        self.notes = []                 # lines for the window, each said once
        self.calm = None
        self.made = time.monotonic()
        self.done = False
        self.left = False               # it ended with areas not done
        self._ours = None               # the area whose fast mode is this run's

    def start(self):
        threading.Thread(target=self._run, name="areas-only", daemon=True).start()
        return self

    def alone(self):
        return not list(getattr(self.s, "connections", ()) or ())

    def note(self, text, logged=None):
        """A line for the window; logged: the server.log's where text names an area (its end goes into the player's
        reports, which hold no area names)."""
        log.info("%s", logged or text)
        self.notes.append(text)

    # --- the areas' thread ------------------------------------------------------------------------
    def may_start(self):
        """Before an area is picked: the server's start waited for and the settings taken, once."""
        if not self.ready.is_set():
            while time.monotonic() - self.t0 < START_S and not self.areas.closed:
                time.sleep(0.05)
            if self.alone():            # (a game that is there already has told the server itself)
                try:
                    import experimental
                    self.why = take_settings(self.s, experimental.read_settings(self.user_dir))
                except Exception as e:
                    self.why = f"{type(e).__name__}: {e}"
                if self.why:
                    self.note(f"Nothing is built: {self.why}")
            self.ready.set()
        return self.why is None or not self.alone()

    def take(self, a):
        """Area a is next: in fast mode, unless a game is there."""
        if self.alone() and not self.areas.is_fast(a) and self.areas.command(a["id"], "fast"):
            self._ours = a["id"]

    # --- its own thread ---------------------------------------------------------------------------
    def look(self):
        """(the window's lines, is anything left to do)"""
        lines, waiting, unsure = [], 0, False
        for a in self.areas.progress():
            if a["paused"]:
                continue
            if a["complete"]:
                unsure = unsure or not a["checked"]
            elif a["later"]:            # (no server was reached: the next run)
                continue
            elif a["state"] == "running" and a["total"]:
                what = PHASES.get(a["phase"], "downloading")
                lines.append(f"{a['name']}: {what}, {100 * a['done'] // a['total']} %"
                             + (f" ({a['msg']})" if a["msg"] else ""))
            elif a["msg"] or a["state"] == "checking":
                lines.append(f"{a['name']}: {a['msg'] or a['state']}")
            else:
                waiting += 1
        if waiting and lines:
            lines.append(f"{waiting} more after that")
        return lines, bool(lines or waiting) or (unsure and time.monotonic() - self.t0 < RECHECK_S)

    def tick(self):
        if self.done or not self.ready.is_set():
            return
        if not self.alone():
            if self._ours is not None and self.areas.fast_id == self._ours:
                self.areas.command(self._ours, "slow")
                self.note("The game is there: the areas go on in the background, the held ones when it is closed")
            self._ours = self.calm = None
            self.made = time.monotonic()
            return
        if self.why is not None:
            self.done = True
            return
        if time.monotonic() - self.made >= IDLE_S and self.areas.current is None and self.look()[1]:
            self.note("Nothing could be made for a long time")
            self.left = self.done = True
        elif self.look()[1] or self.areas.current is not None:
            self.calm = None
        elif self.calm is None:
            self.calm = time.monotonic()
        elif time.monotonic() - self.calm >= CALM_S:
            for a in self.areas.progress():
                if (a["complete"] or a["later"]) and a["msg"] and not a["paused"]:
                    self.note(f"{a['name']}: {a['msg']}", f"areas: {a['id']} ends with a note")
                    self.left = self.left or a["later"]
            self.done = True

    def write(self):
        """The status for the launcher; False: not written."""
        doc = {"began": self.began, "at": time.time(), "notes": self.notes[-50:], "count": len(self.notes),
               "now": self.look()[0] if self.ready.is_set() and not self.done and self.alone() else [],
               "done": self.done, "ok": self.why is None and not self.left}
        try:
            os.makedirs(os.path.dirname(self.status), exist_ok=True)
            tmp = f"{self.status}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(doc, f)
            os.replace(tmp, self.status)
            return True
        except OSError as e:            # (the launcher reads it at that moment, on Windows: the next one)
            log.debug("status: %s", e)
            return False

    def _run(self):
        while not self.areas.closed:
            told = False
            try:
                if not self.done:
                    self.tick()
                told = self.write()
            except Exception:
                log.exception("areas without the game")
            if self.areas.current is not None:
                self.made = time.monotonic()
            keep_awake(not self.done and self.alone() and time.monotonic() - self.made < IDLE_S)
            if self.done and told:      # (the launcher waits for that last word: said until it is written)
                break
            time.sleep(TICK_S)
        keep_awake(False)


def keep_awake(on):
    """Windows does not go to sleep by itself while on (the calling thread's wish, gone with it; the screen may)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        f = ctypes.windll.kernel32.SetThreadExecutionState
        f.argtypes, f.restype = [ctypes.c_uint32], ctypes.c_uint32
        f(0x80000001 if on else 0x80000000)         # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    except Exception:
        pass


# --- the launcher's side --------------------------------------------------------------------------
def watch(server, say, status=None):
    """The server's progress said in the launcher's window until all is done (True: every area made or its trouble said)
    or the server has ended (False)."""
    status = status or status_path()
    t0, seen, heard_at, said, last = time.time(), 0, None, -1e9, None
    heard, quiet = time.monotonic(), False
    while server.poll() is None:
        try:
            with open(status, encoding="utf-8") as f:
                d = json.load(f)
            if float(d["began"]) < t0 - 60:
                d = None                # (an earlier run's)
        except (OSError, ValueError, KeyError, TypeError):
            d = None
        now = time.monotonic()
        if d is not None:
            if d["at"] != heard_at:
                heard_at, heard, quiet = d["at"], now, False
            new = int(d["count"]) - seen
            for text in d["notes"][-new:] if new > 0 else ():
                say(time.strftime("%H:%M  ") + text)
            seen = int(d["count"])
            if d["now"] and now - said >= (SAY_S if d["now"] != last else 10 * SAY_S):
                said, last = now, d["now"]
                for text in d["now"]:
                    say(time.strftime("%H:%M  ") + text)
            if d["done"]:
                return bool(d["ok"])
        if now - heard > SILENT_S and not quiet:
            quiet = True
            say("No word from the world server for 10 minutes: its log says more.")
        time.sleep(1.0)
    return False
