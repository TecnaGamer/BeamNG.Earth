"""Rock shown neutral because its photo was not on disk yet, built and sent again once when it is (2026-12-29).

A wall's road geotile and a far tile are never held back for the photo their rock takes its colour from
(cliffcolors.rock_source: fetched round the player by Imagery.warm). One built without it is noted here with the photo
tiles it reads; a thread of its own looks for those on the disk every POLL_S (nothing is fetched here), and once all of
them are there, or known to be missing, the tile is asked for again through what other late inputs use (the server's
fire: GeoTracker.again for a road geotile, Server.far_stale for a far one), RATE a second at most. Once a session for
each tile: a photo that never comes asks for nothing, and one tile is never sent in a loop. A road geotile ("near") sent
again replaces all of the tile in the game (deck, buildings, signs, collision), so it waits here while the car is within
NEAR_CLEAR_M of it (the server's clear), and one goes every NEAR_S at most. A tile no game has any more
(dropped, its anchor left by a teleport) is forgotten; with nothing noted the thread sleeps until a tile is."""
import logging
import math
import threading
import time
from collections import OrderedDict

log = logging.getLogger("earthd.rockheal")

POLL_S = 2.0        # s between looks at the disk while something waits
RATE = 2.0          # tiles asked for again a second
NEAR_CLEAR_M = 400.0    # m from the car to a road geotile's nearest edge before it is asked for again
NEAR_S = 2.0        # s between two road geotiles asked for again
KEEP = 2000         # tiles waiting at most (the oldest go)
DONE_KEEP = 20000   # tiles remembered as asked for


class RockHeal:
    """settled(tile) -> bool: photo tile (x, y) is on disk or known to be missing (called in the thread); fire(item):
    ask for the item again (called in the thread: it hands over to the event loop); wanted(item) -> bool: a game has it
    or it is being built (called in the thread; None: always); clear(item) -> bool: a near item is far enough from the
    car (called in the thread; None: always)."""

    def __init__(self, settled, fire, poll_s=POLL_S, rate=RATE, wanted=None, clear=None, near_s=NEAR_S):
        self.settled, self.fire, self.poll_s, self.rate = settled, fire, poll_s, rate
        self.wanted, self.clear, self.near_s = wanted, clear, near_s
        self.near_at = -math.inf        # when the last near item was asked for again (thread only)
        self.unwanted = set()           # items nobody had at the last look (thread only)
        self.wait = OrderedDict()       # item -> the photo tiles it reads
        self.done = OrderedDict()       # items asked for again -> their photo tiles
        self.cv = threading.Condition()
        self.thread = None
        self.stop = False

    def note(self, item, tiles):
        """item was built without some of its photo tiles. Any thread; no disk."""
        with self.cv:
            if item in self.done or item in self.wait or self.stop:
                return
            self.wait[item] = tuple(tiles)
            while len(self.wait) > KEEP:
                self.wait.popitem(last=False)
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name="rock-heal", daemon=True)
                self.thread.start()
            self.cv.notify()

    def hold(self, item):
        """An item just fired was not asked for again after all (the car is near it now): it waits on. Any thread."""
        with self.cv:
            tiles = self.done.pop(item, None)
            if tiles is not None and not self.stop:
                self.wait[item] = tiles
                self.cv.notify()

    def look(self):
        """The items whose photo is in, taken off the list: one near item at most, first (its distance was looked at
        just now). One nobody had at two looks in a row is forgotten (one look may fall between a tile's build and its
        record)."""
        with self.cv:
            items = list(self.wait.items())
        if self.wanted is not None:
            off = {item for item, _ in items if not self.wanted(item)}
            gone, self.unwanted = off & self.unwanted, off
            if gone:
                with self.cv:
                    for item in gone:
                        self.wait.pop(item, None)
            items = [(item, tiles) for item, tiles in items if item not in off]
        known, out = {}, []
        now = time.monotonic()
        near_ok = now - self.near_at >= self.near_s
        for item, tiles in items:
            near = item[0] == "near"
            if near and not (near_ok and (self.clear is None or self.clear(item))):
                continue
            for t in tiles:
                if t not in known:
                    known[t] = bool(self.settled(t))
                if not known[t]:
                    break
            else:
                if near:
                    near_ok, self.near_at = False, now
                    out.insert(0, item)
                else:
                    out.append(item)
        with self.cv:
            for item in out:
                self.done[item] = self.wait.pop(item, ())
            while len(self.done) > DONE_KEEP:
                self.done.popitem(last=False)
        return out

    def close(self):
        with self.cv:
            self.stop = True
            self.cv.notify()

    def _run(self):
        while True:
            with self.cv:
                while not self.wait and not self.stop:
                    self.cv.wait()
            try:
                for item in self.look():
                    if self.stop:
                        return
                    self.fire(item)
                    time.sleep(1.0 / self.rate)
            except Exception as e:
                log.debug("rock photo: %s: %s", type(e).__name__, e)
            with self.cv:
                if not self.stop:
                    self.cv.wait_for(lambda: self.stop, self.poll_s)
                if self.stop:
                    return
