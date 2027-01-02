"""The game owns delivered files independently of the server cache and of the socket's lifetime."""
import asyncio
from collections import OrderedDict, deque
from concurrent.futures import Future
import itertools
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import earthd
import fast
import streamleases


class TerrainFilesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = earthd.Server.__new__(earthd.Server)
        self.s.out_dir = tmp.name
        self.s.vfs_dir = "/temp/beamngEarth/test"
        self.s.layout = SimpleNamespace(block=1024, block_at=lambda cx, cy: (cx, cy))
        self.s.block_files = fast.native(569, "terrain files").BlockFiles()
        self.s.connections = set()
        self.addCleanup(self.finish)

    def finish(self):
        self.s.removes_flush()
        if getattr(self.s, "_remove_pool", None):
            self.s._remove_pool.shutdown()

    def game(self):
        c = earthd.Connection.__new__(earthd.Connection)
        c.s, c.closing, c.terrain_files = self.s, False, True
        c.lease = streamleases.Lease(c, True)
        self.s.connections.add(c)
        return c

    def revision(self, n):
        stem = f"hm_1_0_0_{n}"
        info = dict(ter=stem + ".ter", heightmap=stem + ".png", layers=[f"{stem}_m{i}.png" for i in range(9)],
                    mats=[0], zBase=0, maxHeight=128, q=1/512)
        paths = [Path(self.s.out_dir, p) for p in earthd.block_files(info)]
        for p in paths:
            p.write_bytes(p.name.encode())
        return info, paths

    def test_optional_bank_mesh_follows_the_heightmap_ticket(self):
        c = self.game()
        c.rim_skirt = True
        info, _ = self.revision(2)
        name = info["cutBanks"] = "hm_1_0_0_2_banks.cdae"
        bank = Path(self.s.out_dir, name)
        bank.write_bytes(b"mesh")
        msg = c.terrain_msg((1, 0, 0), info)
        self.assertEqual(msg["cutBanks"], self.s.vfs_dir + "/" + name)
        self.assertTrue(earthd.BLOCK_REVISION.fullmatch(name))
        self.s.retire_terrain(earthd.block_files(info))
        self.s.removes_flush()
        self.assertTrue(bank.exists())
        c.dispatch(dict(type="terrain_release", tickets=[msg["terrainTicket"]]))
        self.s.removes_flush()
        self.assertFalse(bank.exists())

    def projected(self, add):
        import cliffsettings
        import cutbanks
        for p in (mock.patch.object(cliffsettings, "SETTINGS", cliffsettings.CliffSettings(projected=True)),
                  mock.patch.object(cutbanks, "add", add)):
            p.start()
            self.addCleanup(p.stop)

    def test_the_bank_mesh_is_made_only_with_fill_terrain_gaps_on(self):
        made = []
        self.projected(lambda info, out_dir: made.append(info))
        self.s._finish_heightmap_now = lambda *a: a[3]
        c, (info, _) = self.game(), self.revision(4)
        self.assertIs(self.s._finish_heightmap(None, 0, 0, info, 0.0), info)
        self.assertNotIn("cutBanks", c.terrain_msg((1, 0, 0), info))
        self.assertEqual(made, [], "off: no work for it")
        c.rim_skirt = True
        self.s._finish_heightmap(None, 0, 0, info, 0.0)
        self.assertEqual(made, [info])

    async def test_fill_terrain_gaps_turned_on_later_names_the_block_in_use_again(self):
        def add(info, out_dir):
            info["cutBanks"] = info["ter"][:-4] + "_banks.cdae"
        self.projected(add)
        key, (info, _), (ahead, _) = (1, 0, 0), self.revision(5), self.revision(6)
        s = self.s
        s.hm, s.hm_committed, s.ui_pool = {key: info, (1, 256, 0): ahead}, deque([key]), None
        s.anchors = {1: SimpleNamespace()}
        c, sent = self.game(), []
        c.active, c.tasks, c.loop, c.send = 1, set(), asyncio.get_running_loop(), sent.append
        first = c.terrain_msg(key, info)
        self.assertNotIn("cutBanks", first)
        c.set_rim_skirt(True)
        await asyncio.gather(*c.tasks)
        self.assertEqual([(m["type"], m["anchorId"], m["ter"]) for m in sent], [("terrain_refresh", 1, first["ter"])])
        self.assertEqual(sent[0]["cutBanks"], s.vfs_dir + "/hm_1_0_0_5_banks.cdae")
        # a block built while it was off, sent after: its ground at once, then named again with its rock
        self.assertNotIn("cutBanks", c.terrain_msg((1, 256, 0), ahead))
        await asyncio.gather(*c.tasks)
        self.assertEqual(sent.pop()["cutBanks"], s.vfs_dir + "/hm_1_0_0_6_banks.cdae")
        self.assertEqual(c.terrain_msg((1, 256, 0), ahead)["cutBanks"], s.vfs_dir + "/hm_1_0_0_6_banks.cdae")
        c.set_rim_skirt(True)
        c.set_rim_skirt(False)
        self.assertNotIn("cutBanks", c.terrain_msg(key, info), "off again")
        s.anchors[1].stale = (1,)           # (an older version's world being swapped out: only the swap sends blocks)
        c.set_rim_skirt(True)
        await asyncio.gather(*c.tasks)
        self.assertEqual(len(sent), 1)

    def late_banks(self, active=1):
        """A connection with "Fill terrain gaps" on, a block built before it in hm, and cutbanks.add held at a gate."""
        gate, threads = threading.Event(), []
        self.addCleanup(gate.set)

        def add(info, out_dir):
            threads.append(threading.get_ident())
            gate.wait(10)
            info["cutBanks"] = info["ter"][:-4] + "_banks.cdae"
            Path(out_dir, info["cutBanks"]).write_bytes(b"mesh")
        self.projected(add)
        key, (info, _) = (1, 0, 0), self.revision(7)
        s = self.s
        s.hm, s.hm_committed, s.ui_pool, s.anchors = {key: info}, deque(), None, {1: SimpleNamespace()}
        c, sent = self.game(), []
        c.active, c.tasks, c.loop, c.send, c.rim_skirt = active, set(), asyncio.get_running_loop(), sent.append, True
        return c, key, info, sent, gate, threads

    async def test_late_banks_are_made_off_the_event_loop_once(self):
        c, key, info, sent, gate, threads = self.late_banks()
        for _ in range(2):
            self.assertNotIn("cutBanks", c.terrain_msg(key, info), "the ground is not held up")
        self.assertEqual(len(c.tasks), 1, "asked twice, made once")
        await asyncio.sleep(0.05)           # (the loop runs on meanwhile)
        self.assertEqual(sent, [])
        gate.set()
        await asyncio.gather(*c.tasks)
        self.assertEqual(len(threads), 1)
        self.assertNotIn(threading.get_ident(), threads)
        self.assertEqual([m["cutBanks"] for m in sent], [self.s.vfs_dir + "/hm_1_0_0_7_banks.cdae"])

    async def test_late_banks_of_a_block_replaced_meanwhile_go(self):
        c, key, info, sent, gate, _ = self.late_banks()
        c.terrain_msg(key, info)
        await asyncio.sleep(0.05)
        self.s.hm[key] = self.revision(8)[0]
        gate.set()
        await asyncio.gather(*c.tasks)
        self.s.removes_flush()
        self.assertEqual(sent, [])
        self.assertFalse(Path(self.s.out_dir, "hm_1_0_0_7_banks.cdae").exists())

    async def test_late_banks_wait_for_the_anchors_commit(self):
        c, key, info, sent, gate, _ = self.late_banks(active=None)
        gate.set()
        c.terrain_msg(key, info)
        await asyncio.sleep(0.2)
        self.assertEqual(sent, [], "the mod would load the ground a second time")
        c.active = 1
        await asyncio.gather(*c.tasks)
        self.assertEqual([m["type"] for m in sent], ["terrain_refresh"])

    def late_photo(self):
        import numpy as np
        import surface
        s, c, key = self.s, self.game(), (1, 0, 0)
        s.ter_serial = itertools.count(1)
        s.quick_pool, s.late_switching, s.hm_inflight = None, None, {}
        s.anchors = {1: SimpleNamespace()}
        s.base_shown = OrderedDict()
        s.hm_committed = deque([key])
        s.base_px = 64
        info, _ = self.revision(0)
        idx = np.full((64, 64), surface.LAWN, np.uint8)
        idx[4:12] = surface.ASPHALT
        _, info["mats"] = surface.write_ter(s.out_dir, info["ter"], np.zeros_like(idx, dtype=np.uint16), idx)
        info["layers"] = surface.write_masks(idx, s.out_dir, info["ter"][:-4], south_first=True)
        s.hm = {key: info}
        sent = []
        c.loop, c.active, c.hm_key, c.send = asyncio.get_running_loop(), 1, key, sent.append
        return c, key, info, sent, np.zeros((128, 128, 3), np.uint8)

    async def test_late_photo_refresh_preserves_leased_revision_and_reuses_unchanged_files(self):
        self.enterContext(mock.patch.object(earthd.staging, "ADAPTIVE", False))
        import surface
        s = self.s
        c, key, info, sent, rgb = self.late_photo()
        old = dict(info)
        ticket = c.terrain_msg(key, info)["terrainTicket"]
        def read(name):
            return Path(s.out_dir, name).read_bytes()
        before = {name: read(name) for name in earthd.block_files(old)}
        future = Future()
        future.set_result(("base.jpg", [rgb], 1., None))
        s._base_later(key, future, expected=info)
        for _ in range(100):
            if len(sent) == 2:
                break
            await asyncio.sleep(.01)
        self.assertEqual([m["type"] for m in sent], ["block_base", "terrain_refresh"])
        self.assertEqual(sent[1]["ter"], s.vfs_dir + "/" + info["ter"])
        self.assertNotEqual(info["ter"], old["ter"])
        self.assertEqual(info["heightmap"], old["heightmap"])
        changed = {i for i, (a, b) in enumerate(zip(old["layers"], info["layers"])) if a != b}
        self.assertEqual(changed, {surface.LAWN, surface.DIRT})
        self.assertEqual(before, {name: read(name) for name in before})
        # The ordinary before-delivery classifier is the reference.
        expected = Path(s.out_dir, "expected.ter")
        expected.write_bytes(before[old["ter"]])
        masks = surface.mask_names("expected")
        surface.photo_lawns(s.out_dir, expected.name, masks, rgb)
        self.assertEqual(read(info["ter"]), expected.read_bytes())
        for i in changed:
            self.assertEqual(read(info["layers"][i]), read(masks[i]))
        c.dispatch(dict(type="terrain_release", tickets=[ticket]))
        s.removes_flush()
        self.assertFalse(Path(s.out_dir, old["ter"]).exists())
        self.assertTrue(all(Path(s.out_dir, n).exists() for n in earthd.block_files(info)))
        self.assertIsNone(await s._photo_revision(key, info, rgb))
        self.assertEqual(len(sent), 2)

    async def test_request_during_photo_job_keeps_the_old_pair_and_failed_job_retries(self):
        self.enterContext(mock.patch.object(earthd.staging, "ADAPTIVE", True))
        s = self.s
        c, key, info, sent, _ = self.late_photo()
        s.base_stale = set()
        info["base"] = "new.jpg"
        job = asyncio.get_running_loop().create_future()
        s._pair_photo(key, info, job, "old.jpg")
        s._after_photo(key, info, job, lambda: sent.append("bad"))
        self.assertEqual(c.terrain_msg(key, info)["base"], s.vfs_dir + "/old.jpg")
        job.set_exception(OSError("could not write masks"))
        await asyncio.sleep(0)
        self.assertEqual(info["base"], "old.jpg")
        self.assertIn(key, s.base_stale)
        self.assertFalse(sent)
        self.assertNotIn("_pair_photo", info)

    async def test_photo_corrects_the_live_block_while_its_repaint_is_queued(self):
        self.enterContext(mock.patch.object(earthd.staging, "ADAPTIVE", True))
        s = self.s
        c, key, info, sent, rgb = self.late_photo()
        s.hm_inflight[key] = object()
        self.assertIsNone(s._photo_revision(key, info, rgb))
        s.hm_repainting = {key: 1}
        info["base"] = "new.jpg"
        old = info["ter"]
        job = s._photo_revision(key, info, rgb)
        s._pair_photo(key, info, job, None)
        self.assertFalse(c.terrain_msg(key, info).get("base"))
        await job
        await asyncio.sleep(0)
        self.assertNotEqual(old, info["ter"])
        self.assertEqual([m["type"] for m in sent], ["terrain_refresh"])
        self.assertEqual(sent[0]["base"], s.vfs_dir + "/new.jpg")
        self.assertNotIn("_pair_photo", info)

    async def test_superseding_photo_waits_for_its_own_masks(self):
        c, key, info, sent, _ = self.late_photo()
        jobs = [asyncio.get_running_loop().create_future() for _ in range(2)]
        for i, job in enumerate(jobs):
            info["base"] = f"{i+1}.jpg"
            self.s._pair_photo(key, info, job, f"{i}.jpg")
        jobs[0].set_result(None)
        await asyncio.sleep(0)
        self.assertEqual(c.terrain_msg(key, info)["base"], self.s.vfs_dir + "/0.jpg")
        jobs[1].set_result(None)
        await asyncio.sleep(0)
        self.assertEqual(c.terrain_msg(key, info)["base"], self.s.vfs_dir + "/2.jpg")

    async def test_adaptive_photo_and_masks_arrive_together(self):
        self.enterContext(mock.patch.object(earthd.staging, "ADAPTIVE", True))
        _, key, info, sent, rgb = self.late_photo()
        old = info["ter"]
        future = Future()
        future.set_result(("base.jpg", [rgb], 1., None))
        self.s._base_later(key, future, expected=info)
        for _ in range(100):
            if sent:
                break
            await asyncio.sleep(.01)
        await asyncio.sleep(0)
        self.assertEqual([m["type"] for m in sent], ["terrain_refresh"])
        self.assertEqual(sent[0]["base"], self.s.vfs_dir + "/base.jpg")
        self.assertNotEqual(info["ter"], old)
        self.assertEqual(sent[0]["ter"], self.s.vfs_dir + "/" + info["ter"])
        # A duplicate completion must never put the previous photo back.
        info["base"] = "new.jpg"
        self.s._base_later(key, future, expected=info)
        await asyncio.sleep(0)
        self.assertEqual(len(sent), 1)
        self.assertEqual(info["base"], "new.jpg")

    async def test_unchanged_photo_still_sent_unless_superseded(self):
        self.enterContext(mock.patch.object(earthd.staging, "ADAPTIVE", True))
        _, key, info, sent, rgb = self.late_photo()
        rgb[:, :, 1] = 200
        future = Future()
        future.set_result(("green.jpg", [rgb], 1., None))
        self.s._base_later(key, future, expected=info)
        for _ in range(100):
            if sent:
                break
            await asyncio.sleep(.01)
        self.assertEqual([m["type"] for m in sent], ["block_base"])
        job = asyncio.get_running_loop().create_future()
        self.s._after_photo(key, info, job, lambda: sent.append("old base"))
        self.s.hm[key] = dict(info)
        job.set_result(None)
        await asyncio.sleep(0)
        self.assertEqual(len(sent), 1)

    async def test_a_replacement_photo_restores_only_original_lawn_and_masks(self):
        import surface
        _, key, info, sent, rgb = self.late_photo()
        s = self.s
        original = Path(s.out_dir, info["ter"]).read_bytes()
        layers = [Path(s.out_dir, n).read_bytes() for n in info["layers"]]
        await s._photo_revision(key, info, rgb)
        await asyncio.sleep(0)
        self.assertNotEqual(Path(s.out_dir, info["ter"]).read_bytes(), original)
        rgb[:, :, 1] = 200
        await s._photo_revision(key, info, rgb)
        await asyncio.sleep(0)
        self.assertEqual(Path(s.out_dir, info["ter"]).read_bytes(), original)
        self.assertEqual([Path(s.out_dir, n).read_bytes() for n in info["layers"]], layers)
        self.assertEqual(len(sent), 2)
        self.assertEqual(len(info["_photo_sources"][surface.LAWN]), 64 * 64 // 8)

    async def test_late_forecourt_matches_fresh_paint_and_survives_photo_replacement(self):
        import numpy as np
        import geodesy
        import heightmap
        import surface
        s = self.s
        _, key, info, sent, rgb = self.late_photo()
        frame = s.anchors[1].frame = geodesy.EnuFrame(40., -80.)
        s.layout.block = 64
        s.near_visual = "detail"
        s.gas_stations = True
        s.pads_why, s.pads_changed_at = {key: {"gas station pad"}}, 2.
        s.pads_rebuild, s.base_stale = {key}, set()
        la, lo, _ = frame.enu_to_geodetic(np.array([-4., 4., 4., -4.]), np.array([-4., -4., 4., 4.]), 0.)
        s.block_fuel_pads = lambda *args: [("pump", [(la, lo)])]
        original = surface._read_ter(str(Path(s.out_dir, info["ter"])))[3]
        xs, ys = heightmap.sample_coords(0, 0, 64)
        lat, lon = fast._ef.block_coordinates(xs, ys, frame.origin, frame.rot)
        expected = surface.paint_pads(original, lat, lon, [(la, lo)])
        with mock.patch.object(earthd.staging, "ADAPTIVE", True), mock.patch.object(earthd.snowcovermod, "ON", False):
            await s._photo_revision(key, info, rgb)
            await asyncio.sleep(0)
            self.assertNotIn(key, s.pads_rebuild)
            rgb[:, :, 1] = 200
            await s._photo_revision(key, info, rgb)
            await asyncio.sleep(0)
        self.assertEqual(len(sent), 2)
        actual = surface._read_ter(str(Path(s.out_dir, info["ter"])))[3]
        np.testing.assert_array_equal(actual, expected)
        self.assertEqual(actual[32, 32], surface.ASPHALT)
        self.assertEqual(actual[0, 0], heightmap.TER_HOLE)

    async def test_old_photo_callback_cannot_replace_current_base(self):
        _, key, info, sent, rgb = self.late_photo()
        future = Future()
        future.set_result(("old.jpg", [rgb], 0.1, None))
        self.s._base_later(key, future, expected=dict(info))
        await asyncio.sleep(0)
        self.assertNotIn("base", info)
        self.assertFalse(sent)

    async def test_failed_late_mask_leaves_original_revision_intact(self):
        import surface
        s = self.s
        _, key, info, sent, rgb = self.late_photo()
        original = dict(info)
        files = set(Path(s.out_dir).iterdir())
        with mock.patch.object(surface, "_changed_masks", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                await s._photo_revision(key, info, rgb)
        s.removes_flush()
        self.assertEqual(files, set(Path(s.out_dir).iterdir()))
        self.assertEqual(info, original)
        self.assertFalse(sent)

    async def test_late_photo_loses_to_new_revision_and_swap(self):
        s = self.s
        _, key, info, sent, rgb = self.late_photo()
        old = set(Path(s.out_dir).iterdir())
        job = s._photo_revision(key, info, rgb)
        s.hm[key] = dict(info)
        await job
        await asyncio.sleep(0)
        s.removes_flush()
        self.assertEqual(set(Path(s.out_dir).iterdir()), old)
        s.hm[key] = info
        s.anchors[1].swap_gate = object()
        self.assertIsNone(s._photo_revision(key, info, rgb))
        self.assertEqual(sent, [])

    def test_release_requires_every_delivery_and_cache_retirement(self):
        a, b = self.game(), self.game()
        key = 1, 0, 0
        old, files = self.revision(0)
        new, current = self.revision(1)
        a1, a2, b1 = (c.terrain_msg(key, old)["terrainTicket"] for c in (a, a, b))
        b2 = b.terrain_msg(key, new)["terrainTicket"]
        self.s.retire_terrain(earthd.block_files(old))
        b.dispatch(dict(type="terrain_release", tickets=[a1, a2, b2]))
        a.dispatch(dict(type="terrain_release", tickets=[a1, a1]))
        # Reconnect snapshot drops a delivery lost in flight. The other game's rollback still holds this set.
        self.s.remove_off_loop(self.s.block_files.resume(a.lease.token, []))
        self.s.removes_flush()
        self.assertTrue(all(p.read_bytes() == p.name.encode() for p in files + current))
        b.dispatch(dict(type="terrain_release", tickets=[b1]))
        self.s.removes_flush()
        self.assertFalse(any(p.exists() for p in files))
        self.assertTrue(all(p.exists() for p in current))

    def test_older_game_keeps_same_centre_repaints_until_it_commits_elsewhere(self):
        c = self.game()
        c.terrain_files, c.swap_token, c.pending_block = False, None, SimpleNamespace(cx=128, cy=0)
        key, following = (1, 0, 0), (1, 128, 0)
        old, files = self.revision(0)
        pending, wanted = self.revision(1)
        rebuilt, current = self.revision(2)
        for centre, info in [(key, old), (following, pending), (key, rebuilt), (key, rebuilt)]:
            self.assertNotIn("terrainTicket", c.terrain_msg(centre, info))
        names = [str(p) for p in files]
        self.assertEqual(self.s.block_files.hold_legacy(c.lease.token, key, names),
                         self.s.block_files.hold_legacy(c.lease.token, key, names))
        for info in (old, pending, rebuilt):
            self.s.retire_terrain(earthd.block_files(info))
        c.release_legacy_terrain(key)
        self.s.removes_flush()
        self.assertTrue(all(p.exists() for p in files + wanted + current))
        c.release_legacy_terrain(following)
        self.s.removes_flush()
        self.assertFalse(any(p.exists() for p in files + current))
        self.assertTrue(all(p.exists() for p in wanted))

    def test_superseded_follow_reply_finishing_last_does_not_repin_its_files(self):
        c = self.game()
        c.active, c.swap_token, c.terrain_files = 1, None, False
        self.s.layout.grid = 128
        self.s.layout.block_at = lambda cx, cy: SimpleNamespace(cx=cx, cy=cy)
        c.block = self.s.layout.block_at(0, 0)
        c.pending_block = self.s.layout.block_at(256, 0)
        c.send = lambda msg: None
        current, installed = self.revision(0)
        late, obsolete = self.revision(1)
        next_block, pending = self.revision(2)
        c.terrain_msg((1, 0, 0), current)
        c.commit_terrain(dict(anchorId=1, cx=0, cy=0))
        c._send_terrain_ready(22, (1, 256, 0), next_block)
        c._send_terrain_ready(21, (1, 128, 0), late)
        for rev in (current, late, next_block):
            self.s.retire_terrain(earthd.block_files(rev))
        self.s.removes_flush()
        self.assertFalse(any(p.exists() for p in obsolete))
        self.assertTrue(all(p.exists() for p in installed + pending))

    def test_worker_error_after_publishing_some_files_collects_only_its_revision(self):
        s, key = self.s, (1, 0, 0)
        old, current = self.revision(1)
        self.game().terrain_msg(key, old)
        s.ter_serial = itertools.count(2)
        s.anchor_q = lambda a: 1 / 512
        s.near_visual = "mesh"

        def fail_after_height_and_mask(_job, *args, **kwargs):
            height, ter = args[-2:]
            stem = Path(height).stem
            for name in (height, stem + "_m0.png", ter + ".tmp"):
                Path(s.out_dir, name).write_bytes(b"unfinished")
            future = Future()
            future.set_exception(OSError("partial block"))
            return future

        s.photo_pool = SimpleNamespace(submit=fail_after_height_and_mask)
        anchor = SimpleNamespace(id=1, lat=0, lon=0, hm_zoom=14)
        for _ in range(3):
            with self.assertRaisesRegex(OSError, "partial block"):
                s.make_provisional_follow(anchor, 0, 0)
        s.removes_flush()
        self.assertEqual(set(Path(s.out_dir).iterdir()), set(current))
        self.assertTrue(all(p.read_bytes() == p.name.encode() for p in current))

    def test_first_block_finalization_failure_retires_only_its_revision(self):
        s = self.s
        old, installed = self.revision(1)
        self.game().terrain_msg((1, 0, 0), old)
        s.ter_serial = itertools.count(2)
        s.near_visual, s.dem = "mesh", SimpleNamespace()
        s.anchor_q = lambda a: 1 / 512

        def built(_job, *args, **kw):
            self.assertEqual(kw["ground_at"], (5.0, -7.0))
            height, terrain = args[-2:]
            for name in (height, terrain):
                Path(s.out_dir, name).write_bytes(b"private revision")
            future = Future()
            future.set_result(dict(heightmap=height, ter=terrain))
            return future

        s.photo_pool = SimpleNamespace(submit=built)
        s._finish_heightmap = mock.Mock(side_effect=OSError("finalization failed"))
        anchor = SimpleNamespace(id=1, lat=0, lon=0, hm_zoom=14)
        with mock.patch.object(earthd, "PROVISIONAL_ELSEWHERE", True):
            with self.assertRaisesRegex(OSError, "finalization failed"):
                s.make_provisional(anchor, 0, 0, None, ground_at=(5.0, -7.0))
        s.removes_flush()
        self.assertEqual(set(Path(s.out_dir).iterdir()), set(installed))
        self.assertTrue(all(p.read_bytes() == p.name.encode() for p in installed))

    def test_failed_png_removes_its_own_staging_file(self):
        import numpy as np
        import heightmap
        import staging
        session = Path(self.s.out_dir, "user", "temp", "beamngEarth", "session")
        session.mkdir(parents=True)
        path = str(session / "hm_1_0_0_1.png")
        stage = Path(staging.staging_dir(path))
        with staging.staged_write(path) as active:
            Path(active).write_bytes(b"other writer")

            def fail(_image, tmp, **kwargs):
                Path(tmp).write_bytes(b"partial PNG")
                raise OSError("encode failed")

            with mock.patch.object(heightmap.Image.Image, "save", fail), self.assertRaisesRegex(OSError, "encode failed"):
                heightmap.write_png(path, np.zeros((8, 8)))
            self.assertEqual(list(stage.iterdir()), [Path(active)])
        self.assertEqual(Path(path).read_bytes(), b"other writer")
        self.assertEqual(list(stage.iterdir()), [])

    async def test_repaint_survives_waiter_cancellation_and_keeps_the_visible_revision(self):
        c = self.game()
        key = 1, 0, 0
        old, files = self.revision(0)
        new, current = self.revision(1)
        ticket = c.terrain_msg(key, old)["terrainTicket"]
        self.s.hm = {key: old}
        started, finish = asyncio.Event(), asyncio.Event()

        async def build(*args, **kwargs):
            started.set()
            await finish.wait()
            self.s.retire_terrain(earthd.block_files(self.s.hm[key]))     # (as _hm_done: the old revision stayed cached)
            self.s.hm[key] = new
            return new

        self.s.terrain = build
        producer = asyncio.create_task(self.s.repaint_terrain(None, key))
        waiter = asyncio.shield(producer)
        await started.wait()
        waiter.cancel()
        finish.set()
        await producer
        self.s.removes_flush()
        self.assertTrue(all(p.exists() for p in files + current))
        c.dispatch(dict(type="terrain_release", tickets=[ticket]))
        self.s.removes_flush()
        self.assertFalse(any(p.exists() for p in files))
        self.assertTrue(all(p.exists() for p in current))

    async def test_released_session_folder_survives_a_sharing_violation_then_drains(self):
        s, loop = self.s, asyncio.get_running_loop()
        s.root = s.out_dir
        folder = Path(s.root, "old-session")
        folder.mkdir()
        path = folder / "hm_1_0_0_0.ter"
        path.write_bytes(b"locked")
        s.delete_queue = deque([(str(folder), None)])
        s.claimed_sessions = lambda: set()
        queued = loop.create_future()
        s.queue_delete = queued.set_result
        with mock.patch.object(earthd, "BLOCK_DELETE_RETRY_S", 0), mock.patch.object(earthd.shutil, "rmtree"):
            await asyncio.to_thread(s._delete_pick(loop))
            self.assertEqual(await asyncio.wait_for(queued, 2), [str(folder)])
            self.assertTrue((folder / earthd.SESSION_MARKER).is_file())
        s.delete_queue.append((str(folder), None))
        await asyncio.to_thread(s._delete_pick(loop))
        self.assertFalse(folder.exists())

    async def test_windows_sharing_violation_retries_only_retired_revision(self):
        c = self.game()
        old, files = self.revision(0)
        new, current = self.revision(1)
        ticket = c.terrain_msg((1, 0, 0), old)["terrainTicket"]
        target = str(files[0])
        blocked, removed = asyncio.Event(), asyncio.Event()
        loop, unlink = asyncio.get_running_loop(), os.remove

        def sharing(path):
            if path == target and not blocked.is_set():
                loop.call_soon_threadsafe(blocked.set)
                raise PermissionError(13, "simulated open handle")
            unlink(path)
            if path == target:
                loop.call_soon_threadsafe(removed.set)

        self.s.retire_terrain(earthd.block_files(old))
        with mock.patch.object(earthd, "BLOCK_DELETE_RETRY_S", 0.05), mock.patch.object(os, "remove", sharing):
            c.dispatch(dict(type="terrain_release", tickets=[ticket]))
            await asyncio.wait_for(blocked.wait(), 2)
            self.assertTrue(files[0].exists())
            await asyncio.wait_for(removed.wait(), 3)
            self.s.removes_flush()
        self.assertFalse(any(p.exists() for p in files))
        self.assertTrue(all(p.exists() for p in current))
