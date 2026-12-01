"""Road tile failure backoff (tq188, roads.fail_retry_s): a road tile whose build failed waits TILE_RETRY_S doubled per
failure in a row, capped at TILE_RETRY_NET_MAX_S for network trouble and TILE_RETRY_BUG_MAX_S for any other exception
(a tile failing on a bug was rebuilt every 3 s forever, holding a road process; 6 of 320 player report logs, 2026-11).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import roads  # noqa: E402


class FailRetryTest(unittest.TestCase):
    def test_first_failure_keeps_the_short_wait(self):
        self.assertEqual(roads.fail_retry_s(1, ValueError("x")), roads.TILE_RETRY_S)
        self.assertEqual(roads.fail_retry_s(1, OSError("x")), roads.TILE_RETRY_S)
        self.assertEqual(roads.fail_retry_s(0, ValueError("x")), roads.TILE_RETRY_S)

    def test_doubles_then_caps(self):
        waits = [roads.fail_retry_s(n, IndexError("x")) for n in range(1, 12)]
        self.assertEqual(waits[:4], [3.0, 6.0, 12.0, 24.0])
        self.assertTrue(all(b >= a for a, b in zip(waits, waits[1:])))
        self.assertEqual(waits[-1], roads.TILE_RETRY_BUG_MAX_S)
        self.assertEqual(roads.fail_retry_s(10 ** 6, IndexError("x")), roads.TILE_RETRY_BUG_MAX_S)

    def test_network_trouble_caps_lower(self):
        self.assertEqual(roads.fail_retry_s(50, TimeoutError()), roads.TILE_RETRY_NET_MAX_S)
        self.assertEqual(roads.fail_retry_s(50, ConnectionResetError()), roads.TILE_RETRY_NET_MAX_S)
        self.assertLess(roads.TILE_RETRY_NET_MAX_S, roads.TILE_RETRY_BUG_MAX_S)

    def test_both_trackers_use_it(self):
        src = Path(roads.__file__).read_text(encoding="utf-8")
        self.assertEqual(src.count("+ fail_retry_s(fails, e)"), 2)


if __name__ == "__main__":
    unittest.main()
