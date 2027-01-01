"""Traffic offsets through the public model readers, without game data."""
import io
import json
from pathlib import Path
import struct
import sys
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import ambientagent
import ambientstock as stock


class TrafficOffsets(unittest.TestCase):
    def test_first_valid_field_and_default_sign(self):
        row = '"pos":{"nested":{}},"pos":{"x":"$=2.037+0.0","x":8,"z":"$roamerBumperOffset"}'
        values = stock.vector(row, 'pos', -0.)
        self.assertIsInstance(values, list)
        self.assertEqual(struct.pack('ddd', *values), struct.pack('ddd', 2.037, -0., 0.))
        self.assertEqual(stock.vector('"scale":{"y":"２_5.1e-1"}', 'scale', 1.), [1., 2.51, 1.])

    def test_expression_is_data(self):
        with self.assertRaises(ValueError) as caught:
            stock.vector('"rot":{"y":"rear","x":"$=run()"}', 'rot')
        self.assertEqual(str(caught.exception), "could not convert string to float: '$=run()'")

    def test_stock_last_adjustment_and_partial_pair(self):
        text = """
            "$suspFHubOffsetX":9, "$suspFHubOffsetZ":.1,
            "simple_traffic_suspension_F_s", "nodeMove":{"x":1,"y":-2},
            "$suspFHubOffsetX":-.25,
            "simple_traffic_suspension_R_s", "nodeMove":{"y":2},
            "$suspRHubOffsetX":.5, "$suspRHubOffsetZ":1e2,
            "flexbodies":[
              ["traffic_body", []]
            ]
        """
        db = {'car': text, 'trim': '"simple_traffic_suspension_F_s", "$suspFHubOffsetX":0'}
        config = json.dumps({'parts': {'simple_traffic_model': 'car', 'extra': 'trim'}})
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            for name in ('van.pc', 'van_parked.pc'):
                z.writestr(stock.PREFIX + name, config)
        with zipfile.ZipFile(buf) as z:
            rows, hubs = stock.selected(z, db, 'van')
        self.assertEqual(rows[0][0], 'traffic_body')
        self.assertEqual(hubs, {'F': (.75, -2., .1), 'R': (.5, 2., 1.)})
        self.assertIsInstance(hubs['F'], tuple)

    def test_agent_front_error_precedes_missing_rear(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr('a/van_base.pc', '{"model":"agent_traffic_a","parts":{"agent_traffic_a_model":"van_base"}}')
            z.writestr('a/van/test.jbeam', '"van_base":{\n"agent_traffic_a_suspension_F",'
                       '"nodeOffset":{"z":"bad_front"}\n}')
        with zipfile.ZipFile(buf) as z, self.assertRaisesRegex(ValueError, 'bad_front'):
            ambientagent.selection(z, 'a/', 'agent_traffic_a', 'van_base')
