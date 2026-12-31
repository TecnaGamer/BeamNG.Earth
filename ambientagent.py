"""Optional Agent Traffic models. Only read data from the player's local ZIP.
No archive member is extracted or executed. Outputs stay in the user cache.
"""
import json
import re
import zipfile

import ambientstock as stock

CACHE = 'temp/beamngEarth/shapes/ambient_agent'
RECIPE = 1
# One regular road configuration per supported body. Keep initial work bounded.
GROUPS = {
    'eunew1': ('fmfiesta_stock', 'rc3series_stock', 'fhtransit_stock', 'rcq7_stock',
               'gtgolf_stock', 'fmmazda2_stock', 'fmleaf_stock', 'fmpolo_stock'),
    'eu2': ('am5corolla_stock', 'am5qashqai_stock', 'am5panda_stock', 'am5scenic2_stock'),
    'jp2': ('am5crown220_standard', 'am5alto36_stock', 'am5jimny64_kei_base',
            'am5freed1_stock_base', 'am5jpntaxi_stock', 'am5hijet500_stock'),
}


def index(z, prefix, family):
    sections = {}
    for name in sorted(z.namelist()):
        if not name.startswith(prefix + family + '/') or not name.endswith('.jbeam'):
            continue
        text = stock.read(z, name, prefix='')
        text = re.sub(r'//[^\n\r]*|/\*.*?\*/', '', text, flags=re.S)
        heads = list(re.finditer(r'(?m)^[ \t]*"((?:agent_traffic_|'+family+r'_)[\w-]+)"\s*:\s*\{', text))
        for i, head in enumerate(heads):
            end = heads[i+1].start() if i+1 < len(heads) else len(text)
            sections[head[1]] = text[head.end():end]
    return sections


def selection(z, prefix, model, key):
    family = key.split('_')[0]
    parts = json.loads(stock.read(z, key+'.pc', prefix=prefix))
    if parts['model'] != model:
        raise ValueError('model mismatch')
    db = index(z, prefix, family)
    selected = parts['parts']
    body = db[selected[model+'_model']]
    # A saved configuration can omit default trim or reference an older
    # slot. Honour explicit empty slots and fill only missing defaults.
    for slot, default in re.findall(r'\[\s*"('+family+r'_\w+)"\s*,\s*"(\w+)"', body):
        if default in db:
            selected.setdefault(slot, default)
    chassis = '\n'.join(db.get(part, '') for part in selected.values())
    hubs, rows = {}, []
    for end in 'FR':
        tag = '"'+model+'_suspension_'+end+'"'
        line = next((line for line in chassis.splitlines() if tag in line and '"nodeOffset"' in line), None)
        if not line:
            raise ValueError('missing axle offset')
        hubs[end] = stock.vector(line, 'nodeOffset')
    for slot, part in selected.items():
        axle = slot[-1] if slot in (model+'_wheels_F', model+'_wheels_R') else None
        if axle:
            part += '_parked'
        if not part or 'licenseplate' in slot:
            continue
        section = db.get(part, '')
        for block in re.finditer(r'"flexbodies"\s*:\s*\[', section):
            depth = 1
            for line in section[block.end():].splitlines():
                depth += line.count('[')-line.count(']')
                if depth <= 0:
                    break
                item = re.match(r'\s*\[\s*"([\w.-]+)"\s*,\s*\[', line)
                if item and item[1].startswith(family+'_') and not item[1].endswith(('_dmg','_damaged')):
                    rows.append((item[1], axle, line))
    if not any(name in (family+'_body', family+'_cab') for name, _, _ in rows):
        raise ValueError('missing body')
    if not all(any(a == end for _, a, _ in rows) for end in 'FR'):
        raise ValueError('missing static wheels')
    return rows, hubs


def car(z, group, key):
    model = 'agent_traffic_'+group
    prefix = 'vehicles/'+model+'/'
    family = key.split('_')[0]
    rows, hubs = selection(z, prefix, model, key)
    lib = stock.Library(z, family, prefix)
    complete, body, axles, info = stock.assemble(rows, hubs, [lib])
    info['model'] = model
    known = set()
    for stem in ('main', 'lights', family):
        name = stem+'.materials.json'
        if prefix+name not in z.NameToInfo:
            continue
        materials = json.loads(stock.read(z, name, prefix=prefix))
        known.update(v.get('mapTo', k) for k, v in materials.items() if isinstance(v, dict))
    return known, complete, body, axles, info


def generate(archive, root, diagnostic):
    import cdae
    import earthfast
    marker = root/'fleet.json'
    with zipfile.ZipFile(archive) as z:
        members = sorted((i.filename, i.file_size, i.CRC) for i in z.infolist()
                         if i.filename.startswith('vehicles/agent_traffic_') and
                         i.filename.endswith(('.jbeam', '.pc', '.dae', '.materials.json')))
        if len(members) > 3000 or sum(s for _, s, _ in members) > 1_500_000_000:
            raise ValueError('unexpected Agent Traffic archive size')
        native_json = stock._traffic_json()
        stamp = stock.sha(native_json.traffic_agent_stamp(
            RECIPE, stock.RECIPE, earthfast.VERSION, cdae.VERSION_WORD, list(GROUPS.items()), members))
        keys = [k for group in GROUPS.values() for k in group]
        if marker.is_file() and marker.stat().st_size <= 64_000:
            try:
                cached = json.loads(marker.read_bytes())['cars']
                if (isinstance(cached, dict) and cached and set(cached) <= set(keys)
                        and stock.intact(root, marker, stamp, cached)):
                    return 'cached'
            except (ValueError, KeyError, TypeError):
                pass
        marker.unlink(missing_ok=True)
        manifest = dict(recipe=RECIPE, stamp=stamp, files={}, cars={})
        diagnostic('Earth traffic: preparing local Agent Traffic models...')
        for group, configs in GROUPS.items():
            for key in configs:
                try:
                    stock.write_car(root, manifest, key, *car(z, group, key))
                except (ValueError, KeyError, IndexError, TypeError, AttributeError, SyntaxError) as exc:
                    diagnostic(f'Earth traffic: skipped Agent Traffic {key} ({exc})')
        count = len(manifest['cars'])
        if not count:
            return 'unavailable'
        stock.atomic(marker, native_json.traffic_manifest(manifest, stock=False))
        diagnostic(f'Earth traffic: {count} Agent Traffic models ready.')
        return 'built'


def prepare(home, diagnostic=print):
    archive = home/'mods/repo/agent_traffic_mod.zip'
    root = (home/CACHE).resolve()
    if root != home/CACHE:
        raise ValueError('unexpected Agent Traffic cache path')
    marker = root/'fleet.json'
    if not archive.is_file():
        marker.unlink(missing_ok=True)
        return 'unavailable'
    db = home/'mods/db.json'
    try:
        if db.is_file() and db.stat().st_size <= 32_000_000:
            active = json.loads(db.read_bytes()).get('mods', {}).get('agent_traffic_mod', {}).get('active')
            if active is False:
                marker.unlink(missing_ok=True)
                return 'disabled'
        import modtextures
        modtextures.native()
        root.mkdir(parents=True, exist_ok=True)
        return generate(archive, root, diagnostic)
    except Exception:
        marker.unlink(missing_ok=True)
        raise
