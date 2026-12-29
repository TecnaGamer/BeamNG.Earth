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
        c.dispatch({"type": "addon_install", "id": "trees", "consent": 1, "mp": True})
        c.dispatch({"type": "commit_anchor", "anchorId": "here"})
        msg = {"type": "plants"}
        c.dispatch(msg)
        self.assertEqual(events, [("spawn", ("install", ("trees", False, True, None))),
                                  ("commit", "here"), ("spawn", ("plants", msg))])
        self.assertIs(events[-1][1][1], msg)

    def test_request_offer_and_map_tasks(self):
        c = earthd.Connection.__new__(earthd.Connection)
        c.lease = object()
        events = []
        c.spawn = events.append
        c.addon_install = lambda *args: args
        c.bus_lines = lambda msg: ("bus", msg)
        c.place_photos = lambda msg: ("photos", msg)
        c.dispatch({"type": "addon_install", "id": "trees", "offer": "revision"})
        bus, photos = {"type": "bus_lines"}, {"type": "place_photos"}
        c.dispatch(bus)
        c.dispatch(photos)
        self.assertEqual(events, [("trees", False, False, "revision"), ("bus", bus), ("photos", photos)])
        self.assertIs(events[1][1], bus)
        self.assertIs(events[2][1], photos)

    def test_map_extras_forwards_the_original_message(self):
        c = earthd.Connection.__new__(earthd.Connection)
        c.lease = object()
        events = []
        c.spawn = events.append
        c.map_extras = lambda msg: msg
        msg = {"type": "map_extras", "what": "border", "zoom": 13}
        c.dispatch(msg)
        self.assertEqual(len(events), 1)
        self.assertIs(events[0], msg)

    def test_unknown_and_closed_requests_do_nothing(self):
        c = earthd.Connection.__new__(earthd.Connection)
        c.lease = object()
        c.spawn = c.on_cache = lambda *args: self.fail("unexpected request")
        for name in ("on_cache", "spawn", "unknown", None, []):
            c.dispatch({"type": name})
        c.closing = True
        c.dispatch({"type": "cache"})
