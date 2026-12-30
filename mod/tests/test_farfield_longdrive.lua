-- luajit mod/tests/test_farfield_longdrive.lua
-- A long drive with many moves of the world origin: what the far field keeps must not grow with the distance driven.
-- The server runs a swap when it sends it and keeps global tiles across anchors, so the global half of a swap the mod
-- had not run yet at the switch (or that crossed the commit) is never sent again: dropped, its adds stayed in `pending`
-- for good, and their fence held back every later sweep and far_remove (the previous anchors' tiles added up at each
-- rebase); its removes stayed drawn for good. Ground is asserted drawn at the tested points in every frame.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local farfield = require('beamngEarth/farfield')
farfield.SPARE_MAX = 0
local geodesy = require('beamngEarth/geodesy')
local geotile = require('beamngEarth/geotile')
local lattice = require('beamngEarth/lattice')

local BLK = { cx = 1e7, cy = 0 } -- the terrain block far away: it covers none of these tiles
local hold = false               -- true: no import (the tiles received stay unloaded)
local gov = { clock = function() return 0 end }
function gov:try(kind) return not hold or kind == 'reveal' or kind == 'delete' end
function gov:charge() end
function gov:chargeMotion() end

local function gkey(z, x, y) return 'm' .. z .. '_' .. x .. '_' .. y end
local function gtile(a, aid, z, x, y, state)
  local cl, cn = geotile.centre(z, x, y)
  local q = geotile.quad(a, z, x, y)
  farfield.onTile({ type = 'far_tile', anchorId = aid, key = gkey(z, x, y), level = 7, pos = { 0, 0, 100 }, err = 4,
    frame = { cl, cn }, shape = '/temp/beamngEarth/t/0_' .. gkey(z, x, y) .. '.cdae', state = state or 'group',
    poly = { q[1][1], q[1][2], q[2][1], q[2][2], q[3][1], q[3][2], q[4][1], q[4][2] } })
  return gkey(z, x, y)
end
local function ltile(aid, l, i, j)
  local s = lattice.L0 * 2 ^ l
  local k = l .. '_' .. i .. '_' .. j
  farfield.onTile({ type = 'far_tile', anchorId = aid, key = k, level = l, pos = { i * s, j * s, 100 }, err = 1,
    shape = '/temp/beamngEarth/t/' .. aid .. '_' .. k .. '.cdae', state = 'group' })
  return k
end
local gid = 0
local function swap(aid, add, remove)
  gid = gid + 1
  farfield.onSwap({ type = 'far_swap', anchorId = aid, id = gid, add = add, remove = remove or {} })
end
local function done(aid) farfield.onDone({ type = 'far_done', anchorId = aid }) end
local function far_remove(aid, k) farfield.onRemove({ type = 'far_remove', anchorId = aid, key = k }) end
local function drawnAt(x, y)
  local hit = false
  farfield.eachTile(function(i)
    local o = S.objects[i.id]
    if o and not o.hidden and i.x0 <= x and x <= i.x1 and i.y0 <= y and y <= i.y1 then hit = true end
  end)
  return hit
end
local holes = 0
local function run(n, pts)
  for _ = 1, n do
    farfield.update(gov, 1 / 60, nil)
    for _, p in ipairs(pts or {}) do if not drawnAt(p[1], p[2]) then holes = holes + 1 end end
  end
end
local function objects() return #S.liveOf('TSStatic') end
local function shown(k) local t = farfield._tile(k); return t ~= nil and t.shown and not t.hidden end

-- a global tile and its four children near the place
local LAT, LON = 40.0, -75.0
local A = geodesy.newAnchor(LAT, LON)
local Z = 10
local PX, PY = geotile.tileOf(LAT + 0.5, LON + 0.5, Z)
local R = gkey(Z, PX, PY)
local KIDS = { { 2 * PX, 2 * PY }, { 2 * PX + 1, 2 * PY }, { 2 * PX, 2 * PY + 1 }, { 2 * PX + 1, 2 * PY + 1 } }
local PTS = {}
for _, c in ipairs(KIDS) do
  local la, lo = geotile.centre(Z + 1, c[1], c[2])
  local x, y = A:geodeticToEnu(la, lo, 0)
  PTS[#PTS + 1] = { x, y }
end
local function kids(aid)
  local ks = {}
  for i, c in ipairs(KIDS) do ks[i] = gtile(A, aid, Z + 1, c[1], c[2]) end
  return ks
end
local function start()
  farfield.clear()
  hold, holes = false, 0
  farfield.setNearVisual('detail')
  farfield.switchAnchor(1, false, BLK, 'sA', A)
  gtile(A, 1, Z, PX, PY)
  swap(1, { R })
  done(1)
  run(3)
  T.check(shown(R), 'setup: the parent is shown')
end
-- Everything settled: the children drawn, nothing pending, nothing kept of the anchor before.
local function settled(name, ks)
  for _, k in ipairs(ks) do T.check(shown(k), name .. ': ' .. k .. ' shown') end
  T.check(farfield._tile(R) == nil, name .. ': the replaced parent is gone')
  T.check(select(2, farfield._pendingMain()) == 0, name .. ': no tile left pending')
  T.check(farfield.stats().old == 0, name .. ': no tile of the anchor before (' .. farfield.stats().old .. ')')
  T.check(objects() == #ks, name .. ': ' .. #ks .. ' objects (' .. objects() .. ')')
  T.check(holes == 0, name .. ': ground in every frame (' .. holes .. ' without)')
end

-- 1. an all-global swap still loading at the rebase runs under the new anchor
do
  start()
  hold = true
  local ks = kids(1)
  swap(1, ks, { R })
  run(3, PTS)
  farfield.switchAnchor(2, true, BLK, 'sA', A)
  run(3, PTS)
  T.check(shown(R), 'waiting: the parent stays until its children are loaded')
  hold = false
  done(2)
  run(10, PTS)
  settled('waiting', ks)
end

-- 2. the same swap sent just before the commit reached the server: it comes after the switch, under the old anchor
do
  start()
  hold = true
  local ks = kids(1)
  farfield.switchAnchor(2, true, BLK, 'sA', A)
  swap(1, ks, { R })
  hold = false
  done(2)
  run(10, PTS)
  settled('crossed', ks)
end

-- 3. a mixed swap (the parent split into global tiles and tiles of the anchor left): the local half is lost, so the
--    parent stays drawn until the new anchor's tiles are there, then goes with the sweep
do
  start()
  hold = true
  local ks = { gtile(A, 1, Z + 1, KIDS[1][1], KIDS[1][2]) }
  swap(1, { ks[1], ltile(1, 2, 40, 50) }, { R })
  farfield.switchAnchor(2, true, BLK, 'sA', A)
  hold = false
  run(10, PTS)
  T.check(farfield._tile(R) == nil and drawnAt(PTS[4][1], PTS[4][2]), 'mixed: the parent kept as an old tile')
  hold = true
  for i = 2, 4 do ks[i] = gtile(A, 2, Z + 1, KIDS[i][1], KIDS[i][2]) end
  swap(2, { ks[2], ks[3], ks[4] })
  done(2)
  run(5, PTS)
  hold = false
  run(10, PTS)
  settled('mixed', ks)
end

-- 4. a global tile withdrawn by a far_remove that crossed the commit does not stay pending
do
  start()
  hold = true
  local k = gtile(A, 1, Z + 1, KIDS[1][1], KIDS[1][2])
  farfield.switchAnchor(2, true, BLK, 'sA', A)
  far_remove(1, k)
  hold = false
  done(2)
  run(10, PTS)
  T.check(farfield._pending(k) == nil and select(2, farfield._pendingMain()) == 0, 'withdrawn: not left pending')
  T.check(shown(R) and objects() == 1 and holes == 0, 'withdrawn: only the parent is left, drawn')
end

-- 5. a teleport: the global half runs, and nothing waits for a sweep that a teleport does not make
do
  start()
  hold = true
  local ks = { gtile(A, 1, Z + 1, KIDS[1][1], KIDS[1][2]) }
  swap(1, { ks[1], ltile(1, 2, 40, 50) }, { R })
  farfield.switchAnchor(2, false, BLK, 'sA', A)
  hold = false
  run(10)
  settled('teleport', ks)
end

-- 6. two of an anchor's swaps in a row, the second taking away what the first adds
do
  start()
  hold = true
  local ks = kids(1)
  swap(1, ks, { R })
  gtile(A, 1, Z, PX, PY)
  swap(1, { R }, ks)
  farfield.switchAnchor(2, true, BLK, 'sA', A)
  hold = false
  done(2)
  run(10, PTS)
  T.check(shown(R) and objects() == 1 and select(2, farfield._pendingMain()) == 0 and holes == 0,
    'in a row: the parent alone, as the server has it (' .. objects() .. ' objects)')
end

-- 6b. a mixed swap that comes after the switch: its global add is shown, the parent stays as an old tile until the sweep
do
  start()
  hold = true
  local ks = { gtile(A, 1, Z + 1, KIDS[1][1], KIDS[1][2]) }
  farfield.switchAnchor(2, true, BLK, 'sA', A)
  swap(1, { ks[1], ltile(1, 2, 40, 50) }, { R })
  hold = false
  run(10, PTS)
  T.check(shown(ks[1]), 'late mixed: the global add is shown')
  T.check(farfield._tile(R) == nil and drawnAt(PTS[4][1], PTS[4][2]), 'late mixed: the parent kept as an old tile')
  for i = 2, 4 do ks[i] = gtile(A, 2, Z + 1, KIDS[i][1], KIDS[i][2]) end
  swap(2, { ks[2], ks[3], ks[4] })
  done(2)
  run(10, PTS)
  settled('late mixed', ks)
end

-- 6c. ... and still waiting at the next switch: the parent stays drawn there too
do
  start()
  hold = true
  local ks = { gtile(A, 1, Z + 1, KIDS[1][1], KIDS[1][2]) }
  farfield.switchAnchor(2, true, BLK, 'sA', A)
  swap(1, { ks[1], ltile(1, 2, 40, 50) }, { R })
  run(2, PTS)
  farfield.switchAnchor(3, true, BLK, 'sA', A)
  hold = false
  run(10, PTS)
  T.check(shown(ks[1]) and drawnAt(PTS[4][1], PTS[4][2]), 'late mixed, two switches: add shown, parent still drawn')
  for i = 2, 4 do ks[i] = gtile(A, 3, Z + 1, KIDS[i][1], KIDS[i][2]) end
  swap(3, { ks[2], ks[3], ks[4] })
  done(3)
  run(10, PTS)
  settled('late mixed, two switches', ks)
end

-- 6d. a far_remove that comes late takes back an add of a swap still waiting: the swap does not owe (ask for) it
do
  start()
  hold = true
  local ks = kids(1)
  swap(1, ks)
  farfield.switchAnchor(2, true, BLK, 'sA', A)
  far_remove(1, ks[1])
  hold = false
  done(2)
  run(math.ceil(farfield.MISSING_WAIT_S * 60) + 60, PTS)
  T.check(shown(ks[2]) and shown(ks[3]) and shown(ks[4]), 'taken back late: the other adds are shown')
  T.check(farfield._owed(ks[1]) == nil, 'taken back late: the withdrawn add is not owed')
  T.check(farfield.stats().old == 0 and select(2, farfield._pendingMain()) == 0, 'taken back late: nothing kept or pending')
end

-- 6e. a prefetched global tile that a late swap adds is imported with the swap's tiles, not after everything else
do
  start()
  hold = true
  local k = gtile(A, 1, Z + 1, KIDS[1][1], KIDS[1][2], 'prefetch')
  farfield.switchAnchor(2, true, BLK, 'sA', A)
  T.check(select(2, farfield._pendingMain()) == 0, 'late prefetch: only prefetched before the swap')
  swap(1, { k })
  T.check(select(2, farfield._pendingMain()) == 1, 'late prefetch: one of the needed tiles after it')
  hold = false
  done(2)
  run(5, PTS)
  T.check(shown(k), 'late prefetch: shown')
end

-- 7. the drive: 60 rebases, each with a global LOD change still loading and the anchor's own tiles replaced
do
  start()
  local coarse, most = true, 0
  for n = 1, 60 do
    hold = true
    if coarse then swap(n, kids(n), { R }) else
      gtile(A, n, Z, PX, PY)
      local ks = {}
      for i, c in ipairs(KIDS) do ks[i] = gkey(Z + 1, c[1], c[2]) end
      swap(n, { R }, ks)
    end
    coarse = not coarse
    farfield.switchAnchor(n + 1, true, BLK, 'sA', A)
    hold = false
    local ls = {}
    for i = 0, 9 do ls[#ls + 1] = ltile(n + 1, 0, i, n % 2) end
    swap(n + 1, ls)
    done(n + 1)
    run(8, PTS)
    most = math.max(most, objects())
  end
  T.check(most <= 14, 'drive: at most 14 objects after each rebase settled (' .. most .. ')')
  T.check(farfield.stats().old == 0, 'drive: no old tiles (' .. farfield.stats().old .. ')')
  T.check(select(2, farfield._pendingMain()) == 0, 'drive: nothing pending')
  T.check(holes == 0, 'drive: ground in every frame (' .. holes .. ' without)')
end

-- 8. imports that never keep up (no far_done, so no sweep): old tiles go once out of the view distance, no nearer one
do
  farfield.clear()
  hold = false
  farfield.setNearVisual('detail')
  local STEP = 15000 / (111320 * math.cos(math.rad(LAT)))
  local a = geodesy.newAnchor(LAT, LON)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local most, near = 0, math.huge
  for n = 1, 40 do
    local ls = {}
    for i = 0, 9 do ls[#ls + 1] = ltile(n, 0, i, 0) end
    swap(n, ls)
    run(3)
    local b = geodesy.newAnchor(LAT, LON - n * STEP)
    farfield.transform(a:transformTo(b), b)
    farfield.switchAnchor(n + 1, true, BLK, 'sA', b)
    a = b
    local far = 0
    farfield.eachTile(function(i) far = math.max(far, i.x0) end)
    if n > 12 then near = math.min(near, far) end
    run(12)
    most = math.max(most, objects())
  end
  -- (100 km + 20 km over 15 km a move: 8 anchors' tiles, and the one that is just leaving, still in the delete queue)
  T.check(most <= 100, 'behind: at most 100 objects over 40 anchors (' .. most .. ')')
  T.check(near > 100000, string.format('behind: every tile within the view distance kept (the farthest at %.0f m)', near))
  farfield.clear()
  T.check(objects() == 0, 'behind: nothing left after clear')
end

T.done('test_farfield_longdrive')
