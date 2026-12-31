"""Far delivery must not poll futures with the connection state held."""
import os
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import earthd  # noqa: E402
import farfield as ff  # noqa: E402
import fast  # noqa: E402
import protocol  # noqa: E402


class Delivery(unittest.TestCase):
    def setUp(self):
        self.far = earthd.msgs.FarState(earthd._far_cfg())
        self.tile = t = ff.Tile(4, 0, 1)
        self.ck = (1, t.key)
        self.far.set_desired({t.key: t})
        self.future = NS(done=lambda: True, cancelled=lambda: False, exception=lambda: None)
        self.far.set_inflight({self.ck: (self.future, t)})
        self.info = NS(material="image_00001", stale=False, shape="slot_00001.cdae", tex_px=128, texture="t.dds",
                       sink=None, pos=[1., 2., 3.], skirt=0., err=0.)
        self.server = NS(tiles={self.ck: self.info}, matslots=NS(owns=lambda *args: True), renewing=set(),
                         degraded=set(), retex_request=Mock(), slot_serial=iter([7]))
        self.conn = NS(send=Mock(), tex_short=Mock(return_value=False), slot_holds={})

    def collect(self):
        self.far.collect(self.conn, self.server, 1, False, "tiles", True)

    def test_replacement_during_poll_is_not_claimed(self):
        other = NS(done=lambda: False)

        def replace():
            self.far.set_inflight({self.ck: (other, self.tile)})
            return True

        self.future.done = replace
        self.collect()
        self.assertIs(self.far.inflight[self.ck][0], other)
        self.conn.send.assert_not_called()

    def test_poll_error_leaves_ready_batch_intact(self):
        second = ff.Tile(4, 1, 1)
        raising = NS(done=Mock(side_effect=OSError("poll")))
        jobs = {self.ck: (self.future, self.tile), (1, second.key): (raising, second)}
        self.far.set_inflight(jobs)
        with self.assertRaisesRegex(OSError, "poll"):
            self.collect()
        self.assertEqual(list(self.far.inflight), list(jobs))
        self.conn.send.assert_not_called()

    def test_sent_before_probe_and_held_before_delivery(self):
        def probe(info, tile):
            self.assertIs(self.far.sent[tile.key], tile)
            self.assertFalse(self.far.inflight)
            self.assertEqual(self.far.batch[1], 0)
            return True

        self.conn.tex_short = probe
        self.conn.send.side_effect = OSError("delivery")
        with self.assertRaisesRegex(OSError, "delivery"):
            self.collect()
        self.server.retex_request.assert_called_once_with(self.ck)
        self.assertEqual(self.conn.slot_holds, {1: 7})
        self.assertEqual(self.far.batch[1], 1)
        self.assertEqual(self.conn.send.call_args.args[0]["slotSerial"], 7)

    def test_renewal_does_not_replace_a_newer_task(self):
        other = NS(done=lambda: False)

        def renew(*args):
            self.far.set_inflight({self.ck: (other, self.tile)})
            return self.future

        self.server.renewing.add(self.ck)
        self.server.anchors = {1: object()}
        self.server.renew_slot = renew
        self.collect()
        self.assertIs(self.far.inflight[self.ck][0], other)
        self.conn.send.assert_not_called()

    def test_exact_limit_and_abort(self):
        msg = {"type": "status", "text": "é"}
        data = protocol.encode(msg)
        writer = NS(write=Mock(), is_closing=lambda: False, transport=NS(get_write_buffer_size=lambda: 10))
        c = NS(writer=writer, abort_stream=Mock())
        self.assertTrue(earthd.msgs.conn_send(c, msg, 10 + len(data)))
        self.assertFalse(earthd.msgs.conn_send(c, msg, 9 + len(data)))
        writer.write.assert_called_once_with(data)
        c.abort_stream.assert_called_once_with("outgoing buffer limit exceeded")

    def test_delivery_abi(self):
        earthd.require_far_collect()
        with patch.object(earthd.msgs, "FAR_COLLECT_ABI", 0), self.assertRaises(fast.NativeMissing):
            earthd.require_far_collect()
