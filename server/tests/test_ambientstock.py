"""Offline fixtures. Set BEAMNG_DIR to exercise the installed game archive too."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))     # (fast)
sys.path.insert(0, str(ROOT))
import ambientstock as stock


class StockVehicles(unittest.TestCase):
    def test_painted_panels(self):
        import numpy as np
        # Two sheets a centimetre apart can land in the same spatial cell.
        upper=np.array([[0.,0.,.01],[1.,0.,.01],[0.,1.,.01]])
        xyz=np.vstack((upper,upper-[0.,0.,.01]))
        normals=np.tile([0.,0.,1.],(6,1))
        uv=np.tile([[0.,0.],[1.,0.],[0.,1.]],(2,1))
        mesh=stock.detail([('traffic_paint',xyz,normals,uv)],['bne_auto_body'],None,set())
        np.testing.assert_allclose(mesh['positions'][mesh['tris'].ravel()],xyz)
        np.testing.assert_allclose(mesh['uvs'][mesh['tris'].ravel()],uv)
        self.assertEqual(len(mesh['positions']),6)

    def test_literal_only(self):
        self.assertEqual(stock.vector('{"pos":{"y":"$=2.037+0.0"}}', 'pos'), [0.,2.037,0.])
        with self.assertRaises(ValueError):
            stock.vector('{"pos":{"y":"$=arbitrary()"}}','pos')

    def test_config_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            with zipfile.ZipFile(Path(folder)/'sample.zip','w') as z:
                for ext in ('','_parked'):
                    z.writestr(stock.PREFIX+'sample'+ext+'.pc',json.dumps({'parts':{
                        'simple_traffic_model':'simple_traffic_car',
                        'simple_traffic_wheels_F':'simple_traffic_wheel'+ext}}))
                z.writestr(stock.PREFIX+'sample.jbeam','''
"simple_traffic_car":{
"simple_traffic_suspension_F_a", {"nodeMove":{"y":-1.3},"variables":{"$suspFHubOffsetX":0.3,"$suspFHubOffsetZ":0.31}}
"simple_traffic_suspension_R_a", {"nodeMove":{"y":1.4},"variables":{"$suspRHubOffsetX":0.4,"$suspRHubOffsetZ":0.32}}
"flexbodies":[
["traffic_body",["body"]],
["traffic_body_dmg",["body"]],
]},
"simple_traffic_unused":{
"flexbodies":[
["traffic_wrong_trim",["body"]],
]},
"simple_traffic_wheel_parked":{
"flexbodies":[
["traffic_wheel",["wheel"]],
]}
''')
                rows,hubs=stock.selected(z,stock.parts(z),'sample')
                self.assertEqual([r[0] for r in rows],['traffic_body','traffic_wheel'])
                self.assertEqual(hubs['F'],(.3,-1.3,.31))
                self.assertEqual(hubs['R'],(.4,1.4,.32))

    def test_corrupt_manifest_and_missing_game(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder)/stock.CACHE
            cache.mkdir(parents=True)
            marker = cache/'fleet.json'
            marker.write_bytes(b'{')
            self.assertFalse(stock.intact(cache,marker,'stamp'))
            with patch.dict(os.environ,{'BEAMNG_DIR':''}):
                self.assertEqual(stock.prepare(None,folder,lambda _:None),'unavailable')
            self.assertFalse(marker.exists())

    @unittest.skipUnless(os.environ.get('BEAMNG_DIR'), 'optional local game archive')
    def test_installed_vehicle_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            location=os.environ['BEAMNG_DIR']
            cache=Path(folder)/stock.CACHE
            self.assertEqual(stock.prepare(location,folder),'built')
            manifest=json.loads((cache/'fleet.json').read_bytes())
            self.assertEqual(set(stock.CARS),set(manifest['cars']))
            self.assertEqual(len(manifest['files']),len(stock.CARS)*4)
            import numpy as np
            import cdae
            for name in manifest['files']:
                content=cdae.decode((cache/name).read_bytes())
                if name[:-5] in manifest['cars']:
                    count=content['details'][0]
                    levels=[sum(m['indices'][0]//3 for m in content['meshes'][i::count] if m['type']!=4)
                            for i in range(count)]
                    self.assertEqual(levels,manifest['cars'][name[:-5]]['triangles'])
                for mesh in content['meshes']:
                    if mesh['type']==4:
                        continue  # Empty detail slot when the near mesh spans two index buffers.
                    arrays=cdae.mesh_arrays(mesh)
                    self.assertLess(arrays['indices'].max(),len(arrays['verts']))
                    self.assertTrue(all(np.isfinite(v).all() for v in arrays.values()))
            for data in manifest['cars'].values():
                near,middle,far=data['triangles']
                self.assertEqual(data['sourceTriangles'],near)
                self.assertTrue(near>middle>far>0)
            self.assertEqual(stock.prepare(location,folder),'cached')
            (cache/(stock.CARS[0]+'.cdae')).write_bytes(b'broken')
            self.assertFalse(stock.intact(cache,cache/'fleet.json',manifest['stamp']))


if __name__ == '__main__':
    unittest.main()
