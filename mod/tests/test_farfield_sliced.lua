-- luajit mod/tests/test_farfield_sliced.lua  (tq387 C9, DESIGN-COVER v3.1 section 5, commit 6c: the sliced sweep pass)
-- The owed-only sweep pass is bounded per frame (farfield.SWEEP_TESTS_FRAME box tests + visits) and resumes from a
-- cursor; each old tile keeps the entry holding it and the owe-list index tested so far, so each (old tile, entry) pair
-- is tested at most once per anchor epoch; the owe list is append only (a dead entry is never revived); a switch
-- restarts the pass. Harness: test_farfield_cover.lua's (copied below).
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
local noReveal = false -- true: the governor refuses every reveal (swap starts, removals)
local gov = { clock = function() return 0 end }
function gov:try(kind)
  if noReveal and kind == 'reveal' then return false end
  return not hold or kind == 'reveal' or kind == 'retex'
end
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
  bad, known, hold, noReveal, crossover.CROSS = {}, {}, false, false, 0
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
-- Slice 3 accessors; on a tree without them: nil (the test fails, not errors).
local function owed(k) return farfield._owed and farfield._owed(k) or nil end
local function ctr(name) return farfield.counters()[name] or 0 end
local function far_done(aid) farfield.onDone({ type = 'far_done', anchorId = aid }) end
local function far_remove(aid, k) farfield.onRemove({ type = 'far_remove', anchorId = aid, key = k }) end
-- Anchor 1: local tiles shown (their keys); then a rebase to anchor id 2 (the same anchor object: no motion).
local function rebased(keys, a)
  reset('mesh')
  a = a or geodesy.newAnchor(45, 10)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local ks = {}
  for _, k in ipairs(keys) do
    ks[#ks + 1] = tile(lmsg(1, k[1], k[2], k[3])).key
  end
  swap(1, 1, ks)
  run(3, {})
  for _, k in ipairs(ks) do T.check(shownTile(k), 'setup: ' .. k .. ' shown') end
  farfield.switchAnchor(2, true, BLK, 'sA', a)
  return a, ks
end
-- A swap of anchor 2 naming adds never sent, then far_done(2): the group runs late (MISSING_WAIT_S = 0.5 here).
local function lateGroup(id, add, remove, pts)
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.5
  swap(2, id, add, remove)
  far_done(2)
  local holes = run(60, pts or {})
  farfield.MISSING_WAIT_S = wait
  return holes
end
local function boxIn(a, z, x, y)
  local q = geotile.quad(a, z, x, y)
  return math.min(q[1][1], q[2][1], q[3][1], q[4][1]), math.min(q[1][2], q[2][2], q[3][2], q[4][2]),
    math.max(q[1][1], q[2][1], q[3][1], q[4][1]), math.max(q[1][2], q[2][2], q[3][2], q[4][2])
end
-- A far_tile of a local tile's message with its box at (x, y) (not on its key's grid: a box straddling another's edge).
local function lmsgPos(aid, key, l, x, y)
  return { type = 'far_tile', anchorId = aid, key = key, level = l, pos = { x, y, 60 }, err = 1,
    shape = '/temp/beamngEarth/t/cv_' .. aid .. '_' .. key .. '_p.cdae', state = 'group' }
end

------------------------------------------------------------------------------------------
-- 6c helpers. On a tree without 6c the accessors are missing: the checks fail, they do not error.
T.check(farfield.SWEEP_TESTS_FRAME ~= nil, 'farfield.SWEEP_TESTS_FRAME exists')
T.check(farfield._passState ~= nil and farfield._pairTests ~= nil and farfield._owedIndex ~= nil
  and farfield._trackPairs ~= nil, 'farfield._passState, _pairTests, _owedIndex, _trackPairs exist')
local CAP0 = farfield.SWEEP_TESTS_FRAME or 2000
if farfield._trackPairs then farfield._trackPairs(true) end
local function passState() -- active, cursor (the next undecided entry of the epoch's old list); nil without 6c
  if not farfield._passState then return nil, nil end
  return farfield._passState()
end
local function pairTests() return farfield._pairTests and farfield._pairTests() or -1 end
local function owedIndex(k) return farfield._owedIndex and farfield._owedIndex(k) or nil end
-- An old tile of anchor 1 kept and drawn (at a point inside its box).
local function oldDrawn(k)
  local o = farfield._old(1, k)
  return o ~= nil and not o.doomed and drawnBy(o, (o.x0 + o.x1) / 2, (o.y0 + o.y1) / 2)
end
-- One frame; the sweepBoxTests it added.
local function step()
  local b = ctr('sweepBoxTests')
  farfield.update(gov, 1 / 60)
  return ctr('sweepBoxTests') - b
end
-- Frames until a pass ends (sweepPartial grows) or `limit`; each(f, delta) after each frame. The frame count, nil if none.
local function passFrames(limit, each)
  local p0 = ctr('sweepPartial')
  for f = 1, limit do
    local d = step()
    if each then each(f, d) end
    if ctr('sweepPartial') > p0 then return f end
  end
  return nil
end
-- Anchor 1's old tiles: 64 m local tiles (level -2) sent in the order of `ij` (their seq order), shown, then a rebase
-- to anchor 2 with the same anchor object. Returns the keys in seq order.
local function oldGrid(ij, a)
  reset('mesh')
  a = a or geodesy.newAnchor(45, 10)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local ks = {}
  for _, p in ipairs(ij) do ks[#ks + 1] = tile(lmsg(1, -2, p[1], p[2])).key end
  swap(1, 1, ks)
  run(5, {})
  T.check(farfield.stats().live == #ks, 'setup: ' .. #ks .. ' shown (' .. farfield.stats().live .. ')')
  farfield.switchAnchor(2, true, BLK, 'sA', a)
  T.check(farfield.stats().old == #ks, 'setup: ' .. #ks .. ' old (' .. farfield.stats().old .. ')')
  return ks, a
end
local function grid(nI, nJ, i0)
  local ij = {}
  for i = i0 or 0, (i0 or 0) + nI - 1 do for j = 0, nJ - 1 do ij[#ij + 1] = { i, j } end end
  return ij
end
-- The box of a local key l_i_j, and of old tile (i, j) at level -2 (64 m).
local function keyBox(k)
  local l, i, j = k:match('^(%-?%d+)_(%-?%d+)_(%-?%d+)$')
  local s = lattice.L0 * 2 ^ tonumber(l)
  return { tonumber(i) * s, tonumber(j) * s, (tonumber(i) + 1) * s, (tonumber(j) + 1) * s }
end
local function meets(t, b) return t[1] < b[3] and b[1] < t[3] and t[2] < b[4] and b[2] < t[4] end
local function far(i) return '0_' .. (1000 + i) .. '_1000' end -- a key far from every old tile
-- The model of the memo: entries (boxes in owe order, dead flags); per tile the holder index (nil: none) and `hi`.
-- scan(t): tests from hi + 1 over alive entries until a hit; returns the tests made.
local function model(tiles, boxes)
  local m = { tiles = tiles, boxes = boxes, dead = {}, hk = {}, hi = {}, gone = {} }
  function m.scan(t)
    local n = 0
    for i = m.hi[t] + 1, #m.boxes do
      m.hi[t] = i
      if not m.dead[i] then
        n = n + 1
        if meets(m.tiles[t], m.boxes[i]) then m.hk[t] = i; return n end
      end
    end
    m.gone[t] = true
    return n
  end
  for t = 1, #tiles do m.hi[t] = 0 end
  return m
end
local function modelPass(m) -- one pass: tiles whose holder is dead (or none yet) scan; the unheld go
  local n = 0
  for t = 1, #m.tiles do
    if not m.gone[t] and (m.hk[t] == nil or m.dead[m.hk[t]]) then m.hk[t] = nil; n = n + m.scan(t) end
  end
  return n
end
local function modelKept(m) local n = 0; for t = 1, #m.tiles do if not m.gone[t] then n = n + 1 end end; return n end
local function tileBoxes(ij)
  local tb = {}
  for t, p in ipairs(ij) do tb[t] = { p[1] * 64, p[2] * 64, p[1] * 64 + 64, p[2] * 64 + 64 } end
  return tb
end
-- A late group of anchor 2 naming `add` (never sent), far_done(2): the adds are owed in that order.
local function oweLate(id, add)
  swap(2, id, add)
  far_done(2)
end

------------------------------------------------------------------------------------------
-- C17 (cost, exact counts; OR3 6, Codex v3 P2 "partial-scan transition"): 2000 old tiles, 536 owed boxes: entry 1 over
-- 64 tiles, entries 2..526 far from all, entries 527..536 over 64 tiles each. Every frame's box tests <= the cap
-- (a tile's scan of 536 misses crosses it: hi advances within the tile); the pass ends; its total equals the model's
-- (per tile: its first hit's index, or 536); no pair tested twice; the held tiles drawn in every frame. Then 5 drops
-- (far_remove + far_done): each adds exactly the re-scans of the dead holder's tiles from its index + 1 (0 for a holder
-- of none). 600 idle frames: no box test, no pass. (s13: 1.03 M tests in one frame, again at each drop.)
local C17_ADD = { '1_0_0' }
for i = 0, 524 do C17_ADD[#C17_ADD + 1] = far(i) end
for j = 0, 1 do for i = 1, 5 do C17_ADD[#C17_ADD + 1] = '1_' .. i .. '_' .. j end end
local function c17Fixture()
  local ij = grid(50, 40)
  local ks = oldGrid(ij)
  local boxes = {}
  for i, k in ipairs(C17_ADD) do boxes[i] = keyBox(k) end
  return ks, model(tileBoxes(ij), boxes)
end
do
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.2
  local ks, m = c17Fixture()
  T.check(#C17_ADD == 536, 'c17: setup: 536 adds')
  local want = modelPass(m)
  T.check(want == 64 * 1 + 64 * (527 + 528 + 529 + 530 + 531 + 532 + 533 + 534 + 535 + 536) + 1296 * 536,
    'c17: setup: the model total (' .. want .. ')')
  local probes = { '-2_0_0', '-2_8_0', '-2_47_15', '-2_10_9' } -- entry 1, 527, 536, 532
  local rank = {}
  for t, k in ipairs(ks) do rank[k] = t end
  local over, undrawn, total, maxD = 0, 0, 0, 0
  oweLate(1, C17_ADD)
  local frames = passFrames(3000, function(_, d)
    total = total + d
    if d > CAP0 then over = over + 1 end
    if d > maxD then maxD = d end
    for _, k in ipairs(probes) do if not oldDrawn(k) then undrawn = undrawn + 1 end end
  end)
  T.check(owedIndex('1_0_0') == 1 and owedIndex(far(0)) == 2 and owedIndex('1_5_1') == 536, 'c17: owe order indices')
  T.check(frames ~= nil, 'c17: the pass ended (' .. tostring(frames) .. ' frames)')
  T.check(over == 0, 'c17: every frame <= ' .. CAP0 .. ' box tests (' .. over .. ' over, max ' .. maxD .. ')')
  T.check(frames ~= nil and frames >= math.ceil(want / CAP0), 'c17: sliced over >= ' .. math.ceil(want / CAP0)
    .. ' frames (' .. tostring(frames) .. ')')
  T.check(total == want, 'c17: total == the model\'s ' .. want .. ' (' .. total .. ')')
  T.check(pairTests() == 1, 'c17: each pair tested once (max ' .. pairTests() .. ')')
  T.check(undrawn == 0, 'c17: the held probes drawn in every frame (' .. undrawn .. ' misses)')
  T.check(farfield.stats().old == modelKept(m) and modelKept(m) == 704, 'c17: 704 held, the rest swept ('
    .. farfield.stats().old .. ')')
  T.check(passState() == false, 'c17: no pass active after the end')
  -- 5 drops: entry 2 (holds none), 1, 536, 527, 300 (holds none)
  for _, d in ipairs({ 2, 1, 536, 527, 300 }) do
    far_remove(2, C17_ADD[d])
    far_done(2)
    m.dead[d] = true
    local dw = modelPass(m)
    local got, nbad = 0, 0
    passFrames(600, function(_, x)
      got = got + x
      if x > CAP0 then nbad = nbad + 1 end
      for _, k in ipairs(probes) do
        if not m.gone[rank[k]] and not oldDrawn(k) then nbad = nbad + 1 end
      end
    end)
    T.check(owed(C17_ADD[d]) == nil, 'c17 drop ' .. d .. ': not owed')
    T.check(got == dw, 'c17 drop ' .. d .. ': ' .. dw .. ' re-scan tests (' .. got .. ')')
    T.check(nbad == 0, 'c17 drop ' .. d .. ': capped, held drawn (' .. nbad .. ')')
    T.check(farfield.stats().old == modelKept(m), 'c17 drop ' .. d .. ': ' .. modelKept(m) .. ' old kept ('
      .. farfield.stats().old .. ')')
  end
  T.check(pairTests() == 1, 'c17: after the drops, each pair still tested once (max ' .. pairTests() .. ')')
  local b0, p0 = ctr('sweepBoxTests'), ctr('sweepPartial')
  run(600, {})
  T.check(ctr('sweepBoxTests') == b0 and ctr('sweepPartial') == p0 and passState() == false,
    'c17: 600 idle frames: no box test, no pass')
  farfield.MISSING_WAIT_S = wait
end

------------------------------------------------------------------------------------------
-- C17b (cost; the coordinator's 6c brief: a hard bound under repeated dirty events): C17's fixture; during the pass,
-- every 10 frames a dirty event: a far entry dropped (far_remove + far_done) or a far key owed by a new late group. The
-- pass is not restarted by them (s13 re-ran 1.03 M tests at each): every frame <= the cap, no pair tested twice, the
-- whole run's tests <= C17's total + the added entries x 2000 tiles; at the end the 704 held tiles remain.
do
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.2
  local _, m = c17Fixture()
  local want = modelPass(m)
  oweLate(1, C17_ADD)
  local total, over, adds, f = 0, 0, 0, 0
  for e = 1, 30 do
    for _ = 1, 10 do
      local d = step(); f = f + 1
      total = total + d
      if d > CAP0 then over = over + 1 end
    end
    if e % 2 == 1 then
      far_remove(2, far(e)); far_done(2)
    else
      adds = adds + 1
      oweLate(100 + e, { '0_' .. (3000 + e) .. '_1000' })
    end
  end
  local quiet = false
  for _ = 1, 3000 do
    local d = step(); f = f + 1
    total = total + d
    if d > CAP0 then over = over + 1 end
    local held, dirty = farfield._sweepState()
    if passState() == false and not dirty and farfield.stats().groups == 0 then quiet = true; break end
  end
  T.check(quiet, 'c17b: the passes ended (' .. f .. ' frames)')
  T.check(over == 0, 'c17b: every frame <= ' .. CAP0 .. ' box tests (' .. over .. ' over)')
  T.check(pairTests() == 1, 'c17b: each pair tested once (max ' .. pairTests() .. ')')
  T.check(total <= want + adds * 2000, 'c17b: total ' .. total .. ' <= ' .. (want + adds * 2000))
  T.check(farfield.stats().old == 704, 'c17b: the 704 held tiles remain (' .. farfield.stats().old .. ')')
  farfield.MISSING_WAIT_S = wait
end

------------------------------------------------------------------------------------------
-- C17c (OR3 4 P2 "memo revive"): entries J (1), H (2) over old O (each a quarter of it: no early retire); a pass: O held
-- by J. J far_removed + far_done: J dead, O held by H. A new late group names J (missing): owed again at index 3
-- (appended, not revived at 1: O's `hi` is 2, a revived 1 is never tested again). H shown: O held (by J) and drawn. J
-- shown: O swept. Mutation: owe() reusing the dead entry's index dooms O when H shows.
do
  rebased({ { 2, 10, 10 } })
  local O, J, H = '2_10_10', '1_20_20', '1_21_21'
  local pts = { { 10240 + 100, 10240 + 900 } } -- inside O, under neither J nor H
  local holes = lateGroup(1, { J, H }, {}, pts)
  T.check(owedIndex(J) == 1 and owedIndex(H) == 2 and oldKept(1, O), 'c17c: setup: J 1, H 2, O held')
  far_remove(2, J)
  far_done(2)
  holes = holes + run(5, pts)
  T.check(owed(J) == nil and owedIndex(H) == 2 and oldKept(1, O), 'c17c: J dropped, O held by H')
  holes = holes + lateGroup(2, { J }, {}, pts)
  T.check(owedIndex(J) == 3, 'c17c: J owed again at index 3, appended (' .. tostring(owedIndex(J)) .. ')')
  tile(lmsg(2, 1, 21, 21))
  swap(2, 3, { H })
  holes = holes + run(10, pts)
  T.check(shownTile(H) and owed(H) == nil, 'c17c: H shown, not owed')
  T.check(oldKept(1, O) and drawnBy(farfield._old(1, O), pts[1][1], pts[1][2]), 'c17c: O held (by J) and drawn')
  T.check(holes == 0, 'c17c: ground at O\'s free quarter in every frame (' .. holes .. ')')
  tile(lmsg(2, 1, 20, 20))
  swap(2, 4, { J })
  run(10, {})
  T.check(shownTile(J) and owed(J) == nil and not oldKept(1, O), 'c17c: J shown, O swept')
end

------------------------------------------------------------------------------------------
-- C17d (OR3 4 P3 "an entry added mid-pass"): 200 old tiles, 30 far entries + B over 16 of them, cap 100: the pass runs
-- over many frames. Mid-pass, K (a local tile over T, the last old tile in seq order) arrives with a failed shape, then
-- swap {+K, -R} (R shown, far from K's box): K is owed with its box (slice 4), R goes (a remove stays as a stand-in only
-- over a failed add's box); the pass stays active (its cursor waits while K is pending); T is held when the cursor
-- reaches it and drawn in every frame.
do
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.2
  farfield.SWEEP_TESTS_FRAME = 100
  local ks = oldGrid(grid(20, 10))
  local T_ = ks[#ks] -- '-2_19_9'
  T.check(T_ == '-2_19_9', 'c17d: setup: T is the last old tile')
  local R = tile(lmsg(2, 0, 500, 500)).key
  swap(2, 1, { R })
  run(3, {})
  T.check(shownTile(R), 'c17d: setup: R shown')
  local add = {}
  for i = 0, 29 do add[#add + 1] = far(i) end
  add[#add + 1] = '0_0_0' -- B: 16 old tiles
  oweLate(2, add)
  local inactive, undrawn, mid = 0, 0, false
  for _ = 1, 200 do
    step()
    if not oldDrawn(T_) then undrawn = undrawn + 1 end
    local act, cur = passState()
    if act and cur and cur >= 20 then mid = true; break end
  end
  T.check(mid, 'c17d: setup: the pass active, its cursor mid-list')
  local K = lmsg(2, -2, 19, 9)
  bad[K.shape] = true
  tile(K)
  for _ = 1, 5 do
    step()
    if passState() ~= true then inactive = inactive + 1 end
    if not oldDrawn(T_) then undrawn = undrawn + 1 end
  end
  swap(2, 3, { K.key }, { R })
  local ended = passFrames(400, function()
    if not oldDrawn(T_) then undrawn = undrawn + 1 end
  end)
  T.check(owed(K.key) ~= nil and farfield._tile(R) == nil, 'c17d: K owed (failed add), R (not over K) removed')
  T.check(inactive == 0, 'c17d: the pass active while K pended (' .. inactive .. ' frames not)')
  T.check(ended ~= nil and oldKept(1, T_), 'c17d: the pass ended, T held')
  T.check(undrawn == 0, 'c17d: T drawn in every frame (' .. undrawn .. ' misses)')
  T.check(farfield.stats().old == 17, 'c17d: B\'s 16 and T kept (' .. farfield.stats().old .. ')')
  farfield.SWEEP_TESTS_FRAME = CAP0
  farfield.MISSING_WAIT_S = wait
end

------------------------------------------------------------------------------------------
-- C17e (OR3 4: the cursor restarts at a switch): 500 old tiles around J's centre (400 under global J's box, 100 far
-- from it, in the middle of the seq order); 40 far local entries, then J: each tile's scan is 41 tests. A same-session
-- switch in the pass's 3rd frame discards the cursor and the memo; J carried, re-boxed at index 1; at the new far_done
-- the pass starts over: total 500 (one test a tile), no pair tested twice in the new epoch; the 400 held drawn in every
-- frame, the 100 swept.
do
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.2
  local a = geodesy.newAnchor(geotile.centre(10, 294, 381))
  local ij = grid(10, 20, 0)
  for _, p in ipairs(grid(10, 10, 400)) do ij[#ij + 1] = p end
  for _, p in ipairs(grid(10, 20, 10)) do ij[#ij + 1] = p end
  local ks = oldGrid(ij, a)
  local J = 'm10_294_381'
  local add = {}
  for i = 0, 39 do add[#add + 1] = far(i) end
  add[#add + 1] = J
  local under = {}
  for t, k in ipairs(ks) do under[k] = ij[t][1] < 400 end
  local function heldDrawn()
    local n = 0
    for k, u in pairs(under) do if u and not oldDrawn(k) then n = n + 1 end end
    return n
  end
  oweLate(1, add)
  local undrawn, pf = 0, 0
  for _ = 1, 200 do
    step()
    undrawn = undrawn + heldDrawn()
    if passState() == true then pf = pf + 1 end
    if pf == 3 then break end
  end
  T.check(pf == 3 and owedIndex(J) == 41, 'c17e: setup: the pass in its 3rd frame, J at 41')
  farfield.switchAnchor(3, true, BLK, 'sA', a)
  T.check(passState() == false, 'c17e: the switch discarded the cursor')
  T.check(owedIndex(J) == 1 and owed(far(0)) == nil, 'c17e: J carried at index 1, the local entries dropped')
  T.check(farfield.stats().old == 500, 'c17e: setup: 500 old (' .. farfield.stats().old .. ')')
  far_done(3)
  local total = 0
  local ended = passFrames(100, function(_, d) total = total + d; undrawn = undrawn + heldDrawn() end)
  T.check(ended ~= nil, 'c17e: the new pass ended')
  T.check(total == 500, 'c17e: the new pass tests each tile once (' .. total .. ')')
  T.check(pairTests() == 1, 'c17e: each pair tested once in the new epoch (max ' .. pairTests() .. ')')
  T.check(undrawn == 0, 'c17e: the 400 held tiles drawn in every frame (' .. undrawn .. ' misses)')
  T.check(farfield.stats().old == 400, 'c17e: the 100 far tiles swept (' .. farfield.stats().old .. ' old)')
  farfield.MISSING_WAIT_S = wait
end

------------------------------------------------------------------------------------------
-- Half-swept state (DESIGN-COVER v3.1 section 5): 200 old tiles, 30 far entries + B over 16 tiles, cap 100. At every
-- frame of the pass: a tile under B is kept and drawn; a tile under no box is doomed exactly when the cursor has passed
-- it (seq rank < cursor), kept and drawn before. Then 600 idle frames: no box test, no pass, no cursor.
do
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.2
  farfield.SWEEP_TESTS_FRAME = 100
  local ij = grid(20, 10)
  local ks = oldGrid(ij)
  local B = keyBox('0_0_0')
  local tb = tileBoxes(ij)
  local add = {}
  for i = 0, 29 do add[#add + 1] = far(i) end
  add[#add + 1] = '0_0_0'
  oweLate(1, add)
  local wrong, pframes, seen = 0, 0, false
  local ended = passFrames(400, function()
    local act, cur = passState()
    if act then pframes = pframes + 1; seen = true end
    for t, k in ipairs(ks) do
      if meets(tb[t], B) then
        if not oldDrawn(k) then wrong = wrong + 1 end
      elseif act then
        if oldKept(1, k) ~= (t >= cur) then wrong = wrong + 1 end
        if t >= cur and not oldDrawn(k) then wrong = wrong + 1 end
      end
    end
  end)
  T.check(seen and pframes >= 5, 'half-swept: the pass ran over several frames (' .. pframes .. ')')
  T.check(ended ~= nil and farfield.stats().old == 16, 'half-swept: the pass ended, B\'s 16 kept ('
    .. farfield.stats().old .. ')')
  T.check(wrong == 0, 'half-swept: held kept and drawn, free tiles doomed exactly when passed (' .. wrong .. ')')
  farfield.SWEEP_TESTS_FRAME = CAP0
  -- idle
  local b0, p0 = ctr('sweepBoxTests'), ctr('sweepPartial')
  local active = 0
  for _ = 1, 600 do
    step()
    if passState() ~= false then active = active + 1 end
  end
  T.check(ctr('sweepBoxTests') == b0 and ctr('sweepPartial') == p0, 'idle: 600 quiet frames: no box test, no pass')
  T.check(active == 0, 'idle: no cursor in a quiet frame (' .. active .. ')')
  farfield.MISSING_WAIT_S = wait
end

------------------------------------------------------------------------------------------
-- C17f (F10 narrowing vs the memo; slice 4's owe() narrows a live `every` entry in place): anchor 1's O (2_10_10) and
-- Q (2_12_10), a rebase; a late group names a piece P never sent (no box from its key): P owed everywhere, the pass
-- holds O and Q by P (their memo: P, its generation). P's far_tile then arrives (poly: 1_21_21's square, inside O) and
-- fails; a new swap names it: P narrowed to its footprint (same entry). The pass after it re-tests P's holders (the
-- generation changed): Q (outside the footprint) swept, O kept and drawn; a pair may be tested twice (at most 2).
-- Mutation: no generation bump in owe() leaves Q pinned by the stale memo.
do
  rebased({ { 2, 10, 10 }, { 2, 12, 10 } })
  local O, Q, P = '2_10_10', '2_12_10', '1_21_21_c10_0_0'
  local b = keyBox('1_21_21')
  lateGroup(1, { P }, {})
  local e = owed(P)
  T.check(e ~= nil and e.every == true and farfield.stats().groups == 0, 'c17f: setup: P owed everywhere, the group ran')
  T.check(oldKept(1, O) and oldKept(1, Q) and passState() == false, 'c17f: setup: the pass held O and Q')
  local oq = farfield._old(1, Q)
  T.check(oq ~= nil and oq.hk == e, 'c17f: setup: Q\'s memo names P')
  local m = { type = 'far_tile', anchorId = 2, key = P, level = 1, pos = { b[1], b[2], 100 }, err = 1,
    shape = '/temp/beamngEarth/t/cv_2_' .. P .. '.cdae', state = 'group',
    poly = { b[1], b[2], b[3], b[2], b[3], b[4], b[1], b[4] } }
  bad[m.shape] = true
  tile(m)
  swap(2, 2, { P })
  local c = { (b[1] + b[3]) / 2, (b[2] + b[4]) / 2 }
  local holes = run(60, { c })
  T.check(owed(P) == e and not e.every and e[1] == b[1] and e[4] == b[4], 'c17f: the same entry narrowed to P\'s box')
  T.check(farfield.stats().groups == 0 and passState() == false, 'c17f: the group ran, no pass active')
  T.check(not oldKept(1, Q), 'c17f: Q (outside P\'s box) swept, not pinned by the stale memo')
  T.check(oldKept(1, O) and oldDrawn(O), 'c17f: O (under P\'s box) kept and drawn')
  T.check(holes == 0, 'c17f: ground at P\'s centre in every frame (' .. holes .. ')')
  T.check(pairTests() >= 1 and pairTests() <= 2, 'c17f: a pair tested at most twice (max ' .. pairTests() .. ')')
end

------------------------------------------------------------------------------------------
-- C17g (step 3 never waits on the pass's budget; Codex 6c round 1 P1: a deferred removal kept its fence and ran after
-- its owed box was gone): old O (2_10_10); a group naming 30 far keys then G (1_21_21, inside O), never sent: the group
-- waits (MISSING_WAIT_S), all 31 owed in that order, no pass (a group waits). far_remove of O (due: a later pending
-- tile P), cap 10: step 3 takes no part in the pass's budget: its scan of O makes its 31 box tests in the first frame
-- and consumes the removal there (G holds O): O kept and drawn, the queue empty; 3 more frames: O still kept and drawn
-- (no removal lost or run late). Mutation: step 3 charged to the budget (a4997050d) keeps the removal queued 3 frames.
do
  rebased({ { 2, 10, 10 } })
  local O, G = '2_10_10', '1_21_21'
  local add = {}
  for i = 0, 29 do add[#add + 1] = far(i) end
  add[#add + 1] = G
  swap(2, 1, add)
  far_done(2)
  run(1, {})
  T.check(owedIndex(G) == 31 and farfield.stats().groups == 1, 'c17g: setup: 31 owed, G last, the group waiting')
  far_remove(1, O)
  tile(lmsg(2, 2, 50, 50)) -- P: a later pending tile (the removal is due before it)
  T.check(farfield._removals() == 1, 'c17g: setup: O\'s removal queued')
  farfield.SWEEP_TESTS_FRAME = 10
  local d = step()
  T.check(farfield._removals() == 0 and oldDrawn(O), 'c17g: the first frame: the removal consumed, O kept and drawn')
  T.check(d == 31, 'c17g: the first frame: 31 box tests, past the pass\'s cap of 10 (' .. d .. ')')
  local wrong = 0
  for _ = 1, 3 do
    step()
    if not (oldDrawn(O) and farfield._removals() == 0) then wrong = wrong + 1 end
  end
  T.check(wrong == 0, 'c17g: 3 more frames: O kept and drawn, nothing queued (' .. wrong .. ')')
  farfield.SWEEP_TESTS_FRAME = CAP0
end

------------------------------------------------------------------------------------------
-- C17h (Codex 6c round 1 P1 witnesses, default budget): 16 old tiles (4 x 4 of 64 m); a late group owes 535 far keys,
-- then G (0_0_0, over all 16): the pass starts when the group runs. far_remove of all 16 old keys, one frame: step 3
-- consumes all 16 in that frame (G holds each; s13/slice 4 did; a4997050d consumed 7 and queued 9 on a spent budget).
-- Continuation 1: G's far_tile, G withdrawn (far_remove), X (1_0_0, over the same ground) sent and swapped, far_done:
-- G dead, X pending: no frame bare at (96, 224) (the queued removals ran there once G was gone). Continuation 2: a
-- same-session switch to anchor 3 (no far_done yet): 5 frames, none bare at (96, 224) (the carried removals ran in the
-- new frame, owing nothing).
local C17H_P = { { 96, 224 } }
local function c17hFixture(tag)
  local ks, a = oldGrid(grid(4, 4))
  local G, add = '0_0_0', {}
  for i = 0, 534 do add[#add + 1] = far(i) end
  add[536] = G
  oweLate(1, add)
  local n = 0
  repeat step(); n = n + 1 until farfield.stats().groups == 0 or n > 3000
  T.check(farfield.stats().groups == 0 and owedIndex(G) == 536, tag .. ': setup: the group ran, G owed at 536')
  farfield.takeMissing()
  for _, k in ipairs(ks) do far_remove(1, k) end
  T.check(farfield._removals() == 16, tag .. ': setup: 16 removals queued')
  local h0 = ctr('owedHeld')
  step()
  local drawn = 0
  for _, k in ipairs(ks) do if oldDrawn(k) then drawn = drawn + 1 end end
  T.check(farfield._removals() == 0 and ctr('owedHeld') - h0 == 16, tag .. ': all 16 removals consumed in one frame ('
    .. farfield._removals() .. ' queued, ' .. (ctr('owedHeld') - h0) .. ' held)')
  T.check(farfield.stats().old == 16 and drawn == 16, tag .. ': the 16 old tiles kept and drawn (' .. drawn .. ')')
  return ks, a, G
end
do
  local _, _, G = c17hFixture('c17h-1')
  tile(lmsg(2, 0, 0, 0))
  far_remove(2, G)
  local X = tile(lmsg(2, 1, 0, 0)).key
  swap(2, 2, { X })
  far_done(2)
  local holes = run(1, C17H_P)
  T.check(holes == 0, 'c17h-1: G withdrawn, X pending: ground at (96, 224) (' .. holes .. ' bare)')
  T.check(farfield.stats().old == 16, 'c17h-1: the 16 old tiles kept (' .. farfield.stats().old .. ')')
end
do
  local _, a = c17hFixture('c17h-2')
  farfield.switchAnchor(3, true, BLK, 'sA', a)
  local holes = run(5, C17H_P)
  T.check(holes == 0, 'c17h-2: a switch before the new far_done: ground at (96, 224) (' .. holes .. ' bare of 6)')
end

------------------------------------------------------------------------------------------
-- C17i (Codex 6c round 1 P3: a dead entry visited costs 1 of the budget too): old O (2_10_10); a late group owes G
-- (1_21_21, inside O) then 40 far keys (indices 1..41): the pass holds O by G. A second late group owes H (1_20_20,
-- inside O) at 42. G and the first 39 far keys withdrawn, cap 10, far_done: G and 2..40 dead, O's holder dead. Frame 1:
-- the tile's visit (1) and 9 index visits, all dead: O's `hi` 1 -> 10, the pass still active, O kept and drawn. Then
-- 10 indices a frame: the pass ends 4 frames later (hi 42: far(39) missed, H holds O), 2 box tests in all. Mutation:
-- charging only alive entries lets frame 1 run to H (hi 42, the pass done in 1 frame).
do
  rebased({ { 2, 10, 10 } })
  local O, G, H = '2_10_10', '1_21_21', '1_20_20'
  local add = { G }
  for i = 0, 39 do add[#add + 1] = far(i) end
  lateGroup(1, add)
  lateGroup(2, { H })
  T.check(owedIndex(G) == 1 and owedIndex(far(39)) == 41 and owedIndex(H) == 42, 'c17i: setup: G 1, far 2..41, H 42')
  local o = farfield._old(1, O)
  T.check(o ~= nil and o.hk == owed(G) and oldDrawn(O) and passState() == false, 'c17i: setup: O held by G, no pass')
  far_remove(2, G)
  for i = 0, 38 do far_remove(2, far(i)) end
  farfield.SWEEP_TESTS_FRAME = 10
  far_done(2)
  local b0 = ctr('sweepBoxTests')
  step()
  T.check(o.hi == 10 and passState() == true and oldDrawn(O), 'c17i: frame 1: 9 dead entries visited (hi '
    .. tostring(o.hi) .. ', 10 wanted), the pass active, O kept and drawn')
  local frames = passFrames(50)
  T.check(frames == 4, 'c17i: the pass ends 4 frames later (' .. tostring(frames) .. ')')
  T.check(o.hi == 42 and o.hk == owed(H) and oldDrawn(O), 'c17i: O held by H (hi ' .. tostring(o.hi) .. ')')
  T.check(ctr('sweepBoxTests') - b0 == 2, 'c17i: 2 box tests in all (' .. (ctr('sweepBoxTests') - b0) .. ')')
  farfield.SWEEP_TESTS_FRAME = CAP0
end

------------------------------------------------------------------------------------------
-- C17j (Codex 6c round 1 P2: dead entries piled up while one obligation stays alive): old O (2_10_10); J (1_21_21,
-- inside O) owed for good, far(0) withdrawn (far_remove + far_done) and owed again 200 times. owedList stays short
-- (slice 4's rule, as an epoch change: more than 16 dead and over half the list rebuilds it at the next owe()): at most
-- 18 entries in every frame (1 alive J, up to 16 dead, the new far(0)); O kept and drawn in every frame.
do
  rebased({ { 2, 10, 10 } })
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0
  local O, J = '2_10_10', '1_21_21'
  oweLate(1, { J, far(0) })
  step()
  local maxN, bare = 0, 0
  local function look()
    if #farfield._owedList() > maxN then maxN = #farfield._owedList() end
    if not oldDrawn(O) then bare = bare + 1 end
  end
  for i = 1, 200 do
    far_remove(2, far(0)); far_done(2); step(); look()
    oweLate(i + 1, { far(0) }); step(); look()
  end
  T.check(owed(J) ~= nil and owed(far(0)) ~= nil, 'c17j: J and far(0) owed at the end')
  T.check(maxN <= 18, 'c17j: owedList at most 18 entries (' .. maxN .. ')')
  T.check(bare == 0, 'c17j: O kept and drawn in every frame (' .. bare .. ' not)')
  farfield.MISSING_WAIT_S = wait
end

T.done('test_farfield_sliced')
