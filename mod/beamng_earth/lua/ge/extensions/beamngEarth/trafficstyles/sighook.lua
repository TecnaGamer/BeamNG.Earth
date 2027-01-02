-- Traffic driver styles (trafficstyles.lua): traffic lights in a car's own Lua (vehicle Lua). A traffic car's lights come in
-- mapmgr.signalsData (set by mapmgr.setSignals, the actions changed in place by mapmgr's own updateSignals): each
-- signal entry is made to keep its action and position under other keys and to answer for them itself.
--
-- Yellow: the AI stops for a yellow light whenever it can still stop (ai.lua: action 1 and its braking distance short
-- of the light): a reckless car at 120 km/h braked from ~100 m for a yellow and the player behind it ran into it (in
-- game 2026-11-29 11:51). While _tdsRunYellow is set (the mod sets it for reckless drivers) a yellow reads as go (0),
-- but only when a comfortable stop (YELLOW_DECEL) is out of reach and the line is less than YELLOW_GO_S away: a
-- yellow read as go from far off turned red before the line, and the red stop came late (in game 2026-12-06). Decided
-- once per yellow (the car's distance at its first look), so it does not flip while the car brakes.
--
-- Stop line: the AI stops at the plan node nearest the signal's position (ai.lua, "get best plan node"), which can be
-- past it: the first car of a queue stood 2.1-2.3 m past it, a calm one braking from 25 km/h too (in game 2026-12-06,
-- Moscow). The position a car reads is moved back along its approach by _tdsStopBack metres (0: as it is).
-- Red (2) and stop signs (3) keep their action. US stop points are already calibrated with their own front
-- compensation (navgraph's calibrated entries, _tdsCalibrated positions, nil where there are none): an action 3 entry listed there is not
-- shifted a second time; traffic lights and non-US stops keep the shift.
--
-- No debug library (the vehicle sandbox refuses debug.setupvalue): setmetatable on the entries and mapmgr.setSignals,
-- a plain field, wrapped. Sent to a car with its flags; the wrapper goes in once per version (_tdsSigV).
--
-- UNHOOK takes it all out again (the styles switched off or unloaded, the car given back to the game, review of PR
-- #1620): mapmgr.setSignals back to the game's own (if no one wrapped it since: else ours only passes through), every
-- signal entry back to plain fields, the flags cleared. trafficstyles.lua keeps the cars it was sent to (sigHooked)
-- apart from its driver records, so a car whose record went (respawned, handed to another role) is put back too.
local SIG = {}
SIG.HOOK = [[
if _tdsSigV ~= 3 and type(mapmgr) == 'table' and type(mapmgr.setSignals) == 'function' then
  _tdsSigV, _tdsSig, _tdsSigMeta = 3, true, nil
  local sqrt, huge = math.sqrt, math.huge
  local YELLOW_DECEL, YELLOW_GO_S = 3, 3
  local function speedNow()
    local ok, x, y, z = pcall(obj.getSmoothRefVelocityXYZ, obj)
    if ok and tonumber(x) then return sqrt(x * x + y * y + z * z) end
    return 0
  end
  local function distTo(p)
    if type(p) ~= 'table' and type(p) ~= 'cdata' and type(p) ~= 'userdata' then return huge end
    local ok, x, y = pcall(obj.getFrontPositionXYZ, obj)
    if not (ok and tonumber(x)) then return huge end
    return sqrt((p.x - x) ^ 2 + (p.y - y) ^ 2)
  end
  local function posKey(p)
    return string.format('%.2f,%.2f,%.2f', p.x, p.y, p.z)
  end
  local function moved(t)
    local p = rawget(t, '_tdsP')
    if p == nil then return p end
    -- US stop points already carry the front-bumper compensation: action 3 there is not shifted again
    -- (looked up once per position and list: the AI reads pos all the time)
    local cal = _tdsCalibrated
    if cal and rawget(t, '_tdsA') == 3 then
      if rawget(t, '_tdsCL') ~= cal then
        rawset(t, '_tdsCL', cal)
        rawset(t, '_tdsCV', cal[posKey(p)] == true)
      end
      if rawget(t, '_tdsCV') then return p end
    end
    local back = tonumber(_tdsStopBack) or 0
    if back <= 0 then return p end
    local c = rawget(t, '_tdsPS')
    if c and rawget(t, '_tdsPB') == back then return c end
    local md = mapmgr.mapData
    local ps = md and md.positions
    local a, b = ps and ps[rawget(t, '_tdsN1')], ps and ps[rawget(t, '_tdsN2')]
    if not (a and b) then return p end
    local dx, dy = b.x - a.x, b.y - a.y
    local l = sqrt(dx * dx + dy * dy)
    if not (l > 0.1) then return p end
    local ok, v = pcall(vec3, p.x - dx / l * back, p.y - dy / l * back, p.z)
    if not ok then return p end
    rawset(t, '_tdsPS', v)
    rawset(t, '_tdsPB', back)
    return v
  end
  local meta
  meta = {
    __index = function(t, k)
      if k == 'action' then
        local a = rawget(t, '_tdsA')
        if a == 1 and _tdsRunYellow then
          local go = rawget(t, '_tdsGo')
          if go == nil then
            local v = speedNow()
            local d = distTo(rawget(t, '_tdsP'))
            go = d < v * v / (2 * YELLOW_DECEL) and d < v * YELLOW_GO_S
            rawset(t, '_tdsGo', go)
          end
          if go then return 0 end
        end
        return a
      elseif k == 'pos' then
        return moved(t)
      end
    end,
    __newindex = function(t, k, v)
      if k == 'action' then
        if v ~= 1 then rawset(t, '_tdsGo', nil) end
        rawset(t, '_tdsA', v)
      elseif k == 'pos' then
        rawset(t, '_tdsP', v)
        rawset(t, '_tdsPS', nil)
        rawset(t, '_tdsCL', nil)
      else
        rawset(t, k, v)
      end
    end,
  }
  local function wrapAll(data)
    if type(data) ~= 'table' then return end
    for n1, t1 in pairs(data) do
      if type(t1) == 'table' then
        for n2, t2 in pairs(t1) do
          if type(t2) == 'table' then
            for _, sig in pairs(t2) do
              if type(sig) == 'table' and getmetatable(sig) ~= meta then
                local old = getmetatable(sig) ~= nil and rawget(sig, '_tdsA') ~= nil   -- (an earlier version's wrapper)
                if getmetatable(sig) == nil or old then
                  if not old then
                    rawset(sig, '_tdsA', rawget(sig, 'action'))
                    rawset(sig, 'action', nil)
                  end
                  if rawget(sig, 'pos') ~= nil then rawset(sig, '_tdsP', rawget(sig, 'pos')) end   -- (version 2 moved it)
                  rawset(sig, 'pos', nil)
                  rawset(sig, '_tdsN1', n1)
                  rawset(sig, '_tdsN2', n2)
                  setmetatable(sig, meta)
                end
              end
            end
          end
        end
      end
    end
  end
  _tdsSigMeta = meta
  local orig = mapmgr.setSignals
  local wrap
  wrap = function(data, ...)
    if _tdsSig and _tdsSigWrap == wrap then pcall(wrapAll, data) end   -- (taken out, or an older one of ours: passes through)
    return orig(data, ...)
  end
  _tdsSigOrig, _tdsSigWrap = orig, wrap
  mapmgr.setSignals = wrap
  local ok = pcall(wrapAll, mapmgr.signalsData)
  obj:queueGameEngineLua(string.format('if beamngEarth_trafficstyles then beamngEarth_trafficstyles.onSigHook(%d, %s) end',
    obj:getId(), tostring(ok)))
end
]]

SIG.UNHOOK = [[
if _tdsSig and type(mapmgr) == 'table' then
  local meta = _tdsSigMeta
  if _tdsSigWrap and mapmgr.setSignals == _tdsSigWrap and _tdsSigOrig then mapmgr.setSignals = _tdsSigOrig end
  local KEYS = { '_tdsA', '_tdsP', '_tdsPS', '_tdsPB', '_tdsN1', '_tdsN2', '_tdsGo', '_tdsCL', '_tdsCV' }
  local function unwrapAll(data)
    if type(data) ~= 'table' then return end
    for _, t1 in pairs(data) do
      if type(t1) == 'table' then
        for _, t2 in pairs(t1) do
          if type(t2) == 'table' then
            for _, sig in pairs(t2) do
              if type(sig) == 'table' and meta and getmetatable(sig) == meta then
                local a, p = rawget(sig, '_tdsA'), rawget(sig, '_tdsP')
                setmetatable(sig, nil)
                for _, k in ipairs(KEYS) do rawset(sig, k, nil) end
                rawset(sig, 'action', a)
                rawset(sig, 'pos', p)
              end
            end
          end
        end
      end
    end
  end
  pcall(unwrapAll, mapmgr.signalsData)
  _tdsSigV, _tdsSig, _tdsSigMeta, _tdsSigWrap, _tdsSigOrig = nil, nil, nil, nil, nil
end
_tdsRunYellow, _tdsStopBack = nil, nil
_tdsCalibrated = nil
]]

return SIG
