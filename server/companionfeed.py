"""The companion feed: the player's position for programs beside the game (docs/ADDONS.md "Companion feed"), read-only,
over HTTP from this server. LiveGPS (Leopri2008/BeamNG.Earth-LiveGPS) gets the position today by sitting between the
game and this server as a relay (the game started with -bngeport 47614 so it connects to the relay, which forwards to
47613 and reads the mod's pose messages on the way): a launch option to set and undo, and a third-party program in
the world's connection. The feed gives the same in a supported way.

    GET /v1/info     {"api": 1, "app": "<BeamNG.Earth version>"}
    GET /v1/pose     the latest pose (below), or {"ok": false} before the first one
    GET /v1/stream   text/event-stream: one "data: <pose>" event per pose the mod sends (about 2 a second), a
                     ": keep-alive" comment every KEEPALIVE_S

    pose: {"ok": true, "lat", "lon" (WGS84 degrees), "speed" (m/s), "ve", "vn" (m/s east and north in the world's
           frame), "bearing" (degrees from north of the velocity; null below 0.5 m/s), "anchorId", "t" (unix time s),
           "age" (s since it came, /v1/pose only)}

Bound to 127.0.0.1 (mode "local", the default) or every address (mode "lan", for a phone on the same Wi-Fi; the
player's choice). Read-only: it takes no input but the path. Only requests that name this computer in their Host
header are answered in local mode (a web page that points its own name at 127.0.0.1 cannot read it: DNS rebinding);
web pages of other origins cannot read the answers either unless their origin is listed (origins: an add-on's own
page, e.g. LiveGPS's map at http://127.0.0.1:47700). At most MAX_CLIENTS streams at once.
"""
import asyncio
import functools
import json
import logging
import sys
import time
import fast

log = logging.getLogger("companionfeed")

PORT = 47615
MAX_CLIENTS = 16
MAX_REQUEST = 8192
KEEPALIVE_S = 15.0


@functools.cache
def _feed_native():
    fast.require(703, "companion feed")
    if getattr(fast._ef, "FEED_ABI", None) != 1:
        raise fast.NativeMissing("companion feed needs FEED_ABI 1. Rebuild the native module.")
    return fast._ef


class Feed:
    def __init__(self, app_version="", origins=(), mode="local", clock=time.time):
        _feed_native().feed_init(sys.modules[__name__], self, app_version, origins, mode, clock)

    def publish(self, lat, lon, speed=0.0, vx=0.0, vy=0.0, anchor_id=None):
        """A pose from the mod (Connection.on_pose): kept, and sent to every open stream."""
        return _feed_native().feed_publish(sys.modules[__name__], self, lat, lon, speed, vx, vy, anchor_id)

    # --- HTTP ---
    def _host_ok(self, host):
        return _feed_native().feed_host_ok(sys.modules[__name__], self, host)

    def _headers(self, status, ctype, origin, extra=""):
        return _feed_native().feed_headers(sys.modules[__name__], self, status, ctype, origin, extra)

    async def handle(self, reader, writer):
        step = _feed_native().feed_handle
        ctx = sys.modules[__name__]
        try:
            phase, pending = step(ctx, self, reader, writer, None, None, None)
        except BaseException as error:
            phase, pending = step(ctx, self, reader, writer, None, None, error)
        while phase is not None:
            try:
                value = await pending
            except BaseException as error:
                phase, pending = step(ctx, self, reader, writer, phase, None, error)
            else:
                phase, pending = step(ctx, self, reader, writer, phase, value, None)
                continue
            # A resumed error may require cleanup after leaving the exception handler.
            if phase is not None:
                phase, pending = step(ctx, self, reader, writer, phase, None, None)
        return pending

    async def _stream(self, reader, writer, origin):
        native, ctx = _feed_native(), sys.modules[__name__]
        session = native.feed_stream(ctx, self, reader)
        phase = reply = None
        try:
            while (step := native.feed_stream_step(ctx, self, writer, origin, session, phase, reply)) is not None:
                pending, phase = step
                reply = await pending
        except BaseException as error:
            if not native.feed_stream_io_error(error):
                raise
        finally:
            native.feed_stream_close(self, writer, session)

    async def start(self, port=PORT):
        """The HTTP server; returns (asyncio server, port). Raises OSError when the port is taken."""
        native = _feed_native()
        srv = await native.feed_start(sys.modules[__name__], self, port)
        return native.feed_started(self, srv)
