"""Exit, overhead destination and mile-marker signs of a road tile (from cody196's PR #363), from the weekly sign
shards (railtags.SignTags: tools/build_sign_tags.py over the OSM planet) and the tile's generated road geometry."""
import logging
import threading
import time
from concurrent.futures import CancelledError

import numpy as np

import exitsigns
import milemarkers
import legacyshields
import routemarkers
import routerepeaters
import streamedroutes
import plazas
import railtags
import revisit
import roads
import signroads
import signlayout
import throughsigns
import travelboards

log = logging.getLogger('earthd.highwaysigns')
ROUTES_WAIT_S = 20.     # s a server run's first US sign tile waits for the weekly route memberships' download


class Source:
    """The sign records (SignTags) and the stable road neighbourhoods signs are placed in (signroads.Context)."""

    def __init__(self, md, tags=None):
        self.tags = tags if tags is not None else railtags.SignTags(md.cache_dir, md.fetcher)
        self.md = md
        self.shields = legacyshields.Source(getattr(md, 'cache_dir', None))
        self.boards = travelboards.Source(md) if hasattr(md,'raw_dir') and hasattr(md,'cell') else None
        self.streamed = streamedroutes.Source(md) if hasattr(md,'cell') and hasattr(md,'raw_dir') else None
        self.repeaters = routerepeaters.Source(
            md.raw_dir, md.fetcher, relations=self.streamed.relations if self.streamed is not None else None) \
            if hasattr(md, 'raw_dir') else None
        self.contexts = {}
        self.lock = threading.Lock()
        self.warned = -float('inf')

    def close(self):
        pass

    def version(self, route_snapshot=None):
        """The sign data's build in use, or None (none yet); with a US tile's route_snapshot, its route build too."""
        legacy = self.shields.version()
        version = self.tags.version()
        result = (version, legacy) if legacy else version
        if route_snapshot is not None:
            result = (result, route_snapshot.digest)
        return (result,travelboards.version()) if self.boards is not None else result

    def fetch_routes(self, frame, tx, ty, wait_s=ROUTES_WAIT_S):
        """The server's main process, before a sign tile's job: the weekly route memberships fetched when the tile is in
        the US (the first such tile waits wait_s at most; the road workers never download them)."""
        import signstream
        if self.streamed is not None and signstream.uses_us_guides(frame, tx, ty) \
                and routerepeaters.covered(_bounds(frame, _query_boxes(tx, ty)[0])):
            self.streamed.relations.ensure(wait_s)

    def prepare_routes(self, frame, tx, ty):
        """The route build of a US sign tile, taken once for its key and its build (no download), or None."""
        if self.streamed is None:
            return None
        box, _ = _query_boxes(tx, ty)
        if routerepeaters.covered(_bounds(frame, box)):
            return self.streamed.relations.prepare(download=False)
        return None

    def context(self, urban, widths):
        key = (urban, widths)
        with self.lock:
            if key not in self.contexts:
                self.contexts[key] = signroads.Context(
                    lambda cell: self.md.cell(cell, layers=('roads',), kind='demand').layers.get('roads'),
                    urban, widths)
            return self.contexts[key]

    def objects(self, frame, box, board_box=None, route_snapshot=None):
        """The sign records in box (x0, y0, x1, y1 of frame), in the sign modules' form."""
        # Bundled references remain available when the optional weekly index is
        # unpublished, empty here, or temporarily unavailable.
        objects = milemarkers.query(frame, box)
        bounds = _bounds(frame, box)
        objects += self.shields.query(*bounds)
        try:
            objects += self.tags.query(*bounds)
        except CancelledError:
            raise
        except Exception as error:
            now = time.monotonic()
            if now - self.warned >= 60.:
                self.warned = now
                log.warning('OSM signs unavailable; bundled mile markers remain: %s: %s', type(error).__name__, error)
        if self.boards is not None:
            try:
                objects += self.boards.query(*(bounds if board_box is None else _bounds(frame, board_box)))
            except CancelledError:
                raise
            except Exception as error:
                now=time.monotonic()
                if now-self.warned>=60.:
                    self.warned=now
                    log.warning('Welcome/recreation source unavailable; other signs continue: %s',error)
        streamed_ready = False
        if self.streamed is not None and routerepeaters.covered(bounds):
            try:
                if route_snapshot is None:
                    route_snapshot = self.streamed.relations.prepare(download=False)
                found = self.streamed.query(*bounds, objects, snapshot=route_snapshot)
                if found is not None:
                    objects += found
                    streamed_ready = True
            except CancelledError:
                raise
            except Exception as error:
                revisit.fault(here=True)
                now = time.monotonic()
                if now-self.warned>=60.:
                    self.warned=now
                    log.warning('Streamed route markers unavailable; using existing fallback: %s', error)
        if self.repeaters is not None and not streamed_ready:
            try:
                objects += self.repeaters.query(*bounds, objects, snapshot=route_snapshot)
            except CancelledError:
                raise
            except Exception as error:
                now = time.monotonic()
                if now - self.warned >= 60.:
                    self.warned = now
                    log.warning('OSM route repeaters unavailable; indexed signs remain: %s', error)
        objects += travelboards.park_exit_boards(objects)
        return objects



def _bounds(frame, box):
    x0, y0, x1, y1 = box
    lat, lon, _ = frame.enu_to_geodetic(np.array([x0, x1, x0, x1]), np.array([y0, y0, y1, y1]), 0.)
    return float(np.min(lon)), float(np.min(lat)), float(np.max(lon)), float(np.max(lat))


def _query_boxes(tx, ty):
    x0, y0, x1, y1 = roads.tile_bbox(tx, ty)
    m = max(exitsigns.QUERY_MARGIN + signlayout.MARGIN, routerepeaters.HALO_M)
    # Travel-board records own their upstream placement cell already; they do
    # not need the exit junction/reassurance-marker search radius. Expanding
    # forest scans by that radius was blocking the single sign-stream worker.
    b=signlayout.MARGIN
    return (x0 - m, y0 - m, x1 + m, y1 + m), (x0 - b, y0 - b, x1 + b, y1 + b)


def tile_objects(source, frame, tx, ty, route_snapshot=None):
    """Guide-sign and mile-reference sources that may place a sign in this tile (an exit's signs stand up to
    exitsigns.APPROACH_M before its junction)."""
    box, board_box = _query_boxes(tx, ty)
    return source.objects(frame, box, board_box=board_box, route_snapshot=route_snapshot)


def guide_layout(frame, objects, context, box, elev, chunks=(), left_hand=False, mph=True):
    """Plan neighbouring panels together, then give each final assembly one owner."""
    pad = signlayout.MARGIN
    area = (box[0]-pad, box[1]-pad, box[2]+pad, box[3]+pad)
    exits, overheads, contexts, by_id = [], [], {}, {}
    for group in signlayout.groups(frame, objects):
        roadside, paired = [], []
        for obj in group:
            by_id[obj['id']] = obj
            pavements, mains = exitsigns.source_pavements(frame, obj, context, left_hand)
            contexts[obj['id']] = pavements
            placed = exitsigns.place(frame, [obj], (), area, elev, chunks, left_hand, mph,
                                      pavements=pavements, ramp_mains=mains)
            roadside.extend(placed)
            distance = '1/2 MILE' if mph else '500 m'
            replaces = any(s['kind'] == 'advance' and s['distance'] == distance for s in placed)
            paired.extend(throughsigns.place(frame, [obj], pavements, area, elev, chunks, mph,
                                             allow_outside=replaces))
        replaced = set()
        stations = sorted({(s['kind'], s['distance']) for s in roadside if s['kind'] != 'ramp' and s['style'] == 'exit'})
        for kind, distance in stations:
            panels = [s for s in roadside if s['kind'] == kind and s['distance'] == distance and s['style'] == 'exit']
            if len(panels) < 2:
                continue
            first = min(panels, key=lambda s: (s['side'], signlayout.label_key(s['label']), s['id']))
            assembly = throughsigns.branches(frame, by_id, panels, contexts[first['id']], area, elev, chunks)
            if assembly is not None:
                overheads.append(assembly)
                replaced.update((s['id'], kind, distance) for s in panels)
        for assembly in paired:
            key = assembly['id'], 'advance', assembly['distance']
            if key not in replaced:
                overheads.append(assembly)
                replaced.add(key)
        exits.extend(s for s in roadside if (s['id'], s['kind'], s['distance']) not in replaced)
    for obj in sorted({o['id']: o for o in objects if o.get('through')}.values(), key=lambda o: o['id']):
        pavements = throughsigns.source_pavements(frame, obj, context, left_hand)
        contexts[obj['id']], by_id[obj['id']] = pavements, obj
        overheads.extend(throughsigns.place(frame, [obj], pavements, area, elev, chunks, mph))
    exits, overheads = signlayout.arrange(frame, exits, overheads, contexts, by_id, elev, chunks)
    return ([s for s in exits if signlayout.owns(box, s)], [s for s in overheads if signlayout.owns(box, s)])


def build_tile(md, frame, tx, ty, elev, chunks=(), left_hand=False, mph=True, urban=None, widths=None, french=False,
               out_dir=None, vfs_dir=None, faces=None, route_snapshot=None):
    """Return (exit mesh, mile-marker mesh); optional scenery cannot stop road generation."""
    source = getattr(md, 'highway_signs', None)
    if source is None:
        return None, None
    try:
        box = roads.tile_bbox(tx, ty)
        objects = tile_objects(source, frame, tx, ty, route_snapshot)
        objects = list({obj['id']: obj for obj in objects}.values())
        if not objects:
            return None, None
        context = source.context(urban, widths)
        exits, overheads = guide_layout(frame, objects, context, box, elev, chunks, left_hand, mph)
        miles = []
        for obj in milemarkers.unique_objects(objects):
            pavements = milemarkers.source_pavements(frame, obj, context, left_hand)
            miles.extend(milemarkers.place(frame, [obj], pavements, box, elev, chunks))
        shields = []
        obstacles = {}
        for obj in objects:
            if obj.get('roadside', {}).get('type') != 'shield':
                continue
            pavements = routemarkers.source_pavements(frame, obj, context, left_hand)
            import signplacement
            point=exitsigns._xy(frame,[[obj['lon'],obj['lat']]])[0]
            key=tuple(np.floor(point/roads.TILE).astype(int))
            if key not in obstacles:
                # Source-owned neighbourhood, independent of the requesting tile.
                obstacles[key]=signplacement.for_tile(frame,*key,md,())
            placed = routemarkers.place(frame, obj, pavements, box, elev, chunks, left_hand,obstacles[key])
            if placed is not None:
                shields.append(placed)
        origin = (box[0], box[1], 0.)
        if french:
            import frroadmesh
            import euguardrails
            exits=[s for s in exits if euguardrails.country_at(frame,s['centre'])=='FR']
            overheads=[s for s in overheads if euguardrails.country_at(frame,s['centre'])=='FR']
            return frroadmesh.build_highways(exits,overheads,origin),None
        boards=None
        try:
            boards=travelboards.build_tile(md,frame,objects,context,box,elev,chunks,out_dir,vfs_dir,
                                          faces if faces is not None else {},exits+overheads+shields)
        except CancelledError:
            raise
        except Exception as error:
            log.warning('Welcome/recreation boards unavailable; other signs continue: %s',error)
        return (plazas.merge(plazas.merge(throughsigns.build(exits, overheads, origin, out_dir=out_dir, vfs_dir=vfs_dir, faces=faces), routemarkers.build(shields, origin, out_dir, vfs_dir, faces)),boards),
                milemarkers.build(miles, origin))
    except CancelledError:
        raise
    except Exception as error:
        # Keep provider outages, incomplete optional data or missing glyphs from blanking roads.
        now = time.monotonic()
        if now - source.warned >= 60.:
            source.warned = now
            log.warning('Highway signs unavailable; roads continue: %s: %s', type(error).__name__, error)
        return None, None
