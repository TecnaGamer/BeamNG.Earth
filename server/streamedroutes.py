"""Route shields from the roads already fetched by normal map streaming.

Uses OSM way membership for identity and actual road junctions for stations.
No regional sign inventory, extra road-data provider, or per-frame queries.
"""
from collections import OrderedDict
import threading
import numpy as np
import exitsigns
import highwayroutes
import mapcells
import railtags
import revisit
import routeindex
import routerelations
import routerepeaters
import signroads


class Source:
    def __init__(self, md):
        self.md=md
        # (the cache folder, not raw_dir: the weekly manifests' pins are there, and the server run's one decision)
        self.relations=routerelations.Source(getattr(md, 'cache_dir', None) or md.raw_dir, getattr(md, 'fetcher', None))
        self.cache=OrderedDict()
        self.lock=threading.Lock()
        self.build=None

    def _cell(self, key, index):
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        rows={}
        fallback = False
        # The source features are whole in every cell they cross. A fixed halo
        # sees the junction's other arms without depending on the requesting tile.
        for neighbour in [key, *key.neighbours()]:
            features=self.md.cell(neighbour,layers=('roads',),kind='demand').layers.get('roads')
            if features is None:
                revisit.fault(here=True)
                return None  # not ready: never freeze an incomplete junction graph
            if getattr(features, '_bnge_fallback', None):
                revisit.fault(here=True)
                fallback = True
            for i,fid in enumerate(features.ids):
                rows.setdefault(str(fid),(features,i))
        result=stations(list(rows.values()),index)
        if result is None:
            revisit.fault(here=True)
            return None
        x0,y0,x1,y1=key.bounds()
        result=[o for o in result if x0<=o['lon']<x1 and y0<o['lat']<=y1]
        if not fallback:
            self.cache[key] = result
            while len(self.cache) > 32:
                self.cache.popitem(last=False)
        return result

    def query(self, lon0, lat0, lon1, lat1, existing=(), snapshot=None):
        bounds = lon0, lat0, lon1, lat1
        if not routerepeaters.covered(bounds):
            return []
        if snapshot is None:
            snapshot = self.relations.prepare(download=False)
        index = snapshot.index
        if snapshot.degraded or (index is not None and not index.ready):
            revisit.fault(here=True)
        if index is None or not index.ready:
            return None         # (no weekly data this run, no fault: the way refs of the fallback, keyed as such)
        area = routerepeaters.expanded(bounds)
        result = {}
        with self.lock:
            if index is not self.build:
                self.cache.clear()
                self.build = index
            for key in mapcells.cells_for_bbox(area[1],area[0],area[3],area[2]):
                objects=self._cell(key, index)
                if objects is None:return None
                result.update((o['id'],o) for o in objects
                              if area[0]<=o['lon']<=area[2] and area[1]<=o['lat']<=area[3])
        # Competing candidates outside the requested tile participate before clipping.
        return [o for o in routerepeaters.thin(list(result.values()),bounds)
                if not any(routerepeaters.keys(o)&routerepeaters.keys(old) and
                           routerepeaters.distance(o,old)<routerepeaters.SEPARATION_M
                           for old in existing if old.get('roadside',{}).get('type')=='shield')]



def stations(rows,relations):
    parts, features_by_part = [], []
    for features,i in rows:
        specs=signroads.cell_specs(features)
        spec=specs[i]
        if spec is None or spec.cls not in routeindex.ROAD_CLASSES:continue
        records=features.attrs.get('src_record')
        wid=railtags.way_id(str(records[i])) if records is not None else None
        wid=int(wid) if wid is not None else None
        # All road arms contribute topology; only explicit OSM relation members
        # receive numbered shields. Road class never selects a network.
        for part in features.parts(i):
            line=np.asarray(part[0],float)
            if len(line)<2:continue
            identity = str(features.ids[i]) if wid and not signroads.is_link(features, i) else None
            parts.append((identity, line[:, :2].tolist()))
            features_by_part.append((wid, spec, features, i))

    kernel = routeindex.station_kernel()
    lines = kernel.route_parts(parts)
    membership = relations.query(features_by_part[j][0] for j, _ in lines)
    if getattr(relations, 'ready', True) is False:
        return None
    out = []
    for j, junctions in lines:
        wid, spec, features, i = features_by_part[j]
        line = parts[j][1]
        routes=highwayroutes.recognize({},membership.get(wid,()))
        if not routes:continue
        flags=features.rules.get('flags')
        if flags is not None and any(str(flags.value[r]) in ('is_bridge','is_tunnel','is_under_construction') for r in flags.rows(i)):
            continue
        directions=(spec.dir or 1,) if spec.oneway else (1,-1)
        for direction in directions:
            if direction > 0:
                path, crossings = line, junctions
            else:
                path = line[::-1]
                crossings = [len(line) - 1 - k for k in reversed(junctions)]
            sites = kernel.route_sites(path, crossings)
            if not sites:
                continue
            _, _, point, axis, approach = sites[0]
            # Preserve NumPy scalar repr in the existing streamed-route-v1 ID.
            vertex = tuple(np.round(path[0], 7))
            panels = [highwayroutes.panel(r, routeindex.posted_direction({}, membership[wid], direction, r, axis))
                      for r in routes]
            extra = dict(type='shield', point=point, approach=approach, main_id=wid,
                         axis=axis, routes=panels, source='streamed_roads')
            key = ('streamed-route-v1', wid, vertex, tuple(routes), direction)
            obj = routeindex.record(key, point, extra)
            obj['roadside'] = obj.pop('ways')[0]
            out.append(obj)
    return out
