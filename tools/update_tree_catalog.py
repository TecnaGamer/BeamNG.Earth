"""Generate catalogue heights without loading game art."""
import json
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]


def write_catalog(rows):
    prefix = '/levels/beamng_earth/art/shapes/beamngEarth/trees_europe/'
    lines = ['-- Generated height inventory from tools/tree_assets/models.json; no shape/material loads on require.',
             'local M = { catalog = {} }', "local base = '" + prefix + "'", 'local species = {}']
    for species in ('oak', 'maple', 'beech', 'birch'):
        selected = [x for x in rows if x['species_profile'] == species]
        entries = ["{ base .. '%s', %.9f }" % (Path(x['asset_file']).stem, x['height']) for x in selected]
        lines.append('species.' + species + ' = { ' + ', '.join(entries) + ' }')
    lines += ["for _, s in ipairs({'oak','beech','birch'}) do M.catalog['east_' .. s] = species[s] end",
              'M.catalog.east_deciduous = {}', "for _, s in ipairs({'oak','maple','beech','birch'}) do",
              '  for _, v in ipairs(species[s]) do table.insert(M.catalog.east_deciduous, v) end', 'end',
              'local ready = false', 'function M.ensure()', '  if ready then return true end',
              "  if not FS:fileExists(base .. 'main.materials.json') then return false end",
              "  loadJsonMaterialsFile(base .. 'main.materials.json')", '  ready = true', '  return true',
              'end', 'return M']
    path = ROOT / 'mod/beamng_earth/lua/ge/extensions/beamngEarth/easterntrees.lua'
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


if __name__ == '__main__':
    write_catalog(json.loads((ROOT / 'tools/tree_assets/models.json').read_text(encoding='utf-8')))
