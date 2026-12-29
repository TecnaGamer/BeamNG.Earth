"""Protocol fields and callbacks which the native host now consumes directly."""
import json
from pathlib import Path
import re
import sys
import unittest

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))
import earthd  # noqa: E402


class NativeFieldsTest(unittest.TestCase):
    def test_host_reads_are_in_table(self):
        host = SERVER.parent / "native/earthfast/src/host"
        handshake = (host / "worldhello.rs").read_text(encoding="utf-8")
        tickets = (host / "blockfiles.rs").read_text(encoding="utf-8")
        reads = set(re.findall(r'(?:version|f\.(?:flag|exact_one|matches))\("(\w+)"', handshake))
        reads.update(re.findall(r'\.get_item\("(\w+)"', tickets))
        self.assertLessEqual({"swapGen", "trafficVisuals", "roadPatch", "tickets", "terrainHeld"}, reads)
        table = json.loads((SERVER / "protocol_table.json").read_text(encoding="utf-8"))
        fields = {key for name in ("hello", "traffic_visuals", "terrain_release")
                  for key in table["mod_to_server"][name]["fields"]}
        self.assertLessEqual(reads, fields)

    def test_request_arguments_and_scheduling(self):
        c = earthd.Connection.__new__(earthd.Connection)
        c.lease = object()
        events = []
        c.spawn = lambda value: events.append(("spawn", value))
        c.addon_install = lambda *args: ("install", args)
        c.commit_anchor = lambda aid: events.append(("commit", aid))
        c.plants_query = lambda m: ("plants", m)
        c.dispatch({"type": "addon_install", "id": "trees", "consent": 1, "mp": True, "offer": "ab12"})
        c.dispatch({"type": "addon_install", "id": "trees", "consent": True})
        c.dispatch({"type": "commit_anchor", "anchorId": "here"})
        msg = {"type": "plants"}
        c.dispatch(msg)
        # (the offer: the SHA-256 of the file the player approved; without it Addons._approved checks nothing)
        self.assertEqual(events, [("spawn", ("install", ("trees", False, True, "ab12"))),
                                  ("spawn", ("install", ("trees", True, False, None))),
                                  ("commit", "here"), ("spawn", ("plants", msg))])
        self.assertIs(events[-1][1][1], msg)

    def test_the_requests_of_wave_4_reach_their_handlers(self):
        c = earthd.Connection.__new__(earthd.Connection)
        c.lease = object()
        events = []
        c.spawn = events.append
        for name in ("bus_lines", "map_extras", "place_photos"):
            setattr(c, name, lambda m, name=name: (name, m))
            msg = {"type": name, "id": 1}
            c.dispatch(msg)
            self.assertEqual(events.pop(), (name, msg))
            self.assertEqual(events, [])

    def test_unknown_and_closed_requests_do_nothing(self):
        c = earthd.Connection.__new__(earthd.Connection)
        c.lease = object()
        c.spawn = c.on_cache = lambda *args: self.fail("unexpected request")
        for name in ("on_cache", "spawn", "unknown", None, []):
            c.dispatch({"type": name})
        c.closing = True
        c.dispatch({"type": "cache"})
