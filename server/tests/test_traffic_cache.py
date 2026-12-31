"""Traffic cache rules at the public readers, with no installed game."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import ambientagent
import ambientstock as stock


class TrafficCache(unittest.TestCase):
    def test_stamp_and_limits(self):
        for module, prefix, limit in (
            (stock, stock.PREFIX, 1_000_000_000),
            (ambientagent, 'vehicles/agent_traffic_x/', 1_500_000_000),
        ):
            name = prefix + 'é.dae'
            entries = [(name, limit - 2, 0), (name, 1, 8), (name, 1, 5)]
            rows = [SimpleNamespace(filename=f, file_size=n, CRC=c) for f, n, c in entries]
            rows.append(SimpleNamespace(filename=name + '.bak', file_size=limit, CRC=0))
            with tempfile.TemporaryDirectory() as tmp, patch.object(zipfile, 'ZipFile') as reader:
                reader.return_value.__enter__.return_value.infolist.return_value = rows
                with patch.object(stock, 'sha', side_effect=RuntimeError('stamp')) as sha:
                    with self.assertRaisesRegex(RuntimeError, 'stamp'):
                        module.generate(None, Path(tmp), self.fail)
                    self.assertEqual(json.loads(sha.call_args.args[0])[-1], list(map(list, sorted(entries))))
                rows.append(rows[1])
                with self.assertRaisesRegex(ValueError, 'archive'):
                    module.generate(None, Path(tmp), self.fail)

    def test_cache_order_and_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / 'fleet.json'
            files = {}
            for key in ('car', 'van'):
                for suffix in ('', '_body', '_F', '_R'):
                    name = key + suffix + '.cdae'
                    (root / name).write_bytes(name.encode())
                    files[name] = hashlib.sha256(name.encode()).hexdigest()
            marker.write_text(json.dumps(dict(stamp='s', cars={'van': {}, 'car': {}}, files=files)))
            keys = ('car', 'van')
            with patch.object(stock, 'sha', wraps=stock.sha) as sha:
                self.assertTrue(stock.intact(root, marker, 's', keys))
                self.assertEqual([c.args[0].decode() for c in sha.call_args_list], list(files))
            self.assertFalse(stock.intact(root, marker, 's', keys[:1]))
            self.assertFalse(stock.intact(root, marker, 'old', keys))
            (root / 'van_R.cdae').write_bytes(b'bad')
            self.assertFalse(stock.intact(root, marker, 's', keys))

    def test_interrupted_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = dict(files={}, cars={})
            info = {}
            with patch.object(stock, 'encode', side_effect=[(b'whole', [9, 3, 2]), OSError('full')]) as encode:
                with self.assertRaisesRegex(OSError, 'full'):
                    stock.write_car(root, manifest, 'car', set(), [('a', range(5)), ('b', range(4))],
                                    [], dict(F=[], R=[]), info)
            self.assertEqual(encode.call_args.args[2:], ('car_body', (None, .105, .26)))
            self.assertEqual(info, dict(sourceTriangles=2, triangles=[9, 3, 2]))
            self.assertEqual(manifest, dict(files={'car.cdae': hashlib.sha256(b'whole').hexdigest()}, cars={}))
            self.assertEqual((root / 'car.cdae').read_bytes(), b'whole')
