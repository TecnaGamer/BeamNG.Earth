"""Borders route only eligible broadleaves; unknowns, clumps and winter states stay stock."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import easterntrees as east
import vegetation as veg


class Borders:
    def __init__(self, codes): self.codes, self.points = codes, None
    def codes_at(self, points): self.points = points; return self.codes


class EasternTreesTest(unittest.TestCase):
    def setUp(self):
        self.enabled = patch.object(east,'ON',True)
        self.enabled.start()
        self.addCleanup(self.enabled.stop)

    def test_disabled_does_not_even_ask_for_borders(self):
        groups=np.array([veg.G_DECIDUOUS],np.uint8)
        with patch.object(east,'ON',False),patch('countrybounds.bundled') as lookup:
            self.assertIs(east.route(groups,[50],[16],veg.GROUPS),groups)
            lookup.assert_not_called()

    def test_each_supported_country_and_no_border_guess(self):
        groups = np.full(8, veg.G_OAK, np.uint8)
        lat = np.arange(8, dtype=float); lon = lat + 10
        borders = Borders(['UA','PL','CZ','SK','DE','US',None,'AT'])
        result = east.route(groups, lat, lon, veg.GROUPS, borders)
        self.assertEqual(result.tolist(), [len(veg.GROUPS)+1]*4 + [veg.G_OAK]*4)
        np.testing.assert_array_equal(borders.points, np.column_stack((lat, lon)))
        np.testing.assert_array_equal(groups, np.full(8, veg.G_OAK))

    def test_no_lookup_for_conifers_clumps_or_leafless(self):
        groups = np.array([veg.G_CONIFER,veg.G_SHRUB,veg.G_DECIDUOUS_CLUMP,veg.G_LEAFOFF_N],np.uint8)
        borders = Borders([])
        self.assertIs(east.route(groups, np.zeros(4), np.zeros(4), veg.GROUPS, borders), groups)
        self.assertIsNone(borders.points)

    def test_wire_names_and_json_rows_agree_without_mutating_facts(self):
        groups = np.array([veg.G_DECIDUOUS,veg.G_OAK,veg.G_BEECH,veg.G_BIRCH],np.uint8)
        z = np.zeros(4); h = np.full(4,18.)
        it = veg.Items(z,z,h,h,np.zeros(4,np.uint8),groups,z,z,np.ones(4))
        with patch('countrybounds.bundled', return_value=Borders(['CZ']*4)):
            rows = veg._tile_rows(it,z,z,z,None,False,50,16)
            import json
            encoded = json.loads(veg._tile_rows(it,z,z,z,None,True,50,16))
        self.assertEqual(rows,encoded)
        self.assertEqual([veg.groups_list()[r[0]] for r in rows],list(east.GROUPS))
        np.testing.assert_array_equal(it.group,groups)
        self.assertEqual([r[6] for r in rows],[18.]*4)

    def test_border_signature_participates_in_cache_identity(self):
        with patch('countrybounds.signature',return_value='absent'): a=east.signature()
        with patch('countrybounds.signature',return_value='borders-v2'): b=east.signature()
        self.assertNotEqual(a,b)
