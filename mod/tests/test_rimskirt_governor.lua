-- nice -n 19 luajit mod/tests/test_rimskirt_governor.lua
-- The rim against the REAL governor (beamngEarth/governor.lua) with every other queue empty (tq566 P1-2). core feeds
-- gov:beginFrame(<other queues> or M._rimPending); the rim's step is admitted with Gov:try('rim') and charged once.
--  * negative control: demand false (the pre-fix expression) -> the governor never grants a budget: the rim never builds;
--  * flag OFF / nothing pending: step does no work, charges nothing, asks nothing;
--  * pending: sides complete in a bounded number of frames, one 'rim' charge per frame at most.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local C = dofile(dir .. '/rimtest_common.lua')
local S = dofile(dir .. '/stubs.lua')
local J = dofile(dir .. '/minijson.lua')
local governor = require('beamngEarth/governor')
local R = require('beamngEarth/rimskirt')
C.installFS()

-- The plan gives 'rim' a 4 ms prior in governor.lua (PRIOR). Without one, maxUnit() counts the kind as 0 ms (est nil)
-- while try() assumes 1 ms, so the token bucket is capped at 0 and the rim is never admitted. Assert it; then inject the
-- plan's value if it is still missing so the rest of the file tests the rim's behaviour, not that gap.
T.check(governor.PRIOR.rim ~= nil, "governor.PRIOR has a 'rim' kind (plan: 4 ms prior)")
governor.PRIOR.rim = governor.PRIOR.rim or 4.0

local N = 512
local TS = '/temp/beamngEarth/sess1/block_0_0.ter'
C.writeTer(TS, N, function(i, j) return 2000 + i + j end)
R.init({ isRenderEnabled = function() return true end, inViewFrame = function() return false end,
  open = C.vopen, templateDir = C.TPL_DIR, readFile = C.readReal, readJson = function(p) return J.decode(C.readReal(p)) end })
local INFO = { terPath = TS, N = N, sq = 2, x0 = -512, y0 = -512, zBase = -20, maxH = 2048, session = 's1', aid = 1 }

local now = 0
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
  T.check(not R._rimPending and R.state().cur.queued == 0, 'all sides built within 400 frames (took ' .. frames .. ')')
  T.check(built == 4 and #S.liveOf('TSStatic') == 4, 'four sides built, four TSStatics')
  T.check(#g.charges == 4, 'charged once per side as rim (' .. #g.charges .. ')')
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
  T.check(#g.charges == 4, 'reinstall: four rim charges')
end

R.clear(true)
C.cleanup()
T.done('test_rimskirt_governor')
