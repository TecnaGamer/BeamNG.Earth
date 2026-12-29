-- luajit mod/tests/test_terrain_lod.lua
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local far = require('beamngEarth/farfield')
local settings = require('beamngEarth/settings')
local terrain = require('beamngEarth/terrain')

local cam = { x = 0, y = 0, z = 100, fx = 0, fy = -1, fz = 0, fovDeg = 60 }
local gov = { clock = function() return 0 end }
function gov:try(kind)
  if kind ~= 'cdae' then return true end
  self.left = self.left - 1
  return self.left >= 0
end
function gov:charge() end
function gov:chargeMotion() end
local function frame(n)
  gov.left = n
  far.update(gov, 1 / 60, cam)
end
local function tile(l, i, j)
  local key = l .. '_' .. i .. '_' .. j
  local w = 256 * 2 ^ l
  far.onTile({ key = key, level = l, anchorId = 1, shape = '/temp/' .. key .. '.cdae', pos = { i*w, j*w, 100 } })
  return key
end
local function swap(id, add, remove)
  far.onSwap({ id = id, anchorId = 1, add = add, remove = remove or {} })
end

-- The south edge is at -384 m, halfway across the parent. Two of its four children will be hidden.
far.setNearVisual('detail')
far.switchAnchor(1, false, { cx = 0, cy = 128 })
local parent = tile(0, 0, -2)
swap(1, { parent })
frame(1)
frame(0)
local p = S.objects[far._tile(parent).id]
T.check(not p.hidden, 'coarse ground visible across the block edge')

-- A queue of less important tiles in front of the camera. The covered children would sort behind them.
local other = {}
for i = -6, -12, -1 do other[#other + 1] = tile(-1, 0, i) end
local kids = { tile(-1, 0, -4), tile(-1, 1, -4), tile(-1, 0, -3), tile(-1, 1, -3) }
swap(2, kids, { parent })
local scans = far._pickBuilds()
local revealed
for i = 1, 12 do
  frame(1)
  if p.hidden then revealed = i; break end
  T.check(not far._tile(kids[1]), 'no early reveal')
end
print('split visible on frame ' .. tostring(revealed))
T.check(revealed == 5, 'four imports and one reveal, with no unrelated imports in between')
T.check(far._pickBuilds() - scans <= 5, 'at most one ranked scan per frame')
T.check(not S.objects[far._tile(kids[1]).id].hidden and S.objects[far._tile(kids[3]).id].hidden,
  'only the uncovered children draw')
T.check(far.counters().imports == 6, 'same one-import budget including the reveal frame')

local rim
beamngEarth_core = { setRimSkirt = function(on) rim = on end }
local saved = { version = 5, quality = 'high', rimSkirt = false }
jsonReadFile = function() return saved end
jsonWriteFile = function(_, data) saved = data; return true end
T.check(settings.load().rimSkirt == false, 'the rim is opt-in: no quality level turns it on')
settings.set('rimSkirt', true)
T.check(rim == true and settings.get('quality') == 'high', 'the player turns it on beside the quality level')
settings.setQuality('medium')
local child = S.objects[far._tile(kids[1]).id]
local waiting = S.objects[far._pending(other[1]).id]
T.check(rim == true and not terrain.castShadows, 'Medium keeps the lighter block, and the rim as chosen')
T.check(child.fields.castShadows == '0' and waiting.fields.castShadows == '0', 'shown and pending tiles follow Medium')
frame(1)
T.check(S.objects[far._pending(other[2]).id].fields.castShadows == '0', 'new tiles inherit Medium')
tile(0, 0, -2)
frame(1)
T.check(far._pending(parent).id == p.id and p.fields.castShadows == '0', 'revived spare follows Medium')
settings.setQuality('high')
T.check(terrain.castShadows and child.fields.castShadows == '1' and p.fields.castShadows == '1',
  'High restores shadows on both surfaces')
settings.set('rimSkirt', false)
T.check(rim == false and settings.get('quality') == 'high', 'player can turn the rim off independently')
T.check(settings.load().rimSkirt == false, 'the choice survives a reload')
T.done('test_terrain_lod')
