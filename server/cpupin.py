"""Separate cores for the world server and the game (Linux; a recorded session 2026-10-15, Las Vegas: whenever the
server's workers were busy the game fell to 12-24 fps with its physics at 0.5-0.9 of real time, even at idle
scheduling priority: the workers ran on the other half of the game's physical cores, hyperthreads sharing the cores'
execution units and caches. With the server on two cores and the game on the other six: 51-56 fps and the physics at
real time while the server worked; the server alone pinned did not help, the game's threads still landed there).

Windows too (KyzoFox 1.5.56): the same split through kernel32 (process affinity masks, which the worker processes
inherit; the cores from GetLogicalProcessorInformation). Before, a Windows server only lowered its priority class,
and on a 6-core laptop (i5-11400H) the CPU sat at 100 % with the game at 17-20 fps; the user fell through a bridge
whose tiles came 19-47 s late. BNGE_SERVER_CORES=<n> sets how many physical cores the server gets.

    s = start_split(share)      # once, at the server process's start (earthd.main): planned and put on the server
    s.server, s.game, s.cap     # the CPU sets (None, None when not split) and BNGE_NATIVE_THREADS' value
    pin_game(s.game)            # every thread of the running game

Two classes of cores (Intel since the 12th generation; tq256-259): the class-aware plan (plan_split) is used only where
it can be put on the whole server process at once and is read back as asked (Linux: the process has one thread;
Windows: its process affinity mask, no CPU Sets on it); anything else, an unclear detection included, is the split of
one class as it always was. The plan is made once, from the CPU set the process started on.
"""
import json
import math
import os
import re
import sys
from collections import namedtuple

EXE = "BeamNG.drive.x64"
WIN = sys.platform == "win32"
WIN_EXE = EXE.lower() + ".exe"
SERVER_SHARE = 0.25         # of the physical cores, at least one, never more than half


TOPOLOGY_ID = re.compile(r"(-1|0|[1-9][0-9]{0,9})\n")    # a topology id file: the kernel's "%d\n" (-1: unknown), its
                                                            # final LF too (round 16, Codex r259t P3-4: "2" is short)


def _read_id(path):
    """(strict, dev) ids of ONE read of a topology file (tq259 round 9, Codex r259n P3 #7). dev: int() of the text as
    dev read it (default encoding; int() takes "00", " 0", "+0", "0_0", "0\\r\\n"), None when int() refuses it: the
    one-class split's grouping, dev's. strict: that id only where the text is the kernel's own "%d\\n" form within its
    int (design review r259g F6, Codex r259j #9), else None: the class plan's check (never a class plan over such a
    read). newline="": no translation, "1\\r\\n" is not the kernel's."""
    with open(path, newline="") as f:
        text = f.read()
    try:
        n = int(text)
    except ValueError:
        return None, None
    return (n if TOPOLOGY_ID.fullmatch(text) and n <= 2147483647 else None), n


def _topology_id(path):
    """The id in a topology file, None when it cannot be read or is not the kernel's own decimal form (tq259 round 7,
    design review r259g F6: int() took "0_1", "+1", " 1" and "01"; never a class plan over such a read)."""
    return _read_id(path)[0]


def _core_keys(cpu):
    """((package, core) strict or None, (package, core) dev's or None) of a Linux CPU, each file read once."""
    base = f"/sys/devices/system/cpu/cpu{cpu}/topology/"
    try:
        core = _read_id(base + "core_id")
        pkg = _read_id(base + "physical_package_id")
    except (OSError, ValueError):
        return None, None
    strict = None if core[0] is None or pkg[0] is None else (pkg[0], core[0])
    return strict, (None if core[1] is None or pkg[1] is None else (pkg[1], core[1]))


def _core_of(cpu):
    """(physical_package_id, core_id) of a Linux CPU, None when either cannot be read or is malformed (decide: "core
    topology unreadable", the split of one class); -1 is the kernel's unknown, kept (decide's _sentinel)."""
    return _core_keys(cpu)[0]


class _Topo(dict):
    """{cpu: strict (package, core) or None}: decide's checks; .legacy {cpu: dev's key or None} of the same read:
    _group's (round 9, Codex r259n P3 #7: the split of one class is dev's grouping, whatever strictness says)."""
    legacy = None


def _topology(cpus):
    """_Topo of the CPUs (Linux): each CPU's files read once (tq259 round 3: the check and the grouping are of this
    one read, never of two; round 9: the strict and dev's keys both of it)."""
    topo = _Topo()
    topo.legacy = {}
    for cpu in cpus:
        topo[cpu], topo.legacy[cpu] = _core_keys(cpu)
    return topo


def _group(topo):
    """[(core key, [cpu ids])] in core order from a _topology read, grouped by dev's keys (its .legacy; a plain dict:
    its own values); a CPU dev could not read a core of its own keyed (0, cpu) (dev's guess, kept for the split of one
    class: start_split never plans classes over a guess, decide checks the strict keys). Pure."""
    keys = getattr(topo, "legacy", None)
    keys = topo if keys is None else keys
    groups = {}
    for cpu in sorted(keys):
        groups.setdefault(keys[cpu] if keys[cpu] is not None else (0, cpu), []).append(cpu)
    return sorted(groups.items())


def _siblings(usable=None):
    """[(core key, [cpu ids])] of the usable CPUs (default: this process's) grouped by physical core, in core order."""
    if WIN:
        return _win_cores(usable)
    if usable is None:
        usable = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else []
    return _group(_topology(usable))


FEW_CORES = 4               # a machine of this many physical cores or fewer (a Steam Deck): native_threads' rule


def native_threads(server_cpus, cores=None):
    """The cap on the native kernels' threads per call (earthfast par.rs, BNGE_NATIVE_THREADS) for the server's CPU set,
    or None for no cap of its own (the kernels stop at the process's CPU set and at 8 anyway). On a machine of FEW_CORES
    physical cores or fewer, one thread per physical core of the server's set: the hyperthread siblings are left to the
    server's other processes, whose kernels may run at the same time (a Steam Deck: 2 a call)."""
    if not server_cpus:
        return None
    try:
        if cores is not None:       # (start_split: the cores of its one start snapshot, no second read)
            if len(cores) > FEW_CORES:
                return None
            return max(1, sum(1 for _, cpus in cores if set(cpus) & set(server_cpus)))
        if len(_siblings()) > FEW_CORES:
            return None
        return max(1, len(_siblings(sorted(server_cpus))))
    except (OSError, ValueError):
        return None


def _want(environ=None):
    """BNGE_SERVER_CORES (the player's count, or the settings page's through apply_player_settings), 0 when unset."""
    try:
        return int((os.environ if environ is None else environ).get("BNGE_SERVER_CORES", "") or 0)
    except ValueError:
        return 0


def _k(cores, share, want):
    """The server's share in cores: share of them, at least one, at most half (want > 0: the player's count)."""
    k = max(1, min(len(cores) // 2, int(round(len(cores) * share))))
    if want > 0:
        k = max(1, min(len(cores) // 2, want))
    return k


def _by_position(cores, k):
    """(server, game): the last cores (with their siblings) until they hold k cores of the widest core's CPUs, never
    more than half of the cores. The split of one class of cores as it always was, byte for byte (frozen: tq256's
    OneClassSameSplitTest replays the old code). Pure."""
    need = k * max(len(cpus) for _, cpus in cores)
    n = have = 0
    while n < len(cores) // 2 and have < need:
        n += 1
        have += len(cores[-n][1])
    server = {c for _, cpus in cores[-n:] for c in cpus}
    game = {c for _, cpus in cores[:-n] for c in cpus}
    return server, game


def plan_split(cores, caps=None, share=SERVER_SHARE, want=0, mode="auto"):
    """(server CPU set, game CPU set, how) for cores [(key, [cpus])] in core order and caps (core_capacities: each
    core's capacity, 1.0 for the fast ones, or None when the cores are of one class). Pure: the one place the split is
    decided (tq257; the invariants below are what PlanInvariantTest checks over a grid of topologies and requests).

    One class (AMD, Intel before the 12th generation, a Steam Deck, or no detection): _by_position, the old split.
    Two classes (Intel 12th generation and later), one greedy pass over an order of the cores per mode:
      auto        the last fast core, then the slow cores from the last, then the other fast cores from the last
      efficiency  the slow cores from the last, then the fast cores from the last
      performance the fast cores from the last only ("auto" when the game cannot spare one)
    taking a core unless it would put the server over half of the CPUs or leave the game fewer fast cores than its
    floor, and stopping:
      an explicit count (want > 0: BNGE_SERVER_CORES, the settings page's serverCores) at k physical cores of either
      kind (k = want, at most half of the cores); the game's floor is then one fast core (the user, 2026-12-02: the
      count overrides the four-P-core floor);
      the default count: auto takes every slow core that fits and the fast cores past the first only while the
      server's worth (fast 1.0, slow its capacity) is under k; efficiency stops once it holds k of the widest core's
      CPUs (the old split's measure); performance at k fast cores; the game's floor min(GAME_MIN_FAST, fast cores).
    Invariants (two classes): the sets are disjoint, together every CPU of cores, neither empty; the server holds at
    most half of the CPUs; the game keeps >= 1 fast core, and >= min(GAME_MIN_FAST, fast cores) without a count; a
    count k gives the server at most k physical cores; auto without a count gives the server a fast core whenever there
    are more than GAME_MIN_FAST, and every slow core that fits under half of the CPUs (the user, 2026-12-02: "all
    E-cores + at least one P-core"; so not at most half of the physical cores: a 13600K's server holds 9 of 14)."""
    if len(cores) < 4:
        return None, None, "too few cores"
    k = _k(cores, share, want)
    top = max(caps) if caps else 0
    if caps and len(caps) == len(cores) and top > 0:
        caps = [c / top for c in caps]          # (the fastest present is the fast class: a test's or an offline core's)
    if not caps or len(caps) != len(cores) or all(c >= 1.0 for c in caps):
        s, g = _by_position(cores, k)
        return s, g, "one class"
    explicit = want > 0
    width = [len(cpus) for _, cpus in cores]
    fast = [i for i, c in enumerate(caps) if c >= 1.0]
    slow = [i for i, c in enumerate(caps) if c < 1.0]
    half = sum(width) // 2
    floor = 1 if explicit else min(GAME_MIN_FAST, len(fast))
    spare = len(fast) - floor                   # fast cores the server may take
    how = mode
    if mode == "performance" and spare <= 0:
        mode, how = "auto", f"performance: no fast core to spare of {len(fast)}, auto"
    if mode == "performance":
        order = fast[::-1]
    elif mode == "efficiency":
        order = slow[::-1] + fast[::-1]
    else:
        mode = "auto"
        order = fast[-1:] + slow[::-1] + fast[-2::-1]
    take, used, worths, nfast = [], 0, [], 0
    for i in order:
        is_fast = caps[i] >= 1.0
        if explicit:
            if len(take) >= k:
                break
        elif mode == "efficiency" and used >= k * max(width):
            break
        elif mode == "performance" and len(take) >= k:
            break
        elif mode == "auto" and is_fast and nfast and math.fsum(worths) + WORTH_EPS >= k:
            continue                            # (fast cores past the first only while the worth is short of k)
        if used + width[i] > half or (is_fast and nfast >= spare):
            continue
        take.append(i)
        used += width[i]
        worths.append(min(1.0, caps[i]))
        nfast += is_fast
    if not take:
        return None, None, f"{how}: no core fits"
    idx = set(take)
    server = {c for i, (_, cpus) in enumerate(cores) if i in idx for c in cpus}
    game = {c for i, (_, cpus) in enumerate(cores) if i not in idx for c in cpus}
    how += f": {len(take) - nfast} slow + {nfast} fast cores"
    left = len(fast) - nfast
    if explicit:
        how += f" (BNGE_SERVER_CORES={want}"
        if left < GAME_MIN_FAST:
            how += f" leaves the game {left} fast core{'s' if left != 1 else ''}; the default keeps {GAME_MIN_FAST}"
        how += ")"
    elif not nfast and len(fast) <= GAME_MIN_FAST:
        how += f" (only {len(fast)} fast cores: the game keeps them)"
    return server, game, how


INFO = {}                   # the last split's detection and choice (describe(); the server's startup line)
FAST = {}                   # "cpus": the fast cores' CPUs where the last split saw two classes (the boosts' choice)


Plan = namedtuple("Plan", "server game fast info cores", defaults=(None,))   # fast: the fast cores' CPUs where the
                                                    # plan used two classes; cores: the grouping it planned over


def plan(share=SERVER_SHARE, read=None, classes=True, why="", cores=None, detected=None):
    """Plan(server CPU set, game CPU set, fast, info): the last cores (with their hyperthread siblings) for the server.

    The share is counted in whole cores, a core being as many CPUs as the machine's widest core has. Where the cores
    are not all alike (Intel since the 12th generation: efficiency cores of one thread, numbered after the performance
    cores of two), the last cores are the single-thread ones, and a quarter of an i7-12700K's twelve cores was its
    last three efficiency cores: 3 of 20 CPUs for the server and its worker processes (a recorded session 2026-11-13:
    the event loop stalled 53 times, 555 s in all, a terrain block queued 812 s). So cores are taken from the end until
    they hold that many CPUs, still never more than half of the cores: there the four efficiency cores and one
    performance core. On a machine whose cores are alike this is the same split as before.

    Where the cores are of two classes (core_capacities; tq256: a player's server could not keep up with a city on
    the E-cores and could on the P-cores), BNGE_SERVER_CORE_CLASS / the settings page's "World server CPU core type"
    chooses (plan_split; "auto" by default). read: the /sys reader (tests); cores: start_split's snapshot (default:
    this process's now). Pure: nothing is set or published here, not FAST (start_split publishes it once the set
    read back) and not INFO (info is its value). classes=False: no detection, the split of one class (why: the reason,
    for describe). detected: start_split's (caps, source) of its snapshot (no read here then). fast: frozenset of the
    fast cores' CPUs only where plan_split used two classes, else None."""
    cores = _siblings() if cores is None else cores
    caps, source = (None, "")
    if len(cores) >= 4:
        caps, source = (None, why) if not classes else detected if detected is not None else core_capacities(cores, read)
    mode = core_class()
    server, game, how = plan_split(cores, caps, share, _want(), mode)
    fast = None
    if caps and len(caps) == len(cores) and how not in ("one class", "too few cores"):
        top = max(caps)         # (plan_split's normalisation: the fastest present is the fast class)
        fast = frozenset(c for (_, cpus), cap in zip(cores, caps) if cap >= top for c in cpus) or None
    info = dict(source=source, mode=mode, how=how, cores=len(cores),
                fast=sum(1 for c in caps if c >= max(caps)) if caps and fast else len(cores),
                slow=sum(1 for c in caps if c < max(caps)) if caps and fast else 0)
    return Plan(server, game, fast, info, cores)


def split(share=SERVER_SHARE, read=None, classes=True, why=""):
    """(server CPU set, game CPU set) of plan() (INFO set for describe; FAST untouched: planning only)."""
    p = plan(share, read, classes, why)
    INFO.clear()
    INFO.update(p.info)
    return p.server, p.game


def describe():
    """The last split's core classes and choice, for the server's startup `cores:` line."""
    if not INFO:
        return ""
    if not INFO.get("slow"):
        src = INFO.get("source")
        out = "core classes: one" + (f" ({src})" if src and src != "one class" else "")
        if "not applied" in INFO.get("how", ""):
            out += "; " + INFO["how"]
    else:
        out = (f"core classes: {INFO['fast']} fast + {INFO['slow']} slow ({INFO.get('source')}), "
               f"{CORE_CLASS_ENV}={INFO.get('mode')} -> {INFO.get('how')}")
    start, total = _START.get("cpus"), os.cpu_count()
    if start and total and len(start) < total:      # (a taskset / start /affinity mask: the split is inside it)
        out += f"; inside the {len(start)} of {total} CPUs the server was started on"
    return out


# --- core classes (tq256) ---------------------------------------------------------------------------------------------
CORE_CLASS_ENV = "BNGE_SERVER_CORE_CLASS"
CORE_CLASSES = ("auto", "performance", "efficiency")   # (the settings page's serverCoreClass, the default first)
SLOW_RATIO = 0.8            # a PMU-listed slow core's worth from cpu_capacity stays under this (an E-core ~0.6-0.75;
                            # preferred / favoured cores, ~4 %, and AMD's prefcore ranking, 166-196, are not a class)
WORTH_EPS = 1e-9            # plan_split's auto: a worth sum (math.fsum, exact) this close under k counts as k (0.4 * 5)
SLOW_WORTH = 0.6            # a slow core's worth in fast cores where the source gives no ratio (the PMU lists, Windows)
GAME_MIN_FAST = 4           # fast cores the game keeps whatever the server's class choice


def core_class(environ=None):
    v = str((os.environ if environ is None else environ).get(CORE_CLASS_ENV, "")).strip().lower()
    return v if v in CORE_CLASSES else "auto"


class Unreadable(Exception):
    """A core-class detection input that exists but could not be read (tq259 round 4, Codex r259c #1: a denied PMU list
    taken for an absent one let the cpu_capacity numbers decide; it is never absence)."""


def _read_sys(path):
    """A /sys file's text; None when it is absent (no such PMU or attribute on this kernel: FileNotFoundError,
    NotADirectoryError); Unreadable raised on any other failure (denied, an I/O error, not ASCII)."""
    try:        # (newline="": the text as the kernel wrote it; a CRLF fails the strict formats, round 8, r259j #9)
        with open(path, encoding="ascii", newline="") as f:
            return f.read()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError) as e:
        raise Unreadable(f"{path}: {type(e).__name__}") from e


CPU_NUM = r"(?:0|[1-9][0-9]{0,4})"
MAX_CPUS = 8192             # the kernel's largest NR_CPUS: a higher id is no list it writes
CPU_LIST = re.compile(rf"{CPU_NUM}(?:-{CPU_NUM})?(?:,{CPU_NUM}(?:-{CPU_NUM})?)*")


def cpu_list(text):
    """The CPU ids of a Linux cpu list ("0-15,20\n"), [] for the empty list ("\n"), None when it is not the
    kernel's own format, whole: decimal ids without leading zeros, each range "lo-hi" with lo < hi, every item
    starting at least two above the end of the one before (ascending, disjoint and not adjacent: the kernel writes
    each maximal run as one item, so "0,1" or "0-1,2" is no list it emits, round 17, Codex r259w P3-5), exactly one
    trailing newline (round 16: "0-11" without it is a short
    record) and no other blank (tq259 round 6, Codex r259e
    #6: "0-11," or " 3,,5" or "1--2"; round 7, design review r259g F6: "0-5,2-3", "5-3", "007", " 0-3"; their parts
    used to count, and a PMU list read short made a class plan)."""
    if text is None or not text.endswith("\n"):     # (the kernel's final LF: a record without it is short, round 16,
        return None                                 # Codex r259t P3-4; the empty list is "\n")
    body = text[:-1]
    if not body:
        return []
    if not CPU_LIST.fullmatch(body):
        return None
    out, prev = [], -2
    for part in body.split(","):
        a, dash, b = part.partition("-")
        lo, hi = int(a), int(b) if dash else int(a)
        if lo <= prev + 1 or (dash and hi <= lo) or hi >= MAX_CPUS:
            return None
        out.extend(range(lo, hi + 1))
        prev = hi
    return out


CAPACITY = re.compile(r"[1-9][0-9]{0,3}\n")        # a cpu_capacity file: the kernel's "%lu\n", 1 .. 1024 (its LF too)


def _numbers(cpus, read, fmt):
    """{cpu: value} of a per-CPU /sys file, every CPU's file read once (tq259 round 5, Codex r259d #1: a read that
    stopped at the first bad file never saw a later denied one); None only when the file is absent on EVERY CPU (no
    such attribute: the source is not there). Unreadable raised when any CPU's file exists but cannot be read, does
    not hold a finite positive number, or is absent while another CPU's is present (a partial source is never a
    source, nor an absence)."""
    texts, bad = {}, None
    for c in cpus:
        try:
            texts[c] = read(fmt.format(c))
        except Unreadable as e:
            bad = bad or e                  # (the other files are still read: one view of every CPU)
    if bad is not None:
        raise bad
    if all(t is None for t in texts.values()):
        return None
    out = {}
    for c, t in texts.items():
        # (the kernel's decimal form only, 1 .. CAPACITY_SCALE: round 7, design review r259g F6: float() took "6e2",
        # " 1024", "1024.0", "inf"; anything else malformed, the whole source then)
        v = int(t) if t is not None and CAPACITY.fullmatch(t) else None
        if v is None or v > CAPACITY_SCALE:
            raise Unreadable(f"{fmt.format(c)}: " + ("absent while others are present" if t is None else "malformed"))
        out[c] = v
    return out


PMU_CLASSES = (("cpu_core", 1.0), ("cpu_atom", None), ("cpu_lowpower", None))   # (Intel's hybrid PMUs, kernel 5.13+)
LOWPOWER_WORTH = 0.4        # a low-power E-core's worth (a Core Ultra's LP-E cores) where the source gives no ratio
TIER_SPREAD = 1.10          # cpu_capacity: the values of one class lie within this of the fastest (or of the slowest)
TIER_GAP = 1.25             # cpu_capacity: every fast value at least this times every slow one (an E-core ~0.6-0.75)


def _pmu_classes(cpus, read, labels=None):
    """(None, "") when no hybrid PMU list exists; else the lists decide: ({cpu: worth}, source) when they are disjoint,
    hold every CPU of cpus and name the fast class (cpu_core) and a slow one, ({}, "... unclear") otherwise (no
    fallback to the numbers: tq259). The fast worth is exactly 1.0; a slow CPU's is its cpu_capacity share of the
    fastest where those numbers put every slow CPU below every fast one (capped under SLOW_RATIO: the lists say slow),
    else SLOW_WORTH (cpu_atom) and LOWPOWER_WORTH (cpu_lowpower). labels (a dict): filled with each CPU's PMU name when
    the lists decide, so caps_for can tell a cpu_atom from a cpu_lowpower sibling of equal worth (round 8, r259j #9)."""
    texts = {name: read(f"/sys/devices/{name}/cpus") for name, _ in PMU_CLASSES}
    if all(t is None for t in texts.values()):
        return None, ""
    lists, seen, every, want = {}, set(), set(), set(cpus)
    for name, _ in PMU_CLASSES:
        if texts[name] is None:
            continue
        listed = cpu_list(texts[name])
        if listed is None:
            return {}, "hybrid PMU lists unclear"           # (a list that does not parse)
        if every & set(listed):         # (disjoint as read, before the clip to the CPU set: round 7 r259g F6)
            return {}, "hybrid PMU lists unclear"
        every |= set(listed)
        got = set(listed) & want
        seen |= got
        if got:
            lists[name] = got
    if "cpu_core" not in lists or len(lists) < 2 or seen != want:
        return {}, "hybrid PMU lists unclear"
    worth = {c: (1.0 if name == "cpu_core" else SLOW_WORTH if name == "cpu_atom" else LOWPOWER_WORTH)
             for name, got in lists.items() for c in got}
    # (absent on every CPU: the default worths; malformed, partial or unreadable on any: Unreadable, dev's split)
    nums = _numbers(sorted(want), read, "/sys/devices/system/cpu/cpu{}/cpu_capacity")
    if nums and max(nums[c] for c in want if worth[c] < 1.0) < min(nums[c] for c in lists["cpu_core"]):
        top = max(nums.values())
        worth = {c: (1.0 if w >= 1.0 else min(nums[c] / top, round(SLOW_RATIO * 0.99, 3))) for c, w in worth.items()}
    if labels is not None:
        labels.update({c: name for name, got in lists.items() for c in got})
    return worth, "/".join(name for name, _ in PMU_CLASSES if name in lists)


CAPACITY_SCALE = 1024       # the kernel's SCHED_CAPACITY_SCALE: cpu_capacity of the system's biggest CPU


def capacity_tiers(vals):
    """({cpu: 1.0 for the fast tier, its share of the fastest for a slow one}, source) from cpu_capacity values: one
    class ({}, "one class") when they all lie within TIER_SPREAD; two classes only when every value lies within
    TIER_SPREAD of the fastest (fast) or of the slowest (slow), not both, and every fast value is at least TIER_GAP
    times every slow one; ({}, "cpu_capacity unclear") otherwise (1024 / 880 / 450: the 880 in neither). Two classes
    also need the fast tier to hold the machine's top capacity, CAPACITY_SCALE (the kernel scales the biggest CPU of
    the system to it): a set of E and LP-E cores only (no PMU lists) made its E-cores the fast class (tq259 round 6,
    Codex r259e #6); ({}, "cpu_capacity: no top-tier CPU in the set") then, the positional split. Pure."""
    from fractions import Fraction      # (exact: the thresholds' comparisons are rational, the same on every platform,
    spread, gap = Fraction(str(TIER_SPREAD)), Fraction(str(TIER_GAP))     # 1.10 as 11/10: round 7 r259g F6)
    q = {c: Fraction(v) for c, v in vals.items()}
    hi, lo = max(q.values()), min(q.values())
    if hi <= lo * spread:
        return {}, "one class"
    if hi != CAPACITY_SCALE:
        return {}, "cpu_capacity: no top-tier CPU in the set"
    fast = {c for c, v in q.items() if v * spread >= hi}
    slow = {c for c, v in q.items() if v <= lo * spread}
    if fast & slow or fast | slow != set(vals) or min(q[c] for c in fast) < gap * max(q[c] for c in slow):
        return {}, "cpu_capacity unclear"
    hi = max(vals.values())
    return {c: (1.0 if c in fast else v / hi) for c, v in vals.items()}, "cpu_capacity"


def linux_cpu_capacities(cpus, read=None, labels=None):
    """({cpu: worth, 1.0 for a fast CPU}, source), ({}, source) for one class or an unclear detection (the split of
    one class then). The hybrid PMUs' lists decide wherever any exists (hardware classes, r256a: capacities 1024 / 880 /
    450 put an 880 E-core among the fast ones by ratio); without them cpu_capacity's two tiers (capacity_tiers). The
    maximum frequencies are no source (tq259: a binning or a firmware cap can look like a class). labels: _pmu_classes'
    out dict of each CPU's PMU name (filled only when the lists decide)."""
    read = read or _read_sys
    cpus = sorted(set(cpus))
    if not cpus:
        return {}, "one class"
    worth, name = _pmu_classes(cpus, read, labels)
    if worth is not None:
        return worth, name
    vals = _numbers(cpus, read, "/sys/devices/system/cpu/cpu{}/cpu_capacity")
    if not vals:
        return {}, "one class"
    return capacity_tiers(vals)


def parse_core_classes(buf, ptr=8):
    """[(group, mask, EfficiencyClass)] of the RelationProcessorCore records in a GetLogicalProcessorInformationEx
    buffer (bytes; ptr: the size of a KAFFINITY), [] when a record does not fit. Pure: every read bound-checked."""
    import struct
    out, off, gsz = [], 0, ptr + 8
    while off + 8 <= len(buf):
        rel, size = struct.unpack_from("<II", buf, off)
        if size < 8 or off + size > len(buf):
            return []
        # (a RelationProcessorCore query's buffer: every record a core record of exactly one group's size, 32 + gsz;
        # another relation or a padded record is a buffer this reader does not know: round 7, design review r259g F6)
        if rel != 0 or size != 32 + gsz:
            return []
        if rel == 0:                    # RelationProcessorCore: Flags, EfficiencyClass, Reserved[20], GroupCount
            eff = buf[off + 9]
            count = struct.unpack_from("<H", buf, off + 30)[0]
            if count != 1:              # (a core record holds one group: 0 (round 5 Codex r259d P3) or 2 and more
                return []               # are malformed, round 6 Codex r259e #5)
            for i in range(count):
                at = off + 32 + i * gsz
                if at + gsz > off + size:
                    return []
                mask = int.from_bytes(buf[at:at + ptr], "little")
                group = struct.unpack_from("<H", buf, at + ptr)[0]
                if not mask:            # (a core of no CPU)
                    return []
                out.append((group, mask, eff))
        off += size
    return out if off == len(buf) else []       # (bytes left over too short for a record header: a malformed buffer)


def win_cpu_capacities(records):
    """({cpu: 1.0 for the highest EfficiencyClass, SLOW_WORTH below it}, source) from parse_core_classes' records of a
    machine of one processor group ({}, "one class" when all are alike, as on every non-hybrid CPU)."""
    eff = {}
    if any(group != 0 for group, _mask, _e in records):
        # (over 64 CPUs: the classes' masks and the affinity masks this module sets can be of different groups, r256a)
        return {}, "several processor groups"
    for group, mask, e in records:
        for c in _bits(mask):
            if c in eff:                # (a CPU in two cores' records: a malformed source, never relabelled)
                return {}, "EfficiencyClass unclear"
            eff[c] = e
    if len(set(eff.values())) < 2:
        return {}, "one class"
    top = max(eff.values())
    return {c: (1.0 if e == top else SLOW_WORTH) for c, e in eff.items()}, "EfficiencyClass"


def _masks_whole(ptr, ncpu):
    """Does a KAFFINITY of ptr bytes hold all ncpu CPUs? (32-bit Python under WOW64 gets masks folded to 32 bits.)"""
    return ncpu <= ptr * 8


def _win_core_classes():
    """GetLogicalProcessorInformationEx(RelationProcessorCore) as parse_core_classes' records; None on any failure (a
    failed call, a size out of range, masks too narrow for every CPU, a malformed buffer: unreadable, not one class)."""
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    f = k.GetLogicalProcessorInformationEx
    f.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    f.restype = ctypes.c_int
    n = ctypes.c_ulong(0)
    # (the sizing call must fail with ERROR_INSUFFICIENT_BUFFER and the fill write exactly that size: any other
    # status, or a shorter fill that could end on a record boundary and drop cores, is unreadable; round 5 P3)
    if f(0, None, ctypes.byref(n)) or ctypes.get_last_error() != 122:
        return None
    if not 0 < n.value < (1 << 22) or not _masks_whole(ctypes.sizeof(ctypes.c_void_p), os.cpu_count() or 0):
        return None
    size = n.value
    buf = ctypes.create_string_buffer(size)
    if not f(0, buf, ctypes.byref(n)) or n.value != size:
        return None
    return parse_core_classes(buf.raw[:size], ctypes.sizeof(ctypes.c_void_p)) or None


Detected = namedtuple("Detected", "per_cpu source ok cores labels", defaults=(None, None))
# (ok False: an input could not be read, never a plan; cores: Windows, the Ex query's per-core masks, which caps_for
# wants grouped as the legacy query's cores: round 6, Codex r259e #5; labels: Linux, each CPU's hybrid PMU name when
# the PMU lists decided, None otherwise: siblings of one core must share it, round 8, Codex r259j #9)


def detect_classes(cpus, read=None, win=None, win_records=None):
    """Detected({cpu: worth, 1.0 fast} or {} (one class or unclear), source, ok) for the CPUs: every detection input
    read once. ok is False when any input exists but could not be read (Unreadable, a kernel32 failure, any surprise):
    tq259 round 4, an unreadable input is never taken for an absent one. Never raises. read: the Linux /sys reader,
    win / win_records: the Windows path and its records (tests)."""
    try:
        if WIN if win is None else win:
            recs = _win_core_classes() if win_records is None else win_records
            if recs is None:
                return Detected({}, "EfficiencyClass unreadable", False)
            per_cpu, source = win_cpu_capacities(recs)
            return Detected(per_cpu or {}, source, True, [mask for _group, mask, _e in recs])
        labels = {}
        per_cpu, source = linux_cpu_capacities(cpus, read, labels)
        return Detected(per_cpu or {}, source, True, None, labels or None)
    except Unreadable as e:
        return Detected({}, f"core classes unreadable ({e})", False)
    except Exception as e:      # (a /sys or kernel32 surprise)
        return Detected({}, f"core classes unreadable ({type(e).__name__})", False)


def caps_for(cores, det):
    """([capacity per core of cores: 1.0 for a fast core, its share of the fastest for a slow one] or None, source)
    from a Detected: None when the cores are of one class, the detection is unclear or unreadable, a core's CPU is
    missing from it or a core's CPUs differ (hyperthread siblings of one worth). Pure."""
    if not det.ok or not det.per_cpu:
        return None, det.source
    if det.cores is not None:       # (Windows: the classes' query must group the CPUs as the cores do, clipped to them;
        here = {c for _, cpus in cores for c in cpus}       # CPUs 10 and 11 one core there and two here gave the
        ex = {frozenset(c for c in _bits(m) if c in here) for m in det.cores} - {frozenset()}   # game one of them)
        if ex != {frozenset(cpus) for _, cpus in cores}:
            return None, det.source + ": core groupings of the two Windows queries differ"
    caps = []
    for _, cpus in cores:
        if any(c not in det.per_cpu for c in cpus):
            return None, det.source + " incomplete"
        if len({det.per_cpu[c] for c in cpus}) != 1 or (det.labels and len({det.labels.get(c) for c in cpus}) != 1):
            return None, det.source + ": hyperthread siblings differ"     # (unclear: the split of one class; equal
            # worths of a cpu_atom and a cpu_lowpower sibling differ too: round 8, Codex r259j #9)
        caps.append(det.per_cpu[cpus[0]])
    if caps and not any(c >= 1.0 for c in caps):    # (a CPU set of slow cores only, E + LP-E: the E-cores are no
        return None, det.source + ": no fast core in the CPU set"   # fast class; dev's split, round 5 P3)
    return (caps if any(c < 1.0 for c in caps) else None), det.source


def core_capacities(cores, read=None, win=None, win_records=None):
    """caps_for(cores, detect_classes(their CPUs)): (caps or None, source). Never raises: any failure is one class."""
    return caps_for(cores, detect_classes([c for _, cpus in cores for c in cpus], read, win, win_records))


# The settings page's Performance section (GitHub #529: an i5-3470's map loading paused 10-20 s with the server on one of
# its four cores at low priority; on two at normal priority, BNGE_SERVER_CORES=2 and --nice 0 in run_server.bat, a few
# seconds): the mod writes them to its settings file in the game's user folder (settings.lua M.FILE, as bmplaunch reads
# beammpOnLaunch), read when the server starts. "auto" / "low": the defaults above.
MOD_SETTINGS = ("settings", "beamngEarth.json")
LIGHT_GROUND_PRESETS = ("low", "medium")   # the mod's quality presets whose groundGrid is "2" (settings.lua PRESETS)
CORE_CHOICES = ("1", "2", "3", "4", "6", "8")
# (the settings page's "World server CPU core type", serverCoreClass: CORE_CLASSES below, "auto" the default)
PRIORITIES = ("low", "normal")


def settings_file(user_dir):
    """The settings page's file as a dict ({} when there is none, it is unreadable or not an object): the one reader,
    experimental.read_settings (tq259 round 6: this module's own copy retried the other casing after a failed read)."""
    import experimental
    return experimental.read_settings(user_dir)


SNAPSHOT_ENV = "BNGEARTH_SETTINGS_SNAPSHOT"     # the supervisor's settings read, JSON, for the server it starts
SNAPSHOT_MAX = 30000        # characters (a Windows variable holds at most 32767; the mod's file is a few KB)


def snapshot_text(d):
    """(SNAPSHOT_ENV's value, ok) for a supervisor's one read d of the settings file (tq259 round 5, Codex r259d #3: the
    server read the file again, so one start applied two views, e.g. the 2 m ground grid of one and Performance cores
    of the next). A read that failed is {} and that {} is passed, never nothing; a file too large for the variable is
    {} too (ok False: the supervisor applies that {} as well, so the start still has one view)."""
    try:
        text = json.dumps(d if isinstance(d, dict) else {}, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        return "{}", False
    if len(text) > SNAPSHOT_MAX:
        return "{}", False
    return text, isinstance(d, dict)


def start_snapshot(environ=None):
    """The supervisor's settings read passed in SNAPSHOT_ENV as a dict ({} when it does not parse or is not an object:
    a supervisor spoke, so the file is never read again), None when no supervisor passed one (a server started by
    hand reads the file itself)."""
    text = (os.environ if environ is None else environ).get(SNAPSHOT_ENV)
    if text is None:
        return None
    try:
        d = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    return d if isinstance(d, dict) else {}


# The settings page's "Borrow game cores when behind" (GitHub #1643, tq498; on by default: as before): off, the server
# lends itself none of the game's cores, neither the teleport's half boost (earthd --load-boost off, start_cores) nor
# the catch-up lend while a driving player is behind (LEND_ENV=0, apply_player_settings), unless either was set by hand
# (lend_by_hand: then the page changes nothing). Full priority loading (teleportPriority, full_split) is a choice of
# its own and stays as it is
LEND_KEY = "serverBorrowCores"
LEND_ENV = "BNGE_CATCHUP_LEND"          # (earthd.CATCHUP_LEND_SHARE: the catch-up's share of the game's cores, 0 none)


def lend_by_hand(environ, load_boost=None):
    """The lend set by hand (LEND_ENV in environ with any value, or earthd's --load-boost given: load_boost not None):
    it beats the page's "Borrow game cores when behind", which then changes nothing, and the restart page shows the
    setting as fixed (earthd.start_cores)."""
    return environ.get(LEND_ENV) is not None or load_boost is not None


def lends(d):
    """The settings page's "Borrow game cores when behind" of a settings file's dict: False only for an off by the one
    grammar of saved values (experimental.saved_bool: false, "false", 0); anything else, a file without the key (one
    from before the setting) or no file, True: the default, as before."""
    from experimental import saved_bool
    return not isinstance(d, dict) or saved_bool(d.get(LEND_KEY)) is not False


def player_settings(user_dir, d=None):
    """{"cores": n, "priority": "normal", "models3dmr": False, "lend": False} of the player's choices on the settings
    page (absent: "auto" / "low" / on, or no settings file). d: the file as settings_file read it (earthd.start_cores: one read for
    the split and the restart page's start-time view), else it is read now."""
    out = {}
    if d is None:
        if not user_dir:
            return out
        d = settings_file(user_dir)
    if not isinstance(d, dict):
        return out
    # (every value by the one grammar of saved values, as the mod's settings.lua reads the same file: experimental.
    # saved_bool / saved_enum; Codex r279-flip3 #1: "false" was on here and off in the mod, the number 4 a core count)
    from experimental import saved_bool, saved_enum
    cores = saved_enum(d.get("serverCores"), CORE_CHOICES) or "auto"
    if cores != "auto":
        out["cores"] = int(cores)
    if saved_enum(d.get("serverPriority"), ("normal",)):
        out["priority"] = "normal"
    core_class = saved_enum(d.get("serverCoreClass"), CORE_CLASSES[1:])     # (the page's "World server CPU core type")
    if core_class:
        out["core_class"] = core_class
    if saved_bool(d.get("teleportPriority")) is True:
        out["teleport_full"] = True
    if saved_bool(d.get("telemetry")) is False:     # (the settings page's Anonymous usage statistics: telemetry.py)
        out["telemetry"] = False
    # (its sub-switches and the welcome page's choice: telemetry.py sends nothing before the choice was made)
    for key in ("telemetryPerf", "telemetryNet"):
        if saved_bool(d.get(key)) is False:
            out[key] = False
    try:
        n = int(d.get("telemetryChoice") or 0)
    except (TypeError, ValueError, OverflowError):
        n = 0
    if n > 0:
        out["telemetryChoice"] = n          # (missing: no choice made, telemetry.choices sends nothing)
    env = os.environ.get("BNGE_TELEPORT_FULL")      # (tests: the setting either way for this run)
    if env in ("0", "1"):
        out["teleport_full"] = env == "1"
    if saved_bool(d.get("models3dmr")) is False:
        out["models3dmr"] = False
    if not lends(d):
        out["lend"] = False
    ram = d.get("maxRamGb")                    # the settings page's Max RAM for BeamNG.Earth (budget.SETTING_ENV)
    ram = ram if isinstance(ram, str) else "auto"   # (an enum of strings in the mod: the number 4 is not "4")
    try:
        if ram != "auto" and 0 < float(ram) < 1e6:
            out["max_ram_gb"] = float(ram)
    except ValueError:
        pass
    # the Low / Medium presets' lighter ground (heightmap.ground_square); a file from before the setting existed follows
    # its quality preset, as the mod's settings do (settings.lua: a knob a file lacks takes its preset's value)
    grid = d.get("groundGrid")
    if grid is None and saved_enum(d.get("quality"), LIGHT_GROUND_PRESETS):
        grid = "2"
    if saved_enum(grid, ("2",)):
        out["ground_square"] = "2"
    return out


def apply_player_settings(user_dir, nice, default_nice, environ=None, d=None, load_boost=None):
    """The settings page's choices (player_settings) applied where the player set nothing by hand: the cores as
    BNGE_SERVER_CORES in environ (default os.environ; split reads it), the core type as BNGE_SERVER_CORE_CLASS, "normal" priority as niceness 0 when nice is
    still default_nice (a --nice given wins), the 3dmr.eu models off as BNE_3DMR=off (threedmr.enabled), no game cores
    borrowed as LEND_ENV=0 (earthd.CATCHUP_LEND_SHARE; earthd.start_cores turns --load-boost off for it too) unless
    the lend was set by hand (lend_by_hand; load_boost: earthd's --load-boost as given, None when not). Returns (the
    niceness to use, [what changed] for the log)."""
    environ = os.environ if environ is None else environ
    chosen, notes = player_settings(user_dir, d), []
    if chosen.get("cores") and not environ.get("BNGE_SERVER_CORES"):
        environ["BNGE_SERVER_CORES"] = str(chosen["cores"])
        notes.append(f"{chosen['cores']} cores")
    if chosen.get("core_class") and not environ.get(CORE_CLASS_ENV):
        environ[CORE_CLASS_ENV] = chosen["core_class"]     # (split reads it: only where the cores are of two classes)
        notes.append(f"{chosen['core_class']} cores first")
    if chosen.get("priority") == "normal" and nice == default_nice:
        nice = 0
        notes.append("normal priority")
    if chosen.get("max_ram_gb") and not environ.get("BNGE_MAX_RAM_GB"):
        environ["BNGE_MAX_RAM_GB"] = f"{chosen['max_ram_gb']:g}"   # (budget.SETTING_ENV; the workers inherit it)
        notes.append(f"at most {chosen['max_ram_gb']:g} GB of memory")
    if chosen.get("models3dmr") is False and not environ.get("BNE_3DMR"):
        environ["BNE_3DMR"] = "off"            # (threedmr.enabled; the worker processes inherit it)
        notes.append("no 3dmr.eu models")
    if chosen.get("lend") is False and not lend_by_hand(environ, load_boost):
        environ[LEND_ENV] = "0"                 # (no catch-up lend; read by earthd after this, start_cores)
        notes.append("no game cores borrowed")
    return nice, notes

# --- the split, put on the whole server process once at its start (tq259) ----------------------------------------------
# Called once per server process from earthd.main right after its arguments are parsed, before its first thread (the
# log listener starts next; the packaged launcher's parent watch after it on Linux). The plan is made from the CPU set
# the process started on (the launcher's, a taskset's or start /affinity's: no server process inherits a set from us, a
# restart is a fresh process from the launcher) and never changed afterwards except by the boosts.
#
# The invariant (tq259 round 3): a class-aware set is written only after EVERY input of one snapshot (_snapshot: each
# read once, the core classes too since round 4) was read and proven clear; a CPU Set seen on the server (Windows) =
# nothing written at all; any other unknown (an input that exists but cannot be read is never an absent one; the
# kernel's -1 topology) = dev's behaviour (dev's split of one class and its pin_self), never a new write. decide() is
# that rule, pure.
_START = {}                 # "cpus": the CPU set the process started on (None: unreadable); "split": start_split's result
Split = namedtuple("Split", "server game cap error")    # the CPU sets (None, None: no split), the native threads' cap
NO_SPLIT = Split(None, None, None, None)
# win: Windows; cpus: the CPU set (frozenset, None unreadable); tasks: Linux threads (int, None unreadable); topo: Linux
# _topology of cpus; masks: Windows cores' processor masks (None: the call failed); cpu_sets: Windows
# _win_cpu_sets_clear(None) (True clear, False a CPU Set seen, None unknown); classes: detect_classes of cpus (a
# Detected; None: not read, the CPU set unread)
Snap = namedtuple("Snap", "win cpus tasks topo masks cpu_sets classes masks_ok", defaults=(None, True))
Decision = namedtuple("Decision", "action why cores caps")   # caps: the class plan's (caps, source), "classes" only


def _tasks():
    """The number of threads of this process (Linux), None when it cannot be told."""
    try:
        return len(os.listdir("/proc/self/task"))
    except OSError:
        return None


def _affinity():
    """This process's CPU set (Linux: the calling thread's, the process's while it has one thread), None unreadable."""
    try:
        if WIN:
            return _win_own_mask()
        if hasattr(os, "sched_getaffinity"):
            return frozenset(os.sched_getaffinity(0))
    except (OSError, ValueError):
        pass
    return None


def _snapshot(read=None):
    """Every input of the start decision, each read once (the read sites: tq259-ecore-c.md, round 3's table). On
    Windows the CPU Sets are read whatever the mask read (Codex r259b #1: an unreadable mask skipped them)."""
    cpus = _affinity()
    if WIN:
        try:
            verdict = {}
            masks = _win_core_masks(verdict=verdict)
        except Exception:
            masks, verdict = None, {"ok": False}
        return Snap(True, cpus, None, None, masks, _win_cpu_sets_clear(None), detect_classes(sorted(cpus or ()), read),
                    verdict.get("ok", True))
    tasks = _tasks()
    topo = _topology(sorted(cpus)) if cpus else None
    return Snap(False, cpus, tasks, topo, None, None, detect_classes(sorted(cpus), read) if cpus else None)


def _partitions(cores, cpus):
    """Do the cores' CPUs cover cpus exactly, each once? Pure."""
    seen = [c for _, cs in cores for c in cs]
    return len(seen) == len(set(seen)) and set(seen) == set(cpus)


def _sentinel(key):
    """Is a Linux topology key the kernel's "unknown" (-1: physical_package_id or core_id where the architecture does
    not say, Documentation/admin-guide/cputopology)? Such a CPU's core cannot be trusted for a class plan."""
    return key is not None and min(key) < 0


def decide(snap):
    """Decision(action, why, cores, caps) for a Snap. Pure: the one start rule.
      "leave"   (Windows) a CPU Set on the server or any of its threads: no split, nothing written (its hard mask
                would beat the CPU Set: the player's tool decides);
      "classes" every read succeeded and is clear: the CPU set read, (Linux) one thread and every CPU's topology read
                and none the kernel's -1, (Windows) the CPU Sets read clear and the cores' masks partition the CPU set
                exactly; and the core classes read whole and two of them over those cores (caps);
      "dev"     anything else (why: the reason; a clean detection of one class or an unclear one too): the split of
                one class, written by dev's pin_self as dev did.
    cores: the snapshot's cores ([(key, [cpus])], dev's grouping of the same read), None where the CPU set is unread
    (dev reads its own then)."""
    if snap.win and snap.cpu_sets is False:
        return Decision("leave", "CPU Sets on the server", None, None)
    if not snap.cpus:           # (unreadable, or read empty: never a plan over nothing)
        return Decision("dev", "CPU set unreadable: one class", None, None)
    if snap.win:
        cores = cores_from_masks(snap.masks or [], snap.cpus)
        why = ("CPU Sets unreadable: one class" if snap.cpu_sets is not True else
               "core topology query malformed: one class" if not snap.masks_ok else
               "" if _partitions(cores, snap.cpus) else "core topology does not cover the CPU set: one class")
    else:
        cores = _group(snap.topo or {})
        n = snap.tasks
        why = (f"{n} threads: one class" if n and n != 1 else "threads unreadable: one class" if n != 1 else
               "core topology unreadable: one class" if any(v is None for v in (snap.topo or {}).values()) else
               "core topology unknown (-1): one class" if any(_sentinel(v) for v in (snap.topo or {}).values()) else
               "" if _partitions(cores, snap.cpus) else "core topology does not cover the CPU set: one class")
    caps = None
    if not why:
        det = snap.classes
        if det is None or not det.ok:
            why = (det.source if det is not None else "core classes not read") + ": one class"
        else:
            caps = caps_for(cores, det)
            if caps[0] is None:
                why = caps[1] or "one class"        # (one class, or unclear: dev's split; the source for describe)
    return Decision("dev" if why else "classes", why, cores, caps if not why else None)


def _set_whole(cpus):
    """Put this whole process on cpus (Linux: its one thread, which every later thread and process inherits; Windows:
    the process affinity mask, every thread's); True only when it reads back as exactly cpus. Also the put-back."""
    try:
        if WIN:
            if not _win_set(None, cpus):
                return False
        else:
            os.sched_setaffinity(0, cpus)
    except (OSError, ValueError):
        return False
    return _affinity() == frozenset(cpus)


def start_split(share=SERVER_SHARE, read=None):
    """Split(server, game, cap, error): the split planned once and put on this server process (earthd.main; one call per
    process, a second returns the first's result). _snapshot reads every input once, decide() rules, this executes:
    "leave" writes nothing; "classes" plans with the core classes and, for a two-class plan that partitions the CPU
    set, writes the server's set to the whole process (W1) and publishes FAST only once it read back; a write that
    does not read back puts the snapshot back (W2; error set when that does not read back either) and is no split;
    "dev" (and a "classes" plan of one class) is dev's split of one class with dev's pin_self (W3: an OSError there is
    returned as error with the plan, as earthd always logged it). native_threads' cap is from the plan's cores (the snapshot's, or plan's one read where the CPU set was
    unreadable: Codex r259n P3 #7)."""
    if "split" in _START:
        return _START["split"]
    snap = _snapshot(read)
    _START.clear()
    _START["cpus"] = snap.cpus
    FAST.clear()
    action, why, cores, caps = decide(snap)
    if action == "leave":
        INFO.clear()
        INFO.update(source=why, mode=core_class(), how="not applied (CPU Sets on the server: its hard mask would beat"
                    " them)", cores=len(cores or ()), fast=0, slow=0)
        _START["split"] = NO_SPLIT
        return NO_SPLIT
    try:
        p = plan(share, read, classes=action == "classes", why=why, cores=cores, detected=caps)
        if p.fast and p.server and not (p.game and not p.server & p.game and p.server | p.game == snap.cpus):
            p = plan(share, read, classes=False, why="the plan does not partition the CPU set: one class", cores=cores)
        cap = native_threads(p.server if p.game else None, p.cores)    # (plan's cores: no second read)
    except OSError as e:
        _START["split"] = Split(None, None, None, e)
        return _START["split"]
    server, game, error = p.server, p.game, None
    INFO.clear()
    INFO.update(p.info)
    if p.fast and server:                       # (only "classes" plans have fast CPUs: the whole process, W1)
        if _set_whole(server):
            FAST["cpus"] = p.fast               # (the one place FAST is published: after the write read back)
        else:
            server = game = cap = None
            if _set_whole(snap.cpus):           # (W2, the put-back)
                INFO["how"] = INFO.get("how", "") + "; not applied (the CPU set did not read back): no split"
            else:
                now = _affinity()
                INFO["how"] = INFO.get("how", "") + "; not applied and the start set not confirmed back"
                error = OSError(f"the two-class split did not read back and the start CPU set was not confirmed back"
                                f" (on CPUs {','.join(map(str, sorted(now))) if now else 'unknown'})")
    elif server:
        try:
            pin_self(server)                    # (W3, dev's: the calling thread; with one thread the whole process)
        except OSError as e:
            error = e
    if server:                  # (the boosts lend whole cores of this grouping, never a later regroup: _groups_of)
        _START["cores"] = p.cores
    _START["split"] = Split(server, game, cap, error)
    return _START["split"]


def pin_self(cpus):
    if cpus and WIN:
        _win_set(None, cpus)
    elif cpus and hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, cpus)


def game_pids():
    """The running game's main processes (not its CEF helpers) of this user."""
    if WIN:                 # (its helpers too: on the game's CPUs, where they belong)
        return [pid for pid, _pp, exe in _win_processes() if exe.lower() == WIN_EXE]
    out = []
    uid = os.getuid() if hasattr(os, "getuid") else None
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            if uid is not None and os.stat(f"/proc/{d}").st_uid != uid:
                continue
            exe = os.path.basename(os.readlink(f"/proc/{d}/exe"))
            if exe != EXE:
                continue
            with open(f"/proc/{d}/cmdline", "rb") as f:
                if b"--type=" in f.read():
                    continue
            out.append(int(d))
        except OSError:
            continue
    return out


def pin_game(cpus):
    """Every thread of the game on cpus; the number of threads set (0: no game, or not allowed). Windows: the number
    of processes (a process's mask holds all its threads). Windows under the class-aware split (FAST, published once
    start_split's write read back): only the start's game set is written (never full_split's squeeze,
    BNGE_FULL_PIN_GAME: a restore skipped below cannot leave one), and a game process only when its CPU Sets read
    clear (_win_cpu_sets_clear True: a hard mask beats a CPU Set a game thread chose); the one-class split as before."""
    if cpus and WIN:
        if FAST:
            base = _START.get("split")
            if base is None or base.game is None or frozenset(cpus) != frozenset(base.game):
                return 0
            return sum(_win_set(pid, cpus) for pid in game_pids() if _win_cpu_sets_clear(pid) is True)
        return sum(_win_set(pid, cpus) for pid in game_pids())
    if not cpus or not hasattr(os, "sched_setaffinity"):
        return 0
    n = 0
    for pid in game_pids():
        try:
            tids = os.listdir(f"/proc/{pid}/task")
        except OSError:
            continue
        for tid in tids:
            try:
                os.sched_setaffinity(int(tid), cpus)
                n += 1
            except OSError:
                pass
    return n



# --- the loading boost ------------------------------------------------------------------------------------------------
# Right after a teleport the player stands and waits for the world (2026-10-16: ~30 s in Fells Point, the server's
# four CPUs busy throughout while the game's twelve mostly idled). Until the far field is done or the car moves, the
# server's processes may also run on half of the game's cores (the last ones); they keep their idle scheduling, so a
# game thread that wants a CPU still gets it. Then they go back to their own cores.
LEND_SHARE = 0.5            # of the game's physical cores


FULL_GAME_CORES = 2         # physical cores the game keeps while the server loads at full priority (full_split)


def _groups_of(cpus):
    """[CPU lists] of the physical cores holding cpus, in core order, each cut to cpus: the start's accepted grouping
    (_START["cores"], the one its split was planned over; round 5, Codex r259d P3: a regroup reads the topology again
    and can see it otherwise, five two-thread P-cores counted as ten), a fresh one only when there is none or it does
    not hold every CPU of cpus."""
    cpus = set(cpus)
    saved = _START.get("cores")
    if saved and cpus <= {c for _, cs in saved for c in cs}:
        return [[c for c in cs if c in cpus] for _, cs in saved if cpus & set(cs)]
    return [cs for _, cs in _siblings(sorted(cpus))]


def full_split(server_cpus, game_cpus, keep=FULL_GAME_CORES):
    """(server CPUs, game CPUs) while the server loads at full priority after a teleport (the settings page's
    teleportPriority; the user, 2026-10-31: "after teleport the server takes full priority until it can finish
    loading"): the server on every CPU of the split, the game on its first `keep` physical cores (with their
    hyperthread siblings) alone; None when there is no split or too few cores to leave the game."""
    if not server_cpus or not game_cpus:
        return None
    cores = _groups_of(game_cpus)
    if len(cores) <= keep:
        return None
    fast = FAST.get("cpus")
    if fast:                # (two classes: the game's fast cores first, r256a)
        cores = sorted(cores, key=lambda cpus: not set(cpus) <= fast)
    return set(server_cpus) | set(game_cpus), {c for cpus in cores[:keep] for c in cpus}


def boosted(server_cpus, game_cpus, share=LEND_SHARE):
    """The server's CPU set while loading: its own plus the last `share` of the game's physical cores (with their
    hyperthread siblings); None when there is nothing to lend."""
    if not server_cpus or not game_cpus:
        return None
    # (every CPU of the split: the server process itself is pinned to its own by now)
    cores = [cpus for cpus in _groups_of(set(server_cpus) | set(game_cpus)) if set(cpus) <= set(game_cpus)]
    k = int(len(cores) * share)
    if k <= 0:
        return None
    fast = FAST.get("cpus")
    if fast:
        # (two classes, r256a: the game's slow cores lent first, from the last, then its fast ones while it keeps
        # GAME_MIN_FAST of them unshared; a planning floor, its frame time unmeasured)
        quick = [cpus for cpus in cores if set(cpus) <= fast]
        order = [cpus for cpus in reversed(cores) if cpus not in quick] + list(reversed(quick))
        lend = order[:min(k, len(order) - min(len(quick), GAME_MIN_FAST))]
        if not lend:
            return None
        return set(server_cpus) | {c for cpus in lend for c in cpus}
    return set(server_cpus) | {c for cpus in cores[-k:] for c in cpus}



def _children():
    kids = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(d))
    return kids


def pin_tree(cpus, root=None):
    """Every thread of this process (or root) and of its descendants on cpus; the number of threads set (Windows: of
    processes)."""
    if cpus and WIN:
        if root is None or root == os.getpid():
            # (this process's tree: its worker processes as multiprocessing knows them, no snapshot of all running
            # processes on the machine: CreateToolhelp32Snapshot across thousands of processes was a 6-9 s event
            # loop stall while a teleport or catch-up boost came on under heavy CPU load, 2026-11-15)
            import multiprocessing
            pids = [os.getpid()] + [p.pid for p in multiprocessing.active_children() if p.pid]
            return sum(_win_set(pid, cpus) for pid in pids)
        procs = _win_processes()
        kids = {}
        for pid, pp, _exe in procs:
            kids.setdefault(pp, []).append(pid)
        todo, n, seen = [root], 0, set()
        while todo:
            pid = todo.pop()
            if pid in seen:
                continue
            seen.add(pid)
            todo += kids.get(pid, [])
            n += _win_set(pid, cpus)
        return n
    if not cpus or not hasattr(os, "sched_setaffinity"):
        return 0
    if root is None or root == os.getpid():
        # (this process's tree: its worker processes as multiprocessing knows them, no read of every process's
        # /proc/<pid>/stat: ~470 file reads, each giving the interpreter lock away, were 2 s event loop stalls while a
        # teleport's boost came on, 2026-11-07)
        import multiprocessing
        kids = {os.getpid(): [p.pid for p in multiprocessing.active_children() if p.pid]}
    else:
        kids = _children()
    todo, n = [root or os.getpid()], 0
    while todo:
        pid = todo.pop()
        todo += kids.get(pid, [])
        try:
            tids = os.listdir(f"/proc/{pid}/task")
        except OSError:
            continue
        for tid in tids:
            try:
                os.sched_setaffinity(int(tid), cpus)
                n += 1
            except OSError:
                pass
    return n


# --- Windows (KyzoFox 1.5.56) -----------------------------------------------------------------------------------------

def _k32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    k.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t),
                                         ctypes.POINTER(ctypes.c_size_t)]
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    k.Thread32First.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    k.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    k.GetLogicalProcessorInformation.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    k.SetProcessAffinityMask.restype = wintypes.BOOL
    k.GetProcessAffinityMask.restype = wintypes.BOOL
    return k


def _mask(cpus):
    m = 0
    for c in cpus:
        if 0 <= c < 64:             # (processor group 0)
            m |= 1 << c
    return m


def _bits(m):
    return [c for c in range(64) if m >> c & 1]


def cores_from_masks(masks, usable):
    """[((0, i), [cpu ids])] per physical core from the cores' processor masks, those CPUs in usable only. Pure."""
    use = set(usable) if usable is not None else None
    out = []
    for m in masks:
        cpus = [c for c in _bits(m) if use is None or c in use]
        if cpus:
            out.append(cpus)
    out.sort(key=lambda c: c[0])
    return [((0, i), c) for i, c in enumerate(out)]


def _win_core_masks(verdict=None):
    """The physical cores' processor masks (GetLogicalProcessorInformation, RelationProcessorCore), read as dev read
    them ([] when the query fails). verdict (a dict; the start's snapshot, round 6 Codex r259e #5): its "ok" is set
    False unless the sizing call failed with ERROR_INSUFFICIENT_BUFFER and the fill succeeded with exactly that many
    bytes, a whole number of records; such a read is no ground for a class plan (decide), while the masks returned
    stay the positional split's, as dev's."""
    import ctypes

    class SLPI(ctypes.Structure):
        _fields_ = [("ProcessorMask", ctypes.c_size_t), ("Relationship", ctypes.c_int),
                    ("Reserved", ctypes.c_ulonglong * 2)]
    v = verdict if verdict is not None else {}
    v["ok"] = False
    k = _k32()
    n = ctypes.c_ulong(0)
    sized = k.GetLogicalProcessorInformation(None, ctypes.byref(n))
    strict = not sized and ctypes.get_last_error() == 122 and n.value and not n.value % ctypes.sizeof(SLPI)
    if not n.value:
        return []
    want = n.value
    buf = (SLPI * (n.value // ctypes.sizeof(SLPI) + 1))()
    if not k.GetLogicalProcessorInformation(buf, ctypes.byref(n)):
        return []
    v["ok"] = bool(strict and n.value == want)
    return [buf[i].ProcessorMask for i in range(n.value // ctypes.sizeof(SLPI)) if buf[i].Relationship == 0]


def _win_cores(usable=None):
    try:
        if usable is None:
            import ctypes
            k = _k32()
            pm, sm = ctypes.c_size_t(0), ctypes.c_size_t(0)
            if k.GetProcessAffinityMask(k.GetCurrentProcess(), ctypes.byref(pm), ctypes.byref(sm)):
                usable = _bits(pm.value)
        return cores_from_masks(_win_core_masks(), usable)
    except Exception:
        return []


def _win_own_mask():
    """This process's affinity mask as a CPU set; None when it cannot be told whole (a failing call, a process over
    several processor groups, whose masks read 0, or a KAFFINITY too narrow for every CPU: 32-bit Python under WOW64)."""
    import ctypes
    try:
        k = _k32()
        pm, sm = ctypes.c_size_t(0), ctypes.c_size_t(0)
        if not k.GetProcessAffinityMask(k.GetCurrentProcess(), ctypes.byref(pm), ctypes.byref(sm)):
            return None
        if not pm.value or not _masks_whole(ctypes.sizeof(ctypes.c_void_p), os.cpu_count() or 0):
            return None
        return frozenset(_bits(pm.value))
    except Exception:
        return None


def _win_cpu_sets_clear(pid):
    """Process pid's (None: this one's) CPU Sets: True when GetProcessDefaultCpuSets says none and
    GetThreadSelectedCpuSets says none for every one of its threads in a complete Toolhelp thread list (at least one
    thread); False when a CPU Set is seen anywhere, whatever else failed (Process Lasso's rules, a game thread's own
    choice: a positive is never lost behind an unreadable process or thread, Codex r259b #1); None when it cannot be
    told (a call missing or failing, a process or thread that cannot be opened, a list cut short or empty). Every
    read is made before None is answered: the process and the thread queries are set up apart (one entry point
    missing never keeps the other's positive from being seen, Codex r259c P3). Windows 10 and later."""
    import ctypes
    from ctypes import wintypes
    try:
        k = _k32()
        own = pid is None or pid == os.getpid()
        pid = os.getpid() if own else int(pid)
    except Exception:
        return None

    def query(name):            # the CPU Sets query, or None when it cannot be set up (that read is then unknown)
        try:
            f = getattr(k, name)
            f.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
            f.restype = wintypes.BOOL
            return f
        except Exception:
            return None
    fp, ft = query("GetProcessDefaultCpuSets"), query("GetThreadSelectedCpuSets")
    try:
        k.OpenThread.restype = wintypes.HANDLE
        k.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    except Exception:
        pass                    # (an OpenThread that fails below is an unknown thread)

    def count(f, h):            # 0 none, n > 0 that many, None unknown (the documented zero-buffer call)
        if f is None:
            return None
        try:
            need = wintypes.ULONG(0)
            if f(h, None, 0, ctypes.byref(need)):
                return 0
            return int(need.value) if ctypes.get_last_error() == 122 and need.value else None  # INSUFFICIENT_BUFFER
        except Exception:
            return None

    unknown = False
    try:
        h = k.GetCurrentProcess() if own else k.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED_INFORMATION
    except Exception:
        h = None
    if not h:
        unknown = True
    else:
        try:
            n = count(fp, h)
        finally:
            if not own:
                k.CloseHandle(h)
        if n:
            return False
        unknown |= n is None
    tids, complete = _win_threads(pid)
    unknown |= not complete or not tids or ft is None
    for tid in (tids if ft is not None else ()):
        try:
            th = k.OpenThread(0x0800, False, tid)       # THREAD_QUERY_LIMITED_INFORMATION
        except Exception:
            th = None
        if not th:
            unknown = True
            continue
        try:
            n = count(ft, th)
        finally:
            k.CloseHandle(th)
        if n:
            return False
        unknown |= n is None
    return None if unknown else True


TE_OWNER_END = 16           # THREADENTRY32: dwSize, cntUsage, th32ThreadID, th32OwnerProcessID end at byte 16


def _win_threads(pid):
    """(thread ids of process pid, complete) from a Toolhelp TH32CS_SNAPTHREAD snapshot. complete only when the walk
    ended with ERROR_NO_MORE_FILES and every entry's dwSize covered its owner pid (any other Thread32First /
    Thread32Next failure cuts the list short: Codex r259b #1); on an exception in the walk the ids collected so far
    and False (Codex r259c P3: a thread already listed is still queried); ([], False) when no snapshot is taken."""
    import ctypes
    from ctypes import wintypes

    class TE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ThreadID", wintypes.DWORD),
                    ("th32OwnerProcessID", wintypes.DWORD), ("tpBasePri", ctypes.c_long),
                    ("tpDeltaPri", ctypes.c_long), ("dwFlags", wintypes.DWORD)]
    out, complete = [], True
    try:
        k = _k32()
        snap = k.CreateToolhelp32Snapshot(0x4, 0)       # TH32CS_SNAPTHREAD (every process's threads)
        if not snap or snap == wintypes.HANDLE(-1).value:
            return [], False
        try:
            e = TE()
            e.dwSize = ctypes.sizeof(TE)
            ok = k.Thread32First(snap, ctypes.byref(e))
            while ok:
                if e.dwSize < TE_OWNER_END:
                    complete = False
                elif int(e.th32OwnerProcessID) == pid:
                    out.append(int(e.th32ThreadID))
                e.dwSize = ctypes.sizeof(TE)
                ok = k.Thread32Next(snap, ctypes.byref(e))
            if ctypes.get_last_error() != 18:          # ERROR_NO_MORE_FILES: the only end of a whole list
                complete = False
        finally:
            k.CloseHandle(snap)
    except Exception:
        return out, False
    return out, complete


def _win_set(pid, cpus):
    """Process pid's (None: this one's) CPUs; 1 if set, else 0."""
    try:
        k = _k32()
        if pid is None or pid == os.getpid():
            return 1 if k.SetProcessAffinityMask(k.GetCurrentProcess(), _mask(cpus)) else 0
        h = k.OpenProcess(0x0200 | 0x1000, False, int(pid))     # PROCESS_SET_INFORMATION | QUERY_LIMITED_INFORMATION
        if not h:
            return 0
        try:
            return 1 if k.SetProcessAffinityMask(h, _mask(cpus)) else 0
        finally:
            k.CloseHandle(h)
    except Exception:
        return 0


def _win_processes():
    """[(pid, parent pid, exe name)] of the running processes (a Toolhelp snapshot)."""
    import ctypes
    from ctypes import wintypes

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]
    out = []
    try:
        k = _k32()
        snap = k.CreateToolhelp32Snapshot(0x2, 0)       # TH32CS_SNAPPROCESS
        if not snap or snap == wintypes.HANDLE(-1).value:
            return out
        try:
            e = PE()
            e.dwSize = ctypes.sizeof(PE)
            ok = k.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                out.append((int(e.th32ProcessID), int(e.th32ParentProcessID), e.szExeFile))
                ok = k.Process32NextW(snap, ctypes.byref(e))
        finally:
            k.CloseHandle(snap)
    except Exception:
        pass
    return out
