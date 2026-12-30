-- Traffic Driver Styles: traffic cars at traffic lights, in the log (with the log on). Players saw cars stop past the
-- stop line and thought they ran the red (in game 2026-12-06, Moscow); a red run and a late stop look alike from the
-- driver's seat. Every EVERY_S the cars near a signal on their way (the game's core_trafficSignals map node signals,
-- each with its position and its approach from node to next node) are measured by their front bumper along the
-- approach (+ = past the signal's position):
--   redRun    the front crossed the position while red, the car moving, and went on past RUN_M: its speed at the
--             line, how long it had been red (a car that rolls over the line braking and stops short of RUN_M is a
--             stopOver, not a red run)
--   stopOver  a car that came to a light at red or yellow stood still with its front more than OVER_M past it
-- Pure apart from what it is given: update(clock, signals, cars, frontOf, note).
local SL = {}

SL.EVERY_S = 0.2
SL.NEAR_M = 40          -- signals this near a car (straight line)
SL.SIDE_M = 7           -- across its approach at most (the other lanes of the same road count)
SL.OVER_M = 0.5         -- a stop with its front past the position by more than this is a stopOver
SL.MOVING_MS = 2        -- (a red run is a crossing at this speed at least)
SL.RUN_M = 8            -- ... going on this far past the position
SL.STILL_MS = 0.3
SL.FORGET_S = 15

local track = {}        -- ['car@signal'] = { prev = front, seenAt, v0, d0, done, cross }
local lastA, redAt = {}, {}
SL.stats = { stops = 0, over = 0, runs = 0 }

function SL.reset()
  track, lastA, redAt = {}, {}, {}
  SL.stats = { stops = 0, over = 0, runs = 0 }
end

-- The game's map node signals ([n1][n2][i] = { pos, action }) and node positions as a list with each approach's
-- direction (x, y).
function SL.signalList(raw, nodes)
  local list = {}
  if type(raw) ~= 'table' or type(nodes) ~= 'table' then return list end
  for n1, t1 in pairs(raw) do
    if type(t1) == 'table' then
      for n2, t2 in pairs(t1) do
        local s = type(t2) == 'table' and t2[1]
        local a, b = nodes[n1], nodes[n2]
        if type(s) == 'table' and s.pos and a and b and a.pos and b.pos then
          local dx, dy = b.pos.x - a.pos.x, b.pos.y - a.pos.y
          local l = math.sqrt(dx * dx + dy * dy)
          if l > 0.1 then
            list[#list + 1] = { key = tostring(n1) .. '>' .. tostring(n2), action = s.action, p = s.pos, dx = dx / l, dy = dy / l }
          end
        end
      end
    end
  end
  return list
end

-- The front of a box (its corners) along an approach from its signal's position.
function SL.frontAlong(corners, g)
  local front = nil
  for _, c in ipairs(corners or {}) do
    local a = (c.x - g.p.x) * g.dx + (c.y - g.p.y) * g.dy
    if not front or a > front then front = a end
  end
  return front
end

-- cars: [id] = { pos, dir (x, y), speed (m/s), info (a table for the log) }; frontOf(id, g) -> front along g
function SL.update(clock, signals, cars, frontOf, note)
  for _, g in ipairs(signals or {}) do
    if g.action == 2 and lastA[g.key] ~= 2 then redAt[g.key] = clock end
    lastA[g.key] = g.action
  end
  for id, c in pairs(cars or {}) do
    local p, sp = c.pos, tonumber(c.speed) or 0
    if p then
      for _, g in ipairs(signals or {}) do
        local rx, ry = p.x - g.p.x, p.y - g.p.y
        if rx * rx + ry * ry < SL.NEAR_M * SL.NEAR_M then
          local side = math.abs(rx * g.dy - ry * g.dx)
          local vdir = c.dir and (c.dir.x * g.dx + c.dir.y * g.dy) or 0
          if side < SL.SIDE_M and vdir > 0.7 then
            local front = frontOf(id, g)
            if front then
              local k = tostring(id) .. '@' .. g.key
              local t = track[k]
              if not t then t = {} track[k] = t end
              t.seenAt = clock
              if g.action == 2 and t.prev and t.prev < 0 and front >= 0 and sp >= SL.MOVING_MS then
                t.cross = { kmh = math.floor(sp * 36 + 0.5) / 10, redS = redAt[g.key] and math.floor((clock - redAt[g.key]) * 10 + 0.5) / 10 or nil }
              end
              if t.cross and front > SL.RUN_M then
                SL.stats.runs = SL.stats.runs + 1
                local e = t.cross
                t.cross = nil
                for kk, vv in pairs(c.info or {}) do e[kk] = vv end
                if note then note(id, 'redRun', e) end
              elseif t.cross and sp < SL.STILL_MS then
                t.cross = nil                                         -- (stopped short of RUN_M: a stop past the line)
              end
              if g.action == 1 or g.action == 2 then
                if not t.v0 and front < -3 and front > -60 and sp > 3 then t.v0, t.d0 = sp, front end
                if t.v0 and not t.done and sp < SL.STILL_MS and front > -15 and front < 25 then
                  t.done = true
                  SL.stats.stops = SL.stats.stops + 1
                  if front > SL.OVER_M then
                    SL.stats.over = SL.stats.over + 1
                    local e = { m = math.floor(front * 10 + 0.5) / 10, kmh = math.floor(t.v0 * 36 + 0.5) / 10,
                                from = math.floor(-t.d0 + 0.5), light = g.action == 2 and 'red' or 'yellow' }
                    for kk, vv in pairs(c.info or {}) do e[kk] = vv end
                    if note then note(id, 'stopOver', e) end
                  end
                end
              else
                t.v0, t.d0, t.done = nil, nil, nil
              end
              t.prev = front
            end
          end
        end
      end
    end
  end
  for k, t in pairs(track) do
    if clock - (t.seenAt or -1e9) > SL.FORGET_S then track[k] = nil end
  end
end

return SL
