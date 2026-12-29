-- nice -n 19 luajit mod/tests/test_rimskirt_fixture.lua
-- rimskirt.planSide on synthetic .ter fixtures (tq566, TEAL-FIX-PLAN-v3 tests): all four sides generated, heights match
-- the edge lines, curtains drop to zBase - 8, corners owned by S / N, the clamps [1, N-1] / [1, N-2], and hole collapse
-- (one isolated hole per side collapses exactly that square and its curtain), for N = 512 / 1024 / 2048 and sq 1 / 2.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local C = dofile(dir .. '/rimtest_common.lua')
local ffi = require('ffi')
local R = require('beamngEarth/rimskirt')
C.installFS()

local MAXH = 2048
local function q(i, j) return 1000 + 7 * i + 13 * j end   -- u16 heights (max 41000 at N = 2048)

T.check(R.DROP == 8 and R.INSET == 0.01 and R.HOLE == 255, 'constants')

-- clamps, for every N and every slot of every side: the sources stay inside the real lines
for _, N in ipairs({ 512, 1024, 2048 }) do
  T.check(R.clampH(-5, N) == 1 and R.clampH(N + 5, N) == N - 1 and R.clampH(N - 1, N) == N - 1 and R.clampH(1, N) == 1,
    'clampH [1, N-1] N=' .. N)
  T.check(R.clampM(-5, N) == 1 and R.clampM(N + 5, N) == N - 2 and R.clampM(N - 2, N) == N - 2 and R.clampM(1, N) == 1,
    'clampM [1, N-2] N=' .. N)
  local bad = 0
  for _, side in ipairs(R.SIDES) do
    for s = 0, N - 1 do
      local a, b, m = R.slotSource(side, s, N)
      if a < 1 or a > N - 1 or b < 1 or b > N - 1 or m < 1 or m > N - 2 then bad = bad + 1 end
    end
  end
  T.check(bad == 0, 'slotSource inside [1,N-1] / [1,N-2] N=' .. N)
end

for _, N in ipairs({ 512, 1024, 2048 }) do
  local nq = R.quadCount(N)
  local nv = 4 * nq
  local pos, nrm = ffi.new('float[?]', 3 * nv), ffi.new('float[?]', 3 * nv)
  local function corner(qi, c) local k = 4 * qi + c; return pos[3 * k], pos[3 * k + 1], pos[3 * k + 2] end
  local function collapsed(qi)
    local x, y, z = corner(qi, 0)
    for c = 1, 3 do
      local x2, y2, z2 = corner(qi, c)
      if x2 ~= x or y2 ~= y or z2 ~= z then return false end
    end
    return true
  end
  local lineOf = {}
  for _, side in ipairs(R.SIDES) do local ax, h, m = R.lines(side, N); lineOf[side] = { ax = ax, h = h, m = m } end
  -- one isolated hole per side, away from corners and each other
  local holeAt = { S = 100, N = 200, W = 300, E = 400 }
  local function mfn(i, j)
    if j == 0 or j == N - 1 or i == 0 or i == N - 1 then return 255 end
    for side, at in pairs(holeAt) do
      local l = lineOf[side]
      if l.ax == 'row' and j == l.m and i == at then return 255 end
      if l.ax == 'col' and i == l.m and j == at then return 255 end
    end
    return 3
  end
  local solid = '/temp/beamngEarth/fix/hm_1_0_0_' .. N .. '.ter'
  local holed = '/temp/beamngEarth/fix/hm_1_1_0_' .. N .. '.ter'
  C.writeTer(solid, N, q, nil)
  C.writeTer(holed, N, q, mfn)
  -- Read the two columns together in chunks, including a non-aligned final chunk.
  local east, heights, materials, seeks = { hq = {}, mat = {} }, {}, {}, 0
  local function counted(path, mode)
    local f = C.vopen(path, mode)
    return { read = function(_, n) return f:read(n) end, close = function() f:close() end,
      seek = function(_, w, offset) seeks = seeks + 1; return f:seek(w, offset) end }
  end
  for j = 0, N - 1, 301 do
    R.readTerLines(holed, N, 'W', counted, j, math.min(j + 301, N), heights, materials, nil, east)
  end
  T.check(seeks == 2 * (N + 1) + math.ceil(N / 301), 'one height and material seek per boundary plus file sizes')
  local westH, westM = R.readTerLines(holed, N, 'W', C.vopen)
  local eastH, eastM = R.readTerLines(holed, N, 'E', C.vopen)
  for j = 0, N - 1 do
    T.check(heights[j] == westH[j] and materials[j] == westM[j] and east.hq[j] == eastH[j]
      and east.mat[j] == eastM[j], 'paired columns match individual reads at row ' .. j)
  end
  for _, sq in ipairs({ 1, 2 }) do
    local far = N * sq - R.INSET
    local scale = MAXH / 65536
    for _, side in ipairs(R.SIDES) do
      local tag = string.format('N=%d sq=%d %s ', N, sq, side)
      local hq, mat = R.readTerLines(solid, N, side, C.vopen)
      local realN, col = R.planSide({ side = side, N = N, sq = sq, maxH = MAXH }, hq, mat, pos, nrm, nil)
      -- full strip: S / N own the corners (all N slots), W / E skip their two padding slots
      local wantReal = (side == 'S' or side == 'N') and N or N - 2
      T.check(realN == wantReal and col == N - wantReal, tag .. 'full strip, none collapsed beyond padding')
      -- the heights of the drawn squares match the edge line (independent of slotSource): S row 1, N row N-2 ...
      local l = lineOf[side]
      T.check(l.h == ({ S = 1, W = 1, N = N - 1, E = N - 1 })[side], tag .. 'height line index')
      local function hAt(v) -- fixture height at line position v
        if side == 'S' then return q(v, 1) elseif side == 'N' then return q(v, N - 1)
        elseif side == 'W' then return q(1, v) else return q(N - 1, v) end
      end
      local hbad, cbad, nbad = 0, 0, 0
      for s = 0, N - 1 do
        local qh, qc = R.quadIndex(s, 0, N), R.quadIndex(s, 1, N)
        if not collapsed(qh) then
          -- the inner-edge corners carry the heights at (clamped) vertex s and s + 1
          local ia, ib = math.max(1, math.min(N - 1, s)), math.max(1, math.min(N - 1, s + 1))
          local _, _, za = corner(qh, (side == 'S') and 3 or (side == 'N') and 0 or (side == 'W') and 1 or 0)
          local _, _, zb = corner(qh, (side == 'S') and 2 or (side == 'N') and 1 or (side == 'W') and 2 or 3)
          if math.abs(za - hAt(ia) * scale) > 2e-3 or math.abs(zb - hAt(ib) * scale) > 2e-3 then hbad = hbad + 1 end
          -- the curtain drops to zBase - 8 (z is relative to zBase) and its top meets the strip's outer edge
          local lowN = 0
          for c = 0, 3 do
            local _, _, z = corner(qc, c)
            if z == -R.DROP then lowN = lowN + 1 elseif z < -R.DROP or z < 0 then cbad = cbad + 1 end
          end
          if lowN ~= 2 then cbad = cbad + 1 end
        end
      end
      T.check(hbad == 0, tag .. 'heights match the edge line (' .. hbad .. ' bad)')
      T.check(cbad == 0, tag .. 'curtain bottom exactly zBase-8, two corners down')
      -- outer edge inside the block edge
      local ox, oy = corner(R.quadIndex(7, 0, N), 0)
      if side == 'S' then T.near(select(2, corner(R.quadIndex(7, 0, N), 0)), R.INSET, 1e-6, tag .. 'outer y at inset')
      elseif side == 'W' then T.near(ox, R.INSET, 1e-6, tag .. 'outer x at inset')
      elseif side == 'N' then T.near(select(2, corner(R.quadIndex(7, 0, N), 3)), far, 1e-3 * sq, tag .. 'outer y far')
      else T.near(select(1, corner(R.quadIndex(7, 0, N), 1)), far, 1e-3 * sq, tag .. 'outer x far') end
      -- corners: S / N draw slots 0 and N-1 (with returns); W / E have them collapsed
      for _, s in ipairs({ 0, N - 1 }) do
        local own = (side == 'S' or side == 'N')
        T.check(collapsed(R.quadIndex(s, 0, N)) == not own, tag .. 'corner slot ' .. s .. (own and ' drawn' or ' collapsed'))
        T.check(collapsed(R.quadIndex(s, 2, N)) == not own, tag .. 'corner return ' .. s .. (own and ' drawn' or ' collapsed'))
      end

      -- hole collapse: exactly that slot's h + c collapse, neighbours intact, counts change by one
      hq, mat = R.readTerLines(holed, N, side, C.vopen)
      local realH, colH = R.planSide({ side = side, N = N, sq = sq, maxH = MAXH }, hq, mat, pos, nrm, nil)
      local at = holeAt[side]
      T.check(realH == wantReal - 1 and colH == N - wantReal + 1, tag .. 'one hole: one extra collapsed square')
      T.check(collapsed(R.quadIndex(at, 0, N)) and collapsed(R.quadIndex(at, 1, N)), tag .. 'hole slot and curtain collapsed')
      T.check(not collapsed(R.quadIndex(at - 1, 0, N)) and not collapsed(R.quadIndex(at + 1, 0, N))
        and not collapsed(R.quadIndex(at - 1, 1, N)) and not collapsed(R.quadIndex(at + 1, 1, N)), tag .. 'neighbours intact')
      local others = 0
      for s = 1, N - 2 do
        if s ~= at and collapsed(R.quadIndex(s, 0, N)) then others = others + 1 end
      end
      T.check(others == 0, tag .. 'no other square collapsed')
    end
  end
end
C.cleanup()
T.done('test_rimskirt_fixture')
