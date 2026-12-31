"""Private visual traffic for the local BeamNG installation.

Only the eight standard configurations listed below are read. The generated
TSStatic shapes belong in the player's temporary VFS, never in the mod tree.
"""
from functools import cache
from pathlib import Path
import hashlib
import json
import os
import re
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile

CARS = ('sunburst2_sedan_base', 'vivace_base', 'roamer_base', 'etk800_base_wagon',
        'van_delivery', 'bastion_base', 'covet_base', 'sunburst2_wagon_base')
ARCHIVE = 'content/vehicles/simple_traffic.zip'
PREFIX = 'vehicles/simple_traffic/'
CACHE = 'temp/beamngEarth/shapes/ambient_stock'
RECIPE = 2


@cache
def _traffic_fast():
    # Standalone model readers may start outside the launcher's server path.
    # Cache the module only. Each binding still checks its own ABI.
    import apppaths
    return apppaths._fast()


def read(z, name, limit=4_000_000, prefix=PREFIX):
    item = z.getinfo(prefix + name)
    if item.file_size > limit:
        raise ValueError('oversized stock member ' + name)
    return z.read(item).decode('utf-8-sig')


def parts(z):
    """Index top-level JBeam definitions. Never run JBeam expressions."""
    index = {}
    for name in sorted(z.namelist()):
        if not name.startswith(PREFIX) or not name.endswith('.jbeam'):
            continue
        text = read(z, name[len(PREFIX):])
        text = re.sub(r'//[^\n\r]*|/\*.*?\*/', '', text, flags=re.S)
        heads = list(re.finditer(r'(?m)^[ \t]*"(simple_traffic[\w-]*)"\s*:\s*{', text))
        for i, head in enumerate(heads):
            end = heads[i+1].start() if i+1 < len(heads) else len(text)
            index[head[1]] = text[head.end():end]
    return index


def vector(row, key, default=0.0):
    match = re.search(r'"'+key+r'"\s*:\s*\{([^{}]*)\}', row)
    if not match:
        return [default]*3
    result = []
    for axis in 'xyz':
        value = re.search(r'"'+axis+r'"\s*:\s*"?([^",\s}]+)', match[1])
        raw = value[1] if value else str(default)
        # Stock van spells its rear offset as a literal with a zero adjustment.
        if raw.startswith('$=') and raw.endswith('+0.0'):
            raw = raw[2:-4]
        if raw == '$roamerBumperOffset':
            raw = '0'  # short wheelbase only
        result.append(float(raw))
    return result


def selected(z, db, key):
    body = json.loads(read(z, key+'.pc'))['parts']
    parked = json.loads(read(z, key+'_parked.pc'))['parts']
    if body['simple_traffic_model'] != parked['simple_traffic_model']:
        raise ValueError('parked body differs')
    hubs, rows = {}, []
    for slot, part in body.items():
        axle = slot[-1] if slot in ('simple_traffic_wheels_F', 'simple_traffic_wheels_R') else None
        if axle:
            # The static fitment has explicit mesh transforms instead of axle props.
            part = parked[slot]
        if 'passenger' in slot:
            continue
        section = db.get(part, '')
        for end in 'FR':
            offset = section.find('"simple_traffic_suspension_'+end+'_')
            if offset < 0:
                continue
            offsets = dict(re.findall(r'"\$susp'+end+r'HubOffset([XZ])"\s*:\s*([.\d-]+)', section))
            if len(offsets) == 2:
                x, y, z0 = vector(section[offset:], 'nodeMove')
                hubs[end] = (x+float(offsets['X']), y, z0+float(offsets['Z']))
        # Only rest-state flexbodies. Mesh names in props, beam groups, and
        # deformMaterial entries are not independently visible pieces.
        for block in re.finditer(r'"flexbodies"\s*:\s*\[', section):
            fragment = section[block.end():]
            depth = 1
            for line in fragment.splitlines():
                depth += line.count('[')-line.count(']')
                if depth <= 0:
                    break
                item = re.match(r'\s*\[\s*"(traffic_[\w.-]+)"\s*,\s*\[', line)
                if item and not item[1].endswith(('_dmg', '_damaged')):
                    rows.append((item[1], axle, line))
    if len(hubs) != 2 or not rows:
        raise ValueError('missing chassis or suspension offsets')
    return rows, hubs


class Library:
    """Read only the geometry instances requested by each stock configuration."""
    def __init__(self, z, family, prefix=PREFIX):
        filename = ('traffic_' if prefix == PREFIX else '') + family + '.dae'
        source = read(z, filename, 96_000_000, prefix)
        if '<!DOCTYPE' in source or '<!ENTITY' in source:
            raise ValueError('unsupported XML declaration')
        root = ET.fromstring(source)
        if root.findtext('.//{*}up_axis') != 'Z_UP':
            raise ValueError('unsupported stock axes')
        self.geometry = {'#'+x.get('id'): x for x in root.findall('.//{*}geometry')}
        self.materials = {'#'+x.get('id'): x.get('name') for x in root.findall('.//{*}material')}
        self.nodes = {x.get('name'): x for x in root.findall('.//{*}library_visual_scenes//{*}node')}
        self.saved = {}

    def mesh(self, name):
        if name not in self.saved:
            self.saved[name] = list(self._read(name))
        return self.saved[name]

    def _read(self, name):
        import numpy as np
        node = self.nodes[name]
        matrix = np.fromstring(node.findtext('{*}matrix'), sep=' ').reshape(4, 4)
        instance = node.find('{*}instance_geometry')
        bindings = {m.get('symbol'): self.materials[m.get('target')]
                    for m in instance.findall('.//{*}instance_material')}
        mesh = self.geometry[instance.get('url')].find('{*}mesh')
        arrays = {}
        for source in mesh.findall('{*}source'):
            stride = int(source.find('.//{*}accessor').get('stride'))
            arrays['#'+source.get('id')] = np.fromstring(source.findtext('{*}float_array'), sep=' ').reshape(-1,stride)
        for v in mesh.findall('{*}vertices'):
            arrays['#'+v.get('id')] = arrays[v.find('{*}input').get('source')]
        for triangles in mesh.findall('{*}triangles') + mesh.findall('{*}polylist'):
            count = int(triangles.get('count'))
            if not count:
                continue
            fields = triangles.findall('{*}input')
            width = max(int(f.get('offset')) for f in fields)+1
            idx = np.fromstring(triangles.findtext('{*}p'), dtype=np.int32, sep=' ').reshape(-1,width)
            if triangles.tag.endswith('polylist'):
                # COLLADA interleaves position, normal and UV indices. Fan each
                # face as complete corners to preserve winding and UV seams.
                sizes = np.fromstring(triangles.findtext('{*}vcount'), dtype=np.int64, sep=' ')
                if (len(sizes)!=count or sizes.min()<3 or sizes.max()>64 or sizes.sum()!=len(idx)):
                    raise ValueError('invalid polygon counts')
                start = np.repeat(np.cumsum(sizes)-sizes, sizes-2)
                edge = np.arange(len(start)) - np.repeat(np.cumsum(sizes-2)-(sizes-2), sizes-2)
                idx = idx[np.column_stack((start, start+edge+1, start+edge+2)).ravel()]
            elif len(idx)!=count*3:
                raise ValueError('invalid triangle count')
            def channel(key, size):
                f = next((f for f in fields if f.get('semantic')==key and f.get('set','0')=='0'), None)
                if f is None:
                    return np.zeros((len(idx),size))
                array = arrays[f.get('source')]
                return array[idx[:,int(f.get('offset'))], :size]
            position = channel('VERTEX',3) @ matrix[:3,:3].T + matrix[:3,3]
            normal = channel('NORMAL',3) @ matrix[:3,:3].T
            name = bindings[triangles.get('material')]
            yield name, position, normal, channel('TEXCOORD',2)


def collect(z, db, key, libs):
    rows, hubs = selected(z, db, key)
    family = key.split('_')[0]
    sources = [family] + (['van'] if family=='roamer' else [])
    for f in sources:
        if f not in libs:
            libs[f] = Library(z,f)
    return assemble(rows, hubs, [libs[f] for f in sources])


def assemble(rows, hubs, sources):
    import numpy as np
    body, wheel = [], {'F':[], 'R':[]}
    for name, axle, line in rows:
        if name.startswith('traffic_common_'):
            continue
        model = next((lib for lib in sources if name in lib.nodes), None)
        if model is None:
            raise ValueError('missing mesh '+name)
        offset = np.array(vector(line,'pos'))
        scale = np.array(vector(line,'scale',1.0))
        rx,ry,rz = vector(line,'rot')
        if rx or ry or rz not in (0,180,-180):
            raise ValueError('unsupported stock rotation '+name)
        if axle:
            x, y, height = hubs[axle]
            offset += [np.sign(offset[0])*x,y,height]
        # BeamNG vehicles face -Y, the Earth renderer points local +Y forward.
        rot = np.array([-1,-1,1] if not rz else [1,1,1])
        bucket = wheel[axle] if axle else body
        for material,p,n,uv in model.mesh(name):
            bucket.append((material,p*scale*rot + offset*[-1,-1,1],n*rot,uv))
    if not body or not all(wheel.values()):
        raise ValueError('incomplete body')
    bounds = np.concatenate([p for _,p,_,_ in body])
    lo,hi = bounds.min(0),bounds.max(0)
    length, width = hi[1]-lo[1], hi[0]-lo[0]
    if not (3 < length < 7 and 1.3 < width < 3 and hi[2] < 4):
        raise ValueError('implausible dimensions '+str(hi-lo))
    centre = np.array([0,(hi[1]+lo[1])/2,0])
    info = dict(length=round(float(length),3),width=round(float(width),3))
    def shifted(pieces, shift):
        return [(m,p-shift,n,t) for m,p,n,t in pieces]
    body = shifted(body,centre)
    complete = list(body)
    axles = {}
    for end,pieces in wheel.items():
        vertices = np.concatenate([p for _,p,_,_ in pieces])
        radius = float(np.ptp(vertices[:,2])/2)
        if not (.2 < radius < .55 and 1.1 < np.ptp(vertices[:,0]) < 2.6):
            raise ValueError('wheel geometry out of range')
        hub = np.array([0,-hubs[end][1],hubs[end][2]])
        axles[end] = shifted(pieces,hub)
        info[end] = [round(float(hub[1]-centre[1]),4),round(radius,4)]
        complete.extend(shifted(axles[end],[0,-info[end][0],-radius]))
    return complete,body,axles,info


def material(name, known):
    # TSStatic has no vehicle paint palettes or electrics glow-map bindings.
    if name in ('traffic_paint','traffic_paint_trim','am5eu2','am5eunew1','am5jp2'):
        return 'bne_auto_body'
    if name in known:
        return name
    if any(w in name for w in ('tail', 'brake', 'chmsl', 'rearlights')):
        return 'bne_auto_tail'
    if any(w in name for w in ('beam', 'headlight', 'drl', 'frontlights')):
        return 'bne_auto_white'
    return 'bne_auto_trim'


def simplify(xyz, cell):
    """Only reduce distant geometry. Keep a common position for panel seams.

    A grid cell may straddle two surfaces, e.g. the hood and the inner
    fender. Split cells that turn a surviving triangle inside out. A bounded
    repair pass keeps the first build predictable on dense stock meshes.
    """
    import numpy as np
    if cell is None:
        return xyz, np.ones(len(xyz)//3, dtype=bool)
    grid = np.rint(xyz/cell).astype(np.int64)
    keys = (grid[:,0]*4096+grid[:,1])*4096+grid[:,2]
    inverse = np.unique(keys, return_inverse=True)[1].ravel()
    count = np.bincount(inverse)
    centres = np.column_stack([np.bincount(inverse, weights=a)/count for a in xyz.T])
    points = centres[inverse]
    def areas(vertices):
        a,b,c = vertices.reshape(-1,3,3).transpose(1,0,2)
        return np.cross(b-a, c-a)
    source = areas(xyz)
    for _ in range(1 if cell >= .2 else 2):
        bad = np.einsum('ij,ij->i',source,areas(points)) < -1e-13
        if not bad.any():
            break
        repair = np.zeros(len(count), dtype=bool)
        repair[inverse.reshape(-1,3)[bad]] = True
        restore = repair[inverse]
        # Subdivide only affected cells. Reinstating every original vertex
        # in a large far cell can make its detail heavier than the middle one.
        delta = xyz[restore] - centres[inverse[restore]]
        octant = (delta[:,0]>0)*4 + (delta[:,1]>0)*2 + (delta[:,2]>0)
        bins = 8*inverse
        bins[restore] += octant
        inverse = np.unique(bins,return_inverse=True)[1].ravel()
        count = np.bincount(inverse)
        centres = np.column_stack([np.bincount(inverse, weights=a)/count for a in xyz.T])
        points = centres[inverse]
    return points, np.einsum('ij,ij->i', source, areas(points)) > 1e-14


def detail(pieces, names, cell, known):
    """Weld only identical position/UV/normal tuples at the nearest level."""
    import numpy as np
    xyz = np.concatenate([p for _,p,_,_ in pieces])
    normals = np.concatenate([n for _,_,n,_ in pieces])
    uv = np.concatenate([t for _,_,_,t in pieces])
    materials = np.concatenate([np.full(len(p)//3, names.index(material(m,known)), np.int32)
                                for m,p,_,_ in pieces])
    if not np.isfinite(xyz).all() or np.max(np.abs(xyz)) > 10:
        raise ValueError('stock vertex outside vehicle bounds')
    points,keep = simplify(xyz,cell)
    if not keep.any():
        raise ValueError('empty stock LOD')
    selected = np.repeat(keep,3)
    # Deduplicate identical corners without welding seams in the texture atlas.
    corners = np.column_stack((points[selected], normals[selected], uv[selected])).astype('<f4')
    if not np.isfinite(corners).all():
        raise ValueError('invalid UV or normal')
    _, first, reverse = np.unique(corners.view('V32').ravel(), return_index=True, return_inverse=True)
    values = corners[first]
    return dict(positions=values[:,:3], normals=values[:,3:6], uvs=values[:,6:],
                tris=reverse.reshape(-1,3), tri_materials=materials[keep])


def encode(pieces, known, shape, cells):
    import cdae
    names = sorted({material(m,known) for m,_,_,_ in pieces})
    levels = [detail(pieces,names,cell,known) for cell in cells]
    lods = list(zip((82,32),levels[1:]))
    data = cdae.encode(**levels[0], object_name='bne_'+shape, material=names, lods=lods, packed=False)
    return data, [len(level['tris']) for level in levels]


def atomic(dest, data):
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
    try:
        os.replace(temp,dest)
    finally:
        temp.unlink(missing_ok=True)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def _fleet():
    fast = _traffic_fast()
    fast.require_abi("TRAFFIC_CACHE_ABI", 1, "traffic cache")
    return fast._ef


def _members(z, *, agent):
    # Bound the temporary metadata, even in archives with unrelated models.
    directory = _fleet().TrafficDirectory(agent)
    entries = z.infolist()
    for i in range(0, len(entries), 512):
        directory.extend([(m.filename, m.file_size, m.CRC) for m in entries[i:i+512]])
    return directory.sorted()


def intact(root, marker, stamp, cars=CARS):
    native = _fleet()
    try:
        if marker.stat().st_size > native.TRAFFIC_MARKER_MAX:
            return False
        existing = json.loads(marker.read_bytes())
        if existing['stamp'] != stamp:
            return False
        names = native.traffic_files(list(cars), list(existing['cars']))
        if names is None:
            return False
        for name in names:
            path = root/name
            if path.stat().st_size > native.TRAFFIC_SHAPE_MAX or sha(path.read_bytes()) != existing['files'][name]:
                return False
        return True
    except (OSError,KeyError,ValueError,TypeError):
        return False


def write_car(root, manifest, key, known, complete, body, axles, info):
    info['sourceTriangles'], outputs = _fleet().traffic_outputs(key, [len(x[1]) for x in complete])
    pieces = (complete, body, axles['F'], axles['R'])
    for i, ((shape, cells), part) in enumerate(zip(outputs, pieces, strict=True)):
        data, levels = encode(part, known, shape, cells)
        if i == 0:
            info['triangles'] = levels
        name = shape+'.cdae'
        atomic(root/name,data)
        manifest['files'][name] = sha(data)
    manifest['cars'][key] = info


def generate(archive, root, diagnostic):
    import cdae
    import earthfast
    marker = root/'fleet.json'
    with zipfile.ZipFile(archive) as z:
        members = _members(z, agent=False)
        stamp = sha(json.dumps([RECIPE, earthfast.VERSION, cdae.VERSION_WORD, CARS,
                                members]).encode())
        if intact(root,marker,stamp):
            return 'cached'
        diagnostic('Earth traffic: preparing local vehicle shapes for the first drive or after an update...')
        started = time.monotonic()
        manifest = dict(recipe=RECIPE, stamp=stamp, files={}, cars={})
        db = parts(z)
        known = set()
        for family in ['main']+sorted({key.split('_')[0] for key in CARS}):
            materials = json.loads(read(z,family+'.materials.json'))
            known.update(v.get('mapTo',k) for k,v in materials.items() if isinstance(v,dict))
        # Publish only a complete fleet. An interrupted build uses Earth silhouettes.
        marker.unlink(missing_ok=True)
        for key in CARS:
            complete,body,axles,info = collect(z,db,key,{})
            write_car(root, manifest, key, known, complete, body, axles, info)
        atomic(marker,json.dumps(manifest,sort_keys=True,indent=2).encode())
        diagnostic(f'Earth traffic: {len(CARS)} stock configurations ready in {time.monotonic()-started:.1f} s.')
        return 'built'


def prepare(game_dir, user_dir, diagnostic=print):
    """Run before play. An unavailable game or unsupported revision is non-fatal."""
    if not user_dir:
        return 'unavailable'
    # Keep the optional mod independent of the stock archive and its cache.
    try:
        import ambientagent
        ambientagent.prepare(Path(user_dir).resolve(), diagnostic)
    except Exception as error:
        diagnostic(f'Earth traffic: Agent Traffic unavailable ({error}).')
    marker = None
    try:
        home = Path(user_dir).resolve()
        root = (home/CACHE).resolve()
        if not root.is_relative_to(home) or root != home/CACHE:
            raise ValueError('cache outside user folder')
        marker = root/'fleet.json'
        hint = home/'settings/beamngEarth/ambient-game-dir.txt'
        location = game_dir() if callable(game_dir) else game_dir
        location = location or os.environ.get('BEAMNG_DIR')
        if not location and hint.is_file() and hint.stat().st_size < 4096:
            location = hint.read_text(encoding='utf-8').strip()
        if not location or not Path(location).is_absolute() or not (Path(location)/ARCHIVE).is_file():
            raise ValueError('stock vehicles not found')
        import modtextures
        modtextures.native()
        root.mkdir(parents=True,exist_ok=True)
        return generate(Path(location)/ARCHIVE, root, diagnostic)
    except Exception as error:
        if marker is not None and marker.is_file():
            try:
                marker.unlink()
            except OSError:
                diagnostic('Earth traffic: could not invalidate the previous vehicle cache.')
        diagnostic(f'Earth traffic: local vehicle generation unavailable ({error}). Using fallback shapes.')
        return 'unavailable'
