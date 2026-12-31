-- Traffic driver styles, in a full mod car: the rest of its launch. Put back on the road it is pushed to 50 km/h at most
-- (modcars.lua PUSH_MAX_MS: faster in first gear its engine braked the rear wheels and it spun), and from there its own
-- engine took a minute to the traffic's speed. After the push it is helped on softly, on top of its own engine, while it
-- drives straight on the throttle and its gears keep up. (modcars.lua's launch wrapper starts it.)
local M = {}

M.GO_MS2 = 4
M.GO_S = 8               -- for so long at most
M.GO_RPM = 0.8           -- not over this share of the engine's highest speed: the next gear first
M.GO_COS = 0.97          -- not once it has turned 14 degrees from where it was pushed
M.GO_STEP_S = 0.1        -- a push lasts this long unless renewed

local go                 -- { ms = the speed asked for, wait = s of the first push left, left = s, ms2, dir }

-- ms: the speed asked for, wait: the first push's time, ms2: how hard (a semi: softer)
function M.start(ms, wait, ms2)
  if type(ms) ~= 'number' then go = nil return end
  go = { ms = ms, wait = tonumber(wait) or 0, left = M.GO_S, ms2 = tonumber(ms2) or M.GO_MS2 }
end
function M.stop() go = nil end
function M.going() return go ~= nil end

-- Pure: more speed now? v: its own (m/s), ms: the one asked for, e: electrics.values
function M.more(v, ms, e)
  if v >= ms or (e.throttle or 0) <= 0.05 or (e.brake or 0) > 0.05 or (e.parkingbrake or 0) > 0 then return false end
  if (e.gearIndex or 0) <= 0 then return false end
  local top = tonumber(e.maxrpm) or 0
  return top <= 0 or (e.rpm or 0) <= top * M.GO_RPM
end

function M.updateGFX(dt)
  if not go then return end
  if go.wait > 0 then go.wait = go.wait - dt return end
  go.left = go.left - dt
  local d = obj:getDirectionVector()
  go.dir = go.dir or d
  local vel = obj:getVelocity():dot(d)
  if go.left <= 0 or vel >= go.ms or d:dot(go.dir) < M.GO_COS then go = nil return end
  if thrusters.getAccelDt() <= M.GO_STEP_S and M.more(vel, go.ms, electrics.values) then
    thrusters.applyAccel(d * go.ms2, M.GO_STEP_S)
  end
end

function M.onReset() go = nil end
M.onExtensionUnloaded = M.onReset

return M
