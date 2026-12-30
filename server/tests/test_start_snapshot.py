"""Start destination reads are lazy, bounded and from one level selection."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import startplace  # noqa: E402


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        settings = self.root / "settings"
        (settings / "cloud").mkdir(parents=True)
        self.game = settings / "cloud" / "game-state.json"
        self.places = settings / "beamngEarth_places.json"
        self.last = settings / "beamngEarth_lastpos.json"

    def choose(self, name):
        self.game.write_text(json.dumps({"levels": {"beamng_earth": {"defaultSpawnPointName": name}}}))

    def test_random_is_decided_by_one_snapshot(self):
        self.choose("bne_random")
        read = startplace._read

        def switch(*args):
            data = read(*args)
            self.choose("spawn_default")
            return data

        with patch.object(startplace, "_read", side_effect=switch) as reader:
            self.assertIsNone(startplace.preload_point(self.root))
            self.assertEqual(reader.call_count, 1)
        self.assertEqual(startplace.preload_point(self.root)[:2], startplace.DEFAULT)

    def test_missed_pick_keeps_recent_but_checks_last_first(self):
        self.choose("bne_place_42")
        self.places.write_text('{"places":[],"recent":[{"lat":9,"lon":7}]}')
        self.last.write_text('{"lat":1,"lon":2}')
        self.assertEqual(startplace.start_point(self.root)[:2], (1, 2))
        self.last.write_text('{"lat":91,"lon":2}')
        with patch.object(startplace, "_read", wraps=startplace._read) as read:
            self.assertEqual(startplace.start_point(self.root)[:2], (9, 7))
            self.assertEqual([c.args[1] for c in read.call_args_list],
                             [startplace.GAME_STATE, startplace.PLACES, startplace.LASTPOS])

    def test_normal_start_avoids_places(self):
        self.last.write_text('{"lat":3,"lon":4,"noise":NaN}')
        with patch.object(startplace, "_read", wraps=startplace._read) as read:
            self.assertEqual(startplace.preload_point(self.root)[:2], (3, 4))
            self.assertEqual([c.args[1] for c in read.call_args_list], [startplace.GAME_STATE, startplace.LASTPOS])

    def test_byte_limit_includes_the_boundary(self):
        self.last.write_bytes(b'{"lat":90,"lon":-180}'.ljust(startplace.MAX_BYTES))
        self.assertEqual(startplace.start_point(self.root)[:2], (90, -180))
        with self.last.open("ab") as f:
            f.write(b" ")
        self.assertIsNone(startplace.start_point(self.root))
