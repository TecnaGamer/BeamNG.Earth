-- Reports only the player vehicle's tyre contact points to the GE rumble-strip cue.
-- Loaded and started by beamngEarth/rumble.lua near a road with strips, stopped after it (updateGFX then returns at
-- once), unloaded with the setting off. It does not inspect traffic vehicles or apply physics forces.
local M = {}

M.SAMPLE_S = 0.02
M.MAX_WHEELS = 16

local enabled = false
local elapsed = 0

local function finite(n)
  return type(n) == 'number' and n == n and n ~= math.huge and n ~= -math.huge
end

-- The tyre's road contact: the hub's middle (node1 and node2 are its two ends), down by the wheel's radius.
function M.contactPoint(x, y, z, ux, uy, uz, radius)
  local r = tonumber(radius)
  if not finite(r) or r < 0.1 or r > 2.5 then r = 0.3 end
  return x - ux * r, y - uy * r, z - uz * r
end

-- The wheels in a stable order. A wheel keeps its slot even when its nodes cannot be read: counting only the readable
-- ones would shift every later tyre into the missing wheel's slot and make GE-side contact/emitter state swap.
local slots, slotsOf = {}, nil
local function slotKeys(wheelSet)
  if wheelSet == slotsOf then return slots end
  slots, slotsOf = {}, wheelSet
  for key in pairs(wheelSet) do slots[#slots + 1] = key end
  table.sort(slots, function(a, b) return tostring(a) < tostring(b) end)
  return slots
end

-- Fills out with index, x, y, z of each wheel in turn; returns how many numbers. getNodePosition(id): x, y, z or nil.
function M.collectWheelContacts(wheelSet, getNodePosition, ux, uy, uz, out, maxWheels)
  local n = 0
  for slot, key in ipairs(slotKeys(wheelSet)) do
    if slot > (maxWheels or M.MAX_WHEELS) then break end
    local wheel = wheelSet[key]
    if type(wheel) == 'table' and wheel.node1 ~= nil then
      local x, y, z = getNodePosition(wheel.node1)
      if x and wheel.node2 ~= nil then
        local x2, y2, z2 = getNodePosition(wheel.node2)
        if x2 then x, y, z = (x + x2) * 0.5, (y + y2) * 0.5, (z + z2) * 0.5 end
      end
      if x then
        out[n + 1] = slot
        out[n + 2], out[n + 3], out[n + 4] = M.contactPoint(x, y, z, ux, uy, uz, wheel.radius)
        n = n + 4
      end
    end
  end
  return n
end

local function nodePosition(nodeId)
  local ok, p = pcall(obj.getAbsNodePosition, obj, nodeId)
  if ok and p and finite(p.x) and finite(p.y) and finite(p.z) then return p.x, p.y, p.z end
  return nil
end

local list, parts = {}, {}
local function report()
  if not (obj and obj.queueGameEngineLua and wheels and type(wheels.wheels) == 'table') then return end
  local okId, id = pcall(obj.getID, obj)
  if not okId or not finite(id) then return end
  local ux, uy, uz = 0, 0, 1
  local okUp, up = pcall(obj.getDirectionVectorUp, obj)
  if okUp and up and finite(up.x) and finite(up.y) and finite(up.z) then ux, uy, uz = up.x, up.y, up.z end

  local n = M.collectWheelContacts(wheels.wheels, nodePosition, ux, uy, uz, list, M.MAX_WHEELS)
  for i = 1, n, 4 do
    parts[(i + 3) / 4] = string.format('%d,%.3f,%.3f,%.3f', list[i], list[i + 1], list[i + 2], list[i + 3])
  end
  -- core.lua is loaded as the beamngEarth_core GE extension, so its API is a GE global rather than a required module.
  obj:queueGameEngineLua(string.format(
    "local c=rawget(_G,'beamngEarth_core');if c and c.rumbleSensorData then c.rumbleSensorData(%d,{%s}) end",
    id, table.concat(parts, ',', 1, n / 4)))
end

function M.setEnabled(on)
  enabled = on == true
  elapsed, slotsOf = 0, nil
  if enabled then report() end
end

function M.updateGFX(dt)
  if not enabled then return end
  elapsed = elapsed + math.max(0, tonumber(dt) or 0)
  if elapsed < M.SAMPLE_S then return end
  elapsed = elapsed % M.SAMPLE_S
  report()
end

function M.onExtensionUnloaded()
  enabled = false
  elapsed = 0
end

return M
