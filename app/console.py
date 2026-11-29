"""The launcher's screen: one compact, coloured report instead of a wall of text.

The launcher, the installer and ``start.py`` print through this module, so a start reads the same everywhere:

    BeamNG.Earth 1.10.1-beta          real Earth, streamed · discord.gg/tgf
    ────────────────────────────────────────────────────────────────────────
     ✓ mod      up to date
     ✓ sky      patched
     • server   starting on port 47613
     ○ game     waiting for BeamNG.drive

``✓`` done, ``•`` working (with a spinner while it lasts), ``○`` waiting, ``!`` attention, ``✗`` stopped. Colour is
used for the wordmark, progress marks and tagged server alerts, so redirected logs stay readable. It is switched off
when the output is not a terminal, when ``NO_COLOR`` is set or when ``TERM=dumb``.
"""
import os
import sys
import threading
import time

RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
CYAN = "\x1b[36m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
RED = "\x1b[31m"

MARKS = {"ok": ("✓", GREEN), "busy": ("•", CYAN), "wait": ("○", DIM), "warn": ("!", YELLOW),
         "bad": ("✗", RED), "info": ("·", DIM)}
# the same marks where the console's code page has no glyph for them (a Windows console on cp437 / cp1252)
ASCII = {"ok": ("+", GREEN), "busy": ("*", CYAN), "wait": (".", DIM), "warn": ("!", YELLOW),
         "bad": ("x", RED), "info": ("-", DIM)}
LABEL = 14          # label column; two extra spaces separate it from the value
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
SPIN_ASCII = "|/-\\"


def _writable(stream, text):
    """Whether the stream can write text (a Windows console on an old code page cannot)."""
    enc = getattr(stream, "encoding", None) or "utf-8"
    try:
        text.encode(enc)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def _windows_vt(stream):
    """Ask Windows' console for ANSI escape support (Windows 10 1511+); False elsewhere or when refused."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11 if stream is sys.stdout else -12)
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        if mode.value & 0x0004:                 # ENABLE_VIRTUAL_TERMINAL_PROCESSING, already on
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


class Screen:
    """Writes the launch report. One instance per process (module-level ``screen``)."""

    def __init__(self, stream=None, colour=None):
        self._stream = stream                # None: whatever sys.stdout is at the time of writing (a redirect counts)
        probe = stream or sys.stdout
        if colour is None:
            colour = (hasattr(probe, "isatty") and probe.isatty() and not os.environ.get("NO_COLOR")
                      and os.environ.get("TERM", "") != "dumb" and _windows_vt(probe))
        self.colour = bool(colour)
        self.marks = MARKS if _writable(probe, "✓•○✗·") else ASCII

    @property
    def stream(self):
        return self._stream or sys.stdout

    # --- primitives -------------------------------------------------------------------------------------
    def _paint(self, text, *codes):
        if not self.colour or not codes:
            return text
        return "".join(codes) + text + RESET

    @staticmethod
    def _label(label):
        return f"{str(label).rstrip():<{LABEL}}  "

    def write(self, text=""):
        try:
            self.stream.write(text + "\n")
            self.stream.flush()
        except (OSError, ValueError):            # the terminal window already closed
            pass

    def narrow(self):
        """The width lines are wrapped to (a narrow terminal is honoured)."""
        try:
            return max(40, min(100, os.get_terminal_size(self.stream.fileno()).columns - 2))
        except (OSError, ValueError, AttributeError):
            return 78

    # --- the screen -------------------------------------------------------------------------------------
    def banner(self, version, tagline="real Earth, streamed · discord.gg/tgf"):
        """The wordmark once, then a rule: the whole header is three lines at most."""
        self.write("")
        self.write("  " + self._paint("BeamNG.Earth", BOLD) + " " + self._paint(version, DIM)
                   + "    " + self._paint(tagline, DIM))
        self.write("  " + self._paint("─" * self.narrow(), DIM))
        self._banner_done = True

    def step(self, label, value="", state="ok"):
        """One line of the start's progress: a mark, the label, the value."""
        mark, colour = self.marks.get(state, self.marks["info"])
        text = str(value)
        if state == "wait":
            text = self._paint(text, DIM)
        self.write("  " + self._paint(mark, colour) + " " + self._label(label) + text)

    def note(self, text=""):
        """A remark under the current step (indented, dim): one line, the detail that matters."""
        if text:
            self.write("    " + self._paint(text, DIM))
        else:
            self.write("")

    def block(self, head, lines, state="warn"):
        """Something the player has to read: a heading and its wrapped lines, set apart and short."""
        import textwrap
        mark, colour = self.marks.get(state, self.marks["info"])
        self.write("")
        self.write("  " + self._paint(mark + " ", colour) + self._paint(head, BOLD))
        for line in lines:
            for part in textwrap.wrap(line, self.narrow() - 4) or [""]:
                self.write("    " + part)
        self.write("")

    def rule(self):
        self.write("  " + self._paint("─" * self.narrow(), DIM))

    # --- the spinner -------------------------------------------------------------------------------------
    def waiting(self, label, value=""):
        """A spinner on a terminal while the work goes on; a plain line in a log. Use as ``with``."""
        return _Waiting(self, label, value)


class _Waiting:
    def __init__(self, screen, label, value):
        self.screen, self.label, self.value = screen, label, value
        self.t0 = 0.0
        self.thread = None
        self.stop = threading.Event()

    def __enter__(self):
        self.t0 = time.perf_counter()
        s = self.screen
        if s.stream.isatty():               # (a spinner only where a cursor can go back over the line)
            s.write("  " + s._paint(s.marks["busy"][0], CYAN) + " " + s._label(self.label) + str(self.value))
            self.thread = threading.Thread(target=self._spin, name="spinner", daemon=True)
            self.thread.start()
        else:
            s.write("  " + s._label(self.label) + str(self.value) + " ...")
        return self

    def _spin(self):
        s = self.screen
        frames = SPIN if s.marks is MARKS else SPIN_ASCII
        i = 0
        while not self.stop.wait(0.09):
            frame = frames[i % len(frames)]
            i += 1
            try:
                s.stream.write("\r  " + s._paint(frame, CYAN) + " " + s._label(self.label) + str(self.value))
                s.stream.flush()
            except (OSError, ValueError):
                return

    def done(self, value=None, state="ok"):
        """Settle the line: the mark, the final value and how long it took (a second or more)."""
        self.stop.set()
        s = self.screen
        if value is not None:
            self.value = value
        took = time.perf_counter() - self.t0
        tail = f"  ({took:.1f} s)" if took >= 1.0 else ""
        mark, colour = s.marks.get(state, s.marks["info"])
        if self.thread is not None:
            self.thread.join(timeout=0.5)
            try:
                s.stream.write("\r")
            except (OSError, ValueError):
                pass
        s.write("  " + s._paint(mark, colour) + " " + s._label(self.label) + str(self.value)
                + s._paint(tail, DIM))

    def __exit__(self, *exc):
        if not self.stop.is_set():
            self.done(state="bad" if exc and exc[0] else "ok")
        return False


screen = Screen()
