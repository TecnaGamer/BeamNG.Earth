-- beamngEarth_esselftest: the in-game check of Spain's buildings (docs/SPAIN.md "Checking it in the game"; server
-- spaincheck.py). Not loaded by the mod: the tester loads it from the console (~), and it does nothing until asked.
--
--   extensions.load('beamngEarth_esselftest')
--   beamngEarth_esselftest.run()                    -- here, now: materials, textures, the server, the tiles round the car
--   beamngEarth_esselftest.tour()                   -- the seventeen points (POINTS), each: checks, frame times, a day and a
--   beamngEarth_esselftest.tour({'raval', 'aluche'})   night screenshot; then the report
--   beamngEarth_esselftest.stop()
--   beamngEarth_esselftest.compare()                -- frame times with the setting on against off (two tours' reports)
--
-- Each check ends in PASS / FAIL / INFO lines in the console and the game's log (tag 'esselftest'); a tour writes
-- /settings/beamngEarth/es_selftest_<on|off>.json (the screenshots: /screenshots/beamng_earth_es/). Run a tour with
-- "French and European road scenery" on, then off (it needs a restart), then compare().
local M = {}

M.POINTS = {    -- (server spaincheck.POINTS: the same names and places, test_spain_check)
  { 'eixample', 41.3935, 2.1650 }, { 'raval', 41.3800, 2.1690 }, { 'hospitalet', 41.3620, 2.1070 },
  { 'salamanca', 40.4262, -3.6800 }, { 'lavapies', 40.4090, -3.7015 }, { 'aluche', 40.3910, -3.7560 },
  { 'sanchinarro', 40.4920, -3.6600 }, { 'valencia_gran_via', 39.4640, -0.3680 }, { 'cabanyal', 39.4690, -0.3270 },
  { 'zaragoza', 41.6520, -0.8800 }, { 'sevilla', 37.3900, -5.9930 }, { 'a_coruna', 43.3693, -8.3990 },
  { 'bilbao', 43.2630, -2.9350 }, { 'las_palmas', 28.1000, -15.4140 }, { 'melilla', 35.2930, -2.9410 },
  { 'benidorm', 38.5370, -0.1240 }, { 'albacete', 38.9943, -1.8585 } }
M.MATERIAL_FILES = { '/levels/beamng_earth/art/shapes/beamngEarth/es_houses/main.materials.json',
  '/levels/beamng_earth/art/shapes/beamngEarth/fr_houses/main.materials.json' }    -- (Spain's models use both)
M.MAP_FIELDS = { 'baseColorMap', 'normalMap', 'roughnessMap', 'opacityMap', 'colorMap', 'ambientOcclusionMap',
  'metallicMap', 'emissiveMap' }
M.SHAPES_RADIUS_M = 400       -- the tiles round the car whose building meshes are read
M.SHAPES_MAX = 60
M.READY_TIMEOUT_S = 150       -- a teleport's world at most this long
M.SETTLE_S, M.SETTLE_MAX_S = 6, 60   -- the buildings round the car the same this long (at most that) before checking
M.STATUS_TIMEOUT_S = 30
M.FPS_S = 8                   -- frame times measured this long at each point
M.TOD_DAY, M.TOD_NIGHT = 0.08, 0.5   -- core_environment's time of day (0 = noon, 0.5 = midnight: dev.lua)
M.SHOT_WAIT_S = 2.5
M.REPORT = '/settings/beamngEarth/es_selftest_%s.json'
M.SHOTS = 'screenshots/beamng_earth_es/'
M.LOG_FILE = '/beamng.log'

local function say(level, text)
  local tag = level == 'E' and 'FAIL ' or level == 'W' and 'WARN ' or level == 'P' and 'PASS ' or 'INFO '
  if log then log(level == 'P' and 'I' or level, 'esselftest', tag .. text) end
  print('[esselftest] ' .. tag .. text)
end

local function mod(name)
  local ok, m = pcall(require, 'beamngEarth/' .. name)
  return ok and type(m) == 'table' and m or nil
end

------------------------------------------------------------------------------------------
-- pure checks (test_esselftest.lua runs them without the game)

-- Each material of files: { materials, missing = {name}, textures, noTexture = {path} }. read(path) -> the decoded
-- JSON; find(name) -> the scene's object or nil; exists(path) -> bool.
function M.materialReport(files, read, find, exists)
  local out = { materials = 0, missing = {}, textures = 0, noTexture = {} }
  local seenTex = {}
  for _, f in ipairs(files) do
    local data = read(f)
    if type(data) ~= 'table' then
      out.missing[#out.missing + 1] = f .. ' (unreadable)'
    else
      local names = {}
      for name in pairs(data) do names[#names + 1] = name end
      table.sort(names)
      for _, name in ipairs(names) do
        out.materials = out.materials + 1
        if not find(name) then out.missing[#out.missing + 1] = name end
        for _, stage in ipairs(type(data[name].Stages) == 'table' and data[name].Stages or {}) do
          for _, k in ipairs(M.MAP_FIELDS) do
            local p = stage[k]
            if type(p) == 'string' and p ~= '' and not seenTex[p] then
              seenTex[p] = true
              out.textures = out.textures + 1
              if not exists(p) then out.noTexture[#out.noTexture + 1] = p end
            end
          end
        end
      end
    end
  end
  return out
end

-- The shapes' materials: { shapes, read, spanish (shapes naming a bne_es_house_ material), names = {material = n} }.
-- read(path) -> the file's bytes or nil.
function M.shapeReport(paths, read)
  local out = { shapes = #paths, read = 0, spanish = 0, names = {} }
  for i = 1, math.min(#paths, M.SHAPES_MAX) do
    local ok, body = pcall(read, paths[i])
    if ok and type(body) == 'string' then
      out.read = out.read + 1
      local any = false
      for name in body:gmatch('bne_es_house_[%w_]+') do
        out.names[name] = (out.names[name] or 0) + 1
        any = true
      end
      if any then out.spanish = out.spanish + 1 end
    end
  end
  return out
end

-- Frame times (s) -> { frames, fps, p50, p95, worst } in ms (fps: frames over the time).
function M.frameStats(dts)
  local n = #dts
  if n == 0 then return { frames = 0 } end
  local s, sorted = 0, {}
  for i, d in ipairs(dts) do s = s + d; sorted[i] = d end
  table.sort(sorted)
  local function q(p) return sorted[math.max(1, math.min(n, math.ceil(p * n)))] * 1000 end
  return { frames = n, fps = s > 0 and n / s or 0, p50 = q(0.5), p95 = q(0.95), worst = sorted[n] * 1000 }
end

-- The log's lines about Spain's materials or models going wrong (a material the engine could not find, a texture it
-- could not load, a model drawn plain on the server's side).
function M.logProblems(text)
  local out = {}
  for line in (text or ''):gmatch('[^\r\n]+') do
    local l = line:lower()
    if (l:find('bne_es_house', 1, true) or l:find('es-houses', 1, true)) and (l:find('not found', 1, true)
        or l:find('fail', 1, true) or l:find('missing', 1, true) or l:find('error', 1, true)
        or l:find('drawn plain', 1, true) or l:find('could not', 1, true)) then
      out[#out + 1] = line
      if #out >= 20 then break end
    end
  end
  return out
end

-- One point's results -> { pass = bool, fails = {text} }. r: { materials, shapes, status, statusError }.
function M.verdict(name, r)
  local fails = {}
  local mat = r.materials
  if mat then
    if #mat.missing > 0 then fails[#fails + 1] = #mat.missing .. ' materials not loaded: ' .. table.concat(mat.missing, ', ') end
    if #mat.noTexture > 0 then
      fails[#fails + 1] = #mat.noTexture .. ' textures missing (install.py makes the DDS): ' .. mat.noTexture[1]
    end
  end
  local st = r.status
  if r.statusError then
    fails[#fails + 1] = 'server: ' .. r.statusError
  elseif not st then
    fails[#fails + 1] = 'no answer from the server (es_status)'
  else
    if not st.on then fails[#fails + 1] = 'the server has BNE_ES_HOUSES off ("French and European road scenery", restart)' end
    for k, v in pairs(st.data or {}) do
      if v ~= true and k ~= 'traditional_es.npz' then fails[#fails + 1] = 'data ' .. k .. ': ' .. tostring(v) end
    end
    for _, p in ipairs(st.problems or {}) do fails[#fails + 1] = 'server: ' .. tostring(p) end
    -- (the tiles built so far this session, the real buildings round the player: each fault was caught, the building
    -- drawn plain or in the stock look, and the server's log names it)
    local keys, n = {}, 0
    for k, c in pairs(st.failed_total or {}) do keys[#keys + 1] = k .. ' x' .. tostring(c); n = n + (tonumber(c) or 0) end
    if n > 0 then
      table.sort(keys)
      fails[#fails + 1] = n .. ' Spanish buildings failed in the tiles built so far (' .. table.concat(keys, ', ') .. ')'
    end
  end
  local sh = r.shapes
  if sh and st and st.on and name then
    if sh.read == 0 then
      fails[#fails + 1] = 'no building mesh loaded within ' .. M.SHAPES_RADIUS_M .. ' m'
    elseif sh.spanish == 0 then
      fails[#fails + 1] = 'none of the ' .. sh.read .. ' building meshes round the car uses a bne_es_house_ material'
    end
  end
  for _, l in ipairs(r.logProblems or {}) do fails[#fails + 1] = 'log: ' .. l end
  return { pass = #fails == 0, fails = fails }
end

------------------------------------------------------------------------------------------
-- the game

local reqId, waiting = 0, nil

local function playerXY()
  local api = mod('api')
  local p = api and api.pose and api.pose()
  return p
end

local function askStatus(lat, lon, point, done)
  local net = mod('net')
  if not net then done(nil, 'BeamNG.Earth is not loaded') return end
  reqId = reqId + 1
  waiting = { id = reqId, done = done, t = 0 }
  net.send({ type = 'es_status', id = reqId, lat = lat, lon = lon, build = true, point = point })
end

function M.onStatus(msg)        -- (core.lua hands es_status_result here)
  if not (waiting and msg and msg.id == waiting.id) then return end
  local w = waiting
  waiting = nil
  w.done(msg.status, msg.error)
end

local function readJson(p) return jsonReadFile and jsonReadFile(p) end
local function findMat(name) return scenetree and scenetree.findObject(name) ~= nil end
local function exists(p) return FS and FS:fileExists(p) end

local function checkHere(point, done)
  local r = { at = os.date('%Y-%m-%d %H:%M:%S') }
  r.materials = M.materialReport(M.MATERIAL_FILES, readJson, findMat, exists)
  local p = playerXY()
  local roads = mod('roads')
  if p and roads and roads.buildingShapesNear then
    local ok, list = pcall(roads.buildingShapesNear, p.x, p.y, M.SHAPES_RADIUS_M)
    r.shapes = M.shapeReport(ok and list or {}, readFile)
  end
  local okLog, text = pcall(readFile, M.LOG_FILE)    -- (unchecked in the game: its own log, open while it writes)
  if okLog and type(text) == 'string' then r.logProblems = M.logProblems(text) else r.logUnread = true end
  if not p then
    r.statusError = 'no player position yet'
    done(r)
    return
  end
  r.lat, r.lon = p.lat, p.lon
  askStatus(p.lat, p.lon, point, function(st, err)
    r.status, r.statusError = st, err
    done(r)
  end)
end

local function printResult(name, r)
  local v = M.verdict(name, r)
  r.pass, r.fails = v.pass, v.fails
  local where = name or string.format('%.5f, %.5f', r.lat or 0, r.lon or 0)
  local st = r.status
  if st and st.place then
    say('I', string.format('%s: zone %s, city %s, barrio %s', where, tostring(st.place.zone), tostring(st.place.city),
      tostring(st.place.barrio_name)))
  end
  if st and st.sample then
    local s = st.sample
    local kinds = {}
    for k, n in pairs(s.types or {}) do kinds[#kinds + 1] = k .. ' ' .. n end
    table.sort(kinds)
    say('I', string.format('%s: server sample %s; %d near tris, %d meshes, %.0f ms; materials %s', where,
      table.concat(kinds, ', '), s.near_tris or 0, s.parts or 0, s.ms or 0, table.concat(s.materials or {}, ' ')))
  end
  if r.shapes then
    say('I', string.format('%s: %d of %d building meshes round the car use Spanish materials', where, r.shapes.spanish,
      r.shapes.read))
  end
  if r.fps and r.fps.frames and r.fps.frames > 0 then
    say('I', string.format('%s: %.1f fps, frame p50 %.1f ms, p95 %.1f ms, worst %.1f ms', where, r.fps.fps, r.fps.p50,
      r.fps.p95, r.fps.worst))
  end
  if r.logUnread then say('W', where .. ': beamng.log not readable here: look for "bne_es_house" in it by hand') end
  if v.pass then say('P', where) else for _, f in ipairs(v.fails) do say('E', where .. ': ' .. f) end end
end

-- Here, now.
function M.run(done)
  checkHere(nil, function(r)
    printResult(nil, r)
    if done then done(r) end
  end)
end

-- The tour: a small state machine stepped by onUpdate.
local tour = nil

local function setTod(t)
  local env = rawget(_G, 'core_environment')
  if env and env.setTimeOfDay then pcall(env.setTimeOfDay, { time = t }) end
end

local function startPoint()
  local pt = tour.list[tour.i]
  if not pt then
    tour.phase = 'done'
    return
  end
  tour.phase, tour.t, tour.ready, tour.result = 'teleport', 0, false, nil
  local api = mod('api')
  local ok, why = false, 'BeamNG.Earth is not loaded'
  if api then ok, why = api.teleport(pt[2], pt[3], 'es check: ' .. pt[1]) end
  if not ok then
    tour.results[pt[1]] = { statusError = 'teleport refused: ' .. tostring(why), pass = false }
    say('E', pt[1] .. ': teleport refused: ' .. tostring(why))
    tour.i = tour.i + 1
    startPoint()
  end
end

function M.onBeamNGEarthWorldReady()
  if tour and tour.phase == 'teleport' then tour.ready = true end
end

local function finish()
  local env = rawget(_G, 'core_environment')
  if tour.tod and env and env.setTimeOfDay then pcall(env.setTimeOfDay, tour.tod) end
  local sky = rawget(_G, 'beamngEarth_sky')
  if tour.skyMode and sky and sky.setMode then pcall(sky.setMode, tour.skyMode) end
  local on, pass, n = 'unknown', 0, 0
  for _, r in pairs(tour.results) do
    n = n + 1
    if r.pass then pass = pass + 1 end
    if r.status then on = r.status.on and 'on' or 'off' end
  end
  local path = string.format(M.REPORT, on)
  if jsonWriteFile then pcall(jsonWriteFile, path, { setting = on, results = tour.results }, true) end
  say(pass == n and 'P' or 'E', string.format('tour: %d of %d points pass (BNE_ES_HOUSES %s); report %s, screenshots %s',
    pass, n, on, path, M.SHOTS))
  tour = nil
end

function M.tour(names)
  if tour then say('W', 'a tour is running: stop() first') return end
  local want = nil
  if type(names) == 'table' and #names > 0 then
    want = {}
    for _, n in ipairs(names) do want[n] = true end
  end
  local list = {}
  for _, p in ipairs(M.POINTS) do if not want or want[p[1]] then list[#list + 1] = p end end
  if #list == 0 then say('E', 'no such point: see beamngEarth_esselftest.POINTS') return end
  tour = { list = list, i = 1, results = {}, dts = {} }
  local env = rawget(_G, 'core_environment')
  if env and env.getTimeOfDay then
    local ok, tod = pcall(env.getTimeOfDay)
    if ok then tour.tod = tod end
  end
  local sky = rawget(_G, 'beamngEarth_sky')
  if sky and sky.getMode and sky.setMode then
    tour.skyMode = sky.getMode()
    pcall(sky.setMode, 'manual')      -- (the real sky would set the time back)
  end
  say('I', 'tour of ' .. #list .. ' points')
  startPoint()
end

function M.stop()
  if tour then
    say('W', 'tour stopped')
    finish()
  end
  waiting = nil
end

function M.onUpdate(dtReal)
  if waiting then
    waiting.t = waiting.t + (dtReal or 0)
    if waiting.t > M.STATUS_TIMEOUT_S then
      local w = waiting
      waiting = nil
      w.done(nil, 'no answer in ' .. M.STATUS_TIMEOUT_S .. ' s (an older server without es_status?)')
    end
  end
  if not tour then return end
  local dt = dtReal or 0
  tour.t = tour.t + dt
  local pt = tour.list[tour.i]
  if tour.phase == 'teleport' then
    if tour.ready then
      tour.phase, tour.t, tour.stable, tour.lastCount = 'settle', 0, 0, -1
    elseif tour.t > M.READY_TIMEOUT_S then
      tour.ready = true
      say('W', pt[1] .. ': the world was not ready in ' .. M.READY_TIMEOUT_S .. ' s: checking anyway')
    end
  elseif tour.phase == 'settle' then
    local api = mod('api')
    local list = api and api.loadedBuildings and api.loadedBuildings(nil, nil, 300, 2000)
    local count = list and #list or 0
    if count == tour.lastCount then tour.stable = tour.stable + dt else tour.stable, tour.lastCount = 0, count end
    if (tour.stable >= M.SETTLE_S and count > 0) or tour.t > M.SETTLE_MAX_S then
      tour.phase = 'check'
      checkHere(pt[1], function(r)
        tour.result = r
        tour.phase, tour.t, tour.dts = 'fps', 0, {}
      end)
    end
  elseif tour.phase == 'fps' then
    tour.dts[#tour.dts + 1] = dt
    if tour.t >= M.FPS_S then
      tour.result.fps = M.frameStats(tour.dts)
      setTod(M.TOD_DAY)
      tour.phase, tour.t = 'day', 0
    end
  elseif tour.phase == 'day' or tour.phase == 'night' then
    if tour.t >= M.SHOT_WAIT_S then
      local rel = M.SHOTS .. pt[1] .. '_' .. tour.phase
      local ok = createScreenshot2 and pcall(createScreenshot2, { filename = rel, writeJPG = true, superSampling = 1 })
      tour.result[tour.phase .. 'Shot'] = ok and (rel .. '.jpg') or nil
      if tour.phase == 'day' then
        setTod(M.TOD_NIGHT)
        tour.phase, tour.t = 'night', 0
      else
        printResult(pt[1], tour.result)
        tour.results[pt[1]] = tour.result
        tour.i = tour.i + 1
        startPoint()
      end
    end
  elseif tour.phase == 'done' then
    finish()
  end
end

-- Frame times with the setting on against off, point by point, from the two tours' reports.
function M.compare()
  local on, off = readJson(string.format(M.REPORT, 'on')), readJson(string.format(M.REPORT, 'off'))
  if not (on and off) then say('E', 'run a tour with the setting on and one with it off first') return nil end
  local rows = {}
  for _, p in ipairs(M.POINTS) do
    local a, b = on.results and on.results[p[1]], off.results and off.results[p[1]]
    if a and b and a.fps and b.fps and a.fps.p95 and b.fps.p95 then
      rows[#rows + 1] = { p[1], a.fps.fps, b.fps.fps, a.fps.p95, b.fps.p95 }
      say('I', string.format('%s: %.1f fps on, %.1f off; p95 %.1f ms on, %.1f off (%+.0f %%)', p[1], a.fps.fps, b.fps.fps,
        a.fps.p95, b.fps.p95, b.fps.p95 > 0 and (a.fps.p95 / b.fps.p95 - 1) * 100 or 0))
    end
  end
  return rows
end

return M
