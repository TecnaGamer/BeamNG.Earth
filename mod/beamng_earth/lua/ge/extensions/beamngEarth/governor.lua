-- Main-thread frame governor (docs/V1_2_DESIGN.md 5.4). Pure Lua, runs under plain luajit.
--
-- Why: the engine drives physics from a smoothed dt (clamp, median of 3, slow EMA; design 5.1).
-- One isolated slow frame is rejected by the median (a hitch, its time is never simulated); runs of
-- slow frames, or H,L,H,L patterns, pass the median and drag the EMA, so the sim runs slow and then
-- fast ("time warp"). The v1.1 pattern - a 60 ms terrain commit followed by 23-74 tile imports about
-- 25 ms apart - did exactly that. So:
--  * streaming (tile imports, reveals, deletes) gets a SMALL, SMOOTH per-frame budget b that ramps
--    towards bT (default 2 ms) at +0.05 ms/frame while there is work and back down at -0.05 ms/frame
--    when idle. A token bucket (tokens += b per frame) decides which units run: a unit runs only
--    when tokens >= its estimated cost, and a frame never plans more than b + maxUnit. There is no
--    "at least one unit per frame" rule: an expensive unit waits until enough tokens accumulated.
--    After its first unit a frame also never plans past the far cap (FAR_CAP_MS): b + maxUnit
--    is no cap once one slow unit has dragged its kind's estimate up, because maxUnit grows with it
--    (see try; PR #1128 by SwimmingRemy).
--  * heavy operations (terrain commit, rebase phase 2, teleport) are isolated: once one is
--    requested, b ramps down at -0.1 ms/frame; the slot is granted only when b == 0, no unit ran in
--    the 2 frames before, and those 2 frames were calm (<= base + 1.5 ms); then 2 quiet frames
--    follow (no streaming) and b ramps up from 0 again. So no tile import ever runs within 2 frames
--    of a heavy frame, and the heavy frame stays a single isolated spike the dt filter rejects.
--  * loading mode (after a teleport, or below 1 m/s for over 3 s): bT = 8 ms, ramped faster; a warp
--    is invisible there and it speeds up the initial fill.
-- Clock: the wall time between beginFrame() calls (hptimer, not the smoothed dtReal). base = median
-- of the last 64 non-heavy frames.
-- Unit cost estimates are an EMA per unit kind of the measured cost. (Design 5.4 also scales them by
-- triangle count; every far tile of a session has the same grid, so one estimate per kind suffices.
-- 64-cell tiles (docs/V1_4_SPEC.md 3.1 M1, FORMAT 4) carry their texture size, and the kind is
-- cdaeTex128/256/512 by that size: texKind.)

local stopwatch = require('beamngEarth/stopwatch')

local M = {}

-- Slow frames (the BeamMP session's test 'perf' and the dev tools): a frame of at least SLOW_MS wall time is kept in
-- M.slow (the latest SLOW_KEEP) with the units charged in it ("kind:ms ...") and whether a heavy op ran in it; none
-- of ours (no units, not heavy) points at the engine itself.
M.SLOW_MS, M.SLOW_KEEP = 150, 40
M.slow = {}

local max, min, huge = math.max, math.min, math.huge

M.DEFAULT_TARGET_MS = 2.0
M.MIN_TARGET_MS, M.MAX_TARGET_MS = 1.0, 4.0
M.LOADING_TARGET_MS = 8.0
M.RAMP_UP = 0.05           -- ms per frame while there is work
M.RAMP_UP_LOADING = 0.25   -- ms per frame in loading mode
M.RAMP_DOWN_IDLE = 0.05    -- ms per frame without work
M.RAMP_DOWN_HEAVY = 0.1    -- ms per frame while a heavy op waits
M.BASE_FRAMES = 64         -- base = median of this many non-heavy frames
M.CALM_MARGIN_MS = 1.5     -- a calm frame is <= base + this
M.QUIET_BEFORE = 2         -- frames without streaming before a heavy op
M.QUIET_AFTER = 2          -- frames without streaming after it
M.CALM_TIMEOUT = 60        -- frames a granted-but-not-calm heavy op waits at most (b == 0 already)
M.EST_ALPHA = 0.2          -- cost EMA gain
-- The engine's own deferred work for what streaming made (2026-10-15, 100 mph drives: new tiles' shapes, materials and
-- textures cost the NEXT frame's engine "Ticking" 50-250 ms, which no unit's measured Lua cost included, so the bucket
-- kept importing at full rate and every frame ran 100+ ms): each frame's engine tick beyond ENGINE_FREE_MS is a debt on
-- the bucket (chargeEngine), at most ENGINE_MAX_DEBT_MS, so imports wait until the budget has paid for it.
M.ENGINE_FREE_MS = 2.0
M.ENGINE_MAX_DEBT_MS = 50.0
-- The far cap (PR #1128 by SwimmingRemy): after its first unit a frame plans at most this many ms of units. The plan
-- line b + maxUnit assumed units stay small; one unit that runs far over its estimate (a cold shape load can take most
-- of a second: the governor charges a unit after it ran) lifts its kind's EMA, and maxUnit with it, so both the token
-- cap (2 * maxUnit) and the planned frame (b + maxUnit) grow to its size - the banked tokens then ran 100+ ms of smaller
-- units in single frames while the estimate decayed back (a Napa session, 2026-11-10: repeated 104-356 ms hitches with
-- far tiles queued, after an 888 ms far-field frame). The first unit of a frame is exempt (the tokens pace it already):
-- a genuinely big unit runs alone, one isolated spike the dt filter rejects (design 5.1), not followed by burst frames.
-- With every estimate near its prior b + maxUnit (6-16 ms) binds first and nothing changes.
-- Rollback switch: 0 (or nil) turns it off - core.lua hands this to Gov:setFarCap every frame, so setting it from the
-- console (require('beamngEarth/governor').FAR_CAP_MS = 0) takes effect at once; trees.lua's stop rule follows it too.
M.FAR_CAP_MS = 20.0
-- Frame cap, engine share, loading cover and lanes (2026-11-13, the expo O work: a cached place's far field was back
-- on the server 4-8 s after a teleport and complete in game only 8-15 s later, the roads taking the 8 ms budget first
-- and the far tiles paced behind them at a few a frame while the screen was the loading cover anyway):
--  * the engine's share of a unit (ENGINE SHARE): what the frame took beyond its streaming-free base, its units' Lua
--    and the mod's other noted work (noteOther: net, trees) is the engine's work for what those units made (a new
--    shape's material instancing, its first draw and shadow pass, the static collision's tick); split over the frame's
--    units it is learned per kind (def, an EMA like est), and a unit's planned cost is est + def. Base is the frame
--    without our streaming (wall - units' Lua - their engine share), so it never grows with the budget.
--  * the frame cap: past its first unit a frame plans streaming only while base + spent + the next unit's planned
--    cost (+ the other work noted) stays under FRAME_CAP_MS (33: 30 fps while driving) - in the cover COVER_FRAME_MS.
--  * the loading cover (setCover: core's M._loadCover, the player standing after a teleport behind the loading line):
--    the budget is what the cover frame leaves (COVER_FRAME_MS - base, at most COVER_TARGET_MS) from the first frame,
--    the tokens fresh each frame (no ramp, no debt: the cap guards the frame), heavy ops granted at once.
--  * lanes: try(kind, 'near' | 'mid' | 'far'). While far tiles wait (farWait, set by core each frame) the 'mid' units
--    (road and building meshes beyond NEAR of the car, far buildings) take at most (1 - FAR_SHARE) of what the two
--    lanes spent lately (laneUse, decayed LANE_DECAY a frame): the meshes round the car first, then the distant land
--    and the rest of the town side by side instead of the land after every building of the place.
M.FRAME_CAP_MS = 33.0
M.COVER_FRAME_MS = 42.0
M.COVER_TARGET_MS = 30.0
M.DEF_ALPHA = 0.1          -- engine share EMA gain (per frame that ran units of the kind)
M.DEF_MAX_MS = 40.0        -- a frame's excess counted at most this (a GC or a tree commit in the same frame)
M.FAR_SHARE = 0.5
M.LANE_DECAY = 0.97
M.LANE_GRACE_MS = 4.0      -- ... a mid lane this far ahead of its share still runs (a lone unit, no ping-pong)
-- Prior cost estimates (ms) per unit kind: in-game P5/P6 (2026-10-10): a 2k-tri .cdae first load
-- 3.4 ms (8k-tri 1.5 ms; v1.2 drive EMA 1.93), a 2k-tri .dae 7.5-25 ms; unhide is free; setPosition
-- ~0.006 ms (p6). v1.3 satellite imagery (lead probe p_sat.lua): a Lua-created per-tile Material
-- 0.13-0.46 ms ('material'), a .cdae tile spawn including its own texture 2.5-3.5 ms ('cdaeTex');
-- deleting such a Material (frees its texture) is not measured yet ('matDelete', a guess).
-- 64-cell textured tiles (M1, far_tile.tex): cdaeTex scaled by texture area until probe P8 measures
-- them (128 px 0.25x, 256 px 1x, 512 px 4x); 'cdaeTex' stays the kind of FORMAT 3 tiles.
-- (One line: server/tests/modsim.py lua_consts reads flat tables line by line.)
-- cdaeTex256 / cdaeTex512: the in-game P8 EMA for 64-cell tiles (2026-10-10, ~300 objects, Baltimore:
-- 4.03 / 4.21 ms; the texture size barely matters next to the 348 KB shape); cdaeTex128 not measured
-- (scaled from 256 by the shape's share, ~3.9).
-- 'retex' (far_retex: a material's colorMap switched, flush + reload, the new texture loaded) is not
-- measured yet: a guess between a material (0.3) and a textured import (4).
-- 'rim' (rimskirt.lua: one unit of a terrain rim skirt side: a template part, a .ter read part, a plan part, a bounds
-- pass, the write, or the TSStatic register; tq566 split, since one whole side measured p95 18.7 ms in game): 3.0 from
-- the split units timed in game (rimcheck s5, 2026-12-17): per-unit charged p95 2.72 ms, learned est 1.27 ms; the spike
-- classes (write + register max 27 ms, template read + decode p95 6.4 / max 12.6, W/E column read max 12.7) split since.
-- 'roadChunk' (roads.lua: one DecalRoad of <= 100 nodes, insertNodeNoRegen + regenerate) ~0.45 ms in
-- probe P3; 'roadDelete' 0.02-0.04 ms (P3); 'roadWalk' (a road tile's sidewalk TSStatic, a .cdae like a far tile) ~3 ms, a guess.
-- 'fuel' (gasstations.lua: one station, ~12-30 TSStatics of cached West Coast shapes + its areas) ~3 ms, a guess until
-- probes/fuel_pump.lua is timed in game.
-- 'roadSurf' / 'roadCol' / 'roadDrive' / 'roadFar' (roads.lua walkKind): a road tile's drawn surfaces, its lean collision
-- meshes, its decks and tunnels, the far geotiles' parts, each its own estimate ('roadWalk': the rest, drawn buildings,
-- rails, wires), started at roadWalk's guess.
M.PRIOR = { cdae = 3.0, dae = 8.0, reveal = 0.05, delete = 0.3, cdaeTex = 3.0, material = 0.3, matDelete = 0.2, cdaeTex128 = 3.9, cdaeTex256 = 4.0, cdaeTex512 = 4.2, retex = 1.0, roadChunk = 0.5, roadDelete = 0.05, roadWalk = 3.0, roadSurf = 3.0, roadCol = 3.0, roadDrive = 3.0, roadFar = 3.0, fuel = 3.0, rim = 3.0, hybridTraffic = 0.5, hybridSetup = 1.0 }
-- Due work (setDue / reserve; 2026-11-14, Steam Deck 45 mph drives in Fells Point and Des Moines: the road surface was
-- missing under the car in 23 % of checks with its tile's data in, parts drawn a median 4.3 s after their data; the
-- road meshes waited on the bucket in 98 % of the frames they waited at all - 2 ms a frame, the far tiles' 4 ms units
-- taking every few frames' worth first, an estimate a slow far part had dragged to 8-17 ms - so a 6.5 km drive made
-- ~1.2 meshes a second while ~3 s of their Lua was all the drive's road meshes cost). A caller whose work the car
-- reaches soon says so each frame (setDue): the target is then at least DUE_TARGET_MS, ramped at RAMP_UP_DUE, until
-- it stops saying so (a frame without lapses it). And one whose due unit could not run for tokens reserves its cost
-- (reserve): for the rest of the frame no other kind's unit (but those of RESERVE_FREE_MS or less: reveals, deletes)
-- takes the bucket below it, so the far field's cheaper units no longer starve it. The frame cap and the far cap stand.
M.DUE_TARGET_MS = 6.0
M.RAMP_UP_DUE = 0.25
M.RESERVE_FREE_MS = 0.5
-- An urgent unit (tryUrgent: roads.lua's drawn road and sidewalks under the car) may run short of tokens, but only as
-- the frame's first unit, with at most URGENT_ROOM_MS of the frame's other work (units charged, their engine share, the
-- mod's noted work) before it, and not while the bucket is more than URGENT_DEBT_MS in debt (the engine's own tick
-- after a slow frame, chargeEngine, or the urgent units before it): a busy frame is never made busier, and a run of
-- urgent units is paced by the bucket again once they have overdrawn it.
M.URGENT_ROOM_MS = 4.0
M.URGENT_DEBT_MS = 10.0

-- Unit kind of a textured .cdae import from its far_tile.tex (px): cdaeTex<px> for a size with a
-- prior, else (FORMAT 3 tiles have no tex) 'cdaeTex'.
function M.texKind(px)
  px = tonumber(px)
  if px and px == math.floor(px) then
    local k = 'cdaeTex' .. string.format('%d', px)
    if M.PRIOR[k] then return k end
  end
  return 'cdaeTex'
end

local Gov = {}
Gov.__index = Gov

-- opts: { clock = function() -> ms (monotonic), targetMs = number }
function M.new(opts)
  opts = opts or {}
  local est = {}
  for k, v in pairs(M.PRIOR) do est[k] = v end
  local g = setmetatable({
    clock = opts.clock or stopwatch.clock(),
    target = M.DEFAULT_TARGET_MS,
    loading = false,
    farCap = M.FAR_CAP_MS, -- after a frame's first unit it plans at most this (nil: off, setFarCap)
    b = 0,              -- current streaming budget, ms per frame
    bPrev = 0,          -- b of the previous frame
    tokens = 0,         -- token bucket, ms
    est = est,          -- per kind cost estimate, ms
    used = {},          -- kinds asked for at least once (they define maxUnit)
    hist = {}, histN = 0, -- ring of recent non-heavy frame times
    base = nil,
    frame = 0,
    lastStart = nil,
    w1 = nil, w2 = nil, -- wall durations of the previous two frames
    prevHeavy = false,  -- the frame that just ended was heavy (its time is not part of base)
    frameSpent = 0,     -- ms charged this frame (units + motion)
    frameUnits = 0,     -- units run this frame
    def = {},           -- per kind engine share estimate, ms (ENGINE SHARE above)
    cover = false,      -- the loading cover is up (setCover)
    farWait = false,    -- far tiles wait to be imported (core, each frame: the lanes)
    laneUse = { mid = 0, far = 0 }, -- ms the lanes spent lately (decayed)
    frameLua = 0,       -- this frame's units' + motion's Lua ms (base excludes it)
    frameDef = 0,       -- this frame's units' planned engine share
    frameOther = 0,     -- this frame's other mod work noted (noteOther: in the cap, not in the bucket)
    frameKinds = {},    -- kinds run this frame -> units
    prevLua = 0, prevDef = 0, prevOther = 0, prevUnits = 0, prevKinds = {},
    lastStreamFrame = -huge, -- last frame a unit ran in
    heavyPending = false, heavySince = nil, heavyReqFrame = nil,
    heavyFrame = -huge, -- last frame that ran a heavy op
    quiet = 0,          -- quiet frames still to come after a heavy op
    blocked = false,    -- no units this frame (quiet or heavy)
    stats = { heavy = 0, units = 0, maxFrameSpent = 0 },
    frameLog = {},      -- this frame's charges "kind:ms" (the slow-frame record)
  }, Gov)
  if opts.targetMs then g:setTarget(opts.targetMs) end
  return g
end

function Gov:setTarget(ms)
  ms = tonumber(ms)
  if ms then self.target = max(M.MIN_TARGET_MS, min(M.MAX_TARGET_MS, ms)) end
  return self.target
end

function Gov:setLoading(on) self.loading = on and true or false end

-- The far cap (FAR_CAP_MS): nil or 0 turns it off.
function Gov:setFarCap(ms)
  ms = tonumber(ms)
  self.farCap = (ms and ms > 0) and ms or nil
end

-- The loading cover (see FRAME CAP above): on implies loading.
function Gov:setCover(on) self.cover = on and true or false end

-- The budget the cover leaves a frame: COVER_FRAME_MS less the streaming-free base, between the loading target and
-- COVER_TARGET_MS.
function Gov:coverTarget()
  local room = M.COVER_FRAME_MS - (self.base or (M.COVER_FRAME_MS - M.COVER_TARGET_MS))
  return max(M.LOADING_TARGET_MS, min(M.COVER_TARGET_MS, room))
end

function Gov:targetNow()
  if self.cover then return self:coverTarget() end
  local t = self.loading and M.LOADING_TARGET_MS or self.target
  if self:isDue() then t = max(t, M.DUE_TARGET_MS) end
  return t
end

-- Due work waits (DUE above): said every frame it does (the frame's target follows from the frame before).
function Gov:setDue(on)
  if on then self.dueFrame = self.frame end
end

-- Did a caller say its work is due this frame or the one before?
function Gov:isDue() return self.dueFrame ~= nil and self.frame - self.dueFrame <= 1 end

-- A due unit of this kind waits for tokens: the rest of the frame no other kind's unit takes the bucket below its cost.
function Gov:reserve(kind)
  local c = self:cost(kind)
  if c > (self.reserved or 0) then self.reserved, self.reservedKind = c, kind end
end

-- The frame cap in force (ms of wall time a frame plans streaming up to).
function Gov:frameCap() return self.cover and M.COVER_FRAME_MS or M.FRAME_CAP_MS end

-- A unit's planned cost: its Lua estimate plus its learned engine share.
function Gov:cost(kind) return (self.est[kind] or 1) + (self.def[kind] or 0) end

-- A kind no longer in use (a feature turned off): out of maxUnit, its estimate back to its prior, its engine share
-- forgotten.
function Gov:forget(kind)
  self.used[kind], self.def[kind] = nil, nil
  self.est[kind] = M.PRIOR[kind]
end

-- Largest planned unit cost among the kinds in use.
function Gov:maxUnit()
  local m = 0
  for k in pairs(self.used) do m = max(m, (self.est[k] or 0) + (self.def[k] or 0)) end
  return m
end

local function median(t, n)
  local s = {}
  for i = 1, n do s[i] = t[i] end
  table.sort(s)
  if n % 2 == 1 then return s[(n + 1) / 2] end
  return 0.5 * (s[n / 2] + s[n / 2 + 1])
end

-- The frames' wall times since the last call: mean, max (ms), or nil without a frame; the window starts again (the
-- pose's frameMs / frameMaxMs: the world server's v2 scheduler lowers its CPU share when the game's frames slow down).
function Gov:frameWindow()
  local n = self.winN or 0
  if n == 0 then return nil, nil end
  local mean, mx = self.winSum / n, self.winMax
  self.winSum, self.winN, self.winMax = 0, 0, 0
  return mean, mx
end

-- Call once per frame, first thing in onUpdate. wallMs: duration of the previous frame (nil =
-- measure with the clock). hasWork: streaming work is waiting.
function Gov:beginFrame(hasWork, wallMs)
  local t = self.clock()
  if wallMs == nil then wallMs = self.lastStart and (t - self.lastStart) or nil end
  if wallMs and wallMs >= M.SLOW_MS then
    M.slow[#M.slow + 1] = { ms = math.floor(wallMs + 0.5), units = table.concat(self.frameLog, ' '),
      heavy = self.heavyFrame == self.frame, engineMs = self.lastEngineMs }
    if #M.slow > M.SLOW_KEEP then table.remove(M.slow, 1) end
  end
  self.frameLog = {}
  self.frame = self.frame + 1
  self.lastStart = t
  -- the frame that just ended: its units' engine share learned, base without its streaming (ENGINE SHARE above)
  self.prevLua, self.prevDef, self.prevOther = self.frameLua, self.frameDef, self.frameOther
  self.prevUnits, self.prevKinds = self.frameUnits, self.frameKinds
  self.frameLua, self.frameDef, self.frameOther, self.frameKinds = 0, 0, 0, {}
  if wallMs then
    if not self.prevHeavy then
      if self.prevUnits > 0 and self.base then
        local excess = min(M.DEF_MAX_MS, max(0, wallMs - self.base - self.prevLua - self.prevOther))
        local share = excess / self.prevUnits
        for kind in pairs(self.prevKinds) do
          local d = self.def[kind] or 0
          self.def[kind] = d + M.DEF_ALPHA * (share - d)
        end
      end
      self.histN = self.histN + 1
      self.hist[(self.histN - 1) % M.BASE_FRAMES + 1] = max(0, wallMs - self.prevLua - self.prevDef)
      self.base = median(self.hist, min(self.histN, M.BASE_FRAMES))
    end
    self.w1, self.w2 = wallMs, self.w1
    -- (the pose's frameMs / frameMaxMs: the server's CPU share follows the game's frame time, frameWindow)
    self.winSum, self.winN = (self.winSum or 0) + wallMs, (self.winN or 0) + 1
    self.winMax = max(self.winMax or 0, wallMs)
  end
  self.prevHeavy = false
  self.frameSpent, self.frameUnits = 0, 0
  self.reserved, self.reservedKind = nil, nil
  local decay = M.LANE_DECAY
  self.laneUse.mid, self.laneUse.far = self.laneUse.mid * decay, self.laneUse.far * decay
  -- a heavy request lives as long as the caller repeats it every frame
  if self.heavyPending and self.heavyReqFrame < self.frame - 1 then self.heavyPending = false end

  local target = self:targetNow()
  self.bPrev = self.b
  if self.quiet > 0 then
    self.quiet = self.quiet - 1
    self.b, self.tokens, self.blocked = 0, 0, true
    return
  end
  self.blocked = false
  if self.cover then
    -- the loading cover: the whole budget from the first frame, fresh tokens (the frame cap guards each frame)
    self.b = hasWork and target or 0
    self.tokens = self.b
    return
  end
  if self.b > M.LOADING_TARGET_MS and not self.heavyPending then
    self.b = max(target, self.b - 1.0)       -- (the cover just ended: down to the normal budgets within ~20 frames)
  end
  if self.heavyPending then
    self.b = max(0, self.b - M.RAMP_DOWN_HEAVY)
  elseif hasWork then
    if self.b < target then
      local up = self.loading and M.RAMP_UP_LOADING or M.RAMP_UP
      if self:isDue() then up = max(up, M.RAMP_UP_DUE) end
      self.b = min(target, self.b + up)
    else
      self.b = max(target, self.b - M.RAMP_DOWN_IDLE)
    end
  else
    self.b = max(0, self.b - M.RAMP_DOWN_IDLE)
  end
  self.tokens = min(self.tokens + self.b, 2 * self:maxUnit())     -- (a debt stays: chargeEngine)
  -- no banking while idle or while a heavy op waits: the budget must really go down to zero
  if self.heavyPending or not hasWork then self.tokens = min(self.tokens, self.b) end
end

-- May a unit of this kind run now? (The caller then runs it and calls charge with its cost.)
-- Why units waited (stats.no['<kind>:<reason>'], the refusals counted; snapshot 'no'): the governor's budget (tokens),
-- a reservation, the frame's plan (b + maxUnit), the far cap, the frame cap, the far tiles' lane share, a heavy frame.
-- (2026-11-14: a PC's buildings took ~35 s to replace their stand-ins after a stop, ~1.5 s a mesh; which rule held
-- them was not known.) Only a refused try counts: nothing per frame.
local function no(self, kind, why)
  local t = self.stats.no
  if not t then t = {}; self.stats.no = t end
  local k = kind .. ':' .. why
  t[k] = (t[k] or 0) + 1
  return false
end

function Gov:try(kind, lane)
  self.used[kind] = true
  if self.blocked or self.heavyFrame == self.frame then return no(self, kind, 'heavy') end
  local e = self.est[kind] or 1
  local c = e + (self.def[kind] or 0)
  -- (in the cover the tokens are the frame's budget: a unit bigger than all of it still runs, as its frame's first)
  if self.tokens < c and not (self.cover and self.frameUnits == 0) then return no(self, kind, 'tokens') end
  -- (a due unit's reservation: reserve)
  if self.reserved and kind ~= self.reservedKind and c > M.RESERVE_FREE_MS and self.tokens - c < self.reserved then
    self.stats.reserveYields = (self.stats.reserveYields or 0) + 1
    return no(self, kind, 'reserve')
  end
  if self.frameSpent + self.frameDef + c > self.b + self:maxUnit() then return no(self, kind, 'plan') end
  if self.frameUnits > 0 then
    -- ... and past the first unit never more than the far cap: with every estimate at its prior, b + maxUnit is well
    -- under it and nothing changes; it binds once a slow unit has inflated an estimate (FAR_CAP_MS). In the cover the
    -- frame cap below is the guard.
    if self.farCap and not self.cover and self.frameSpent + e > self.farCap then return no(self, kind, 'farcap') end
    -- the frame cap: base + what this frame spent (units, their engine share, other noted work) + this unit
    if (self.base or 0) + self.frameSpent + self.frameDef + self.frameOther + c > self:frameCap() then
      return no(self, kind, 'framecap')
    end
  end
  -- lanes: a mid unit past its share while far tiles wait gives way (FAR_SHARE)
  if lane == 'mid' and self.farWait
      and self.laneUse.mid - self.laneUse.far * (1 - M.FAR_SHARE) / M.FAR_SHARE > M.LANE_GRACE_MS then
    self.stats.midYields = (self.stats.midYields or 0) + 1
    return no(self, kind, 'lane')
  end
  return true
end

-- May an urgent unit of this kind run now, tokens or not (URGENT_ROOM_MS above)? The caller charges it as any unit.
function Gov:tryUrgent(kind)
  self.used[kind] = true
  if self.blocked or self.heavyFrame == self.frame or self.heavyPending then return false end
  if self.frameUnits > 0 then return false end
  if self.frameSpent + self.frameDef + self.frameOther > M.URGENT_ROOM_MS then return false end
  if self.tokens < -M.URGENT_DEBT_MS then return false end
  return true
end

-- Charge a unit that ran (ms = its measured Lua cost; its kind's learned engine share is charged with it). lane: the
-- one it was tried in (try).
function Gov:charge(kind, ms, lane)
  ms = max(0, ms or 0)
  if ms >= 1 then self.frameLog[#self.frameLog + 1] = kind .. ':' .. math.floor(ms + 0.5) end
  local d = self.def[kind] or 0
  self.tokens = self.tokens - ms - d
  self.frameSpent = self.frameSpent + ms
  self.frameLua = self.frameLua + ms
  self.frameDef = self.frameDef + d
  self.frameUnits = self.frameUnits + 1
  self.frameKinds[kind] = (self.frameKinds[kind] or 0) + 1
  if lane == 'mid' or lane == 'far' then self.laneUse[lane] = self.laneUse[lane] + ms + d end
  self.lastStreamFrame = self.frame
  local e = self.est[kind] or ms
  self.est[kind] = max(0.005, e + M.EST_ALPHA * (ms - e))
  self.stats.units = self.stats.units + 1
  if self.frameSpent > self.stats.maxFrameSpent then self.stats.maxFrameSpent = self.frameSpent end
end

-- The previous frame's engine tick (ms, Engine.Debug metrics "Ticking"): its excess is a debt on the bucket - when
-- that frame ran no unit (with units, their learned engine share was charged with them: ENGINE SHARE). None in the
-- cover (fresh tokens each frame).
function Gov:chargeEngine(tickMs)
  self.lastEngineMs = tickMs and math.floor(tickMs + 0.5) or nil
  local debt = max(0, (tickMs or 0) - M.ENGINE_FREE_MS)
  if debt <= 0 or self.cover or (self.prevUnits or 0) > 0 then return 0 end
  self.tokens = max(-M.ENGINE_MAX_DEBT_MS, self.tokens - debt)
  self.stats.engineDebt = (self.stats.engineDebt or 0) + debt
  return debt
end

-- Charge per-frame motion (crossover / cover transforms). It always runs (it is time based and
-- cheap) but its cost comes out of the same bucket, so it delays imports instead of adding up.
function Gov:chargeMotion(ms)
  ms = max(0, ms or 0)
  self.tokens = self.tokens - ms
  self.frameSpent = self.frameSpent + ms
  self.frameLua = self.frameLua + ms
end

-- The frame's other mod work that is no streaming unit (the server's messages, the trees): in the frame cap and the
-- engine share's sums, neither charged to the bucket nor part of roomFor's spent time.
function Gov:noteOther(ms)
  self.frameOther = self.frameOther + max(0, ms or 0)
end

-- What the frame cap leaves this frame (ms, >= 0): the trees' own Lua time a frame (core) stays inside it.
function Gov:roomLeft()
  return max(0, self:frameCap() - (self.base or 0) - self.frameSpent - self.frameDef - self.frameOther)
end

-- A frame's other work (navgraph, parking: not streaming units): counted in this frame's spent time, so the occasional
-- big ones wait for a light frame instead of landing on the same one (roomFor), but not charged to the bucket.
function Gov:noteFrame(ms)
  self.frameSpent = self.frameSpent + max(0, ms or 0)
end

-- Is this frame light enough for an occasional op of the mod's own (navgraph's map rebuild, parking's spots, a
-- collision rebuild): not a heavy frame and at most ms spent in it so far? (2026-10-23, a Steam Deck drive in Baltimore:
-- a 66 ms parking rebuild, a 50 ms navgraph apply and 33 ms of world work in one 187 ms frame.)
function Gov:roomFor(ms)
  return self.heavyFrame ~= self.frame and (self.frameSpent or 0) <= ms
end

local function grant(self)
  self.heavyPending, self.heavySince = false, nil
  self.heavyFrame = self.frame
  self.quiet = M.QUIET_AFTER
  self.b, self.tokens, self.blocked = 0, 0, true
  self.prevHeavy = true -- this frame's duration is not part of base
  self.stats.heavy = self.stats.heavy + 1
  return true
end

-- Ask for a heavy slot this frame. Returns true when the caller may run its heavy op NOW (in this
-- frame, before any streaming); false = ask again next frame (the request lapses if not repeated).
-- urgent = grant at once (teleport: the user asked for a jump, a hitch is expected).
function Gov:requestHeavy(urgent)
  if self.heavyFrame == self.frame then return true end -- one slot per frame, shared
  if not self.heavyPending then
    self.heavyPending, self.heavySince = true, self.frame
    -- this frame already ramped for streaming: ramp down from the previous frame's b instead
    if self.frameUnits == 0 and not self.blocked then self.b = max(0, self.bPrev - M.RAMP_DOWN_HEAVY) end
  end
  self.heavyReqFrame = self.frame
  self.tokens = min(self.tokens, self.b)
  if urgent or self.cover then return grant(self) end   -- (the cover: the player waits behind it, no dt to protect)
  if self.b > 0 or self.frame - self.lastStreamFrame <= M.QUIET_BEFORE then return false end
  local calm = self.base ~= nil and self.w1 ~= nil and self.w2 ~= nil
    and self.w1 <= self.base + M.CALM_MARGIN_MS and self.w2 <= self.base + M.CALM_MARGIN_MS
  if calm or self.frame - self.heavySince >= M.CALM_TIMEOUT then return grant(self) end
  return false
end

-- A heavy op that must run now regardless (rebase phase 2, an immediate teleport commit).
function Gov:heavyNow() return self:requestHeavy(true) end

function Gov:isHeavyFrame() return self.heavyFrame == self.frame end

function Gov:snapshot()
  return { b = self.b, tokens = self.tokens, target = self:targetNow(), loading = self.loading, base = self.base,
    farCap = self.farCap, cover = self.cover, frameCap = self:frameCap(), def = self.def, laneUse = self.laneUse,
    midYields = self.stats.midYields, due = self:isDue(), reserveYields = self.stats.reserveYields,
    heavyPending = self.heavyPending, estCdae = self.est.cdae, estDae = self.est.dae, estCdaeTex = self.est.cdaeTex,
    estCdaeTex128 = self.est.cdaeTex128, estCdaeTex256 = self.est.cdaeTex256, estCdaeTex512 = self.est.cdaeTex512,
    estMaterial = self.est.material, estMatDelete = self.est.matDelete, heavy = self.stats.heavy,
    units = self.stats.units, maxFrameSpent = self.stats.maxFrameSpent, engineDebt = self.stats.engineDebt,
    no = self.stats.no, est = self.est }
end

M.Gov = Gov
return M
