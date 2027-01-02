"""Every order of the steps of a photo refresh (Connection.base_refresh) and a version swap (Connection.stale_swap) of one
block, with one more event anywhere between them (tq 728): what the mod shows afterwards, what the block's entry names and
whether the block is listed for another photo. The block is shown with a photo, or without one, its stand-in to come
("bare"). The faults dev had before the photo record (Server.photo_shown) are pinned (DEV_FAULTS; tq 886 is to end them): no
order may have another one, and none may lose the snow.

Both coroutines are the server's, and so are the publication (_hm_done), the late photo and the stand-in's way to the mod; the
steps are let go one by one on one event loop, no thread and no clock. The model of the mod is core.lua's: a staged block's
photo is shown at the mod's own commit, which the server hears of later; block_base's is shown at once; of a message with the
.ter in use only the rock is taken (_banksLate).

Not walked: a stand-in made only after the snow changed, from far textures that still have the old snow. It counts as drawn
with the new one and the block is not listed: as on dev."""
import asyncio
import collections
import contextlib
import functools
import itertools
import sys
import unittest
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import cliffsettings  # noqa: E402
import cutbanks  # noqa: E402
import earthd  # noqa: E402

S, C = earthd.Server, earthd.Connection
KEY = (1, 0.0, 0.0)
RECORD = hasattr(S, "_base_rec")        # (dev had no record of the shown photo: the walk runs against it too)
SNOW = SimpleNamespace(lakes=(0, 0), short=False)       # (what a full photo is drawn from is known, a stand-in's is not)

# The refresh: asked for; its photo rendered (a thread: the marks); that taken by the loop onto the entry; kept in the
# revisit cache, then sent.
REFRESH = ("ask", "render", "assign", "send")
# The swap, by how it ends: begun; the new block's photo rendered; its entry in hm; built, the old entry back, staged; the
# mod's commit; the server hears of it.
SWAP = {"committed": ("begin", "photo", "in hm", "built", "commit", "heard"),
        "same": ("begin", "photo", "in hm", "built", "heard"),
        "refused": ("begin", "photo", "in hm", "built", "heard"),
        "failed": ("begin", "photo", "in hm"),
        "late": ("begin", "timeout", "photo", "in hm", "built"),
        "late failed": ("begin", "timeout", "photo", "in hm")}
# The one more event. The first three have no place of their own: nothing, or the refresh raises (nothing rendered, or
# rendered and on the entry but not sent).
PLACELESS = ("", "render raises", "send raises")
ANYWHERE = ("late photo", "late whole photo", "snow", "evicted", "again", "again raises", "banks")
# A block shown without a photo (its own skipped), its stand-in anywhere; the refresh, if any, all at once ("again") anywhere;
# with every event but "" and "snow" a change of the snow anywhere too.
BARE = {"": (), "snow": (), **dict.fromkeys(("render raises", "send raises"), ("again",)),
        **{e: (e,) for e in ANYWHERE if e not in ("snow", "again raises")}}


class Walk:
    """One schedule. Photos: P shown at the start, without all its imagery, listed; N the new block's; L the same, come
    late; R, R2 the refreshes'; Q the stand-in, of a block shown without a photo at the start ("bare")."""

    def __init__(self, loop, how, event, lacks):
        self.bare, how = how.startswith("bare "), how.removeprefix("bare ")
        self.real, self.how, self.event, self.lacks = loop, how, event, lacks
        self.gates, self.tries, self.wrong = {}, [], []
        self.made = {}                          # (photo -> the snow generation it was drawn at, does it lack imagery)
        self.held, self.ter, self.gone, self.committing, self.ends = None, "old", False, False, False
        srv = self.srv = SimpleNamespace(
            tiles={}, hm={}, anchors={1: SimpleNamespace(id=1, stale=({"id": "old"},), stale_fresh=set(), swap_gate=None)},
            base_stale=earthd.BaseStale(), base_pending={}, near_visual="detail", snow_gen=0, base_snow_gens={},
            base_shown=collections.OrderedDict(), layout=SimpleNamespace(block=1024), vfs_dir="v", out_dir="/nowhere",
            hm_committed=[KEY], hm_sent=[KEY], base_rev=itertools.count(1), base_skipped=set(), base_backoff={},
            imagery=object(), photo_pool=object(), block_pools=None, hm_pool=None, ui_pool=None, terrain=self.terrain,
            retire_terrain=list, remove_off_loop=list, is_abandoned=lambda aid: False, base_name=lambda key: "base",
            quick_base_name=lambda key: "Q", _base_from_revisit=lambda *a, **k: (None, None),
            base_revisit_key=lambda *a, **k: "bk", _base_elsewhere=self.elsewhere, _base_keep=self.keep,
            hm_inflight={}, seat_tries={}, roads_rebuild=set(), roads_need={}, evict_heightmaps=lambda fresh: None,
            quick_lock=contextlib.nullcontext(), quick_running={}, quick_made={}, _far_quick=self.stand_in)
        srv._quick_once = functools.partial(S._quick_once, srv)
        srv.note_base = lambda key, name: S.note_base(srv, key, name)
        srv.connections = [SimpleNamespace(send=self.send, loop=SimpleNamespace(
            call_soon_threadsafe=lambda fn: self.soon(fn), call_later=lambda _s, fn, *a: self.tries.append((fn, a))))]
        self.conn = SimpleNamespace(
            s=srv, base_busy=False, send=self.send, spawn=loop.create_task, loop=self, roads=SimpleNamespace(), active=1,
            closing=False, veg=None, signs=SimpleNamespace(refresh=lambda: None), terrain_msg=self.terrain_msg,
            rim_skirt=False, SWAP_BUILD_S=5.0, SWAP_COMMIT_S=5.0,
            _block_digest=lambda info: how == "same" or info["ter"])
        self.mod = None if self.bare else self.paint("P", True)
        srv.hm[KEY] = {"base": self.mod, "ter": "old", "heightmap": "old.png", "stale": "old"}
        srv.note_base(KEY, self.mod)
        if self.bare:                           # (its photo skipped; the stand-in made, not on the loop yet)
            srv.base_stale.add(KEY)
            srv.base_skipped.add(KEY)
            self.soon = lambda fn: setattr(self, "quick", fn)
            S._quick_later(srv, srv.anchors[1], *KEY[1:])
        self.soon = lambda fn: fn()

    # -- the threads
    def paint(self, name, lacks):
        """A photo rendered: its file, the block's marks (_base_kept), its facts."""
        srv = self.srv
        self.made[name] = (srv.snow_gen, lacks)
        srv.base_pending[KEY] = frozenset(("naip",) if lacks else ())
        (srv.base_stale.add if lacks else srv.base_stale.discard)(KEY)
        S._base_snow_note(srv, name, srv.snow_gen, *((earthd.snowcovermod.drawn(SNOW),) if RECORD else ()))
        return name

    def stand_in(self, *_a, **_k):
        """A stand-in drawn from what the far field shows: the snow of the start, never all of the imagery."""
        self.made["Q"] = (0, True)
        return "Q"

    def elsewhere(self, *_a, **_k):
        if self.event == "render raises" or self.event == "again raises" and "R" in self.made:
            raise RuntimeError("no render")
        return self.paint("R2" if "R" in self.made else "R", False)

    def keep(self, *_a, **_k):
        if self.event == "send raises":
            raise RuntimeError("not kept")

    async def gate(self, name):
        self.gates[name] = f = self.real.create_future()
        await f

    async def run_in_executor(self, _pool, fn, *a):
        if getattr(fn, "func", fn) == self.keep:
            await self.gate("send")
        elif isinstance(fn, functools.partial) and self.elsewhere in fn.args:
            await self.gate("render")
            try:
                return fn(*a)
            finally:
                await self.gate("assign")
        return fn(*a)

    async def terrain(self, *_a, **_k):
        await self.gate("photo")
        late = self.event.startswith("late")
        name = None if late else self.paint("N", self.lacks)
        await self.gate("in hm")
        if self.how.endswith("failed"):
            raise RuntimeError("no block")
        info = {"base": name, "ter": "new", "heightmap": "new.png", "zoom": 0, "seconds": 0.0, "zBase": 0.0,
                "maxHeight": 1.0, "q": 1.0}
        built = Future()
        built.set_result(info)
        S._hm_done(self.srv, KEY, built)        # (the real publication)
        await self.gate("built")
        return info

    async def wait_for(self, aw, _timeout):
        if self.how.startswith("late") and aw is not getattr(self.conn, "swap_done", None):
            await self.gate("timeout")
            raise asyncio.TimeoutError
        return await aw

    # -- the mod
    def terrain_msg(self, key, info):
        if info["base"]:
            self.srv.note_base(key, info["base"])
        return {"cx": key[1], "cy": key[2], "base": info["base"], "ter": info["ter"]}

    def show(self, name):
        if name in self.made and not self.gone:
            self.mod = name

    def send(self, m):
        if m["type"] == "terrain_refresh":
            if "swap" in m:
                self.held = m
            elif m["ter"] != self.ter:
                self.show(m["base"])
        elif m["type"] == "block_base":
            self.show(m["base"].split("/")[-1])
        elif m["type"] == "swap_abort":
            self.held = None
        elif m["type"] == "swap_end":
            self.ends = True

    def commit(self):
        if self.ends and self.held:
            self.ter, self.committing = self.held["ter"], True
            self.show(self.held["base"])

    # -- the steps
    async def settle(self):
        while self.real._ready:
            await asyncio.sleep(0)

    async def step(self, name):
        srv, conn = self.srv, self.conn
        tries, self.tries = self.tries, []
        if name in ("ask", "again", "again raises"):
            C.base_refresh(conn, 1)
        elif name == "begin":
            self.swap = self.real.create_task(C.stale_swap(conn, srv.anchors[1], {"id": "old"}, 0.0))
        elif name == "commit":
            self.commit()
        elif name == "heard":
            self.committing = False
            if self.ends:
                conn.swap_done.set_result(self.how != "refused")
        elif name.startswith("late "):
            f = Future()
            f.set_result((self.paint("L", name == "late photo"), [], 0.0))
            S._base_later(srv, KEY, f)
        elif name == "stand-in":
            self.quick()
        elif name == "snow":
            S.snow_changed(srv)
        elif name == "evicted":         # (what evict_heightmaps takes; the car is elsewhere, the mod shows it no more)
            info = srv.hm.pop(KEY, None)
            if info is not None:
                srv.base_stale.discard(KEY)
                srv.base_pending.pop(KEY, None)
                getattr(srv, "photo_shown", {}).pop(KEY, None)
                for photo in (info["base"], *info.get("old_bases", ())):
                    srv.base_snow_gens.pop(photo, None)
                    self.made.pop(photo, None)
                self.gone, self.mod = True, None
        elif name == "banks":
            if srv.hm.get(KEY) is not None:
                conn.rim_skirt = True
                C.banks_later(conn, KEY, srv.hm[KEY])
                await self.settle()
                conn.rim_skirt = False
        elif name in self.gates:
            self.gates.pop(name).set_result(None)
        await self.settle()
        if name.startswith("again"):    # (at once, to its end)
            for gate in REFRESH[1:]:
                if gate in self.gates:
                    self.gates.pop(gate).set_result(None)
                    await self.settle()
        for fn, a in tries:             # (a late photo that found no entry: again 0.25 s later)
            fn(*a)
        if RECORD and self.mod and not self.committing:
            rec = srv.photo_shown.get(KEY)
            known = rec is not None and rec.name == self.mod and (rec.facts or (None,))[0] == self.made[self.mod][0]
            if not known and not (rec and rec.owed):
                self.wrong.append(f"the record is not of the photo shown, after {name!r}")

    def listed(self):
        """Would base_refresh take the block (now, or its wait over)?"""
        self.asked = False
        C.base_refresh(self.conn, 0)
        return self.asked

    def pick(self, _conn, aid, *_a):
        listed = KEY in self.srv.base_stale and KEY in self.srv.hm
        if aid == 0:
            self.asked = listed
        return KEY if aid and listed else None

    async def end(self):
        """What the steps left: a swap without a block (it had gone) hears its answer."""
        if not self.swap.done():
            self.conn.swap_done.set_result(True)
            await self.settle()

    def faults(self):
        """What is broken for good at the end, the block being on no list: (what, the photo with the fault, the photo shown)
        with what: "shown", the photo shown lacks imagery; "entry", the one the entry names does, which the block's next
        message puts in its place; "snow", either was drawn before the snow changed; "-" for a photo: none. (The entry
        naming another photo that lacks nothing is no fault to see.)"""
        srv, out = self.srv, [(w, "", "") for w in self.wrong]
        assert not self.conn.base_busy and self.swap.done(), "a step is missing"
        info = srv.hm.get(KEY)
        if info is None or self.listed():
            return out
        shown, entry = self.mod, info["base"]
        broken = lambda name, what: [what] * self.made[name][1] + ["snow"] * (self.made[name][0] < srv.snow_gen)
        if shown:
            out += [(what, shown[0], shown[0]) for what in broken(shown, "shown")]
        elif not self.gone:             # (the level's flat ground)
            out.append(("shown", "-", "-"))
        if entry in self.made and entry != shown:
            self.terrain_msg(KEY, info)
            if not self.listed():
                out += [(what, entry[0], (shown or "-")[0]) for what in broken(entry, "entry")]
        return out


def anywhere(steps, more):
    """steps with each of more put anywhere between them, in every order."""
    if not more:
        yield steps
        return
    for i in range(len(steps) + 1):
        yield from anywhere(steps[:i] + more[:1] + steps[i:], more[1:])


def schedules():
    """(how, event, does N lack imagery, the steps)"""
    for how, swap in SWAP.items():
        n = len(swap) + len(REFRESH)
        for at in itertools.combinations(range(n), len(REFRESH)):
            a, b = iter(REFRESH), iter(swap)
            steps = tuple(next(a if i in at else b) for i in range(n))
            for event in PLACELESS:
                for lacks in (False, True):
                    yield how, event, lacks, steps
            for event in ANYWHERE:
                # (another refresh only after this one: one at a time, base_busy; the rock only after the swap: swap_gate)
                first = at[-1] + 1 if event.startswith("again") else steps.index(swap[-1]) + 1 if event == "banks" else 0
                for i in range(first, n + 1):
                    for lacks in (True,) if event.startswith("late") else (False, True):
                        yield how, event, lacks, steps[:i] + (event,) + steps[i:]
    for how, swap in SWAP.items():
        for event, more in BARE.items():
            for steps in anywhere(swap, ("stand-in", *("snow",) * bool(event), *more)):
                if event != "banks" or steps.index("banks") > steps.index(swap[-1]):
                    for lacks in (True,) if event.startswith("late") else (False, True):
                        yield "bare " + how, event, lacks, steps


def walk():
    """{schedule: its faults} of the schedules with any; and how many there were."""
    now, found, n = [], {}, 0

    async def run():
        nonlocal n
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda *_a: None)
        for how, event, lacks, steps in schedules():
            n += 1
            now[:] = [w := Walk(loop, how, event, lacks)]
            for name in steps:
                await w.step(name)
            await w.end()
            faults = w.faults()
            if faults:
                found[how, event, lacks, steps] = faults
    log = earthd.log
    with contextlib.ExitStack() as cm:
        for obj, name, fn in (
                (earthd.fast._ef, "photo_refresh_key", lambda *a: now[0].pick(*a)), (earthd.fast, "require", lambda *a: None),
                (asyncio, "wait_for", lambda *a: now[0].wait_for(*a)), (S, "base_snow", lambda *a, **k: SNOW),
                (C, "_base_backoff_probe", lambda *a: None), (log, "disabled", True),
                (cutbanks, "add", lambda info, _dir: info.update(cutBanks="banks")),
                (cliffsettings, "SETTINGS", SimpleNamespace(projected=True))):
            cm.enter_context(mock.patch.object(obj, name, fn, create=True))
        asyncio.run(run())
    return found, n


def by_class(found):
    """{(how, *fault): {event: the number of schedules}}"""
    out = {}
    for (how, event, _lacks, _steps), faults in found.items():
        for fault in faults:
            out.setdefault((how, *fault), collections.Counter())[event] += 1
    return out


SCHEDULES = 73646
# The faults of dev 4532e3977, by this walk run against its earthd.py: how the swap ends, what is broken (Walk.faults), the
# photo with the fault, the one shown: in how many orders, by the event (PLACELESS, ANYWHERE). Never more; dev's lost snow
# (5383 faults in 5297 orders) is not here. Of the 17296 orders with a fault of these 5100 have none now: most of a block
# shown without a photo, the others after a commit or with "snow".
DEV_FAULTS = """
bare committed   entry N -:    0    0    0    0    0    0  126    0    0    0
bare committed   entry N Q:    0   30    7    0    0    0    0    0    0    0
bare committed   entry N R:    0    0    0    0    0    0    0   54    0    0
bare committed   entry Q L:    0    0    0    0   21    0    0    0    0    0
bare committed   shown N N:    0  168  147    0    0    0    0   45    0    0
bare committed   shown Q Q:    1   68   47    0   52    2    5   21    0    2
bare failed      shown - -:    0    0   24    0    0    0    0    0    0    0
bare failed      shown Q Q:    4  120   96    0    0   15   48   66    0   18
bare late        entry Q -:    0    0    0    0    0    0   10    0    0    0
bare late        entry Q L:    0    0    0    0   24    0    0    0    0    0
bare late        entry Q R:    0    0    0    0    0    0    0   33    0    0
bare late        shown - -:    1   54  105    0    0    3    4   16    0    3
bare late        shown Q Q:    5  266  215    0   16   18   28   95    0   21
bare late failed shown - -:    0    0   53    0    0    0    0    0    0    0
bare late failed shown Q Q:    5  210  157    0    0   18   28   70    0   21
bare refused     entry Q -:    0    0    0    0    0    0   44    0    0    0
bare refused     entry Q L:    0    0    0    0   12    0    0    0    0    0
bare refused     entry Q R:    0    0    0    0    0    0    0    7    0    0
bare refused     shown - -:    3  149  185    0    0    7   23   46    0    7
bare refused     shown Q Q:    3  155  119    0   29    7   17   54    0    9
bare same        entry Q -:    0    0    0    0    0    0   70    0    0    0
bare same        entry Q L:    0    0    0    0   12    0    0    0    0    0
bare same        entry Q R:    0    0    0    0    0    0    0    7    0    0
bare same        shown - -:    3  149  185    0    0    7   23   46    0    7
bare same        shown Q Q:    3  155  119    0   29    7   17   54    0    9
committed        entry L R:    0    0    0  106    0    0    0    0    0    0
committed        entry N -:    0    0    0    0    0    0  573    0    0    0
committed        entry N R:   32    0    0    0    0   96   68  133  118   48
committed        shown L L:    0    0    0   95    0    0    0    0    0    0
committed        shown N N:   11  100   75    0    0   21   34   84  152   12
failed           entry P L:    0    0    0   33  220    0    0    0    0    0
failed           shown L L:    0    0    0   33    0    0    0    0    0    0
failed           shown P P:   29   46   44    0    0  145  129   45   55   55
late             entry P L:    0    0    0   25  655    0    0    0    0    0
late             entry P R:   30    0    0  104  133   74   32   77   77   45
late             shown L L:    0    0    0   25    0    0    0    0    0    0
late             shown P P:   60  185  200    0    0  291  133  117  141  103
late failed      entry P L:    0    0    0   20  330    0    0    0    0    0
late failed      shown L L:    0    0    0   20    0    0    0    0    0    0
late failed      shown P P:   33   95  105    0    0  177   82   57   71   60
refused          entry P -:    0    0    0    0    0    0  358    0    0    0
refused          entry P L:    0    0    0   61  900    0    0    0    0    0
refused          entry P R:   21    0    0   57   96   36   51   68   68   28
refused          shown L L:    0    0    0   61    0    0    0    0    0    0
refused          shown P P:   96  181  177    0    0  264  355  196  238  158
same             entry P -:    0    0    0    0    0    0  358    0    0    0
same             entry P L:    0    0    0   61  900    0    0    0    0    0
same             entry P R:   21    0    0   57   96   36   51   68   68   28
same             shown L L:    0    0    0   61    0    0    0    0    0    0
same             shown P P:   96  181  177    0    0  264  355  196  238  158
"""


class SwapWalkTest(unittest.TestCase):
    def test_no_order_has_a_fault_dev_has_not(self):
        found, n = walk()
        self.assertEqual(n, SCHEDULES, "the walk changed: DEV_FAULTS is another walk's")
        pinned = {}
        for line in DEV_FAULTS.strip().splitlines():
            row, counts = line.split(":")
            pinned[tuple(row.rsplit(None, 3))] = dict(zip(PLACELESS + ANYWHERE, map(int, counts.split())))
        for row, events in by_class(found).items():
            for event, count in events.items():
                if count > pinned.get(row, {}).get(event, 0):
                    how, fault = row[0], row[1:]
                    one = next(k[2:] for k, v in found.items() if k[:2] == (how, event) and fault in v)
                    self.fail(f"{row}, {event!r}: {count} orders, dev {pinned.get(row, {}).get(event, 0)}; one is {one}")


if __name__ == "__main__":
    unittest.main()
