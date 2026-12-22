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
import json
import logging
import os
import time

import numpy as np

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


def build_tile(md, frame, aid, tx, ty, elev, out_dir, vfs_dir, urban=None, widths=None,
               left_hand=False, mph=True, country=None, dirs=False, rsigns=False, dej=False, towns=None, replacements=(),
               templates=None):
    source = getattr(md, 'highway_signs', None)
    if source is None:
        return None
    x0, y0, x1, y1 = roads.tile_bbox(tx, ty)
    la, lo, _ = frame.enu_to_geodetic(np.array([x0, x1]), np.array([y0, y1]), 0.)
    us = bool((signstates.states(la, lo) != '').any())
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
    import plsigns
    pl = None
    if replacements or (rsigns and plsigns.covers(frame, (x0, y0, x1, y1))):
        import plstock
        pl = plstock.Nearby(replacements, templates=templates)
    speeds = _speeds(frame, tx, ty, elev, context, decks, left_hand, mph, speedsigns.style(country, us), dej, towns, pl)
    dir_mesh, dir_faces = (_dirs(md, frame, tx, ty, elev, context, decks, left_hand, mph, out_dir, vfs_dir, aid,
                                 autobahn=german) if dirs else (None, {}))
    rsign_mesh = _rsigns(md, frame, tx, ty, elev, context, decks, left_hand, mph, country, pl) if rsigns else None
    import busstationsign               # the bus stations' name signs (on whether or not the direction boards are)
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
                                         out_dir=out_dir, vfs_dir=vfs_dir, faces=dir_faces)
    merges = None if french else mergesigns.build_tile(frame, tx, ty, [feats], elev, decks, urban, widths, left_hand, context)
    return write_tile(out_dir, vfs_dir, aid, tx, ty, (exits, miles, merges, speeds, dir_mesh, rsign_mesh, autobahn), dir_faces)


_warned = -float('inf')


def _speeds(frame, tx, ty, elev, context, decks, left_hand, mph, face, de_on=False, towns=None, pl=None):
    """speedsigns.build_tile, or None: optional scenery never stops the other signs (towns: the town signs' towns,
    townentry.Towns.town_state, when they are on)."""
    global _warned
    try:
        return speedsigns.build_tile(frame, tx, ty, elev, context, decks, left_hand, mph, face, de_on=de_on,
                                     towns=towns, pl=pl)
    except Exception as error:
        _short()
        now = time.monotonic()
        if now - _warned >= 60.:
            _warned = now
            log.warning('Speed-limit signs unavailable; roads continue: %s: %s', type(error).__name__, error)
        return None


def _rsigns(md, frame, tx, ty, elev, context, decks, left_hand, mph, country, pl=None):
    """roadsigns.build_tile, or None: optional scenery never stops the other signs."""
    global _warned_rsigns
    try:
        return roadsigns.build_tile(md, frame, tx, ty, elev, context, decks, left_hand, mph, country, pl=pl)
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


def _replacements_by_tile(published, frame):
    import dmath
    import dnp
    import geotiles
    import plstock

    buckets = {}
    for key, rows in sorted(published.items()):
        if frame is not None:
            # The Forest rows use the geotile frame. Match in the sign tile's current anchor frame.
            rot, offset, shear = geotiles.placement(geotiles.frame(*key), frame, (0., 0., 0.))
            points = np.asarray([row[1:4] for row in rows])
            placed = dnp.matmul(points, rot.T) + offset + np.outer(points[:, 2], shear)
            yaw = dmath.degrees(dmath.atan2(rot[1, 0], rot[0, 0]))
            rows = [(row[0], round(float(x), 3), round(float(y), 3), 0., round(row[4] + yaw, 2))
                    for row, (x, y, _) in zip(rows, placed)]
        for row in rows:
            for tile in roads.tiles_near(row[1], row[2], plstock.POST_REACH):
                buckets.setdefault(tile, []).append(row)
    return {key: tuple(rows) for key, rows in buckets.items()}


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
        self.road_rows = {}
        self.replacements = {}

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

    def _sync_road_signs(self, conn, aid):
        tracker = getattr(conn, 'roads', None)
        read_rows = getattr(tracker, 'published_polish_signs', None)
        published = read_rows() if read_rows is not None else {}
        if aid == self.aid and published == self.road_rows:
            return
        before = self.replacements
        self.road_rows = published
        self.replacements = _replacements_by_tile(published, getattr(tracker, 'frame', None)) if published else {}
        for key in before.keys() | self.replacements.keys():
            if before.get(key) != self.replacements.get(key):
                if key in self.sent:
                    self.stale.add(key)
                self.retry.pop(key, None)

    def on_pose(self, conn, aid, x, y, loop, build, ready, version=None):
        """ready: the road tiles the mod has (roads.Tracker.sent); version: the sign data's build known now
        (SignTags.known(): no network): a new one rebuilds the tiles sent."""
        fast.require(551, "sign_tiles")
        self._sync_road_signs(conn, aid)
        jobs, drops = fast._ef.sign_tiles(self, aid, (x, y), ready, version, roads.TILE, roads.DROP_M,
                                          WORKERS, time.monotonic())
        for key in drops:
            conn.send({'type': 'roads_drop', 'anchorId': aid, 'key': f's{key[0]}_{key[1]}'})
        if jobs and self.pool is None:
            self.pool = TileJobs(WORKERS, 'highway-signs')
        for key in jobs:
            rows = self.replacements.get(key, ())
            args = (*key, rows) if rows else key
            future = loop.run_in_executor(self.pool, build, aid, *args)
            self.jobs[aid, key] = future
            future.add_done_callback(lambda f, a=aid, k=key, r=self.revision, p=rows: self._built(conn, a, k, r, f, p))

    def _built(self, conn, aid, key, revision, future, replacements=()):
        self.jobs.pop((aid, key), None)
        if future.cancelled():
            return
        if not self.closed and aid == self.aid:
            self._sync_road_signs(conn, aid)
            if self.replacements.get(key, ()) != replacements:
                future.exception()
                return
        try:
            result = future.result()
        except Exception:
            if fast._ef.sign_result(self, aid, key, revision, True, None, time.monotonic()):
                log.warning('Highway signs %s unavailable; road tile retained', key, exc_info=True)
            return
        n = result[1] if result is not None else None
        if not fast._ef.sign_result(self, aid, key, revision, False, n, time.monotonic()):
            return
        path, n = result
        data = staging.inline_json(conn.s.out_dir, path)
        message = {'type': 'roads_tile', 'anchorId': aid, 'key': f's{key[0]}_{key[1]}',
                   'path': path, 'n': n}
        if data is not None:
            message['data'] = data
        pool = getattr(conn.s, 'pool_shapes', None)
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
