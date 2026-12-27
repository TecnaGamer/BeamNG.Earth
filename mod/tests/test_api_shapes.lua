-- luajit mod/tests/test_api_shapes.lua  (the modding API's shapes, 1.15: api.registerShapes / unregisterShapes over
-- trees.register / unregister; docs/ADDONS.md "Shapes")
-- A registration fills a group's catalog (a new group, or one the catalog has: replaced), its draw distance and
-- collision; a bad one changes nothing; two owners on one group: the latest wins and unregistering puts back the one
-- under it, then the catalog's own; a fresh vegetation module (a codeswap reload) gets the kept registrations and the
-- shapesCatalog event; M.pick draws the registered shapes. A shape path must end in .dae or .cdae and
-- have no '..'; a shape file not there is skipped (the call still true), not raised.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')

local hooks = {}
extensions = { hook = function(name, info) hooks[#hooks + 1] = { name, info } end }
local api = require('beamngEarth/api')
beamngEarth_api = api       -- (as the game names the extension: trees.lua tells it of its load)
local trees = require('beamngEarth/trees')

T.check(api.has('shapes') and select(2, api.version()) >= 15, 'shapes: has() and minor version 15')

-- the first update sees the vegetation module: the event, for mods to register
api.onUpdate(0.016)
local function count(name)
  local n = 0
  for _, h in ipairs(hooks) do if h[1] == name then n = n + 1 end end
  return n
end
T.check(count('onBeamNGEarthShapesCatalog') == 1, 'the event when the vegetation module is first seen')
api.onUpdate(0.016)
T.check(count('onBeamNGEarthShapesCatalog') == 1, 'once: not every frame')

-- a group the catalog lacks (a newer server's species group)
T.check(trees.CATALOG.au_brushbox == nil, 'no such group before')
local ok = api.registerShapes('au_flora', {
  au_brushbox = { shapes = { { '/mods/x/brushbox_a.dae', 12.0 }, { '/mods/x/brushbox_b.dae', 18.0 } }, maxM = 900 },
  au_hedge = { shapes = { { '/mods/x/lillypilly.dae', 2.0 } }, maxM = 250, noCollide = true },
})
T.check(ok == true, 'registered')
T.check(#trees.CATALOG.au_brushbox == 2 and trees.GROUP_MAX_M.au_brushbox == 900, 'the shapes and the draw distance')
T.check(trees.NO_COLLIDE.au_hedge == true and not trees.NO_COLLIDE.au_brushbox, 'hedges never collide, trees may')
local shape, sc = trees.pick('au_brushbox', 17.0, 0.3)
T.check(shape == '/mods/x/brushbox_b' and math.abs(sc - 17 / 18) < 1e-9, 'pick: the registered shape nearest its height')

-- a bad registration changes nothing
local bad, why = api.registerShapes('broken', { au_brushbox = { shapes = { { '', 3 } } } })
T.check(bad == false and type(why) == 'string', 'a malformed shape: refused, with why')
T.check(trees.CATALOG.au_brushbox[1][1] == '/mods/x/brushbox_a', 'and the catalog untouched')
T.check(api.registerShapes('broken', { au_brushbox = { shapes = { { '/a.dae', 3 } }, maxM = -1 } }) == false, 'maxM > 0')
T.check(api.registerShapes('', { g = { shapes = { { '/a.dae', 3 } } } }) == false, 'an owner is needed')
-- shape paths: a .dae or a .cdae file, never a climb out of a folder
local nodae, whyExt = api.registerShapes('broken', { au_brushbox = { shapes = { { '/mods/x/brushbox_c.png', 3 } } } })
T.check(nodae == false and type(whyExt) == 'string', 'a path not ending in .dae or .cdae: refused')
T.check(api.registerShapes('broken', { au_brushbox = { shapes = { { '/mods/x/brushbox_c', 3 } } } }) == false,
  'a path with no extension: refused')
T.check(api.registerShapes('broken', { au_brushbox = { shapes = { { '/mods/x/../../levels/x/tree.dae', 3 } } } }) == false,
  'a path with ..: refused')
T.check(trees.CATALOG.au_brushbox[1][1] == '/mods/x/brushbox_a' and trees.registered.broken == nil,
  'and nothing changed')
T.check(trees.shapePath('/mods/x/rock.cdae') == '/mods/x/rock.cdae' and trees.shapePath('/mods/x/rock.dae') == '/mods/x/rock',
  'kept as the catalog keeps them: a .cdae whole, a .dae without its extension (itemType adds it)')

-- a shape file not there: skipped, not raised
local realFS = FS
FS = { fileExists = function(_, p) return p ~= '/mods/x/missing.dae' and p ~= '/mods/x/gone.dae' end }
local okMiss, skippedList = api.registerShapes('missing', {
  au_bottlebrush = { shapes = { { '/mods/x/missing.dae', 3 }, { '/mods/x/bottlebrush.dae', 4 } } },
  au_gone = { shapes = { { '/mods/x/gone.dae', 5 } } },
})
FS = realFS
T.check(okMiss == true and type(skippedList) == 'table' and #skippedList == 2, 'a missing file: still true, the skipped paths')
T.check(#trees.CATALOG.au_bottlebrush == 1 and trees.CATALOG.au_bottlebrush[1][1] == '/mods/x/bottlebrush',
  'the variants that are there registered')
T.check(trees.CATALOG.au_gone == nil, 'a group with none of its files there left as it was')
api.unregisterShapes('missing')
T.check(trees.CATALOG.au_bottlebrush == nil, 'unregistered')

-- a group the catalog has: replaced, then put back
local before = trees.CATALOG.shrub
local beforeMax = trees.GROUP_MAX_M.shrub
T.check(api.registerShapes('second', { shrub = { shapes = { { '/mods/y/grevillea.dae', 1.5 } }, maxM = 300 } }) == true,
  'an existing group')
T.check(trees.CATALOG.shrub[1][1] == '/mods/y/grevillea' and trees.GROUP_MAX_M.shrub == 300, 'replaced')
T.check(api.registerShapes('third', { shrub = { shapes = { { '/mods/z/banksia.dae', 1.8 } } } }) == true, 'a second owner')
T.check(trees.CATALOG.shrub[1][1] == '/mods/z/banksia' and trees.GROUP_MAX_M.shrub == beforeMax,
  'the latest wins; no maxM: the catalog own distance')
api.unregisterShapes('third')
T.check(trees.CATALOG.shrub[1][1] == '/mods/y/grevillea' and trees.GROUP_MAX_M.shrub == 300,
  'unregistering puts back the one under it')
api.unregisterShapes('second')
T.check(trees.CATALOG.shrub == before and trees.GROUP_MAX_M.shrub == beforeMax, 'then the catalog own')

-- registering again under one owner replaces its earlier registration
api.registerShapes('au_flora', { au_jacaranda = { shapes = { { '/mods/x/jacaranda.dae', 9.0 } } } })
T.check(trees.CATALOG.au_brushbox == nil and trees.CATALOG.au_hedge == nil and trees.CATALOG.au_jacaranda ~= nil,
  'the owner earlier groups gone with it')

-- a codeswap reload: a fresh vegetation module gets the kept registrations and the event again
package.loaded['beamngEarth/trees'] = nil
local fresh = require('beamngEarth/trees')
T.check(fresh ~= trees and fresh.CATALOG.au_jacaranda == nil, 'a fresh module starts from its own catalog')
api.onUpdate(0.016)
T.check(fresh.CATALOG.au_jacaranda and fresh.CATALOG.au_jacaranda[1][1] == '/mods/x/jacaranda',
  'the api applies the kept registration to it')
T.check(count('onBeamNGEarthShapesCatalog') == 2, 'and the event again')

api.unregisterShapes('au_flora')
T.check(fresh.CATALOG.au_jacaranda == nil, 'unregistered')

-- the order survives a fresh module: the latest registration of a group still wins (the api gave them back in its
-- table's order, which differs from run to run)
for round = 1, 6 do
  local names = {}
  for i = 1, 8 do names[i] = string.format('mod_%d_%d', round, (i * 5) % 8) end
  for i, owner in ipairs(names) do
    api.registerShapes(owner, { shrub = { shapes = { { '/mods/' .. owner .. '.dae', 1 + i / 10 } } } })
  end
  package.loaded['beamngEarth/trees'] = nil
  fresh = require('beamngEarth/trees')
  api.onUpdate(0.016)
  T.check(fresh.CATALOG.shrub[1][1] == '/mods/' .. names[8], 'a fresh module: the latest registration on top')
  for i = 8, 2, -1 do
    api.unregisterShapes(names[i])
    T.check(fresh.CATALOG.shrub[1][1] == '/mods/' .. names[i - 1], '... and the ones under it in their order')
  end
  api.unregisterShapes(names[1])
end

-- what the mod itself changes while a group is registered stays under the registration, and comes back after it
do
  local t = fresh
  local townsigns = require('beamngEarth/townsigns')
  api.registerShapes('signs', { bne_town_x = { shapes = { { '/mods/s/sign.dae', 2.5 } }, maxM = 120 } })
  local realCreate = createObject
  createObject = function() return setmetatable({}, { __index = function() return function() end end }) end
  townsigns.register(t, { bne_town_x = { shape = '3', material = 'm_x', texture = '/t.png' } })
  createObject = realCreate
  T.check(t.CATALOG.bne_town_x[1][1] == '/mods/s/sign' and t.GROUP_MAX_M.bne_town_x == 120,
    "a town sign's face coming later does not take the group back")
  api.unregisterShapes('signs')
  T.check(t.CATALOG.bne_town_x ~= nil and t.CATALOG.bne_town_x[1][1] ~= '/mods/s/sign'
    and t.GROUP_MAX_M.bne_town_x == townsigns.MAX_M, '... and is there once the add-on lets it go (it was gone for good)')

  local g = next(t.LEAFOFF)
  api.registerShapes('leaf', { [g] = { shapes = { { '/mods/l/tree.dae', 9 } } } })
  local bareMonth, leafMonth = t.LEAFOFF[g][1], nil
  for m = 1, 12 do
    local bare = false
    for _, b in ipairs(t.LEAFOFF[g]) do if b == m then bare = true end end
    if not bare then leafMonth = m end
  end
  for _, m in ipairs({ bareMonth, leafMonth, bareMonth }) do
    t.applySeason(m)
    T.check(t.CATALOG[g][1][1] == '/mods/l/tree', 'the season leaves a registered group alone')
  end
  api.unregisterShapes('leaf')
  T.check(t.CATALOG[g] == t.BARE, "... and its own trees are the season's of now, not of when it was registered")
  t.applySeason()
end

-- the prop draw distance setting: a registered draw distance is scaled as the group's own, and so is what comes back
do
  local t = fresh
  local g
  for name in pairs(t.PROP_CLASS) do if t.GROUP_MAX_M[name] and (not g or name < g) then g = name end end
  t.setPropDistance('farther')
  local own = t.capsNow[g]
  api.registerShapes('far', { [g] = { shapes = { { '/mods/f/a.dae', 1 } }, maxM = 100 } })
  T.check(t.GROUP_MAX_M[g] == 100 and t.capsNow[g] == t.propCap(100, t.PROP_SCALE.farther[t.PROP_CLASS[g]]),
    'farther: the registered distance, scaled')
  api.unregisterShapes('far')
  T.check(t.capsNow[g] == own, "... and the group's own again")
  t.setPropDistance('normal')
end

T.check(api.unregisterShapes(nil) == false, 'no owner: nothing to let go')
T.check(api.registerShapes('inf', { g = { shapes = { { '/a.dae', math.huge } } } }) == false
  and api.registerShapes('inf', { g = { shapes = { { '/a.dae', 1 } }, maxM = math.huge } }) == false, 'finite sizes only')

T.done('test_api_shapes')
