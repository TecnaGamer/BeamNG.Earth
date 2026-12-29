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

------------------------------------------------------------------------------------------
-- t4c (FABLE-C9-standin-recheck section 3, ported from test_farfield_c9): a stand-in made by the missing-add timeout
-- (R = a global tile, -R with its add never sent), then a rebase: R is carried to anchor 2. An anchor-2 tile N over the
-- east half of O (an anchor-1 tile straddling R's west edge) and 1 m more: O stays (R is not counted with N). Then N2
-- covers R whole after the switch: ground stays at O's outer half. (The leak half, R dropped once covered, is gone: it
-- held only by registering a carried stand-in again at the switch, which dropped one over a missing child - s1-p1. R
-- stays for the session, as on dev.)
do
  reset('mesh')
  local RX, RY = 294, 381
  local a = geodesy.newAnchor(geotile.centre(10, RX, RY))
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local RK = tile(gmsg(a, 1, 10, RX, RY)).key
  swap(1, 1, { RK })
  run(3, {})
  T.check(shownTile(RK), 't4c: R shown')
  local rx0 = boxIn(a, 10, RX, RY)
  local _, ky0, _, ky1 = boxIn(a, 11, 2 * RX, 2 * RY + 1)
  local s = lattice.L0 * 4
  local oy = (ky0 + ky1) / 2
  local O = tile(lmsgPos(1, '2_77_77', 2, rx0 - s / 2, oy - s / 2)).key
  swap(1, 5, { O })
  run(3, {})
  T.check(shownTile(O), 't4c: O shown')
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.5
  swap(1, 6, { 'm11_never' }, { RK })
  farfield.onDone({ type = 'far_done', anchorId = 1 })
  run(60, {}, nil, function() local R = farfield._tile(RK); return R ~= nil and R.standIn end)
  farfield.MISSING_WAIT_S = wait
  local R = farfield._tile(RK)
  T.check(R ~= nil and R.standIn, 't4c: R a stand-in (missing-add timeout)')
  local covered = farfield.counters().oldCovered
  local pts = { { rx0 - s / 4, oy } }
  farfield.switchAnchor(2, true, BLK, 'sA', a)
  local holes = run(5, pts)
  local N = tile(lmsgPos(2, '2_78_77', 2, rx0 - 1, oy - s / 2)).key
  swap(2, 2, { N })
  holes = holes + run(20, pts)
  T.check(shownTile(N), 't4c: N shown')
  T.check(holes == 0, 't4c: ground in O\'s outer half in every frame (' .. holes .. ')')
  T.check(farfield.counters().oldCovered == covered and oldKept(1, O), 't4c: O not dropped as covered')
  -- N2 over R whole (R stays: not registered again at the switch, see s1-p1)
  local x0, y0 = boxIn(a, 10, RX, RY)
  local N2 = tile(lmsgPos(2, '7_90_90', 7, x0 - 100, y0 - 100)).key
  swap(2, 3, { N2 }, { N })
  holes = run(10, pts)
  T.check(holes == 0 and shownTile(N2), 't4c: N2 shown, ground in O\'s outer half throughout (' .. holes .. ')')
end

------------------------------------------------------------------------------------------
-- t4d: a LOCAL stand-in straddled by an old tile (dev's route, one anchor object): O (anchor 1) straddles the west edge
-- of R (an anchor-2 local tile made a stand-in by the missing-add timeout); K, an anchor-2 tile over O's east half,
-- lies inside R. R + K summed 100% of O (R's area counts twice: K is inside it), so O went and its west half had no
-- ground. A loaded main tile P that no group names keeps the sweep waiting (as a slow tile does).
do
  reset('mesh')
  local a = geodesy.newAnchor(45, 10)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local s2 = lattice.L0 * 4
  local rx0, ry0 = 5 * 2 * s2, 5 * 2 * s2 -- R = 3_5_5
  local O = tile(lmsgPos(1, '2_77_77', 2, rx0 - s2 / 2, ry0 + s2 / 2)).key
  swap(1, 1, { O })
  run(3, {})
  T.check(shownTile(O), 't4d: O shown')
  farfield.switchAnchor(2, true, BLK, 'sA', a)
  local pts = { { rx0 - s2 / 4, ry0 + s2 } }
  local R = tile(lmsg(2, 3, 5, 5)).key
  local P = tile(lmsg(2, 3, 20, 20)).key
  swap(2, 1, { R })
  local holes = run(5, pts)
  T.check(shownTile(R) and farfield._pending(P) ~= nil and farfield._pending(P).loaded, 't4d: R shown, P loaded')
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.5
  swap(2, 2, { '2_10_10' }, { R }) -- (its add never sent: inside R)
  farfield.onDone({ type = 'far_done', anchorId = 2 })
  holes = holes + run(60, pts, nil, function() local r = farfield._tile(R); return r ~= nil and r.standIn end)
  farfield.MISSING_WAIT_S = wait
  T.check(farfield._tile(R) ~= nil and farfield._tile(R).standIn, 't4d: R a stand-in (missing-add timeout)')
  local covered = farfield.counters().oldCovered
  local K = tile(lmsgPos(2, '2_10_11', 2, rx0, ry0 + s2 / 2)).key
  swap(2, 3, { K })
  holes = holes + run(20, pts)
  T.check(shownTile(K), 't4d: K shown')
  T.check(holes == 0, 't4d: ground in O\'s west half in every frame (' .. holes .. ')')
  T.check(farfield.counters().oldCovered == covered and oldKept(1, O), 't4d: O not dropped as covered')
end

------------------------------------------------------------------------------------------
-- s1-p1 (Codex round 1 P1 on slice 1): a carried global stand-in must not be dropped by AABB sums over its missing
-- child. Anchor (84, 0.4), mesh: parent R = m9_262_15 and its four edge neighbours shown; R replaced by its children
-- with m10_525_31 never sent: R a stand-in at the missing-add timeout. Rebase to (84, 0.35): the global boxes are
-- AABBs of quads turned in the new frame, so the children and neighbours overlap R's box past 100% (100.19%). A local
-- 0_0_0 elsewhere settles: R must stay drawn over the missing child's centre. (dev and 517a5d4bf: 0 of 10 frames bare;
-- with the stand-in registered again at the switch: 10 of 10.)
do
  reset('mesh')
  local a, b = geodesy.newAnchor(84, 0.4), geodesy.newAnchor(84, 0.35)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local m = gmsg(a, 1, 9, 262, 15)
  m.level = 5
  local R = tile(m).key
  local function add(list, z, x, y)
    local g = gmsg(a, 1, z, x, y)
    g.level = 14 - z
    list[#list + 1] = tile(g).key
  end
  local L = { R }
  add(L, 9, 261, 15); add(L, 9, 263, 15); add(L, 9, 262, 14); add(L, 9, 262, 16)
  swap(1, 1, L)
  run(12, {})
  for _, k in ipairs(L) do T.check(shownTile(k), 's1-p1: ' .. k .. ' shown') end
  local K = { 'm10_525_31' } -- (never sent)
  add(K, 10, 524, 30); add(K, 10, 525, 30); add(K, 10, 524, 31)
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.5
  swap(1, 2, K, { R })
  farfield.onDone({ type = 'far_done', anchorId = 1 })
  run(60, {}, nil, function() local r = farfield._tile(R); return r ~= nil and r.standIn end)
  farfield.MISSING_WAIT_S = wait
  T.check(farfield._tile(R) ~= nil and farfield._tile(R).standIn, 's1-p1: R a stand-in (missing-add timeout)')
  farfield.transform(a:worldTransformTo(b, 0, 0, 0), b)
  farfield.switchAnchor(2, true, BLK, 'sA', b)
  local lat, lon = geotile.centre(10, 525, 31)
  local x, y = b:geodeticToWorld(lat, lon, 0)
  T.check(drawnAt(x, y), 's1-p1: ground at the missing child\'s centre after the rebase')
  local dropped = farfield.counters().standInsDropped or 0
  local N = tile(lmsg(2, 0, 0, 0)).key
  run(3, {})
  swap(2, 3, { N })
  local holes = run(10, { { x, y } })
  T.check(shownTile(N), 's1-p1: unrelated local N shown')
  T.check(holes == 0, 's1-p1: ground at the missing child\'s centre in every frame (' .. holes .. ' of 10 without)')
  T.check(shownTile(R) and (farfield.counters().standInsDropped or 0) == dropped,
    's1-p1: stand-in R kept over its missing child')
end

------------------------------------------------------------------------------------------
-- C18 (model; DESIGN-COVER v2 slice 1): a live tile already doomed (its object leaving) is not cover. No route makes
-- one on this tree (settle, slice 6, will): the test flags it. D over the west half of O (an old tile) / of R (a
-- stand-in), flagged doomed, then E over the east half shown: D + E summed 100%.
do
  reset('mesh')
  local a = geodesy.newAnchor(45, 10)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local s2 = lattice.L0 * 4
  local O = tile(lmsg(1, 2, 10, 10)).key -- box [10240, 11264]^2
  swap(1, 1, { O })
  run(3, {})
  T.check(shownTile(O), 'c18: O shown')
  farfield.switchAnchor(2, true, BLK, 'sA', a)
  local covered = farfield.counters().oldCovered
  local D = tile(lmsgPos(2, '2_90_90', 2, 10240 - s2 / 2, 10240)).key
  swap(2, 1, { D })
  run(3, {})
  T.check(shownTile(D) and oldKept(1, O), 'c18: D shown, O kept (D covers half)')
  farfield._tile(D).doomed = true
  local E = tile(lmsgPos(2, '2_91_90', 2, 10240 + s2 / 2, 10240)).key
  swap(2, 2, { E })
  run(3, {})
  T.check(shownTile(E), 'c18: E shown')
  T.check(oldKept(1, O) and farfield.counters().oldCovered == covered, 'c18: O not dropped (a doomed D is not cover)')
end
do
  reset('mesh')
  local a = geodesy.newAnchor(45, 10)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local s3 = lattice.L0 * 8
  local rx0, ry0 = 5 * s3, 5 * s3
  local R = tile(lmsg(1, 3, 5, 5)).key
  swap(1, 1, { R })
  run(3, {})
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.5
  swap(1, 2, { '2_10_10' }, { R }) -- (its add never sent: inside R)
  farfield.onDone({ type = 'far_done', anchorId = 1 })
  run(60, {}, nil, function() local r = farfield._tile(R); return r ~= nil and r.standIn end)
  farfield.MISSING_WAIT_S = wait
  T.check(farfield._tile(R) ~= nil and farfield._tile(R).standIn, 'c18: R a stand-in')
  local dropped = farfield.counters().standInsDropped or 0
  local D = tile(lmsgPos(1, '3_90_90', 3, rx0 - s3 / 2, ry0)).key
  swap(1, 3, { D })
  run(3, {})
  T.check(shownTile(D) and farfield._tile(R) ~= nil, 'c18: D shown, R kept (D covers half)')
  farfield._tile(D).doomed = true
  local E = tile(lmsgPos(1, '3_91_90', 3, rx0 + s3 / 2, ry0)).key
  swap(1, 4, { E })
  run(3, {})
  T.check(shownTile(E), 'c18: E shown')
  T.check(farfield._tile(R) ~= nil and (farfield.counters().standInsDropped or 0) == dropped,
    'c18: stand-in R kept (a doomed D is not cover)')
end

------------------------------------------------------------------------------------------
-- C14a (DESIGN-COVER v2 slice 1): a rebase turns a piece's box (from msg.poly, h = 3 w) by 20 degrees; its new box
-- holds the four moved corners (transform took the width for the height: the y extent was undersized). A square
-- tile's new box is bit-identical to the old formula's.
do
  reset('mesh')
  local a = geodesy.newAnchor(45, 10)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local PK = tile({ type = 'far_tile', anchorId = 1, key = 'pc_7', level = 2, pos = { 1000, 2000, 60 }, err = 1,
    shape = '/temp/beamngEarth/t/cv_1_pc_7.cdae', state = 'group',
    poly = { 1000, 2000, 1100, 2000, 1100, 2300, 1000, 2300 } }).key
  local Q = tile(lmsg(1, 2, 1, 1)).key
  swap(1, 1, { PK, Q })
  run(3, {})
  T.check(shownTile(PK) and shownTile(Q), 'c14a: piece and square shown')
  local p, q = farfield._tile(PK), farfield._tile(Q)
  T.check(p.x0 == 1000 and p.y0 == 2000 and p.x1 == 1100 and p.y1 == 2300, 'c14a: piece box from its polygon')
  local th = math.rad(20)
  local c, sn = math.cos(th), math.sin(th)
  local xf = geodesy.transformOf({ c, -sn, 0, sn, c, 0, 0, 0, 1 }, { 37.5, -12.25, 0 })
  -- the square's box by the old formula (s = x1 - x0 for both axes)
  local qx0, qy0, qx1 = q.x0, q.y0, q.x1
  local s = qx1 - qx0
  local ex0, ey0, ex1, ey1 = math.huge, math.huge, -math.huge, -math.huge
  for _, cc in ipairs({ { qx0, qy0 }, { qx0 + s, qy0 }, { qx0, qy0 + s }, { qx0 + s, qy0 + s } }) do
    local x, y = xf:apply(cc[1], cc[2], q.z)
    ex0, ey0, ex1, ey1 = math.min(ex0, x), math.min(ey0, y), math.max(ex1, x), math.max(ey1, y)
  end
  local corners = {}
  for _, cc in ipairs({ { 1000, 2000 }, { 1100, 2000 }, { 1000, 2300 }, { 1100, 2300 } }) do
    local x, y = xf:apply(cc[1], cc[2], p.z)
    corners[#corners + 1] = { x, y }
  end
  farfield.transform(xf, nil)
  local held = 0
  for _, cc in ipairs(corners) do
    if p.x0 <= cc[1] + 1e-9 and cc[1] - 1e-9 <= p.x1 and p.y0 <= cc[2] + 1e-9 and cc[2] - 1e-9 <= p.y1 then
      held = held + 1
    end
  end
  T.check(held == 4, 'c14a: the turned piece box holds its four moved corners (' .. held .. ' of 4)')
  T.check(q.x0 == ex0 and q.y0 == ey0 and q.x1 == ex1 and q.y1 == ey1, 'c14a: square box bit-identical to the old formula')
end

------------------------------------------------------------------------------------------
-- C16 (Codex P2 on DESIGN-COVER v2; DESIGN-SLICE13 section 3, the withdrawal contract): J, an add of anchor 2 the mod
-- never had, over old O, runs late (owed); the server sends J again (far_missing) with no swap yet, then its regroup
-- far_removes J. O stays drawn at J's area through the far_remove (J's obligation is withdrawn, its box kept) and goes
-- only at the next far_done of anchor 2 (the server's new batch is then pending, drawn or owed in turn).
do
  rebased({ { 2, 10, 10 } }) -- O = 2_10_10: [10240, 11264]^2
  local O = '2_10_10'
  local J = '1_21_21' -- inside O: [10752, 11264]^2
  local pts = { { 11008, 11008 } }
  local holes = lateGroup(1, { J }, {}, pts)
  T.check(farfield.stats().groups == 0, 'c16: the group ran (late)')
  T.check(owed(J) ~= nil, 'c16: J owed')
  tile(lmsg(2, 1, 21, 21)) -- the far_missing re-send (no swap)
  holes = holes + run(10, pts)
  T.check(owed(J) ~= nil, 'c16: J still owed while pending again')
  far_remove(2, J)
  holes = holes + run(60, pts)
  T.check(holes == 0, 'c16: ground at J\'s area in every frame before the next far_done (' .. holes .. ')')
  T.check(oldKept(1, O), 'c16: O kept after the far_remove of J')
  T.check(farfield._tile(J) == nil and farfield._pending(J) == nil and farfield.stats().groups == 0,
    'c16: J never shown, no group pushed')
  T.check(owed(J) ~= nil and owed(J).withdrawn, 'c16: J withdrawn, box kept')
  far_done(2)
  run(5, {})
  T.check(not oldKept(1, O), 'c16: O swept after the next far_done')
  T.check(owed(J) == nil, 'c16: J no longer owed')
end

------------------------------------------------------------------------------------------
-- C3b (DESIGN-COVER v2 C3b, S4): G, a local add of anchor 2 never sent, over old O: owed from the first frame after
-- far_done (not from MISSING_WAIT_S); O drawn through the timeout and the late run; then `+X/-G` with X shown: G's
-- obligation ends and O is swept.
do
  rebased({ { 2, 10, 10 } })
  local O, G = '2_10_10', '1_21_21'
  local pts = { { 11008, 11008 } }
  swap(2, 1, { G })
  far_done(2)
  local holes = run(1, pts)
  T.check(owed(G) ~= nil, 'c3b: G owed from the first frame after far_done')
  holes = holes + run(1200, pts)
  T.check(farfield.stats().groups == 0, 'c3b: the group ran at the timeout')
  T.check(holes == 0 and oldKept(1, O), 'c3b: O drawn at G\'s area throughout (' .. holes .. ')')
  T.check(farfield._rebaseFill() == false, 'c3b: the owed-only pass ran (rebaseFill off)')
  local X = tile(lmsg(2, 1, 20, 21)).key -- beside G, inside O
  swap(2, 2, { X }, { G })
  holes = run(10, { { 10496, 11008 } })
  T.check(shownTile(X) and holes == 0, 'c3b: X shown')
  T.check(owed(G) == nil, 'c3b: G no longer owed (removed by the swap that showed X)')
  T.check(not oldKept(1, O), 'c3b: O swept')
end

------------------------------------------------------------------------------------------
-- C12 (second switch): a global owed key JK over old O is kept across a switch and boxed again in the new frame; a
-- local owed key is dropped; with no new anchor object the box is everywhere (every old tile held).
for _, nilAnchor in ipairs({ false, true }) do
  local tag = nilAnchor and 'c12 nil anchor: ' or 'c12: '
  local lat, lon = geotile.centre(10, 294, 381)
  local a2 = geodesy.newAnchor(lat, lon)
  rebased({ { 2, 0, 0 }, { 2, 60, 60 } }, a2)
  local O, Q = '2_0_0', '2_60_60' -- O inside JK's box, Q 87 km away (inside OLD_REACH_M: the sweep's)
  local JK, G2 = 'm10_294_381', '2_50_50'
  local W = tile(lmsg(2, 2, 70, 70)).key
  swap(2, 1, { W })
  run(3, {})
  lateGroup(2, { JK, G2 }, {})
  T.check(owed(JK) ~= nil and owed(G2) ~= nil, tag .. 'JK and G2 owed')
  T.check(oldKept(1, O) and not oldKept(1, Q) and farfield._rebaseFill() == false, tag .. 'pass: O held, Q swept')
  local a3 = not nilAnchor and geodesy.newAnchor(lat + 0.02, lon + 0.03) or nil
  if a3 then farfield.transform(a2:transformTo(a3), a3) end
  farfield.switchAnchor(3, true, BLK, 'sA', a3)
  T.check(owed(G2) == nil, tag .. 'local owed key dropped at the switch')
  local e = owed(JK)
  if nilAnchor then
    T.check(e ~= nil and e.every == true, tag .. 'JK boxed everywhere')
  else
    local x0, y0, x1, y1 = boxIn(a3, 10, 294, 381)
    T.check(e ~= nil and e[1] == x0 and e[2] == y0 and e[3] == x1 and e[4] == y1, tag .. 'JK boxed in anchor 3\'s frame')
  end
  far_done(3)
  run(10, {})
  T.check(oldKept(1, O), tag .. 'O held')
  if nilAnchor then
    T.check(oldKept(2, W), tag .. 'W (anchor 2, far from JK) held')
  else
    T.check(not oldKept(2, W), tag .. 'W (anchor 2, far from JK) swept')
  end
end

------------------------------------------------------------------------------------------
-- C13 (guard; Opus review P1): an anchor-2 tile L1 over O1 received, no swap (its server group is blocked: another add's
-- build failed); far_done(2): the sweep waits (L1 pending), O1 and O2 kept, no pass. Variant: a key also owed. Green on
-- the base; a pass gate without the pending count would take O2.
for _, withOwed in ipairs({ false, true }) do
  local tag = withOwed and 'c13 owed: ' or 'c13: '
  rebased({ { 3, 0, 0 }, { 3, 3, 0 } })
  local O1, O2 = '3_0_0', '3_3_0'
  local pts = { { 1024, 1024 }, { 3 * 2048 + 1024, 1024 } }
  local passes = ctr('sweepPartial') -- (the counters run on across tests)
  tile(lmsg(2, 3, 0, 0))
  local holes = run(5, pts)
  if withOwed then holes = holes + lateGroup(1, { '3_10_10' }, {}, pts) else far_done(2) end
  holes = holes + run(240, pts)
  T.check(holes == 0, tag .. 'ground at O1 and O2 in every frame (' .. holes .. ')')
  T.check(oldKept(1, O1) and oldKept(1, O2), tag .. 'O1 and O2 kept')
  T.check(farfield._rebaseFill() == true and ctr('sweepPartial') == passes, tag .. 'rebaseFill on, no pass')
end

------------------------------------------------------------------------------------------
-- C14b: a piece's tall box (100 x 300 m) turned 20 degrees by a rebase straddles the south edge of JK's box with its
-- far end only (the box before the four-corner fix stopped 22 m short of it); JK owed: the piece is held, Q swept.
local function turnedPiece()
  reset('mesh')
  local a = geodesy.newAnchor(geotile.centre(10, 294, 381))
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local bx0, by0 = boxIn(a, 10, 294, 381)
  local th = math.rad(20)
  local c, sn = math.cos(th), math.sin(th)
  local u, v = bx0 + 1000 + 300 * sn, by0 - 150 -- the moved box's min corner (before the turn: R^T (u, v))
  local px, py = c * u + sn * v, -sn * u + c * v
  local P = tile({ type = 'far_tile', anchorId = 1, key = 'pc_9', level = 2, pos = { px, py, 60 }, err = 1,
    shape = '/temp/beamngEarth/t/cv_1_pc_9.cdae', state = 'group',
    poly = { px, py, px + 100, py, px + 100, py + 300, px, py + 300 } }).key
  local Q = tile(lmsg(1, 2, 100, 100)).key
  swap(1, 1, { P, Q })
  run(3, {})
  T.check(shownTile(P) and shownTile(Q), 'c14b: setup: P and Q shown')
  farfield.transform(geodesy.transformOf({ c, -sn, 0, sn, c, 0, 0, 0, 1 }, { 0, 0, 0 }), nil)
  farfield.switchAnchor(2, true, BLK, 'sA', a)
  local o = farfield._old(1, P)
  T.check(o ~= nil and o.y0 < by0 and by0 < o.y1, 'c14b: setup: P straddles JK\'s south edge')
  return a, P, Q
end
do
  local _, P, Q = turnedPiece()
  lateGroup(1, { 'm10_294_381' }, {})
  T.check(oldKept(1, P), 'c14b: P held by JK\'s box (its far end)')
  T.check(not oldKept(1, Q), 'c14b: Q swept')
end
-- C14b's far_remove half: the server far_removes P (anchor 1) while JK is owed: the entry is consumed, P kept.
do
  local _, P = turnedPiece()
  lateGroup(1, { 'm10_294_381' }, {})
  local held = ctr('owedHeld')
  far_remove(1, P)
  run(10, {})
  T.check(oldKept(1, P), 'c14b far_remove: P kept (its far end under JK\'s box)')
  T.check(ctr('owedHeld') == held + 1, 'c14b far_remove: owedHeld + 1 (' .. (ctr('owedHeld') - held) .. ')')
end

------------------------------------------------------------------------------------------
-- C10c (DESIGN-COVER v2; DESIGN-SLICE13 section 2, step 3): the far_remove of an old tile O under an owed box G (the
-- server counts G shown, so its regroup removes O) is consumed and O kept: it is G's only ground until G is shown or a
-- swap removes G. Then `+X/-G` with X shown: O swept.
do
  rebased({ { 2, 10, 10 } })
  local O, G = '2_10_10', '1_21_21'
  local pts = { { 11008, 11008 } }
  local holes = lateGroup(1, { G }, {}, pts)
  T.check(owed(G) ~= nil and oldKept(1, O), 'c10c: setup: G owed, O held by the pass')
  local held = ctr('owedHeld')
  far_remove(1, O)
  holes = holes + run(30, pts)
  T.check(holes == 0, 'c10c: ground at G\'s area in every frame after O\'s far_remove (' .. holes .. ')')
  T.check(oldKept(1, O), 'c10c: O kept (its far_remove consumed)')
  T.check(ctr('owedHeld') == held + 1, 'c10c: owedHeld + 1 (' .. (ctr('owedHeld') - held) .. ')')
  local X = tile(lmsg(2, 1, 20, 21)).key -- beside G, inside O
  swap(2, 2, { X }, { G })
  run(10, {})
  T.check(shownTile(X) and owed(G) == nil, 'c10c: X shown, G no longer owed')
  T.check(not oldKept(1, O), 'c10c: O swept')
end

------------------------------------------------------------------------------------------
-- C10a (DESIGN-SLICE13 section 4, the fence): G, O's replacement, received and loading; the far_remove of O queues
-- behind it; G is sent again (far_missing) before it shows. The new copy keeps the first one's fence: O waits for G
-- (the new copy's later seq let the removal pass: O doomed with G not drawn). Then `+G`: G shown, then O gone.
do
  rebased({ { 2, 10, 10 } })
  local O = '2_10_10'
  local pts = { { 10752, 10752 } }
  hold = true
  local G = tile(lmsg(2, 2, 10, 10)).key
  far_remove(1, O)
  tile(lmsg(2, 2, 10, 10)) -- the re-send
  local holes = run(20, pts)
  T.check(holes == 0 and oldKept(1, O), 'c10a: O drawn while G (re-sent) loads (' .. holes .. ' bare frames)')
  hold = false
  swap(2, 1, { G })
  holes = holes + run(20, pts)
  T.check(shownTile(G), 'c10a: G shown')
  T.check(not oldKept(1, O), 'c10a: O gone once G is shown')
  T.check(holes == 0, 'c10a: ground at O\'s area in every frame (' .. holes .. ')')
end

------------------------------------------------------------------------------------------
-- C9 (idle cost; DESIGN-SLICE13 section 4, the memo): a loaded main tile P no group names pins the sweep; G owed;
-- O2's far_remove queued behind P. After a few frames, 120 idle frames read no pending tile's seq, fenceSeq or
-- prefetch (step 3's fence comes from the memo, the gate from the counter) and run no pass.
do
  rebased({ { 2, 10, 10 }, { 2, 30, 30 } })
  local O2 = '2_30_30'
  local P = tile(lmsg(2, 2, 50, 50)).key
  run(5, {})
  lateGroup(1, { '1_21_21' }, {})
  T.check(owed('1_21_21') ~= nil and farfield._pending(P) ~= nil, 'c9: setup: G owed, P pending')
  far_remove(1, O2)
  run(3, {})
  T.check(oldKept(1, O2), 'c9: setup: O2\'s removal waits behind P')
  local inst = farfield._pending(P)
  local F = { seq = true, fenceSeq = true, prefetch = true }
  local shadow, reads = {}, 0
  for f in pairs(F) do shadow[f] = inst[f]; inst[f] = nil end
  setmetatable(inst, {
    __index = function(_, k) if F[k] then reads = reads + 1; return shadow[k] end end,
    __newindex = function(t, k, v) if F[k] then shadow[k] = v else rawset(t, k, v) end end })
  local p0, b0 = ctr('sweepPartial'), ctr('sweepBoxTests')
  run(120, {})
  setmetatable(inst, nil)
  for f in pairs(F) do inst[f] = shadow[f] end
  T.check(reads == 0, 'c9: 120 idle frames read no pending tile\'s seq / fenceSeq / prefetch (' .. reads .. ')')
  T.check(ctr('sweepPartial') == p0 and ctr('sweepBoxTests') == b0, 'c9: no pass')
  T.check(oldKept(1, O2), 'c9: O2 still waits behind P')
end

------------------------------------------------------------------------------------------
-- C17 (cost): 2000 old tiles, 300 loaded main tiles no group names, 1 owed key, far_done, 600 frames of tiles and
-- swaps: no pass while main tiles are pending; once they show, one pass of at most 2000 box tests; 600 idle frames: none.
do
  reset('mesh')
  local a = geodesy.newAnchor(45, 10)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local ks = {}
  for i = 0, 49 do for j = 0, 39 do ks[#ks + 1] = tile(lmsg(1, -2, i, j)).key end end -- 64 m tiles
  swap(1, 1, ks)
  run(5, {})
  T.check(farfield.stats().live == 2000, 'c17: 2000 shown')
  farfield.switchAnchor(2, true, BLK, 'sA', a)
  T.check(farfield.stats().old == 2000, 'c17: 2000 old')
  local pk = {}
  for i = 0, 299 do pk[#pk + 1] = tile(lmsg(2, 0, 100 + i, 100)).key end
  run(5, {})
  local p0, b0 = ctr('sweepPartial'), ctr('sweepBoxTests')
  lateGroup(1, { '0_1_1' }, {}) -- G = [256, 512]^2: 16 old tiles under it
  for f = 1, 60 do
    local k = tile(lmsg(2, 0, 100 + f, 200)).key
    swap(2, 100 + f, { k })
    run(10, {})
  end
  T.check(ctr('sweepPartial') == p0 and ctr('sweepBoxTests') == b0, 'c17: no pass while main tiles are pending')
  T.check(farfield.stats().old == 2000, 'c17: old kept while pending')
  swap(2, 999, pk)
  run(10, {})
  local p1, b1 = ctr('sweepPartial'), ctr('sweepBoxTests')
  T.check(p1 == p0 + 1 and b1 > b0 and b1 - b0 <= 2000, 'c17: one pass, at most 2000 box tests (' .. (p1 - p0) .. ', '
    .. (b1 - b0) .. ')')
  T.check(farfield.stats().old == 16, 'c17: the 16 old tiles under G held (' .. farfield.stats().old .. ')')
  run(600, {})
  T.check(ctr('sweepPartial') == p1 and ctr('sweepBoxTests') == b1, 'c17: 600 idle frames: no pass')
end

------------------------------------------------------------------------------------------
-- C16b (Codex round 1 P1 on slice 3): the withdrawal of J ends at the next far_done; the swap that first named J,
-- still waiting (J missing), must not owe J again afterwards (it did: groupReady and the late startGroup owed J anew,
-- and O stayed for good). J is owed from the first frame, sent again (far_missing), far_removed (withdrawn: O kept),
-- then far_done: once the original group runs late O is swept (dev: 0 old tiles kept).
do
  local a = geodesy.newAnchor(geotile.centre(10, 294, 381))
  rebased({ { 2, 0, 0 } }, a)
  local O, J = '2_0_0', 'm10_294_381' -- O inside J's box
  local pts = { { 512, 512 } }
  swap(2, 1, { J })
  far_done(2)
  local holes = run(1, pts)
  T.check(owed(J) ~= nil and farfield.stats().groups == 1, 'c16b: J owed, its group waiting')
  farfield.takeMissing()
  tile(gmsg(a, 2, 10, 294, 381)) -- the far_missing re-send
  far_remove(2, J)
  holes = holes + run(5, pts)
  T.check(owed(J) ~= nil and owed(J).withdrawn and oldKept(1, O), 'c16b: J withdrawn, O kept')
  T.check(holes == 0, 'c16b: ground at J\'s area until the next far_done (' .. holes .. ')')
  far_done(2)
  run(5, {})
  T.check(owed(J) == nil, 'c16b: J not owed again by the waiting group after the withdrawal ended')
  run(1200, {})
  T.check(farfield.stats().groups == 0, 'c16b: the original group ran (late)')
  T.check(owed(J) == nil, 'c16b: J not owed again by the late run')
  T.check(not oldKept(1, O) and farfield.stats().old == 0, 'c16b: O swept (' .. farfield.stats().old .. ' old kept)')
end

------------------------------------------------------------------------------------------
-- C19 (Codex round 1 P2 on slice 3): a frame whose governor refuses reveals must not test owed boxes. 536 owed keys
-- (user report #1's count, far from O), the due far_remove of old O (under none of them), a later pending tile P, the
-- governor refusing every reveal for 120 frames: no owed box field read, sweepBoxTests unchanged (step 3 tested all
-- 536 boxes each frame before asking the governor: 64,320 reads). Reveals allowed again: O removed.
do
  rebased({ { 2, 10, 10 } })
  local O = '2_10_10'
  local add = {}
  for i = 0, 535 do add[#add + 1] = '0_' .. (1000 + i) .. '_1000' end
  swap(2, 1, add)
  far_done(2)
  run(1, {})
  local tbl = farfield._owedAll and farfield._owedAll() or {}
  local n = 0
  for _ in pairs(tbl) do n = n + 1 end
  T.check(n == 536 and farfield.stats().groups == 1, 'c19: setup: 536 owed, the group waiting (' .. n .. ')')
  far_remove(1, O)
  tile(lmsg(2, 2, 50, 50)) -- P: a later pending tile (the removal is due before it)
  noReveal = true
  local F = { [1] = true, [2] = true, [3] = true, [4] = true, every = true }
  local reads = 0
  for _, e in pairs(tbl) do
    local shadow = {}
    for f in pairs(F) do shadow[f] = e[f]; e[f] = nil end
    setmetatable(e, {
      __index = function(_, k) if F[k] then reads = reads + 1; return shadow[k] end end,
      __newindex = function(t, k, v) if F[k] then shadow[k] = v else rawset(t, k, v) end end })
  end
  local b0 = ctr('sweepBoxTests')
  run(120, {})
  T.check(reads == 0, 'c19: 120 blocked frames read no owed box (' .. reads .. ' reads)')
  T.check(ctr('sweepBoxTests') == b0, 'c19: sweepBoxTests unchanged while blocked (' .. (ctr('sweepBoxTests') - b0) .. ')')
  T.check(oldKept(1, O), 'c19: O kept while reveals are refused')
  noReveal = false
  run(1, {})
  T.check(not oldKept(1, O), 'c19: O removed once a reveal is allowed')
  T.check(ctr('sweepBoxTests') - b0 <= 536, 'c19: one hold test of at most 536 boxes (' .. (ctr('sweepBoxTests') - b0) .. ')')
  for _, e in pairs(tbl) do
    local mt = getmetatable(e)
    if mt then
      setmetatable(e, nil)
      for f in pairs(F) do e[f] = mt.__index(e, f) end
    end
  end
end

------------------------------------------------------------------------------------------
-- C20 (Codex round 1 P3 on slice 3): the owed boxes are tested in the order they were owed, so the counters are the
-- same for the same input. Old O, 8 adds of one late group never sent: G inside O and 7 far away; G named first, a
-- pass tests 1 box for O, named last 8 (the hash walk of `owed` gave a count that depended on the keys' slots).
for _, first in ipairs({ true, false }) do
  rebased({ { 2, 10, 10 } })
  local G, add = '1_21_21', {}
  for i = 201, 207 do add[#add + 1] = '1_' .. i .. '_200' end
  if first then table.insert(add, 1, G) else add[#add + 1] = G end
  local p0, b0 = ctr('sweepPartial'), ctr('sweepBoxTests')
  lateGroup(1, add, {})
  local want = first and 1 or 8
  local tag = 'c20 (G ' .. (first and 'first' or 'last') .. ')'
  T.check(farfield.stats().groups == 0 and oldKept(1, '2_10_10'), tag .. ': setup: the group ran, O held')
  T.check(ctr('sweepPartial') - p0 == 1, tag .. ': one pass (' .. (ctr('sweepPartial') - p0) .. ')')
  T.check(ctr('sweepBoxTests') - b0 == want, tag .. ': ' .. want .. ' box tests (' .. (ctr('sweepBoxTests') - b0) .. ')')
end

------------------------------------------------------------------------------------------
-- C21 (Codex round 1 P3 note on slice 3: the doomed-head pop had no direct test): the far_remove of old O1 waits
-- behind a pending tile P (loaded, no group names it); C, an anchor-2 tile over all of O1, is shown and dooms O1
-- (dropCoveredOld). The removal entry at the head, its tile doomed, pops at once though it is not due (P still pending).
do
  rebased({ { 2, 10, 10 }, { 2, 30, 30 } })
  local O1 = '2_10_10'
  local P = tile(lmsg(2, 2, 50, 50)).key
  far_remove(1, O1)
  run(3, {})
  T.check(farfield._removals ~= nil, 'c21: farfield._removals exists')
  local nr = farfield._removals or function() return -1 end
  T.check(nr() == 1 and oldKept(1, O1), 'c21: setup: O1\'s removal waits behind P (' .. nr() .. ')')
  local C = tile(lmsg(2, 2, 10, 10)).key
  swap(2, 1, { C })
  run(3, {})
  T.check(shownTile(C) and not oldKept(1, O1), 'c21: C shown, O1 doomed by it')
  T.check(farfield._pending(P) ~= nil, 'c21: P still pending (the entry is not due)')
  T.check(nr() == 0, 'c21: the doomed head entry popped (' .. nr() .. ' left)')
end

------------------------------------------------------------------------------------------
-- Owed fuzz: seeded ops (tiles, swaps naming adds never sent, current / old far_removes, far_done, frames, rebases with
-- and without an anchor object, teleports, a session change, clear); after each: no owed key in `live`, every owed box
-- valid (four finite numbers, x0 < x1, y0 < y1) or everywhere, the withdrawn count equals a walk, the pending fence memo
-- (pendMin, nil = to walk) equals a walk of the pending main tiles' fences. A quarter of the tiles are prefetch ones.
do
  T.check(farfield._owedAll ~= nil, 'fuzz: farfield._owedAll exists')
  T.check(farfield._pendMin ~= nil, 'fuzz: farfield._pendMin exists')
  T.check(farfield._owedList ~= nil, 'fuzz: farfield._owedList exists')
  local seed = 4242
  local function rnd(n) seed = (seed * 1103515245 + 12345) % 2147483648; return math.floor(seed / 65536) % n + 1 end
  local GK = { { 294, 381 }, { 295, 380 }, { 295, 381 } }
  local lat, lon = geotile.centre(10, 294, 381)
  local A = {}
  for i = 1, 4 do A[i] = geodesy.newAnchor(lat + 0.01 * i, lon + 0.015 * i) end
  local aid, ai, sess = 1, 1, 'sA'
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.2
  reset('mesh')
  farfield.switchAnchor(aid, false, BLK, sess, A[ai])
  local function anyKey()
    local r = rnd(3)
    if r == 1 then local g = GK[rnd(#GK)]; return 'm10_' .. g[1] .. '_' .. g[2], g end
    return '2_' .. (rnd(4) - 1) .. '_' .. (rnd(4) - 1)
  end
  local bad, nOps = 0, 0
  local function checkInv(op)
    if not farfield._owedAll then return end
    local tbl, nW = farfield._owedAll()
    local w = 0
    for k, e in pairs(tbl) do
      if farfield._tile(k) ~= nil then bad = bad + 1; print('fuzz: owed key in live after ' .. op .. ': ' .. k) end
      if e.withdrawn then w = w + 1 end
      if not e.every then
        local ok = type(e[1]) == 'number' and type(e[4]) == 'number' and e[1] < e[3] and e[2] < e[4]
          and e[1] > -math.huge and e[3] < math.huge and e[2] > -math.huge and e[4] < math.huge
        if not ok then bad = bad + 1; print('fuzz: bad box after ' .. op .. ': ' .. k) end
      end
    end
    if w ~= nW then bad = bad + 1; print('fuzz: withdrawn ' .. w .. ' vs counted ' .. nW .. ' after ' .. op) end
    if farfield._owedList then -- (the owe-order list: its live entries are exactly the map's)
      local n, nl = 0, 0
      for _ in pairs(tbl) do n = n + 1 end
      for _, e in ipairs(farfield._owedList()) do
        if not e.dead then
          nl = nl + 1
          if tbl[e.key] ~= e then bad = bad + 1; print('fuzz: owedList entry not owed after ' .. op .. ': ' .. tostring(e.key)) end
        end
      end
      if nl ~= n then bad = bad + 1; print('fuzz: owedList ' .. nl .. ' vs owed ' .. n .. ' after ' .. op) end
    end
    local m, walk = (farfield._pendMin or function() return -1, -2 end)()
    if m ~= nil and m ~= walk then
      bad = bad + 1; print('fuzz: pendMin ' .. tostring(m) .. ' vs walk ' .. tostring(walk) .. ' after ' .. op)
    end
  end
  for _ = 1, 1500 do
    local op = rnd(20)
    local name
    if op <= 5 then
      local k, g = anyKey()
      local o = { state = rnd(4) == 1 and 'prefetch' or 'group' }
      if g then tile(gmsg(A[ai], aid, 10, g[1], g[2], o)) else
        local l, i, j = k:match('^(%d+)_(%d+)_(%d+)$')
        tile(lmsg(aid, tonumber(l), tonumber(i), tonumber(j), o))
      end
      name = 'tile'
    elseif op <= 9 then
      local add, rem = { anyKey() }, {}
      if rnd(2) == 1 then add[#add + 1] = '1_' .. (rnd(8) - 1) .. '_' .. (rnd(8) - 1) end -- never sent
      if rnd(2) == 1 then rem[1] = anyKey() end
      swap(aid, nOps, add, rem)
      name = 'swap'
    elseif op <= 11 then
      far_remove(aid, rnd(3) == 1 and ('1_' .. (rnd(8) - 1) .. '_' .. (rnd(8) - 1)) or anyKey())
      name = 'far_remove'
    elseif op == 12 then
      far_remove(aid - 1, anyKey())
      name = 'old far_remove'
    elseif op <= 14 then
      far_done(aid)
      name = 'far_done'
    elseif op <= 17 then
      run(rnd(20), {})
      name = 'frames'
    elseif op <= 19 then
      local r = rnd(10)
      local prev = A[ai]
      aid = aid + 1
      if r == 1 then
        farfield.switchAnchor(aid, true, false, sess, nil)
        name = 'switch (no anchor)'
      elseif r == 2 then
        ai = ai % #A + 1
        farfield.switchAnchor(aid, false, BLK, sess, A[ai])
        name = 'teleport'
      elseif r == 3 then
        ai = ai % #A + 1
        sess = sess == 'sA' and 'sB' or 'sA'
        farfield.switchAnchor(aid, true, BLK, sess, A[ai])
        name = 'session change'
      else
        ai = ai % #A + 1
        farfield.transform(prev:transformTo(A[ai]), A[ai])
        farfield.switchAnchor(aid, true, BLK, sess, A[ai])
        name = 'rebase'
      end
    else
      if rnd(10) == 1 then
        reset('mesh')
        aid, ai, sess = aid + 1, 1, 'sA'
        farfield.switchAnchor(aid, false, BLK, sess, A[ai])
        name = 'clear'
      else
        run(1, {})
        name = 'frame'
      end
    end
    nOps = nOps + 1
    checkInv(name)
  end
  farfield.MISSING_WAIT_S = wait
  T.check(bad == 0, 'fuzz: owed invariants after every op (' .. bad .. ' violations in ' .. nOps .. ' ops)')
end

T.done('test_farfield_cover')
