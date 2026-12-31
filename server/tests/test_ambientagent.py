"""Optional local Agent Traffic integration. No assets are included in tests."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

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
