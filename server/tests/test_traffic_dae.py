"""Indexed geometry through the real ZIP and model reader, without game assets."""
import io
from pathlib import Path
import sys
import unittest
import zipfile

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import ambientstock as stock


MODEL = """<COLLADA xmlns="urn:example">
<asset><up_axis>Z_UP</up_axis></asset>
<library_visual_scenes><node name="hood">
<matrix>1 0 0 5 0 1 0 0 0 0 1 0 0 0 0 1</matrix>
<instance_geometry url="#g"><instance_material symbol="a" target="#m"/></instance_geometry>
</node></library_visual_scenes>
<material id="m" name="paint"/>
<geometry id="g"><mesh>
<source id="p"><float_array>1 0 0 2 0 0 3 0 0 4 0 0</float_array><accessor stride="3"/></source>
<source id="t"><float_array>-0 10 9 1 11 9 2 12 9 3 13 9</float_array><accessor stride="3"/></source>
<vertices id="v"><input source="#p"/></vertices>
<polylist count="1" material="a">
<input semantic="VERTEX" source="#v" offset="1"/>
<input semantic="TEXCOORD" source="#unused" offset="1" set="1"/>
<input semantic="TEXCOORD" source="#t" offset="0"/>
<input semantic="TEXCOORD" source="#unused" offset="1"/>
<vcount>4</vcount><p>0 3 1 2 2 1 3 -4</p>
</polylist></mesh></geometry></COLLADA>"""


def read_model(xml):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as z:
        z.writestr(stock.PREFIX + 'traffic_mock.dae', xml)
    with zipfile.ZipFile(stream) as z:
        return stock.Library(z, 'mock').mesh('hood')


class TrafficFaces(unittest.TestCase):
    def test_fan_and_primary_uv(self):
        ((name, xyz, normals, uv),) = read_model(MODEL)
        self.assertEqual(name, 'paint')
        np.testing.assert_array_equal(xyz[:, 0], [9, 8, 7, 9, 7, 6])
        np.testing.assert_array_equal(normals, np.zeros((6, 3)))
        expected = np.array([[-0., 10], [1, 11], [2, 12], [-0., 10], [2, 12], [3, 13]])
        self.assertEqual(uv.shape, expected.shape)
        self.assertEqual(uv.tobytes(), expected.tobytes())

    def test_bad_counts(self):
        with self.assertRaisesRegex(ValueError, '^invalid polygon counts$'):
            read_model(MODEL.replace('>4</vcount>', '>65</vcount>'))
        with self.assertRaisesRegex(ValueError, '^invalid triangle count$'):
            read_model(MODEL.replace('polylist', 'triangles'))

    def test_position_before_material_and_uv(self):
        xml = MODEL.replace('material="a"', 'material="missing"')
        with self.assertRaisesRegex(IndexError, '^index -5 is out of bounds for axis 0 with size 4$'):
            read_model(xml.replace('0 3 1 2', '4 -5 1 2'))
        with self.assertRaises(KeyError):
            read_model(xml.replace('0 3 1 2', '4 3 1 2'))
