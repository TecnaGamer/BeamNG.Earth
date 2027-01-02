"""Shields appear through ordinary streamed-road generation without inventory setup."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import numpy as np
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parent)]
import streamedroutes
import highwaysigns
import mapcells
import revisit
import routerelations
from test_roads import features, rules, FRAME, M_LAT, M_LON, LAT, LON


def junction():
    f=features([[(0.,0.),(500.,0.)],[(-100.,0.),(0.,0.),(0.,200.)]],['secondary','tertiary'])
    f.attrs['src_record']=np.array(['w10@1','w20@1'])
    return f


def membership(ids):
    return {10:[dict(type='route',route='road',network='US:KS',ref='10')]}


def ready_snapshot():
    index = SimpleNamespace(digest='test', ready=True, query=membership)
    return routerelations.Snapshot(index, degraded=False)


class StreamedShieldsTest(unittest.TestCase):
    def test_shield_candidates_roundtrip_and_respect_road_and_route_identities(self):
        import cipfacts
        import json
        import roadsurf
        import staging
        # (roadsurf off: this PC's own surface verdicts for these cells would rightly rule the cached shields out)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(staging, 'ADAPTIVE', True), \
                mock.patch.object(revisit, 'ON', True), mock.patch.object(roadsurf, 'ON', False):
            f = junction()
            index = ready_snapshot().index
            key = mapcells.cell_of(LAT, LON + 100. / M_LON)
            def stamp(k):
                return f"cip pinned {k}"
            def layer(k, **kwargs):
                g = junction()
                g._bnge_cip_stamp = stamp(k)
                return SimpleNamespace(layers={"roads": g})
            md = SimpleNamespace(raw_dir=tmp, cache_dir=tmp, cell=mock.Mock(side_effect=layer),
                                 cip=SimpleNamespace(build="pinned"), versions=lambda: {"lanes": 1},
                                 roads_stamp=stamp)
            make = lambda: streamedroutes.Source(md)
            expected = streamedroutes.stations([(f, 0), (f, 1)], index)
            self.assertTrue(expected)
            self.assertEqual(make()._cell(key, index), expected)
            md.cell.reset_mock()
            self.assertEqual(make()._cell(key, index), expected)
            md.cell.assert_not_called()
            saved = []
            make()._prepared(key, index, export=lambda *row: saved.append(row))
            cell, kind, identity, data = saved.pop()
            self.assertEqual((cell, kind), (key, "shields"))
            self.assertEqual(streamedroutes._decode(data, key), expected)
            with mock.patch.object(cipfacts, 'read', return_value=data), \
                    mock.patch.object(revisit, 'load', side_effect=AssertionError('unexpected fallback')):
                self.assertEqual(make()._cell(key, index), expected)
            for broken in (b"{}", b"truncated", b"[{}]", json.dumps([dict(expected[0], lon=180)]).encode()):
                with mock.patch.object(cipfacts, 'read', return_value=broken):
                    self.assertEqual(make()._cell(key, index), expected)
            index.digest = "other"
            self.assertNotEqual(identity, streamedroutes._identity(md, key, index))
            index.digest = "test"
            md.versions = lambda: {"lanes": 2}
            self.assertNotEqual(identity, streamedroutes._identity(md, key, index))
            other = str(next(iter(key.neighbours())))
            md.roads_stamp = lambda k: "changed" if k == other else stamp(k)
            self.assertIsNone(streamedroutes._identity(md, key, index))
            md.roads_stamp = stamp
            md.cell.side_effect = lambda *a, **kw: SimpleNamespace(layers={"roads": junction()})
            make()._prepared(key, index, export=lambda *row: saved.append(row))
            self.assertFalse(saved)

    def test_overlapping_shield_searches_do_not_evict_their_own_cells(self):
        import staging
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(staging, 'ADAPTIVE', True):
            source = streamedroutes.Source(SimpleNamespace(raw_dir=tmp))
            index = ready_snapshot().index
            with mock.patch.object(source, '_prepared', return_value=([], True)) as build:
                for _ in range(2):
                    for i in range(42):
                        source._cell(i, index)
                self.assertEqual(build.call_count, 42)
                for i in range(42, 101):
                    source._cell(i, index)
                self.assertEqual(len(source.cache), 96)
                self.assertNotIn(0, source.cache)

    def test_neighbor_candidate_wins_across_source_cell_and_tile_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            key=mapcells.cell_of(LAT,LON)
            x0,y0,seam,y1=key.bounds()
            lat=(y0+y1)/2
            route=dict(network='US:KS',number='10',direction='EAST')
            def marker(oid,lon):
                return dict(id=oid,lon=lon,lat=lat,roadside=dict(type='shield',routes=[route],axis=[1.,0.]))
            # The lower ID just outside the left query must suppress its neighbor inside.
            left=marker(-10,seam-.0005)
            right=marker(-20,seam+.0005)
            owned={mapcells.cell_of(lat,left['lon']):[left],mapcells.cell_of(lat,right['lon']):[right]}
            source=streamedroutes.Source(SimpleNamespace(raw_dir=tmp))
            with mock.patch.object(source.relations, 'prepare', return_value=ready_snapshot()), \
                 mock.patch.object(source,'_cell',side_effect=lambda k, index:owned.get(k,[])), \
                 mock.patch.object(streamedroutes.routerepeaters.signstates,'states',
                                   side_effect=lambda a,b:np.full(len(a),'KS')):
                whole=source.query(seam-.01,lat-.001,seam+.01,lat+.001)
                east=source.query(seam,lat-.001,seam+.01,lat+.001)
                west=source.query(seam-.01,lat-.001,seam,lat+.001)
                self.assertEqual([o['id'] for o in whole],[-20])
                self.assertEqual(west,[])
                self.assertEqual(east,whole)
                self.assertEqual(east+west,whole)

    def test_thinning_uses_2400_meters_and_preserves_opposite_directions(self):
        import routerepeaters
        def marker(oid,meters,direction='EAST'):
            return dict(id=oid,lon=LON+meters/M_LON,lat=LAT,
                        roadside=dict(type='shield',routes=[dict(network='US:KS',number='10',direction=direction)]))
        bounds=(LON-.1,LAT-.1,LON+.1,LAT+.1)
        objects=[marker(-30,0),marker(-20,2300),marker(-10,4900),marker(-40,50,'WEST')]
        with mock.patch.object(routerepeaters.signstates,'states',side_effect=lambda a,b:np.full(len(a),'KS')):
            got=routerepeaters.thin(objects,bounds)
        self.assertEqual(routerepeaters.SEPARATION_M,2400.)
        self.assertEqual({o['id'] for o in got},{-30,-10,-40})

    def test_junction_generates_state_shield_without_road_tag_endpoint(self):
        f=junction();relations=SimpleNamespace(query=membership)
        objects=streamedroutes.stations([(f,0),(f,1)],relations)
        self.assertEqual(len(objects),1)
        route=objects[0]['roadside']['routes'][0]
        self.assertEqual((route['network'],route['number']),('US:KS','10'))
        self.assertAlmostEqual(objects[0]['lon'],LON+100./M_LON,places=6)
        self.assertEqual(objects[0]['roadside']['main_id'],10)

    def test_no_route_guess_and_no_arbitrary_segment_start(self):
        f=junction()
        self.assertEqual(streamedroutes.stations([(f,0),(f,1)],SimpleNamespace(query=lambda ids:{})),[])
        self.assertEqual(streamedroutes.stations([(f,0)],SimpleNamespace(query=membership)),[])

    def test_one_way_bridge_and_link_rules_remain_in_force(self):
        f=junction();f.rules['oneway']=rules([(0,-1.)],'float')
        self.assertEqual(streamedroutes.stations([(f,0),(f,1)],SimpleNamespace(query=membership)),[])
        for key,value in [('flags','is_bridge'),('flags','is_tunnel'),('flags','is_under_construction'),('subclass','link')]:
            f=junction();f.rules[key]=rules([(0,value)])
            self.assertEqual(streamedroutes.stations([(f,0),(f,1)],SimpleNamespace(query=membership)),[])

    def test_cached_cells_are_deterministic_and_need_no_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=junction();cell=mock.Mock(return_value=SimpleNamespace(layers={'roads':f}))
            source=streamedroutes.Source(SimpleNamespace(raw_dir=tmp,cell=cell))
            snapshot = ready_snapshot()
            source.relations.prepare = lambda download=True: snapshot
            box=(LON-.001,LAT-.001,LON+.005,LAT+.003)
            first=source.query(*box);calls=cell.call_count
            self.assertEqual(len(first),1)
            self.assertEqual(source.query(*box),first)
            self.assertEqual(cell.call_count,calls)
            self.assertEqual(source.query(*box,existing=first),[])
            self.assertEqual(list(Path(tmp).glob('*.sqlite')),[])

    def test_unavailable_membership_keeps_provider_fallback_available(self):
        f=junction()
        self.assertIsNone(streamedroutes.stations([(f,0),(f,1)],SimpleNamespace(query=lambda ids:{},ready=False)))

    def test_incomplete_cells_are_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            cell=mock.Mock(return_value=SimpleNamespace(layers={}))
            source=streamedroutes.Source(SimpleNamespace(raw_dir=tmp,cell=cell))
            key=mapcells.cell_of(LAT,LON)
            self.assertIsNone(source._cell(key, ready_snapshot().index))
            self.assertNotIn(key,source.cache)

    def test_fallback_neighborhood_is_retried_after_road_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = mapcells.cell_of(LAT, LON)
            neighbor = next(iter(key.neighbours()))
            fallback = junction()
            fallback._bnge_fallback = True
            complete = junction()
            cell = mock.Mock(side_effect=lambda k, **kw:
                             SimpleNamespace(layers={'roads': fallback if k == neighbor else complete}))
            source = streamedroutes.Source(SimpleNamespace(raw_dir=tmp, cell=cell))
            index = ready_snapshot().index

            with revisit.scope() as scope:
                source._cell(key, index)
            self.assertFalse(scope.kept_until()[0])
            self.assertNotIn(key, source.cache)

            cell.side_effect = None
            cell.return_value = SimpleNamespace(layers={'roads': complete})
            with revisit.scope() as scope:
                recovered = source._cell(key, index)
            self.assertTrue(scope.kept_until()[0])
            self.assertIs(source.cache[key], recovered)
            self.assertGreater(cell.call_count, 1 + len(list(key.neighbours())))

    def test_normal_sign_pipeline_uses_streamed_roads_before_layercake(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=junction()
            md=SimpleNamespace(raw_dir=tmp,cache_dir=tmp,fetcher=None,cell=lambda *a,**kw:SimpleNamespace(layers={'roads':f}))
            tags=SimpleNamespace(query=lambda *a:[],version=lambda:None)
            source=highwaysigns.Source(md,tags=tags)
            snapshot = ready_snapshot()
            source.streamed.relations.prepare = lambda download=True: snapshot
            with mock.patch.object(source.repeaters,'query',side_effect=AssertionError('Layercake was queried')):
                objects=source.objects(FRAME,(-200.,-200.,600.,300.))
            self.assertTrue(any(o.get('roadside',{}).get('source')=='streamed_roads' for o in objects))


if __name__=='__main__': unittest.main()
