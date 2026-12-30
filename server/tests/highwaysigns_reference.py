"""The highway signs' Python before the Rust ports of PRs #2411 to #2419, unchanged (dev 870f12a6b): one class for each
module of the server, with only the functions that changed. old() gives whole modules: a second copy of the server's
module, with these functions in the place of the ported ones, which import each other and never the ported modules."""
import builtins
import importlib.util
import re
import types
from collections import defaultdict
from pathlib import Path

import dmath
import dnp
import mapcells
import signcontext  # for a default argument of signroads, before the class below takes the name

SERVER = Path(__file__).resolve().parents[1]


class highwayroutes:
    def network(value):
        value = str(value or '').strip()
        aliases = registry()['aliases']
        value = aliases.get(value.upper(), value.upper())
        if value in registry()['networks']:
            return value
        parts=value.split(':')
        for end in range(len(parts)-1,1,-1):
            base=':'.join(parts[:end])
            if base in registry()['networks'] and all(p in registry()['modifiers'] for p in parts[end:]):
                return base
        return ''

    def _ref(value, net):
        value = str(value or '').strip().upper()
        if net=='US:I' and re.fullmatch(r'H-?[123]',value):
            value=value.replace('-','')
        pattern=registry()['networks'].get(net,{}).get('ref_pattern',r'\d{1,4}[A-Z]?')
        return value if re.fullmatch(pattern,value) else ''

    def _modifier(value):
        aliases=registry().get('modifier_aliases',{})
        return ' '.join(aliases.get(word,word) for word in str(value or '').upper().split())

    def recognize(tags, relations=(), state='', destination=False):
        """Relation-first. Way refs supplement only networks absent from relations.

        Bare numbers require network tags; SR/SH require state context. destination:ref is
        read only for destination boards, never as the route of the current road.
        """
        found = set()
        for rel in (() if destination else relations):
            if rel.get('type', 'route') != 'route' or rel.get('route', 'road') != 'road':
                continue
            net=network(rel.get('network'))
            ref=_ref(rel.get('ref'),net)
            ref_modifier=''
            if net and not ref:
                relation_state=registry()['networks'][net].get('state',state)
                for candidate in recognize({'ref':rel.get('ref'),'network':net},state=relation_state):
                    if candidate.network==net or net.startswith(candidate.network+':'):
                        ref=candidate.ref;ref_modifier=candidate.modifier;break
            if net and ref:
                raw=str(rel.get('network','')).upper()
                raw=registry()['aliases'].get(raw,raw)
                suffix=raw[len(net):].strip(':').replace(':',' ')
                modifier=_modifier(rel.get('modifier') or suffix or ref_modifier)
                found.add(Route(net, ref, modifier))
        preferred = {r.network for r in found}
        key = 'destination:ref' if destination else 'ref'
        for raw in re.split(r'[;|/]',str(tags.get(key, '') or '')):
            raw = raw.strip().upper()
            m = re.fullmatch(r'([A-Z:]+)[ .-]+([A-Z0-9-]+)(?:\s+([A-Z ]+))?', raw)
            if not m:
                m=re.fullmatch(r'([A-Z:]+?)(\d{1,4}[A-Z]?)(?:\s+([A-Z ]+))?',raw)
            if m:
                prefix, ref, modifier = m.groups()
                net = registry()['prefixes'].get(prefix, '')
                contextual=registry().get('context_prefixes',{}).get(prefix)
                if contextual:
                    net=contextual['network'] if state==contextual['state'] else ''
                if prefix in ('SR', 'SH', 'WYO'):
                    net = 'US:WY' if prefix == 'WYO' else ('US:'+state if state else '')
                net = network(net or (prefix if not contextual else ''))
            elif _ref(raw,network(tags.get('network'))):
                net, ref, modifier = network(tags.get('network')), raw, ''
            else:
                bare=re.fullmatch(r'([A-Z0-9-]+)\s+([A-Z ]+)',raw)
                if bare and network(tags.get('network')):
                    net,ref,modifier=network(tags.get('network')),*bare.groups()
                else:
                    continue
            for choice in registry()['networks'].get(net,{}).get('ref_networks',()):
                if re.fullmatch(choice['pattern'],ref):net=choice['network'];break
            ref=_ref(ref,net)
            modifier=_modifier(modifier or tags.get('modifier'))
            if modifier and not all(word in registry()['modifiers'] for word in modifier.split()):
                continue
            if net and ref and net not in preferred:
                found.add(Route(net, ref, modifier))
        return sorted(found)

    def panel(route, direction=''):
        config = registry()['networks'][route.network]
        result=dict(network=route.network, kind=config['kind'], state=config.get('state',''),
                    number=route.ref, modifier=route.modifier, direction=direction,
                    template=template_for(route.network,route.ref,route.modifier))
        if config.get('display_ref'):
            result['display_number']=re.sub(*config['display_ref'],route.ref)
        return result

    def template_for(net, ref, modifier=''):
        config=registry()['networks'].get(net,{})
        template=config.get('template')
        for choice in config.get('width_variants',()):
            if len(ref)>=choice['min_chars']:
                template=choice['template']
        variant=config.get('design_variants',{}).get(modifier,template)
        if isinstance(variant,dict):
            return variant.get('wide_template',variant['template']) if len(ref)>=variant.get('min_chars',3) else variant['template']
        return variant

    def identity(panel):
        net = panel.get('network') or {'interstate':'US:I','us':'US:US'}.get(panel.get('kind'), 'US:'+panel.get('state',''))
        return net, panel['number'], panel.get('modifier',''), panel.get('direction','')

    def current_panel(panel):
        """Cached shards/inventories do not freeze an obsolete template choice."""
        raw=str(identity(panel)[0]).upper()
        raw=registry()['aliases'].get(raw,raw)
        net=network(raw)
        if not net:
            return dict(panel,kind='state',template=None) if panel.get('network') else panel
        modifier=_modifier(panel.get('modifier') or raw[len(net):].strip(':').replace(':',' '))
        return dict(panel,network=net,modifier=modifier,template=template_for(net,panel['number'],modifier))


class exitsigns:
    GUIDE_ASPECT = .88

    def _station(path, distance):
        ab = np.diff(path[:, :2], axis=0)
        lengths = dnp.norm(ab, axis=1)
        arc = np.r_[0., np.cumsum(lengths)]
        if len(arc) < 2 or arc[-1] < 1e-3:
            return None
        s = float(np.clip(distance, 0., arc[-1]))
        k = min(len(ab)-1, int(np.searchsorted(arc, s, side='right')-1))
        t = (s-arc[k])/max(lengths[k], 1e-9)
        return path[k]+t*(path[k+1]-path[k]), ab[k]/max(lengths[k], 1e-9), float(arc[-1])

    def _near_rows(pavements, q, limit):
        """Indices of the pavement rows whose outline's box lies within limit of q (the rest cannot be nearer)."""
        o = _outlines(pavements)
        if not len(o):
            return np.zeros(0, np.int64)
        q = np.asarray(q, float)[:2]
        return np.flatnonzero(np.all(q+limit >= o.lo, axis=1) & np.all(q-limit <= o.hi, axis=1))

    def _clear(centre, radius, polygons):
        """A conservative disc keeps the entire panel and both posts clear of pavement."""
        lo = getattr(polygons, 'lo', None)
        if lo is not None:              # (signroads.Outlines: only the polygons whose box the disc touches)
            near = np.flatnonzero(np.all(centre+radius >= lo, axis=1) & np.all(centre-radius <= polygons.hi, axis=1))
            polygons = [polygons[i] for i in near]
        for poly in polygons:
            if np.any(centre+radius < poly.min(0)) or np.any(centre-radius > poly.max(0)):
                continue
            a, b = poly[:-1]-centre, poly[1:]-centre
            ab = b-a
            t = np.clip(-(a*ab).sum(1)/np.maximum((ab*ab).sum(1), 1e-12), 0., 1.)
            if np.min(dnp.norm(a+t[:, None]*ab, axis=1)) < radius:
                return False
            crosses = (a[:, 1] > 0.) != (b[:, 1] > 0.)
            hit = a[crosses, 0]-a[crosses, 1]*ab[crosses, 0]/ab[crosses, 1]
            if np.count_nonzero(hit > 0.) % 2:
                return False
        return True

    def _spans(poly, at, travel, outward):
        """Paved intervals along a highway cross-section, including curved/looping ribbons."""
        a, b = poly[:-1]-at, poly[1:]-at
        da, db = dnp.matmul(a, travel), dnp.matmul(b, travel)
        cuts = (da > 0.) != (db > 0.)
        hit = a[cuts]+(b-a)[cuts]*(-da[cuts]/(db-da)[cuts])[:, None]
        lateral = np.sort(dnp.matmul(hit, outward))
        return list(zip(lateral[::2], lateral[1::2]))

    def _nearest(q, roads):
        """Project q onto the closest generated road centreline."""
        best = None
        for fid, spec, line, lon in roads:
            line = np.asarray(line, float)
            if len(line) < 2:
                continue
            ab = np.diff(line[:, :2], axis=0)
            l2 = np.maximum((ab * ab).sum(1), 1e-12)
            t = np.clip(((q - line[:-1, :2]) * ab).sum(1) / l2, 0., 1.)
            at = line[:-1, :2] + t[:, None] * ab
            dist = dnp.norm(at - q, axis=1)
            k = int(dist.argmin())
            candidate = (float(dist[k]), fid, spec, line, k, float(t[k]), at[k], ab[k] / math.sqrt(l2[k]))
            if best is None or candidate[0] < best[0]:
                best = candidate
        return best

    def _on_deck(point, chunks, radius):
        for chunk in chunks:
            if not chunk.get('deck') or len(chunk.get('n', ())) < 2:
                continue
            line = np.asarray(chunk['n'], float)
            ab = np.diff(line[:, :2], axis=0)
            l2 = np.maximum((ab * ab).sum(1), 1e-12)
            t = np.clip(((point - line[:-1, :2]) * ab).sum(1) / l2, 0., 1.)
            d = dnp.norm(line[:-1, :2] + t[:, None] * ab - point, axis=1)
            if float(d.min()) < float(chunk.get('w', 0.)) / 2 + radius:
                return True
        return False

    def _text(value):
        glyphs = lettering()['glyphs']
        replacements = {'’': "'", '‘': "'", '–': '-', '—': '-', '…': '...'}
        return ''.join(c if c in glyphs else replacements.get(c, ''.join(
            p for p in unicodedata.normalize('NFKD', c) if p in glyphs) or '?') for c in str(value))

    def text_width(value, height):
        data = lettering()
        return sum(data['glyphs'][c]['advance'] for c in _text(value))*height/data['capHeight']

    def guide_width(value, height):
        return sum(glyph['advance']/data['capHeight'] for data, glyph in map(guide_glyph, _text(value)))*height*GUIDE_ASPECT

    class Mesh:
        def quad(self, points, material, uv=None):
            p = np.asarray(points, float)
            world = self.centre+p[:, :1]*self.face+p[:, 1:2]*self.right+np.c_[np.zeros((len(p), 2)), p[:, 2]]
            i = len(self.p)
            self.p.extend(world-self.origin)
            self.t.extend([(i, i+1, i+2), (i, i+2, i+3)])
            self.mi.extend([material]*2)
            self.uv.extend(uv if uv is not None else [(0., 0.), (1., 0.), (1., 1.), (0., 1.)])

        def box(self, lo, hi, material):
            x, y, z = lo; X, Y, Z = hi
            for p in ([(x,y,z),(x,y,Z),(x,Y,Z),(x,Y,z)], [(X,y,z),(X,Y,z),(X,Y,Z),(X,y,Z)],
                      [(x,y,z),(X,y,z),(X,y,Z),(x,y,Z)], [(x,Y,z),(x,Y,Z),(X,Y,Z),(X,Y,z)],
                      [(x,y,z),(x,Y,z),(X,Y,z),(X,y,z)], [(x,y,Z),(X,y,Z),(X,Y,Z),(x,Y,Z)]):
                self.quad(p, material)

        def rectangle(self, width, bottom, height, depth, material, offset=0.):
            self.quad([(depth, offset-width/2, bottom), (depth, offset+width/2, bottom),
                       (depth, offset+width/2, bottom+height), (depth, offset-width/2, bottom+height)], material)

        def triangle(self, points, material):
            p = np.asarray(points,float)
            index = len(self.p)
            self.p.extend(self.centre+p[:,:1]*self.face+p[:,1:2]*self.right+
                          np.c_[np.zeros((3,2)),p[:,2]]-self.origin)
            self.t.append((index,index+1,index+2));self.mi.append(material);self.uv.extend([(0.,0.)]*3)

        @staticmethod
        def outline(width, bottom, height, radius, offset=0.):
            outline = []
            for y,z,start in ((width/2-radius,bottom+radius,-90), (width/2-radius,bottom+height-radius,0),
                              (-width/2+radius,bottom+height-radius,90), (-width/2+radius,bottom+radius,180)):
                for angle in np.linspace(start,start+90.,7):
                    a = math.radians(angle)
                    outline.append((offset+y+radius*dmath.cos(a),z+radius*dmath.sin(a)))
            return np.asarray(outline)

        def rounded(self, width, bottom, height, radius, depth, material, back=False, front=True, offset=0.):
            """An actual rounded contour, including the metal backing and its thin sidewall."""
            ring = self.outline(width,bottom,height,radius,offset)
            if front:
                for i in range(1,len(ring)-1):
                    p = ring[[0,i,i+1]]
                    self.triangle(np.c_[np.full(3,depth),p],material)
            if back:
                # Double-sided backing with a real edge; no square box behind the rounded face.
                for a,b in zip(ring,np.roll(ring,-1,axis=0)):
                    self.quad([(-.04,*a),(-.04,*b),(depth,*b),(depth,*a)],material)
                for i in range(1,len(ring)-1):
                    a,b,c = ring[[0,i,i+1]]
                    self.triangle([(-.04,*a),(-.04,*c),(-.04,*b)],material)

        def rounded_panel(self, width, bottom, height, material, offset=0.):
            # One tessellated face, not white/green sheets 5 mm apart. At road-view
            # distances their depth values coincided and the buried white sheet won,
            # making the complete sign appear white until the camera was close.
            self.rounded(width,bottom,height,.16,.05,2,back=True,front=False,offset=offset)
            rings = [self.outline(width-2*m,bottom+m,height-2*m,r,offset)
                     for m,r in ((0.,.16),(.06,.12),(.12,.08))]
            for outer,inner,colour in zip(rings,rings[1:],(material,1)):
                for i in range(len(outer)):
                    j=(i+1)%len(outer)
                    self.quad([(.05,*outer[i]),(.05,*outer[j]),(.05,*inner[j]),(.05,*inner[i])],colour)
            inner=rings[-1]
            for i in range(1,len(inner)-1):
                self.triangle(np.c_[np.full(3,.05),inner[[0,i,i+1]]],material)

        def text(self, value, y, baseline, height, max_width):
            value = _text(value)
            data = lettering()
            scale = min(height/data['capHeight'], max_width/max(text_width(value, data['capHeight']), 1e-6))
            cursor = y-sum(data['glyphs'][c]['advance'] for c in value)*scale/2
            for c in value:
                glyph = data['glyphs'][c]
                l, t, r, b = glyph['bbox']
                u0, v0, u1, v1 = glyph['uv']
                if r > l and b > t:
                    self.quad([(.074,cursor+l*scale,baseline-b*scale), (.074,cursor+r*scale,baseline-b*scale),
                               (.074,cursor+r*scale,baseline-t*scale), (.074,cursor+l*scale,baseline-t*scale)],
                              3, [(u0,v0),(u1,v0),(u1,v1),(u0,v1)])
                cursor += glyph['advance']*scale

        def guide_text(self, value, y, baseline, height, max_width, black=False):
            value = _text(value)
            fit = min(1., max_width/max(guide_width(value,height),1e-6))
            baseline += height*(1.-fit)/2
            cursor = y-guide_width(value,height)*fit/2
            for char in value:
                data, glyph = guide_glyph(char)
                scale = height*fit/data['capHeight']
                xscale = scale*GUIDE_ASPECT
                l,t,r,b = glyph['bbox'];u0,v0,u1,v1 = glyph['uv']
                if r>l and b>t:
                    material = 8 if black else 7 if char in guide_lettering()['glyphs'] else 3
                    self.quad([(.079,cursor+l*xscale,baseline-b*scale),(.079,cursor+r*xscale,baseline-b*scale),
                               (.079,cursor+r*xscale,baseline-t*scale),(.079,cursor+l*xscale,baseline-t*scale)],
                              material,[(u0,v0),(u1,v0),(u1,v1),(u0,v1)])
                cursor += glyph['advance']*xscale

        def distance_text(self, row, bottom, stacked=False):
            value = row['value']
            if not value:
                return
            match = re.fullmatch(r'1/([24]) MILE', value) if stacked else None
            if match:
                h = row['height']
                word = guide_width('MILE', h)
                start = row['y']-(.92+word)/2
                baseline = bottom+row['baseline']
                self.guide_text('1',start+.12,baseline+.35,.28,.26)
                self.guide_text(match[1],start+.55,baseline-.02,.30,.32)
                self.quad([(.079,start+.19,baseline-.02),(.079,start+.23,baseline-.02),
                           (.079,start+.53,baseline+.65),(.079,start+.49,baseline+.65)],1)
                self.guide_text('MILE',start+.92+word/2,baseline+.06,h,word+.01)
            else:
                self.guide_text(value,row['y'],bottom+row['baseline'],row['height'],row['max_width'])

        def route_shield(self, route, bottom_offset=0.):
            import highwayroutes
            y,bottom,w,h = route['y'],route['bottom']+bottom_offset,route['width'],route['height']
            kind = route['kind']
            if kind=='text':
                self.guide_text(route['number'],y,bottom+.04,min(.40,h*.8),w)
                return
            if self.out_dir is not None:
                current = highwayroutes.current_panel(route)
                template = highwayroutes.registry()['templates'].get(current.get('template'), {})
                if kind == 'state' or template.get('image'):
                    import routefaces
                    name, texture = routefaces.face(current, self.out_dir, self.vfs_dir)
                    self.faces[name] = texture
                    if name not in self.materials:
                        self.materials.append(name)
                    # Fit the artwork inside the existing inset without moving board text.
                    aspect = template.get('aspect', 1.)
                    sw, sh = min(w, h*aspect), min(h, w/aspect)
                    base = bottom+(h-sh)/2
                    profile = routefaces.contour(current.get('template')) if not current.get('modifier') or current['modifier'] in template.get('modifiers', ()) else None
                    if profile is None:
                        points = np.array([[-.5,0.],[.5,0.],[.5,1.],[-.5,1.]])
                        triangles = [(0,1,2),(0,2,3)]
                    else:
                        points, triangles = profile
                    points = points*[sw,sh]+[y,base]
                    for tri in triangles:
                        vertices = points[list(tri)]
                        self.triangle([(.082,*p) for p in vertices],self.materials.index(name))
                        self.uv[-3:] = [((float(p[0])-y)/sw+.5,(float(p[1])-base)/sh) for p in vertices]
                    if route.get('qualifier') and template.get('modifier_plaque', True):
                        self.guide_text(route['qualifier'],y,bottom+h+.04,.16,w+.12)
                    return
            profile=routeshields.marker(route.get('state','')) if kind=='state' else None
            if profile is not None:
                # A single opaque white cutout. Concave outlines are triangulated
                # once per worker, with no layered faces to flicker at distance.
                points=profile.contour*[w,h]+[y,bottom]
                for tri in profile.triangles:
                    self.triangle([(.067,*p) for p in points[tri]],1)
                x,z,cap,max_width=profile.number
                self.guide_text(route['number'],y+x*w,bottom+z*h,cap*h,max_width*w,black=True)
                if profile.legend:
                    value,x,z,cap,max_width=profile.legend
                    self.guide_text(value,y+x*w,bottom+z*h,cap*h,max_width*w,black=True)
                if route.get('qualifier'):
                    self.guide_text(route['qualifier'],y,bottom+h+.04,.16,w+.12)
                return
            if kind=='interstate':
                contour=np.array([[-.43,1.],[-.23,.96],[0.,.97],[.23,.96],[.43,1.],
                    [.49,.80],[.50,.64],[.45,.43],[.32,.20],[0.,0.],[-.32,.20],[-.45,.43],[-.50,.64],[-.49,.80]])[::-1]
            elif kind=='us':
                contour=np.array([[-.50,.84],[-.32,1.],[-.23,.96],[-.12,.94],[0.,1.],[.12,.94],[.23,.96],[.32,1.],[.50,.84],
                    [.43,.72],[.42,.62],[.45,.49],[.48,.37],[.48,.27],[.44,.18],[.36,.12],[.23,.08],[.10,.05],
                    [0.,0.],[-.10,.05],[-.23,.08],[-.36,.12],[-.44,.18],[-.48,.27],[-.48,.37],[-.45,.49],[-.42,.62],[-.43,.72]])[::-1]
            elif route.get('state')=='MI':
                contour=np.array([[0.,0.],[.5,.5],[0.,1.],[-.5,.5]])
            elif route.get('state')=='CA':
                # California spade, adapted to the requested white guide-sign silhouette.
                contour=np.array([[0.,0.],[.32,.02],[.46,.07],[.50,.14],[.50,.42],[.46,.62],[.37,.78],[.22,.91],
                                  [0.,1.],[-.22,.91],[-.37,.78],[-.46,.62],[-.50,.42],[-.50,.14],[-.46,.07],[-.32,.02]])
            else:
                angle=np.linspace(0.,2*math.pi,49)[:-1]
                contour=np.c_[.49*dnp.cos(angle),.5+.49*dnp.sin(angle)]
            outer=contour*[w,h]+[y,bottom]
            inner=(contour-[0.,.5])*[w-.055,h-.055]+[y,bottom+h*.5]
            # Separate faces at one depth; no stacked white fill under a coloured face.
            for a,b,c,d in zip(outer,np.roll(outer,-1,axis=0),np.roll(inner,-1,axis=0),inner):
                self.quad([(.067,*a),(.067,*b),(.067,*c),(.067,*d)],1 if kind=='interstate' else 6)
            def clip(poly, level, above):
                out=[]
                for a,b in zip(poly,np.roll(poly,-1,axis=0)):
                    ia,ib=(a[1]>=level,b[1]>=level) if above else (a[1]<=level,b[1]<=level)
                    if ia:out.append(a)
                    if ia!=ib:out.append(a+(b-a)*((level-a[1])/(b[1]-a[1])))
                return np.asarray(out)
            pieces=((clip(inner,bottom+h*.72,True),5),(clip(inner,bottom+h*.72,False),4)) if kind=='interstate' else ((inner,1),)
            for poly, material in pieces:
                # These contours are star-shaped; a centre fan preserves concave shield shoulders.
                centre=poly.mean(0)
                for a,b in zip(poly,np.roll(poly,-1,axis=0)):
                    self.triangle([(.067,*centre),(.067,*a),(.067,*b)],material)
            if kind=='interstate':
                self.guide_text('INTERSTATE',y,bottom+h*.79,h*.10,w*.79)
                self.guide_text(route['number'],y,bottom+h*.24,h*.40,w*.78)
            elif kind=='state' and route.get('state')=='MI':
                # A diamond's upper corners narrow rapidly; keep the full digit
                # band within its central area, including wide two-digit numbers.
                self.guide_text(route['number'],y,bottom+h*.33,h*.34,w*.58,black=True)
            else:
                self.guide_text(route['number'],y,bottom+h*.30,h*.43,w*.72,black=True)
            if route.get('qualifier'):
                self.guide_text(route['qualifier'],y,bottom+h+.04,.16,w+.12)

        def arrow(self, y, bottom, left, size=.75):
            # Diagonal shoulder arrow, built as opaque white geometry (no glyph dependency).
            direction = np.array([-1. if left else 1., 1.])/math.sqrt(2)
            cross = np.array([-direction[1], direction[0]])
            a, b = np.array([0., .28])-direction*.38, np.array([0., .28])+direction*.2
            shaft = np.array([a-cross*.11, a+cross*.11, b+cross*.11, b-cross*.11])*size
            def area(p):
                a, b = p[1]-p[0], p[2]-p[0]
                return a[0]*b[1]-a[1]*b[0]
            if area(shaft) < 0: shaft = shaft[::-1]
            self.quad([(.075,y+u,bottom+v) for u,v in shaft], 1)
            head = np.array([b-cross*.29, b+cross*.29, b+direction*.43])*size
            if area(head) < 0: head = head[::-1]
            i = len(self.p)
            p = np.array([(.075,y+u,bottom+v) for u,v in head])
            self.p.extend(self.centre+p[:, :1]*self.face+p[:, 1:2]*self.right+np.c_[np.zeros((3, 2)), p[:, 2]]-self.origin)
            self.t.append((i,i+1,i+2)); self.mi.append(1); self.uv.extend([(0.,0.),(1.,0.),(.5,1.)])


class throughsigns:
    def dimensions(content):
        longest = max(signs.guide_width(n, .70) for n in content['names'])
        header = len(signs.route_symbols(content['routes']))*1.35
        if content.get('direction'):
            header += signs.guide_width(content['direction'],.35)+.3
        return min(10., max(5.8, longest+.9, header+.8)), 3.7+max(0, len(content['names'])-1)*.88

    def _assembly(frame, obj, pavements, q, direction, box, elev, chunks, content,
                  exit_label=None, side=1, distance='', allow_outside=False, branch_panels=None):
        import signroads
        extra = obj.get('through', obj.get('exit'))
        found = _candidate(pavements, q, direction, extra['main_ids'])
        if found is None:
            return None
        _, _, near, travel, width = found
        _, _, sp, line, k, t, at_xy, _ = near
        x0, y0, x1, y1 = box
        if not allow_outside and not (x0 <= at_xy[0] < x1 and y0 <= at_xy[1] < y1):
            return None
        if signs._on_deck(at_xy, chunks, 3.):
            return None
        right = np.array([travel[1], -travel[0]])
        cross = signroads.cross(line)
        edge = abs(dnp.matmul(cross[k]*(1.-t)+cross[k+1]*t, right))*width/2.
        lat, lon, _ = frame.enu_to_geodetic(float(at_xy[0]), float(at_xy[1]), 0.)
        import signstates
        state = str(signstates.states(lat, lon).item())
        if branch_panels is not None:
            panels = [dict(p) for p in branch_panels]
            total = sum(p['width'] for p in panels)+.4*(len(panels)-1)
            cursor = -total/2.
            for panel in panels:
                panel['offset'] = cursor+panel['width']/2.
                cursor += panel['width']+.4
        else:
            w, h = dimensions(content)
            panels = [dict(label=content, width=w, height=h, offset=0., exit=False)]
        if exit_label and branch_panels is None:
            ew, eh = signs.dimensions(exit_label, 'advance', state)
            panels[0]['offset'] = -side*(ew+.25)/2.
            panels.append(dict(label=exit_label, width=ew, height=eh,
                               offset=side*(w+.25)/2., exit=True))
            for panel in panels:
                panel['height'] = max(h, eh)
        extent = max(abs(p['offset'])+p['width']/2 for p in panels)
        polygons = signs._outlines(pavements)
        poles = []
        for side_pole in (-1., 1.):
            offset = max(edge+2., extent+1.)*side_pole
            for _ in range(45):
                point = at_xy+right*offset
                if signs._clear(point, .65, polygons) and not signs._on_deck(point, chunks, 1.):
                    poles.append((offset, point))
                    break
                offset += side_pole
            else:
                return None
        if poles[1][0]-poles[0][0] > 60.:
            return None
        road_z = signs._ground_z(frame, elev, at_xy)
        bases = [signs._ground_z(frame, elev, point) for _, point in poles]
        # Entire underside clears the rendered carriageway; columns stand off pavement.
        bottom = max(road_z+6., max(bases)+.6)
        return dict(id=obj['id'], kind='through', centre=[*map(float, at_xy), road_z],
                    travel=travel.tolist(), panels=panels, bottom=bottom, bases=bases,
                    poles=[v[0] for v in poles], side=side, distance=distance,
                    state=state)

    class Mesh:
        def bar(self, a, b, radius=.06):
            """A six-sided metal tube for diagonal lattice braces."""
            a, b = np.asarray(a, float), np.asarray(b, float)
            axis = b-a
            norm = dnp.norm(axis)
            if norm < 1e-6:
                return
            axis /= norm
            up = np.array([0., 0., 1.]) if abs(axis[2]) < .9 else np.array([1., 0., 0.])
            u = np.cross(axis, up)
            u /= dnp.norm(u)
            v = np.cross(axis, u)
            ring = [radius*(u*dmath.cos(t)+v*dmath.sin(t)) for t in np.linspace(0, 2*math.pi, 7)]
            for p, q in zip(ring[:-1], ring[1:]):
                self.quad([a+p, a+q, b+q, b+p], 2)

        def up_arrow(self, y, bottom):
            self.rectangle(.16, bottom, .65, .081, 1, y)
            self.triangle([(.081,y-.34,bottom+.60),(.081,y+.34,bottom+.60),
                           (.081,y,bottom+1.02)], 1)

        def overhead(self, sign):
            self.centre = np.asarray(sign['centre'], float)
            travel = np.asarray(sign['travel'], float)
            self.face = np.r_[-travel, 0.]
            self.right = np.array([travel[1], -travel[0], 0.])
            bottom = sign['bottom']-self.centre[2]
            top = bottom+max(p['height'] for p in sign['panels'])
            beam = top-.55
            left, right = sign['poles']
            for y, base in zip(sign['poles'], sign['bases']):
                self.box((-.85,y-.18,base-self.centre[2]-.15),(-.49,y+.18,beam+.4),2)
            for x in (-.55, -1.15):
                for z in (beam-.4, beam+.4):
                    self.bar((x,left,z),(x,right,z),.09)
            stations = np.linspace(left, right, max(2, int(math.ceil((right-left)/1.8))+1))
            for a, b in zip(stations[:-1], stations[1:]):
                for x in (-.55, -1.15):
                    self.bar((x,a,beam-.4),(x,b,beam+.4))
                    self.bar((x,a,beam+.4),(x,b,beam-.4))
                self.bar((-.55,a,beam+.4),(-1.15,a,beam+.4))
            self.bar((-.55,right,beam+.4),(-1.15,right,beam+.4))

            anchor = self.centre.copy()
            for panel in sign['panels']:
                self.centre = anchor+self.right*panel['offset']
                w, h, content = panel['width'], panel['height'], panel['label']
                if panel['exit']:
                    panel_side = panel.get('side', sign['side'])
                    # Reuse the established exit panel and tab layout without its posts.
                    self.rounded_panel(w,bottom,h,0)
                    if content['ref']:
                        tw = min(w, max(2.2, signs.guide_width('EXIT '+content['ref'], .36)+.5))
                        ty = panel_side*(w-tw)/2
                        self.rounded_panel(tw,bottom+h,.66,0,ty)
                        self.guide_text('EXIT '+content['ref'],ty,bottom+h+.16,.36,tw-.3)
                    layout = signs.advance_layout(dict(label=content, width=w, height=h,
                        side=panel_side, kind=panel.get('kind', 'advance'), distance=sign['distance'], state=sign['state']))
                    for row in layout['lines']:
                        self.guide_text(row['value'],row['y'],bottom+row['baseline'],row['height'],row['max_width'])
                    for row in layout.get('directions', ()):
                        self.guide_text(row['value'],row['y'],bottom+row['baseline'],row['height'],row['max_width'])
                    for route in layout['routes']:
                        self.route_shield(route,bottom)
                    self.distance_text(layout['distance'],bottom,signs.portrait(sign['state']))
                    if layout['arrow']:
                        self.arrow(layout['arrow_y'], bottom+layout['arrow_bottom'], panel_side < 0, layout['arrow_size'])
                else:
                    self.rounded_panel(w,bottom,h,0)
                    routes = signs.route_symbols(content['routes'], sign['state'])
                    posted = content.get('direction', '')
                    block_width = len(routes)*1.35+(signs.guide_width(posted,.35)+.3 if posted else 0.)
                    cursor = -block_width/2.
                    for route in routes:
                        self.route_shield(dict(**route, y=cursor+.6, bottom=bottom+h-1.1,
                                               width=1.2, height=.95))
                        cursor += 1.35
                    if posted:
                        self.guide_text(posted,cursor+(block_width/2-cursor)/2,
                                        bottom+h-.76,.35,max(.1,block_width/2-cursor))
                    for i, name in enumerate(content['names']):
                        self.guide_text(name,0.,bottom+h-2.-i*.88,.70,w-.8)
                    self.up_arrow(0.,bottom+.25)
            self.centre = anchor


class signlayout:
    def groups(frame, objects):
        """Separate junctions/carriageways; collapse repeated records for the same branch.

        A common exit number alone is insufficient. The junction, incoming direction
        and incoming pavement must agree, including on opposite carriageways.
        """
        candidates = []
        for obj in objects:
            if not obj.get('exit'):
                continue
            path = exitsigns._xy(frame, obj['exit']['approach'])
            end = exitsigns._station(path, 1e12)
            if end is None:
                continue
            before = exitsigns._station(path, max(0., end[2]-50.))[0]
            candidates.append((obj, end[0], end[1], before, end[2]))
        # The longest source approach retains every available advance station.
        candidates.sort(key=lambda row: (-row[4], row[0]['id']))
        clusters = []
        def related(a, b):
            return (dnp.matmul(a[2], b[2]) > .98 and dnp.norm(a[1]-b[1]) < 25. and
                    abs(float(dnp.matmul(a[3]-b[3], np.array([a[2][1], -a[2][0]])))) < 3.)
        for row in candidates:
            cluster = next((c for c in clusters if all(related(row, other) for other in c)), None)
            if cluster is None:
                clusters.append([row])
            else:
                cluster.append(row)
        out = []
        for cluster in clusters:
            seen, unique = set(), []
            for obj, *_ in cluster:
                extra = obj['exit']
                key = label_key(extra['label']), extra['side']
                if key not in seen:
                    seen.add(key)
                    unique.append(obj)
            out.append(unique)
        return out

    def owns(box, sign):
        x, y = sign['centre'][:2]
        return box[0] <= x < box[2] and box[1] <= y < box[3]

    def overlap(a, b, clearance=.5):
        """Panel envelopes, including exit tabs; use both local axes on a bend."""
        def extent(s):
            if 'panels' in s:
                return max(abs(p['offset'])+p['width']/2 for p in s['panels']), max(p['height'] for p in s['panels'])
            return s['width']/2, s['height']
        wa, ha = extent(a)
        wb, hb = extent(b)
        if a['bottom'] > b['bottom']+hb+.8 or b['bottom'] > a['bottom']+ha+.8:
            return False
        da, db = np.asarray(a['travel']), np.asarray(b['travel'])
        ra, rb = np.array([da[1], -da[0]]), np.array([db[1], -db[0]])
        delta = np.asarray(a['centre'][:2])-b['centre'][:2]
        for axis in (da, db, ra, rb):
            reach = wa*abs(dnp.matmul(ra, axis))+wb*abs(dnp.matmul(rb, axis))+.25*(abs(dnp.matmul(da, axis))+abs(dnp.matmul(db, axis)))+clearance
            if abs(dnp.matmul(delta, axis)) > reach:
                return False
        return True

    def arrange(frame, roadside, overheads, contexts, objects, elev, chunks):
        """One assembly per station; stagger residual roadside conflicts on clear ground.

        Input covers the tile plus MARGIN; ownership is deliberately tested afterwards.
        No labels are inferred. A panel with no safe position is omitted.
        """
        import throughsigns
        overheads = sorted(overheads, key=lambda s: (s['centre'], s['id']))
        def board_key(panel, sign):
            return (label_key(panel['label']), panel.get('side', sign.get('side', 1)) if panel['exit'] else 0,
                    panel.get('kind', 'advance'))
        gantries = []
        for sign in overheads:
            signature = sign['distance'], tuple(board_key(p, sign) for p in sign['panels'])
            if any(signature == key and dnp.norm(np.asarray(sign['centre'])-other['centre']) < 25.
                   and dnp.dot(sign['travel'], other['travel']) > .98 for key, other in gantries):
                continue
            collided = next((i for i, (_, other) in enumerate(gantries) if overlap(sign, other)), None)
            if collided is not None:
                _, other = gantries[collided]
                travel = np.asarray(other['travel'])
                lateral = np.array([travel[1], -travel[0]])
                delta = np.asarray(sign['centre'][:2])-other['centre'][:2]
                panels, keys = [], set()
                compatible_distance = (sign['distance'] == other['distance'] or
                    not any(p['exit'] for p in sign['panels']) or not any(p['exit'] for p in other['panels']))
                distance = other['distance'] if any(p['exit'] for p in other['panels']) else sign['distance']
                if (dnp.dot(sign['travel'], travel) > .98 and abs(dnp.matmul(delta, lateral)) < 3.
                        and compatible_distance):
                    for assembly in (other, sign):
                        for p in assembly['panels']:
                            key = board_key(p, assembly)
                            if key not in keys:
                                keys.add(key)
                                panels.append(dict(p, side=p.get('side', assembly.get('side', 1))))
                    panels.sort(key=lambda p: (p['offset'], board_key(p, other)))
                # Try combining compatible boards; otherwise move the assembly along
                # its approach and recheck both support locations and height.
                result = None
                for shift in ([0.] if panels else []) + list(np.arange(8., 65., 8.)):
                    base = other if shift == 0 else sign
                    q = np.asarray(base['centre'][:2])-np.asarray(base['travel'])*shift
                    result = throughsigns._assembly(frame, objects[base['id']], contexts[base['id']], q,
                        np.asarray(base['travel']), (0., 0., 0., 0.), elev, chunks, None,
                        side=base.get('side', 1), distance=distance if shift == 0 else base['distance'], allow_outside=True,
                        branch_panels=panels if shift == 0 else [dict(p, side=p.get('side', sign.get('side', 1)))
                                                              for p in sign['panels']])
                    if result and not any(overlap(result, existing) for i, (_, existing) in enumerate(gantries)
                                          if not (shift == 0 and i == collided)):
                        if shift == 0:
                            gantries.pop(collided)
                        break
                    result = None
                if result is None:
                    continue
                sign = result
                signature = sign['distance'], tuple(board_key(p, sign) for p in sign['panels'])
            gantries.append((signature, sign))
        fixed = [s for _, s in gantries]
        out = []
        for sign in sorted(roadside, key=lambda s: (s['id'], s['kind'], s['advance_m'])):
            # Small gore panels display only EXIT/ref and the arrow, not destination names.
            key = (sign['label']['ref'], sign['side']) if sign['kind'] == 'ramp' else label_key(sign['label'])
            if any(key == k and sign['kind'] == other['kind'] and sign['distance'] == other['distance']
                   and sign['side'] == other['side'] and dnp.dot(sign['travel'], other['travel']) > .98
                   and dnp.norm(np.asarray(sign['centre'])-other['centre']) < 25. for k, other in out):
                continue
            trial = sign
            if any(overlap(trial, other) for other in fixed):
                pavements = contexts[sign['id']]
                for shift in np.arange(8., 65., 8.):
                    centre = np.asarray(sign['centre'][:2])-np.asarray(sign['travel'])*shift
                    if (not exitsigns._clear(centre, sign['width']/2.+.5, exitsigns._outlines(pavements))
                            or exitsigns._on_deck(centre, chunks, sign['width']/2.+1.)):
                        continue
                    trial = exitsigns._make_sign(objects[sign['id']], sign['kind'], centre,
                        np.asarray(sign['travel']), np.r_[centre, exitsigns._ground_z(frame, elev, centre)],
                        frame, elev, sign['side'], sign['width'], sign['height'],
                        sign['distance'], sign['advance_m'], sign['state'])
                    if not any(overlap(trial, other) for other in fixed):
                        break
                else:
                    continue
            out.append((key, trial))
            fixed.append(trial)
        return [s for _, s in out], [s for _, s in gantries]


class signroads:
    def polygon(line, width):
        """The closed pavement outline of a centre line (exitsigns._outline)."""
        offset = cross(line) * np.reshape(width, (-1, 1)) / 2
        a, b = line[:, :2] + offset, line[:, :2] - offset
        return np.vstack([a, b[::-1], a[:1]])

    class Context:
        def pavements(self, frame, points, left_hand=False, margin=signcontext.MARGIN_M):
            """The pavement rows of the map cells within signcontext.MARGIN_M of points (lon, lat), each feature once,
            in cell order (the same Pavements object while it is kept: its plans are reused)."""
            points = np.asarray(points, float).reshape(-1, 2)
            if not len(points):
                return Pavements()
            pad = margin / 110540.
            lon_pad = pad / max(.01, float(dnp.cos(np.radians(points[:, 1])).min()))
            keys = tuple(mapcells.cells_near_points(points[:, 1], points[:, 0], pad, lon_pad))
            hood = (frame.lat0, frame.lon0, frame.h0, bool(left_hand), keys)
            with self.lock:
                got = self._hoods.get(hood)
                if got is not None:
                    self._hoods.move_to_end(hood)
                    return got
            rows, polys, seen = [], [], set()
            for key in keys:
                feats = self.cell(key)
                if feats is None or not len(feats):
                    continue
                cell_rows, cell_polys = self._cell_rows(feats, frame, left_hand)
                fids = set()
                for row, poly in zip(cell_rows, cell_polys):
                    if row[0] in seen:
                        continue            # (a line is whole in every cell it crosses)
                    fids.add(row[0])
                    rows.append(row)
                    polys.append(poly)
                seen |= fids
            got = Pavements(rows, polys)
            with self.lock:
                self._hoods[hood] = got
                while len(self._hoods) > NEIGHBOURHOODS:
                    self._hoods.popitem(last=False)
            return got

    class Outlines:
        def __init__(self, polygons):
            super().__init__(polygons)
            self.lo = np.array([p.min(0) for p in polygons]).reshape(-1, 2)
            self.hi = np.array([p.max(0) for p in polygons]).reshape(-1, 2)


class signcontext:
    def merge(cells):
        """Whole source features and their rules, once by ID, in deterministic cell order."""
        rows = {}
        for feats in cells:
            if feats is not None:
                for i, fid in enumerate(feats.ids):
                    rows.setdefault(str(fid), (feats, i))
        ids = sorted(rows)
        ordered = [rows[fid] for fid in ids]
        by_source = {}
        for dst, (feats, src) in enumerate(ordered):
            _, dsts, srcs = by_source.setdefault(id(feats), (feats, [], []))
            dsts.append(dst)
            srcs.append(src)
        sources = []
        for feats, dsts, srcs in by_source.values():
            remap = np.full(len(feats), -1, np.int32)
            remap[srcs] = dsts
            sources.append((feats, np.asarray(dsts), np.asarray(srcs), remap))

        out = mapgeom.build('roads', np.array(ids, dtype=str),
                            [(int(f.kind[i]), f.parts(i)) for f, i in ordered])
        for name in sorted({k for f, _, _, _ in sources for k in f.attrs}):
            cols = [(f.attrs[name], dsts, srcs) for f, dsts, srcs, _ in sources if name in f.attrs]
            dtype = np.result_type(*[col.dtype for col, _, _ in cols])
            missing = '' if dtype.kind in 'US' else (np.nan if dtype.kind in 'fc' else 0)
            merged = np.full(len(ids), missing, dtype=dtype)
            for col, dsts, srcs in cols:
                merged[dsts] = col[srcs]
            out.attrs[name] = merged
        for name in sorted({k for f, _, _, _ in sources for k in f.rules}):
            fi, values, starts, ends = [], [], [], []
            for f, _, _, remap in sources:
                if (table := f.rules.get(name)) is None:
                    continue
                rows = np.flatnonzero((table.feature >= 0) & (table.feature < len(remap)))
                index = remap[table.feature[rows]]
                keep = index >= 0
                rows = rows[keep]
                fi.append(index[keep])
                values.append(table.value[rows])
                starts.append(table.start[rows])
                ends.append(table.end[rows])
            fi = np.concatenate(fi)
            order = np.argsort(fi, kind='stable')
            # Retain each feature's own rule row order when grouping rows by output feature.
            out.rules[name] = mapgeom.RuleTable(fi[order], np.concatenate(values)[order],
                                              np.concatenate(starts, dtype=np.float32)[order],
                                              np.concatenate(ends, dtype=np.float32)[order])
        return out

    class Context:
        def around(self, points):
            """One stable neighbourhood for a whole source line or an OSM exit approach."""
            points = np.asarray(points, float)
            if not len(points):
                return mapgeom.empty('roads')
            pad = MARGIN_M / 110540.
            lon_pad = pad / max(.01, float(dnp.cos(np.radians(points[:, 1])).min()))
            keys = tuple(mapcells.cells_near_points(points[:, 1], points[:, 0], pad, lon_pad))
            with self.lock:
                got = self.cache.get(keys)
                if got is None:
                    context = merge([self.cell(key) for key in keys])
                    # Reserve space for derived pavement outlines as well as source arrays.
                    size = 3 * sum(a.nbytes for a in context.to_arrays('').values())
                    got = context, size
                    self.cache[keys] = got
                    self.bytes += size
                    while (len(self.cache) > MAX_CONTEXTS or self.bytes > MAX_BYTES) and len(self.cache) > 1:
                        _, (_, old_size) = self.cache.popitem(last=False)
                        self.bytes -= old_size
                else:
                    self.cache.move_to_end(keys)
                return got[0]


class milemarkers:
    class Mesh:
        def text(self, value, y, baseline, height, max_width):
            """Independently condense letter width, retaining the tall reference-sign lettering."""
            value = exitsigns._text(value)
            data = exitsigns.lettering()
            sy = height/data['capHeight']
            sx = min(sy,max_width/max(exitsigns.text_width(value,data['capHeight']),1e-6))
            cursor = y-sum(data['glyphs'][c]['advance'] for c in value)*sx/2.
            for c in value:
                glyph = data['glyphs'][c]
                l,t,r,b = glyph['bbox']
                u0,v0,u1,v1 = glyph['uv']
                if r > l and b > t:
                    self.quad([(.074,cursor+l*sx,baseline-b*sy),(.074,cursor+r*sx,baseline-b*sy),
                               (.074,cursor+r*sx,baseline-t*sy),(.074,cursor+l*sx,baseline-t*sy)],
                              3,[(u0,v0),(u1,v0),(u1,v1),(u0,v1)])
                cursor += glyph['advance']*sx

        def kentucky_panel(self, sign):
            """Blue 24 x 96 inch reference-style board, white outline and separate tenths box."""
            self.centre = np.asarray(sign['centre'], float)
            travel = np.asarray(sign['travel'], float)
            self.face = np.r_[-travel, 0.]
            self.right = np.array([travel[1], -travel[0], 0.])
            bottom = sign['bottom']-self.centre[2]
            w, h = sign['width'], sign['height']
            # The centre is the wall's top, so the galvanized post seats into concrete.
            self.box((-.0325, -.0325, -.10), (.0325, .0325, bottom+h-.12), 2)
            self.rounded(w, bottom, h, .045, .05, 2, back=True, front=False)
            tenths = int(round(float(sign['mile'])*10))
            for face in range(2 if sign.get('double_sided') else 1):
                self.face = np.r_[(-travel if face == 0 else travel), 0.]
                self.right = np.array([travel[1], -travel[0], 0.])*(1 if face == 0 else -1)
                rings = [self.outline(w-2*m, bottom+m, h-2*m, r)
                         for m,r in ((0., .045), (.012, .034), (.026, .022))]
                for outer, inner, mat in zip(rings, rings[1:], (6, 1)):
                    for i in range(len(outer)):
                        j = (i+1)%len(outer)
                        self.quad([(.05,*outer[i]),(.05,*outer[j]),(.05,*inner[j]),(.05,*inner[i])], mat)
                inner = rings[-1]
                # Split the blue interior around the divider; no coplanar overlapping panels.
                split = bottom+.49
                def clip(poly, level, above):
                    result = []
                    for a,b in zip(poly, np.roll(poly,-1,axis=0)):
                        ia,ib = (a[1]>=level,b[1]>=level) if above else (a[1]<=level,b[1]<=level)
                        if ia: result.append(a)
                        if ia != ib: result.append(a+(b-a)*((level-a[1])/(b[1]-a[1])))
                    return np.asarray(result)
                for poly, mat in ((clip(inner, split+.008, True), 6),
                                  (clip(clip(inner, split+.008, False), split-.008, True), 1),
                                  (clip(inner, split-.008, False), 6)):
                    for i in range(1, len(poly)-1):
                        self.triangle(np.c_[np.full(3,.05), poly[[0,i,i+1]]], mat)
                self.text('NORTH' if face == 0 else 'SOUTH', 0., bottom+2.10, .265, w-.075)
                self.shield(str(sign['route']), bottom+1.39, .45, .58)
                self.text('MILE', 0., bottom+.99, .265, w-.08)
                self.text(str(tenths//10), 0., bottom+.57, .36, w-.095)
                self.text('.'+str(tenths%10), 0., bottom+.08, .36, w-.13)

        def shield(self, route, bottom, width, height):
            # Interstate contour: broad red crown, curved blue bowl and a pointed base.
            contour = np.array([[-.42,1.],[-.22,.96],[0.,.97],[.22,.96],[.42,1.],
                                [.48,.83],[.50,.66],[.47,.48],[.39,.29],[.24,.13],[0.,0.],
                                [-.24,.13],[-.39,.29],[-.47,.48],[-.50,.66],[-.48,.83]])[::-1]
            outer = contour*[width,height]+[0.,bottom]
            inner = (contour-[0.,.53])*[width-.028,height-.028]+[0.,bottom+height*.53]
            # Border, red and blue are non-overlapping faces at the same depth. This
            # avoids the white-at-distance depth fight of stacked sign panels.
            for i in range(len(outer)):
                j = (i+1)%len(outer)
                self.quad([(.063,*outer[i]),(.063,*outer[j]),(.063,*inner[j]),(.063,*inner[i])],1)
            def clip(poly, level, above):
                out = []
                for a,b in zip(poly,np.roll(poly,-1,axis=0)):
                    ia,ib = (a[1]>=level,b[1]>=level) if above else (a[1]<=level,b[1]<=level)
                    if ia: out.append(a)
                    if ia != ib:
                        out.append(a+(b-a)*((level-a[1])/(b[1]-a[1])))
                return np.asarray(out)
            split = bottom+height*.73
            for poly,material in ((clip(inner,split+.006,True),5),
                                  (clip(clip(inner,split+.006,False),split-.006,True),1),
                                  (clip(inner,split-.006,False),6)):
                centre = poly.mean(axis=0)
                for a,b in zip(poly,np.roll(poly,-1,axis=0)):
                    self.triangle([(.063,*centre),(.063,*a),(.063,*b)],material)
            self.text('INTERSTATE',0.,bottom+height*.79,height*.075,width-.065)
            self.text(route,0.,bottom+height*.23,height*.38,width-.075)


class routemarkers:
    def panel_layout(extra):
        sizes=[]
        for route in extra['routes']:
            route=highwayroutes.current_panel(route)
            template=highwayroutes.registry()['templates'].get(route.get('template'),{})
            aspect=template.get('aspect',1.)
            sizes.append((max(1.,aspect),max(1.,1/aspect)) if route['kind']=='state' or template.get('image') else (1.,1.13))
        total=sum(w for w,h in sizes)+.15*max(0,len(sizes)-1)
        cursor=-total/2
        layout=[]
        for w,h in sizes:
            layout.append((cursor+w/2,w,h));cursor+=w+.15
        return layout,total

    def dimensions(extra):
        layout,total=panel_layout(extra)
        top=0.
        for route,(_,_,height) in zip(extra['routes'],layout):
            route=highwayroutes.current_panel(route)
            template=highwayroutes.registry()['templates'].get(route.get('template'),{})
            direction_bottom=max(1.18,height+.05)
            top=max(top,height,direction_bottom+.36 if route.get('direction') else 0.,
                    direction_bottom+.70 if route.get('modifier') and template.get('modifier_plaque',True) else 0.)
        return max(1.05,total),top+.04

    def place(frame, obj, pavements, box, elev, chunks=(), left_hand=False, obstacles=None):
        extra = obj['roadside']
        point = signs._xy(frame, [[obj['lon'], obj['lat']]])[0]
        x0, y0, x1, y1 = box
        if not (x0-QUERY_MARGIN <= point[0] < x1+QUERY_MARGIN and y0-QUERY_MARGIN <= point[1] < y1+QUERY_MARGIN):
            return None
        polygons = signs._outlines(pavements)
        walks=[]
        for _,sp,line,width in pavements:
            for side in getattr(sp,'sides',()):
                cross=signroads.cross(line)*side
                inner=line[:,:2]+cross*width/2
                outer=line[:,:2]+cross*(width/2+sp.walk+1.)
                walks.append(np.vstack([inner,outer[::-1],inner[:1]]))
        if walks:
            polygons=signroads.Outlines([*polygons,*walks])
        approach = signs._xy(frame, extra['approach'])
        source_near = signs._nearest(point, [('', None, approach, 0)])
        if source_near is None:
            return None
        direction = source_near[7]
        choices = []
        for row in pavements:
            fid, sp, line, width = row
            if sp.link:
                continue
            wid = signs._way_id(fid)
            if wid is not None and wid != extra['main_id']:
                continue
            near = signs._nearest(point, [row])
            if near is None or near[0] > 30:
                continue
            travel = near[7]*(sp.dir or 1) if sp.oneway else signs._travel(near, direction)
            if dnp.matmul(travel, direction) >= .8:
                choices.append((near[0], str(fid), near, travel, width))
        if not choices:
            return None
        _, _, near, travel, width = min(choices, key=lambda v: (v[0], v[1]))
        # Suppress a station beside any crossing or driveway rather than moving it
        # into a corner. Same-axis continuation segments are harmless.
        for row in pavements:
            if signs._way_id(row[0]) == extra['main_id']:
                continue
            other = signs._nearest(near[6], [row])
            if other is not None and other[0] < 30. and abs(dnp.matmul(other[7],travel)) < .85:
                return None
        if signs._on_deck(near[6], chunks, 2.):
            return None
        right = np.array([travel[1], -travel[0]])*(-1 if left_hand else 1)
        cross = signroads.cross(near[3])
        k, t = near[4:6]
        edge = abs(dnp.matmul(cross[k]*(1-t)+cross[k+1]*t, right))*width/2
        w, h = dimensions(extra)
        centre = None
        # Entire panel and both supports beyond all generated paved surfaces.
        candidates = ([point] if extra.get('mapped_position') else
                      [near[6]+right*offset for offset in np.arange(edge+w/2+3., edge+w/2+13., 1.)])
        for candidate in candidates:
            if (signs._clear(candidate, w/2+.35, polygons) and not signs._on_deck(candidate, chunks, w/2+1)
                    and (obstacles is None or obstacles.clear(candidate,w/2+.5))):
                centre = candidate
                break
        if centre is None or not roads.box_owns(box, centre[0], centre[1]):
            return None
        z = signs._ground_z(frame, elev, centre)
        offsets = [y for y,_,_ in panel_layout(extra)[0]]
        bases = [signs._ground_z(frame, elev, centre+right*off)-z for off in offsets]
        road_z = signs._ground_z(frame, elev, near[6])-z
        ground = [signs._ground_z(frame,elev,centre+right*off)-z for off in (-w/2,w/2)]
        if not np.isfinite([z,road_z,*bases,*ground]).all() or abs(ground[1]-ground[0])>w*.6:
            return None
        return dict(extra, id=obj['id'], centre=[*centre, z], travel=travel.tolist(), width=w, height=h,
                    bottom=max(1.75+max(bases+ground), road_z+1.6), bases=bases, posts=offsets)

    class Mesh:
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
                if profile is not None:
                    ring=profile[0]*[w,h]+[y,b]
                    triangles=profile[1]
                else:
                    triangles=[(0,i,i+1) for i in range(1,len(ring)-1)]
                material=self.materials.index(name)
                for tri in triangles:
                    points=ring[list(tri)]
                    self.triangle([(.067,*p) for p in points],material)
                    self.uv[-3:]=[((float(p[0])-y)/w+.5,(float(p[1])-b)/h) for p in points]
            else:
                self.white_panel(w,b,h)
                self.guide_text(route.get('network','US:'+route.get('state','')),y,b+h*.76,h*.12,w*.9,black=True)
                self.guide_text(route['number'],y,b+h*.25,h*.4,w*.8,black=True)

        def white_panel(self, width, bottom, height, border=6, fill=1):
            self.rounded(width, bottom, height, .06, .05, 2, back=True, front=False)
            rings = [self.outline(width-2*m, bottom+m, height-2*m, max(.015,.06-m)) for m in (0., .025, .045)]
            for outer, inner, colour in zip(rings, rings[1:], (fill, border)):
                for a, b, c, d in zip(outer, np.roll(outer,-1,axis=0), np.roll(inner,-1,axis=0), inner):
                    self.quad([(.05,*a),(.05,*b),(.05,*c),(.05,*d)], colour)
            inner = rings[-1]
            for i in range(1,len(inner)-1):
                self.triangle([(.05,*p) for p in inner[[0,i,i+1]]], fill)

        def support(self, sign):
            for y, z in zip(sign['posts'], sign['bases']):
                self.box((-.13,y-.032,z-.15),(-.045,y+.032,sign['bottom']+sign['height']-.08),2)

        def route_panel(self, sign):
            b = sign['bottom']
            routes = sign['routes']
            for route,(y,width,height) in zip(routes,panel_layout(sign)[0]):
                route=highwayroutes.current_panel(route)
                # Solid back and edge for a standalone shield (existing guide shields were face-only).
                start = len(self.p)
                template=highwayroutes.registry()['templates'].get(route.get('template'),{})
                self.route_shield(dict(route,y=y,bottom=b,width=width,height=height))
                end = len(self.p)
                triangles = [tri for tri in self.t if min(tri) >= start and max(tri) < end]
                shift = -.12*self.face
                # Only solid face triangles form the backing; lettering is excluded.
                for tri in triangles:
                    pts = [np.asarray(self.p[i])+self.origin for i in tri]
                    index = len(self.p)
                    self.p.extend([p+shift-self.origin for p in pts[::-1]])
                    self.t.append((index,index+1,index+2)); self.mi.append(2); self.uv.extend([(0.,0.)]*3)
                anchor = self.centre.copy()
                self.centre = anchor+self.right*y
                direction = route.get('direction')
                modifier = route.get('modifier')
                direction_bottom=b+max(1.18,height+.05)
                if modifier and template.get('modifier_plaque',True):
                    self.white_panel(1.,direction_bottom+.40,.30)
                    self.guide_text(modifier,0.,direction_bottom+.46,.16,.9,black=True)
                if direction:
                    if route['kind'] == 'interstate':
                        self.white_panel(1.,direction_bottom,.36,border=1,fill=4)
                        self.guide_text(direction,0.,direction_bottom+.07,.19,.86)
                    else:
                        self.white_panel(1.,direction_bottom,.36)
                        self.guide_text(direction,0.,direction_bottom+.07,.19,.86,black=True)
                self.centre = anchor


class routeindex:
    def index_records(ways, coords, relations=None):
        relations = relations or {}
        edges, outgoing, incoming = [], defaultdict(list), defaultdict(list)
        mids = [(wid,coords[refs[len(refs)//2]]) for wid,refs,_ in ways
                if refs and refs[len(refs)//2] in coords]
        states = signstates.states(np.array([p[1] for _,p in mids]),np.array([p[0] for _,p in mids]))
        way_states = dict(zip((wid for wid,_ in mids),states))
        neighbours = defaultdict(set)
        for wid, refs, _ in ways:
            if not way_states.get(wid):
                continue
            for a,b in zip(refs,refs[1:]):
                neighbours[a].add(b); neighbours[b].add(a)
        for wid, refs, tags in sorted(ways, key=lambda r: r[0]):
            if tags.get('access') in ('private', 'no') or tags.get('junction') == 'roundabout':
                continue
            # Missing coordinates split a way; never draw across a missing extract.
            if len(refs) < 2 or any(n not in coords for n in refs):
                continue
            state = str(way_states.get(wid,''))
            if not state:
                continue
            routes = route_refs(tags, relations.get(wid, ()),state)
            highway = tags.get('highway')
            if highway not in ROAD_CLASSES:
                continue
            one = exitsigns._direction(tags)
            if not one and highway == 'motorway' and tags.get('oneway') not in ('no', '0', 'false'):
                one = 1
            for direction in ((one,) if one else (1, -1)):
                rr = refs if direction > 0 else refs[::-1]
                i = len(edges)
                # Bridge and speed tags intentionally do not reset repeater spacing.
                signature = (tuple(routes), '' if routes else tags.get('ref', '') or tags.get('name', ''))
                edges.append((wid, rr, tags, direction, routes, signature))
                outgoing[rr[0]].append(i)
                incoming[rr[-1]].append(i)
        def next_edge(i):
            wid, rr, _, _, _, sig = edges[i]
            choices = [j for j in outgoing[rr[-1]] if edges[j][0] != wid and edges[j][5] == sig]
            if len(choices) != 1:
                return None
            j = choices[0]
            previous = [k for k in incoming[rr[-1]] if edges[k][0] != edges[j][0] and edges[k][5] == sig]
            return j if len(previous) == 1 else None

        following = [next_edge(i) for i in range(len(edges))]
        continued = {j for j in following if j is not None}
        starts = [i for i in range(len(edges)) if i not in continued]
        seen, out = set(), []
        for first in starts + list(range(len(edges))):
            if first in seen:
                continue
            chain, i = [], first
            while i is not None and i not in seen:
                seen.add(i)
                chain.append(i)
                i = following[i]
            refs, owners = [], []
            for i in chain:
                rr = edges[i][1]
                refs.extend(rr if not refs else rr[1:])
                owners.extend([i]*(len(rr)-1))
            path = np.asarray([coords[n] for n in refs])
            scale = np.array([111320.*dmath.cos(math.radians(float(path[:, 1].mean()))), 111320.])
            xy = (path-path[0])*scale
            arc = np.r_[0., np.cumsum(dnp.norm(np.diff(xy, axis=0), axis=1))]
            if arc[-1] < 5:
                continue

            def at(s):
                k = min(len(owners)-1, max(0, int(np.searchsorted(arc, s, side='right')-1)))
                t = np.clip((s-arc[k])/max(arc[k+1]-arc[k], 1e-9), 0, 1)
                return path[k]*(1-t)+path[k+1]*t, k

            # Starts, major intersections and divergences only. A connected route
            # never restarts an interval at a tile or OSM way boundary.
            events = [0.] + [float(arc[k]) for k,n in enumerate(refs) if len(neighbours[n])>2]
            stations=[]
            for event in sorted(set(events)):
                station=event+100.
                if station >= arc[-1]-45. or any(abs(station-other)<45. for other in events if other!=event):
                    continue
                if stations and station-stations[-1][0]<SHIELD_SPACING:
                    continue
                stations.append((station,'shield',{},round(event,3)))
            if not stations:
                continue
            points = np.array([at(s)[0] for s, *_ in stations])
            states = signstates.states(points[:, 1], points[:, 0])
            for (s, kind, content, source_id), point, state in zip(stations, points, states):
                if not state:
                    continue
                _, k = at(s)
                wid, _, tags, direction, routes, _ = edges[owners[k]]
                # Ambiguous SR/SH fallback follows the station's actual state,
                # rather than a long way's midpoint across an administrative border.
                routes=route_refs(tags,relations.get(wid,()),str(state))
                if not ground(tags):
                    continue
                axis = (path[k+1]-path[k])*scale
                axis /= max(dnp.norm(axis), 1e-9)
                if kind == 'shield':
                    if not routes:
                        continue
                    active = [r for r in routes if not any(
                        highwayroutes.network(rel.get('network')) == r.network and str(rel.get('ref')) == r.ref
                        for rel in relations.get(wid,())) or any(
                        highwayroutes.network(rel.get('network')) == r.network and str(rel.get('ref')) == r.ref and
                        rel.get('role','') not in (('backward',) if direction>0 else ('forward',))
                        for rel in relations.get(wid,()))]
                    content = dict(routes=[highwayroutes.panel(r,
                        posted_direction(tags, relations.get(wid, ()), direction, r, axis)) for r in active])
                    if not content['routes']:
                        continue
                start, end = max(0., s-60), min(float(arc[-1]), s+60)
                local = np.vstack([at(start)[0], path[(arc > start) & (arc < end)], at(end)[0]])
                extra = dict(type=kind, point=point.tolist(), approach=local.tolist(), main_id=wid,
                             axis=axis.tolist(), state=str(state), **content)
                out.append(record(('shield-v2', refs[0], refs[-1], source_id, edges[first][3],tuple(routes)), point, extra))
        return unique(out)


class streamedroutes:
    def stations(rows,relations):
        lines=[];neighbours=defaultdict(set);seen=set()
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
                nodes=[tuple(p) for p in np.round(line[:,:2],7)]
                for a,b in zip(nodes,nodes[1:]):
                    if a!=b:neighbours[a].add(b);neighbours[b].add(a)
                if wid and not signroads.is_link(features,i):
                    identity=(str(features.ids[i]),tuple(nodes))
                    if identity not in seen:
                        seen.add(identity);lines.append((wid,line[:,:2],spec,nodes,features,i))
        membership=relations.query(wid for wid,*_ in lines)
        if getattr(relations,'ready',True) is False:return None
        out=[]
        for wid,line,spec,nodes,features,i in lines:
            routes=highwayroutes.recognize({},membership.get(wid,()))
            if not routes:continue
            flags=features.rules.get('flags')
            if flags is not None and any(str(flags.value[r]) in ('is_bridge','is_tunnel','is_under_construction') for r in flags.rows(i)):
                continue
            directions=(spec.dir or 1,) if spec.oneway else (1,-1)
            for direction in directions:
                path=line if direction>0 else line[::-1]
                vertex=nodes[0] if direction>0 else nodes[-1]
                if len(neighbours[vertex])<3:continue
                scale=np.array([111320.*dnp.cos(np.radians(path[:,1].mean())),111320.])
                arc=np.r_[0.,np.cumsum(dnp.norm(np.diff(path,axis=0)*scale,axis=1))]
                if arc[-1]<145.:continue
                def at(distance):
                    distance=min(distance,arc[-1]);k=min(len(path)-2,max(0,int(np.searchsorted(arc,distance,side='right')-1)))
                    t=(distance-arc[k])/max(arc[k+1]-arc[k],1e-9)
                    return path[k]*(1-t)+path[k+1]*t,k
                point,k=at(100.)
                # Reject stations close to another mapped junction along the road.
                ordered=nodes if direction>0 else nodes[::-1]
                if any(abs(arc[j]-100.)<45. for j,n in enumerate(ordered[1:],1) if len(neighbours[n])>2):continue
                axis=(path[k+1]-path[k])*scale;axis/=max(dnp.norm(axis),1e-9)
                # Overture geometry may reverse the original OSM way; membership
                # identifies the road, while generated one-way rules control travel.
                active=routes
                approach=np.vstack([at(40.)[0],path[(arc>40.)&(arc<160.)],at(160.)[0]])
                panels=[highwayroutes.panel(r,routeindex.posted_direction({},membership[wid],direction,r,axis)) for r in active]
                extra=dict(type='shield',point=point.tolist(),approach=approach.tolist(),main_id=wid,
                           axis=axis.tolist(),routes=panels,source='streamed_roads')
                obj=routeindex.record(('streamed-route-v1',wid,vertex,tuple(active),direction),point,extra)
                obj['roadside']=obj.pop('ways')[0];out.append(obj)
        return out



class highwaysigns:
    pass        # as it was; its guide_layout calls the others


_FROZEN = {part.__name__: part for part in (highwayroutes, exitsigns, throughsigns, signlayout, signroads, signcontext,
                                            milemarkers, routemarkers, routeindex, streamedroutes, highwaysigns)}
_old = {}


def _import(name, *args, **kwargs):
    return old(name) if name in _FROZEN else builtins.__import__(name, *args, **kwargs)


def _bind(function, module, owner=None):
    """The function with the module's own globals (and the owner's super()), as if it stood in the module's file."""
    names = function.__code__.co_freevars
    assert names in ((), ('__class__',)), function.__name__
    closure = tuple(types.CellType(owner) for _ in names)
    bound = types.FunctionType(function.__code__, module.__dict__, function.__name__, function.__defaults__, closure)
    bound.__kwdefaults__ = function.__kwdefaults__
    return bound


def _overlay(target, frozen, module):
    for name, value in vars(frozen).items():
        if name.startswith('__') and name != '__init__':
            continue
        if isinstance(value, type):
            _overlay(getattr(target, name), value, module)
        elif isinstance(value, staticmethod):
            setattr(target, name, staticmethod(_bind(value.__func__, module)))
        elif isinstance(value, types.FunctionType):
            setattr(target, name, _bind(value, module, target))
        else:
            setattr(target, name, value)


def old(name):
    """The server's module name as it was before the ports."""
    if name not in _old:
        import test_routeshields_port
        spec = importlib.util.spec_from_file_location(name, SERVER / f'{name}.py')
        module = _old[name] = importlib.util.module_from_spec(spec)
        module.__dict__['__builtins__'] = dict(vars(builtins), __import__=_import)
        spec.loader.exec_module(module)
        for helper in (dmath, dnp, mapcells, re, defaultdict):      # no longer imported by all of them
            module.__dict__.setdefault(helper.__name__, helper)
        _overlay(module, _FROZEN[name], module)
        if name == 'routeindex':        # the test of #2410 keeps this one
            module.unique = _bind(test_routeshields_port.old_unique, module)
    return _old[name]
