"""The junction tour's set (#224): the mod's tour.lua asks {"type": "junctions"}, earthd answers junctions_result with
the eval junctions (server/evals/junctions.json), or why not."""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import earthd  # noqa: E402


def ask():
    sent = []
    earthd.Connection.junctions(types.SimpleNamespace(send=sent.append))
    return sent


class JunctionsRequestTest(unittest.TestCase):
    def test_the_eval_set_is_sent(self):
        sent = ask()
        with open(os.path.join(os.path.dirname(earthd.__file__), "evals", "junctions.json"), encoding="utf-8") as fh:
            want = json.load(fh)
        self.assertEqual(sent, [{"type": "junctions_result", "set": want}])
        self.assertTrue(want["junctions"], "the set the tour drives has junctions")

    def test_no_set_says_why(self):
        with tempfile.TemporaryDirectory() as d:
            for name, data in (("missing.json", None), ("broken.json", "{")):
                path = os.path.join(d, name)
                if data is not None:
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(data)
                with mock.patch.object(earthd, "JUNCTIONS_SET", path):
                    sent = ask()
                self.assertEqual(len(sent), 1)
                self.assertEqual(sent[0]["type"], "junctions_result")
                self.assertNotIn("set", sent[0])
                self.assertIn(name, sent[0]["error"])


if __name__ == "__main__":
    unittest.main()
