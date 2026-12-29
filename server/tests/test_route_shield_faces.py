"""The route shields' drawn parts: the round outline, the lettering's quotes and dashes, and undamaged notices."""
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import exitsigns

SHIELDS = Path(__file__).resolve().parents[1] / 'data' / 'shields'


class ShieldFacesTest(unittest.TestCase):
    def test_a_state_without_a_drawn_marker_gets_the_round_outline(self):
        mesh = exitsigns.Mesh((0., 0., 0.))
        mesh.centre, mesh.face, mesh.right = np.zeros(3), np.array([1., 0., 0.]), np.array([0., 1., 0.])
        mesh.route_shield(dict(kind='state', state='', number='7', qualifier='', y=0., bottom=1., width=1., height=1.))
        self.assertTrue(mesh.t)

    def test_curly_quotes_dashes_and_ellipsis_become_plain_letters(self):
        self.assertEqual(exitsigns._text('O\u2019Hare \u2013 \u2018A\u2019 \u2014 B\u2026'),
                         exitsigns._text("O'Hare - 'A' - B..."))
        self.assertNotIn('?', exitsigns._text('O\u2019Hare \u2013 B'))

    def test_the_notices_are_whole_utf8(self):
        root = SHIELDS.parents[2]
        for path in (SHIELDS / 'NOTICE.md', root / 'CREDITS.md', root / 'docs' / 'nationwide-highway-shields.md',
                     root / 'server' / 'exitsigns.py'):
            text = path.read_text(encoding='utf-8')
            for bad in ('\u00e2\u20ac', '\u00c2\u00a9', '\ufffd', '**? '):
                self.assertNotIn(bad, text, path.name)


if __name__ == '__main__':
    unittest.main()
