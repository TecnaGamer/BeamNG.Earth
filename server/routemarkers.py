"""Standalone Interstate/US shields in the existing optional sign stream."""
import numpy as np
import exitsigns as signs
import signroads
import roads
import throughsigns
import highwayroutes

QUERY_MARGIN = 100.


def _native():
    import fast
    fast.require(735, 'route markers')
    if getattr(fast._ef, 'ROUTE_MARKER_ABI', None) != 1:
        raise fast.NativeMissing(f'route markers need ROUTE_MARKER_ABI 1: {fast.REBUILD}')
    return fast._ef


def _layout(extra):
    rows = []
    for route in extra['routes']:
        panel = highwayroutes.current_panel(route)
        template = highwayroutes.registry()['templates'].get(panel.get('template'), {})
        rows.append((panel['kind'] == 'state' or bool(template.get('image')), template.get('aspect', 1.),
                     bool(panel.get('direction')), bool(panel.get('modifier') and template.get('modifier_plaque', True))))
    return _native().marker_layout(rows)


def panel_layout(extra):
    return _layout(extra)[:2]


def dimensions(extra):
    return _layout(extra)[2:]


def source_pavements(frame, obj, context, left_hand=False):
    return context.pavements(frame, np.asarray(obj['roadside']['approach']), left_hand)


def place(frame, obj, pavements, box, elev, chunks=(), left_hand=False, obstacles=None):
    extra = obj['roadside']
    point = signs._xy(frame, [[obj['lon'], obj['lat']]])[0]
    native = _native()
    if not native.marker_query(point, tuple(box), QUERY_MARGIN):
        return None
    polygons = signs._outlines(pavements)
    walks = []
    for _, sp, line, width in pavements:
        for side in getattr(sp, 'sides', ()):
            poly = native.marker_walk(line[:, :2].tolist(), signroads.cross(line).tolist(), side, width, sp.walk)
            walks.append(np.asarray(poly, float))
    if walks:
        polygons=signroads.Outlines([*polygons,*walks])
    approach = signs._xy(frame, extra['approach'])
    source_near = signs._nearest(point, [('', None, approach, 0)])
    if source_near is None:
        return None
    direction = source_near[7]
    choices, projections = [], []
    for row in pavements:
        fid, sp, line, width = row
        if sp.link:
            continue
        wid = signs._way_id(fid)
        if wid is not None and wid != extra['main_id']:
            continue
        near = signs._nearest(point, [row])
        if near is not None:
            choices.append((near[0], str(fid), near[7], (sp.dir or 1) if sp.oneway else None))
            projections.append((near, width))
    match = native.marker_road(direction, choices, bool(left_hand))
    if match is None:
        return None
    index, travel, right = match
    near, width = projections[index]
    # Suppress a station beside any crossing or driveway rather than moving it
    # into a corner. Same-axis continuation segments are harmless.
    for row in pavements:
        if signs._way_id(row[0]) == extra['main_id']:
            continue
        other = signs._nearest(near[6], [row])
        if other is not None and native.marker_crossing(other[0], other[7], travel):
            return None
    if signs._on_deck(near[6], chunks, 2.):
        return None
    cross = signroads.cross(near[3])
    k, t = near[4:6]
    panels, _, w, h = _layout(extra)
    mapped = point if extra.get('mapped_position') else None
    candidates, (paved, deck, obstacle) = native.marker_sites(near[6], right, cross[k:k+2], t, width, w, mapped)
    # Keep short-circuit order and all host queries outside the native planner.
    for position in candidates:
        centre = np.asarray(position, float)
        if (signs._clear(centre, paved, polygons) and not signs._on_deck(centre, chunks, deck)
                and (obstacles is None or obstacles.clear(centre, obstacle))):
            break
    else:
        return None
    if not roads.box_owns(box, centre[0], centre[1]):
        return None
    offsets = [y for y, _, _ in panels]
    points = native.marker_samples(centre, right, near[6], w, offsets)
    ground = [signs._ground_z(frame, elev, p) for p in points]
    heights = native.marker_heights(w, ground)
    if heights is None:
        return None
    bottom, bases = heights
    return dict(extra, id=obj['id'], centre=[*centre, ground[0]], travel=travel, width=w, height=h,
                bottom=bottom, bases=bases, posts=offsets)


class Mesh(throughsigns.Mesh):
    def __init__(self, origin=(0.,0.,0.), out_dir=None, vfs_dir=None, faces=None):
        super().__init__(origin)
        self.out_dir, self.vfs_dir = out_dir, vfs_dir
        self.faces = faces if faces is not None else {}
        self.materials = list(signs.GUIDE_MATERIALS)

    def route_shield(self, route, bottom_offset=0.):
        template=highwayroutes.registry()['templates'].get(route.get('template'),{})
        if route['kind'] != 'state' and (not route.get('modifier') or
                (template.get('renderer')=='existing_mesh' and route.get('modifier') in template.get('modifiers',()))):
            return super().route_shield(dict(route,number=route.get('display_number',route['number'])),bottom_offset)
        y,b,w,h=route['y'],route['bottom']+bottom_offset,route['width'],route['height']
        if self.out_dir is not None:
            import routefaces
            name,texture=routefaces.face(route,self.out_dir,self.vfs_dir)
            self.faces[name]=texture
            if name not in self.materials:
                self.materials.append(name)
            # One front, with a metal backing added by route_panel.
            ring=self.outline(w,b,h,.06,offset=y)
            profile=routefaces.contour(route.get('template')) if not route.get('modifier') or route.get('modifier') in template.get('modifiers',()) else None
            ring, triangles = profile if profile is not None else (ring, None)
            material = self.materials.index(name)
            for points, uv in _native().marker_art(ring, y, b, w, h, triangles):
                self.triangle(points, material)
                self.uv[-3:] = uv
        else:
            self.white_panel(w,b,h)
            self.guide_text(route.get('network','US:'+route.get('state','')),y,b+h*.76,h*.12,w*.9,black=True)
            self.guide_text(route['number'],y,b+h*.25,h*.4,w*.8,black=True)

    def result(self):
        result=super().result()
        return (*result[:3],self.materials,result[4]) if result is not None else None

    def white_panel(self, width, bottom, height, border=6, fill=1):
        self.rounded(width, bottom, height, .06, .05, 2, back=True, front=False)
        rings = [self.outline(width-2*m, bottom+m, height-2*m, max(.015,.06-m)) for m in (0., .025, .045)]
        border_faces, interior = _native().marker_borders(rings, border, fill)
        for points, material in border_faces:
            self.quad(points, material)
        for points in interior:
            self.triangle(points, fill)

    def support(self, sign):
        for lo, hi in _native().marker_supports(sign['posts'], sign['bases'], sign['bottom'], sign['height']):
            self.box(lo, hi, 2)

    def route_panel(self, sign):
        b = sign['bottom']
        routes = sign['routes']
        for route,(y,width,height) in zip(routes,panel_layout(sign)[0]):
            route=highwayroutes.current_panel(route)
            # Solid back and edge for a standalone shield (existing guide shields were face-only).
            start, first = len(self.p), len(self.t)
            template=highwayroutes.registry()['templates'].get(route.get('template'),{})
            self.route_shield(dict(route,y=y,bottom=b,width=width,height=height))
            # Triangles are appended in order. Earlier shields cannot reference
            # these new vertices, so the backing only needs this face's range.
            end = len(self.p)
            points = np.asarray(self.p[start:], float).tolist()
            back = _native().marker_backing(start, points, self.t[first:], self.origin, self.face)
            self.p.extend(np.asarray(back, float))
            self.t.extend((i, i+1, i+2) for i in range(end, end+len(back), 3))
            self.mi.extend([2]*(len(back)//3))
            self.uv.extend([(0., 0.)]*len(back))
            anchor = self.centre.copy()
            self.centre = anchor+self.right*y
            direction = route.get('direction')
            modifier = route.get('modifier')
            modifier_bottom, modifier_text, direction_bottom, direction_text = _native().marker_plaques(b, height)
            if modifier and template.get('modifier_plaque',True):
                self.white_panel(1.,modifier_bottom,.30)
                self.guide_text(modifier,0.,modifier_text,.16,.9,black=True)
            if direction:
                if route['kind'] == 'interstate':
                    self.white_panel(1.,direction_bottom,.36,border=1,fill=4)
                    self.guide_text(direction,0.,direction_text,.19,.86)
                else:
                    self.white_panel(1.,direction_bottom,.36)
                    self.guide_text(direction,0.,direction_text,.19,.86,black=True)
            self.centre = anchor

    def object(self, sign):
        self.centre = np.asarray(sign['centre'],float)
        travel = np.asarray(sign['travel'],float)
        self.face = np.r_[-travel,0.]
        self.right = np.array([travel[1],-travel[0],0.])
        self.support(sign)
        self.route_panel(sign)

def build(objects, origin, out_dir=None, vfs_dir=None, faces=None):
    mesh = Mesh(origin,out_dir,vfs_dir,faces)
    for obj in objects:
        mesh.object(obj)
    return mesh.result()
