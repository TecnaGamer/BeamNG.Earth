"""The world server's memory watchdog: the whole server held to its RAM limit (the settings page's "Max RAM for
BeamNG.Earth"; budget.LIMIT_MB, native membudget.rs).

Each process's caches have their own caps (budget.apply), but they add up: a 64 GB PC's server reached 29 GB in a
30-minute drive through three cities (game-less, 2026-11-11), a 16 GB PC's 14.6 GB, and the players' reports show the
server's memory in the 8-24 GB bins for most of their hours while 4 in 10 of those hours had less than 2 GB of the
machine free. Every CHECK_S, in a thread of the server's main process, this measures the whole server (Linux: each
process's PSS and its swapped PSS at the RAM that holds (zram: compressed), the shared pages split fairly; Windows:
private bytes) and hands the numbers to the native
step (fast.ram_watch), which answers:
  - "shed": every process over its share of the limit, or the largest, drops its caches (budget.shed_ask: the workers between jobs or
    when idle, the main process in its tree_publisher thread);
  - "rotate": the pool holding the largest process gets fresh processes (pools.RespawningPool.rotate: its jobs finish
    in the old ones, which then exit and give everything back);
  - "ok" / "wait": nothing now.
Over the limit for HARD_HOLD_S with a far-tile burst running, the burst is stopped first ("burst": its processes get
no new job, finish the ones they were given and exit; no job moves to another process), in place of a replacement;
and no pool's processes are replaced while a stopped burst's are still alive (a replacement beside them would add to
the memory they are about to give back). While the server is over its limit (budget.OVER_LIMIT: two checks running at
or over it, until 3 % under it, _Gate) the background pools (far tiles, far buildings, late work) hand their
processes one job at a time (pools.RespawningPool._admit), half of their processes at once after GATE_RELAX_S; the
pools of the player's own blocks and road tiles are never held. These change when jobs run, never what they make.
No far-tile burst processes start while the room for them is less than they need (budget.ROOM_MB, at the pool's
biggest process; budget.OVER: none at all): under the player's own Max RAM the room left under it, under Auto at least
what the system has free past its reserve and the game's share (native ram_burst_room_mb). The
limit can change while the server runs (set_setting, the settings page); the process counts and the caches' sizes
follow it from the next start. Python here is the glue: reading the processes' memory and acting; the rules are native.
"""
import logging
import multiprocessing
import os
import sys
import threading
import time

import budget
import fast

log = logging.getLogger("earthd.memwatch")

MEMWATCH_KERNEL = 637       # earthfast ram_swap_weight / ram_counted_mb / ram_burst_room_mb
CHECK_S = float(os.environ.get("BNGE_MEMWATCH_S", "") or 5.0)
LOG_EVERY_S = float(os.environ.get("BNGE_MEMWATCH_LOG_S", "") or 300.0)   # a summary line in the log this often
# A shed request goes to the processes holding more than this times an equal share of the limit: a shed costs a worker
# its warm caches (map data cells read again: +17-47 % a road tile, 2026-11-04), so the small ones keep theirs
SHED_SHARE = 1.25
# ... and past the limit itself those of about the largest's size at least: five processes of one size (a 16 GB PC's usual
# state) are all under that share, so a request asked nobody and only started the minute's gap (4642 MB of 5035, the
# largest process 1099 MB against 1259 asked for: 6564 MB twenty seconds later). Under the limit such a request is not made
SHED_LARGEST = 0.97


def shed_from(mbs, total, eff, own=None):
    """MB from which a process is asked to drop its caches (mbs: pid -> MB), or None: nobody to ask (no request). own: a
    process's memory as it counts it itself (budget.process_mb)."""
    share, largest = SHED_SHARE * eff / max(1, len(mbs)), max(mbs.values(), default=0.0)
    ask = share if largest >= share else SHED_LARGEST * largest if total >= eff else None
    if ask is None or largest >= budget.SHED_FLOOR_MB:
        return ask
    # (a process answers no request under the floor: eleven of 560 MB, a share of 572. It counts the pages it shares with
    # the others whole there, which mbs split between them: 20 MB more in a new worker)
    own = own or budget.process_mb
    return ask if any((own(pid) or 0.0) >= budget.SHED_FLOOR_MB for pid, mb in mbs.items() if mb >= ask) else None


ON = os.environ.get("BNGE_MEMWATCH", "on").lower() not in ("off", "0", "false", "no")
# The watchdog never holds the server below this (MB), whatever the setting, Auto or the system's own shortage
# (ram_effective_mb's floor): the lean layout's server process alone holds ~1-1.8 GB and a fresh road process ~0.5 GB, so
# below it every check found the server over its limit and the caches went every minute for nothing (an 8 GB PC's Auto is
# ~2.5 GB, a 4 GB one's 1.5 GB, and a 3 GB setting was lowered to 1.2 GB while the computer was short of memory). The
# settings page's smallest choice (3 GB) for the same reason (22b6f42e: 2 GB held 2.5-2.8 GB)
FLOOR_MB = 3072.0
# Over the limit in force this long (budget.OVER_LIMIT on: two checks running at or over it, until 3 % under it) in spite
# of the sheds and replacements: said once in the log and in the status line (too_low) until the server is back under
# it. Counted anew when the player changes the limit
TOO_LOW_S = 180.0
# The highest Max RAM the settings page offers (GB; the mod's settings.lua maxRamGb): at it, or at the 90 % of the RAM
# an explicit limit is held to, the note does not ask for more (GitHub #1695)
MAX_SETTING_GB = 32.0
# Over the limit this long (s): a far-tile burst running is stopped (pools.ElasticPool.stop_burst) before any pool's
# processes are replaced. The same hold as the native step's before a replacement (membudget.rs HARD_HOLD_S)
HARD_HOLD_S = 20.0
# budget.OVER_LIMIT (the background pools' one job at a time): on once the server is at or over its limit for
# GATE_ENTER_N checks running, off only once it is under GATE_LEAVE_FRAC of it (checks every CHECK_S flipped it either
# way at the limit: one check under it let the whole backlog go). On for GATE_RELAX_S all the same (the server's own
# process alone over the limit, a limit too low for the place: TOO_LOW_S), the gate is relaxed to half of each pool's
# processes (budget.GATE_RELAXED) until the server is back under: one job at a time has not helped and is not kept
# for good
GATE_ENTER_N = 2
GATE_LEAVE_FRAC = 0.97
GATE_RELAX_S = TOO_LOW_S


class _Gate:
    """budget.OVER_LIMIT's hysteresis. step(limit, total, eff, now) -> (on, relaxed)."""

    def __init__(self):
        self.on, self.n, self.since = False, 0, None

    def step(self, limit, total, eff, now):
        if not limit:
            self.on, self.n, self.since = False, 0, None
            return False, False
        self.n = self.n + 1 if total >= eff else 0
        if not self.on and self.n >= GATE_ENTER_N:
            self.on, self.since = True, now
        elif self.on and total < GATE_LEAVE_FRAC * eff:
            self.on, self.since = False, None
        return self.on, bool(self.on and now - self.since >= GATE_RELAX_S)

_lock = threading.Lock()
_pools = []                 # callables -> [RespawningPool]: the pools the watchdog may rotate
_state = {"limit": 0.0, "setting": 0.0, "startSetting": 0.0, "total": None, "eff": 0.0, "sheds": 0, "rotations": 0,
          "processes": 0, "peak": 0.0, "avail": None, "action": "ok", "tooLow": False}
_thread = None


def _respawning(p):
    """The RespawningPools behind p (a wrapper's local pool, an ElasticPool's base and running extras)."""
    if p is None:
        return []
    p = getattr(p, "local", p)
    if hasattr(p, "base"):
        ex = getattr(p, "extra", None)
        return [p.base] + ([ex] if ex is not None else [])
    return [p] if hasattr(p, "rotate") else []


def _draining(burst):
    """How many processes of an ElasticPool's stopped bursts are still alive, those stopped pools.DRAIN_BLOCK_S ago or
    more left out (pools.ElasticPool.draining: a hung one holds the replacements back that long at most)."""
    try:
        return int(burst.draining())
    except Exception:
        return 0


def register(*pools):
    """The server's pools (any of RespawningPool / ElasticPool; None skipped), once each."""
    with _lock:
        for p in pools:
            if p is not None and all(p is not q for q in _pools):
                _pools.append(p)


def process_mb(pid):
    """A process's memory as the watchdog counts it (MB): Linux PSS and its SwapPss at the RAM it holds
    (budget.swap_weight: a zram page as what it compresses to), Windows private bytes; None."""
    import perfstats
    if sys.platform == "win32":
        try:
            r = perfstats._win_proc(pid)
        except Exception:
            r = None
        return r[1] if r else None
    got = perfstats._pss_parts(pid)
    if got is None:
        return None
    return budget.counted_mb(got[0], got[1])


def measure():
    """({pid: MB} of the server's main process and every live worker, total MB)."""
    pids = [os.getpid()]
    try:
        pids += [p.pid for p in multiprocessing.active_children() if p.pid]
    except Exception:
        pass
    mbs = {}
    for pid in pids:
        mb = process_mb(pid)
        if mb is not None:
            mbs[pid] = mb
    return mbs, sum(mbs.values())


def _sample(p):
    """(cell, pids): a pool's executor in use and its processes' ids, read together (pools.RespawningPool.sample: its
    rotation is then asked for on that executor, refused once another is in use); (None, pids) for another pool."""
    try:
        if hasattr(type(p), "sample"):
            return p.sample()
        return None, list((getattr(p._pool, "_processes", None) or {}).keys())
    except Exception:
        return None, []


def _births(cell, pids):
    """[(pid, birth)] of a sampled executor's processes pids (tq448: its replacement asks them to drop their caches).
    sample() gives bare pids, and _L is released before a birth is read: a sampled process could end, be reaped and
    its pid be taken by another (a new executor's) in between, its birth then read against the old executor (Codex
    rv2 P2). So each pid's process object is looked up in that executor (under pools._L, as sample() reads it), its
    birth read, and kept only when that object has still not ended after the read (its sentinel not ready: a process
    not ended is not reaped, its pid still its own through the read). Windows: the birth read through the object's
    own handle, which keeps its pid from being reused. Not found, ended or not checkable: left out (never asked)."""
    if cell is None or not hasattr(cell, "running"):
        return []
    import pools
    from multiprocessing import connection
    try:
        with pools._L:
            procs = {q.pid: q for q in cell.running()}
    except Exception:
        return []
    out = []
    for pid in pids:
        q = procs.get(pid)
        try:
            h = q.sentinel                  # (ValueError once the process object is closed)
            b = budget.proc_birth(pid, handle=h) if sys.platform == "win32" else budget.proc_birth(pid)
            if b is not None and not connection.wait([h], 0):
                out.append((pid, b))
        except Exception:
            continue
    return out


class _Published:
    """pools._L held while the budget values a pool's decision reads are set (pools.py rule 1: ElasticPool.submit reads
    budget.OVER / OVER_LIMIT / ROOM_MB / POOL_MB with its decision under it); computed before, outside it."""

    def __enter__(self):
        import pools
        self._l = pools._L
        self._l.acquire()
        return self

    def __exit__(self, *_exc):
        self._l.release()


def by_pool(mbs, pools, bursts=()):
    """Where the server's memory is (the log's summary and shed lines): "main 3700, block 2 x 1500 = 3000, ..." (MB;
    biggest first): the main process, each pool's processes (pools: [RespawningPool]), a stopped burst's processes
    still finishing their jobs (bursts: the ElasticPools; "far tile (stopping)"), and the rest ("other": replaced
    processes finishing their jobs, pools not registered)."""
    seen, rows = set(), []
    me = os.getpid()
    if me in mbs:
        rows.append(("main", [mbs[me]]))
        seen.add(me)
    named = {}
    for p in pools:
        pids = _sample(p)[1]
        got = [mbs[pid] for pid in pids if pid in mbs and pid not in seen]
        seen.update(pids)
        if got:
            named.setdefault(str(getattr(p, "name", "pool")), []).extend(got)
    for b in bursts:
        try:
            pids = list(b.draining_pids())
        except Exception:
            pids = []
        got = [mbs[pid] for pid in pids if pid in mbs and pid not in seen]
        seen.update(pids)
        if got:
            named.setdefault(f"{getattr(b, 'name', 'pool')} (stopping)", []).extend(got)
    rows += sorted(named.items())
    rest = [mb for pid, mb in mbs.items() if pid not in seen]
    if rest:
        rows.append(("other", rest))
    rows.sort(key=lambda r: -sum(r[1]))
    return ", ".join(f"{n} {v[0]:.0f}" if len(v) == 1 else f"{n} {len(v)} x {max(v):.0f} max = {sum(v):.0f}"
                     for n, v in rows)


def _avail_mb():
    gb = budget.free_gb()
    return gb * 1e9 / 2 ** 20 if gb is not None else -1.0


def start(limit_mb=None):
    """The watchdog's thread (the server's main process, after its pools exist). False when off or without a limit."""
    global _thread
    limit_mb = budget.LIMIT_MB if limit_mb is None else limit_mb
    with _lock:
        _state["limit"] = float(limit_mb or 0.0)
        _state["setting"] = _state["startSetting"] = budget.setting_gb()
        _state["tier"] = budget.TIER
    if not ON or not limit_mb or _thread is not None:
        return False
    fast.require(MEMWATCH_KERNEL, "the memory watchdog (ram_counted_mb, ram_burst_room_mb)")
    _thread = threading.Thread(target=_loop, daemon=True, name="memwatch")
    _thread.start()
    log.info("memory: the server's limit %.1f GB (%s; settings page: Max RAM for BeamNG.Earth), tier %s",
             limit_mb / 1024, f"{_state['setting']:g} GB set" if _state["setting"] else "Auto", budget.TIER)
    if limit_mb < FLOOR_MB:
        log.warning("memory: %.1f GB is less than the %.1f GB the server needs at the least: held to %.1f GB (the "
                    "world loads more slowly on a low limit)", limit_mb / 1024, FLOOR_MB / 1024, FLOOR_MB / 1024)
    return True


def floored(limit_mb):
    """The limit the watchdog holds the server to (MB): limit_mb, at least FLOOR_MB; 0 without a limit."""
    return max(float(limit_mb), FLOOR_MB) if limit_mb else 0.0


def _note(set_gb, limit, eff, avail):
    """What the player is told while the server stays over its limit (too_low, the log), by what would help: set_gb the
    setting (0 Auto), limit / eff / avail in MB (the limit, the one in force, what the system has available)."""
    which = f"Max RAM ({set_gb:g} GB)" if set_gb else "Max RAM (Auto)"
    if limit and eff and eff < limit - 1.0:
        # (the PC itself short of free memory: ram_effective_mb held the server under its setting, so raising Max RAM
        # changes nothing; players at Auto and 32 GB were told to raise it, 2026-11-27)
        return (f"memory: this PC is low on free memory, so the server is held to {eff / 1024:.1f} GB of its "
                f"{which} and the world loads slowly (close other programs, or lower the game's graphics settings)")
    if avail is not None and 0.0 <= avail < budget.LOW_FREE_GB * 1e9 / 2 ** 20:
        # (short too, the server further over its limit than what is missing: a higher limit is lowered to under what the
        # server holds as well (ram_effective_mb, down to 40 % of it), and more for the server leaves the game less)
        return ("memory: this PC is low on free memory and the world loads slowly (close other programs, or lower the "
                "game's graphics settings)")
    if set_gb and limit >= floored(budget.limit_mb(setting=MAX_SETTING_GB)) - 1.0:
        return (f"memory: the server needs more memory here than {which} gives it ({limit / 1024:.1f} GB, already the "
                "highest limit for this PC) and the world loads slowly")
    return f"memory: {which} is too low for this place, the world loads slowly (raise it in the settings)"


def too_low():
    """The status line's note while the server has stayed over its limit for TOO_LOW_S (_Watch), else ""."""
    with _lock:
        if not _state.get("tooLow"):
            return ""
        set_gb, avail = _state["setting"], _state.get("avail")
        limit, eff = floored(_state["limit"]), float(_state.get("eff") or 0.0)
    return _note(set_gb, limit, eff, avail)


def set_setting(gb):
    """The settings page's Max RAM changed while the server runs (gb: GB, 0 Auto): the watchdog's limit now (the
    processes and caches follow it from the next start). Returns the new limit in MB."""
    try:
        gb = float(gb or 0.0)
    except (TypeError, ValueError):
        gb = 0.0
    gb = gb if 0 < gb < 1e6 else 0.0
    mb = budget.limit_mb(setting=gb)
    with _lock:
        if (_state["setting"], _state["limit"]) != (gb, mb):
            # (the last check's note and limit in force were the old limit's: a server at its 24 GB, just set to 48, was
            # said to be "held to 24.0 GB of its Max RAM (48 GB)" by a PC low on memory until the next check)
            _state["tooLow"], _state["eff"] = False, 0.0
        _state["setting"], _state["limit"] = gb, mb
    os.environ[budget.SETTING_ENV] = str(gb) if gb else "auto"     # (a pool's new processes size their caches by it)
    budget.LIMIT_MB = mb
    log.info("memory: the server's limit now %.1f GB (%s)", mb / 1024, f"{gb:g} GB set" if gb else "Auto")
    if _thread is None and ON and mb:
        start(mb)
    return mb


def status():
    """The settings page's line: {usedMB, limitMB, effMB, autoMB, setting, tier, processes, sheds, rotations, peakMB,
    availMB, restart} (restart: the setting differs from the one the server started with)."""
    with _lock:
        s = dict(_state)
    if s["total"] is None:          # (not measured yet, or the watchdog off: measure now)
        try:
            mbs, s["total"] = measure()
            s["processes"] = len(mbs)
        except Exception:
            s["total"] = 0.0
    auto = budget.limit_mb(setting=0.0)
    lim = floored(s["limit"])
    out = {"usedMB": round(s["total"] or 0.0), "limitMB": round(lim), "effMB": round(s["eff"] or lim),
           "autoMB": round(auto), "setting": s["setting"], "tier": s.get("tier") or budget.TIER,
           "processes": s["processes"], "sheds": s["sheds"], "rotations": s["rotations"], "peakMB": round(s["peak"]),
           "restart": bool(s["setting"] != s["startSetting"]), "tooLow": bool(s.get("tooLow"))}
    if s["avail"] is not None and s["avail"] >= 0:
        out["availMB"] = round(s["avail"])
    return out


class _Watch:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.over_since = None
        self.last_shed = self.last_rotate = -1e9
        self.last_log = clock()
        self.too_low_said = False
        self.low_since = self.low_for = None    # (over the limit since, TOO_LOW_S; the (limit, setting) it is for)
        self.gate = _Gate()
        self.execs = {}             # id(pool) -> (the pool, its executor at the last sample, [(pid, birth)] of it)

    def step(self, mbs, total, avail, pools, bursts=()):
        """One check: the native step's action carried out. pools: [RespawningPool]; bursts: the ElasticPools (their
        burst stopped first, HARD_HOLD_S; no replacement while a stopped one's processes are alive). Returns the
        action ("burst": a burst stopped)."""
        now = self.clock()
        with _lock:                 # (the limit and the setting it was made from: one read, set_setting changes both)
            held = (_state["limit"], _state["setting"])
        limit, auto = floored(held[0]), not held[1]
        reserve = budget.LOW_FREE_GB * 1e9 / 2 ** 20
        cands, cells, sizes = [], [], {}
        track, execs = budget.shed_on(), {}
        for p in pools:             # (one sample a pool: its rotation asked for on the executor sampled, rotate(cell=))
            cell, pids = _sample(p)
            if track:
                # (an executor replaced since the last sample, by a rotation here or the pool's own memory watch: its
                # processes still run their queued jobs beside the new ones; they drop their caches between jobs,
                # tq448. Each process named by its pid and its birth read now: one that took the pid since is not
                # asked. Only the pools sampled now are kept: a stopped burst's executor is let go)
                prev = self.execs.get(id(p))
                if prev is not None and prev[0] is p and prev[1] is not None and cell is not None \
                        and prev[1] is not cell and prev[2]:
                    budget.shed_retired(prev[2])
                execs[id(p)] = (p, cell, _births(cell, pids))
            big = max([mbs.get(pid, 0.0) for pid in pids] or [0.0])
            cands.append((big, p.inflight > p.workers))     # (advisory: re-read under pools._L, rotate(no_backlog=))
            cells.append(cell)
            name = str(getattr(p, "name", ""))
            if big > 0 and name:
                sizes[name] = max(sizes.get(name, 0.0), big)
        self.execs = execs
        eff = fast.ram_effective_mb(limit, total, avail, reserve) if limit else 0.0
        w_limit, w_avail = limit, avail
        if limit and eff < FLOOR_MB:        # (the system short of memory: lowered at most to FLOOR_MB)
            w_limit, w_avail, eff = FLOOR_MB, -1.0, FLOOR_MB
        if limit and total >= eff:
            if self.over_since is None:
                self.over_since = now
        elif not limit or total < 0.9 * eff:
            self.over_since = None
        over_s = now - self.over_since if self.over_since is not None else 0.0
        # (the background pools: one job at a time each meanwhile, pools.RespawningPool over_limit_gate)
        gate = self.gate.step(limit, total, eff, now)
        # (how long the player's note counts it over: the gate's time, not over_s, which runs on down to 90 % of the
        # limit, where the caches fill it to: one check over it and three minutes at 92 % said "too low")
        if not gate[0]:
            self.low_since = None
        elif self.low_since is None or self.low_for != held:
            self.low_since = now
        if self.low_for != held:
            self.low_for, self.too_low_said = held, False
        low_s = now - self.low_since if self.low_since is not None else 0.0
        # Every decision of this sample made first, then its budget values published in ONE step (a burst's commit
        # reads them under pools._L: never the gate of this sample with the room of the last, Codex r259-ram P2 6),
        # then the actions carried out, each on what was sampled (the burst, the executor), never on what is there now
        # (each burst read ONCE: a second read could see it detached, (b, None), and stop_burst(burst=None) would stop
        # whichever burst runs by then, Codex r259b-ram P2)
        running = [(b, x) for b, x in ((b, getattr(b, "extra", None)) for b in bursts) if x is not None]
        if limit and total >= eff and over_s >= HARD_HOLD_S and running:
            # (the burst's processes before any replacement: a replacement keeps the old processes beside the new ones
            # until their jobs are done, the burst's stop gives its memory back after them)
            action, idx = "burst", -1
        else:
            action, idx, eff = fast.ram_watch(w_limit, total, w_avail, reserve, over_s, now - self.last_shed,
                                              now - self.last_rotate, cands)
            share = shed_from(mbs, total, eff) if action == "shed" else None
            if action == "shed" and share is None:
                action = "wait"         # (no gap started: asked at the next check that finds one)
            if action == "rotate" and any(_draining(b) for b in bursts):
                # (a stopped burst's processes still finish their jobs: new processes beside them would add to the
                # memory they are about to give back. Not counted as a replacement: asked again at the next check)
                action, idx = "wait", -1
        if low_s >= TOO_LOW_S and not self.too_low_said:
            self.too_low_said = True
            log.warning("memory: the server over its limit of %.0f MB for %.0f s in spite of its sheds and "
                        "replacements (%.0f MB in %d processes, %s available). The player's note: %s", eff, low_s,
                        total, len(mbs), f"{avail:.0f} MB" if avail is not None and avail >= 0 else "unknown",
                        _note(held[1], limit, eff, avail))
        elif self.low_since is None and self.too_low_said:
            self.too_low_said = False
            log.info("memory: the server back under its limit (%.0f MB of %.0f)", total, eff)
        # The room a far-tile burst may take (pools.ElasticPool; native ram_burst_room_mb): under the player's own Max
        # RAM what is left under it (7 far-tile processes of ~0.7 GB each started at 21-22 GB of a 24 GB limit took the
        # server to 27.3 GB, sheds and replacements after it; Daytona session 2026-11-19); under Auto at least what the
        # system has free past the reserve and the game's share (Auto's 24 GB cap kept a 64 GB PC with 16-26 GB
        # available on 3 far-tile processes through two teleports, Baltimore 2026-11-26). None room: none
        room = (float(fast._ef.ram_burst_room_mb(eff, total, avail if avail is not None else -1.0, reserve,
                                                 auto)) if limit else None)
        with _Published():
            budget.OVER_LIMIT, budget.GATE_RELAXED = gate
            budget.ROOM_MB = room
            budget.OVER = room is not None and room <= 0.0     # (no far-tile burst processes at all)
            budget.POOL_MB = sizes
        if action == "burst":
            for b, burst in running:    # (refused when that burst is no longer the one running: stop_burst(burst=))
                b.stop_burst(f"the server at {total:.0f} MB of its {eff:.0f} MB limit for {over_s:.0f} s", burst=burst)
        elif action == "shed":
            self.last_shed = now
            budget.shed_ask(share)
            log.info("memory: the server at %.0f MB of %.0f (%d processes): caches dropped where over %.0f MB (%s)",
                     total, eff, len(mbs), share, by_pool(mbs, pools, bursts))
        elif action == "rotate":
            p = pools[idx]
            if p.rotate(f"the server at {total:.0f} MB of its {eff:.0f} MB limit for {over_s:.0f} s, a process at "
                        f"{cands[idx][0]:.0f} MB", now, cell=cells[idx], no_backlog=not cands[idx][1]) is False:
                action = "wait"         # (refused: a broken pool, a stopped burst still alive; asked again)
            else:
                self.last_rotate = now
                if id(p) in self.execs:     # (now, not at the next sample: asked once)
                    budget.shed_retired(self.execs[id(p)][2])
                    self.execs[id(p)] = (p, None, [])
        with _lock:
            _state.update(total=total, processes=len(mbs), avail=avail, action=action, peak=max(_state["peak"], total))
            if held == (_state["limit"], _state["setting"]):    # (changed during this check: the next one says)
                _state.update(eff=eff, tooLow=self.too_low_said)
            if action == "shed":
                _state["sheds"] += 1
            elif action == "rotate":
                _state["rotations"] += 1
        if now - self.last_log >= LOG_EVERY_S:
            self.last_log = now
            log.info("memory: the server at %.0f MB of %.0f (%d processes, peak %.0f, %s available; %d sheds, %d "
                     "replacements so far): %s", total, eff, len(mbs), _state["peak"],
                     f"{avail:.0f} MB" if avail >= 0 else "unknown", _state["sheds"], _state["rotations"],
                     by_pool(mbs, pools, bursts))
        return action


def _loop():
    w = _Watch()
    while True:
        time.sleep(CHECK_S)
        try:
            with _lock:
                pools = [rp for p in _pools for rp in _respawning(p)]
                bursts = [q for q in (getattr(p, "local", p) for p in _pools) if hasattr(q, "stop_burst")]
            mbs, total = measure()
            w.step(mbs, total, _avail_mb(), pools, bursts)
        except Exception as e:      # (never let the watchdog die)
            log.debug("memwatch: %s: %s", type(e).__name__, e)
