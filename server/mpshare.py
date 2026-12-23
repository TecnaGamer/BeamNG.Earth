"""BeamMP shared world generation, v2 (.claude/work/mp_share_v2.md; the user, 2026-11-02: "start from scratch", "have the
server recive, store, and send cached, baked world gen data", "let the server itself help generate terrain").

The BeamMP server is its players' cache of world building: the plugin (beammp/Server/BeamNGEarth/main.lua) keeps what
they build of the expensive, anchor-free items (a map cell's road plans: bake packs' items, bakepack.py) and sends
them to whoever asks, from its store or from .bnge packs its host put there; a helper next to it (--share-helper)
plans the cells near the players into the same store. This module is a player's app's side, the Hub in the main
process:

  - hello: the plans' expect (formats, frames, signature, map data versions: PlanCache._bake_expect) and its code
    (plans_code: the expect's with the sharing epoch);
  - upload: every cell's plans the road processes keep (PlanCache.store persist) while sharing is on: they note it
    in their namespace's queue, <cache>/share/out or out-decseen-<epoch> (note_built, out_dir), the hub sends the
    plans to the plugin (target S);
  - prefetch: the cells around and ahead of the player that are not here yet, asked for (want), answered with the
    item or a miss (asked again later: the helper or another player may make it meanwhile);
  - an item that comes in is checked (the key one we asked for, our signature, an npz without pickles, a size cap) and
    kept in the revisit cache under the key the road processes read: they find it as if planned here. They never
    wait for it: a cell needed before it comes is planned here, as alone.

The transport is BeamMP itself: app -> mod -> TriggerServerEvent('bngeShare', "S|<json>") -> the plugin, and back as
"S|<json>"; items as base64 chunks of CHUNK bytes, paced by a token bucket (OUT_BPS).
"""
import base64
import collections  # noqa: F401 - host service used by mpshare.rs
import hashlib
import io  # noqa: F401 - host service used by mpshare.rs
import json
import logging
import math
import dmath
import os
import re
import sys
import threading  # noqa: F401 - host service used by mpshare.rs
import time  # noqa: F401 - host service used by mpshare.rs

log = logging.getLogger("earthd.mpshare")

CHUNK = 24 * 1024               # bytes of an item per message (32 KB as base64; the plugin's SHARE_CHUNK)
OUT_BPS = float(os.environ.get("BNGE_SHARE_BPS", 256 * 1024))     # bytes/s we send at most (the token bucket)
BURST = 4 * CHUNK               # the bucket's depth
ASSEMBLE_S = 60.0               # an item's chunks given up on after this long
ITEM_MAX = 8 << 20              # an item's size at most (the plugin's SHARE_ITEM_MAX)
SUBDIR = "share"                # <cache>/share: active (a session shares), out/ (built items to send)
PREFETCH_M = float(os.environ.get("BNGE_SHARE_PREFETCH_M", 1500.0))   # the cells this near the player are asked for
AHEAD_S = 20.0                  # ... and those this many seconds ahead of it
ASK_AGAIN_S = 20.0              # a missed cell asked for again after this long
WANT_BATCH = 48                 # items per want message (the plugin takes 64)
_KEY = re.compile(r"plans/(w[01]s[01])/(\d{1,2})_(\d{1,7})_(\d{1,7})")


_mp_api = None


def _mp_native():
    global _mp_api
    if _mp_api is None:
        import fast
        fast.require(703, "multiplayer plan sharing")
        if getattr(fast._ef, "MP_SHARE_ABI", None) != 1:
            raise fast.NativeMissing("Rebuild earthfast for multiplayer plan sharing. " + fast.REBUILD)
        _mp_api = fast._ef
    return _mp_api


# BeamMP's launcher (2.8.1, Network/GlobalHandler.cpp ServerSend) aborts on any message from the game over 500 bytes
# with "Zp" in it (found 2026-11-02: the first upload took the launcher down, "Connection Terminated"). Our base64
# has "-" for "Z": never "Zp". The plugin's G.b64 is the same.
def b64e(data):
    return base64.b64encode(data).replace(b"Z", b"-").decode("ascii")


def b64d(text):
    if not isinstance(text, str) or "Z" in text:
        raise ValueError("not our base64")
    return base64.b64decode(text.replace("-", "Z"), validate=True)


def _inflate(data):
    """zlib-inflated data, ITEM_MAX at most (a small item that inflates to gigabytes is refused)."""
    import zlib
    d = zlib.decompressobj()
    out = d.decompress(data, ITEM_MAX + 1)
    if len(out) > ITEM_MAX or d.unconsumed_tail or not d.eof:
        raise ValueError("over the cap or truncated")
    return out


def expect_code(expect):
    """The code of an expect (16 hex): what a pack's meta and the plugin's store are matched by."""
    return hashlib.sha1(json.dumps(expect, sort_keys=True, default=str).encode()).hexdigest()[:16]


def plans_code(expect):
    """The plans' sharing code (16 hex) a hub says in its hello and asks and uploads under, and the helper stores under:
    the expect's and the sharing epoch's (revisit.DEC_EPOCH). tq557 iso-D (Codex r6 P1-1): the plugin keeps uploads
    across sessions and serves an item by the code and key only, so plans a release before the isolation boundary
    uploaded (possibly made from the decision archive's facts, under the bare expect_code: db446ba51, fc0e80793) are
    never asked for nor kept here, and a later epoch leaves this one's behind. The expect itself is unchanged (the
    plugin matches its packs' meta by it): the plugin needs no change. Players of a release before this one have
    another code: their plans and ours are never mixed (as with any expect change)."""
    import revisit
    # (tq557 iso-F: and the salt's: a release before uploaded plans made under the ordinary keys from the archive's
    # answers (v1.11.4-beta on); sharing restarts with this release, a helper of a release before shares with none)
    return hashlib.sha1(json.dumps({"expect": expect, "share_epoch": revisit.DEC_EPOCH, "iso": revisit.ISO_EPOCH},
                                   sort_keys=True, default=str).encode()).hexdigest()[:16]


def out_dir(cache_dir, ns):
    """The upload queue (the road processes' markers, note_built; the hub's upload_built) of a session in revisit
    namespace ns: <cache>/share/out for (); out-decseen-<epoch> for a decseen one (archive off on a cache that had it
    on: its own plans, planned here, shared as a () session's; its own queue, tq557 iso-D, Codex r6 P2-2: a () marker
    names plans a decseen session cannot find, and the () session after it sends them; a decseen marker is consumed
    only by a decseen session of its epoch, against its own plan keys); None for an archive-on session (never sends:
    its plans are made from the archive's facts, tq557 D3 S7)."""
    return _mp_native().mp_out_dir(sys.modules[__name__], cache_dir, ns)


def item_id(code, key):
    """An item's id: its file name in the plugin's store."""
    return hashlib.sha1(f"{code}|{key}".encode()).hexdigest()


def share_weight():
    """This machine's capacity for its group (the plugin's owner choice): its CPU threads, half on the small profile.
    (Moved from compute sharing v1's peerwork.py, 2026-11-16: the same number.)"""
    return _mp_native().mp_weight(sys.modules[__name__])


def share_code(parts):
    """A hash of an app's sharing parts (formats, map data versions, settings): its share code (the log, the relay)."""
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def owner(members, key):
    """The member id (of members [{id, w}]) owning item key: weighted rendezvous hashing (each item's owner stays when
    others join or leave; a member with twice the weight owns about twice the items). None for no members. (Splitting
    the planning ahead among players near each other: step 5 of the plan.)"""
    best, best_s = None, -math.inf
    for m in members or ():
        w = float(m.get("w") or 1.0)
        h = hashlib.sha1(f"{key}|{m['id']}".encode()).digest()
        u = (int.from_bytes(h[:8], "big") + 0.5) / 2.0 ** 64
        s = -w / dmath.log(u)
        if s > best_s or (s == best_s and str(m["id"]) < str(best)):
            best, best_s = m["id"], s
    return best


# --- the road processes' side -------------------------------------------------------------------------------------
def shares_plans():
    """May this server share plans at all? Not in an endpoint session (revisit.endpoint_session): its heights have no
    verified release a peer could share, and its per-start token makes every player's plans code its own (round 2
    #16), so it neither says hello nor marks plans for upload."""
    return _mp_native().mp_shares_plans(sys.modules[__name__])


def active(cache_dir):
    """Is a BeamMP session sharing (the hub's <cache>/share/active)? Never in an endpoint session (shares_plans)."""
    return _mp_native().mp_active(sys.modules[__name__], cache_dir)


def note_built(cache_dir, signature, cell, ns=()):
    """A road process kept cell (z, x, y)'s complete plans (PlanCache.store persist) in revisit namespace ns: the hub
    sends them, while a session shares (noted in ns's queue, out_dir; none for an archive-on session). Never raises."""
    return _mp_native().mp_note_built(sys.modules[__name__], cache_dir, signature, cell, ns)


COMING_WAIT_S = float(os.environ.get("BNGE_SHARE_WAIT_S", 3.0))   # a road process waits this long for a cell coming
COMING_MAX_AGE_S = 30.0         # a coming mark this old is stale (its answer lost)


def _coming_path(cache_dir, signature, cell):
    return _mp_native().mp_coming_path(sys.modules[__name__], cache_dir, signature, cell)


def coming(cache_dir, signature, cell):
    """Has the hub asked the server for cell's plans, no answer yet (a road process then waits COMING_WAIT_S for them
    before planning the cell itself)?"""
    return _mp_native().mp_coming(sys.modules[__name__], cache_dir, signature, cell)


def _mark(cache_dir, signature, cell, on):
    return _mp_native().mp_mark(sys.modules[__name__], cache_dir, signature, cell, on)


def valid_plans(data):
    """Are data a plans npz we can read (no pickles; its meta's plans list)?"""
    return _mp_native().mp_valid_plans(sys.modules[__name__], data)


def local_only(cell):
    """Are cell's plans, here, made with data that stays on this computer (Hong Kong's measured heights or terrain,
    Switzerland's cut cells: plancache keys them apart)? They are neither shared nor taken from another player, whose
    plans of the cell are made without it (sharehelper: those sources off) and would be kept under the tagged key.
    (Germany's measured decks are in the map data's versions, which the share's key holds.)"""
    return _mp_native().mp_local_only(sys.modules[__name__], cell)


# --- the main process's side --------------------------------------------------------------------------------------

class Hub:
    """A player's app's side of sharing, in the main process. send(msg): to the mod (Connection.send). store: a
    plancache.PlanCache whose persist is set (signature, frames, map data versions: has / _kept / _revisit_key / its
    expect), or a callable returning one (the map data's versions may come late). Thread-safe; pump() and tick() run
    on the event loop."""

    def __init__(self, send, cache_dir, store):
        return _mp_native().mp_init(sys.modules[__name__], self, send, cache_dir, store)

    def store(self):
        return _mp_native().mp_store(self)

    def close(self):
        """The session is over: the road processes stop noting what they build."""
        return _mp_native().mp_close(sys.modules[__name__], self)

    # --- sending -----------------------------------------------------------------------------------------------
    def _queue(self, obj, front=False):
        return _mp_native().mp_queue(sys.modules[__name__], self, obj, front)

    def pump(self):
        """Send what the bucket allows now. -> seconds until the next message can go (None: nothing waiting)."""
        return _mp_native().mp_pump(sys.modules[__name__], self)

    def hello(self):
        """Our expect and its code to the plugin (again when the expect changed: the map data's versions came). None in
        an endpoint session (shares_plans): no plans shared, none asked for."""
        return _mp_native().mp_hello(sys.modules[__name__], self)

    def upload_built(self):
        """The plans the road processes noted (note_built) sent to the plugin. -> how many. Only this session's
        namespace's queue (out_dir) is read: a () session's out/, a decseen one's out-decseen-<epoch> (its own plans,
        tq557 iso-D, Codex r6 P2-2), the other queues not read nor removed (a decseen session cannot find a () session's
        plans: their markers wait for the () session after it, Codex r5 P3). None in an archive-on session (its plans
        are its own namespace's, tq557 D3 S7 / iso-A, Codex r4 P1-3): no queue read."""
        return _mp_native().mp_upload_built(sys.modules[__name__], self)

    def send_item(self, key, data):
        """data (bytes) as the plugin's item key (an upload), zlib-compressed (plans: ~1.6x), in chunks."""
        return _mp_native().mp_send_item(sys.modules[__name__], self, key, data)

    def prefetch(self, lat, lon, vx=0.0, vy=0.0, now=None):
        """Ask the plugin for the cells near (lat, lon) and ahead (vx, vy m/s east / north) we do not have. -> how
        many asked. Never the cells whose plans here are made with data that stays on this computer (local_only)."""
        return _mp_native().mp_prefetch(sys.modules[__name__], self, lat, lon, vx, vy, now)

    STATS_S = 30.0

    def tick(self, lat, lon, vx=0.0, vy=0.0):
        """Every few seconds (Connection.share_pump): hello, uploads, prefetch; the counts in the log now and then."""
        return _mp_native().mp_tick(sys.modules[__name__], self, lat, lon, vx, vy)

    # --- receiving ---------------------------------------------------------------------------------------------
    def on_data(self, data):
        """A message from the plugin: "<from>|<json>" (from: S, or a player for the relay)."""
        return _mp_native().mp_on_data(sys.modules[__name__], self, data)

    def _chunk(self, msg):
        return _mp_native().mp_chunk(sys.modules[__name__], self, msg)

    def on_item(self, iid, data):
        """A wanted item: checked, then kept in the revisit cache where the road processes read it."""
        return _mp_native().mp_on_item(sys.modules[__name__], self, iid, data)

    def _keep(self, pc, key, cell, data):
        return _mp_native().mp_keep(sys.modules[__name__], self, pc, key, cell, data)
