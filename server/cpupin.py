"""Separate cores for the world server and the game (Linux; a recorded session 2026-10-15, Las Vegas: whenever the
server's workers were busy the game fell to 12-24 fps with its physics at 0.5-0.9 of real time, even at idle
scheduling priority: the workers ran on the other half of the game's physical cores, hyperthreads sharing the cores'
execution units and caches. With the server on two cores and the game on the other six: 51-56 fps and the physics at
real time while the server worked; the server alone pinned did not help, the game's threads still landed there).

Windows too (KyzoFox 1.5.56): the same split through kernel32 (process affinity masks, which the worker processes
inherit; the cores from GetLogicalProcessorInformation). Before, a Windows server only lowered its priority class,
and on a 6-core laptop (i5-11400H) the CPU sat at 100 % with the game at 17-20 fps; the user fell through a bridge
whose tiles came 19-47 s late. BNGE_SERVER_CORES=<n> sets how many physical cores the server gets.

    server_cpus, game_cpus = split()              # the CPU sets, or (None, None) when it cannot be done
    pin_self(server_cpus)                          # the server (its threads and worker processes inherit it)
    pin_game(game_cpus)                            # every thread of the running game
"""
import json
import os
import sys

EXE = "BeamNG.drive.x64"
WIN = sys.platform == "win32"
WIN_EXE = EXE.lower() + ".exe"
SERVER_SHARE = 0.25         # of the physical cores, at least one, never more than half


def _siblings(usable=None):
    """[(core key, [cpu ids])] of the usable CPUs (default: this process's) grouped by physical core, in core order."""
    if WIN:
        return _win_cores(usable)
    if usable is None:
        usable = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else []
    groups = {}
    for cpu in usable:
        base = f"/sys/devices/system/cpu/cpu{cpu}/topology/"
        try:
            core = int(open(base + "core_id").read())
            pkg = int(open(base + "physical_package_id").read())
        except (OSError, ValueError):
            core, pkg = cpu, 0
        groups.setdefault((pkg, core), []).append(cpu)
    return sorted(groups.items())


FEW_CORES = 4               # a machine of this many physical cores or fewer (a Steam Deck): native_threads' rule


def native_threads(server_cpus):
    """The cap on the native kernels' threads per call (earthfast par.rs, BNGE_NATIVE_THREADS) for the server's CPU set,
    or None for no cap of its own (the kernels stop at the process's CPU set and at 8 anyway). On a machine of FEW_CORES
    physical cores or fewer, one thread per physical core of the server's set: the hyperthread siblings are left to the
    server's other processes, whose kernels may run at the same time (a Steam Deck: 2 a call)."""
    if not server_cpus:
        return None
    try:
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
    take, used, worth, nfast = [], 0, 0.0, 0
    for i in order:
        is_fast = caps[i] >= 1.0
        if explicit:
            if len(take) >= k:
                break
        elif mode == "efficiency" and used >= k * max(width):
            break
        elif mode == "performance" and len(take) >= k:
            break
        elif mode == "auto" and is_fast and nfast and worth >= k:
            continue                            # (fast cores past the first only while the worth is short of k)
        if used + width[i] > half or (is_fast and nfast >= spare):
            continue
        take.append(i)
        used += width[i]
        worth += min(1.0, caps[i])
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


def split(share=SERVER_SHARE, read=None):
    """(server CPU set, game CPU set): the last cores (with their hyperthread siblings) for the server.

    The share is counted in whole cores, a core being as many CPUs as the machine's widest core has. Where the cores
    are not all alike (Intel since the 12th generation: efficiency cores of one thread, numbered after the performance
    cores of two), the last cores are the single-thread ones, and a quarter of an i7-12700K's twelve cores was its
    last three efficiency cores: 3 of 20 CPUs for the server and its worker processes (a recorded session 2026-11-13:
    the event loop stalled 53 times, 555 s in all, a terrain block queued 812 s). So cores are taken from the end until
    they hold that many CPUs, still never more than half of the cores: there the four efficiency cores and one
    performance core. On a machine whose cores are alike this is the same split as before.

    Where the cores are of two classes (core_capacities; tq256: a player's server could not keep up with a city on
    the E-cores and could on the P-cores), BNGE_SERVER_CORE_CLASS / the settings page's "World server CPU core type"
    chooses (plan_split; "auto" by default). read: the /sys reader (tests)."""
    cores = _siblings()
    caps, source = (None, "")
    if len(cores) >= 4:
        caps, source = core_capacities(cores, read)
    mode = core_class()
    server, game, how = plan_split(cores, caps, share, _want(), mode)
    FAST.clear()
    if caps and len(caps) == len(cores) and any(c < 1.0 for c in caps):
        FAST["cpus"] = frozenset(c for (_, cpus), cap in zip(cores, caps) if cap >= 1.0 for c in cpus)
    INFO.clear()
    INFO.update(source=source, mode=mode, how=how, cores=len(cores),
                fast=sum(1 for c in caps if c >= 1.0) if caps else len(cores),
                slow=sum(1 for c in caps if c < 1.0) if caps else 0)
    return server, game


def describe():
    """The last split's core classes and choice, for the server's startup `cores:` line."""
    if not INFO:
        return ""
    if not INFO.get("slow"):
        src = INFO.get("source")
        out = "core classes: one" + (f" ({src})" if src and src != "one class" else "")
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
SLOW_RATIO = 0.8            # a core under this share of the fastest core's capacity is slow (an Intel E-core ~0.6-0.75;
                            # preferred / favoured cores, ~4 %, and AMD's prefcore ranking, 166-196, are not a class)
SLOW_WORTH = 0.6            # a slow core's worth in fast cores where the source gives no ratio (the PMU lists, Windows)
GAME_MIN_FAST = 4           # fast cores the game keeps whatever the server's class choice


def core_class(environ=None):
    v = str((os.environ if environ is None else environ).get(CORE_CLASS_ENV, "")).strip().lower()
    return v if v in CORE_CLASSES else "auto"


def _read_sys(path):
    try:
        with open(path, encoding="ascii") as f:
            return f.read()
    except (OSError, ValueError):
        return None


def cpu_list(text):
    """The CPU ids of a Linux cpu list ("0-15,20"), [] when it does not parse."""
    out = []
    try:
        for part in (text or "").strip().split(","):
            if not part:
                continue
            a, _, b = part.partition("-")
            lo, hi = int(a), int(b or a)
            if hi < lo or hi - lo > 4096:
                return []
            out.extend(range(lo, hi + 1))
    except ValueError:
        return []
    return out


def _numbers(cpus, read, fmt):
    """{cpu: value} of a per-CPU /sys file, or None unless every CPU has a positive number."""
    out = {}
    for c in cpus:
        try:
            v = float((read(fmt.format(c)) or "").strip())
        except ValueError:
            return None
        if not v > 0:
            return None
        out[c] = v
    return out


PMU_CLASSES = (("cpu_core", 1.0), ("cpu_atom", None), ("cpu_lowpower", None))   # (Intel's hybrid PMUs, kernel 5.13+)
LOWPOWER_WORTH = 0.4        # a low-power E-core's worth (a Core Ultra's LP-E cores) where the source gives no ratio


def _pmu_classes(cpus, read):
    """({cpu: worth}, source) from the hybrid PMUs' CPU lists when they are disjoint, hold every CPU and name a fast
    class and a slow one; ({}, "") otherwise. The worths: each CPU's cpu_capacity share of the fastest where those
    numbers set every slow CPU below every fast one (capped under SLOW_RATIO: the lists say slow), else SLOW_WORTH
    (cpu_atom) and LOWPOWER_WORTH (cpu_lowpower)."""
    lists, seen = {}, set()
    for name, _ in PMU_CLASSES:
        got = set(cpu_list(read(f"/sys/devices/{name}/cpus"))) & set(cpus)
        if got & seen:
            return {}, ""
        seen |= got
        if got:
            lists[name] = got
    if "cpu_core" not in lists or len(lists) < 2 or seen != set(cpus):
        return {}, ""
    worth = {c: (1.0 if name == "cpu_core" else SLOW_WORTH if name == "cpu_atom" else LOWPOWER_WORTH)
             for name, got in lists.items() for c in got}
    nums = _numbers(cpus, read, "/sys/devices/system/cpu/cpu{}/cpu_capacity")
    if nums and max(nums[c] for c in cpus if worth[c] < 1.0) < min(nums[c] for c in lists["cpu_core"]):
        top = max(nums.values())
        worth = {c: (1.0 if w >= 1.0 else min(nums[c] / top, round(SLOW_RATIO * 0.99, 3))) for c, w in worth.items()}
    return worth, "/".join(name for name, _ in PMU_CLASSES if name in lists)


def linux_cpu_capacities(cpus, read=None):
    """({cpu: capacity relative to the fastest, 0..1}, source) from the first /sys source that tells the CPUs apart
    ({}, "one class" when none does). The hybrid PMUs' lists first (hardware classes, r256a: capacities 1024 / 880 /
    450 put an 880 E-core among the fast ones by ratio), then cpu_capacity and cpuinfo_max_freq by SLOW_RATIO (the
    last needs corroboration: core_capacities). Missing or unreadable files: the next source."""
    read = read or _read_sys
    cpus = sorted(set(cpus))
    if not cpus:
        return {}, "one class"
    worth, name = _pmu_classes(cpus, read)
    if worth:
        return worth, name
    base = "/sys/devices/system/cpu/cpu{}/"
    for fmt, name in ((base + "cpu_capacity", "cpu_capacity"), (base + "cpufreq/cpuinfo_max_freq", "cpuinfo_max_freq")):
        vals = _numbers(cpus, read, fmt)
        if not vals:
            continue
        top = max(vals.values())
        rel = {c: v / top for c, v in vals.items()}
        if min(rel.values()) < SLOW_RATIO:
            return rel, name
    return {}, "one class"


def parse_core_classes(buf, ptr=8):
    """[(group, mask, EfficiencyClass)] of the RelationProcessorCore records in a GetLogicalProcessorInformationEx
    buffer (bytes; ptr: the size of a KAFFINITY), [] when a record does not fit. Pure: every read bound-checked."""
    import struct
    out, off, gsz = [], 0, ptr + 8
    while off + 8 <= len(buf):
        rel, size = struct.unpack_from("<II", buf, off)
        if size < 8 or off + size > len(buf):
            return []
        if rel == 0:                    # RelationProcessorCore: Flags, EfficiencyClass, Reserved[20], GroupCount
            if size < 32 + gsz:
                return []
            eff = buf[off + 9]
            count = struct.unpack_from("<H", buf, off + 30)[0]
            for i in range(count):
                at = off + 32 + i * gsz
                if at + gsz > off + size:
                    return []
                mask = int.from_bytes(buf[at:at + ptr], "little")
                group = struct.unpack_from("<H", buf, at + ptr)[0]
                out.append((group, mask, eff))
        off += size
    return out


def win_cpu_capacities(records):
    """({cpu: 1.0 for the highest EfficiencyClass, SLOW_WORTH below it}, source) from parse_core_classes' records of a
    machine of one processor group ({}, "one class" when all are alike, as on every non-hybrid CPU)."""
    eff = {}
    if any(group != 0 for group, _mask, _e in records):
        # (over 64 CPUs: the classes' masks and the affinity masks this module sets can be of different groups, r256a)
        return {}, "several processor groups"
    for group, mask, e in records:
        for c in _bits(mask):
            eff[c] = e
    if len(set(eff.values())) < 2:
        return {}, "one class"
    top = max(eff.values())
    return {c: (1.0 if e == top else SLOW_WORTH) for c, e in eff.items()}, "EfficiencyClass"


def _masks_whole(ptr, ncpu):
    """Does a KAFFINITY of ptr bytes hold all ncpu CPUs? (32-bit Python under WOW64 gets masks folded to 32 bits.)"""
    return ncpu <= ptr * 8


def _win_core_classes():
    """GetLogicalProcessorInformationEx(RelationProcessorCore) as parse_core_classes' records ([] on any failure)."""
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    f = k.GetLogicalProcessorInformationEx
    f.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    f.restype = ctypes.c_int
    n = ctypes.c_ulong(0)
    f(0, None, ctypes.byref(n))
    if not 0 < n.value < (1 << 22) or not _masks_whole(ctypes.sizeof(ctypes.c_void_p), os.cpu_count() or 0):
        return []
    buf = ctypes.create_string_buffer(n.value)
    if not f(0, buf, ctypes.byref(n)):
        return []
    return parse_core_classes(buf.raw[:n.value], ctypes.sizeof(ctypes.c_void_p))


def core_capacities(cores, read=None, win=None, win_records=None):
    """([capacity per core of cores: 1.0 for a fast core, its share of the fastest for a slow one] or None when the
    cores are of one class or nothing tells, source). Never raises: any failure is one class (the old split).
    read: the Linux /sys reader, win / win_records: the Windows path and its records (tests)."""
    try:
        if WIN if win is None else win:
            per_cpu, source = win_cpu_capacities(_win_core_classes() if win_records is None else win_records)
        else:
            per_cpu, source = linux_cpu_capacities([c for _, cpus in cores for c in cpus], read)
        if not per_cpu:
            return None, source
        caps = []
        for _, cpus in cores:
            if any(c not in per_cpu for c in cpus):
                return None, source + " incomplete"
            caps.append(max(per_cpu[c] for c in cpus))
        top = max(caps)
        caps = [1.0 if c >= SLOW_RATIO * top else round(c / top, 3) for c in caps]
        if source == "cpuinfo_max_freq" and any(c < 1.0 for c in caps):
            # (maximum frequencies alone: a binning or a firmware cap can look like a class. Taken only where the slow
            # cores are also the narrow ones, every one of fewer threads than every fast core: Intel's E-cores)
            width = [len(cpus) for _, cpus in cores]
            if max(w for w, c in zip(width, caps) if c < 1.0) >= min(w for w, c in zip(width, caps) if c >= 1.0):
                return None, source + " uncorroborated"
        return (caps if any(c < 1.0 for c in caps) else None), source
    except Exception as e:      # (a /sys or kernel32 surprise: the split as before)
        return None, f"not detected ({type(e).__name__})"


# The settings page's Performance section (GitHub #529: an i5-3470's map loading paused 10-20 s with the server on one of
# its four cores at low priority; on two at normal priority, BNGE_SERVER_CORES=2 and --nice 0 in run_server.bat, a few
# seconds): the mod writes them to its settings file in the game's user folder (settings.lua M.FILE, as bmplaunch reads
# beammpOnLaunch), read when the server starts. "auto" / "low": the defaults above.
MOD_SETTINGS = ("settings", "beamngEarth.json")
LIGHT_GROUND_PRESETS = ("low", "medium")   # the mod's quality presets whose groundGrid is "2" (settings.lua PRESETS)
CORE_CHOICES = ("1", "2", "3", "4", "6", "8")
# (the settings page's "World server CPU core type", serverCoreClass: CORE_CLASSES below, "auto" the default)
PRIORITIES = ("low", "normal")


def player_settings(user_dir):
    """{"cores": n, "priority": "normal", "models3dmr": False} of the player's choices on the settings page (absent:
    "auto" / "low" / on, or no settings file). The game writes its file names in lower case on Linux (settings/beamngearth.json)."""
    out = {}
    if not user_dir:
        return out
    d = None
    for name in (MOD_SETTINGS[1], MOD_SETTINGS[1].lower()):
        try:
            with open(os.path.join(user_dir, MOD_SETTINGS[0], name), encoding="utf-8") as f:
                d = json.load(f)
            break
        except (OSError, ValueError):
            continue
    if not isinstance(d, dict):
        return out
    cores = str(d.get("serverCores", "auto"))
    if cores in CORE_CHOICES:
        out["cores"] = int(cores)
    if str(d.get("serverPriority", "low")) == "normal":
        out["priority"] = "normal"
    core_class = str(d.get("serverCoreClass", "auto"))     # (the page's "World server CPU core type", tq256)
    if core_class in CORE_CLASSES[1:]:
        out["core_class"] = core_class
    if d.get("teleportPriority") is True:
        out["teleport_full"] = True
    if d.get("telemetry") is False:                 # (the settings page's Anonymous usage statistics: telemetry.py)
        out["telemetry"] = False
    # (its sub-switches and the welcome page's choice: telemetry.py sends nothing before the choice was made)
    for key in ("telemetryPerf", "telemetryNet"):
        if d.get(key) is False:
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
    if d.get("models3dmr") is False:
        out["models3dmr"] = False
    ram = str(d.get("maxRamGb", "auto"))       # the settings page's Max RAM for BeamNG.Earth (budget.SETTING_ENV)
    try:
        if ram != "auto" and 0 < float(ram) < 1e6:
            out["max_ram_gb"] = float(ram)
    except ValueError:
        pass
    # the Low / Medium presets' lighter ground (heightmap.ground_square); a file from before the setting existed follows
    # its quality preset, as the mod's settings do (settings.lua: a knob a file lacks takes its preset's value)
    grid = d.get("groundGrid")
    if grid is None and str(d.get("quality", "")) in LIGHT_GROUND_PRESETS:
        grid = "2"
    if str(grid) == "2":
        out["ground_square"] = "2"
    return out


def apply_player_settings(user_dir, nice, default_nice, environ=None):
    """The settings page's choices (player_settings) applied where the player set nothing by hand: the cores as
    BNGE_SERVER_CORES in environ (default os.environ; split reads it), the core type as BNGE_SERVER_CORE_CLASS, "normal" priority as niceness 0 when nice is
    still default_nice (a --nice given wins), the 3dmr.eu models off as BNE_3DMR=off (threedmr.enabled). Returns (the
    niceness to use, [what changed] for the log)."""
    environ = os.environ if environ is None else environ
    chosen, notes = player_settings(user_dir), []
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
    return nice, notes


# --- what BeamNG.Earth set, and only that (tq256: "any way to get the server off of the e-cores without setting the
# affinity every time?": a set made in Task Manager or by Process Lasso was undone at the next teleport, catch-up or
# hello; tq257: one rule, one record, one result for every write) ----------------------------------------------------
# The rule (_apply): a target's CPU set (a Linux thread's, a Windows process's) is replaced only when it is one this
# module confirmed on that process at its last write (the set asked for and the set read back after it), or what the
# kernel makes of one when CPUs go (hotplug, a cpuset that shrank or moved: the set's CPUs still allowed, or every
# allowed CPU where none is left), or, before any write to the process, the widest set it may have (_unrestricted), the
# set the server started on (_START: a game the same launcher started), or for a worker process a set its server holds
# from this module (inherited when it started); or when it cannot be read (as before). Anything else is the player's:
# left, and said once. Windows CPU Sets on a process (Process Lasso's CPU Sets rules) are the player's whatever its mask
# says: a hard mask would take their place. Not distinguishable, accepted: the player setting by hand the very set this
# module set last (read as ours).
# The record (_OWN): (kind, pid) -> (the process's start time, the sets its threads hold from this module after the
# last apply: the set asked and the set read back on each thread written or already on it, and on a thread whose write
# was refused the set it still holds). It changes only from those outcomes, never from what was asked. A pid whose start
# time differs is another process (a reused pid): its record is dropped. The game's records are kept in STATE["path"]
# (the game's temp/beamngEarth/cpupin.json) across the server's restarts (the settings page's restart button: the game
# still holds the old server's split, which must not read as the player's), read once before anything is written there.
# The result (Applied): what was done, which earthd's startup, boosts and catch-up act on instead of what they asked.
LOG = None                  # earthd: log.info
STATE = {"path": None}
_START = {}                 # "cpus": the server's CPU set before pin_self
_OWN = {}                   # (kind, pid): (start time, frozenset of frozensets): the record above
_SAID = {}                  # a key: the hand-set CPU set (or count) said last: the log once per change, no ownership
_SAVED = {}                 # "text": STATE["path"]'s content as last read or written; "loaded": the path read


def _ident(pid=None):
    """Process pid's (None: this one's) start time, an int that tells a reused pid from the process that had it before
    (Linux: /proc/<pid>/stat's starttime; Windows: GetProcessTimes' creation time); None when it cannot be read (a
    process gone)."""
    pid = os.getpid() if pid is None else int(pid)
    try:
        if WIN:
            import ctypes
            from ctypes import wintypes
            k = _k32()
            h = k.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                t = [wintypes.FILETIME() for _ in range(4)]
                if not k.GetProcessTimes(wintypes.HANDLE(h), *[ctypes.byref(x) for x in t]):
                    return None
                return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
            finally:
                k.CloseHandle(h)
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as f:
            return int(f.read().rsplit(")", 1)[1].split()[19])
    except Exception:
        return None


def _affinity(pid=None):
    """Process pid's (None: this one's) CPU set as a frozenset (Linux: its main thread's), None when it cannot be read."""
    try:
        if WIN:
            return _win_get(pid)
        if hasattr(os, "sched_getaffinity"):
            return frozenset(os.sched_getaffinity(os.getpid() if pid is None else pid)) or None
    except (OSError, ValueError, TypeError):
        pass
    return None


def _unrestricted(pid=None):
    """The widest CPU set process pid (None: this one) may have, as a frozenset (None when it cannot be told): Windows,
    the system's affinity mask; Linux, its cgroup's cpuset.cpus.effective (cgroup v2), else the online CPUs."""
    try:
        if WIN:
            return _win_get(pid, system=True)
        cg = _read_sys(f"/proc/{os.getpid() if pid is None else pid}/cgroup") or ""
        for line in cg.splitlines():
            if line.startswith("0::"):
                eff = cpu_list(_read_sys("/sys/fs/cgroup" + line[3:].strip().rstrip("/") + "/cpuset.cpus.effective"))
                if eff:
                    return frozenset(eff)
        online = cpu_list(_read_sys("/sys/devices/system/cpu/online"))
        if online:
            return frozenset(online)
        return frozenset(range(os.cpu_count() or 0)) or None
    except Exception:
        return None


class Applied:
    """What one pin_self / pin_tree / pin_game call did, from the writes' outcomes (tq257). n: the threads (Windows:
    processes) on the target after it; hand: targets left as the player set them; failed: targets whose write was
    refused (one that ended meanwhile is neither); main: this process's own outcome for pin_self / pin_tree ("ok",
    "hand", "failed", "partial": some of its threads refused; None for pin_game or when nothing was asked)."""
    __slots__ = ("n", "hand", "failed", "main")

    def __init__(self, main=None):
        self.n = self.hand = self.failed = 0
        self.main = main

    @property
    def on(self):
        """The target in force: this process wholly on it (pin_self / pin_tree) or some game thread (pin_game), and
        no write refused."""
        return (self.main == "ok" if self.main is not None else self.n > 0) and not self.failed

    def add(self, n, hand, failed):
        self.n, self.hand, self.failed = self.n + n, self.hand + hand, self.failed + failed

    def why(self):
        """Why not on, for the log."""
        if self.main == "hand":
            return "the server's CPUs set by hand"
        if self.failed:
            return f"{self.failed} of the writes refused"
        if self.hand and not self.n:
            return "set by hand"
        return "nothing to set" if not self.n else "on"

    def __repr__(self):
        return f"Applied(main={self.main}, n={self.n}, hand={self.hand}, failed={self.failed})"


def _say(key, text, cur):
    """LOG(text) once per change of cur under key."""
    if _SAID.get(key) != cur:
        _SAID[key] = cur
        if LOG:
            LOG(text)


def _apply(kind, pid, target, inherit=frozenset()):
    """target on process pid where the rule above allows it (Linux: thread by thread; Windows: the process's mask), the
    record from the outcomes. (process outcome, threads on the target, threads left as the player's, threads refused);
    the outcome is "ok", "hand", "failed" (its main thread's write refused), "partial" (another thread's) or "gone"."""
    target = frozenset(target)
    key = (kind, pid)
    ident = _ident(pid)
    rec = _OWN.get(key)
    if rec is not None and rec[0] is not None and ident is not None and rec[0] != ident:
        del _OWN[key]                   # (a reused pid: another process, nothing of ours)
        rec = None
    sets = rec[1] if rec is not None else None
    base = frozenset(s for s in (_START.get("cpus"),) if s) | frozenset(inherit)
    unres = []

    def allowed():                      # (read once per process, and only when needed)
        if not unres:
            unres.append(_unrestricted(pid))
        return unres[0]

    def derived(cur, among):            # (cur is one of among, or what the kernel made of one when CPUs went)
        if cur in among:
            return True
        a = allowed()
        return bool(a) and any(cur == ((s & a) or a) for s in among)

    def ours(cur):
        if cur is None:
            return True
        if sets is not None:
            return derived(cur, sets)
        return cur == allowed() or derived(cur, base)

    held, n, hand, failed, lead = set(), 0, 0, 0, "gone"
    if WIN:
        cur = _affinity(pid)
        if _win_cpu_sets(pid):
            _say(key, f"cores: {kind} {pid} has Windows CPU Sets (set by hand, not by BeamNG.Earth): left as they are",
                 "cpusets")
            return "hand", 0, 1, 0
        if not ours(cur):
            _say(key, f"cores: {kind} {pid}'s CPUs {_fmt(cur)} were set by hand (not by BeamNG.Earth): left as they are",
                 cur)
            return "hand", 0, 1, 0
        want = frozenset(c for c in target if 0 <= c < 64)         # (processor group 0: _mask)
        if cur == want:
            held.add(want)
        elif _win_set(pid, target):
            back = _affinity(pid)
            held |= {want} | ({back} if back else set())
        elif _ident(pid) is None:
            return "gone", 0, 0, 0
        else:
            if cur:
                held.add(cur)           # (still ours: tried again next time)
                _OWN[key] = (ident, frozenset(held))
            return "failed", 0, 0, 1
        _OWN[key] = (ident, frozenset(held))
        _SAID.pop(key, None)
        return "ok", 1, 0, 0
    try:
        tids = sorted(int(t) for t in os.listdir(f"/proc/{pid}/task"))
    except (OSError, ValueError):
        return "gone", 0, 0, 0
    # (the main thread first: a CPU set the player gave it (taskset -p sets that thread alone) is the whole process's,
    # none of its other threads touched then, as on Windows, where the mask is the process's; r256a)
    tids = [pid] * (pid in tids) + [t for t in tids if t != pid]
    for tid in tids:
        try:
            cur = frozenset(os.sched_getaffinity(tid)) or None
        except ProcessLookupError:
            continue                    # (the thread ended)
        except OSError:
            cur = None
        if not ours(cur):
            hand += 1
            if tid == pid:
                _say(key, f"cores: {kind} {pid}'s CPUs {_fmt(cur)} were set by hand (not by BeamNG.Earth): left as "
                          f"they are", cur)
                return "hand", 0, 1, 0
            continue
        if cur != target:
            try:
                os.sched_setaffinity(tid, target)
            except ProcessLookupError:
                continue
            except OSError:
                failed += 1
                if cur:
                    held.add(cur)       # (still ours: tried again next time)
                if tid == pid:
                    lead = "failed"
                continue
            try:
                back = frozenset(os.sched_getaffinity(tid)) or None
            except OSError:
                back = None
            if back:
                held.add(back)
        held.add(target)
        n += 1
        if tid == pid:
            lead = "ok"
    if held:
        _OWN[key] = (ident, frozenset(held))
    _SAID.pop(key, None)
    if hand:
        _say(("threads",) + key, f"cores: {hand} of {kind} {pid}'s threads have CPU sets of their own: left as "
                                 f"they are", hand)
    if lead == "ok" and failed:
        lead = "partial"
    return lead, n, hand, failed


def _fmt(cpus):
    return ",".join(map(str, sorted(cpus or ())))


def pin_self(cpus):
    """This process on cpus (its threads; the worker processes started later inherit it). Applied: main "ok" when in
    force; "hand" (Windows CPU Sets on the server: the player's) or "failed": earthd then splits nothing."""
    out = Applied()
    if not cpus or not (WIN or hasattr(os, "sched_setaffinity")):
        return out
    _START["cpus"] = start = _affinity()   # (what the server inherited: the launcher's, a taskset's or start /affinity's)
    out.main, n, hand, failed = _apply("server", os.getpid(), cpus)
    out.add(n, hand, failed)
    if not out.on and out.main != "hand" and start and start != frozenset(cpus):
        _apply("server", os.getpid(), start)   # (no split then: the threads that took it back where they started)
    return out


def _good_set(cpus):
    return isinstance(cpus, list) and 0 < len(cpus) <= 4096 and all(type(c) is int and 0 <= c < 4096 for c in cpus)


def _ensure_loaded():
    if STATE["path"] and _SAVED.get("loaded") != STATE["path"]:
        _SAVED["loaded"] = STATE["path"]
        _load_state()


def _load_state():
    """The game's records from STATE["path"] ({"game": {"<pid>": {"start": <start time>, "sets": [[cpus], ...]}}}),
    those whose process still has that start time (a pid reused, or a game that ended, is no record; no scan of the
    running games, which may come back empty). Each entry and each set checked on its own: a bad one is skipped."""
    try:
        with open(STATE["path"], encoding="utf-8") as f:
            text = f.read()
        _SAVED["text"] = text
        game = json.loads(text).get("game")
    except (OSError, ValueError, TypeError, AttributeError):
        return
    if not isinstance(game, dict):
        return
    for pid, entry in game.items():
        try:
            pid = int(pid)
            if not 0 < pid < 1 << 32 or not isinstance(entry, dict):
                continue
            start, sets = entry.get("start"), entry.get("sets")
            if type(start) is not int or not isinstance(sets, list) or start != _ident(pid):
                continue
            good = frozenset(frozenset(c) for c in sets if _good_set(c))
            if good and ("game", pid) not in _OWN:
                _OWN[("game", pid)] = (start, good)
        except (ValueError, TypeError, OverflowError):
            continue


def _save_state():
    """The game's records to STATE["path"] when they differ from what the file holds (a hello pins the game each time);
    never before the file was read (_ensure_loaded)."""
    if not STATE["path"] or _SAVED.get("loaded") != STATE["path"]:
        return
    game = {str(pid): {"start": start, "sets": sorted(sorted(c) for c in sets)}
            for (kind, pid), (start, sets) in sorted(_OWN.items()) if kind == "game" and start is not None}
    text = json.dumps({"game": game}, sort_keys=True)
    if text == _SAVED.get("text"):
        return
    try:
        tmp = f"{STATE['path']}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, STATE["path"])
        _SAVED["text"] = text
    except OSError:
        pass


WINE_LOADERS = ("wine64-preloader", "wine-preloader", "wine64", "wine")


def game_pids():
    """The running game's main processes (not its CEF helpers) of this user: Linux, its native build or its Windows
    build under Wine / Proton."""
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
            if exe != EXE and exe not in WINE_LOADERS:
                continue
            with open(f"/proc/{d}/cmdline", "rb") as f:
                cmd = f.read()
            if b"--type=" in cmd:
                continue
            # (the Windows game under Wine / Proton beside a native server, the AppImage's Proton route, r256a: the
            # loader's first argument is the game's Windows path)
            if exe != EXE and cmd.split(b"\0")[0].replace(b"\\", b"/").rsplit(b"/", 1)[-1].lower() != WIN_EXE.encode():
                continue
            out.append(int(d))
        except OSError:
            continue
    return out


def pin_game(cpus):
    """Every thread of the game on cpus where the rule allows (_apply). Applied (n: threads, Windows: processes)."""
    out = Applied()
    if not cpus or not (WIN or hasattr(os, "sched_setaffinity")):
        return out
    _ensure_loaded()                    # (before any write of the file: r256b, an empty first scan erased it)
    pids = game_pids()
    for pid in pids:
        _state, n, hand, failed = _apply("game", pid, cpus)
        out.add(n, hand, failed)
    for key in [k for k in _OWN if k[0] == "game" and k[1] not in pids]:
        now = _ident(key[1])
        if now is None or now != _OWN[key][0]:  # (ended or reused; a scan that missed a running game keeps its record)
            del _OWN[key]
    _save_state()
    return out


# --- the loading boost ------------------------------------------------------------------------------------------------
# Right after a teleport the player stands and waits for the world (2026-10-16: ~30 s in Fells Point, the server's
# four CPUs busy throughout while the game's twelve mostly idled). Until the far field is done or the car moves, the
# server's processes may also run on half of the game's cores (the last ones); they keep their idle scheduling, so a
# game thread that wants a CPU still gets it. Then they go back to their own cores.
LEND_SHARE = 0.5            # of the game's physical cores


FULL_GAME_CORES = 2         # physical cores the game keeps while the server loads at full priority (full_split)


def full_split(server_cpus, game_cpus, keep=FULL_GAME_CORES):
    """(server CPUs, game CPUs) while the server loads at full priority after a teleport (the settings page's
    teleportPriority; the user, 2026-10-31: "after teleport the server takes full priority until it can finish
    loading"): the server on every CPU of the split, the game on its first `keep` physical cores (with their
    hyperthread siblings) alone; None when there is no split or too few cores to leave the game."""
    if not server_cpus or not game_cpus:
        return None
    cores = [cpus for _, cpus in _siblings(sorted(set(game_cpus)))]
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
    cores = [cpus for _, cpus in _siblings(sorted(set(server_cpus) | set(game_cpus))) if set(cpus) <= set(game_cpus)]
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


def _workers():
    """This process's worker processes as multiprocessing knows them (no read of every process: ~470 /proc/<pid>/stat
    reads were 2 s event loop stalls as a teleport's boost came on, 2026-11-07; a Windows Toolhelp snapshot of every
    process 6-9 s, 2026-11-15)."""
    import multiprocessing
    return [p.pid for p in multiprocessing.active_children() if p.pid]


def pin_tree(cpus):
    """This process and its worker processes on cpus where the rule allows (_apply). Over a CPU set the player gave
    this process by hand (main "hand"), its own threads are left and its workers given that set instead (a lend in force
    when the player set it does not stay on them). Applied: on only when this process is wholly on cpus and no worker's
    write was refused."""
    out = Applied()
    if not cpus or not (WIN or hasattr(os, "sched_setaffinity")):
        return out
    me = os.getpid()
    before = _OWN.get(("server", me), (None, frozenset()))[1]
    out.main, n, hand, failed = _apply("server", me, cpus)
    out.add(n, hand, failed)
    target = cpus
    if out.main == "hand":
        target = _affinity()
        if not target:
            return out
    # (a worker without a record of its own holds what the server held when it started: the server's sets before this
    # apply, or after it for one started meanwhile)
    inherit = before | _OWN.get(("server", me), (None, frozenset()))[1]
    kids = _workers()
    for pid in kids:
        _state, n, hand, failed = _apply("worker", pid, target, inherit)
        out.add(n, hand, failed)
    for key in [k for k in _OWN if k[0] == "worker" and k[1] not in kids]:
        del _OWN[key]                   # (workers that ended)
    if out.main == "ok" and out.failed:
        out.main = "partial"            # (on stays false: a worker refused)
    return out


def boost_tree(cpus, base):
    """pin_tree(cpus) for a boost, or back on base (the server's own set) when it did not wholly take (Applied.on false)
    and this process's set is not the player's: a boost half in force would otherwise stay so with nothing recorded to
    end it. The boost's Applied (its caller records the boost on only when .on)."""
    r = pin_tree(cpus)
    if not r.on and r.main != "hand" and base and set(base) != set(cpus):
        pin_tree(base)
    return r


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
    k.GetLogicalProcessorInformation.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    k.SetProcessAffinityMask.restype = wintypes.BOOL
    k.GetProcessAffinityMask.restype = wintypes.BOOL
    return k


def _win_cpu_sets(pid):
    """How many default CPU Sets process pid (None: this one) has (Process Lasso's CPU Sets rules, SetProcessDefaultCpuSets;
    Windows 10 and later), 0 for none or when it cannot be told."""
    import ctypes
    from ctypes import wintypes
    try:
        k = _k32()
        f = k.GetProcessDefaultCpuSets
        f.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
        f.restype = wintypes.BOOL
        need = wintypes.ULONG(0)
        own = pid is None or pid == os.getpid()
        h = k.GetCurrentProcess() if own else k.OpenProcess(0x1000, False, int(pid))
        if not h:
            return 0
        try:
            if f(h, None, 0, ctypes.byref(need)):
                return 0                    # (no CPU Sets: the call needs no buffer)
            return int(need.value) if ctypes.get_last_error() == 122 else 0     # ERROR_INSUFFICIENT_BUFFER
        finally:
            if not own:
                k.CloseHandle(h)
    except Exception:
        return 0


def _win_get(pid, system=False):
    """Process pid's (None: this one's) CPUs in processor group 0 as a frozenset (system: the system's, every CPU the
    process may have), None when it cannot be read."""
    import ctypes
    try:
        k = _k32()
        pm, sm = ctypes.c_size_t(0), ctypes.c_size_t(0)
        if pid is None or pid == os.getpid():
            ok = k.GetProcessAffinityMask(k.GetCurrentProcess(), ctypes.byref(pm), ctypes.byref(sm))
        else:
            h = k.OpenProcess(0x1000, False, int(pid))         # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                ok = k.GetProcessAffinityMask(h, ctypes.byref(pm), ctypes.byref(sm))
            finally:
                k.CloseHandle(h)
        return (frozenset(_bits((sm if system else pm).value)) or None) if ok else None
    except Exception:
        return None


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


def _win_core_masks():
    """The physical cores' processor masks (GetLogicalProcessorInformation, RelationProcessorCore)."""
    import ctypes

    class SLPI(ctypes.Structure):
        _fields_ = [("ProcessorMask", ctypes.c_size_t), ("Relationship", ctypes.c_int),
                    ("Reserved", ctypes.c_ulonglong * 2)]
    k = _k32()
    n = ctypes.c_ulong(0)
    k.GetLogicalProcessorInformation(None, ctypes.byref(n))
    if not n.value:
        return []
    buf = (SLPI * (n.value // ctypes.sizeof(SLPI) + 1))()
    if not k.GetLogicalProcessorInformation(buf, ctypes.byref(n)):
        return []
    return [buf[i].ProcessorMask for i in range(n.value // ctypes.sizeof(SLPI)) if buf[i].Relationship == 0]


def _win_groups():
    """GetActiveProcessorGroupCount (1 on a machine of 64 CPUs or fewer); 1 when it cannot be read."""
    try:
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetActiveProcessorGroupCount.restype = ctypes.c_ushort
        return int(k.GetActiveProcessorGroupCount()) or 1
    except Exception:
        return 1


def _win_cores(usable=None):
    """The cores as _siblings gives them; [] (no split) on a machine of several processor groups, where an affinity
    mask reaches only one of them and the game may run in another (r256a), or where 32-bit masks miss CPUs."""
    try:
        import ctypes
        if _win_groups() > 1 or not _masks_whole(ctypes.sizeof(ctypes.c_void_p), os.cpu_count() or 0):
            return []
        if usable is None:
            import ctypes
            k = _k32()
            pm, sm = ctypes.c_size_t(0), ctypes.c_size_t(0)
            if k.GetProcessAffinityMask(k.GetCurrentProcess(), ctypes.byref(pm), ctypes.byref(sm)):
                usable = _bits(pm.value)
        return cores_from_masks(_win_core_masks(), usable)
    except Exception:
        return []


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
