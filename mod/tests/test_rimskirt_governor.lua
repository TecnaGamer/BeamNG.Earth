-- nice -n 19 luajit mod/tests/test_rimskirt_governor.lua
-- The rim against the REAL governor (beamngEarth/governor.lua) with every other queue empty (tq566 P1-2). core feeds
-- gov:beginFrame(<other queues> or M._rimPending); the rim's step is admitted with Gov:try('rim') and charged once.
--  * negative control: demand false (the pre-fix expression) -> the governor never grants a budget: the rim never builds;
--  * flag OFF / nothing pending: step does no work, charges nothing, asks nothing;
--  * pending: sides complete in a bounded number of frames, one 'rim' charge per frame at most, one charge per unit
--    (R.templateUnits + R.sideUnits: a side is several units since the tq566 split);
--  * modeled unit costs (the in-game rates of tq566 s5, N = 1024: column read 4.37 ms / 1024 rows, row read 0.09 ms,
--    plan 3.27 ms / 1024 slots, bounds ~1 ms a pass of 8200 vertices, parts 0.3 ms, write p95 1.9 ms, register 2 ms
--    assumed; the template's .cdae read 2, sidecar read 1, decode 3 ms assumed: their one unit measured p95 6.4 ms in
--    game, 2026-12-17): at N = 1024 and 2048 every charged unit stays <= 4.5 ms, while one whole column side, the old
--    one-unit template load or the old write + register unit would cost more (negative controls); write and register
--    are separate units, one each per side.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local C = dofile(dir .. '/rimtest_common.lua')
local S = dofile(dir .. '/stubs.lua')
local J = dofile(dir .. '/minijson.lua')
local governor = require('beamngEarth/governor')
local R = require('beamngEarth/rimskirt')
C.installFS()

-- The plan gives 'rim' a prior in governor.lua (PRIOR; 3 ms since the in-game unit timings, 2026-12-17). Without one,
-- maxUnit() counts the kind as 0 ms (est nil)
-- while try() assumes 1 ms, so the token bucket is capped at 0 and the rim is never admitted. Assert it; then inject the
-- plan's value if it is still missing so the rest of the file tests the rim's behaviour, not that gap.
T.check(governor.PRIOR.rim ~= nil, "governor.PRIOR has a 'rim' kind")
governor.PRIOR.rim = governor.PRIOR.rim or 3.0

local N = 512
local TS = '/temp/beamngEarth/s1/hm_1_0_0_1.ter'
C.writeTer(TS, N, function(i, j) return 2000 + i + j end)
local now = 0
R.init({ isRenderEnabled = function() return true end, inViewFrame = function() return false end,
  now = function() return now end, open = C.vopen, templateDir = C.TPL_DIR, readFile = C.readReal, decodeJson = J.decode })
local INFO = { terPath = TS, N = N, sq = 2, x0 = -512, y0 = -512, zBase = -20, maxH = 2048, session = 's1', aid = 1 }

-- one core frame: beginFrame(demand) then at most the rim's step; returns the governor's try / charge counts for 'rim'
local function newGov()
  local g = governor.new({ clock = function() return now end })
  g.tries, g.charges, g.chargedMs = 0, {}, 0
  local try, charge = g.try, g.charge
  g.try = function(self, kind, lane) if kind == 'rim' then self.tries = self.tries + 1 end; return try(self, kind, lane) end
  g.charge = function(self, kind, ms, lane)
    if kind == 'rim' then self.charges[#self.charges + 1] = self.frame end
    return charge(self, kind, ms, lane)
  end
  return g
end
local function frame(g, demand)
  now = now + 11.5
  g:beginFrame(demand)
  return R.step(g)
end

-- flag OFF / idle: demand is false (nothing pending), 300 frames: no try, no charge, no build, the bucket stays empty
do
  local g = newGov()
  for _ = 1, 300 do T.check(frame(g, R._rimPending) == false, 'idle frame builds nothing') end
  T.check(g.tries == 0 and #g.charges == 0 and #S.liveOf('TSStatic') == 0, 'flag off / idle: no work, no try, no charge')
  T.check(g.tokens == 0, 'idle governor accrues no budget')
end

-- negative control: a rim is pending but the demand the governor sees is false (core's pre-fix expression): the
-- governor never grants a budget, so the rim starves. (This is exactly the bug P1-2 fixes.)
do
  R.onInstall(INFO)
  T.check(R._rimPending, 'rim pending')
  local g = newGov()
  local built = 0
  for _ = 1, 400 do if frame(g, false) then built = built + 1 end end
  T.check(built == 0 and #g.charges == 0 and #S.liveOf('TSStatic') == 0, 'demand false: starved, nothing built, nothing charged')
  T.check(g.tries >= 1, 'the rim did ask (and was refused)')
  T.check(R.state().cur.queued == 4, 'all four sides still queued')
end

-- pending: demand = M._rimPending (core's fixed expression): completes in a bounded number of frames; one charge a frame
do
  local g = newGov()
  local frames, built, perFrame = 0, 0, {}
  while R._rimPending and frames < 400 do
    frames = frames + 1
    local before = #g.charges
    if frame(g, R._rimPending) then built = built + 1 end
    perFrame[#perFrame + 1] = #g.charges - before
  end
  local units = R.templateUnits(N)
  for _, side in ipairs(R.SIDES) do units = units + R.sideUnits(N, side) end
  T.check(not R._rimPending and R.state().cur.queued == 0, 'all sides built within 400 frames (took ' .. frames .. ')')
  T.check(built == units and #S.liveOf('TSStatic') == 4, 'four sides built in ' .. built .. ' units, four TSStatics')
  T.check(#g.charges == units, 'charged once per unit as rim (' .. #g.charges .. ' of ' .. units .. ')')
  local mx = 0
  for _, n in ipairs(perFrame) do if n > mx then mx = n end end
  T.check(mx == 1, 'at most one rim charge in a frame')
  T.check(g.est.rim ~= nil, 'the governor learned a rim estimate')
  -- once done, the demand drops back and nothing more is charged
  local c0 = #g.charges
  for _ = 1, 50 do frame(g, R._rimPending) end
  T.check(#g.charges == c0, 'no charge after the rim is complete')
  -- the retired-delete unit is charged under its own kind, not 'rim'
end

-- a second install while shown: sides + the delete unit all complete under the same demand, no stall
do
  R.onInstall(INFO)
  local g = newGov()
  local frames = 0
  while R._rimPending and frames < 400 do frames = frames + 1; frame(g, R._rimPending) end
  T.check(not R._rimPending and R.state().retired == 0 and #S.liveOf('TSStatic') == 4, 'reinstall completes, retired deleted (' .. frames .. ' frames)')
  -- same terrain content: every side is an equal-content reuse (no write), one unit each; the delete unit is its own kind
  T.check(#g.charges == 4 and R.state().reused == 4, 'reinstall: four rim charges, all reused, template kept (' .. #g.charges .. ')')
end

-- modeled unit costs: the module's pure parts wrapped to advance the shared clock by the in-game rates (tq566 s5)
do
  local orig = {}
  for _, k in ipairs({ 'readTerLines', 'planSide', '_lohi', '_radius2', 'patchParts', '_replace', '_tplVerts',
    '_tplColors', '_tplNorms', 'palette', 'sideColour' }) do orig[k] = R[k] end
  local realCreate = createObject
  -- (check: a template vertex of one tplCheck pass, modeled at twice a bounds vertex (three float reads or four byte
  -- reads and compares); palette: its 256 ids resolved, desaturated, packed and keyed, in the last read unit; mean:
  -- the side's far colour in its first plan unit, +0.05 ms offline)
  local RATE = { row = 0.09, colRow = 4.37 / 1024, slot = (3.27 + 0.34) / 1024,  -- (+ colour: <= 0.17 ms / 512 slots, luajit -joff)
    vert = 1.0 / 8200, parts = 0.3, write = 1.9,
    register = 2.0, cdae = 2.0, json = 1.0, decode = 3.0,
    check = 2.0 / 8200, palette = 0.1, mean = 0.1 }
  R.init({ isRenderEnabled = function() return true end, inViewFrame = function() return false end,
    now = function() return now end, open = C.vopen, templateDir = C.TPL_DIR,
    readFile = function(p) now = now + (p:find('%.json$') and RATE.json or RATE.cdae); return C.readReal(p) end,
    decodeJson = function(t) now = now + RATE.decode; return J.decode(t) end })
  R.readTerLines = function(path, n, side, open, j0, j1, hq, mat, names, east)
    local a, b = orig.readTerLines(path, n, side, open, j0, j1, hq, mat, names, east)
    now = now + (R.lines(side, n) == 'row' and RATE.row or ((j1 or n) - (j0 or 0)) * RATE.colRow)
    return a, b
  end
  R.planSide = function(p, hq, mat, pos, nrm, vmap, s0, s1)
    now = now + ((s1 or p.N) - (s0 or 0)) * RATE.slot
    return orig.planSide(p, hq, mat, pos, nrm, vmap, s0, s1)
  end
  R._lohi = function(pos, k0, k1, lo, hi) now = now + (k1 - k0) * RATE.vert; return orig._lohi(pos, k0, k1, lo, hi) end
  R._radius2 = function(pos, k0, k1, c, mr) now = now + (k1 - k0) * RATE.vert; return orig._radius2(pos, k0, k1, c, mr) end
  R.patchParts = function(...) now = now + RATE.parts; return orig.patchParts(...) end
  R._replace = function(...) now = now + RATE.write; return orig._replace(...) end
  for _, k in ipairs({ '_tplVerts', '_tplColors', '_tplNorms' }) do
    R[k] = function(v, k0, k1) now = now + (k1 - k0) * RATE.check; return orig[k](v, k0, k1) end
  end
  local nPal, nMean = 0, 0
  R.palette = function(names) now = now + RATE.palette; nPal = nPal + 1; return orig.palette(names) end
  R.sideColour = function(...) now = now + RATE.mean; nMean = nMean + 1; return orig.sideColour(...) end
  createObject = function(cls, ...)
    if cls == 'TSStatic' then now = now + RATE.register end
    return realCreate(cls, ...)
  end
  for _, n in ipairs({ 1024, 2048 }) do
    R.clear(true)
    local ter = '/temp/beamngEarth/s1/hm_1_0_0_' .. n .. '.ter'
    C.writeTer(ter, n, function(i, j) return 2000 + ((i * 7 + j * 3) % 900) end)
    local info = { terPath = ter, N = n, sq = 1, x0 = -n / 2, y0 = -n / 2, zBase = -20, maxH = 2048, session = 's1', aid = 1 }
    local g = newGov()
    local ms = {}
    local charge = g.charge
    g.charge = function(self, kind, v, lane)
      if kind == 'rim' then ms[#ms + 1] = { v = v, unit = R.state().lastUnit, side = R.state().cur and R.state().cur.building } end
      return charge(self, kind, v, lane)
    end
    -- the whole-side negative control: one column side at the old one-unit granularity
    local wholeE = RATE.colRow * n + RATE.slot * n + 2 * (4 * R.quadCount(n)) * RATE.vert + RATE.parts + RATE.write
      + RATE.register
    R.onInstall(info)
    nPal, nMean = 0, 0
    local frames = 0
    while R._rimPending and frames < 3000 do frames = frames + 1; frame(g, R._rimPending) end
    local units, mx, mxUnit = R.templateUnits(n), 0, ''
    for _, side in ipairs(R.SIDES) do units = units + R.sideUnits(n, side) end
    for _, c in ipairs(ms) do if c.v > mx then mx, mxUnit = c.v, c.unit end end
    T.check(not R._rimPending and #S.liveOf('TSStatic') == 4, n .. ': built under the real governor (' .. frames .. ' frames)')
    T.check(#ms == units, n .. ': one charge per unit (' .. #ms .. ' of ' .. units .. ')')
    T.check(mx <= 4.5, string.format('%d: every modeled unit <= 4.5 ms (max %.2f, %s)', n, mx, tostring(mxUnit)))
    T.check(wholeE > 4.5, string.format('%d: negative control, one whole column side modeled %.1f ms', n, wholeE))
    T.check(RATE.cdae + RATE.json + RATE.decode > 4.5 and RATE.write + RATE.register > 3.0,
      'negative controls: the old template unit and the old write + register unit modeled over budget')
    local per = {}
    for _, c in ipairs(ms) do per[c.unit] = (per[c.unit] or 0) + 1 end
    T.check(per.write == 4 and per.register == 4, n .. ': write and register separate units, 4 each ('
      .. tostring(per.write) .. ', ' .. tostring(per.register) .. ')')
    T.check(per.tpl == 1 and per.tplJson == 1 and per.tplDecode == 1 and per.tplHead == 1
      and per.tplCheck == 3 * math.ceil(4 * R.quadCount(n) / R.CHECK_VERTS), n .. ': template units split (verts, colors, norms)')
    T.check(g.est.rim and g.est.rim <= 4.5, string.format('%d: learned rim estimate %.2f ms', n, g.est.rim or -1))
    -- the colour work is in the model: every template check unit costs its vertices, the palette and the side mean
    -- once a side, each inside a charged unit
    local nvN, minCheck, sumCheck = 4 * R.quadCount(n), math.huge, 0
    for _, c in ipairs(ms) do
      if c.unit == 'tplCheck' then minCheck, sumCheck = math.min(minCheck, c.v), sumCheck + c.v end
    end
    T.check(minCheck >= math.floor(nvN / (per.tplCheck / 3)) * RATE.check - 1e-9
      and sumCheck >= 3 * nvN * RATE.check - 1e-6, string.format('%d: template check units carry their modeled cost '
      .. '(min %.3f, sum %.2f ms)', n, minCheck, sumCheck))
    T.check(nPal == 4 and nMean == 4, n .. ': palette and side mean modeled once a side (' .. nPal .. ', ' .. nMean .. ')')
    print(string.format('modeled N=%d: %d units, max %.2f ms (%s), whole E side %.1f ms, est %.2f, %d frames', n, #ms,
      mx, tostring(mxUnit), wholeE, g.est.rim or -1, frames))
  end
  for k, f in pairs(orig) do R[k] = f end
  createObject = realCreate
end

R.clear(true)
C.cleanup()
T.done('test_rimskirt_governor')
