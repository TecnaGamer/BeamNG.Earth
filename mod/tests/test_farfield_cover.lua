-- luajit mod/tests/test_farfield_cover.lua  (tq387 S13: DESIGN-COVER v2 slices 1 and 3, DESIGN-SLICE13.md)
-- Old tiles (a previous anchor's) and stand-ins leave only when what replaces them is drawn: the early-retire cover sums
-- count only exact footprints (slice 1); an add the server counts shown that the mod never had holds the old tiles
-- under its box (`owed`, slice 3). Every test asserts, in every frame from the fault on, that ground is drawn at its
-- points (an object, not hidden, whose box holds the point).
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local farfield = require('beamngEarth/farfield')
farfield.SPARE_MAX = 0
local geodesy = require('beamngEarth/geodesy')
local geotile = require('beamngEarth/geotile')
local lattice = require('beamngEarth/lattice')
local crossover = require('beamngEarth/crossover')

local BLK = { cx = 100000, cy = 0 } -- the terrain block far away: terrain mode covers none of these tiles

local hold = false -- true: the governor refuses every import (the tiles received stay unloaded)
local gov = { clock = function() return 0 end }
function gov:try(kind) return not hold or kind == 'reveal' or kind == 'retex' end
function gov:charge() end
function gov:chargeMotion() end

local bad = {} -- shape paths whose file is missing (spawn fails)
FS.fileExists = function(_, p) return not bad[p] end

-- A far_tile of global key m<z>_<x>_<y> under anchor id aid (placed in anchor object a).
local function gmsg(a, aid, z, x, y, opts)
  opts = opts or {}
  local cl, cn = geotile.centre(z, x, y)
  local q = geotile.quad(a, z, x, y)
  local k = 'm' .. z .. '_' .. x .. '_' .. y
  return { type = 'far_tile', anchorId = aid, key = k, level = 7, pos = { 0, 0, opts.z or 640 }, err = 4,
    frame = { cl, cn }, shape = opts.shape or ('/temp/beamngEarth/t/cv_' .. aid .. '_' .. k .. '.cdae'),
    state = opts.state or 'group',
    poly = { q[1][1], q[1][2], q[2][1], q[2][2], q[3][1], q[3][2], q[4][1], q[4][2] } }
end
-- A far_tile of local key l_i_j under anchor id aid.
local function lmsg(aid, l, i, j, opts)
  opts = opts or {}
  local s = lattice.L0 * 2 ^ l
  local k = l .. '_' .. i .. '_' .. j
  return { type = 'far_tile', anchorId = aid, key = k, level = l, pos = { i * s, j * s, opts.z or 100 }, err = 1,
    shape = opts.shape or ('/temp/beamngEarth/t/cv_' .. aid .. '_' .. k .. '.cdae'), state = opts.state or 'group' }
end
-- A local tile of level l holding the point (x, y), under anchor id aid.
local function lmsgAt(aid, l, x, y, opts)
  local s = lattice.L0 * 2 ^ l
  return lmsg(aid, l, math.floor(x / s), math.floor(y / s), opts)
end

local known = {} -- every key a test sent (drawnAt looks them up)
local function tile(m) known[m.key] = true; farfield.onTile(m); return m end
local function swap(aid, id, add, remove)
  farfield.onSwap({ type = 'far_swap', anchorId = aid, id = id, add = add, remove = remove or {} })
end
local function reset(mode)
  farfield.clear()
  bad, known, hold, crossover.CROSS = {}, {}, false, 0
  farfield.setNearVisual(mode or 'terrain')
end
-- The instance's box holds (x, y) and its object is drawn (not deleted, not hidden).
local function drawnBy(inst, x, y)
  local o = inst and inst.id and S.objects[inst.id]
  return o ~= nil and not o.hidden and inst.x0 <= x and x <= inst.x1 and inst.y0 <= y and y <= inst.y1
end
-- Ground drawn at (x, y): a shown, pending or previous-anchor tile's object, not hidden, whose box holds the point.
local function drawnAt(x, y)
  for k in pairs(known) do
    if drawnBy(farfield._tile(k), x, y) or drawnBy(farfield._pending(k), x, y) then return true end
    for a = 1, 12 do
      if drawnBy(farfield._old(a, k), x, y) then return true end
    end
  end
  return false
end
local function allDrawn(pts)
  for _, p in ipairs(pts) do if not drawnAt(p[1], p[2]) then return false end end
  return true
end
-- n frames; counts the frames (and the state before them, frame 0) where a point has no ground; each(f) after a frame.
local function run(n, pts, cam, each)
  local holes = allDrawn(pts) and 0 or 1
  for f = 1, n do
    farfield.update(gov, 1 / 60, cam)
    if not allDrawn(pts) then holes = holes + 1 end
    if each and each(f) then break end
  end
  return holes
end
local function shownTile(k) local t = farfield._tile(k); return t ~= nil and t.shown and drawnBy(t, t.x0, t.y0) end
local function oldKept(a, k) local o = farfield._old(a, k); return o ~= nil and not o.doomed end

------------------------------------------------------------------------------------------
-- P1-1 (Codex design review of DESIGN-COVER v2, P1-1): two adjacent global tiles' AABBs overlap, so their sum passes
-- 100% of an old local tile whose northern strip neither of them covers; that strip had no ground. Codex's route shows
-- thrown adds at a switch (slice 6); the same sum is reached here by the current anchor's own swap after a rebase.
-- Anchor (70.0079, 0), mesh mode, O = 2_39_1, globals m10_514_229 + m10_515_229 (sum 107.365% of O), an anchor-2
-- local replacement over the strip received and not swapped in yet, far_done withheld.
do
  reset('mesh')
  local a = geodesy.newAnchor(70.0079, 0)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local O = tile(lmsg(1, 2, 39, 1)).key
  swap(1, 1, { O })
  run(3, {})
  T.check(shownTile(O), 'p1-1: O shown')
  farfield.switchAnchor(2, true, BLK, 'sA', a)
  local K = tile(gmsg(a, 2, 10, 514, 229)).key
  local J = tile(gmsg(a, 2, 10, 515, 229)).key
  local P = { 40448, 2043 } -- in O's northern strip, outside both AABBs
  tile(lmsgAt(2, 0, P[1], P[2]))
  run(3, { P })
  local covered = farfield.counters().oldCovered
  swap(2, 2, { K, J })
  local holes = run(10, { P })
  T.check(shownTile(K) and shownTile(J), 'p1-1: K and J shown')
  T.check(holes == 0, 'p1-1: ground in O\'s northern strip in every frame (' .. holes .. ' of 10 frames without)')
  T.check(oldKept(1, O) and farfield.counters().oldCovered == covered, 'p1-1: O not dropped as covered')
end

T.done('test_farfield_cover')
