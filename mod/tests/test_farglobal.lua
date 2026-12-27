-- luajit mod/tests/test_farglobal.lua  (global far tiles, geotiles phase 3b: server farfield.select_global)
-- A global tile ('m<z>_<x>_<y>', far_tile.frame / pos {0, 0, pivot} / poly) is placed from its own frame into the
-- anchor's world (geotile.placement), survives a rebase and a teleport in `live` placed again into the new anchor
-- (one transform each, no `old`, no re-import), goes to `old` when the server session changes, never names an anchor
-- in heldAnchors, and is removed by a far_remove of the current anchor; a piece's footprint is its poly's AABB.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local farfield = require('beamngEarth/farfield')
farfield.SPARE_MAX = 0
local geodesy = require('beamngEarth/geodesy')
local geotile = require('beamngEarth/geotile')

local free = { clock = function() return 0 end }
function free:try() return true end
function free:charge() end
function free:chargeMotion() end
local function step(n) for _ = 1, n or 3 do farfield.update(free, 1 / 60, nil) end end

local LAT, LON = 35.46, -118.77
local a1 = geodesy.newAnchor(LAT, LON - 15000 / (111320 * math.cos(math.rad(LAT))))
local a2 = geodesy.newAnchor(LAT, LON)
local a3 = geodesy.newAnchor(LAT + 0.05, LON + 0.02)

-- a z12 tile ~30 km north-east of the place
local z = 12
local gx, gy = geotile.tileOf(LAT + 0.25, LON + 0.2, z)
local gkey = 'm' .. z .. '_' .. gx .. '_' .. gy
local cl, cn = geotile.centre(z, gx, gy)
local PZ = 812
local function gmsg(a, aid)
  local q = geotile.quad(a, z, gx, gy)
  return { type = 'far_tile', anchorId = aid, key = gkey, level = 5, shape = '/temp/beamngEarth/t/slot_1.cdae',
    pos = { 0, 0, PZ }, err = 1.5, frame = { cl, cn }, state = 'group',
    poly = { q[1][1], q[1][2], q[2][1], q[2][2], q[3][1], q[3][2], q[4][1], q[4][2] } }
end
local function placed(inst, a)
  local pl = geotile.placement(geodesy.newAnchor(cl, cn), a, 0, 0, PZ)
  local x, y, zz = geotile.apply(pl, 0, 0, PZ)
  return math.abs(inst.x - x) < 1e-6 and math.abs(inst.y - y) < 1e-6 and math.abs(inst.z - zz) < 1e-6
end

farfield.setNearVisual('mesh')
farfield.switchAnchor(1, false, { cx = 0, cy = 0 }, 'sA', a1)
farfield.onTile(gmsg(a1, 1))
farfield.onSwap({ type = 'far_swap', anchorId = 1, id = 1, add = { gkey }, remove = {} })
step()
local g = farfield._tile(gkey)
T.check(g ~= nil and g.shown and g.global ~= nil, 'the global tile is shown')
T.check(g.anchor == farfield.GLOBAL_AID, 'its instance belongs to no anchor')
T.check(placed(g, a1), 'placed from its frame into anchor 1 (geotile.placement at its pivot)')
local o = S.objects[g.id]
T.check(o ~= nil and o.rot ~= nil, 'spawned with its placement rotation (setPosRot)')
local q1 = geotile.quad(a1, z, gx, gy)
T.check(math.abs(g.x0 - math.min(q1[1][1], q1[4][1])) < 1e-6, 'footprint: its quad in anchor 1')
local imports = farfield.counters().imports

-- the rebase: transform (placed exactly into the new anchor) and switchAnchor keep it live
farfield.transform(a1:transformTo(a2), a2)
farfield.switchAnchor(2, true, { cx = 0, cy = 0 }, 'sA', a2)
step()
local g2 = farfield._tile(gkey)
T.check(g2 == g and g2.shown and not g2.doomed, 'the same instance stays live across the rebase')
T.check(farfield._old(1, gkey) == nil, 'not a previous anchor tile')
T.check(placed(g2, a2), 'placed exactly into anchor 2 (not moved with the anchors\' rigid transform)')
T.check(farfield.counters().imports == imports, 'no import again')
local held = farfield.heldAnchors()
T.check(#held == 0, 'heldAnchors names no anchor for it')
local q2 = geotile.quad(a2, z, gx, gy)
T.check(math.abs(g2.y1 - math.max(q2[3][2], q2[4][2])) < 1e-6, 'footprint: its quad in anchor 2')

-- a teleport keeps it too (the server keeps it shown), placed into the new anchor
farfield.switchAnchor(3, false, { cx = 0, cy = 0 }, 'sA', a3)
step()
T.check(farfield._tile(gkey) == g and placed(g, a3), 'kept and placed into anchor 3 at a teleport')

-- a far_remove of the current anchor takes it
farfield.onRemove({ type = 'far_remove', anchorId = 3, key = gkey })
step(5)
T.check(farfield._tile(gkey) == nil, 'removed by the current anchor\'s far_remove')

-- another server session: a previous anchor's tile
farfield.onTile(gmsg(a3, 3))
farfield.onSwap({ type = 'far_swap', anchorId = 3, id = 2, add = { gkey }, remove = {} })
step()
T.check(farfield._tile(gkey) ~= nil, 'shown again')
farfield.transform(a3:transformTo(a2), a2)
farfield.switchAnchor(1, true, { cx = 0, cy = 0 }, 'sB', a2)
T.check(farfield._tile(gkey) == nil and farfield._old(3, gkey, 'sA') ~= nil, 'a new server session: an old tile')

-- a global tile still loading at a rebase (sent, not swapped in) stays, placed into the new anchor; its swap comes
-- under the new anchor (the server keeps it sent): not received or imported again
farfield.switchAnchor(6, false, { cx = 0, cy = 0 }, 'sB', a1)
farfield.onTile(gmsg(a1, 6))
step()
local pend = farfield._pending(gkey)
T.check(pend ~= nil and pend.loaded and not pend.shown, 'loaded, waiting for its swap')
local imp = farfield.counters().imports
farfield.transform(a1:transformTo(a2), a2)
farfield.switchAnchor(7, true, { cx = 0, cy = 0 }, 'sB', a2)
T.check(farfield._pending(gkey) == pend and not pend.doomed, 'still loading after the rebase')
T.check(placed(pend, a2), 'placed into the new anchor')
farfield.onSwap({ type = 'far_swap', anchorId = 7, id = 9, add = { gkey }, remove = {} })
step()
T.check(farfield._tile(gkey) == pend and pend.shown, 'its swap under the new anchor shows it')
T.check(farfield.counters().imports == imp, 'imported once')
farfield.onRemove({ type = 'far_remove', anchorId = 7, key = gkey })
step(5)

-- If the server already sent the swap, it assumes this global tile is shown and will not resend
-- it after the rebase. The client must still apply the queued swap once the tile loads.
farfield.switchAnchor(8, false, { cx = 0, cy = 0 }, 'sB', a1)
farfield.onTile(gmsg(a1, 8))
farfield.onSwap({ type = 'far_swap', anchorId = 8, id = 10, add = { gkey }, remove = {} })
farfield.transform(a1:transformTo(a2), a2)
farfield.switchAnchor(9, true, { cx = 0, cy = 0 }, 'sB', a2)
step()
local carried = farfield._tile(gkey)
T.check(carried and placed(carried, a2) and S.objects[carried.id] and not S.objects[carried.id].hidden,
  'an already-received global swap still reveals its tile after the rebase')

-- a piece: its footprint is its polygon's AABB
farfield.switchAnchor(5, false, { cx = 0, cy = 0 }, 'sB', a2)
farfield.onTile({ type = 'far_tile', anchorId = 5, key = '2_3_4_c14_100_200', level = 2,
  shape = '/temp/beamngEarth/t/slot_2.cdae', pos = { 3072, 4096, 50 }, err = 0.5, state = 'group',
  poly = { 3072, 4096, 3500.5, 4096, 3480.25, 5120, 3072, 5120 } })
local p = farfield._pending('2_3_4_c14_100_200')
T.check(p and p.x1 == 3500.5 and p.y1 == 5120 and not p.global, 'a piece: footprint from its poly, an anchor tile')

-- waiting swaps across a rebase or a teleport, by their global tiles (the server counts each as shown, sends it once)
do
  local seq = 100
  local function key(dx) return 'm' .. z .. '_' .. (gx + dx) .. '_' .. gy end
  local function global(a, aid, dx)
    local q = geotile.quad(a, z, gx + dx, gy)
    local la, lo = geotile.centre(z, gx + dx, gy)
    seq = seq + 1
    farfield.onTile({ type = 'far_tile', anchorId = aid, key = key(dx), level = 5, err = 1.5, state = 'group',
      shape = '/temp/beamngEarth/t/slot_' .. seq .. '.cdae', pos = { 0, 0, PZ }, frame = { la, lo },
      poly = { q[1][1], q[1][2], q[2][1], q[2][2], q[3][1], q[3][2], q[4][1], q[4][2] } })
  end
  local function piece(aid, k)
    seq = seq + 1
    farfield.onTile({ type = 'far_tile', anchorId = aid, key = k, level = 2, err = 0.5, state = 'group',
      shape = '/temp/beamngEarth/t/slot_' .. seq .. '.cdae', pos = { 3072, 4096, 50 },
      poly = { 3072, 4096, 3500, 4096, 3480, 5120, 3072, 5120 } })
  end
  local function swap(aid, add, remove)
    seq = seq + 1
    farfield.onSwap({ type = 'far_swap', anchorId = aid, id = seq, add = add, remove = remove })
  end
  local function drawn(inst)
    local ob = inst and inst.id and S.objects[inst.id]
    return ob ~= nil and not ob.hidden and not inst.doomed
  end
  local aid = 20
  local function fresh()          -- anchor `aid` at a1, nothing shown
    farfield.switchAnchor(1000, false, { cx = 0, cy = 0 }, 's' .. aid, a1)
    aid = aid + 1
    farfield.switchAnchor(aid, false, { cx = 0, cy = 0 }, 's' .. aid, a1)
    step(5)
    return aid, 's' .. aid
  end
  local function rebase(from, session)
    farfield.transform(a1:transformTo(a2), a2)
    farfield.switchAnchor(from + 500, true, { cx = 0, cy = 0 }, session, a2)
    return from + 500
  end
  local function done(id) farfield.onDone({ type = 'far_done', anchorId = id }); step(20) end

  -- a piece replaced by a global tile: the tile is revealed, the piece goes with the old tiles
  local id, ses = fresh()
  piece(id, 'p1'); swap(id, { 'p1' }, {}); step()
  local p1 = farfield._tile('p1')
  T.check(drawn(p1), 'the piece is drawn')
  global(a1, id, 1); swap(id, { key(1) }, { 'p1' })
  local id2 = rebase(id, ses)
  T.check(drawn(p1), 'piece to global: the piece stays drawn over the rebase')
  step()
  T.check(drawn(farfield._tile(key(1))), 'piece to global: the carried swap reveals the global tile')
  done(id2)
  T.check(not drawn(p1), 'and the piece goes at the new far_done (no orphan holds the old tiles)')

  -- a global tile replaced by a piece: its cover is lost with the old anchor, so it stays drawn until the new far_done
  id, ses = fresh()
  global(a1, id, 1); swap(id, { key(1) }, {}); step()
  local g1 = farfield._tile(key(1))
  piece(id, 'p2'); swap(id, { 'p2' }, { key(1) })
  id2 = rebase(id, ses)
  step()
  T.check(drawn(g1) and farfield._tile(key(1)) == nil, 'global to piece: still drawn, an old tile now')
  T.check(#farfield.heldAnchors() == 0, 'it holds no anchor')
  piece(id2, 'p2n'); swap(id2, { 'p2n' }, {})
  T.check(drawn(g1), 'until the new anchor has its tiles')
  done(id2)
  T.check(not drawn(g1) and drawn(farfield._tile('p2n')), 'then it goes: never a second ground for good')

  -- the same at a teleport: gone at once with everything local
  id, ses = fresh()
  global(a1, id, 1); swap(id, { key(1) }, {}); step()
  g1 = farfield._tile(key(1))
  piece(id, 'p2'); swap(id, { 'p2' }, { key(1) })
  farfield.switchAnchor(id + 500, false, { cx = 0, cy = 0 }, ses, a3)
  step(5)
  T.check(not drawn(g1) and farfield._tile(key(1)) == nil, 'global to piece at a teleport: gone')

  -- a chain m1 -> m2 -> piece: m2 is never shown, m1 stays drawn until the new far_done
  id, ses = fresh()
  global(a1, id, 1); swap(id, { key(1) }, {}); step()
  g1 = farfield._tile(key(1))
  global(a1, id, 2); swap(id, { key(2) }, { key(1) })
  local m2 = farfield._pending(key(2))
  piece(id, 'p3'); swap(id, { 'p3' }, { key(2) })
  id2 = rebase(id, ses)
  step()
  T.check(drawn(g1) and m2.doomed and farfield._tile(key(2)) == nil and farfield._pending(key(2)) == nil,
    'a chain into a piece: the first tile still drawn, the middle one never')
  done(id2)
  T.check(not drawn(g1), 'and gone at the new far_done')

  -- global tiles only: the old one goes when the new one shows, and a tile swapped back in later stays
  id, ses = fresh()
  global(a1, id, 1); swap(id, { key(1) }, {}); step()
  g1 = farfield._tile(key(1))
  global(a1, id, 2); swap(id, { key(2) }, { key(1) })
  rebase(id, ses)
  T.check(drawn(g1), 'global to global: the old tile drawn until the new one is in')
  step()
  T.check(not drawn(g1) and drawn(farfield._tile(key(2))), 'then swapped')
end

T.done('farglobal')
