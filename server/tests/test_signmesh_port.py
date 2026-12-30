"""The highway signs' meshes against the Python they replaced, bit for bit: panels, posts and gantries (guidemesh.rs, PR
#2416), lettering and shield faces (guideink.rs, #2417), roadside route markers and their places (routemarker.rs, #2418)."""
import math
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import exitsigns  # noqa: E402
import highwayroutes  # noqa: E402
import milemarkers  # noqa: E402
import routemarkers  # noqa: E402
import signroads  # noqa: E402
import throughsigns  # noqa: E402
import test_sign_layout  # noqa: E402
import test_signplacement_port as placement  # noqa: E402
from highwaysigns_reference import old  # noqa: E402
from portcompare import answer, bits  # noqa: E402

TEXTS = ('EXIT 72', 'Grand Rapids', '', ' ', 'W' * 40, '1/2 MILE', '\u00cele-Perrot', 'Stra\u00dfe', '\u6771\u4eac', 'a\u2013b\u2014c\u2026',
         '\u2019\u2018', '\ufb01n \u00bd', 'e\u0301', '\ud800x', '\U0001f600', 'tab\tnew\n', 72, None)
NETWORKS = sorted(highwayroutes.registry()['networks'])


def face(mesh, angle, centre):
    travel = np.array([math.cos(angle), math.sin(angle)])
    mesh.centre = np.array(centre)
    mesh.face, mesh.right = np.r_[-travel, 0.], np.array([travel[1], -travel[0], 0.])
    return mesh


class SignMeshPortTest(unittest.TestCase):
    def drawn(self, module, draw, what, origin=(3.3, -7.1, 250.)):
        """The same drawing with the old and the new Mesh of module."""
        meshes = []
        for m in (old(module.__name__), module):
            mesh = m.Mesh(origin)
            draw(mesh)
            meshes.append(answer(mesh.result))
        self.assertEqual(meshes[1], meshes[0], what)
        self.assertNotEqual(meshes[0][0], 'raised', what)
        return meshes[0]

    def test_solids(self):
        rng = np.random.default_rng(2416)
        for case in range(400):
            angle, centre = float(rng.choice((0., math.pi / 2, rng.uniform(0., 7.)))), rng.uniform(-900., 900., 3)
            w, b, h = rng.uniform(.2, 9., 3).tolist()
            r, d, o = rng.uniform(.01, .1, 3).tolist()
            points = [tuple(p) for p in rng.uniform(-3., 3., (4, 3)).tolist()]
            back = bool(case % 2)

            def draw(mesh):
                face(mesh, angle, centre)
                mesh.quad(points, 1)
                mesh.quad(points, 2, [(0., 0.), (1., 0.), (1., 1.), (0., 1.)])
                mesh.triangle(points[:3], 6)
                mesh.box((-w, -.1, b), (w, .1, b + h), 2)
                mesh.rectangle(w, b, h, d, 1, o)
                mesh.rounded(w, b, h, r, d, 3, back=back, front=case % 3 > 0, offset=o)
                mesh.rounded_panel(w, b, h, 0, o)
                mesh.arrow(o, b, back, w)
            self.drawn(exitsigns, draw, case)
            self.assertEqual(bits(exitsigns.Mesh.outline(w, b, h, r, o)), bits(old('exitsigns').Mesh.outline(w, b, h, r, o)))

            def bars(mesh):
                face(mesh, angle, centre)
                mesh.bar(np.array(points[0]), np.array(points[1]))
                mesh.bar(np.array(points[2]), np.array(points[3]), d)
                mesh.up_arrow(o, b)
            self.drawn(throughsigns, bars, case)

    def test_text(self):
        for value in TEXTS:
            for name in ('_text', 'text_width', 'guide_width'):
                args = (value,) if name == '_text' else (value, .37)
                self.assertEqual(answer(getattr(exitsigns, name), *args), answer(getattr(old('exitsigns'), name), *args), (name, value))
            for width in (.3, 50.):
                def draw(mesh):
                    face(mesh, .7, (1., 2., 3.))
                    mesh.box((0., 0., 0.), (1., 1., 1.), 2)
                    mesh.text(value, .1, 2., .3, width)
                    mesh.guide_text(value, -.1, 2., .3, width)
                    mesh.guide_text(value, -.1, 2., .3, width, black=True)
                self.drawn(exitsigns, draw, (value, width))

    def test_gantries_and_roadside_panels(self):
        rng, seen = np.random.default_rng(2417), 0
        for case in range(25):
            objects, rows, chunks, elev = placement.scene(rng)
            roadside, gantries = placement.lay_out(old, objects, rows, chunks, elev, test_sign_layout.BOX)
            for sign in gantries:
                self.drawn(throughsigns, lambda mesh: mesh.overhead(sign), (case, sign['id']))
            for sign in roadside:
                self.drawn(exitsigns, lambda mesh: mesh.panel(sign), (case, sign['id']))
            seen += len(gantries) and len(roadside)
        self.assertGreater(seen, 10)

    def test_mile_markers(self):
        for route in ('65', '7', '264'):
            for mile in (0., 9.95, 12.3, 191.7):
                for both in (False, True):
                    sign = dict(style='ky_blue', centre=(5., 6., 7.), travel=(.6, .8), bottom=8., width=.61, height=2.44,
                                mile=mile, route=route, double_sided=both)
                    self.drawn(milemarkers, lambda mesh: mesh.panel(sign), sign)

    def routes(self, rng, most=4):
        was, out = old('highwayroutes'), []
        for _ in range(int(rng.integers(1, most))):
            route = was.Route(str(rng.choice(NETWORKS)), str(rng.choice(('1', '80', '375', '1234'))),
                              str(rng.choice(('', '', 'BUSINESS', 'ALTERNATE', 'TRUCK'))))
            out.append(was.panel(route, str(rng.choice(('', 'NORTH', 'WEST')))))
        return out

    def test_route_panels(self):
        rng = np.random.default_rng(2418)
        for case in range(300):
            sign = dict(bottom=2.1, routes=self.routes(rng))
            for name in ('panel_layout', 'dimensions'):
                self.assertEqual(answer(getattr(routemarkers, name), sign), answer(getattr(old('routemarkers'), name), sign))
            self.drawn(routemarkers, lambda mesh: face(mesh, case * .1, (4., 5., 6.)).route_panel(sign), sign)

    def test_route_marker_places(self):
        rng, placed, cases = np.random.default_rng(24181), 0, 600
        for case in range(cases):
            sides = ((), (1,), (-1, 1))[case % 3]
            bend = float(rng.choice((0., 20.)))
            rows = [('osm:w100:0', signroads.Spec(10., 'primary', bool(case % 2), 1, False, 50, 1.5, sides),
                     np.array([[-300., 0., 0.], [0., 0., 0.], [300., bend, 0.]]), 10.)]
            for k in range(int(rng.integers(0, 3))):
                x, y = float(rng.uniform(-150., 150.)), float(rng.choice((-12., -7., 9., 14.)))
                rows.append((f'osm:w{800 + k}:0', signroads.Spec(5., 'service', False, 0, False),
                             np.array([[x, y, 0.], [x + float(rng.choice((0., 60.))), y * 5., 0.]]), 5.))
            x = float(rng.uniform(-200., 200.))
            lon, lat = test_sign_layout.ll(x, 0.)
            obj = dict(id=case, lon=lon, lat=lat, roadside=dict(type='shield', routes=self.routes(rng), main_id=100, axis=[1., 0.],
                       point=[lon, lat], approach=[test_sign_layout.ll(x - 60., 0.), test_sign_layout.ll(x + 60., 0.)]))
            chunks = [dict(deck=True, w=8., n=[[x + 5., -9., 0.], [x + 9., 9., 0.]])] if case % 11 == 0 else []
            slope = float(rng.choice((0., 3e3, 6e4)))

            def elev(la, lo):
                return (np.asarray(la) - 42.7) * slope
            args = test_sign_layout.FRAME, obj, rows, (-250., -300., 150., 300.), elev, chunks, case % 5 == 0
            want = answer(old('routemarkers').place, *args)
            self.assertEqual(answer(routemarkers.place, *args), want, case)
            placed += want[0] == 'dict'
        self.assertGreater(placed, cases // 6)
        self.assertLess(placed, cases)

    def test_a_changed_value_is_noticed(self):
        a, b = (exitsigns.Mesh((0., 0., 0.)) for _ in range(2))
        face(a, .3, (1., 1., 1.)).guide_text('Detroit', 0., 1., .3, 9.)
        face(b, .3, (1., 1., 1.)).guide_text('Detroit', 0., 1., math.nextafter(.3, 1.), 9.)
        self.assertNotEqual(bits(a.result()), bits(b.result()))


if __name__ == '__main__':
    unittest.main()
