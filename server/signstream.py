"""Highway signs (from cody196's PR #363): optional scenery built per road tile after the tile's roads were sent,
never part of their collision or readiness. A sign tile is sent as a `roads_tile` with key "s<tx>_<ty>" and the
fields exits / mileposts / merges / speeds (render-only shapes, pooled slots); the mod's highwaySigns setting hides them.

Every guide sign face is drawn to the US MUTCD (green guide panels, Interstate / US / state shields, the yellow merge
diamond, Interstate mile markers): those are built where signstates finds a US state (BNE_SIGNS_WORLD=1: everywhere,
for tests), elsewhere no sign data is asked for. The speed-limit signs (speedsigns.py, field speeds: the AI's limit, in
each region's style) are built everywhere. On German Autobahnen the German guide signs (deautobahn.py, field autobahn:
the RWBA chain at every exit, Kreuz and Dreieck from the sign text mapped in OpenStreetMap) where Germany's shards
carry it."""
from runtimeprofiler import TileJobs
import fast
import functools
import json
import logging
import os
import time

import numpy as np

import bgsigns
import highwaysigns
import mergesigns
import roadmesh
import roads
import signstates
import deautobahn
import dirsigns
import speedsigns
import roadsigns
import staging

log = logging.getLogger('earthd.signs')
KINDS = ('exits', 'mileposts', 'merges', 'speeds', 'dirs', 'rsigns', 'autobahn')
WORKERS = 1                     # sign tiles in flight per connection (Tracker): a road tile waits behind one at most
WORLD = os.environ.get("BNE_SIGNS_WORLD") == "1"


def _short():
    """A part of a sign tile failed (the tile goes on without it): its build is short, not kept in the revisit cache
    (blockworker.signs_tile)."""
    import revisit
    revisit.fault(here=True)


def shape_files(aid, tx, ty):
    return {kind: f'{kind}_{aid}_{tx}_{ty}.cdae' for kind in KINDS}


def write_tile(out_dir, vfs_dir, aid, tx, ty, meshes, dirs_faces=None):
    x, y, _, _ = roads.tile_bbox(tx, ty)
    data = {'v': roads.VERSION, 'chunks': []}
    for kind, mesh in zip(KINDS, meshes):
        if mesh is None:
            continue
        name = shape_files(aid, tx, ty)[kind]
        roadmesh.write(os.path.join(out_dir, name), mesh)
        data[kind] = {'shape': f'{vfs_dir}/{name}', 'pos': [x, y, 0.]}
    if dirs_faces:                  # the direction boards' pictures: the mod makes their Materials first (dirsigns.lua)
        data['dirs_faces'] = dirs_faces
    # An empty replacement is intentional: it retires signs from an older index.
    name = f'signs_{aid}_{tx}_{ty}.json'
    path = os.path.join(out_dir, name)
    tmp = staging.tmp_for(path)
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(json.dumps(data, separators=(',', ':')))
    staging.replace(tmp, path)
    return f'{vfs_dir}/{name}', sum(1 for kind in KINDS if kind in data)


def _tile_corners(frame, box):
    x0, y0, x1, y1 = box
    lat, lon, _ = frame.enu_to_geodetic(np.array([x0, x1]), np.array([y0, y1]), 0.)
    return lat, lon


def _in_us(lat, lon):
    return bool((signstates.states(lat, lon) != '').any())


def uses_us_guides(frame, tx, ty):
    return WORLD or _in_us(*_tile_corners(frame, roads.tile_bbox(tx, ty)))


def build_tile(md, frame, aid, tx, ty, elev, out_dir, vfs_dir, urban=None, widths=None,
               left_hand=False, mph=True, country=None, dirs=False, rsigns=False, dej=False, towns=None,
               route_snapshot=None):
    source = getattr(md, 'highway_signs', None)
    if source is None:
        return None
    box = roads.tile_bbox(tx, ty)
    x0, y0, x1, y1 = box
    la, lo = _tile_corners(frame, box)
    us = _in_us(la, lo)
    context = source.context(urban, widths)
    feats = context.around(np.c_[lo, la])
    # Conservative deck footprints exclude ground signs on/under overpasses without
    # rebuilding road meshes or solving bridge heights in this optional queue.
    decks = []
    for i, spec in enumerate(roads.bridge_specs(feats)):
        if spec is None:
            continue
        for ring in roads.bridge_parts(feats, i):
            if len(ring) >= 2:
                pts = np.column_stack(frame.geodetic_to_enu(ring[:, 1], ring[:, 0], 0.))
                decks.append({'deck': True, 'n': pts, 'w': spec.width})
    # German Autobahn signs: a tile in Germany (real borders, behind a box) whose shards carry the German block
    german = _german(source, frame, tx, ty)
    autobahn = _autobahn(md, frame, tx, ty, elev, context, left_hand) if german else None
    speeds = _speeds(frame, tx, ty, elev, context, decks, left_hand, mph, speedsigns.style(country, us), dej, towns,
                     country)
    if str(country or '').upper() in bgsigns.COUNTRIES:      # (its bend boards and rail beacons; the towns' boards are
        # townentry's, and none stand with Settings > World > Town signs off)
        speeds = bgsigns.merge(speeds, _bulgaria(frame, tx, ty, elev, context, decks, left_hand))
    dir_mesh, dir_faces = (_dirs(md, frame, tx, ty, elev, context, decks, left_hand, mph, out_dir, vfs_dir, aid,
                                 autobahn=german) if dirs else (None, {}))
    rsign_mesh = _rsigns(md, frame, tx, ty, elev, context, decks, left_hand, mph, country) if rsigns else None
    import busstationsign               # the bus stations' name signs (on whether or not the direction boards are)
    if dirs and os.environ.get("BNE_NVDB_SIGNS") == "on":
        import nvdb_signs
        nvdb_mesh, nvdb_faces = _optional('Norwegian NVDB signs', nvdb_signs.build_tile, md, frame, (x0, y0, x1, y1),
                                           elev, decks, out_dir, vfs_dir)
        if nvdb_mesh is not None:
            dir_mesh, dir_faces = busstationsign.merge(dir_mesh, nvdb_mesh), {**dir_faces, **nvdb_faces}
    bus_mesh, bus_faces = _optional('Bus station signs', busstationsign.sign_tile, md, frame, tx, ty, elev, out_dir,
                                    vfs_dir, country)
    if bus_mesh is not None:
        dir_mesh, dir_faces = busstationsign.merge(dir_mesh, bus_mesh), {**dir_faces, **bus_faces}
    import railstationsign              # the railway stations' name boards, platform plates and halls' names
    rail_mesh, rail_faces = _optional('Rail station signs', railstationsign.sign_tile, md, frame, tx, ty, elev, out_dir,
                                      vfs_dir, country)
    if rail_mesh is not None:
        dir_mesh, dir_faces = busstationsign.merge(dir_mesh, rail_mesh), {**dir_faces, **rail_faces}
    import sebusstops                   # Sweden's bus stop signs: E22 and the stop's name on a pole at the kerb
    if sebusstops.wanted(country):
        stop_mesh, stop_faces = _optional('Bus stop signs', sebusstops.sign_tile, md, frame, tx, ty, elev, out_dir,
                                          vfs_dir, context, decks, country, left_hand)
        if stop_mesh is not None:
            dir_mesh, dir_faces = busstationsign.merge(dir_mesh, stop_mesh), {**dir_faces, **stop_faces}
    import localpoi
    if localpoi.enabled():
        import localpoisign             # the hiking guideposts' plates and arrows, the information boards and maps
        poi_mesh, poi_faces = _optional('Local POI signs', localpoisign.sign_tile, md, frame, tx, ty, elev, out_dir,
                                        vfs_dir, country, urban, widths, left_hand)
        if poi_mesh is not None:
            dir_mesh, dir_faces = busstationsign.merge(dir_mesh, poi_mesh), {**dir_faces, **poi_faces}
    import euguardrails
    french = False
    if euguardrails.enabled():
        import countrybounds
        # The anchor may be across the border: select the tile, then filter
        # every French assembly at its actual position in highwaysigns.
        samples = [frame.enu_to_geodetic(x, y, 0.) for x, y in
                   ((x0, y0), (x0, y1), (x1, y0), (x1, y1), ((x0 + x1) / 2, (y0 + y1) / 2))]
        french = 'FR' in countrybounds.bundled().codes_at([(la, lo) for la, lo, _ in samples])
    if not (WORLD or us or french):
        # (not the US: no guide signs)
        return write_tile(out_dir, vfs_dir, aid, tx, ty, (None, None, None, speeds, dir_mesh, rsign_mesh, autobahn), dir_faces)
    exits, miles = highwaysigns.build_tile(md, frame, tx, ty, elev, decks, left_hand, mph, urban, widths, french=french,
                                         out_dir=out_dir, vfs_dir=vfs_dir, faces=dir_faces, route_snapshot=route_snapshot)
    merges = None if french else mergesigns.build_tile(frame, tx, ty, [feats], elev, decks, urban, widths, left_hand, context)
    return write_tile(out_dir, vfs_dir, aid, tx, ty, (exits, miles, merges, speeds, dir_mesh, rsign_mesh, autobahn), dir_faces)


_warned = -float('inf')
_bg_warned = -float('inf')


def _bulgaria(frame, tx, ty, elev, context, decks, left_hand):
    """bgsigns.build_tile, or None: optional scenery never stops the other signs."""""
    global _bg_warned
    try:
        box = roads.tile_bbox(tx, ty)
        import navgraph
        return bgsigns.build_tile(frame, box, elev, bgsigns.roads_near(frame, box, context, left_hand),
                                  context.urban, decks,
                                  rail_lines=bgsigns.rail_crossings(frame, box, context),
                                  country_at=navgraph.border_country)
    except Exception as error:
        _short()                # (the tile without them is not kept: built again with them, as _speeds)
        now = time.monotonic()
        if now - _bg_warned >= 60.:
            _bg_warned = now
            log.warning('Bulgarian signs unavailable; roads continue: %s: %s', type(error).__name__, error)
        return None


def _speeds(frame, tx, ty, elev, context, decks, left_hand, mph, face, de_on=False, towns=None, country=None):
    """speedsigns.build_tile, or None: optional scenery never stops the other signs (towns: the town signs' towns,
    townentry.Towns.town_state, when they are on)."""
    global _warned
    try:
        return speedsigns.build_tile(frame, tx, ty, elev, context, decks, left_hand, mph, face, de_on=de_on,
                                     towns=towns, country=country)
    except Exception as error:
        _short()
        now = time.monotonic()
        if now - _warned >= 60.:
            _warned = now
            log.warning('Speed-limit signs unavailable; roads continue: %s: %s', type(error).__name__, error)
        return None


def _rsigns(md, frame, tx, ty, elev, context, decks, left_hand, mph, country):
    """roadsigns.build_tile, or None: optional scenery never stops the other signs."""
    global _warned_rsigns
    try:
        return roadsigns.build_tile(md, frame, tx, ty, elev, context, decks, left_hand, mph, country)
    except Exception as error:
        _short()
        now = time.monotonic()
        if now - _warned_rsigns >= 60.:
            _warned_rsigns = now
            log.warning('Road signs unavailable; roads continue: %s: %s', type(error).__name__, error,
                        exc_info=True)
        return None


_warned_rsigns = -float('inf')


def _dirs(md, frame, tx, ty, elev, context, decks, left_hand, mph, out_dir, vfs_dir, aid=None, autobahn=False):
    """dirsigns.build_tile: (mesh, faces) or (None, {}): optional scenery never stops the other signs."""
    global _warned_dirs
    try:
        return dirsigns.build_tile(md, frame, tx, ty, elev, context, decks, left_hand, mph, out_dir, vfs_dir, aid=aid,
                                   autobahn=autobahn)
    except Exception as error:
        _short()
        now = time.monotonic()
        if now - _warned_dirs >= 60.:
            _warned_dirs = now
            log.warning('Direction signs unavailable; roads continue: %s: %s', type(error).__name__, error,
                        exc_info=True)
        return None, {}


_warned_dirs = -float('inf')

def _optional(what, build, *args, **kw):
    """build(*args, **kw), or (None, {}) when it fails: a station's signs never cost a road tile its other signs."""
    global _warned_optional
    try:
        return build(*args, **kw)
    except Exception as error:
        _short()
        now = time.monotonic()
        if now - _warned_optional >= 60.:
            _warned_optional = now
            log.warning('%s unavailable; roads continue: %s: %s', what, type(error).__name__, error, exc_info=True)
        return None, {}


_warned_optional = -float('inf')
_warned_de = -float('inf')


def _german(source, frame, tx, ty):
    """Whether the tile gets German Autobahn signs (and its direction boards step back on motorways): in Germany, with
    the German block in its shards; never raises."""
    global _warned_de
    try:
        return deautobahn.german_tile(frame, tx, ty) and deautobahn.data_here(source, frame, tx, ty)
    except Exception as error:
        _short()
        now = time.monotonic()
        if now - _warned_de >= 60.:
            _warned_de = now
            log.warning('German Autobahn signs unavailable; roads continue: %s: %s', type(error).__name__, error)
        return False


def _autobahn(md, frame, tx, ty, elev, context, left_hand):
    """deautobahn.build_tile's mesh, or None: optional scenery never stops the other signs."""
    global _warned_de
    try:
        mesh, boards = deautobahn.build_tile(md, frame, tx, ty, elev, context, left_hand)
        if boards:
            log.debug('autobahn signs %s,%s: %d boards', tx, ty, len(boards))
        return mesh
    except Exception as error:
        _short()
        now = time.monotonic()
        if now - _warned_de >= 60.:
            _warned_de = now
            log.warning('German Autobahn signs unavailable; roads continue: %s: %s', type(error).__name__, error,
                        exc_info=True)
        return None


def _publish_sign(s, build, aid, tx, ty):
    """Worker thread: build a sign tile, read inline JSON, and prepare pooled shape links/warm reads
    off the event loop before delivery."""
    result = build(aid, tx, ty)
    if result is None or s is None:
        return result
    path, _n = result
    out_dir = getattr(s, 'out_dir', None)
    data = staging.inline_raw(out_dir, path) if out_dir else None
    pre = staging.Inlined(result, data)
    if data is not None and getattr(s, 'matslots', None) is not None:
        files = {k: v for k, v in shape_files(aid, tx, ty).items() if k in data}
        pre.prepared = staging.prepare_shape_files(s, files)
    return pre


class Tracker:
    """Bounded sign jobs for ready road tiles; old results cannot survive reset/rebase."""
    def __init__(self):
        self.aid = None
        self.sent, self.stale = set(), set()
        self.jobs, self.retry = {}, {}
        self.pool = None
        self.revision = 0
        self.closed = False
        self.wanted = set()
        self.version = None

    def close(self):
        self.closed = True
        for future in self.jobs.values():
            future.cancel()
        self.jobs.clear()
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)

    def refresh(self):
        self.revision += 1
        self.stale.update(self.sent)
        self.retry.clear()

    def on_pose(self, conn, aid, x, y, loop, build, ready, version=None):
        """ready: the road tiles the mod has (roads.Tracker.sent); version: the sign data's build known now
        (SignTags.known(): no network): a new one rebuilds the tiles sent."""
        fast.require(551, "sign_tiles")
        jobs, drops = fast._ef.sign_tiles(self, aid, (x, y), ready, version, roads.TILE, roads.DROP_M,
                                          WORKERS, time.monotonic())
        for key in drops:
            conn.send({'type': 'roads_drop', 'anchorId': aid, 'key': f's{key[0]}_{key[1]}'})
        if jobs and self.pool is None:
            self.pool = TileJobs(WORKERS, 'highway-signs')
        for key in jobs:
            job = functools.partial(_publish_sign, getattr(conn, 's', None), build)
            future = loop.run_in_executor(self.pool, job, aid, *key)
            self.jobs[aid, key] = future
            future.add_done_callback(lambda f, a=aid, k=key, r=self.revision: self._built(conn, a, k, r, f))

    def _built(self, conn, aid, key, revision, future):
        self.jobs.pop((aid, key), None)
        if future.cancelled():
            return
        try:
            result = future.result()
        except Exception:
            if fast._ef.sign_result(self, aid, key, revision, True, None, time.monotonic()):
                log.warning('Highway signs %s unavailable; road tile retained', key, exc_info=True)
            return
        pre = result if isinstance(result, staging.Inlined) else None
        if pre is not None:
            result = pre.res
        n = result[1] if result is not None else None
        if not fast._ef.sign_result(self, aid, key, revision, False, n, time.monotonic()):
            return
        path, n = result
        data = pre.data if pre is not None else staging.inline_json(conn.s.out_dir, path)
        message = {'type': 'roads_tile', 'anchorId': aid, 'key': f's{key[0]}_{key[1]}',
                   'path': path, 'n': n}
        if data is not None:
            message['data'] = data
        pool = pre.pool if pre is not None and pre.prepared is not None else getattr(conn.s, 'pool_shapes', None)
        if pool is not None and data is not None:
            # Old optional mesh files may remain on disk after an empty replacement.
            # Pool only the fields in this tile, never those stale files.
            files = {k: v for k, v in shape_files(aid, *key).items() if k in data}
            slots = pool(conn, files)
            if slots:
                message['slots'] = slots
        conn.send(message)
        self.sent.add(key)
        self.stale.discard(key)
