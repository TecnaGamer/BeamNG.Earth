-- Vilnius VVT bus & trolleybus traffic skin selector (LTBUS, LTBUS2 [trolley], LTBUS3, LTBUS4).
-- Restricts trolleybus skin (citybus_LTBUS2) to the inner Vilnius trolleybus network zone so
-- trolleybuses do not spawn in city outskirts / aplinkkelis.
local M = {}

-- Greater Vilnius metro bounds (regular VVT diesel/CNG buses allowed)
M.VILNIUS_BBOX = { s = 54.580, w = 25.000, n = 54.820, e = 25.500 }

-- Inner Vilnius trolleybus network bounds (Old Town, Naujamiestis, Snipiskes, Zirmunai,
-- Antakalnis, Karoliniskes, Lazdynai, Justiniskes, Pasilaiciai, Seskine, Virsuliskes, Zverynas, Naujininkai)
M.TROLLEY_BBOX = { s = 54.660, w = 25.210, n = 54.725, e = 25.335 }

M.BUS_SKINS = { 'citybus_LTBUS', 'citybus_LTBUS3', 'citybus_LTBUS4' }
M.TROLLEY_SKIN = 'citybus_LTBUS2'

local applied = {}   -- vehId -> { skin = string, inTrolley = bool }
local busy = {}      -- vehId -> true (guard against recursive onVehicleSpawned)

local function inBox(lat, lon, b)
  return lat >= b.s and lat <= b.n and lon >= b.w and lon <= b.e
end

function M.inVilnius(lat, lon)
  return type(lat) == 'number' and type(lon) == 'number' and inBox(lat, lon, M.VILNIUS_BBOX)
end

function M.inTrolleyZone(lat, lon)
  return type(lat) == 'number' and type(lon) == 'number' and inBox(lat, lon, M.TROLLEY_BBOX)
end

function M.pickSkin(lat, lon)
  if not M.inVilnius(lat, lon) then return nil end
  if M.inTrolleyZone(lat, lon) then
    local pool = { 'citybus_LTBUS', 'citybus_LTBUS2', 'citybus_LTBUS3', 'citybus_LTBUS4' }
    return pool[math.random(#pool)]
  end
  return M.BUS_SKINS[math.random(#M.BUS_SKINS)]
end

function M.onVehicleSpawned(vehId, anchorObj)
  if not vehId or busy[vehId] or not anchorObj then return end
  local veh = be:getObjectByID(vehId)
  if not veh then return end
  local jbeam = veh.jbeam or (veh.getJBeamFilename and veh:getJBeamFilename())
  if jbeam ~= 'citybus' then return end

  -- Determine vehicle geodetic position
  local lat, lon = anchorObj.lat, anchorObj.lon
  local pos = veh:getPosition()
  if pos and anchorObj.worldToGeodetic then
    local ok, la, lo = pcall(anchorObj.worldToGeodetic, anchorObj, pos.x, pos.y, pos.z)
    if ok and la and lo then lat, lon = la, lo end
  end
  if not M.inVilnius(lat, lon) then return end

  local inTrolley = M.inTrolleyZone(lat, lon)
  local prev = applied[vehId]
  -- Keep existing VVT skin unless a trolleybus was recycled into the outskirts
  if prev and (prev.skin ~= M.TROLLEY_SKIN or inTrolley) then return end

  local skin = M.pickSkin(lat, lon)
  if not skin then return end

  applied[vehId] = { skin = skin, inTrolley = inTrolley }
  busy[vehId] = true
  pcall(function()
    local cfg = extensions.core_vehicle_manager and extensions.core_vehicle_manager.getVehicleData(vehId)
    local parts = (cfg and cfg.config and cfg.config.parts) or {}
    if parts.paint_design ~= skin then
      parts.paint_design = skin
      core_vehicles.replaceVehicle('citybus', { config = { parts = parts } }, veh)
    end
  end)
  busy[vehId] = nil
end

function M.onVehicleDestroyed(vehId)
  if vehId then applied[vehId] = nil; busy[vehId] = nil end
end

function M.reset()
  applied = {}
  busy = {}
end

return M
