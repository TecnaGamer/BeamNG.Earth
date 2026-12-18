"""Notes dimensions survive clipping, short ramps and fixed-height structures."""
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import unittest
from types import SimpleNamespace
import numpy as np
import roads, roadmarkings, markings, roadmesh
from test_roads import features, rules, FRAME, flat

LINE = np.array([[0.,0.,10.],[160.,0.,10.]])

def spec(state='', link=False):
    return roads.Spec(roads.carriageway('motorway','paved',False,oneway=True,lanes=2,link=link),
                      'paved',False,'motorway',True,dir=1,lanes=2,link=link,state=state or 'GA')

class ProfileTest(unittest.TestCase):
    def test_measured_dimensions_and_widths(self):
        expected=[('',False,3.,9.2,.35),('',True,1.,2.8,.35),
                  ('MI',False,4.5,11.5,.4),('MI',True,1.5,6.,.35),
                  ('MN',False,3.1,12.25,.3),('KY',False,3.5,8.2,.3),
                  ('WI',False,5.15,10.25,.31),('WI',True,1.25,2.9,.3),
                  ('CA',False,4.6,10.5,.35),('CA',True,2.3,4.9,.25)]
        for state,link,length,gap,width in expected:
            with self.subTest(state=state,link=link):
                ex=roads.extras(spec(state,link),LINE,-85.,defer_dashes=True)
                look,w,line=next(row for row in ex if 'dash' in row[0])
                chunks=roadmarkings.paint([roads._chunk(look,w,line)])
                self.assertAlmostEqual(roadmarkings.arc(np.array(chunks[0]['n']))[-1],length)
                self.assertAlmostEqual(chunks[1]['n'][0][0]-chunks[0]['n'][-1][0],gap)
                self.assertEqual(chunks[0]['w'],width)
                ribbon=roadmesh.ribbons(chunks[:1])[0]
                np.testing.assert_allclose(np.linalg.norm(ribbon[0]-ribbon[1],axis=1),width)
                for lk,w,_ in ex:
                    if lk.get('kind')=='edge':self.assertEqual(w,roadmarkings.profile(state).solid)

    def test_no_ramp_dashes_in_ky_mn_but_through_lanes_still_marked(self):
        for state in ('KY','MN'):
            ramp=spec(state,True)
            for sp,expected in ((ramp,False),(ramp._replace(link=False),True)):
                ex=roads.extras(sp,LINE,-85.,defer_dashes=True)
                self.assertEqual(any('dash' in lk for lk,_,_ in ex),expected)
                self.assertEqual(sum(lk.get('kind')=='edge' for lk,_,_ in ex),2)

    def test_phase_and_height_survive_tile_cuts(self):
        look,w,line=next(r for r in roads.extras(spec(),LINE,-85.,defer_dashes=True) if 'dash' in r[0])
        chunks=[]
        for a,b in ((0.,13.),(13.,26.),(26.,40.)):
            piece=np.array([[a,line[0,1],10.],[b,line[0,1],10.]])
            chunk=roads._chunk(look,w,piece);chunk['fixed']=True
            chunks+=roadmarkings.paint([chunk])
        np.testing.assert_allclose([(c['n'][0][0],c['n'][-1][0]) for c in chunks],
                                   [(0.,3.),(12.2,13.),(13.,15.2),(24.4,26.),(26.,27.4),(36.6,39.6)])
        self.assertTrue(all(c['fixed'] and all(p[2]==10. for p in c['n']) for c in chunks))
        self.assertEqual(roadmarkings.paint(chunks),chunks)

    def test_short_ramp_dashes_survive_ground_bridge_and_tunnel(self):
        f=features([[(10.,100.),(170.,100.)]],['motorway'])
        f.rules['oneway']=rules([(0,1.)],'float');f.rules['subclass']=rules([(0,'link')])
        f.attrs['lane_count']=np.array([2],np.int32)
        ground=roads.build_tile(FRAME,0,0,[f],flat,terrain_paint=False)
        sp=spec(link=True)
        tunnel=SimpleNamespace(parts=lambda cells,box:[('ramp',sp,LINE[:,:2],LINE[:,2],-85.)])
        bridge=roads._deck_chunks([('ramp',sp,LINE,-85.)],(0.,-30.,160.,30.))
        tube=roads._tunnel_chunks(tunnel,[],(0.,-30.,160.,30.))
        for chunks in (ground,bridge,tube):
            lengths=[roadmarkings.arc(np.array(c['n']))[-1] for c in chunks if c['m']=='line_white']
            self.assertGreater(sum(abs(n-1.0)<.002 for n in lengths),20)

    def test_norwegian_median_line_continues_through_a_tunnel_portal(self):
        sp = spec()._replace(kmh=100., state='', dir=-1)
        def part(name, start, end):
            return name, sp, np.array([[start, 100.], [end, 100.]]), np.full(2, 10.), 8.

        tunnel = SimpleNamespace(open_parts=lambda cells, box: [part('road#0', 10., 82.)],
                                 parts=lambda cells, box: [part('road#1', 82., 154.)])
        chunks = roads.build_tile(FRAME, 0, 0, [], flat, tunnels=tunnel, country='NO', terrain_paint=False)
        for fixed, start, end in ((False, 10., 82.), (True, 82., 154.)):
            edge = [c for c in chunks if c['m'] == 'line_yellow' and bool(c.get('fixed')) == fixed]
            self.assertTrue(edge)
            self.assertTrue(all(c['w'] == .30 for c in edge))
            points = np.vstack([c['n'] for c in edge])
            self.assertTrue((points[:, 1] < 100.).all(), 'the median is on the left in the direction of travel')
            np.testing.assert_allclose([points[:, 0].min(), points[:, 0].max()], [start, end])

    def test_dash_cycle_continues_across_ground_open_cut_and_bore(self):
        f = features([[(10., 100.), (170., 100.)]], ['motorway'], ids=['road'],
                     flags=[(0, 'is_tunnel', .20, .80)])
        f.rules['oneway'] = rules([(0, 1.)], 'float')
        f.attrs['lane_count'] = np.array([2], np.int32)
        sp = spec()._replace(kmh=100., state='')
        a, b = f.xy_in(FRAME)

        def part(n, start, end):
            xy = a + np.array([[start], [end]]) * (b - a)
            return f'road.0#{n}', sp, xy, np.full(2, 10.), 8.

        # The open cut starts in a gap; the portal splits a 3 m dash in two.
        tunnel = SimpleNamespace(open_parts=lambda cells, box: [part(0, .20, .31)],
                                 parts=lambda cells, box: [part(1, .31, .80)])
        chunks = roads.build_tile(FRAME, 0, 0, [f], flat, tunnels=tunnel, country='NO', terrain_paint=False)
        # The lane separator is 1.5 m left of the mapped axis. The solid shoulder is 2.5 m right.
        spans = sorted((c['n'][0][0] - a[0], c['n'][-1][0] - a[0]) for c in chunks
                       if c['m'] == 'line_white' and abs(c['n'][0][1] - a[1]) < 2.)
        runs = []
        for start, end in spans:
            if runs and abs(start - runs[-1][1]) < .02:
                runs[-1][1] = end
            else:
                runs.append([start, end])
        starts = np.arange(0., 160., 12.)
        np.testing.assert_allclose(runs, np.column_stack((starts, starts + 3.)), atol=.03)

    def test_tunnel_paint_reaches_both_sides_of_an_oblique_tile_cut(self):
        from unittest.mock import patch
        sp = spec()._replace(kmh=100., state='')
        xy = np.array([[-10., 8.], [110., 32.]])
        tunnel = SimpleNamespace(parts=lambda cells, box: [('road#0', sp, xy, np.full(2, 10.), 8.)])
        with patch.object(roadmesh.shells, "ON", True):
            for x0, x1 in ((0., 50.), (50., 100.)):
                chunks = roads._tunnel_chunks(tunnel, [], (x0, 0., x1, 40.), country='NO')
                # In the anchor frame both cut points can fall inside the bounding box.
                clip = (x0 - .01, -.01, x1 + .01, 40.01)
                quad = [(x0, 0.), (x1, 0.), (x1, 40.), (x0, 40.)]
                p, t, _, mats, mi = roadmesh.build(FRAME, chunks, flat, (0., 0., 0.), clip=clip, clip_poly=quad)
                for mat in ('line_yellow', 'line_white'):
                    paint = p[t[mi == mats.index(mat)]].reshape(-1, 3)
                    at_cut = paint[np.abs(paint[:, 0] - 50.) < 1e-5, 1]
                    self.assertGreater(np.ptp(at_cut), .29, (x0, mat))

    def test_foreign_and_minor_road_styles_remain_native(self):
        for country,lon in (('GB',0.),('DE',10.),('CA',-100.)):
            ex=roads.extras(spec(),LINE,lon,country=country,defer_dashes=True)
            dashes = [p for lk,_,p in ex if lk.get('kind') == 'lane' and lk.get('dash')]
            self.assertTrue(dashes)
            self.assertAlmostEqual(roadmarkings.arc(dashes[0])[-1], markings.style(country).lane_motorway[0])
        self.assertIsNone(roadmarkings.for_road(spec('MI')._replace(cls='primary'),country='US'))

    def test_norwegian_v3_through_and_exit_lines_match_the_road(self):
        import roadsurf3
        from test_roadsurf3 import piece
        box = (-1., -20., 101., 20.)
        for cls, kmh, event, edge, separator in (
                ("motorway", 100, "diverge", .30, (.30, (2., 2.))),
                ("trunk", 80, "merge", .15, (.20, (2., 2.))),
                ("trunk", 80, "add", .15, (.15, (3., 9.)))):
            with self.subTest(cls=cls, event=event):
                sp = roads.Spec(13., "paved", False, cls, True, dir=1, lanes=2, kmh=kmh)
                end = {"diverge": "branch", "merge": "branch_merging", "add": "added"}[event]
                ev = {"kind": event, "segs": ["main"], "strips": ["through", "through", end]}
                rows, t = piece()
                got = roadsurf3._mesh_surface(box, "NO", [(ev, rows, t)], {"main": sp}, [], [])
                chunks = roadsurf3.surface_chunks(got, box, "NO")
                self.assertEqual({(c["m"], c["w"]) for c in chunks if c["m"].startswith("line_") and "dash" not in c},
                                 {("line_yellow", edge), ("line_white", edge)})
                white = [(c["w"], c["dash"]) for c in chunks if c["m"] == "line_white" and "dash" in c]
                self.assertCountEqual(white, [(.15, (3., 9.)), separator])

    def test_state_metadata_on_roads_and_bridges(self):
        f=features([[(0,0),(100,0)]],['motorway'],flags=[(0,'is_bridge',.3,.6)])
        f.lonlat[:]=[[-84.55,42.73],[-84.549,42.73]]
        self.assertEqual(roads.road_specs(f)[0].state,'MI')
        self.assertEqual(roads.bridge_specs(f)[0].state,'MI')

if __name__=='__main__':unittest.main()
