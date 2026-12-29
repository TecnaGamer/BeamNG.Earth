import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import json
import math
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from types import SimpleNamespace
import duckdb
import numpy as np
import routerepeaters as repeat
import routemarkers
import roads
import routeindex
from test_roads import FRAME, flat
from test_highway_signs import fixture


def corridor(two_way=False):
    rows = [(i+1, [[-85.1,34.7+i*.02],[-85.1,34.7+(i+1)*.02]],
             dict(highway='primary' if two_way else 'motorway',ref='US 41' if two_way else 'I 75',
                  oneway='no' if two_way else 'yes')) for i in range(30)]
    # Real junction events, rather than interval stations on a featureless road.
    rows += [(100+i,[[-85.11,34.7+i*.02],[-85.1,34.7+i*.02],[-85.09,34.7+i*.02]],
              dict(highway='secondary')) for i in (5,10,15,20,25)]
    return rows


class RouteRepeatersTest(unittest.TestCase):
    def setUp(self):
        index = SimpleNamespace(digest='test-memberships', ready=True, query=lambda ids: {})
        snapshot = repeat.routerelations.Snapshot(index, degraded=False)
        prepare = mock.patch.object(repeat.routerelations.Source, 'prepare', return_value=snapshot)
        prepare.start()
        self.addCleanup(prepare.stop)

    def test_spacing_directions_and_adjacent_queries_are_stable(self):
        for two in (False,True):
            candidates=repeat.candidates(corridor(two))
            box=(-85.2,34.75,-85.,35.25)
            all_=repeat.thin(candidates,box)
            left=repeat.thin(candidates,(-85.2,34.75,-85.,35.))
            right=repeat.thin(candidates,(-85.2,35.,-85.,35.25))
            self.assertEqual({o['id'] for o in all_},{o['id'] for o in left+right})
            self.assertEqual(len(left+right),len(all_))
            self.assertEqual(len(all_),10 if two else 5)
            for a in all_:
                for b in all_:
                    if a['id']!=b['id'] and repeat.keys(a)&repeat.keys(b):
                        self.assertGreaterEqual(repeat.distance(a,b),repeat.SEPARATION_M)
            directions={r['direction'] for o in all_ for r in o['roadside']['routes']}
            self.assertEqual(directions,{'NORTH','SOUTH'} if two else {'NORTH'})

    def test_no_invented_route_or_ramp_bridge_private_signs(self):
        way=corridor()[0]
        for change in ({'ref':'75'}, {'bridge':'yes'}, {'tunnel':'yes'},
                       {'access':'private'}, {'junction':'roundabout'}, {'highway':'motorway_link'}):
            self.assertEqual(repeat.candidates([(way[0],way[1],dict(way[2],**change))]),[])
        state=repeat.candidates([(way[0],way[1],dict(way[2],ref='GA 2'))])
        self.assertEqual(state[0]['roadside']['routes'][0]['network'],'US:GA')

    def test_source_reuses_cells_and_prefers_existing_route_sign(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source=repeat.Source(tmp.name,None)
        source.tags.version=lambda: ('test',None)
        with mock.patch.object(repeat,'read_routes',return_value=corridor()) as read:
            first=source.query(-85.2,34.8,-85.,35.1)
            self.assertTrue(first)
            calls=read.call_count
            again=source.query(-85.2,34.8,-85.,35.1,existing=[first[0]])
            self.assertEqual(read.call_count,calls)
            self.assertNotIn(first[0],again)

    def test_real_parquet_ref_filter_and_full_geometry(self):
        # Exercise the actual DuckDB SQL and WKB path, not a mocked list of refs.
        with tempfile.TemporaryDirectory() as tmp:
            con=duckdb.connect()
            path=Path(tmp)/'highways.parquet'
            con.execute('CREATE TABLE highways(id BIGINT, highway VARCHAR, ref VARCHAR, oneway VARCHAR, geometry BLOB, '
                        'bbox STRUCT(xmin FLOAT,ymin FLOAT,xmax FLOAT,ymax FLOAT))')
            wkb=struct.pack('<BII4d',1,2,2,-85.1,34.9,-85.1,35.)
            for wid,cls,ref in ((1,'motorway','I 75'),(2,'primary','US 41'),(3,'motorway_link','I 75'),(4,'primary','GA 2')):
                con.execute('INSERT INTO highways VALUES (?,?,?,?,?,?)',[wid,cls,ref,'yes',wkb,
                            dict(xmin=-85.1,ymin=34.9,xmax=-85.1,ymax=35.)])
            con.execute(f"COPY highways TO '{path.as_posix()}' (FORMAT PARQUET)")
            con.close()
            class Connection:
                def __init__(self): self.con=duckdb.connect()
                def execute(self,sql):
                    return self.con.execute(sql.replace("'test://osm/highways.parquet'",repr(path.as_posix())))
                def close(self): self.con.close()
            columns={'id':[], 'bbox':[], 'ref':[], 'highway':[], 'oneway':[], 'geometry':[]}
            tags=SimpleNamespace(_reader=SimpleNamespace(_connect=lambda *a:(Connection(),'test',[]),_fetch=lambda *a:None),
                                 _groups=lambda *a:{0:dict(first=0,n=4,cols=columns)},_candidates=lambda *a:[0])
            ways=repeat.read_routes(tags,None,(-85.2,34.8,-85.,35.1))
            self.assertEqual({w[0] for w in ways},{1,2,4})
            self.assertEqual({w[2]['ref'] for w in ways},{'I 75','US 41','GA 2'})
            np.testing.assert_allclose(ways[0][1],[[-85.1,34.9],[-85.1,35.]])

    def test_a_cells_ways_are_read_once_for_every_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            remote=SimpleNamespace(cache_dir=tmp)
            ways=[(1,np.array([[-85.1,34.9],[-85.1+1e-13,35.]]),dict(highway='motorway',ref='I 75',oneway='yes')),
                  (2,np.array([[-85.,34.9],[-85.2,0.1+0.2]]),dict(highway='primary',ref='US 41;GA 2 \u00e9'))]
            box=(-85.2,34.8,-85.,35.1)
            with mock.patch.object(repeat,'read_routes',return_value=ways) as read:
                first=repeat.cell_routes(None,remote,-852,349,box)
                again=repeat.cell_routes(None,remote,-852,349,box)      # (another process: from the file)
                self.assertEqual(read.call_count,1)
                for a,b,c in zip(ways,first,again):
                    self.assertEqual((a[0],a[2]),(c[0],c[2]))
                    self.assertEqual((a[1].tobytes(),a[1].shape,a[1].dtype),(c[1].tobytes(),c[1].shape,c[1].dtype))
                    self.assertIs(a,b)
                self.assertEqual(repr(repeat.candidates(ways)),repr(repeat.candidates(again)))
                path=Path(tmp)/repeat.ROUTES_DIR/'-852_349.json'
                self.assertEqual([p.name for p in path.parent.iterdir()],[path.name])   # (no lock, no .tmp left)
                path.write_text('{"ways": [[1, [[-85.')                 # (cut short: read again, kept again)
                self.assertIs(repeat.cell_routes(None,remote,-852,349,box),ways)
                self.assertEqual(read.call_count,2)
                self.assertEqual(len(repeat.cell_routes(None,remote,-852,349,box)),2)
                self.assertEqual(read.call_count,2)
            with mock.patch.object(repeat,'read_routes',return_value=ways[:1]) as read:
                self.assertEqual(len(repeat.cell_routes(None,remote,-852,349,(-85.3,34.8,-85.,35.1))),1)
                self.assertEqual(read.call_count,1)                     # (other bounds: not that file's ways)
                # (a full disk: neither the lock nor the file can be written; the ways are read all the same)
                full=OSError(28,'No space left on device')
                with mock.patch.object(repeat.xproc,'once',side_effect=full), \
                        mock.patch.object(repeat.staging,'replace_cached',side_effect=full):
                    self.assertEqual(len(repeat.cell_routes(None,remote,-850,349,box)),1)
            with mock.patch.object(repeat,'read_routes',return_value=ways[:1]) as read:        # (read without the route data: apart)
                self.assertEqual(len(repeat.cell_routes(None,remote,-849,349,box,memberships=False)),1)
                self.assertEqual(read.call_args.kwargs['memberships'],False)
                read.return_value=ways
                self.assertEqual(len(repeat.cell_routes(None,remote,-849,349,box)),2)
                self.assertEqual(len(repeat.cell_routes(None,remote,-849,349,box,memberships=False)),1)
                self.assertEqual(read.call_count,2)
            kept=sorted(p.name for p in path.parent.iterdir())
            self.assertEqual(kept,['-849_349.json','-849_349_refs.json','-852_349.json'])
            with mock.patch.object(repeat,'read_routes',side_effect=repeat.osmtags.rangeread.Changed()):
                with self.assertRaises(repeat.osmtags.rangeread.Changed):
                    repeat.cell_routes(None,remote,-851,349,box)
            self.assertEqual(sorted(p.name for p in path.parent.iterdir()),kept)        # (a failed read keeps nothing)

    def test_without_route_data_only_the_groups_with_a_federal_ref_are_read(self):
        # Row groups: 0 an Interstate and a road across it, 1 state and local roads only, 2 neither here.
        rows = [[(1,'motorway','I 75',[[-85.1,34.88],[-85.1,34.95]]), (2,'secondary',None,[[-85.11,34.9],[-85.1,34.9],[-85.09,34.9]]),
                 (3,'secondary',None,[[-85.05,34.9],[-85.04,34.9]]), (4,'primary','GA 2',[[-85.03,34.9],[-85.02,34.9]]),
                 (5,'residential','I 75',[[-85.1,34.9],[-85.1,34.91]])],
                [(6,'primary','GA 3',[[-85.08,34.9],[-85.08,34.95]]), (7,'secondary',None,[[-85.09,34.92],[-85.07,34.92]])],
                [(8,'residential',None,[[-85.08,34.9],[-85.08,34.95]])]]
        rows[0][0][3].insert(1,[-85.1,34.9])
        columns = ('id','bbox','highway','ref','oneway','bridge','tunnel','access','junction','direction','network','modifier','geometry')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'highways.parquet'
            con = duckdb.connect()
            con.execute('CREATE TABLE highways(id BIGINT, bbox STRUCT(xmin FLOAT,ymin FLOAT,xmax FLOAT,ymax FLOAT), '
                        + ', '.join(f'"{c}" VARCHAR' for c in columns[2:-1]) + ', geometry BLOB)')
            for wid, highway, ref, line in sum(rows, []):
                xs, ys = zip(*line)
                con.execute('INSERT INTO highways (id,bbox,highway,ref,geometry) VALUES (?,?,?,?,?)',
                            [wid, dict(xmin=min(xs),ymin=min(ys),xmax=max(xs),ymax=max(ys)), highway, ref,
                             struct.pack(f'<BII{2*len(line)}d',1,2,len(line),*sum(line,[]))])
            con.execute(f"COPY highways TO '{path.as_posix()}' (FORMAT PARQUET)")
            con.close()
            class Connection:
                def __init__(self): self.con = duckdb.connect()
                def execute(self, sql):
                    return self.con.execute(sql.replace("'test://osm/highways.parquet'",repr(path.as_posix())))
                def close(self): self.con.close()
            groups, first = {}, 0
            for g, part in enumerate(rows):
                groups[g] = dict(first=first, n=len(part), cols={c: [(g,c)] for c in columns})
                first += len(part)
            read = []
            tags = SimpleNamespace(_groups=lambda *a: groups, _candidates=lambda *a: [0,1,2], _reader=SimpleNamespace(
                _connect=lambda *a: (Connection(),'test',[]), _fetch=lambda files, ranges, kind: read.extend(*ranges.values())))
            box = (-85.2,34.8,-85.,35.1)
            ways = repeat.read_routes(tags,None,box,memberships=False)
            # The ranges read before state shields: the choosing columns, then the federal group's others.
            chosen = [(g,c) for g in (0,1,2) for c in ('id','bbox','highway','ref')]
            others = [(0,c) for c in ('oneway','bridge','tunnel','access','junction','direction','geometry')]
            self.assertEqual(read, chosen+others)
            self.assertEqual([w[0] for w in ways], [1,2,4])         # (3 meets no numbered way: not decoded)
            read.clear()
            whole = repeat.read_routes(tags,None,box)
            self.assertEqual({w[0] for w in whole}, {1,2,3,4,6,7})
            self.assertEqual({g for g, c in read if c == 'geometry'}, {0,1})
            shields = repeat.candidates(ways)
            self.assertIn(('US:I','75'), {k[:2] for o in shields for k in repeat.keys(o)})
            self.assertEqual(shields, repeat.candidates([w for w in whole if w[0] < 6]), 'the ways left out change nothing')
            for g in groups.values(): g['cols'].pop('ref')
            read.clear()
            self.assertEqual(repeat.read_routes(tags,None,box,memberships=False), [])
            self.assertEqual(read, [], 'no refs in the file: nothing is read')

    def test_the_route_data_decides_what_is_read(self):
        for index in (None, SimpleNamespace(digest='d', ready=True, query=lambda ids: {})):
            with tempfile.TemporaryDirectory() as tmp:
                source = repeat.Source(tmp,None)
                source.tags.version = lambda: ('test',None)
                with mock.patch.object(repeat,'read_routes',return_value=corridor()) as read:
                    source._cell(-852,349,repeat.routerelations.Snapshot(index,degraded=False))
                    source._cell(-852,349,repeat.routerelations.Snapshot(index,degraded=False))
                self.assertEqual([c.kwargs['memberships'] for c in read.call_args_list], [index is not None])

    def test_a_missing_cell_beside_an_answered_one_marks_the_tile_short(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = repeat.Source(tmp,None)
            with mock.patch.object(source,'_cell',side_effect=[[],ValueError('damaged')]), \
                 mock.patch.object(repeat.revisit,'fault') as fault:
                self.assertEqual(source.query(-85.15,34.81,-85.05,34.82),[])
            fault.assert_called_once_with(here=True)

    def test_source_retries_a_replaced_osm_snapshot(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source=repeat.Source(tmp.name,None)
        source.tags.version=mock.Mock(side_effect=[('old',None),('new',None)])
        source.tags._forget=mock.Mock()
        with mock.patch.object(repeat,'read_routes',side_effect=[repeat.osmtags.rangeread.Changed(),corridor()]) as read:
            source._cell(-852,349)
        self.assertEqual(read.call_count,2)
        source.tags._forget.assert_called_once()
        self.assertEqual(list(source.cache),[('new', 'test-memberships', -852, 349)])

    def test_shield_mesh_places_clear_of_widened_pavement(self):
        with tempfile.TemporaryDirectory() as tmp:
            md=fixture(tmp)
            context=md.highway_signs.context(None,None)
            la,lo,_=FRAME.enu_to_geodetic(150.,100.,0.)
            path=[]
            for x in (90.,210.):
                lat,lon,_=FRAME.enu_to_geodetic(x,100.,0.)
                path.append([float(lon),float(lat)])
            obj=dict(id=-999,lat=float(la),lon=float(lo),roadside=dict(type='shield',main_id=10,approach=path,
                     routes=[dict(kind='interstate',number='75',direction='NORTH')]))
            pavements=routemarkers.source_pavements(FRAME,obj,context)
            placed=routemarkers.place(FRAME,obj,pavements,(-500.,-500.,500.,500.),flat)
            self.assertIsNotNone(placed)
            self.assertLess(placed['centre'][1]+placed['width']/2,100.-roads.carriageway('motorway','paved',False,oneway=True)/2)
            mesh=routemarkers.build([placed],(0.,0.,0.))
            self.assertGreater(len(mesh[0]),100)
            self.assertTrue(np.isfinite(mesh[0]).all())


if __name__=='__main__': unittest.main()
