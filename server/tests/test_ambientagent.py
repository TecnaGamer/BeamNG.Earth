"""Optional local Agent Traffic integration. No assets are included in tests."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import ambientagent as agent
import ambientstock as stock


class AgentTraffic(unittest.TestCase):
    def test_unavailable_and_disabled(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            cache = home/agent.CACHE
            cache.mkdir(parents=True)
            marker = cache/'fleet.json'
            marker.write_bytes(b'{}')
            self.assertEqual(agent.prepare(home), 'unavailable')
            self.assertFalse(marker.exists())
            archive = home/'mods/repo/agent_traffic_mod.zip'
            archive.parent.mkdir(parents=True)
            archive.write_bytes(b'not opened')
            (home/'mods/db.json').write_bytes(b'{"mods":{"agent_traffic_mod":{"active":false}}}')
            marker.write_bytes(b'{}')
            self.assertEqual(agent.prepare(home), 'disabled')
            self.assertFalse(marker.exists())
            self.assertEqual(archive.read_bytes(), b'not opened')

    def test_a_broken_model_drops_only_its_car(self):
        """A model's index offset over 64 bits raises OverflowError at the native call (PR #2510's review)."""
        keys = [k for group in agent.GROUPS.values() for k in group]
        native = stock._traffic_fast()._ef

        def car(_z, _group, key):
            if key == keys[1]:
                faces, _ = native.traffic_faces(1, 3, [('VERTEX', True)], None)
                faces.gather(np.zeros((3, 1), np.int32), 3, (-2**70, np.zeros((1, 3))))
            return ()

        import numpy as np
        import modtextures
        modtextures.native()
        with tempfile.TemporaryDirectory() as folder:
            root, said = Path(folder), []
            archive = root/'mod.zip'
            with zipfile.ZipFile(archive, 'w'):
                pass
            with patch.object(agent, 'car', car), \
                    patch.object(stock, 'write_car', lambda _root, manifest, key: manifest['cars'].update({key: {}})):
                self.assertEqual(agent.generate(archive, root, said.append), 'built')
            self.assertEqual(set(json.loads((root/'fleet.json').read_bytes())['cars']), set(keys)-{keys[1]})
            self.assertEqual(sum('skipped' in line for line in said), 1)

    @unittest.skipUnless(os.environ.get('AGENT_TRAFFIC_ZIP'), 'optional local Agent Traffic archive')
    def test_installed_models(self):
        import modtextures
        modtextures.native()
        import cdae
        import numpy as np
        archive = Path(os.environ['AGENT_TRAFFIC_ZIP'])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(agent.generate(archive, root, print), 'built')
            manifest = json.loads((root/'fleet.json').read_bytes())
            expected = {k:'agent_traffic_'+group for group,keys in agent.GROUPS.items() for k in keys}
            self.assertEqual(set(manifest['cars']), set(expected))
            self.assertEqual(len(manifest['files']), 4*len(expected))
            for key,info in manifest['cars'].items():
                self.assertEqual(info['model'], expected[key])
                self.assertTrue(info['F'][0]>0>info['R'][0])
                near,mid,far=info['triangles']
                self.assertTrue(near>mid>far>0)
                self.assertEqual(info['sourceTriangles'], near)
            for name in manifest['files']:
                data = cdae.decode((root/name).read_bytes())
                for mesh in data['meshes']:
                    if mesh['type']!=4:
                        arrays = cdae.mesh_arrays(mesh)
                        self.assertLess(arrays['indices'].max(),len(arrays['verts']))
                        self.assertTrue(all(np.isfinite(a).all() for a in arrays.values()))
            self.assertEqual(agent.generate(archive, root, print), 'cached')
            with patch.object(agent,'RECIPE',agent.RECIPE+1), patch.object(agent,'car',side_effect=RuntimeError('rebuild')):
                with self.assertRaisesRegex(RuntimeError, 'rebuild'):
                    agent.generate(archive, root, print)
            self.assertFalse((root/'fleet.json').exists())


if __name__ == '__main__':
    unittest.main()
