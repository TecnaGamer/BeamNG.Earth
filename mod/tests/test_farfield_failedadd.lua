-- luajit mod/tests/test_farfield_failedadd.lua  (tq387 slice 4: failed adds, DESIGN-COVER v3 / DESIGN-tq387-slice1b)
-- A swap's add whose import failed (shape missing, spawn error) is not shown ground: it never enters `live`, the same
-- key's live copy stays, the removes over its box stay as stand-ins (only when no live copy of its key is kept), its
-- slot is reported gone once, and it is owed with its own box (old tiles under it held). Every test asserts, in every
-- frame from the fault on, that ground is drawn at its points (an object, not hidden, whose box holds the point).
-- Harness: test_farfield_cover.lua's (gov with hold, `bad` shapes, drawnAt); pooled slots as test_farfield_spares.lua.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local farfield = require('beamngEarth/farfield')
farfield.SPARE_MAX = 0
local geodesy = require('beamngEarth/geodesy')
local lattice = require('beamngEarth/lattice')
local geotile = require('beamngEarth/geotile')
local crossover = require('beamngEarth/crossover')

local BLK = { cx = 100000, cy = 0 } -- the terrain block far away: terrain mode covers none of these tiles

local hold = false -- true: the governor refuses every import (the tiles received stay unloaded)
local gov = { clock = function() return 0 end }
function gov:try(kind) return not hold or kind == 'reveal' or kind == 'retex' end
function gov:charge() end
function gov:chargeMotion() end

local bad = {} -- shape paths whose file is missing (spawn fails)
FS.fileExists = function(_, p) return not bad[p] end

-- A far_tile of local key l_i_j under anchor id aid.
local function lmsg(aid, l, i, j, opts)
  opts = opts or {}
  local s = lattice.L0 * 2 ^ l
  local k = l .. '_' .. i .. '_' .. j
  return { type = 'far_tile', anchorId = aid, key = k, level = l, pos = { i * s, j * s, opts.z or 100 }, err = 1,
    shape = opts.shape or ('/temp/beamngEarth/t/fa_' .. aid .. '_' .. k .. '.cdae'), state = opts.state or 'group' }
end
-- The message on pooled slot n with send serial `serial` (server/matslots.py), session 'sA'.
local function slot(m, n, serial)
  m.shape = string.format('/temp/beamngEarth/sA/slot_%05d.cdae', n)
  m.slotSerial = serial
  return m
end
local function size(l) return lattice.L0 * 2 ^ l end
local function centre(l, i, j) local s = size(l); return { (i + 0.5) * s, (j + 0.5) * s } end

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
local function owed(k) return farfield._owed and farfield._owed(k) or nil end
local function ctr(name) return farfield.counters()[name] or 0 end
local function far_done(aid) farfield.onDone({ type = 'far_done', anchorId = aid }) end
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
-- Anchor 1 in mesh mode (no rebase), the slots reported so far drained.
local function anchor1()
  reset('mesh')
  local a = geodesy.newAnchor(45, 10)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  farfield.takeSlotsGone('sA')
  return a
end
-- A collector of every [slot, serial] reported gone (takeSlotsGone('sA')), for run's `each`.
local function collector()
  local got = {}
  return got, function()
    for _, p in ipairs(farfield.takeSlotsGone('sA') or {}) do got[#got + 1] = p end
  end
end
-- The [slot, serial] list equals `want` as a multiset.
local function same(list, want)
  if list == nil then list = {} end
  if #list ~= #want then return false end
  local c = {}
  for _, p in ipairs(list) do local k = p[1] .. '/' .. p[2]; c[k] = (c[k] or 0) + 1 end
  for _, p in ipairs(want) do
    local k = p[1] .. '/' .. p[2]
    if (c[k] or 0) == 0 then return false end
    c[k] = c[k] - 1
  end
  return true
end
local function fmt(list)
  local s = {}
  for _, p in ipairs(list or {}) do s[#s + 1] = '{' .. p[1] .. ',' .. p[2] .. '}' end
  return '{' .. table.concat(s, ',') .. '}'
end
-- An owed entry's box is exactly (x0, y0, x1, y1).
local function boxIs(e, x0, y0, x1, y1)
  return e ~= nil and not e.every and e[1] == x0 and e[2] == y0 and e[3] == x1 and e[4] == y1
end
local function keyBoxOf(l, i, j) local s = size(l); return i * s, j * s, (i + 1) * s, (j + 1) * s end

------------------------------------------------------------------------------------------
-- F1 (S1, W1a streaming `+G/-R`): R (2_10_10, slot 8 serial 20) shown; the server swaps in its parent G (3_5_5, slot
-- 9 serial 21) and removes R; G's shape is missing. R stays, a sunk stand-in over G's box; G is not live nor pending;
-- G is owed with its box; G's slot is reported gone once, at the failure; R's slot is the only one held.
-- Red on daee3b8f4 (by reading startGroup 1100-1117 and 1191-1212): the failed G goes into live (shown, no object), R
-- goes in the rems and is doomed (bare frames at R's centre, _tile(G) ~= nil, G's slot listed by slotsHeld, not gone).
local f1 = {}
do
  anchor1()
  local R = tile(slot(lmsg(1, 2, 10, 10), 8, 20))
  swap(1, 1, { R.key })
  run(3, {})
  T.check(shownTile(R.key), 'F1 setup: R shown')
  local G = slot(lmsg(1, 3, 5, 5), 9, 21)
  bad[G.shape] = true
  tile(G)
  farfield.takeSlotsGone('sA')
  local r = farfield._tile(R.key)
  local c = centre(2, 10, 10)
  swap(1, 2, { G.key }, { R.key })
  local gone, collect = collector()
  local holes = run(120, { c }, nil, collect)
  T.check(holes == 0, 'F1: ground at R\'s centre in every frame after the failed +G/-R (' .. holes .. ' bare)')
  T.check(farfield._tile(R.key) == r and r.standIn == true and (r.standInOff or 0) < 0 and drawnBy(r, c[1], c[2]),
    'F1: R kept as a sunk stand-in, drawn')
  T.check(farfield._tile(G.key) == nil and farfield._pending(G.key) == nil, 'F1: the failed G is neither live nor pending')
  T.check(farfield.stats().groups == 0, 'F1: the group is not stuck')
  T.check(boxIs(owed(G.key), keyBoxOf(3, 5, 5)), 'F1: G owed with its own box')
  T.check(same(gone, { { 9, 21 } }), 'F1: G\'s slot reported gone exactly once (' .. fmt(gone) .. ')')
  T.check(farfield.takeSlotsGone('sA') == nil, 'F1: nothing more reported')
  local held = farfield.slotsHeld('sA')
  T.check(same(held, { { 8, 20 } }), 'F1: only R\'s slot held (' .. fmt(held) .. ')')
  f1 = { R = R, G = G, r = r, c = c }
end

-- F1-heal: a healthy G (slot 9 serial 22) and its swap: G shown, no longer owed; R, covered by G, leaves as a stand-in
-- covered (standInsDropped + 1) and its slot is reported once. Red on daee3b8f4: R was doomed at F1 (no stand-in to
-- drop) and the failed G in live goes in this swap's rems (its slot 9/21 reported now, not R's 8/20).
do
  -- the server writes slot 9 again for serial 22: the pooled path (the same as G's) now exists
  bad[f1.G.shape] = nil
  local G2 = tile(slot(lmsg(1, 3, 5, 5), 9, 22))
  local dropped = ctr('standInsDropped')
  swap(1, 3, { G2.key })
  local gone, collect = collector()
  local holes = run(60, { f1.c }, nil, collect)
  T.check(holes == 0, 'F1-heal: ground at R\'s centre in every frame (' .. holes .. ' bare)')
  T.check(shownTile(G2.key) and owed(G2.key) == nil, 'F1-heal: G shown, owed no longer')
  T.check(ctr('standInsDropped') == dropped + 1 and f1.r.doomed, 'F1-heal: R dropped as a covered stand-in')
  T.check(same(gone, { { 8, 20 } }), 'F1-heal: R\'s slot reported once (' .. fmt(gone) .. ')')
end

-- F8 (control, ordering): after F1, a tile elsewhere and its swap show; no group stuck behind the failed one. Green on
-- daee3b8f4 too (groupReady passes a failed add).
do
  local X = tile(lmsg(1, 2, 20, 20))
  swap(1, 4, { X.key })
  run(5, {})
  T.check(shownTile(X.key) and farfield.stats().groups == 0, 'F8: a later swap elsewhere shows (control)')
end

------------------------------------------------------------------------------------------
-- F6 (slot released exactly once): F1's failure, then a rebase, far_done(2) and 60 frames: G's slot 9/21 is reported
-- once in all, at the failure (before the rebase). Red on daee3b8f4: the failed G in live is held until the rebase's
-- sweep dooms it as an old tile; its slot is reported only then.
do
  local a = anchor1()
  local R = tile(slot(lmsg(1, 2, 10, 10), 8, 20))
  swap(1, 1, { R.key })
  run(3, {})
  local G = slot(lmsg(1, 3, 5, 5), 9, 21)
  bad[G.shape] = true
  tile(G)
  farfield.takeSlotsGone('sA')
  swap(1, 2, { G.key }, { R.key })
  local before, collect = collector()
  run(30, {}, nil, collect)
  local n0 = 0
  for _, p in ipairs(before) do if p[1] == 9 and p[2] == 21 then n0 = n0 + 1 end end
  farfield.switchAnchor(2, true, BLK, 'sA', a)
  far_done(2)
  local after, collect2 = collector()
  run(60, {}, nil, collect2)
  local n1 = 0
  for _, p in ipairs(after) do if p[1] == 9 and p[2] == 21 then n1 = n1 + 1 end end
  T.check(n0 == 1 and n1 == 0, 'F6: G\'s slot reported once, at the failure (before ' .. n0 .. ', after the rebase '
    .. n1 .. ')')
end

------------------------------------------------------------------------------------------
-- F2 (W2 multi-add): the parent P (3_5_5) shown; the server swaps in its four children and removes P; two children's
-- shapes are missing. P stays a stand-in drawn at the failed children's centres; the good children show; the failed
-- ones are owed, neither live nor pending. Red on daee3b8f4: P goes in the rems (no missing add) and is doomed.
do
  anchor1()
  local P = tile(lmsg(1, 3, 5, 5))
  swap(1, 1, { P.key })
  run(3, {})
  T.check(shownTile(P.key), 'F2 setup: P shown')
  local p = farfield._tile(P.key)
  local kids, fails, goods = {}, {}, {}
  for _, ij in ipairs({ { 10, 10 }, { 11, 10 }, { 10, 11 }, { 11, 11 } }) do
    local m = tile(lmsg(1, 2, ij[1], ij[2]))
    kids[#kids + 1] = m.key
    if ij[1] == ij[2] then bad[m.shape] = true; fails[#fails + 1] = ij else goods[#goods + 1] = ij end
  end
  swap(1, 2, kids, { P.key })
  local pts = {}
  for _, ij in ipairs({ fails[1], fails[2], goods[1], goods[2] }) do pts[#pts + 1] = centre(2, ij[1], ij[2]) end
  local holes = run(120, pts)
  T.check(holes == 0, 'F2: ground at all four children\'s centres in every frame (' .. holes .. ' bare)')
  T.check(farfield._tile(P.key) == p and p.standIn == true and not p.doomed, 'F2: P kept as a stand-in')
  for _, ij in ipairs(goods) do
    T.check(shownTile('2_' .. ij[1] .. '_' .. ij[2]), 'F2: good child 2_' .. ij[1] .. '_' .. ij[2] .. ' shown')
  end
  for _, ij in ipairs(fails) do
    local k = '2_' .. ij[1] .. '_' .. ij[2]
    T.check(farfield._tile(k) == nil and farfield._pending(k) == nil and boxIs(owed(k), keyBoxOf(2, ij[1], ij[2])),
      'F2: failed child ' .. k .. ' owed with its box, neither live nor pending')
  end
  T.check(farfield.stats().groups == 0, 'F2: the group is not stuck')
end

------------------------------------------------------------------------------------------
-- F3 (S4, an old tile held under a failed add after far_done): anchor 1's O (2_10_10) and Q (2_12_10), then a rebase;
-- anchor 2's G (1_21_21, a quarter of O) fails; far_done(2). The sweep keeps O (under G's owed box) and takes Q.
-- Red on daee3b8f4: G goes into live, nothing is owed, the sweep takes O too (bare at G's centre).
do
  rebased({ { 2, 10, 10 }, { 2, 12, 10 } })
  local G = lmsg(2, 1, 21, 21)
  bad[G.shape] = true
  tile(G)
  swap(2, 1, { G.key })
  far_done(2)
  local holes = run(240, { centre(1, 21, 21) })
  T.check(holes == 0, 'F3: ground at the failed G\'s centre in every frame (' .. holes .. ' bare)')
  T.check(oldKept(1, '2_10_10'), 'F3: O kept under G\'s owed box after far_done')
  T.check(not oldKept(1, '2_12_10'), 'F3: Q (outside G) swept')
  T.check(boxIs(owed(G.key), keyBoxOf(1, 21, 21)) and farfield._tile(G.key) == nil, 'F3: G owed with its box, not live')
  T.check(farfield._rebaseFill() == false, 'F3: the sweep ran (owed-only pass)')
end

------------------------------------------------------------------------------------------
-- F4 (W1b, Codex: the healthy same-key copy): K (slot 10 serial 30) shown; the server sends K again (slot 11 serial
-- 31, not a retexture) and swaps it in; that copy fails. The first K stays live and drawn (not a stand-in), K is not
-- owed, slot 11/31 is reported once and only 10/30 is held. Red on daee3b8f4: the healthy K goes in the rems and is
-- doomed, the failed copy takes its place in live.
do
  anchor1()
  local K = tile(slot(lmsg(1, 2, 10, 10), 10, 30))
  swap(1, 1, { K.key })
  run(3, {})
  local first = farfield._tile(K.key)
  T.check(shownTile(K.key), 'F4 setup: K shown')
  local K2 = slot(lmsg(1, 2, 10, 10), 11, 31)
  bad[K2.shape] = true
  tile(K2)
  farfield.takeSlotsGone('sA')
  local c = centre(2, 10, 10)
  swap(1, 2, { K.key })
  local gone, collect = collector()
  local holes = run(60, { c }, nil, collect)
  T.check(holes == 0, 'F4: ground at K\'s centre in every frame (' .. holes .. ' bare)')
  T.check(farfield._tile(K.key) == first and not first.doomed and not first.standIn and drawnBy(first, c[1], c[2]),
    'F4: the healthy K kept, drawn, not a stand-in')
  T.check(owed(K.key) == nil and farfield._pending(K.key) == nil, 'F4: K not owed, nothing pending')
  T.check(same(gone, { { 11, 31 } }), 'F4: the failed copy\'s slot reported once (' .. fmt(gone) .. ')')
  local held = farfield.slotsHeld('sA')
  T.check(same(held, { { 10, 30 } }), 'F4: only the healthy copy\'s slot held (' .. fmt(held) .. ')')
end

------------------------------------------------------------------------------------------
-- F5 (guard: a failed retexture replacement is NOT owed). Green on daee3b8f4 too (its retexture special case); slice 4
-- folds that case into the general rule (a failed add with a live copy of its key: the copy stays, nothing owed).
do
  anchor1()
  local mat = 'bngEarthFar_failedadd_test'
  local K = lmsg(1, 2, 10, 10)
  K.material, K.texture = mat, '/temp/beamngEarth/t/far_1_2_10_10.dds'
  tile(K)
  swap(1, 1, { K.key })
  run(3, {})
  local first = farfield._tile(K.key)
  T.check(shownTile(K.key), 'F5 setup: K shown')
  local c = centre(2, 10, 10)
  -- (a) the mod-pushed form: K shown, nothing pending; the replacement's shape is missing
  local rep = lmsg(1, 2, 10, 10, { shape = '/temp/beamngEarth/t/far_1_2_10_10_r1.cdae' })
  rep.material, rep.texture = mat, '/temp/beamngEarth/t/far_1_2_10_10_r1.dds'
  bad[rep.shape] = true
  farfield.onRetex({ anchorId = 1, key = K.key, texture = rep.texture, replacement = rep })
  T.check(farfield._pending(K.key) ~= nil, 'F5 setup: the replacement is pending')
  local holes = run(60, { c })
  T.check(holes == 0 and farfield._tile(K.key) == first and not first.doomed, 'F5: the live copy kept (' .. holes
    .. ' bare)')
  T.check(owed(K.key) == nil and farfield._pending(K.key) == nil and farfield.stats().groups == 0,
    'F5: a failed retexture replacement is not owed, not pending, no group left')
  -- (b) the waiting form: K live AND a server `+K` copy pending (unloaded); the replacement of that copy fails
  hold = true
  local srv = lmsg(1, 2, 10, 10, { shape = '/temp/beamngEarth/t/far_1_2_10_10_s.cdae' })
  srv.material, srv.texture = mat, '/temp/beamngEarth/t/far_1_2_10_10_r2.dds'
  tile(srv)
  swap(1, 2, { K.key })
  run(2, {})
  local rep2 = lmsg(1, 2, 10, 10, { shape = '/temp/beamngEarth/t/far_1_2_10_10_r3.cdae' })
  rep2.material, rep2.texture = mat, '/temp/beamngEarth/t/far_1_2_10_10_r3.dds'
  bad[rep2.shape] = true
  farfield.onRetex({ anchorId = 1, key = K.key, texture = rep2.texture, replacement = rep2 })
  T.check(farfield._pending(K.key) ~= nil and farfield._pending(K.key).shape == rep2.shape,
    'F5b setup: the replacement took the server copy\'s pending entry')
  hold = false
  holes = run(60, { c })
  T.check(holes == 0 and farfield._tile(K.key) == first and not first.doomed, 'F5b: the live copy kept (' .. holes
    .. ' bare)')
  T.check(owed(K.key) == nil and farfield._pending(K.key) == nil and farfield.stats().groups == 0,
    'F5b: the failed replacement of a server add with a live copy is not owed, no group left')
end

------------------------------------------------------------------------------------------
-- F7 PIN (no worse than dev; NOT coverage): a server build failure sends no tile and no swap for the replacement of
-- an old tile; far_done(2) comes; the sweep takes O and leaves a hole, as on dev (v3.1 6.1 / C1c). This pins today's
-- behaviour: it turns red when that hole is fixed, and is then inverted. Green on daee3b8f4 and with slice 4.
do
  rebased({ { 2, 10, 10 } })
  far_done(2)
  local holes = run(5, { centre(2, 10, 10) })
  T.check(not oldKept(1, '2_10_10') and holes > 0, 'F7 PIN: with no tile nor swap, the sweep takes O (a hole, as on dev)')
end

------------------------------------------------------------------------------------------
-- F9 (Codex round 1 P1 on slice 4): a CARRIED failed-add stand-in is no cover for a neighbour. test_farfield_cover
-- s1-p1's geometry: anchor (84, 0.4), mesh, P = m9_262_15 and its four edge neighbours shown; the western neighbour
-- R = m9_261_15 split into its four children, m10_523_30 failing: R a stand-in. Rebase to (84, 0.35) (the switch
-- empties `standIns`, R stays live with its `standIn` flag). Then P split, m10_525_31 never sent; far_done(2); the
-- missing-add timeout makes P a stand-in. The sum over P's box (turned-quad AABBs) is 97.282% without R, 103.125% with
-- R's 5.842%: counting R retired P and the missing child's centre had no ground. Red on c17999757: 240 of 240 bare.
local function gmsg(a, aid, z, x, y, opts)
  opts = opts or {}
  local cl, cn = geotile.centre(z, x, y)
  local q = geotile.quad(a, z, x, y)
  local k = 'm' .. z .. '_' .. x .. '_' .. y
  return { type = 'far_tile', anchorId = aid, key = k, level = 14 - z, pos = { 0, 0, 640 }, err = 4,
    frame = { cl, cn }, shape = opts.shape or ('/temp/beamngEarth/t/fa_' .. aid .. '_' .. k .. '.cdae'),
    state = 'group', poly = { q[1][1], q[1][2], q[2][1], q[2][2], q[3][1], q[3][2], q[4][1], q[4][2] } }
end
do
  reset('mesh')
  local a, b = geodesy.newAnchor(84, 0.4), geodesy.newAnchor(84, 0.35)
  farfield.switchAnchor(1, false, BLK, 'sA', a)
  local L = {}
  for _, xy in ipairs({ { 262, 15 }, { 261, 15 }, { 263, 15 }, { 262, 14 }, { 262, 16 } }) do
    L[#L + 1] = tile(gmsg(a, 1, 9, xy[1], xy[2])).key
  end
  local P, R = L[1], L[2]
  swap(1, 1, L)
  run(12, {})
  for _, k in ipairs(L) do T.check(shownTile(k), 'F9 setup: ' .. k .. ' shown') end
  local RK = {}
  for _, xy in ipairs({ { 522, 30 }, { 523, 30 }, { 522, 31 }, { 523, 31 } }) do
    local m = gmsg(a, 1, 10, xy[1], xy[2])
    if xy[1] == 523 and xy[2] == 30 then bad[m.shape] = true end
    RK[#RK + 1] = tile(m).key
  end
  swap(1, 2, RK, { R })
  run(12, {})
  local r = farfield._tile(R)
  T.check(r ~= nil and r.standIn and not r.doomed, 'F9 setup: R a stand-in over its failed child m10_523_30')
  farfield.transform(a:worldTransformTo(b, 0, 0, 0), b)
  farfield.switchAnchor(2, true, BLK, 'sA', b)
  T.check(farfield._tile(R) == r and r.standIn, 'F9 setup: R carried, its standIn flag kept')
  local PK = { 'm10_525_31' } -- (never sent)
  for _, xy in ipairs({ { 524, 30 }, { 525, 30 }, { 524, 31 } }) do PK[#PK + 1] = tile(gmsg(b, 2, 10, xy[1], xy[2])).key end
  local lat, lon = geotile.centre(10, 525, 31)
  local x, y = b:geodeticToWorld(lat, lon, 0)
  local wait = farfield.MISSING_WAIT_S
  farfield.MISSING_WAIT_S = 0.5
  local p = farfield._tile(P)
  swap(2, 3, PK, { P })
  far_done(2)
  local holes = run(60, { { x, y } })
  farfield.MISSING_WAIT_S = wait
  T.check(p ~= nil and p.standIn == true, 'F9 setup: P made a stand-in (missing-add timeout)')
  holes = holes + run(240, { { x, y } })
  T.check(holes == 0, 'F9: ground at the missing child\'s centre (' .. string.format('%.2f, %.2f', x, y)
    .. ') in every frame (' .. holes .. ' bare)')
  T.check(farfield._tile(P) == p and p ~= nil and not p.doomed, 'F9: P kept as a stand-in (the carried R not counted as cover)')
end

------------------------------------------------------------------------------------------
-- F10 (Codex round 1 P2 on slice 4): a failed PIECE narrows its earlier `every` obligation to its footprint. F3's
-- geometry: anchor 1's O (2_10_10) and Q (2_12_10), a rebase; anchor 2 swaps in a piece (key '1_21_21_c10_0_0': no box
-- from its key) never sent yet, far_done(2), one frame: the piece is owed everywhere (every old tile held). Then its
-- far_tile arrives (poly: 1_21_21's square, inside O) and its import fails: it is owed with its footprint, so O stays
-- and Q is swept. Red on c17999757: owe() kept the `every` entry and ignored the box (O and Q both retained).
do
  rebased({ { 2, 10, 10 }, { 2, 12, 10 } })
  local key = '1_21_21_c10_0_0'
  local x0, y0, x1, y1 = keyBoxOf(1, 21, 21)
  swap(2, 1, { key })
  far_done(2)
  run(1, {})
  local e = owed(key)
  T.check(e ~= nil and e.every == true, 'F10 setup: the missing piece owed everywhere')
  local m = { type = 'far_tile', anchorId = 2, key = key, level = 1, pos = { x0, y0, 100 }, err = 1,
    shape = '/temp/beamngEarth/t/fa_2_' .. key .. '.cdae', state = 'group', poly = { x0, y0, x1, y0, x1, y1, x0, y1 } }
  bad[m.shape] = true
  tile(m)
  local holes = run(240, { centre(1, 21, 21) })
  T.check(holes == 0, 'F10: ground at the failed piece\'s centre in every frame (' .. holes .. ' bare)')
  T.check(farfield._tile(key) == nil and farfield._pending(key) == nil, 'F10: the failed piece neither live nor pending')
  T.check(owed(key) == e and boxIs(e, x0, y0, x1, y1), 'F10: the same owed entry narrowed to the piece\'s footprint')
  local n = (oldKept(1, '2_10_10') and 1 or 0) + (oldKept(1, '2_12_10') and 1 or 0)
  T.check(oldKept(1, '2_10_10') and not oldKept(1, '2_12_10'), 'F10: O kept, Q (outside the piece) swept (' .. n
    .. ' old tiles retained, want 1)')
  local live = 0
  for _, d in ipairs(farfield._owedList()) do if not d.dead then live = live + 1 end end
  T.check(live == 1, 'F10: one live entry in the owe-order list (' .. live .. ')')
end

T.done('test_farfield_failedadd')
