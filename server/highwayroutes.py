"""Network identities, independent of road class or geographic rendering guesses."""
from functools import lru_cache
import json
from pathlib import Path
from typing import NamedTuple

DATA = Path(__file__).with_name('data')/'shields'


class Route(NamedTuple):
    network: str
    ref: str
    modifier: str = ''


@lru_cache(maxsize=1)
def registry():
    return json.loads((DATA/'networks.json').read_text(encoding='utf-8'))


@lru_cache(maxsize=1)
def _kernel():
    import fast
    fast.require(735, 'highway routes')
    if getattr(fast._ef, 'HIGHWAY_ROUTES_ABI', None) != 1:
        raise fast.NativeMissing(f'highway routes need HIGHWAY_ROUTES_ABI 1: {fast.REBUILD}')
    return fast._ef.HighwayRoutes


@lru_cache(maxsize=1)
def _routes():
    kernel = _kernel()
    data = registry()
    configs = {}
    for key, row in data['networks'].items():
        designs = {}
        for name, v in row.get('design_variants', {}).items():
            if isinstance(v, str):
                v = {'template': v}
            designs[name] = v['template'], v.get('wide_template'), v.get('min_chars', 3)
        widths = [(w['min_chars'], w['template']) for w in row.get('width_variants', ())]
        redirects = [(w['pattern'], w['network']) for w in row.get('ref_networks', ())]
        display = row.get('display_ref')
        configs[key] = (row['kind'], row.get('state'), row['template'], widths, designs,
                        row.get('ref_pattern'), redirects, tuple(display) if display else None)
    contexts = {k: (v['state'], v['network']) for k, v in data.get('context_prefixes', {}).items()}
    return kernel(configs, data['aliases'], data['prefixes'], contexts, data['modifiers'],
                  data.get('modifier_aliases', {}))


def network(value):
    return _routes().network(str(value or ''))


def _ref(value, net):
    return _routes().reference(str(value or ''), net)


def _modifier(value):
    return _routes().modifier(str(value or ''))


def recognize(tags, relations=(), state='', destination=False):
    """Resolve road memberships and way refs. Destination boards skip membership queries."""
    rows = [(str(r.get('type', 'route')), str(r.get('route', 'road')), str(r.get('network') or ''),
             str(r.get('ref') or ''), str(r.get('modifier') or ''))
            for r in (() if destination else relations)]
    result = _routes().recognize(str(tags.get('ref') or ''),
                                 str(tags.get('destination:ref') or '') if destination else None,
                                 str(tags.get('network') or ''), str(tags.get('modifier') or ''),
                                 rows, state or '')
    return [Route(*row) for row in result]


def panel(route, direction=''):
    kind, state, template, display = _routes().panel(route.network, route.ref, route.modifier)
    result = dict(network=route.network, kind=kind, state=state, number=route.ref,
                  modifier=route.modifier, direction=direction, template=template)
    if display is not None:
        result['display_number'] = display
    return result


def template_for(net, ref, modifier=''):
    return _routes().template(net, ref, modifier)


def identity(panel):
    net = _kernel().identity(panel.get('network') or '', panel.get('kind') or '', panel.get('state', ''))
    return net, panel['number'], panel.get('modifier', ''), panel.get('direction', '')


def current_panel(panel):
    """Cached shards/inventories do not freeze an obsolete template choice."""
    change = _routes().current(panel.get('network') or '', panel.get('kind') or '',
                               panel.get('state', ''), panel['number'], str(panel.get('modifier') or ''))
    if change is None:
        return panel
    net, value, template = change
    if net is None:
        return dict(panel, kind=value, template=template)
    return dict(panel, network=net, modifier=value, template=template)
