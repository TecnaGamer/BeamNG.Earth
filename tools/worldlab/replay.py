"""A capture in the browser viewer (native/viewer/web), with neither the game, earthd nor the viewer's Rust program: a
small server for its page that plays the world server's part from the recording. Local only (127.0.0.1).

What the page gets is the scene as it was at one moment (scene.Scene), sent once; it has one place, so a teleport
elsewhere is answered with an error. The page draws less than the mod (docs/VIEWER.md: no vegetation), and without a
game its materials are flat colours."""
import base64
import copy
import hashlib
import json
import mimetypes
import os
import socket
import struct
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

import scene as scenemod

WEB = os.path.join(os.path.dirname(scenemod.SERVER), "native", "viewer", "web")
VFS = "/temp/beamngEarth/"
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_FRAME = 16 << 20
PARTS = scenemod.CONTENT + scenemod.COLLISION + scenemod.SKINS + scenemod.SIGNS
FAR_TYPES = {"F": "bldfar_tile", "S": "bldsky_tile", "B": "brfar_tile"}     # (the kinds world.js draws)


def url(blob):
    return VFS + blob


def readable(blob, data):
    """A file as the page can read it: it knows neither compressed shape bodies nor sRGB BC1 photos."""
    if blob.endswith(".cdae"):
        import cdae
        return cdae.plain(data)
    return plain_dds(data)


def plain_dds(data):
    """An sRGB BC1 photo (DXGI 72, imagery.FAR_SRGB) under the old DXT1 header, the same blocks: the page's DDSLoader
    reads no other BC1, and takes the colours as sRGB anyway."""
    if data[:4] != b"DDS " or data[84:88] != b"DX10" or struct.unpack_from("<I", data, 128)[0] not in scenemod.BC1:
        return data
    return data[:84] + b"DXT1" + data[88:128] + data[148:]


def _renamed(v, files):
    """A JSON value with every session path replaced by the blob it named then."""
    if isinstance(v, str):
        return url(files[v]) if files.get(v) else v
    if isinstance(v, dict):
        return {k: _renamed(x, files) for k, x in v.items()}
    if isinstance(v, list):
        return [_renamed(x, files) for x in v]
    return v


def _message(sc, at, **changes):
    m = _renamed(at[1]["m"], at[1].get("f") or {})
    m.update(changes, anchorId=sc.aid)
    return m


def _content(sc, at, blobs):
    """A tile's message with its data inline and its shapes by content. The pooled slots go: a page loads
    `shape` when a part has none."""
    data = copy.deepcopy(sc.cap.json_of(at[1]) or {})
    for what, blob in blobs.items():
        if isinstance(data.get(what), dict):
            data[what]["shape"] = url(blob)
    m = _message(sc, at, data=_renamed(data, at[1].get("f") or {}))
    m.pop("slots", None)
    m.pop("exact", None)
    return m


def snapshot(sc):
    """(anchor_ready without its requestId, [the messages after it]) that show the scene sc in the page."""
    if sc.origin is None:
        raise SystemExit("no anchor was committed by then: nothing to show")
    first = next(r["m"] for r in sc.cap.records if r["m"].get("type") == "anchor_ready" and r["m"]["anchorId"] == sc.aid)
    ready = {k: v for k, v in first.items() if k not in ("requestId", "terrain")}
    b = sc.block
    if b is not None and b.src == sc.origin and b.blob:
        ready["terrain"] = _renamed({k: v for k, v in b.msg.items() if k not in ("type", "requestId", "anchorId")},
                                    sc.cap.records[b.rec].get("f") or {})
    out = []
    for (aid, key), at in sc.far.items():
        if aid not in (0, sc.aid):          # (an earlier anchor's: the page does not know it)
            continue
        m = _message(sc, at)
        tex = sc.retex.get((aid, key))
        if tex:
            m["texture"] = url(tex)
        m.pop("slotSerial", None)
        out += [m, {"type": "far_swap", "anchorId": sc.aid, "id": len(out) // 2 + 1, "add": [key], "remove": []}]
    blobs = {}
    for o in sc.objs:
        if o.what in PARTS:
            blobs.setdefault(o.id.rsplit(":", 1)[0], {})[o.what] = o.blob
    for key, r in sc.road.items():
        out.append(_content(sc, r["at"], blobs.get(f"roads:{key}", {})))
        if r["skin"] and r["skin"][1]["m"].get("anchorId") == sc.aid:
            out.append(_content(sc, r["skin"], blobs.get(f"skin:{key}", {})))
    for (aid, key), at in sc.anchor_road.items():
        if aid == sc.aid:
            out.append(_content(sc, at, blobs.get(f"roads:{aid}/{key}", {})))
    for (kind, _key), at in sc.farg.items():
        if kind not in FAR_TYPES:
            continue
        files, slots = at[1].get("f") or {}, at[1]["m"].get("slots") or {}
        data = copy.deepcopy(sc.cap.json_of(at[1]) or {})
        for sub, e in (data.get("parts") or {}).items() if kind == "B" else [("shape", data)]:
            blob = sc._file(at[1], e.get("shape"), slots.get(sub)) if isinstance(e, dict) else None
            if blob:
                e["shape"] = url(blob)
        m = _message(sc, at, type=FAR_TYPES[kind], data=_renamed(data, files))
        m.pop("slots", None)
        out.append(m)
    return ready, out


class Socket:
    """One page's WebSocket (RFC 6455, text messages, what a browser sends and needs)."""

    def __init__(self, rfile, wfile):
        self.r, self.w = rfile, wfile

    def _exact(self, n):
        b = self.r.read(n)
        if len(b) < n:
            raise ConnectionError("closed")
        return b

    def recv(self):
        """The next text message, or None once the page is gone."""
        text = b""
        while True:
            a, b = self._exact(2)
            n = b & 127
            if n == 126:
                n = struct.unpack(">H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._exact(8))[0]
            if not b & 128 or n + len(text) > MAX_FRAME:
                return None
            mask, data = self._exact(4), self._exact(n)
            data = (int.from_bytes(data, "big") ^ int.from_bytes((mask * (n // 4 + 1))[:n], "big")).to_bytes(n, "big") if n else b""
            op = a & 15
            if op == 8:
                return None
            if op == 9:
                self._frame(10, data)
            elif op in (0, 1, 2):
                text += data
                if a & 128:
                    return text.decode("utf-8", "replace")

    def _frame(self, op, data):
        n = len(data)
        size = bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n) if n < 65536 else b"\x7f" + struct.pack(">Q", n)
        self.w.write(bytes([128 | op]) + size + data)
        self.w.flush()

    def send(self, m):
        self._frame(1, json.dumps(m, ensure_ascii=False, separators=(",", ":")).encode())


def play(ws, sc, shot):
    """The world server's part of one page's session."""
    ready, rest = shot
    ws.send({"type": "_connected"})
    while True:
        raw = ws.recv()
        if raw is None:
            return
        try:
            m = json.loads(raw)
        except ValueError:
            continue
        typ = m.get("type") if isinstance(m, dict) else None
        if typ == "hello":
            first = next((r["m"] for r in sc.cap.records if r["d"] == "in" and r["m"].get("type") == "hello"), {})
            ws.send({**{k: v for k, v in first.items() if k != "mapPort"}, "type": "hello"})
        elif typ == "prepare_anchor":
            import geodesy
            e, n, _ = geodesy.EnuFrame(ready["lat"], ready["lon"]).geodetic_to_enu(float(m["lat"]), float(m["lon"]), 0.0)
            if m.get("purpose") == "rebase":
                continue
            if max(abs(float(e)), abs(float(n))) > 20000:
                ws.send({"type": "anchor_error", "requestId": m.get("requestId"),
                         "error": f"a recording of {ready['lat']}, {ready['lon']}: there is nothing elsewhere"})
                continue
            ws.send({**ready, "requestId": m.get("requestId")})
            for r in rest:
                ws.send(r)
            ws.send({"type": "status", "text": f"Recording at {sc.t:.0f} s of {sc.cap.end:.0f} s"})


def make_handler(sc, shot, lat, lon):
    config = {"version": "worldlab", "earthd": f"recording {os.path.basename(sc.cap.path)}", "userDir": "", "userDirOk": True,
              "cacheDir": "", "mapPort": None, "canStart": False, "serverScript": ""}

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def reply(self, code, body=b"", ctype="text/plain", **headers):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            port = self.server.server_address[1]
            own = (f"127.0.0.1:{port}", f"localhost:{port}")
            if self.headers.get("Host") not in own:             # (DNS rebinding: as the viewer's main.rs)
                return self.reply(403, b"Open the viewer at its own address.")
            path = unquote(urlsplit(self.path).path)
            if path == "/ws":
                if self.headers.get("Origin") not in [f"http://{h}" for h in own]:
                    return self.reply(403, b"Only the viewer's own page can connect.")
                return self.websocket()
            if path == "/":
                return self.reply(302, Location=f"/index.html#{lat},{lon}")
            if path == "/api/config":
                return self.reply(200, json.dumps(config).encode(), "application/json")
            if path == "/api/materials":
                return self.reply(200, b"{}", "application/json")
            if path.startswith("/data/"):
                try:
                    return self.reply(200, readable(path, sc.cap.blob(path[6:])), "application/octet-stream")
                except Exception:       # (not a blob's name, no such file, or one too damaged to unpack)
                    return self.reply(404)
            root = os.path.realpath(WEB)
            f = os.path.realpath(os.path.join(root, path.lstrip("/")))
            if not f.startswith(root + os.sep) or not os.path.isfile(f):
                return self.reply(404)
            ctype = "text/javascript" if f.endswith(".js") else mimetypes.guess_type(f)[0] or "application/octet-stream"
            with open(f, "rb") as fh:
                return self.reply(200, fh.read(), ctype)

        def websocket(self):
            key = self.headers.get("Sec-WebSocket-Key")
            if not key or "websocket" not in (self.headers.get("Upgrade") or "").lower():
                return self.reply(400)
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode())
            self.end_headers()
            self.close_connection = True
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            try:
                play(Socket(self.rfile, self.wfile), sc, shot)
            except OSError:
                pass            # (the page went away)
    return H


def serve(sc, port=0):
    """A server ready for serve_forever()."""
    p = sc.pose or {}
    lat, lon = (p["lat"], p["lon"]) if "lat" in p else (sc.cap.meta["lat"], sc.cap.meta["lon"])
    shot = snapshot(sc)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(sc, shot, round(lat, 6), round(lon, 6)))
    srv.daemon_threads = True
    return srv
