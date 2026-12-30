"""Resolve guide-sign records and panel conflicts before assigning tile ownership."""
import numpy as np

import exitsigns

MARGIN = 100.                 # contains neighbouring panels, supports and fallback moves


def _native():
    import fast
    fast.require(735, 'guide sign placement')
    if getattr(fast._ef, 'SIGN_LAYOUT_ABI', None) != 1:
        raise fast.NativeMissing(f'guide sign placement needs SIGN_LAYOUT_ABI 1: {fast.REBUILD}')
    return fast._ef


def label_key(label):
    norm = lambda s: ' '.join(str(s).upper().split())
    return (norm(label.get('ref', '')), tuple(sorted(norm(s) for s in label.get('names', ()))),
            tuple(sorted(norm(s) for s in label.get('routes', ()))), norm(label.get('direction', '')))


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
    labels, rows = {}, []
    for obj, end, travel, before, _ in candidates:
        extra = obj['exit']
        key = label_key(extra['label']), extra['side']
        rows.append((tuple(end), tuple(travel), tuple(before), labels.setdefault(key, len(labels))))
    return [[candidates[i][0] for i in group] for group in _native().sign_groups(rows)]


def owns(box, sign):
    return _native().sign_owns(box, sign['centre'][:2])


def _envelope(native, sign):
    if 'panels' in sign:
        width = height = 0.
        panels = [(p['offset'], p['width'], p['height']) for p in sign['panels']]
        if not panels:
            raise ValueError('max() iterable argument is empty')
    else:
        panels = None
        width, height = sign['width'], sign['height']
    centre = sign['centre']
    return native.SignEnvelope(centre[:2], centre[2] if len(centre) > 2 else 0., sign['travel'],
                               sign['bottom'], width, height, panels)


def overlap(a, b, clearance=.5):
    """Panel envelopes, including exit tabs, on both local axes of a bend."""
    native = _native()
    return _envelope(native, a).overlaps(_envelope(native, b), clearance)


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
    # Intern record keys locally. The native layout retains only numbers and
    # accepted envelopes, in gantry order followed by roadside order.
    native = _native()
    layout, signatures = native.SignLayout(), {}

    def overhead_key(sign):
        signature = sign['distance'], tuple(board_key(p, sign) for p in sign['panels'])
        return signatures.setdefault(signature, len(signatures))

    gantries = []
    for sign in overheads:
        key = overhead_key(sign)
        shape = _envelope(native, sign)
        duplicate, collided = layout.inspect(key, shape)
        if duplicate:
            continue
        replace = None
        if collided is not None:
            other = gantries[collided]
            panels, keys = [], set()
            prefer_other = shape.merge(_envelope(native, other), sign['distance'] == other['distance'],
                                       any(p['exit'] for p in sign['panels']),
                                       any(p['exit'] for p in other['panels']))
            if prefer_other is not None:
                distance = other['distance'] if prefer_other else sign['distance']
                for assembly in (other, sign):
                    for p in assembly['panels']:
                        key = board_key(p, assembly)
                        if key not in keys:
                            keys.add(key)
                            panels.append(dict(p, side=p.get('side', assembly.get('side', 1))))
                panels.sort(key=lambda p: (p['offset'], board_key(p, other)))
            # Try combining compatible boards; otherwise move the assembly along
            # its approach and recheck both support locations and height.
            attempts = [(None, point) for point in shape.retries()]
            if panels:
                attempts.insert(0, (collided, other['centre'][:2]))
            for skip, point in attempts:
                combining = skip is not None
                base = other if combining else sign
                result = throughsigns._assembly(frame, objects[base['id']], contexts[base['id']], np.asarray(point),
                    np.asarray(base['travel']), (0., 0., 0., 0.), elev, chunks, None,
                    side=base.get('side', 1), distance=distance if combining else base['distance'], allow_outside=True,
                    branch_panels=panels if combining else [dict(p, side=p.get('side', sign.get('side', 1)))
                                                           for p in sign['panels']])
                if result:
                    trial = _envelope(native, result)
                    if not layout.blocked(trial, skip):
                        sign, shape, replace = result, trial, skip
                        key = overhead_key(sign)
                        break
            else:
                continue
        layout.accept(key, shape, replace)
        if replace is not None:
            gantries.pop(replace)
        gantries.append(sign)

    out = []
    for sign in sorted(roadside, key=lambda s: (s['id'], s['kind'], s['advance_m'])):
        # Small gore panels display only EXIT/ref and the arrow, not destination names.
        key = (sign['label']['ref'], sign['side']) if sign['kind'] == 'ramp' else label_key(sign['label'])
        signature = key, sign['kind'], sign['distance'], sign['side']
        key = signatures.setdefault(signature, len(signatures))
        shape = _envelope(native, sign)
        duplicate, collided = layout.inspect(key, shape)
        if duplicate:
            continue
        trial = sign
        if collided is not None:
            pavements = contexts[sign['id']]
            for point in shape.retries():
                centre = np.asarray(point)
                if (not exitsigns._clear(centre, sign['width']/2.+.5, exitsigns._outlines(pavements))
                        or exitsigns._on_deck(centre, chunks, sign['width']/2.+1.)):
                    continue
                trial = exitsigns._make_sign(objects[sign['id']], sign['kind'], centre,
                    np.asarray(sign['travel']), np.r_[centre, exitsigns._ground_z(frame, elev, centre)],
                    frame, elev, sign['side'], sign['width'], sign['height'],
                    sign['distance'], sign['advance_m'], sign['state'])
                shape = _envelope(native, trial)
                if not layout.blocked(shape, None):
                    break
            else:
                continue
        layout.accept(key, shape, None)
        out.append(trial)
    return out, gantries
