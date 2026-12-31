"""Make the small traffic silhouettes from dimensions in metres. Run with Python 3.
No game installation, downloaded meshes or external modules are needed.
The local +Y axis is forward. The origin is the centre of the ground footprint.
"""
from collections import defaultdict
from pathlib import Path
from math import cos, sin, tau
from itertools import chain
import json
import uuid

ROOT = Path(__file__).resolve().parents[1] / 'mod/beamng_earth'
DIRECTORY = ROOT / 'levels/beamng_earth/art/shapes/beamngEarth/ambient'
# length, width, roof, rear roof station, front roof station, tyre radius
MODELS = {
    'compact': (4.10, 1.76, 1.47, -.36, .12, .30),
    'sedan': (4.80, 1.84, 1.45, -.23, .10, .32),
    'wagon': (4.72, 1.83, 1.53, -.37, .10, .32),
    'utility': (4.94, 1.96, 1.86, -.38, .10, .38),
    'van': (5.42, 2.02, 2.18, -.46, .20, .36),
}
COLOURS = {
    'body': [1, 1, 1], 'glass': [.065, .11, .16], 'trim': [.035, .04, .046],
    'alloy': [.54, .56, .58], 'white': [.94, .94, .87], 'tail': [.81, .026, .008],
}


class Mesh:
    def __init__(self):
        self.faces = defaultdict(list)
        self.points = {}
        self.normals = {}

    def face(self, material, *vertices):
        indices = [self.points.setdefault(v, len(self.points)) for v in vertices]
        for i in range(2, len(indices)):
            a, b, c = vertices[0], vertices[i-1], vertices[i]
            u, v, w = (t-s for s, t in zip(a, b))
            x, y, z = (t-s for s, t in zip(a, c))
            cross = (v*z-w*y, w*x-u*z, u*y-v*x)
            magnitude = sum(t*t for t in cross)**.5
            normal = tuple(round(t/magnitude, 5) for t in cross)
            n = self.normals.setdefault(normal, len(self.normals))
            self.faces[material].extend([indices[0], n, indices[i-1], n, indices[i], n])

    def belt(self, bottom, top, material):
        for i in range(len(bottom)):
            self.face(material, bottom[i-1], bottom[i], top[i], top[i-1])

    def save(self, name):
        xyz = ' '.join(f'{v:.4f}' for p in self.points for v in p)
        normals = ' '.join(str(v) for v in chain.from_iterable(self.normals))
        effects, materials, triangles, bindings = [], [], [], []
        for part, indices in self.faces.items():
            key = 'bne_auto_' + part
            rgb = ' '.join(map(str, COLOURS[part]))
            effects.append(f'<effect id="{key}-fx"><profile_COMMON><technique sid="common">'
                           f'<lambert><diffuse><color>{rgb} 1</color></diffuse></lambert>'
                           '</technique></profile_COMMON></effect>')
            materials.append(f'<material id="{key}" name="{key}"><instance_effect url="#{key}-fx"/></material>')
            triangles.append(f'<triangles material="{key}" count="{len(indices)//6}">'
                             '<input semantic="VERTEX" source="#vertices" offset="0"/>'
                             '<input semantic="NORMAL" source="#normals" offset="1"/>'
                             f'<p>{" ".join(map(str, indices))}</p></triangles>')
            bindings.append(f'<instance_material symbol="{key}" target="#{key}"/>')
        count = len(self.points)
        node = 'ambient_' + name + '_L1'
        xml = f'''<?xml version="1.0" encoding="utf-8"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
<asset><created>2026-12-28T00:00:00Z</created><modified>2026-12-28T00:00:00Z</modified>
<unit name="meter" meter="1"/><up_axis>Z_UP</up_axis></asset>
<library_effects>{''.join(effects)}</library_effects>
<library_materials>{''.join(materials)}</library_materials>
<library_geometries><geometry id="car" name="{node}"><mesh>
<source id="xyz"><float_array id="coords" count="{count*3}">{xyz}</float_array>
<technique_common><accessor source="#coords" count="{count}" stride="3">
<param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/>
</accessor></technique_common></source>
<source id="normals"><float_array id="vectors" count="{len(self.normals)*3}">{normals}</float_array>
<technique_common><accessor source="#vectors" count="{len(self.normals)}" stride="3">
<param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/>
</accessor></technique_common></source>
<vertices id="vertices"><input semantic="POSITION" source="#xyz"/></vertices>
{''.join(triangles)}</mesh></geometry></library_geometries>
<library_visual_scenes><visual_scene id="Scene"><node id="{node}" name="{node}">
<instance_geometry url="#car"><bind_material><technique_common>{''.join(bindings)}</technique_common>
</bind_material></instance_geometry></node></visual_scene></library_visual_scenes>
<scene><instance_visual_scene url="#Scene"/></scene></COLLADA>
'''
        (DIRECTORY / (name+'.dae')).write_text(xml, encoding='utf8', newline='\n')


def body(style, length, width, height, back, front, tyre):
    mesh = Mesh()
    half = width/2
    belt = .62 + height*.20

    def ring(w, a, b, z):
        y, end, x = a*length, b*length, w*half
        return [(-x+.14,y,z), (x-.14,y,z), (x,y+.15,z), (x,end-.15,z),
                (x-.14,end,z), (-x+.14,end,z), (-x,end-.15,z), (-x,y+.15,z)]

    base = ring(.91, -.47, .47, .18)
    bumper = ring(1, -.50, .50, .44)
    hood = ring(.97, -.49, .485, belt-.08)
    sill = ring(.95, max(-.49, back-.16), front+.16, belt)
    glass = ring(.82, back, front, height-.055)
    cap = ring(.79, back+.01, front-.01, height)
    mesh.face('trim', *reversed(base))
    mesh.belt(base, bumper, 'trim')
    mesh.belt(bumper, hood, 'body')
    mesh.belt(hood, sill, 'body')
    mesh.belt(sill, glass, 'glass')
    mesh.belt(glass, cap, 'body')
    mesh.face('body', *cap)
    for side in (-1, 1):
        # Window divider and two tyres with recessed hubs.
        for y in (back+.045, front-.14):
            mesh.face('body', (side*.956*half,y*length,belt), (side*.956*half,y*length+.085,belt),
                      (side*.826*half,y*length+.085,height-.054), (side*.826*half,y*length,height-.054))
        for station in (-.303, .303):
            def circle(x, r):
                return [(side*x, length*station+r*cos(i*tau/14), tyre+r*sin(i*tau/14)) for i in range(14)]
            outer = circle(half+.012, tyre)
            mesh.belt(circle(half-.19, tyre), outer, 'trim')
            mesh.face('trim', *outer[::side])
            mesh.face('alloy', *circle(half+.018, tyre*.63)[::side])
            mesh.face('trim', *circle(half+.021, tyre*.36)[::side])
        for end in (-1, 1):
            y = end*(length*.5+.002)
            def panel(left, right, z, h, colour):
                if (right-left)*end > 0:
                    left, right = right, left
                mesh.face(colour, (left,y,z), (right,y,z), (right,y,z+h), (left,y,z+h))
            panel(.45*half*side, .88*half*side, belt-.27, .13, 'white' if end>0 else 'tail')
            panel(0, .37*side, .46, .18, 'trim')
            panel(0, .21*side, .26, .105, 'white')
    mesh.save(style)


def build():
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    materials = {}
    for part, rgb in COLOURS.items():
        name = 'bne_auto_' + part
        stage = dict(baseColorFactor=rgb+[1], roughnessFactor=.45, metallicFactor=.15)
        if part == 'body':
            stage['instanceDiffuse'] = True
        if part in ('white', 'tail'):
            stage['emissiveFactor'] = rgb
        materials[name] = dict(name=name, mapTo=name, version=1.5, doubleSided=True,
                               persistentId=str(uuid.uuid5(uuid.NAMESPACE_URL, name)),
                               Stages=[stage, {}, {}, {}], **{'class': 'Material'})
    (DIRECTORY/'main.materials.json').write_text(json.dumps(materials, indent=2)+'\n', encoding='utf8', newline='\n')
    for style, dimensions in MODELS.items():
        body(style, *dimensions)
    # One rotating face per wheel, with the static tyre remaining on the body at all distances.
    rim = Mesh()
    for i in range(5):
        a = tau*i/5
        rim.face('alloy', (0,0,0), (0,.18*cos(a),.18*sin(a)), (0,.18*cos(a+.37),.18*sin(a+.37)))
    rim.save('rim')


if __name__ == '__main__':
    build()
