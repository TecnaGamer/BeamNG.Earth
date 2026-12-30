-- luajit mod/tests/test_winterlook.lua  (winter's snow on the ground, winterlook.lua): the snow layer wears the stock
-- snow textures while the server has winter on and its own look again after, sized in samples of the block's
-- square; the grass thins by the snow's depth; nothing is loaded or changed while winter is off.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')

local seasonlook = require('beamngEarth/seasonlook')
seasonlook.setSnow(nil)
T.check(package.loaded['beamngEarth/winterlook'] == nil, 'winter off: winterlook is never loaded')

local W = require('beamngEarth/winterlook')
local terrain = require('beamngEarth/terrain')
local gc = require('beamngEarth/groundcover')

-- pure parts
T.check(W.grassFactor(nil) == 1 and W.grassFactor({ mode = 'real' }) == 1, 'no cover: all the grass')
T.check(W.grassFactor({ cover = 4, depth = 1 }) == W.GRASS[1] and W.GRASS[1] < 1, 'a dusting thins it')
T.check(W.grassFactor({ cover = 8, depth = 5 }) < W.grassFactor({ cover = 7, depth = 2 }), 'deeper: less')
local look = W.snowLook(function() return true end)
T.check(look and look.baseColorDetailTex:find('t_snow_b', 1, true) ~= nil, 'the stock snow grain')
T.check(look.normalDetailTexSize == 4 and look.normalMacroTexSize == 32 and 128 % 32 == 0, 'repeats divide the block step')
T.check(W.snowLook(function(p) return not p:find('macro', 1, true) end) == nil, 'a texture missing: no look')

-- the snow layer's material, with its level look (sand)
local m = S.newObject('TerrainMaterial')
m:registerObject(W.MATERIAL)
m:setField('baseColorDetailTex', 0, '/assets/materials/terrain/sand/t_sand/t_sand_b.png')
m:setField('normalDetailTexSize', 0, '4')
terrain.square = 2      -- (the light 2 m ground: 4 m is 2 samples)
local rebuilt = 0
gc.rebuild = function() rebuilt = rebuilt + 1 end
terrain.setWetReady(nil, true)     -- (the server's word on the snow look's packs, below)
seasonlook.setSnow({ mode = 'heavy', cover = 8, depth = 4 })
T.check(m.fields.baseColorDetailTex:find('t_snow_b', 1, true) ~= nil, 'winter on: the snow layer wears snow')
T.check(m.fields.normalDetailTexSize == '2' and m.fields.normalMacroTexSize == '16', 'sizes in samples of the square')
T.check(gc.snow == W.GRASS[4], 'the grass under heavy snow')
seasonlook.setSnow({ mode = 'light', cover = 7, depth = 2 })
T.check(gc.snow == W.GRASS[2], 'a live change: the grass follows')
seasonlook.setSnow(nil)
T.check(m.fields.baseColorDetailTex == '/assets/materials/terrain/sand/t_sand/t_sand_b.png'
  and m.fields.normalDetailTexSize == '4', 'winter gone: its own look back')
T.check(gc.snow == 1, 'and all the grass')
-- a snowy place, then one with no snow ('real' at cover 0): the snow layer's own look and all the grass again
seasonlook.setSnow({ mode = 'real', cover = 8, depth = 4 })
T.check(m.fields.baseColorDetailTex:find('t_snow_b', 1, true) ~= nil and W.looked, 'a snowy place: snow')
seasonlook.setSnow({ mode = 'real', cover = 0, depth = 0 })
T.check(m.fields.baseColorDetailTex == '/assets/materials/terrain/sand/t_sand/t_sand_b.png'
  and m.fields.normalDetailTexSize == '4' and not W.looked, 'a place with no snow: its own look back')
T.check(gc.snow == 1 and W.state and W.state.cover == 0, 'all the grass; the state kept')
T.check(not W.snowy({ mode = 'real' }) and not W.snowy(nil) and W.snowy({ cover = 1 }), 'snowy: cover over 0')
seasonlook.setSnow({ mode = 'heavy', cover = 8, depth = 4 })
seasonlook.restore()
T.check(m.fields.normalDetailTexSize == '4' and gc.snow == 1 and not W.looked, 'the level ended: restored')

-- the look needs the server's word that its packed copies are verified on disk (terrain.setWetReady: hello.snowPacks,
-- wet_packs.snow): the game packs a missing one itself, on its main thread (8.5 to 12.5 s for the four, 2026-12)
local SNOW = { mode = 'real', cover = 8, depth = 4 }
local function snowOn() return m.fields.baseColorDetailTex:find('t_snow_b', 1, true) ~= nil end
local asked, clock, realTime = 0, 0, os.time
FS.fileExists = function() asked = asked + 1; return true end
os.time = function() return realTime() + clock end
local function swap() terrain.applyWet({ W.MATERIAL }) end    -- (what every block swap and import does before it binds)
local WET = { ['2048'] = 'all' }
for _, no in ipairs({ { WET, false }, { WET }, {}, { { ['2048'] = {} }, 1 } }) do    -- (not ready; the word missing: an older server)
  terrain.setWetReady(no[1], no[2])
  seasonlook.setSnow(SNOW)
  T.check(not snowOn() and not W.looked, 'no word: the ground keeps its own look')
  T.check(gc.snow == W.GRASS[4], 'the grass thins all the same')
  clock = clock + 100000
  swap()
  T.check(not snowOn(), 'however long it takes')
end
T.check(asked == 0, 'no file is looked for meanwhile')
terrain.setWetReady(WET, true)
T.check(not snowOn(), 'the word: not before a swap')
swap()
T.check(snowOn() and W.looked, 'the next swap wears snow')
asked = 0
swap()
seasonlook.setSnow({ mode = 'real', cover = 7, depth = 4 })
T.check(asked == 0 and snowOn(), 'and stays, nothing asked again')
-- the packs are gone (the game's folder cleared: another hello): its own look until they are back
terrain.setWetReady(WET, false)
swap()
T.check(not snowOn() and not W.looked and m.fields.normalDetailTexSize == '4', 'the word taken back: its own look')
terrain.setWetReady(WET, true)
swap()
T.check(snowOn(), 'and snow again')
-- a place without snow, then one with: at once, the word is there
seasonlook.setSnow({ mode = 'real', cover = 0 })
T.check(not snowOn() and terrain.beforeBind == nil, 'no snow: its own look, nothing asked at a swap')
seasonlook.setSnow(SNOW)
T.check(snowOn(), 'packs there: at once')
-- the level ended, or winter went off, while it waited
for _, stop in ipairs({ seasonlook.restore, function() seasonlook.setSnow(nil) end }) do
  terrain.setWetReady(WET, false)
  seasonlook.setSnow(SNOW)
  stop()
  terrain.setWetReady(WET, true)
  swap()
  T.check(not snowOn() and terrain.beforeBind == nil, 'nothing waits any more')
end
os.time = realTime

T.done('test_winterlook')
