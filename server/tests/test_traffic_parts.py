"""Traffic vehicle placement without an installed game or model archives."""
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import ambientstock as stock


class Models:
    def __init__(self):
        self.nodes = {
            'panel': [[-1, -1, 0], [1, 3, 1], [1, -1, 0]],
            'tire': [[-.1, 0, -.33333], [.1, 0, .33333], [0, .2, 0]],
        }
        self.reads = []

    def mesh(self, name):
        self.reads.append(name)
        p = np.asfortranarray(self.nodes[name], dtype=float)
        return [(name, p, np.ones_like(p), np.zeros((len(p), 2)))]


class TrafficParts(unittest.TestCase):
    def setUp(self):
        self.lib = Models()
        self.hubs = {'F': (.75, -1.0625, 0.), 'R': [.75, 1., 0.]}
        self.rows = [('traffic_common_skip', None, ''), ('panel', None, '')]
        for end in 'RF':
            self.rows.extend([('tire', end, '"pos":{"x":-0.01}'), ('tire', end, '"pos":{"x":0.01}')])

    def build(self):
        return stock.assemble(self.rows, self.hubs, [self.lib])

    def test_positions_and_axle_order(self):
        complete, body, wheels, info = self.build()
        self.assertEqual(self.lib.reads, ['panel'] + ['tire'] * 4)
        self.assertEqual(info, dict(width=2., length=4., F=[2.0625, .3333], R=[0., .3333]))
        np.testing.assert_array_equal(body[0][1][0], [1., 2., 0.])
        np.testing.assert_array_equal(body[0][2][0], [-1., -1., 1.])
        self.assertEqual(wheels['F'][0][1][0, 1], 0.)
        self.assertGreater(wheels['F'][0][1][0, 0], 0.)
        self.assertLess(wheels['F'][1][1][0, 0], 0.)
        np.testing.assert_array_equal(complete[1][1][0, 1:], [2.0625, 0.])
        self.assertEqual(complete[3][1][0, 1], 0.)

    def test_rotation_checked_before_read(self):
        self.rows[1] = ('panel', None, '"rot":{"x":1}')
        with self.assertRaisesRegex(ValueError, "unsupported stock rotation panel"):
            self.build()
        self.assertEqual(self.lib.reads, [])
        self.rows[1] = ('panel', None, '"rot":{"z":-180}')
        np.testing.assert_array_equal(self.build()[1][0][2][0], [1., 1., 1.])

    def test_dimensions_and_absent_parts(self):
        self.lib.nodes['tire'][1][2] = 1.
        with self.assertRaisesRegex(ValueError, "wheel geometry out of range"):
            self.build()
        self.lib.nodes['panel'][1][2] = 4.
        with self.assertRaisesRegex(ValueError, "implausible dimensions"):
            self.build()
        with self.assertRaisesRegex(ValueError, "incomplete body"):
            stock.assemble([], {}, [])

    def test_material_precedence(self):
        self.assertEqual(stock.material('traffic_paint', {'traffic_paint'}), 'bne_auto_body')
        self.assertEqual(stock.material('tailbeam', {'tailbeam'}), 'tailbeam')
        self.assertEqual(stock.material('tailbeam', set()), 'bne_auto_tail')
        self.assertEqual(stock.material('左_headlight', set()), 'bne_auto_white')
        self.assertEqual(stock.material('BEAM', set()), 'bne_auto_trim')
