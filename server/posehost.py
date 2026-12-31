"""Temporary event-loop adapter. Run services between native decisions, always sampling
the next prerequisite after the previous call (even one pose can finish a tracker job).
"""
import asyncio
import functools
from collections import namedtuple

import fast


_Motion = namedtuple("_Motion", "vx vy teleport_pending")


def require():
    fast.require(743, "pose flow")
    fast.require_abi("POSE_FLOW_ABI", 1, "pose flow")
    for name in ("motion", "hold", "behind", "check", "priority", "moving", "release", "map", "zoom",
                 "pause", "ready", "visible", "camera", "eye", "foci"):
        if not callable(getattr(fast._ef, "pose_" + name, None)):
            raise fast.NativeMissing(f"Missing pose flow kernel pose_{name}. {fast.REBUILD}")


def _motion(c, s, msg, vx, vy, now, e):
    c.vel = vx, vy
    t = now()
    active = c.active
    if vars(c).get("intent") is None or getattr(c, "intent_aid", None) != active:
        c.intent = e.reachmod.Intent()
        c.intent_aid = active
    c.intent.feed(t, vx, vy)
    ef = fast._ef
    sample = _Motion(vx, vy, bool(getattr(c, "teleport_pending", False)))
    speed, record, is_fast = ef.pose_motion(sample, t, getattr(s, "fast_at", -1e9), e.FAST_BASE_V, e.FAST_KEEP_S)
    s.speed = speed
    if record:
        s.fast_at = t
    s.fast = is_fast
    c.hold_boost(msg.get("guardHold") is True)
    c.catch_up(speed)
    if not s.boost_on or c.catchup:
        return
    start = getattr(c, "boost_t0", 0.)
    age = now() - start
    has_map = s.mapdata is not None
    moving = ef.pose_moving(speed, age, e.BOOST_MOVE_MS, e.BOOST_GRACE_S)
    if moving and has_map:
        moving = ef.pose_ready(c.roads.progress(), False)
    full = bool(s.boost_full)
    # Full loading checks the roads again, even if the movement query just ran.
    done = full and (not has_map or ef.pose_ready(c.roads.progress(), False))
    loaded = full and getattr(c, "far_done_at", 0.) > start and not c.far_loading()
    reason = ef.pose_release(full, moving, done, loaded, age, (e.BOOST_MAX_S, e.BOOST_FULL_MAX_S))
    if reason:
        s.load_boost(False, reason)


def _view(c, s, msg, aid, x, y, now, e):
    cam = msg.get("cam")
    if isinstance(cam, dict):
        c.cam, c.cam_aid = cam, aid
    active = aid == c.active
    ef = fast._ef
    view = ef.pose_camera(cam, c.focus, e.VIEW_AWAY_M) if active else None
    c.view_at = view
    c.foci = ef.pose_foci(msg.get("foci"), e.FOCI_MAX, e.FOCI_RANGE_M, e.FOCI_R_MAX_M) if active else ()
    if s.horizon:
        ef.pose_eye(c, s.anchors[aid].frame, *(view or (x, y)), msg, vars(e))
    hint = getattr(c, "focus_hint", None)
    if hint is not None:
        if hint[0] == aid and active and now() < hint[4]:
            c.view_at = hint[1], hint[2]
            c.eye = hint[3]
        elif now() >= hint[4]:
            c.focus_hint = None


def _map(c, s, msg, now):
    c.following = msg.get("follow") is not False
    c.map_view = msg.get("view") is True
    c.map_open = msg.get("map") is True
    opened = c.map_view or c.map_open
    split = bool(getattr(c, "map_split", False))
    action, delay = fast._ef.pose_map(opened, split, now() if opened and not split else 0.,
                                     getattr(c, "map_split_try", 0.))
    if action is True:
        c.map_split_try = now() + delay
        c.map_split = s.split_boost(True, "3D map")
    elif action is False:
        c.map_split = False
        s.split_boost(False, "3D map closed")
    return opened


def _far(c, s, opened, now, e):
    ef = fast._ef
    if opened and c.eye:
        eye = float(c.eye)
        update, ratio = ef.pose_zoom(eye, getattr(c, "zoom_ref", None), e.MAP_ZOOM_RAMP_K, getattr(c, "lod_ramp", 1.))
        if ratio is not None:
            c.lod_ramp = e.MAP_RAMP_START
        if update:
            c.zoom_ref = eye
        if ratio is not None:
            e.log.info("3D map: zoomed in x%.0f, coarse first", ratio)
    c._far().pose(c, s)
    if c.teleport_pending:
        if ef.pose_pause(now() - c.teleport_t0, e.TELEPORT_PAUSE_MAX_S):
            c.refresh_status()
            return False
        c.teleport_pending = False
        c.unabandon_old()
        c.wake.set()
    return True


def _frame(s, aid):
    anchor = s.anchors.get(aid)
    return anchor.frame if anchor is not None else None


def _roads(c, s, aid, pos, msg, tree, e):
    tr = c.roads
    kw = dict(vel=c.vel, ground_busy=c.terrain_wait > 0, view=c.view_at, foci=c.foci)
    if getattr(tr, "geo", False):
        frame = _frame(s, aid)
        if msg.get("skinReceipts"):
            tr.confirm_skins(aid, msg["skinReceipts"])
        tr.deck_first = e.deckspansmod.wait_keys(msg.get("deckWait"))
        tr.on_pose(c, aid, *pos, asyncio.get_running_loop(), s.build_roads_geo, **kw, frame=frame, tree=tree)
        ready = tr.ready_tiles(frame, *pos, e.roadsmod.SEND_M) if frame is not None else set()
    else:
        tr.on_pose(c, aid, *pos, asyncio.get_running_loop(), s.build_roads_tile, **kw)
        ready = tr.sent
    s.osm_fuel_want(c, aid, getattr(tr, "car", ()))
    src = getattr(s.mapdata, "highway_signs", None)
    if src is not None and c.signs_on:
        version = src.tags.known()
        c.signs.on_pose(c, aid, *pos, asyncio.get_running_loop(), s.build_signs_tile, ready, version=version)


def _buildings(c, s, aid, pos):
    ef = fast._ef
    ef.world_building_reach(c)
    geo = c.far_geo
    kw = dict(view=c.view_at, frame=_frame(s, aid))

    def run(name, tile=None):
        build = getattr(s, tile) if tile and not geo else c.build_far_geo(name)
        getattr(c, name).on_pose(c, aid, *pos, asyncio.get_running_loop(), build, **kw)

    def complete(tr):
        return ef.pose_ready(tr.progress(), False)

    run("bldfar", "build_far_bld_tile")
    if c.far_first_pending():
        return
    packs = c.bldpack
    if packs is not None:
        run("bldpack")
    far = c.bldfar
    near_done = complete(far) and (packs is None or complete(packs))
    sky = c.bldsky
    if sky is not None and near_done:
        run("bldsky", "build_sky_tile")
        if c.bldhz is not None and c.bldhz.send_m > 0 and complete(sky):
            run("bldhz")
    if c.brfar is not None and complete(far):
        run("brfar", "build_far_bridge_tile")


def _trackers(c, aid, msg, tree, e):
    if aid != c.active:
        return
    view, s, pos = c.map_view, c.s, tuple(map(float, c.focus))
    visible = fast._ef.pose_visible
    if visible(c.eye_clearance() if view else None, e.MAP_DETAIL_EYE_M):
        if s.mapdata is not None:
            _roads(c, s, aid, pos, msg, tree, e)
        if c.turbine_geo:
            at, frame = c.view_at, _frame(s, aid)
            if frame is not None:
                c.turbines.on_pose(c, aid, *pos, asyncio.get_running_loop(), s.build_turbines_geo, view=at, frame=frame)
        if getattr(c, "plant_geo", False):
            at, frame = c.view_at, _frame(s, aid)
            if frame is not None:
                c.plants.on_pose(c, aid, *pos, asyncio.get_running_loop(), s.build_plants_geo, view=at, frame=frame)
        service = s.veg
        if service is not None:
            frame = _frame(s, aid)
            if frame is not None:
                ll = frame.enu_to_geodetic(*pos, 0.)
                service.warm_around(float(ll[0]), float(ll[1]))
            tr = c.veg
            build = c.build_veg_geo if tr.geo else c.build_veg_tile
            foci = [f for f in c.foci if f[3]]
            tr.on_pose(c, aid, *pos, asyncio.get_running_loop(), build, view=c.view_at, frame=frame, tree=tree, foci=foci)
    if visible(c.eye_clearance() if view else None, e.MAP_BUILDINGS_EYE_M) and s.buildings:
        _buildings(c, s, aid, pos)


def _traffic(c, aid):
    if not c.traffic_on or aid != c.active or c.map_view or not c.nav_may_start(aid):
        return
    s, pos = c.s, tuple(map(float, c.focus))
    kw = dict(view=c.view_at, frame=_frame(s, aid))
    tr, build = c.distant_traffic, s.build_traffic_geo
    tr.on_pose(c, aid, *pos, asyncio.get_running_loop(), build, **kw)
    if fast._ef.pose_ready(tr.progress(), True):
        far = functools.partial(build, far=True)
        c.distant_traffic_far.on_pose(c, aid, *pos, asyncio.get_running_loop(), far, **kw)


def apply(c, msg, e):
    s, now, aid = c.s, e.time.monotonic, msg.get("anchorId")
    c.slots_gone(msg.get("slotsGone"))
    held = msg.get("held")
    if isinstance(held, (list, dict)):
        values = held.values() if isinstance(held, dict) else held
        c.held = {int(a) for a in values if isinstance(a, (int, float)) and not isinstance(a, bool)}
    s.claim_sessions(c, msg.get("sessions"))
    lat, lon = msg.get("lat"), msg.get("lon")
    c.weather.on_pose(c, lat, lon)
    feed = getattr(s, "feed", None)
    if feed is not None:
        feed.publish(lat, lon, msg.get("speed"), msg.get("vx"), msg.get("vy"), aid)
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        c.pose_ll = float(lat), float(lon)
        if s.surface is not None:
            s.surface.prefetch(*c.pose_ll)

    anchors = s.anchors
    if aid in anchors and (c.active is None or aid > c.active):
        c.commit_anchor(aid)
    x, y, vx, vy = (e._num(msg, k, 0.) for k in ("x", "y", "vx", "vy"))
    if aid == c.active:
        c.focus = x, y
        c.pz = e._num(msg, "z", 0.)
    elif aid in anchors and c.active in anchors:
        # A late packet updates the focus in the active frame but keeps its source anchor.
        xyz = anchors[aid].frame.enu_to_ecef(x, y, 0.)
        v = anchors[c.active].frame.ecef_to_enu(*xyz)
        c.focus = float(v[0]), float(v[1])
    else:
        return
    _motion(c, s, msg, vx, vy, now, e)
    _view(c, s, msg, aid, x, y, now, e)
    c._pose_ground(aid, x, y, vx, vy, msg)
    opened = _map(c, s, msg, now)
    tree = c._pose_blocks(aid)
    if not _far(c, s, opened, now, e):
        return
    c._pose_refresh(aid, tree)
    _trackers(c, aid, msg, tree, e)
    c._pose_nav(aid)
    _traffic(c, aid)
    if aid == c.active:
        c.send_progress(aid)
    c.refresh_status()
    c.credits.poke(c)
