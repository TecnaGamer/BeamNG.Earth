"""Rock shown neutral because its photo was not on disk yet, built and sent again once when it is (2026-12-29).

A wall's road geotile and a far tile are never held back for the photo their rock takes its colour from
(cliffcolors.rock_source: fetched round the player by Imagery.warm). One built without it is noted here with the photo
tiles it reads; a thread of its own looks for those on the disk every POLL_S (nothing is fetched here), and once all of
them are there, or known to be missing, the tile is asked for again through what other late inputs use (the server's
fire: GeoTracker.again for a road geotile, Server.far_stale for a far one), RATE a second at most. Once a session for
each tile: a photo that never comes asks for nothing, and one tile is never sent in a loop."""
import logging
import threading
import time
from collections import OrderedDict

log = logging.getLogger("earthd.rockheal")

POLL_S = 2.0        # s between looks at the disk while something waits
RATE = 2.0          # tiles asked for again a second
KEEP = 2000         # tiles waiting at most (the oldest go)
DONE_KEEP = 20000   # tiles remembered as asked for


class RockHeal:
    """settled(tile) -> bool: photo tile (x, y) is on disk or known to be missing (called in the thread); fire(item):
    ask for the item again (called in the thread: it hands over to the event loop)."""

    def __init__(self, settled, fire, poll_s=POLL_S, rate=RATE):
        self.settled, self.fire, self.poll_s, self.rate = settled, fire, poll_s, rate
        self.wait = OrderedDict()       # item -> the photo tiles it reads
        self.done = OrderedDict()       # items asked for again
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

    def look(self):
        """The items whose photo is in, taken off the list."""
        with self.cv:
            items = list(self.wait.items())
        known, out = {}, []
        for item, tiles in items:
            for t in tiles:
                if t not in known:
                    known[t] = bool(self.settled(t))
                if not known[t]:
                    break
            else:
                out.append(item)
        with self.cv:
            for item in out:
                self.wait.pop(item, None)
                self.done[item] = True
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
