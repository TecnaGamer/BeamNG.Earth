"""netclient.Client: a frame's loop keeps its schedule (pump), and a poll does not wait (#458)."""
import os
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import netclient  # noqa: E402
import protocol  # noqa: E402


class PumpTest(unittest.TestCase):
    def setUp(self):
        srv = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(srv.close)
        got = {}
        t = threading.Thread(target=lambda: got.setdefault("peer", srv.accept()[0]))
        t.start()
        self.c = netclient.Client(srv.getsockname()[1])
        self.addCleanup(self.c.close)
        t.join(5)
        self.peer = got["peer"]
        self.addCleanup(self.peer.close)

    def test_a_poll_does_not_wait(self):
        t0 = time.perf_counter()
        with self.assertRaises(TimeoutError):
            self.c.recv(0.0)
        self.assertLess(time.perf_counter() - t0, 0.005)
        self.peer.sendall(protocol.encode({"type": "x"}))
        deadline = time.monotonic() + 5
        while True:
            try:
                self.assertEqual(self.c.recv(0.0)["type"], "x")
                break
            except TimeoutError:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.001)

    def test_frames_keep_their_schedule_and_get_every_message(self):
        # (200 frames of 8.3 ms, a drive's at a speed-up of 2: a socket wait per frame overshot Windows' ~15.6 ms tick,
        # 320 s over TerrainDriveTest's drive)
        frame, n = 1 / 120, 200
        seen = []
        sender = threading.Thread(target=lambda: [self.peer.sendall(protocol.encode({"type": "m", "i": i}))
                                                  or time.sleep(0.01) for i in range(50)])
        sender.start()
        wall0 = time.monotonic()
        for k in range(1, n + 1):
            self.c.pump(wall0 + k * frame, seen.append)
        late = time.monotonic() - (wall0 + n * frame)
        sender.join()
        self.c.pump(time.monotonic() + 0.2, seen.append)
        self.assertLess(late, 0.1, "the frames fell behind their schedule")
        self.assertEqual([m["i"] for m in seen], list(range(50)))


if __name__ == "__main__":
    unittest.main()
