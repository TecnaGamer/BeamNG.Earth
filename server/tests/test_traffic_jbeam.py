"""Traffic configuration and visibility through the real ZIP readers."""
import io
import json
from pathlib import Path
import sys
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import ambientagent
import ambientstock


def archive(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as out:
        for path, text in files:
            out.writestr(path, text)
    return zipfile.ZipFile(buf)


class TrafficDefinitions(unittest.TestCase):
    def test_stock_definition_order(self):
        prefix = ambientstock.PREFIX
        with archive([
            (prefix + 'z.jbeam', '"simple_traffic_左":{new// tail\n}'),
            (prefix + 'a.jbeam', '"simple_traffic_左":{old}\n"simple_traffic"/*x*/:\n{base}'),
            ('outside.jbeam', '"simple_traffic":{wrong}'),
        ]) as z:
            self.assertEqual(list(ambientstock.parts(z).items()),
                             [('simple_traffic_左', 'new\n}'), ('simple_traffic', 'base}')])

    def select(self, empty=False, missing=False):
        parts = {'agent_traffic_a_model': 'van_main',
                 'agent_traffic_a_wheels_R': 'van_wheel',
                 'agent_traffic_a_wheels_F': 'absent' if missing else 'van_wheel',
                 'van_licenseplate': 'van_trim'}
        if empty:
            parts['van_door'] = ''
        config = json.dumps(dict(model='agent_traffic_a', parts=parts))
        model = """
        "van_main":{
          ["van_door", "van_trim"],
          ["agent_traffic_a_suspension_F", {"nodeOffset":{"y":-1}}],
          ["agent_traffic_a_suspension_R", {"nodeOffset":{"y":1}}],
          "flexbodies":[
            ["van_cab", []],
            ["van_cab_damaged", []],
            ["other_cab", []]
          ]
        },
        "van_trim":{
          "flexbodies":[
            ["van_door", []]
          ]
        },
        "van_wheel_parked":{
          "flexbodies":[
            ["van_wheel", []]
          ]
        }"""
        with archive([('a/van/car.jbeam', model), ('a/van_base.pc', config)]) as z:
            return ambientagent.selection(z, 'a/', 'agent_traffic_a', 'van_base')

    def test_parked_axles_and_explicit_empty(self):
        for empty in (False, True):
            rows, hubs = self.select(empty)
            expected = [('van_cab', None), ('van_wheel', 'R'), ('van_wheel', 'F')]
            if not empty:
                expected.append(('van_door', None))
            self.assertEqual([(name, axle) for name, axle, _ in rows], expected)
            self.assertEqual(hubs['F'], [0, -1, 0])
            self.assertEqual(rows[1][2], '            ["van_wheel", []]')

    def test_missing_parked_axle(self):
        with self.assertRaisesRegex(ValueError, '^missing static wheels$'):
            self.select(missing=True)
