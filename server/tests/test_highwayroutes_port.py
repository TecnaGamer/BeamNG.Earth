"""The highway route identities (highwayroutes.rs, PR #2412) against the Python they replaced: every network, prefix and
alias of the registry with all separators and modifiers, seeded tags and relations, panels and their templates."""
import random
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast  # noqa: E402
import highwayroutes  # noqa: E402
from highwaysigns_reference import old  # noqa: E402
from portcompare import answer, bits  # noqa: E402

OLD = old('highwayroutes')
DATA = highwayroutes.registry()
NETWORKS = sorted(DATA['networks'])
PREFIXES = sorted(set(DATA['prefixes']) | set(DATA.get('context_prefixes', {})) | {'SR', 'SH', 'WYO', 'XX', ''})
MODIFIERS = sorted(set(DATA['modifiers']) | set(DATA.get('modifier_aliases', {})) | {'NOPE', ''})
STATES = sorted({n['state'] for n in DATA['networks'].values() if n.get('state')} | {''})
SEPARATORS = ('', ' ', '-', '.', '  ', ' - ', '--', '\t', ':', '\u00a0', '\u2013')
# Digits, spaces and letters that Python's regexes, strip() and upper() know beside the ASCII ones.
REFS = ('1', '2', 'H1', 'H-1', 'H-3', '80', '0', '007', '95A', '1234', '1234B', '12345', '80a', 'A1A', 'A', '', ' 5 ', '-5',
        '5-', '35W', '\u0661\u0662', '\uff15', '1\u00e9', '\u00df1', '\u01311', '80\n', '\u20035', '1E5', 'FM 10', '\U0001d7db')


def places():
    return NETWORKS + sorted(DATA['aliases']) + ['', 'US', 'US:', 'us:i', ' US:US ', 'US:I:BUSINESS', 'US:US:NOPE', 'US:ZZ',
                                               'US:I:Business:Loop', 'stra\u00dfe', ':', '::', 'US::I', '\u0130', 'US:I:']


class HighwayRoutesPortTest(unittest.TestCase):
    def same(self, name, *args):
        want, got = answer(getattr(OLD, name), *args), answer(getattr(highwayroutes, name), *args)
        self.assertEqual(got, want, (name, args))
        self.assertNotEqual(want[0], 'raised', (name, args))
        return want

    def test_network(self):
        known = 0
        for value in places() + [None, 0, 5]:
            for ending in ('', ':BUSINESS', ':' + 'TRUCK', ':Alternate:Truck', ' '):
                known += self.same('network', value if value is None or not ending else f'{value}{ending}')[1] != ''
        self.assertGreater(known, 2 * len(NETWORKS))

    def test_ref_and_modifier(self):
        found = 0
        for net in NETWORKS + ['', 'US:ZZ']:
            for ref in REFS + (None, 0, 80):
                found += self.same('_ref', ref, net)[1] != ''
        self.assertGreater(found, len(NETWORKS))
        for value in MODIFIERS + ['alt trk', '  bus   loop ', 'Business\tSpur', None, '\u00a0ALT\u2003', 'stra\u00dfe', 'BUS\x1cALT']:
            self.same('_modifier', value)

    def test_every_prefix_with_every_separator(self):
        found = 0
        for prefix in PREFIXES:
            for separator in SEPARATORS:
                for ref in REFS:
                    for state in ('', 'CA', 'TX', 'WY'):
                        found += bool(self.same('recognize', {'ref': f'{prefix}{separator}{ref}'}, (), state)[1])
        self.assertGreater(found, 1000)

    def test_every_modifier(self):
        for modifier in MODIFIERS:
            for text in (f'US 30 {modifier}', f'US30 {modifier.lower()}', f'I-80  {modifier}', f'30 {modifier}'):
                self.same('recognize', {'ref': text})
                self.same('recognize', {'ref': text, 'network': 'US:US', 'modifier': 'Business'})
            self.same('recognize', {'ref': 'US 30', 'modifier': modifier})

    def random_ref(self, rng):
        return ''.join((rng.choice(PREFIXES), rng.choice(SEPARATORS), rng.choice(REFS),
                        rng.choice(('', '', ' ', '  ')), rng.choice(('', '', *MODIFIERS))))

    def random_tags(self, rng):
        tags = {}
        for key in ('ref', 'destination:ref'):
            if rng.random() < .8:
                tags[key] = ''.join(self.random_ref(rng) + rng.choice((';', '|', '/', '; ')) for _ in range(rng.randrange(4)))
        if rng.random() < .4:
            tags['network'] = rng.choice(places())
        if rng.random() < .3:
            tags['modifier'] = rng.choice(MODIFIERS)
        return tags

    def random_relation(self, rng):
        row = dict(network=rng.choice(places()) + rng.choice(('', '', ':BUSINESS', ':Truck')),
                   ref=rng.choice((rng.choice(REFS), self.random_ref(rng), str(rng.randrange(1, 400)))))
        for key, values in (('type', ('route', 'route', 'superroute')), ('route', ('road', 'road', 'bus')),
                            ('modifier', MODIFIERS)):
            if rng.random() < .3:
                row[key] = rng.choice(values)
        if rng.random() < .1:
            del row[rng.choice(('network', 'ref'))]
        return row

    def test_seeded_tags_and_relations(self):
        rng, several, panels = random.Random(2412), 0, 0
        for _ in range(6000):
            tags = self.random_tags(rng)
            relations = [self.random_relation(rng) for _ in range(rng.choice((0, 0, 1, 2, 4)))]
            relations += relations[:rng.randrange(2)]                  # the same membership twice
            state = rng.choice(STATES)
            routes = self.same('recognize', tags, relations, state, rng.random() < .3)
            several += len(routes[1]) > 1
            for route in OLD.recognize(tags, relations, state):
                direction = rng.choice(('', 'NORTH', 'WEST'))
                self.same('panel', highwayroutes.Route(*route), direction)
                panels += 1
        self.assertGreater(several, 300)
        self.assertGreater(panels, 1000)

    def test_templates_at_their_width_limits(self):
        for net in NETWORKS + ['', 'US:ZZ']:
            for modifier in MODIFIERS + ['BUSINESS LOOP', 'business']:
                for ref in ('', '1', '12', '123', '1234', '12345', '\u0661\u0662', '\U0001d7db1'):
                    self.same('template_for', net, ref, modifier)
        for net in NETWORKS:
            for ref in ('1', '80', '1234', 'H1', '95A'):
                self.same('panel', highwayroutes.Route(net, ref, ''), 'EAST')

    def test_cached_panels(self):
        rng = random.Random(2418)
        for _ in range(4000):
            panel = dict(number=rng.choice(REFS), kind=rng.choice(('interstate', 'us', 'state', 'county')))
            if rng.random() < .7:
                panel['network'] = rng.choice(places()) + rng.choice(('', ':BUSINESS', ':ALT:TRUCK'))
            for key, values in (('state', STATES), ('modifier', MODIFIERS), ('direction', ('NORTH', '')),
                                ('template', ('old', None))):
                if rng.random() < .5:
                    panel[key] = rng.choice(values)
            self.same('identity', panel)
            self.same('current_panel', panel)

    def test_empty(self):
        self.assertEqual(self.same('recognize', {}), bits([]))
        self.assertEqual(self.same('recognize', {'ref': None}, [{}]), bits([]))
        self.assertEqual(self.same('recognize', {'ref': ';;|/'}, (), 'CA'), bits([]))

    def test_a_changed_value_is_noticed(self):
        got = highwayroutes.recognize({'ref': 'US 30'})
        self.assertEqual(bits(got), bits(OLD.recognize({'ref': 'US 30'})))
        self.assertNotEqual(bits(got), bits(OLD.recognize({'ref': 'US 31'})))
        self.assertNotEqual(bits(got), bits(OLD.recognize({'ref': 'US 30 ALT'})))

    def test_an_older_module_is_refused(self):
        class Older:
            VERSION, ROAD_SWAP_SNAPSHOT_VERSION, HIGHWAY_ROUTES_ABI = 10 ** 6, 2, 0
            road_swap_snapshot = staticmethod(lambda: None)
        with mock.patch.object(fast, '_ef', Older):
            with self.assertRaisesRegex(fast.NativeMissing, 'HIGHWAY_ROUTES_ABI 1.*' + re.escape(fast.REBUILD)):
                highwayroutes._kernel.__wrapped__()


if __name__ == '__main__':
    unittest.main()
