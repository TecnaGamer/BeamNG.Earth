-- Traffic Driver Styles: reckless drivers run yellow lights (vehicle Lua). The AI stops for a yellow light whenever it
-- can still stop (ai.lua: action 1 and its braking distance short of the light): a reckless car at 120 km/h braked
-- from ~100 m for a yellow and the player behind it ran into it (in game 2026-11-29 11:51). A traffic car's lights
-- come in mapmgr.signalsData (set by mapmgr.setSignals, the actions changed in place by mapmgr's own updateSignals):
-- each signal entry is made to keep its action under another key, and to read a yellow (1) as go (0) while
-- _tdsRunYellow is set (the mod sets it for reckless drivers). Red (2) and stop signs (3) stay as they are.
-- No debug library (the vehicle sandbox refuses debug.setupvalue): setmetatable on the entries and mapmgr.setSignals,
-- a plain field, wrapped. Sent to a car with its flag; the wrapper goes in once.
return [[
if not _tdsSig and type(mapmgr) == 'table' and type(mapmgr.setSignals) == 'function' then
  _tdsSig = true
  local meta = {
    __index = function(t, k)
      if k == 'action' then
        local a = rawget(t, '_tdsA')
        if a == 1 and _tdsRunYellow then return 0 end
        return a
      end
    end,
    __newindex = function(t, k, v)
      if k == 'action' then rawset(t, '_tdsA', v) else rawset(t, k, v) end
    end,
  }
  local function wrapAll(data)
    if type(data) ~= 'table' then return end
    for _, t1 in pairs(data) do
      if type(t1) == 'table' then
        for _, t2 in pairs(t1) do
          if type(t2) == 'table' then
            for _, sig in pairs(t2) do
              if type(sig) == 'table' and getmetatable(sig) == nil then
                local a = rawget(sig, 'action')
                rawset(sig, 'action', nil)
                rawset(sig, '_tdsA', a)
                setmetatable(sig, meta)
              end
            end
          end
        end
      end
    end
  end
  local orig = mapmgr.setSignals
  mapmgr.setSignals = function(data, ...)
    pcall(wrapAll, data)
    return orig(data, ...)
  end
  local ok = pcall(wrapAll, mapmgr.signalsData)
  obj:queueGameEngineLua(string.format('if beamngEarth_trafficstyles then beamngEarth_trafficstyles.onSigHook(%d, %s) end',
    obj:getId(), tostring(ok)))
end
]]
