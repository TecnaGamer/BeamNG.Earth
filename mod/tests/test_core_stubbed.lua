-- luajit mod/tests/test_core_stubbed.lua
-- Drives beamngEarth/core.lua through a whole session against stubbed engine globals and a
-- fake luasocket (protocol 4, docs/V1_3_SPEC.md E over docs/V1_2_DESIGN.md 7): connect -> hello ->
-- auto-teleport -> far tiles + swap groups -> gated terrain-follow in a governor heavy slot -> origin
-- rebase (two-phase, camera shift) -> far_done swap -> a restarted server in mesh near-visual mode
-- (terrain render disabled across imports) with satellite-textured tiles and the attribution line.
-- It checks the mod's own logic only; every engine call is a stub (see the report for what
-- still has to be verified in-game).
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
-- (the v1.3.1 block, 1024² at 2 m: these checks are written for it; the 1 m default: test_lattice / test_follow)
require('beamngEarth/lattice').configure(1024, 2.0)
require('beamngEarth/follow').configure()
require('beamngEarth/rebase').configure(2048)
require('beamngEarth/farfield').SPARE_MAX = 0 -- deletion timing as before; the spare pool: test_farfield_spares.lua
local framing = require('beamngEarth/framing')
local geodesy = require('beamngEarth/geodesy')
local follow = require('beamngEarth/follow')
local farfield = require('beamngEarth/farfield')
local crossover = require('beamngEarth/crossover')
local calls, objects = S.calls, S.objects

-- JSON stubs: payloads are opaque keys into a table on both directions
local wire = {}
local wireN = 0
function jsonEncode(msg) wireN = wireN + 1; wire['k' .. wireN] = msg; return 'k' .. wireN end
function jsonDecode(s) return wire[s] end

------------------------------------------------------------------------------------------
-- vehicle stub. A frame is onUpdate -> physics -> onPreRender (main.lua:819-824, 920).
-- setClusterPosRelRot is applied by the physics step `engineLag` frames later (0 = the same frame),
-- or at once with engineLag = 'sync'.

local frameNo, simRunning = 0, true
local veh = { id = 1, pos = vec3(0, 0, 0.5), vel = vec3(0, 0, 0), engineLag = 0, queue = {}, cmds = {} }
function veh:getID() return self.id end
function veh:getPosition() return vec3(self.pos.x, self.pos.y, self.pos.z) end
function veh:getVelocity() return self.vel end
function veh:getDirectionVector() return vec3(0, 1, 0) end
function veh:setClusterPosRelRot(node, x, y, z, qx, qy, qz, qw)
  S.count('setClusterPosRelRot')
  self.lastCluster = { node = node, x = x, y = y, z = z, qx = qx, qy = qy, qz = qz, qw = qw }
  if self.engineLag == 'sync' then self.pos = vec3(x, y, z)
  else self.queue[#self.queue + 1] = { pos = vec3(x, y, z), due = frameNo + self.engineLag } end
end
local physicsLog = {} -- world state seen by the physics step that applies a move
function veh:physics()
  if not simRunning then return end
  local keep = {}
  for _, q in ipairs(self.queue) do
    if q.due <= frameNo then
      self.pos = q.pos
      local tbo = scenetree.findObject('bngEarthTerrain')
      physicsLog[#physicsLog + 1] = { frame = frameNo, terrainX = tbo and tbo.pos.x, pos = q.pos }
    else
      keep[#keep + 1] = q
    end
  end
  self.queue = keep
end
function veh:applyClusterVelocityScaleAdd(node, scale) S.count('zeroVelocity'); if scale == 0 then self.vel = vec3() end end
function veh:setOriginalTransform(x, y, z, qx, qy, qz, qw) S.count('setOriginalTransform'); self.orig = { x, y, z, qx, qy, qz, qw } end
function veh:getSpawnWorldOOBB()
  return { getMatrix = function() return { toQuatF = function() return { x = 0, y = 0, z = 0, w = 1 } end } end }
end
function veh:queueLuaCommand(s) self.cmds[#self.cmds + 1] = s end
function getPlayerVehicle() return veh end
function getAllVehicles() return { veh } end
spawn = { safeTeleport = function(v, pos) S.count('safeTeleport'); v.pos = vec3(pos.x, pos.y, pos.z) end }
commands = { isFreeCamera = function() return false end }
local skyLoc = nil
core_celestial = { setLocation = function(lat, lon) skyLoc = { lat, lon } end }
-- the rendering camera (core/camera.lua getPositionXYZ / getForwardXYZ / getFovDeg): behind the car, looking +x
core_camera = {
  getPositionXYZ = function() return veh.pos.x - 6, veh.pos.y, veh.pos.z + 2 end,
  getForwardXYZ = function() return 1, 0, 0 end,
  getFovDeg = function() return 65 end,
}

-- camera: an orbit camera with world-space history, reached through core/cameraUpdate's `contexts`
local orbit = setmetatable({ camLastPos2 = vec3(), camLastTargetPos = vec3(), camRot = vec3(0, -12, 0) }, {})
local camData = { pos = vec3(), prevPos = vec3(), vehPos = vec3(), prevVehPos = vec3(), vel = vec3() }
local contexts = { main = { camData = camData, finalCameraData = { pos = vec3() }, lastValidData = { pos = vec3() },
  vehicleCamerasCache = { [1] = { cameras = { orbit = orbit } } }, globalCamerasCache = {} } }
package.loaded['core/cameraUpdate'] = { onPreRender = function() return contexts end }
-- what the camera would hold after rendering a frame behind the car (driving east)
local function cameraFollows()
  local p = veh.pos
  orbit.camLastPos2 = vec3(p.x - 1.5, p.y, p.z + 1)
  orbit.camLastTargetPos = vec3(p.x, p.y, p.z + 1)
  camData.pos = vec3(p.x, p.y, p.z)
end

local uiText = {} -- every string the window drew in the last frame
ui_imgui = setmetatable({
  TextUnformatted = function(t) uiText[#uiText + 1] = t end,
  Begin = function() uiText = {}; return true end,
  BoolPtr = function(v) return { [0] = v } end,
  DoublePtr = function(v) return { [0] = v } end,
  FloatPtr = function(v) return { [0] = v } end,
  Button = function() return false end,
}, { __index = function() return function() end end })

------------------------------------------------------------------------------------------
-- fake luasocket + scripted server

local server = { inbox = framing.newReassembler(), sent = {}, toClient = '' }
local function serverSend(msg) server.toClient = server.toClient .. framing.encode(jsonEncode(msg)) end
local function received(typ)
  local r = {}
  for _, m in ipairs(server.sent) do if m.type == typ then r[#r + 1] = m end end
  return r
end
local function last(typ) local r = received(typ); return r[#r] end

math.randomseed(7)
package.preload['socket'] = function()
  local socket = {}
  function socket.gettime() return os.clock() end
  function socket.tcp()
    local c = {}
    function c:settimeout() end
    function c:connect() return 1 end
    function c:setoption() end
    function c:getpeername() return '127.0.0.1', 47613 end
    function c:close() end
    function c:send(data, i)
      i = i or 1
      server.inbox:feed(data:sub(i))
      while true do
        local p = server.inbox:pop()
        if not p then break end
        server.sent[#server.sent + 1] = jsonDecode(p)
      end
      return #data
    end
    function c:receive(n)
      -- deliver a random-sized slice so frames arrive split across frames
      local k = math.min(#server.toClient, math.random(0, 40))
      local chunk = server.toClient:sub(1, k)
      server.toClient = server.toClient:sub(k + 1)
      if server.failErr and server.toClient == '' then
        local err = server.failErr
        server.failErr = nil -- one-shot: the next connection works again
        return nil, err, chunk
      end
      return nil, 'timeout', chunk
    end
    return c
  end
  return socket
end

------------------------------------------------------------------------------------------
-- the session

local core = require('beamngEarth/core')

do
  local translations = require('beamngEarth/i18n')
  local originalLanguage, originalCritical, originalRevision = translations.language, translations.critical, translations.revision
  local originalFormat = string.format
  local translateCalls, formatCalls, language, recovered = 0, 0, 'fallback', false
  translations.language = function()
    if recovered then
      translations.revision = translations.revision + 1
      language, recovered = 'recovered', false
    end
    return language
  end
  translations.critical = function(_, _, fallback)
    translateCalls = translateCalls + 1
    return language .. ' ' .. fallback
  end
  string.format = function(...)
    formatCalls = formatCalls + 1
    return originalFormat(...)
  end
  local info = { current = '1.0', latest = '2.0', status = { state = 'progress', text = 'Downloading', done = 0, total = 4 * 1048576 } }
  local copy = core._updateNoticeCopy(info)
  local initialTranslations, initialFormats = translateCalls, formatCalls
  for _ = 1, 999 do assert(core._updateNoticeCopy(info) == copy) end
  assert(translateCalls == initialTranslations and formatCalls == initialFormats)
  info.status.done = 2 * 1048576 + 1
  assert(core._updateNoticeCopy(info).statusLine == 'Downloading 2 of 4 MB')
  assert(formatCalls == initialFormats + 1 and translateCalls == initialTranslations)
  info.status.done = info.status.done + 1
  core._updateNoticeCopy(info)
  assert(formatCalls == initialFormats + 1, 'sub-MB changes do not reformat the displayed count')
  info.status = nil
  assert(core._updateNoticeCopy(info).statusLine == nil, 'completed or replaced statuses do not linger')
  info.latest, info.current, info.dev = '3.0', '1.5', true
  assert(core._updateNoticeCopy(info).release:find('development build 3.0', 1, true))
  translations.revision, language = translations.revision + 1, 'changed'
  info.status = { state = 'progress', checking = true, done = 0, total = 0 }
  assert(core._updateNoticeCopy(info).statusLine == 'changed Asking GitHub...')
  recovered = true
  assert(core._updateNoticeCopy(info).statusLine == 'recovered Asking GitHub...')
  translations.language, translations.critical, translations.revision = originalLanguage, originalCritical, originalRevision
  string.format = originalFormat
  core._updateNoticeCache = nil
  print(('update notice: %d translations and %d formats over 1,000 unchanged frames'):format(initialTranslations, initialFormats))
  T.check(initialTranslations == 5 and initialFormats == 2, 'update notice cache populated once')
end

T.check(not core.autodriveReady(), 'Autodrive waits for a connected session and committed block')
local gps = require('beamngEarth/gps')
local gpsUpdate, gpsFrames = gps.update, {}
gps.update = function(anchor, player)
  if anchor and player then
    gpsFrames[#gpsFrames + 1] = { frame = frameNo, anchor = anchor, player = vec3(player.x, player.y, player.z),
      vehicle = vec3(veh.pos), lagProbe = core._state().lagProbe ~= nil }
  end
  return gpsUpdate(anchor, player)
end
-- (and roads: what lies on the tracks is not looked at in such a frame, nor while the 3D map shows another place)
local roadsUpdate, railsWrong, railsHeld = require('beamngEarth/roads').update, 0, 0
require('beamngEarth/roads').update = function(...)
  local held = require('beamngEarth/roads').railsHeld
  if held ~= (core._state().lagProbe ~= nil or core._state().viewFrame ~= nil) then railsWrong = railsWrong + 1 end
  if held then railsHeld = railsHeld + 1 end
  return roadsUpdate(...)
end
local function gpsConsistent(from, label)
  local checked, bad = 0, 0
  for i = from + 1, #gpsFrames do
    local f = gpsFrames[i]
    checked = checked + 1
    local dx, dy, dz = f.player.x - f.vehicle.x, f.player.y - f.vehicle.y, f.player.z - f.vehicle.z
    if f.lagProbe or dx * dx + dy * dy + dz * dz > 1 then bad = bad + 1 end
  end
  T.check(checked > 0 and bad == 0, label .. ': GPS receives fresh positions only after the origin move is visible')
end
require('beamngEarth/statusbar').enabled = false   -- its own test: test_statusbar.lua (these count text draws)
-- the governor's wall clock: 16 ms per frame (deterministic heavy-slot timing)
local wallNow = 0
core._governor().clock = function() return wallNow end
local preRenderLog = {} -- what the camera would see: car position + orbit history at onPreRender
local function frame(paused)
  frameNo = frameNo + 1
  wallNow = wallNow + 16
  simRunning = not paused
  local dtSim = paused and 0 or 0.05
  core.onUpdate(0.05, dtSim)
  veh:physics()
  core.onPreRender(0.05, dtSim)
  preRenderLog[frameNo] = { car = vec3(veh.pos), last2 = vec3(orbit.camLastPos2), terrainX = scenetree.findObject('bngEarthTerrain').pos.x }
end
local function frames(n) for _ = 1, n do frame() end end
local function pumpUntil(cond, max)
  for _ = 1, max or 400 do
    if cond() then return true end
    frame()
  end
  return cond()
end
local SQ = follow.SQUARE_SIZE
local function terrainMsg(cx, cy, path, zBase)
  return { cx = cx, cy = cy, heightmap = path, size = 1024, squareSize = SQ, zBase = zBase or 1100, maxHeight = 3500 }
end

core.onExtensionLoaded() -- a level is "loaded": our level -> flat ground + activate
T.check(calls.importMaps == 1, 'flat terrain imported on level start')
T.check(scenetree.theLevelInfo.visibleDistance == 100000, 'visibleDistance 100 km')
local tb = scenetree.findObject('bngEarthTerrain')
T.check(tb and tb.fields.materialTextureSet == 'beamngEarthTerrainMaterialTextureSet', 'terrain uses our texture set')
T.check(tb and tb.lastImport.mats[1] == 'beamngEarthDirt' and tb.lastImport.maps[1].material == 'beamngEarthDirt', 'material list + layer map')
T.check(tb and tb.lastImport.maps[1].path:match('beamngEarth_layer_1024%.png$') ~= nil, '1024 layer map')
T.check(tb and tb.lastImport.path:match('beamngEarth_flat_1024%.png$') ~= nil, '1024 flat heightmap')
T.check(tb and tb.lastImport.flip == false, 'flipY false')
T.check(tb and tb.lastImport.sq == SQ and tb.pos.x == -1024 and tb.pos.y == -1024, 'flat block 2048 m centred on the origin')

frames(3)
T.check(#received('hello') == 1 and received('hello')[1].protocol == 4 and received('hello')[1].format == 4,
  'hello (protocol 4, format 4: the newest the mod reads) sent on connect')
T.check(received('hello')[1].deckPieces == 1, 'split deck capability sent on connect')
T.check(received('hello')[1].turbineGeo == 1, 'far turbine geotile capability sent on connect')
T.check(calls.safeTeleport == 1, 'player placed on flat ground')

-- capture the mod's warnings (the stub log() drops everything)
local warnings = {}
local stubLog = log
log = function(level, tag, text) if level == 'W' then warnings[#warnings + 1] = tostring(text) end end
local function warned(pat)
  for _, w in ipairs(warnings) do if w:match(pat) then return true end end
  return false
end
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 3, serverVersion = '0.4.0', sessionId = 's1', farFormat = 'cdae',
  material = 'bngEarthFar_v3', nearVisual = 'terrain', attribution = 'Imagery: test credits; Elevation: test',
  apiCaps = { 'placeDetails', 7, string.rep('x', 40) } })
T.check(pumpUntil(function() return #received('prepare_anchor') == 1 end), 'auto-teleport requested in our level')
do -- the hello's apiCaps reach api.has (Codex r1 P1 on #1566: the scalar-only hello snapshot dropped the list)
  local caps = core.apiCaps()
  T.check(caps and #caps == 1 and caps[1] == 'placeDetails', 'hello: apiCaps kept (strings only, bounded), not just scalars')
  caps[1] = 'x'
  T.check(core.apiCaps()[1] == 'placeDetails', 'hello: apiCaps() hands out a copy')
end
do -- the level start's teleport is the first recent place (places.lua; no file API here: memory only)
  local r = require('beamngEarth/places').recentList()[1]
  T.check(r and r.kind == 'start' and r.lat == 36.596718 and r.lon == -118.169991,
    'recent places: the level start recorded')
end
local function uiShows(pat)
  for _, t in ipairs(uiText) do if tostring(t):match(pat) then return true end end
  return false
end
frames(1)
T.check(uiShows('Imagery: test credits'), 'the server\'s attribution line is shown (hello.attribution)')
T.check(not warned('material'), 'hello: the server\'s far-tile material is the one the mod ships')
T.check(crossover.cells() == 32 and farfield.stats().exactLevel == -2,
  'FORMAT 3 hello (no cells): 32-cell tiles, exact level L-2 (v1.3.1)')
local req = received('prepare_anchor')[1]
do -- the default start's anchor on its grid (geodesy.snapAnchor), the car at its real spot in that frame
  local geo = require('beamngEarth/geodesy')
  T.near(req.lat, 36.6, 1e-9, 'default lat: snapped'); T.near(req.lon, -118.17, 1e-9, 'default lon: snapped')
  local e, n = geo.newAnchor(36.6, -118.17):geodeticToEnu(36.596718, -118.169991, 0)
  T.near(req.px, e, 1e-6, 'the start spot east of the anchor'); T.near(req.py, n, 1e-6, '... and north')
  T.check(req.cx == 0 and req.cy == -256, 'teleport terrain centred on the block round the spot')
end

scenetree.PostFxMotionBlur = { strength = 0.3 } -- the player's motion blur setting
serverSend({ type = 'anchor_ready', requestId = req.requestId, anchorId = 1, lat = req.lat, lon = req.lon, groundZ = 1180,
  terrain = terrainMsg(0, 0, '/temp/beamngEarth/s1/hm_1_0_0.png', 1100) })
T.check(pumpUntil(function() return #received('commit_anchor') == 1 end), 'commit_anchor sent')
T.check(scenetree.PostFxMotionBlur.strength == 0, 'teleport: motion blur off in the commit frame (no full-screen smear)')
T.check(received('commit_anchor')[1].anchorId == 1, 'commit anchorId')
local ct = last('commit_terrain')
T.check(ct and ct.anchorId == 1 and ct.cx == 0 and ct.cy == 0, 'commit_terrain for the anchor terrain')
T.check(veh.pos.x == 0 and veh.pos.y == 0 and veh.pos.z > 1181, 'player lifted above the new origin in the commit frame')
T.check(calls.zeroVelocity == 1, 'lifted player has zero velocity')
frames(5)
T.check(scenetree.PostFxMotionBlur.strength == 0.3, 'teleport: motion blur restored a few frames later')
T.check(tb.pos.x == -1024 and tb.pos.y == -1024 and tb.pos.z == 1100, 'block position = (cx-1024, cy-1024, zBase)')
T.check(tb.lastImport.sq == 2.0 and tb.lastImport.maxH == 3500, 'importMaps squareSize 2.0 + height')
T.check(pumpUntil(function() return calls.safeTeleport == 2 end, 10), 'teleport placement')
T.near(veh.pos.z, 1181, 1e-9, 'placed at groundZ + 1')

do  -- the update notice's status line (catalog or server text) never reaches an ImGui format: TextWrapped('%s', s)
    -- hands s to the native call as its format, so a '%' in it would be read (Codex r1 P2 on #1484)
  local formats, wrapPushed, origWrapped, origPush = {}, 0, rawget(ui_imgui, 'TextWrapped'),
    rawget(ui_imgui, 'PushTextWrapPos')
  rawset(ui_imgui, 'TextWrapped', function(fmt, ...)
    formats[#formats + 1] = select('#', ...) > 0 and tostring(select(1, ...)) or fmt
    uiText[#uiText + 1] = formats[#formats]
  end)
  rawset(ui_imgui, 'PushTextWrapPos', function() wrapPushed = wrapPushed + 1 end)
  for _, k in ipairs({ 'WindowFlags_AlwaysAutoResize', 'WindowFlags_NoCollapse', 'WindowFlags_NoSavedSettings',
    'WindowFlags_NoTitleBar' }) do rawset(ui_imgui, k, 0) end   -- (the stub's flags are functions: no sum)
  local line = 'Fehler: 100% %s %n %d'
  serverSend({ type = 'update', latest = '9.9.9', current = '1.0.0', url = '', checkedDownload = true })
  serverSend({ type = 'update_status', state = 'error', text = line, offerVersion = '9.9.9' })
  T.check(pumpUntil(function() return uiShows('100%% %%s') end, 200), 'update notice: the status line is drawn')
  local fmtSink = false
  for _, f in ipairs(formats) do if f:find(line, 1, true) then fmtSink = true end end
  T.check(not fmtSink and wrapPushed > 0, 'update notice: the status line is drawn unformatted and still wrapped')
  rawset(ui_imgui, 'TextWrapped', origWrapped); rawset(ui_imgui, 'PushTextWrapPos', origPush)
  require('beamngEarth/settings').set('updateDismissed', '9.9.9')   -- (later window checks see no notice)
  frames(1)
end

do  -- "Update now" downloads only the version the notice shows (PR #1484 slice c; Codex r1 P2-7)
  local labels, press = {}, nil
  local origButton = rawget(ui_imgui, 'Button')
  rawset(ui_imgui, 'Button', function(label)
    labels[#labels + 1] = tostring(label)
    if press and tostring(label):find(press, 1, true) then press = nil; return true end
    return false
  end)
  local function drawn() labels = {}; frames(1) end
  local function button(id) for _, l in ipairs(labels) do if l:find(id, 1, true) then return true end end return false end
  local function shows(text) for _, t in ipairs(uiText) do if tostring(t):find(text, 1, true) then return true end end end
  local before = #received('update_now')
  -- an older server (no checkedDownload) does not check the version: the releases page only
  serverSend({ type = 'update', latest = '10.0.0', current = '1.0.0', url = '' })
  frames(3); drawn()
  T.check(button('###bngeReleasePage') and not button('###bngeUpdateNow'),
    'update notice: no Update now when the server does not pin the version')
  serverSend({ type = 'update', latest = '10.0.0', current = '1.0.0', url = '', checkedDownload = true })
  frames(3); drawn()
  T.check(button('###bngeUpdateNow'), 'update notice: Update now when the server pins the version')
  press = '###bngeUpdateNow'
  frames(3)
  local asked = received('update_now')
  T.check(#asked == before + 1 and asked[#asked].version == '10.0.0', 'update_now carries the version the notice shows')
  -- a status for another version, or one without a version, is not this notice's
  serverSend({ type = 'update_status', state = 'error', text = 'status-of-another-version', offerVersion = '9.0.0' })
  serverSend({ type = 'update_status', state = 'error', text = 'status-without-a-version' })
  frames(3); drawn()
  T.check(not shows('status-of-another-version') and not shows('status-without-a-version'),
    'update notice: statuses of other versions are not shown')
  -- the release changed: the server says so and offers the new one; the notice keeps saying why it changed
  serverSend({ type = 'update_status', state = 'error', text = 'The available BeamNG.Earth version changed. Review the current update and try again.', offerVersion = '10.0.0',
    reason = 'offer_changed' })
  serverSend({ type = 'update', latest = '10.0.1', current = '1.0.0', url = '', checkedDownload = true })
  frames(3); drawn()
  T.check(shows('10.0.1') and shows('The available BeamNG.Earth version changed'),
    'update notice: the new version is shown with the reason it changed')
  T.check(button('###bngeUpdateNow'), 'update notice: the new version can be chosen')
  press = '###bngeUpdateNow'
  frames(3)
  asked = received('update_now')
  T.check(asked[#asked].version == '10.0.1', 'update_now carries the newly shown version')
  rawset(ui_imgui, 'Button', origButton)
  require('beamngEarth/settings').set('updateDismissed', '10.0.1')
  frames(1)
end

do  -- the deck guard (deckguard.lua): the server's spans for the current anchor taken, its frame step without an error
  local st = core._state()
  T.check(received('hello')[1].deckGuard == 1, 'hello.deckGuard: the server sends deck_spans')
  serverSend({ type = 'deck_spans', anchorId = st.anchorId, cx = 0, cy = 0, r = 1200, spans = { { 10, 0, 70, 0 } },
    abut = { 3 } })
  frames(3)
  T.check(#st.deck.spans == 1 and st.deck.aid == st.anchorId, 'deck_spans taken for the current anchor')
  T.check(not core._deckFailed and st.deck.stats.looks > 0, 'the deck guard looks in the frame without an error')
end

-- far tiles: loaded hidden within the governor budget, shown by their swap group
local farKeys = {}
for i = 1, 5 do
  serverSend({ type = 'far_tile', anchorId = 1, key = '1_' .. i .. '_0', level = 1, shape = '/temp/beamngEarth/s1/far_1_1_' .. i .. '_0.cdae',
    pos = { 3000 + i, 0, 1000 }, err = 0.8, state = 'group' })
  farKeys[i] = '1_' .. i .. '_0'
end
T.check(pumpUntil(function() return (calls.createObject_TSStatic or 0) == 5 end), 'far tiles spawned')
for _, o in ipairs(S.liveOf('TSStatic')) do T.check(o.hidden, 'loaded hidden until the swap') end
serverSend({ type = 'far_swap', anchorId = 1, id = 1, add = farKeys, remove = {}, dIn = 0, dOut = 0 })
serverSend({ type = 'far_done', anchorId = 1, count = 5 })
T.check(pumpUntil(function() return farfield.stats().live == 5 end), 'swap group shown')
for _, o in ipairs(S.liveOf('TSStatic')) do
  T.check(not o.hidden, 'far tile shown')
  T.check(o.fields.collisionType == 'None', 'far tile collisionType None')
  T.check(o.name:match('^bngEarthFar_%d+_1_%d_0$') ~= nil, 'far tile name sanitized: ' .. o.name)
end
serverSend({ type = 'far_remove', anchorId = 1, key = '1_5_0' })
T.check(pumpUntil(function() return #S.liveOf('TSStatic') == 4 end, 50), 'far_remove applied')

-- poses at ~2 Hz, with velocity
veh.vel = vec3(20, 1, 0)
local p0 = #received('pose')
frames(20) -- 1 s
local np = #received('pose') - p0
T.check(np >= 1 and np <= 3, 'pose rate ~2 Hz (' .. np .. ' in 1 s)')
local pose = last('pose')
T.check(pose.anchorId == 1 and pose.lat and pose.lon and pose.vx == 20 and pose.vy == 1, 'pose fields incl. vx, vy')
T.check(pose.cam and pose.cam.fx == 1 and pose.cam.fovDeg == 65 and pose.cam.x == veh.pos.x - 6, 'pose carries the camera (protocol 3)')

------------------------------------------------------------------------------------------
-- terrain-follow (same anchor)
local imports = calls.importMaps
local clusterMoves = calls.setClusterPosRelRot
veh.pos = vec3(290, 0, 1200)
frames(5)
T.check(#received('prepare_terrain') == 0, 'below 300 m: no terrain request')
local velWas = veh.vel
veh.pos, veh.vel = vec3(305, 0, 1200), vec3(0 / 0, 0 / 0, 0)    -- an unstable car (NaN), before the game resets it
frames(5)
T.check(#received('prepare_terrain') == 0, 'a NaN speed: no terrain request')
veh.pos, veh.vel = vec3(290, 0, 1200), velWas
veh.pos = vec3(301, 0, 1200)
T.check(pumpUntil(function() return #received('prepare_terrain') == 1 end, 5), 'prepare_terrain past 300 m')
local pt = received('prepare_terrain')[1]
T.check(pt.anchorId == 1 and pt.cx == 256 and pt.cy == 0, 'target = snap256(player + 4 s * v) = (256, 0)')
frames(101) -- a real pending request passes the five-second health threshold
T.check(not core.serverHealthy(), 'late terrain prefetch still marks normal server health unhealthy')
-- (the STUCK_S guess is the guard's own: a CPU-bound build sends no progress. The warning distance Autodrive and the banner
-- go by keeps its healthy cap until the request is TERRAIN_LATE_MAX_S old or an error came, Codex stallfix #9)
T.check(core._state().guard.warnCap ~= nil, 'a block late past STUCK_S without progress: the warning keeps its healthy cap')
T.check(core.autodriveReady(), 'late prefetch leaves the existing block usable by Autodrive')
T.check(core._state().guard.mode ~= 'hold' and calls.importMaps == imports,
  'the existing terrain stays loaded and the distant edge guard does not hold')
-- the guard at the edge while the block is late: the server answers (connected, no terrain_error), so the banner says
-- the ground is still building (info), never the red "until the server answers terrain requests again" (tq187)
local edgeguardM, bannerM = require('beamngEarth/edgeguard'), require('beamngEarth/banner')
local egUpdate = edgeguardM.update
local function guardAs(mode)
  edgeguardM.update = function(g) g.mode = mode; return mode end
  frames(1)
  edgeguardM.update = egUpdate
  return bannerM.current()
end
local bs = guardAs('hold')
T.check(bs.level == 'info' and bs.text:find('Next ground is still building', 1, true) ~= nil
  and not bs.text:find('answers terrain requests', 1, true) and not bs.text:find('resume', 1, true),
  'late block, server answering, held: the calm building line (' .. tostring(bs.level) .. ': ' .. tostring(bs.text) .. ')')
bs = guardAs('warn')
T.check(bs.level == 'info' and bs.text == 'Next ground is still building',
  'late block, server answering, near the edge: info (' .. tostring(bs.text) .. ')')
-- ... a server that sent nothing at all for TERRAIN_SILENT_S since the request does not answer: the red edge line (the
-- wording only: Autodrive and the guard's health do not use the silence)
do
  local s_ = core._state()
  local tp = s_.terrainPending
  local sent, heard = tp.sentAt, s_.serverHeardAt
  tp.sentAt, s_.serverHeardAt = s_.clock - core.TERRAIN_SILENT_S - 10, s_.clock - core.TERRAIN_SILENT_S - 5
  bs = guardAs('hold')
  T.check(bs.level == 'error' and bs.text:find('answers terrain requests again', 1, true) ~= nil,
    'a silent server at the edge: the red edge line (' .. tostring(bs.text) .. ')')
  tp.sentAt, s_.serverHeardAt = sent, heard
  frames(1)
  T.check(core.autodriveReady(), '... a message since the request: answering again')
end
-- a late block on a server that reports progress (load_progress, terrain_*) is not stuck: normal health holds while it
-- comes; it ends STUCK_S after the last one (tq187 C2)
local ptFirstId
do
  local function progress()
    serverSend({ type = 'load_progress', anchorId = 1, ground = { 1, 1 }, roads = { 3, 9 }, trees = { 0, 4 },
      far = { 5, 5 }, net = { 2, 1.5, 0.4, '', false } })
  end
  for _ = 1, 8 do progress(); frames(20) end
  T.check(core.serverHealthy(), 'late block with load_progress every second: healthy (late, not stuck)')
  frames(120)
  T.check(not core.serverHealthy(), '... six seconds after the last progress: unhealthy again')
  -- only the request's own progress counts (Codex stallfix #9): far tiles and roads counting (no downloads), another
  -- anchor's progress, other terrain_* messages keep a hung request unhealthy
  for _ = 1, 8 do
    serverSend({ type = 'load_progress', anchorId = 1, ground = { 1, 1 }, roads = { 3, 9 }, trees = { 0, 4 },
      far = { 5, 5 }, net = { 0, 0, 0, '', false } })
    serverSend({ type = 'load_progress', anchorId = 7, ground = { 1, 1 }, roads = { 3, 9 }, trees = { 0, 4 },
      far = { 5, 5 }, net = { 2, 1.5, 0.4, '', false } })
    serverSend({ type = 'terrain_ready_set', anchorId = 1, centres = {} })
    frames(20)
  end
  T.check(not core.serverHealthy(), 'unrelated progress (no downloads, another anchor, terrain_ready_set): still stuck')
  -- ... and a request unanswered for TERRAIN_LATE_MAX_S is stuck whatever comes
  local tp = core._state().terrainPending
  local sent = tp.sentAt
  tp.sentAt = core._state().clock - (core.TERRAIN_LATE_MAX_S or 120) - 1
  local nPt9 = #received('prepare_terrain')
  for _ = 1, 3 do progress(); frames(20) end
  T.check(not core.serverHealthy(), 'unanswered for TERRAIN_LATE_MAX_S with downloads reported: stuck')
  T.check(core._state().guard.warnCap == nil, '... the warning loses its healthy cap')
  -- bounded recovery: a request unanswered for TERRAIN_LATE_MAX_S is sent again once (a new id, the same block), never
  -- more for it (here already by the silence check above set its age past the limit)
  local function since()
    local n, found = 0, false
    for _, m in ipairs(received('prepare_terrain')) do
      if found then n = n + 1 end
      if m.requestId == pt.requestId then found = true end
    end
    return n
  end
  local re = last('prepare_terrain')
  T.check(since() == 1 and re.requestId ~= pt.requestId and re.cx == pt.cx and re.cy == pt.cy
    and tp.requestId == re.requestId and tp.prevId == pt.requestId,
    string.format('unanswered for TERRAIN_LATE_MAX_S: sent again once, the same block (%d)', since()))
  frames(60)
  T.check(since() == 1 and #received('prepare_terrain') == nPt9, '... once only')
  ptFirstId, pt = pt.requestId, re
  tp.sentAt = sent
end
-- (to its first id: an answer to the request before its re-send is taken)
serverSend({ type = 'terrain_error', requestId = ptFirstId, error = 'fixture terrain failure' })
-- (the fake socket delivers a random 0..40-byte slice per frame: a frame can take more than one frame to arrive)
T.check(pumpUntil(function() return core._state().terrainErrorAt ~= nil end, 20), 'the terrain_error arrives')
T.check(not core.autodriveReady(), 'an actual terrain error still holds Autodrive')
bs = guardAs('hold')
T.check(bs.level == 'error' and bs.text:find('answers terrain requests again', 1, true) ~= nil,
  'a terrain error at the edge: the red edge line (' .. tostring(bs.text) .. ')')
T.check(pumpUntil(function() return last('prepare_terrain').requestId ~= pt.requestId end, 120),
  'terrain error is retried through the normal request lifecycle')
pt = last('prepare_terrain')
-- the retry still unanswered past ERROR_HOLD_S: the error hold stays until usable terrain arrives (Codex stallfix #9)
do
  local errAt = core._state().terrainErrorAt
  T.check(pumpUntil(function() return core._state().clock - errAt > 12 end, 400), 'twelve seconds after the error')
  T.check(core._state().terrainPending and core._state().terrainPending.requestId == pt.requestId,
    '... its retry still pending')
  T.check(not core.autodriveReady(), 'terrain error, retry unanswered past ERROR_HOLD_S: Autodrive still held')
end
-- a refresh of the block (a repaint, the graded one) before the request's answer: kept for it, not dropped; the answer
-- that follows (an older revision it captured) does not replace it (Codex stallfix #8, client half)
serverSend({ type = 'terrain_refresh', anchorId = 1, cx = 256, cy = 0,
  heightmap = '/temp/beamngEarth/s1/hm_1_256_0r.png', size = 1024, squareSize = SQ, zBase = 1110, maxHeight = 1024, q = 1 / 64 })
frames(10)
T.check(core._state().terrainPending and not core._state().terrainPending.ready, 'a refresh is no answer: still pending')
serverSend({ type = 'terrain_ready', requestId = pt.requestId, anchorId = 1, cx = 256, cy = 0,
  heightmap = '/temp/beamngEarth/s1/hm_1_256_0.png', size = 1024, squareSize = SQ, zBase = 1110, maxHeight = 1024, q = 1 / 64 })
frames(40)
T.check(core.autodriveReady(), 'a successful terrain reply clears the error hold')
T.check(calls.importMaps == imports, 'ready but below 450 m: no commit yet')
local farBefore = {}
for _, o in ipairs(S.liveOf('TSStatic')) do farBefore[o.id] = o:getPosition() end
veh.pos = vec3(451, 0, 1200)
frames(20)
T.check(calls.importMaps == imports, 'past 450 m, but the strip the move uncovers has no live tiles: commit gated')
-- the server streams the L0 tiles under the block (class 0); the west column is what the move uncovers
local col = {}
for j = -4, 3 do
  serverSend({ type = 'far_tile', anchorId = 1, key = '0_-4_' .. j, level = 0, shape = '/temp/beamngEarth/s1/far_1_0_-4_' .. j .. '.cdae',
    pos = { -1024, j * 256, 1100 }, err = 0.2, sink = 1.0, state = 'group' })
  col[#col + 1] = '0_-4_' .. j
end
serverSend({ type = 'far_swap', anchorId = 1, id = 2, add = col, remove = {}, dIn = 0, dOut = 0 })
T.check(pumpUntil(function() return farfield._tile('0_-4_0') ~= nil end, 300), 'covered L0 tiles swapped in')
local colObj = objects[farfield._tile('0_-4_0').id]
T.check(colObj.hidden, 'W edge ring tile under the block: hidden (all block ground)')
local neObj = objects[farfield._tile('0_-4_3').id]
T.check(not neObj.hidden and neObj.pos.z <= 1100 - 1.0, 'NW corner tile (N strip under-floor): shown, sunk at least by its sink')
-- every block import drops the grass on the block: loadBlock asks for its rebuild right after the
-- import, in the same call (groundcover.lua, docs/ARCHITECTURE.md "Ground surfaces")
local gcmod = require('beamngEarth/groundcover')
local gcOrig, gcAt = gcmod.afterBlockChange, {}
gcmod.afterBlockChange = function() gcAt[#gcAt + 1] = calls.importMaps; return gcOrig() end
T.check(tb.renderEnabled == nil and (calls.setRenderEnabled or 0) == 0, 'terrain mode: the block is drawn, render flag never touched')
core.PHOTOLESS_FAR_GROUND = true  -- (the opt-in far ground under a photo-less block; off by default: checked below)
-- (the block before's photo still on the block's material: a photo-less block elsewhere must not keep it, drawn where
-- the block has moved)
local terrainmod = require('beamngEarth/terrain')
local blockMat = scenetree.findObject(terrainmod.MATERIAL)
if not blockMat then
  blockMat = S.newObject('TerrainMaterial'); blockMat.name = terrainmod.MATERIAL; objects[blockMat.id] = blockMat
end
blockMat:setField('baseColorBaseTex', 0, '/before.jpg')
core.setNearVisual('detail')  -- its ready block has no base photo
T.check(pumpUntil(function() return calls.importMaps == imports + 1 end, 100), 'terrain-follow commit once the strip is live')
T.check(#gcAt == 1 and gcAt[1] == imports + 1, 'grass rebuild requested once, right after the import')
gcmod.afterBlockChange = gcOrig
T.check(core._governor():isHeavyFrame(), 'the commit ran in a governor heavy slot')
T.check(colObj.pos.z == 1100 and not colObj.hidden, 'uncovered strip tile at true height in the commit frame')
T.check(tb.lastImport.maxH == 1024, 'maxHeight = q * 65536')
T.check(tb.pos.x == 256 - 1024 and tb.pos.y == -1024 and tb.pos.z == 1110, 'block moved to (cx-1024, cy-1024, zBase)')
T.check(tb.lastImport.path == '/temp/beamngEarth/s1/hm_1_256_0r.png',
  'imported the prepared heightmap (the refresh that came before its answer)')
ct = last('commit_terrain')
T.check(ct.anchorId == 1 and ct.cx == 256 and ct.cy == 0, 'commit_terrain sent')
T.check(calls.setClusterPosRelRot == clusterMoves and veh.pos.x == 451, 'terrain-follow does not move vehicles')
for id, p in pairs(farBefore) do T.check(objects[id].pos.x == p.x, 'terrain-follow does not move far tiles') end
T.check(not tb.renderEnabled and farfield.rawView(), 'missing base: collision moved but far tiles draw the ground')
T.check(blockMat:getField('baseColorBaseTex') == terrainmod.LEVEL_BASE.tex and terrainmod.base() == nil,
  "missing base: the level's flat base, not the block before's photo where the block has moved")
veh.vel = vec3(58, 0, 0)
serverSend({ type = 'block_base', anchorId = 1, cx = 0, cy = 0, base = '/old.jpg', baseSize = 2048 })
frames(2)
T.check(not tb.renderEnabled, 'late photo of the previous block leaves the far tiles visible')
serverSend({ type = 'block_base', anchorId = 1, cx = 256, cy = 0, base = '/current.jpg', baseSize = 2048 })
frames(2)
T.check(tb.renderEnabled and not farfield.rawView() and require('beamngEarth/terrain').base() == '/current.jpg',
  'first photo replaces the far ground even at 130 mph')
core.PHOTOLESS_FAR_GROUND = false
core._blockPhotoInstalled(nil)
T.check(tb.renderEnabled and not farfield.rawView(), 'by default a photo-less block is drawn, its far tiles covered')
core._blockPhotoInstalled('/current.jpg')
veh.vel = vec3(0, 0, 0)
core.setNearVisual('terrain')
-- stale / foreign answers are ignored
serverSend({ type = 'terrain_ready', requestId = 999, anchorId = 1, cx = 0, cy = 0, heightmap = '/x.png', size = 1024 })
frames(5)
T.check(calls.importMaps == imports + 1, 'stale terrain_ready ignored')

------------------------------------------------------------------------------------------
-- origin rebase at 10 km (its anchor at the player, unsnapped: the frame change's geometry; snapped below)
local gpsRebaseStart = #gpsFrames
core.SNAP_TELEPORTS = false
T.check(core.setRebaseDistance(500) == 2000 and core.setRebaseDistance(10000) == 10000, 'setRebaseDistance clamps')
veh.pos = vec3(9690, 0, 1200)
veh.vel = vec3(30, 0, 0)
frames(5)
local nAnchorReq = #received('prepare_anchor')
T.check(nAnchorReq == 1, 'no anchor request before 9700 m')
veh.pos = vec3(9710, 0, 1200)
T.check(pumpUntil(function() return #received('prepare_anchor') == 2 end, 5), 'prefetch at distance - 300 m')
local req2 = received('prepare_anchor')[2]
local a1 = geodesy.newAnchor(req.lat, req.lon)
local plat, plon = a1:worldToGeodetic(9710, 0, 1200)
T.near(req2.lat, plat, 1e-9, 'prefetch lat = player lat'); T.near(req2.lon, plon, 1e-9, 'prefetch lon = player lon')
T.check(req2.cx == 512 and req2.cy == 0, 'terrain hint = snap256(predicted position at the commit + 4 s * v) = (512, 0), got ' .. req2.cx)
-- (terrain-follow keeps working in the old frame meanwhile; answer nothing to it)
serverSend({ type = 'anchor_ready', requestId = req2.requestId, anchorId = 2, lat = req2.lat, lon = req2.lon, groundZ = 1190,
  terrain = terrainMsg(256, 0, '/temp/beamngEarth/s1/hm_2_256_0.png', 1120) })
frames(40)
T.check(#received('commit_anchor') == 1, 'ready but below 10 km: no commit yet')

-- cross 10 km (engine applies the move in the same frame's physics step, the expected case)
veh.pos = vec3(10000, 10, 1200)
cameraFollows()
imports = calls.importMaps
farBefore = {}
for _, o in ipairs(S.liveOf('TSStatic')) do farBefore[o.id] = o:getPosition() end
local orbitOld = { orbit.camLastPos2.x, orbit.camLastPos2.y, orbit.camLastPos2.z }
local camOld = { camData.pos.x, camData.pos.y, camData.pos.z }
-- the traffic module in the rebase's frame: told of the move first, then updated with the new anchor and block box while
-- the vehicles still read at their old places (its guard must not judge them by the new box: test_navgraph 'vanish')
local navmod, navSeen = require('beamngEarth/navgraph'), {}
local navTransform, navUpdate = navmod.transform, navmod.update
navmod.transform = function(xf, aid, stay) navSeen.stay, navSeen.told = stay, true return navTransform(xf, aid, stay) end
navmod.update = function(aid, b, gov)
  if navSeen.told and not navSeen.aid then
    navSeen.aid, navSeen.inside = aid, b ~= nil and navmod.inside(b, veh.pos.x, veh.pos.y, 0)
  end
  return navUpdate(aid, b, gov)
end
frame()
navmod.transform, navmod.update = navTransform, navUpdate
T.check(navSeen.aid == 2 and navSeen.inside == false and not navSeen.stay,
  'the rebase frame updates traffic with the new block while the car still reads at its old place, off it')
local fN = frameNo
T.check(calls.setClusterPosRelRot > clusterMoves, 'rebase: vehicles moved')
local a2 = geodesy.newAnchor(req2.lat, req2.lon)
local xf = a1:worldTransformTo(a2, 10000, 10, 1200)
local ex, ey, ez = xf:apply(10000, 10, 1200)
local lc = veh.lastCluster
T.check(lc.node == -1, 'all clusters')
T.near(lc.x, ex, 1e-6, 'vehicle x in new frame'); T.near(lc.y, ey, 1e-6, 'vehicle y in new frame'); T.near(lc.z, ez, 1e-6, 'vehicle z in new frame')
T.near(lc.x, 290, 0.5, 'vehicle ~290 m from the new origin')
local bqx, bqy, bqz, bqw = xf:beamngQuat()
T.near(lc.qx, bqx, 1e-15, 'q_rel = R (BeamNG quat) x'); T.near(lc.qy, bqy, 1e-15, 'q_rel y'); T.near(lc.qz, bqz, 1e-15, 'q_rel z')
T.near(lc.qw, bqw, 1e-15, 'q_rel w')
T.check(math.abs(lc.qz) > 1e-4, 'q_rel is a real rotation (meridian convergence + tilt)')
T.check(calls.setOriginalTransform >= 1 and math.abs(veh.orig[1] - ex) < 1e-6, 'original transform moved to the new frame')
T.check(#veh.cmds >= 1, 'recovery points mapped in the vehicle VM')
-- run that vehicle-Lua command against a fake recovery module
do
  local env = { vec3 = vec3, type = type, recovery = {
    recoveryPoints = { head = 0, tail = 3, { pos = vec3(9990, 10, 1200), dirFront = vec3(1, 0, 0), dirUp = vec3(0, 0, 1) },
      { pos = vec3(10000, 10, 1200), dirFront = vec3(1, 0, 0), dirUp = vec3(0, 0, 1) },
      { pos = vec3(lc.x + 1, lc.y, lc.z), dirFront = vec3(1, 0, 0), dirUp = vec3(0, 0, 1) } }, -- recorded after the move
    homePoint = { pos = vec3(0, 0, 1181), dirFront = vec3(1, 0, 0), dirUp = vec3(0, 0, 1) } } } -- saved at the teleport target
  local fn = assert(loadstring(veh.cmds[#veh.cmds]))
  setfenv(fn, env)
  fn()
  local rp = env.recovery.recoveryPoints
  local x1 = xf:apply(9990, 10, 1200)
  T.near(rp[1].pos.x, x1, 1e-6, 'recovery point mapped')
  T.near(rp[3].pos.x, lc.x + 1, 1e-9, 'point already in the new frame left alone (idempotent)')
  T.near(env.recovery.homePoint.pos.x, (xf:apply(0, 0, 1181)), 1e-6, 'home point at the old origin mapped')
  local fx = xf:rotate(1, 0, 0)
  T.near(rp[1].dirFront.x, fx, 1e-12, 'recovery direction rotated')
end
-- one frame: physics saw the new terrain, the camera saw car + its own history in the new frame
local ph = physicsLog[#physicsLog]
T.check(ph.frame == fN and ph.terrainX == 256 - 1024, 'the physics step that moved the car already had the new terrain')
T.check(calls.importMaps == imports + 1 and tb.lastImport.path == '/temp/beamngEarth/s1/hm_2_256_0.png', 'terrain of the new frame imported')
T.check(tb.pos.x == 256 - 1024 and tb.pos.z == 1120, 'block at the anchor terrain')
T.check(#received('commit_anchor') == 2 and last('commit_anchor').anchorId == 2, 'commit_anchor')
ct = last('commit_terrain')
T.check(ct.anchorId == 2 and ct.cx == 256 and ct.cy == 0, 'commit_terrain')
local ox, oy, oz = xf:apply(orbitOld[1], orbitOld[2], orbitOld[3])
local seen = preRenderLog[fN]
T.near(seen.last2.x, ox, 1e-6, 'camera at preRender: orbit trailing point x mapped'); T.near(seen.last2.y, oy, 1e-6, 'orbit y')
T.near(seen.last2.z, oz, 1e-6, 'orbit z')
T.near(seen.car.x, ex, 1e-6, 'camera at preRender: car already at its new position')
T.check(seen.car.x - seen.last2.x > 1.4, 'orbit camera stays behind the car (aims along +x)')
T.near(camData.pos.x, (xf:apply(camOld[1], camOld[2], camOld[3])), 1e-6, 'cameraUpdate camData.pos mapped (no teleport flag)')
T.check(orbit.camRot.y == -12, 'camera angles untouched')
for id, p in pairs(farBefore) do
  local o = objects[id]
  T.check(o ~= nil, 'old far tile kept until far_done')
  if o then
    local tx, ty, tz = xf:apply(p.x, p.y, p.z)
    T.near(o.pos.x, tx, 1e-6, 'old far tile x = R*T + t'); T.near(o.pos.z, tz, 1e-6, 'old far tile z = R*T + t')
    T.near(o.rot.w, bqw, 1e-15, 'old far tile rotated by R')
  end
end
T.check(calls.safeTeleport == 2, 'rebase does not reset the vehicle')
T.check(core._rebaseLag() == 0, 'measured lag = 0 frames (same frame)')
gpsConsistent(gpsRebaseStart, 'same-frame rebase')

-- new anchor's far tiles, then far_done -> old tiles deleted progressively
serverSend({ type = 'far_tile', anchorId = 1, key = 'late', shape = '/x.dae', pos = { 0, 0, 0 } }) -- stale
local nOld = 0
for _ in pairs(farBefore) do nOld = nOld + 1 end
serverSend({ type = 'far_tile', anchorId = 2, key = '1_0_0', level = 1, shape = '/temp/beamngEarth/s1/far_2_1_0_0.cdae', pos = { 3000, 0, 1000 }, err = 1, state = 'group' })
serverSend({ type = 'far_swap', anchorId = 2, id = 1, add = { '1_0_0' }, remove = {}, dIn = 0, dOut = 0 })
serverSend({ type = 'far_done', anchorId = 2, count = 1 })
local created = calls.createObject_TSStatic
T.check(pumpUntil(function() return (calls.delete_TSStatic or 0) == nOld + 1 end),
  'old far tiles deleted after new far_done (' .. nOld .. ' + 1 removed earlier)')
T.check(calls.createObject_TSStatic == created + 1, 'stale far tile ignored')

-- terrain-follow continues in the new frame
local nPrep = #received('prepare_terrain')
veh.pos = vec3(lc.x + 300, lc.y, lc.z) -- ~590 m: > 300 m from the block centre 256
T.check(pumpUntil(function() return #received('prepare_terrain') > nPrep end, 5), 'terrain-follow in the new frame')
T.check(last('prepare_terrain').anchorId == 2, 'new anchor id in prepare_terrain')

-- an engine that applies the move one frame later: the first rebase measures it, the next ones
-- run phase 2 one frame after phase 1
core.setRebaseDistance(2000)
veh.engineLag = 1
gpsRebaseStart = #gpsFrames
local function rebaseTo(n, x)
  veh.pos = vec3(x - 250, 0, 1200)
  veh.vel = vec3(25, 0, 0)
  T.check(pumpUntil(function() return #received('prepare_anchor') == n end, 5), 'prefetch #' .. n)
  local r = received('prepare_anchor')[n]
  serverSend({ type = 'anchor_ready', requestId = r.requestId, anchorId = n, lat = r.lat, lon = r.lon, groundZ = 1190,
    terrain = terrainMsg(r.cx, r.cy, '/temp/beamngEarth/s1/hm_' .. n .. '.png', 1120) })
  frames(30) -- ready, but below the distance
  veh.pos = vec3(x, 0, 1200)
  cameraFollows()
  return r
end
local moves = calls.setClusterPosRelRot
rebaseTo(3, 2001)
frame()
local fA = frameNo
T.check(calls.setClusterPosRelRot > moves and #received('commit_anchor') == 3, 'first lagging rebase: both phases at once (lag not known yet)')
T.check(preRenderLog[fA].car.x > 1500, 'the camera saw one mismatched frame (car still in the old frame)')
frame()
T.check(type(core.status()) == 'string', 'status works')
local function lagOf() local v = core._rebaseLag(); return v end
T.check(lagOf() == 1, 'measured lag = 1 frame')
T.check(railsHeld > 0 and railsWrong == 0, 'the rails wait for the frame that shows the vehicles moved')
gpsConsistent(gpsRebaseStart, 'first delayed rebase')

moves = calls.setClusterPosRelRot
gpsRebaseStart = #gpsFrames
local nCommits = #received('commit_anchor')
rebaseTo(4, 2001)
imports = calls.importMaps
frame()
fA = frameNo
T.check(calls.setClusterPosRelRot > moves, 'phase 1 (vehicles) in frame N')
T.check(calls.importMaps == imports and #received('commit_anchor') == nCommits, 'phase 2 waits for frame N+1')
T.check(preRenderLog[fA].car.x > 1500 and preRenderLog[fA].terrainX ~= nil, 'frame N renders car and world both in the old frame')
frame(true) -- paused frames do not count and do not apply physics
T.check(calls.importMaps == imports, 'paused: still waiting')
frame()
T.check(calls.importMaps == imports + 1 and #received('commit_anchor') == nCommits + 1, 'phase 2 in frame N+1')
ph = physicsLog[#physicsLog]
T.check(ph.frame == frameNo and ph.terrainX == scenetree.findObject('bngEarthTerrain').pos.x, 'the physics step that moved the car had the new terrain')
seen = preRenderLog[frameNo]
T.check(seen.car.x < 1500 and seen.car.x - seen.last2.x > 1.4, 'frame N+1: car, world and camera all in the new frame, camera behind')
gpsConsistent(gpsRebaseStart, 'known delayed rebase')
veh.engineLag = 0
core.setRebaseDistance(10000)
local req4 = received('prepare_anchor')[4]

-- sky follows the player (throttled)
frames(120)
T.check(skyLoc ~= nil and math.abs(skyLoc[1] - req4.lat) < 0.05, 'TimeOfDay location follows the player')

-- a reset connection (not just 'closed') is detected, and frames that arrived with it are kept
local connects = #received('hello')
local before = calls.createObject_TSStatic
serverSend({ type = 'far_tile', anchorId = 4, key = '1_1_0', shape = '/temp/beamngEarth/s1/far_4_1_1_0.dae', pos = { 3100, 0, 1000 } })
server.failErr = 'connection reset by peer'
T.check(pumpUntil(function() return calls.createObject_TSStatic == before + 1 end, 50), 'final frame decoded before close')
T.check(pumpUntil(function() return #received('hello') == connects + 1 end, 100), 'reconnected after reset')
T.check(not core.autodriveReady(), 'a new transport awaiting its session still holds Autodrive')

-- the (restarted) server says hello again: re-register the SAME origin under a new anchorId,
-- terrain where terrain-follow would put it; nothing in the world moves
local nAnchor = #received('prepare_anchor')
local cur = received('prepare_anchor')[4]
veh.pos = vec3(700, 30, 1200)
veh.vel = vec3(20, 0, 0)
frames(2)
local movesBefore, setOrig = calls.setClusterPosRelRot, calls.setOriginalTransform
T.check(tb.fields.castShadows == '1', 'the block casts its shadows (the settings\' terrainShadows, default on: the far tiles cast theirs)')
T.check(require('beamngEarth/terrain').setCastShadows(false) == false and tb.fields.castShadows == '0', 'terrainShadows off: none')
require('beamngEarth/terrain').setCastShadows(true)
T.check(farfield.nearVisual() == 'terrain', 'terrain near visual')
local roadsMod = require('beamngEarth/roads')
local roadClears, realClear = 0, roadsMod.clear
roadsMod.clear = function(...) roadClears = roadClears + 1; return realClear(...) end
local oldLeaf = { share = 1, spread = { 6, 9 }, cal = { {}, { 110, 130, 270, 282, 293, 313 }, {}, {} } }
core._state().leaf = oldLeaf    -- (the previous session's calendar: its server had BNE_LEAF_CYCLE on)
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 3, serverVersion = '0.4.0', sessionId = 's2', farFormat = 'cdae',
  material = 'bngEarthFar_v9', nearVisual = 'mesh' })
T.check(pumpUntil(function() return #received('prepare_anchor') == nAnchor + 1 end, 10), 'resync requested on hello')
T.check(not core.autodriveReady(), 'an outstanding resync still holds Autodrive')
T.check(roadClears == 1, 'a new server session: the old session\'s road tiles cleared')
roadsMod.clear = realClear
T.check(tb.renderEnabled == false and farfield.nearVisual() == 'mesh', 'hello nearVisual = mesh: block render disabled, far field in mesh mode')
T.check(tb.fields.castShadows == '0', 'mesh mode: no shadows (the block is not drawn)')
T.check(warned('material mismatch: server bngEarthFar_v9, mod bngEarthFar_v3'), 'hello: a different far-tile material is reported')
log = stubLog
local rs = last('prepare_anchor')
T.check(rs.lat == cur.lat and rs.lon == cur.lon, 'resync keeps the current geodetic origin')
local ecx, ecy = follow.target(700, 30, 20, 0)
T.check(rs.cx == ecx and rs.cy == ecy, 'resync terrain at the terrain-follow target')
-- the player drives off before the answer: stale -> asked again
veh.pos = vec3(1300, 30, 1200)
serverSend({ type = 'anchor_ready', requestId = rs.requestId, anchorId = 5, lat = rs.lat, lon = rs.lon, groundZ = 0,
  terrain = terrainMsg(rs.cx, rs.cy, '/temp/beamngEarth/s2/hm_5.png', 1120) })
T.check(pumpUntil(function() return #received('prepare_anchor') == nAnchor + 2 end, 10), 'stale resync re-requested')
rs = last('prepare_anchor')
-- regression (in-game 2026-10-10): a server that keeps answering with a block the mod deems stale
-- caused ~4 re-requests per second forever. A second stale answer must not be re-requested at once.
serverSend({ type = 'anchor_ready', requestId = rs.requestId, anchorId = 55, lat = rs.lat, lon = rs.lon, groundZ = 0,
  terrain = terrainMsg(768, 0, '/temp/beamngEarth/s2/hm_55.png', 1120) })
frames(40) -- 2 s at 0.05 s per frame, less than RETRY_S
T.check(#received('prepare_anchor') == nAnchor + 2, 'stale resync not re-requested within RETRY_S')
T.check(pumpUntil(function() return #received('prepare_anchor') == nAnchor + 3 end, 120), 'stale resync re-requested after RETRY_S')
rs = last('prepare_anchor')
local nc = #received('commit_anchor')
serverSend({ type = 'anchor_ready', requestId = rs.requestId, anchorId = 6, lat = rs.lat, lon = rs.lon, groundZ = 0,
  terrain = terrainMsg(rs.cx, rs.cy, '/temp/beamngEarth/s2/hm_6.png', 1120) })
T.check(pumpUntil(function() return #received('commit_anchor') == nc + 1 end, 10), 'resync committed')
T.check(last('commit_anchor').anchorId == 6 and last('commit_terrain').anchorId == 6, 'resync commits the new anchor id')
T.check(core._state().leaf == nil, 'a resync without a leaf calendar (the restarted server\'s Leaf cycle off): the old one dropped')
T.check(calls.setClusterPosRelRot == movesBefore and calls.setOriginalTransform == setOrig and veh.pos.x == 1300,
  'resync does not move vehicles')
T.check(tb.pos.x == rs.cx - 1024 and tb.lastImport.path == '/temp/beamngEarth/s2/hm_6.png', 'resync terrain imported')
-- mesh mode: the render flag is re-applied after every importMaps (persistence across imports unverified)
local renderCalls = calls.setRenderEnabled
T.check(tb.renderEnabled == false and renderCalls >= 2, 'mesh: render disabled again after the import (' .. renderCalls .. ' calls)')
-- terrain-follow in mesh mode: not gated on far tiles (none are live for anchor 6)
local imp6 = calls.importMaps
veh.pos = vec3(rs.cx + 320, rs.cy, 1200)
veh.vel = vec3(20, 0, 0)
T.check(pumpUntil(function() return last('prepare_terrain').anchorId == 6 end, 10), 'mesh: terrain-follow prepares')
local pt6 = last('prepare_terrain')
-- tq187 final review #5: a refresh of the block kept for the request (ticket 41), then the answer delivered after it
-- (ticket 42: it carries a later repaint the server swapped in meanwhile, the refresh's revision retired): the refresh's
-- files are held while it waits (the release sweep freed them: the server deleted them), and the answer is committed, not the older refresh
local function held(ticket)       -- (the tickets a hello would report held: terrainfiles.using)
  for _, t in ipairs(core._terrainFiles.snapshot(core._state(), { head = 1, q = {} }, 's2', require('beamngEarth/terrain'))) do
    if t == ticket then return true end
  end
  return false
end
serverSend({ type = 'terrain_refresh', anchorId = 6, cx = pt6.cx, cy = pt6.cy, terrainTicket = 41,
  heightmap = '/temp/beamngEarth/s2/hm_6r.png', size = 1024, squareSize = SQ, zBase = 1120, maxHeight = 1024, q = 1 / 64 })
frames(40)
T.check(core._state().terrainPending.refresh and core._state().terrainPending.refresh.terrainTicket == 41
  and held(41), 'a refresh kept for the request: its ticket held meanwhile')
serverSend({ type = 'terrain_ready', requestId = pt6.requestId, anchorId = 6, cx = pt6.cx, cy = pt6.cy, terrainTicket = 42,
  heightmap = '/temp/beamngEarth/s2/hm_6b.png', size = 1024, squareSize = SQ, zBase = 1120, maxHeight = 1024, q = 1 / 64 })
frames(5)
veh.pos = vec3(rs.cx + 460, rs.cy, 1200)
T.check(pumpUntil(function() return calls.importMaps == imp6 + 1 end, 100), 'mesh: commit without far tiles live (no gating)')
T.check(tb.lastImport.path == '/temp/beamngEarth/s2/hm_6b.png',
  'an answer delivered after the kept refresh (a newer ticket) is committed, not the refresh')
T.check(not held(41) and held(42), '... the refresh not taken is held no more, the answer is')
-- tq187 final review #6: the same revision again as a refresh (a repeat after its answer took it): not loaded again (no
-- extra reloadCollision hitch); a refresh with another revision still is
do
  local function loads() return core._state().followCount end
  serverSend({ type = 'terrain_refresh', anchorId = 6, cx = pt6.cx, cy = pt6.cy, terrainTicket = 43,
    heightmap = '/temp/beamngEarth/s2/hm_6c.png', ter = '/temp/beamngEarth/s2/hm_6c.ter', size = 1024, squareSize = SQ,
    zBase = 1120, maxHeight = 1024, q = 1 / 64 })
  local n = loads()
  T.check(pumpUntil(function() return loads() == n + 1 end, 40) and core._state().blockMsg.ter == '/temp/beamngEarth/s2/hm_6c.ter',
    'a refresh with another revision of the block: loaded')
  n = loads()
  local coll = calls.reloadCollision or 0
  serverSend({ type = 'terrain_refresh', anchorId = 6, cx = pt6.cx, cy = pt6.cy, terrainTicket = 44,
    heightmap = '/temp/beamngEarth/s2/hm_6c.png', ter = '/temp/beamngEarth/s2/hm_6c.ter', size = 1024, squareSize = SQ,
    zBase = 1120, maxHeight = 1024, q = 1 / 64 })
  frames(40)
  T.check(loads() == n and (calls.reloadCollision or 0) == coll and held(43) and not held(44),
    '... the same revision again: not loaded again, its repeat\'s ticket let go')
end
T.check(tb.renderEnabled == false and calls.setRenderEnabled > renderCalls, 'mesh: render disabled again after the follow commit')
-- protocol-4 far tiles with satellite imagery: per-tile Material, attribution line
local satName = 'bngEarthSat_6_1_9_0'
serverSend({ type = 'far_tile', anchorId = 6, key = '1_9_0', level = 1, shape = '/temp/beamngEarth/s2/far_6_1_9_0.cdae',
  pos = { 4608, 0, 1000 }, err = 0.8, state = 'group', material = satName, texture = '/temp/beamngEarth/s2/far_6_1_9_0.dds',
  detail = true })
serverSend({ type = 'far_swap', anchorId = 6, id = 1, add = { '1_9_0' }, remove = {}, dIn = 0, dOut = 0 })
T.check(pumpUntil(function() return farfield._tile('1_9_0') ~= nil end, 100), 'textured tile shown')
local satMat = scenetree.findObject(satName)
T.check(satMat and satMat.class == 'Material' and satMat.fields.mapTo == satName
  and satMat.fields.colorMap == '/temp/beamngEarth/s2/far_6_1_9_0.dds', 'per-tile Material created (mapTo, colorMap)')
frames(1)
T.check(uiShows('Imagery: USGS The National Map') and uiShows('EOX') and uiShows('Elevation: Mapterhorn'),
  'no server attribution: the built-in imagery credits shown once textured tiles arrive')

-- console teleport validation
T.check(core.teleport(91, 0) == false, 'invalid lat rejected')
T.check(core.teleport(46.5, 7.9) == true, 'console teleport accepted')
do
  local places = require('beamngEarth/places')
  local r = places.recentList()[1]
  T.check(r.kind == 'teleport' and r.lat == 46.5 and r.lon == 7.9 and r.name == nil, 'recent places: a console teleport recorded')
  local n = #places.recentList()
  T.check(core.teleport(91, 0) == false and #places.recentList() == n, 'recent places: a refused teleport is not recorded')
  core.teleport(46.5001, 7.9, 'Named')
  T.check(#places.recentList() == n and places.recentList()[1].name == 'Named', 'recent places: teleport(lat, lon, name) records the name')
  local n2, top = #places.recentList(), places.recentList()[1]
  T.check(core.teleport(10.5, 20.5, nil, { record = false }) == true and #places.recentList() == n2
    and places.recentList()[1] == top, 'recent places: a tool teleport (record = false) is not recorded')
end
-- "Where you left off" with the car's heading: taken only when the start's own request commits; a placement before
-- that (the level start's flat ground, placeFrames) neither uses nor drops it (Codex on 2ffc2fcc)
do
  local stH = core._state()
  local rots, savedQ, savedST = {}, quatFromDir, spawn.safeTeleport
  quatFromDir = function(d) return { d = d } end
  spawn.safeTeleport = function(v, pos, rot, ...) rots[#rots + 1] = rot; return savedST(v, pos, rot, ...) end
  local nPrep = #received('prepare_anchor')
  T.check(core._teleportTo(46.6, 7.9, nil, 'start', 90) == true, 'start teleport with a heading asked')
  local reqH = last('prepare_anchor')
  T.check(#received('prepare_anchor') == nPrep + 1 and stH.startHeading == nil, 'heading not in use before the commit')
  -- an earlier placement (the flat ground's) while the request is pending: the car's own heading, the saved one kept
  stH.placeFrames, stH.placeZ = 1, 1181
  local nRot = #rots
  frames(2)
  T.check(#rots == nRot + 1 and math.abs(rots[#rots].d.x) < 1e-9 and stH.startHeading == nil and stH.headingFor
    and stH.headingFor.heading == 90, 'a placement before the commit keeps the car\'s heading and the saved one waits')
  -- the first request fails (anchor_error) and is asked again later: the heading goes with the retry (Codex on aa16d9c9)
  local nPrep2 = #received('prepare_anchor')
  serverSend({ type = 'anchor_error', requestId = reqH.requestId, error = 'test: elevation download failed' })
  T.check(pumpUntil(function() return #received('prepare_anchor') == nPrep2 + 1 end, 400), 'the failed start retried')
  reqH = last('prepare_anchor')
  T.check(stH.headingFor and stH.headingFor.requestId == reqH.requestId, 'the heading moved to the retry\'s request')
  serverSend({ type = 'anchor_ready', requestId = reqH.requestId, anchorId = 77, lat = reqH.lat, lon = reqH.lon,
    groundZ = 1180, px = reqH.px, py = reqH.py, terrain = terrainMsg(reqH.cx or 0, reqH.cy or 0,
    '/temp/beamngEarth/s1/hm_77_0_0.png', 1100) })
  nRot = #rots
  T.check(pumpUntil(function() return #rots > nRot end, 40), 'the start teleport placed the car')
  local hx, hy = core.headingDir(90, stH.placeX or 0, stH.placeY or 0)
  local d = rots[#rots] and rots[#rots].d
  T.check(d and math.abs(d.x - hx) < 1e-6 and math.abs(d.y - hy) < 1e-6 and hx > 0.99,
    string.format('placed facing the saved heading (east): %.3f %.3f', d and d.x or 0, d and d.y or 0))
  T.check(stH.startHeading == nil and stH.headingFor == nil, 'the heading used once')
  quatFromDir, spawn.safeTeleport = savedQ, savedST
end
T.check(core.setFarBudget(3) == 3 and core.setFarBudget(10) == 4, 'far budget setter (governor target, 1-4 ms)')

-- M1 (docs/V1_4_SPEC.md 3.1): a FORMAT 4 server sends hello.cells; the mod reads formats 3 and 4
local infos = {}
log = function(level, tag, text) if level == 'I' then infos[#infos + 1] = tostring(text) end end
local function said(pat)
  for _, w in ipairs(infos) do if w:match(pat) then return true end end
  return false
end
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, serverVersion = '0.4.0', sessionId = 's3',
  farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh' })
frames(2)
T.check(crossover.cells() == 64 and crossover.defaultErr(0) == 1, 'hello.cells 64: crossover.defaultErr from it')
T.check(farfield.stats().exactLevel == -1, 'hello.cells 64: the exact level (exactMiss metric) is L-1')
T.check(not said('Format mismatch'), 'FORMAT 4 accepted')
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 5, serverVersion = '0.4.0', sessionId = 's4', farFormat = 'cdae',
  material = 'bngEarthFar_v3', nearVisual = 'mesh' })
frames(2)
T.check(said('Format mismatch: server 5, mod 3/4'), 'an unknown format is reported')
T.check(crossover.cells() == 32 and farfield.stats().exactLevel == -2, 'no hello.cells: back to 32 cells, L-2')
log = stubLog

-- M4 (docs/V1_4_SPEC.md 3.5): hello.blockSize 512 switches the lattice, the follow table, the layer /
-- flat maps and the rebase staleness rule before the resync; a 512² terrain is accepted and imported
local lattice = require('beamngEarth/lattice')
local rebase = require('beamngEarth/rebase')
veh.vel = vec3(0, 0, 0)
local nA = #received('prepare_anchor')
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, blockSize = 512, serverVersion = '0.4.0', sessionId = 's5',
  farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh' })
T.check(pumpUntil(function() return #received('prepare_anchor') == nA + 1 end, 10), '512: resync requested on hello')
T.check(lattice.N == 512 and lattice.HALF == 512 and follow.GRID == 128 and follow.REACH == 260 and follow.PREPARE_DIST == 128
  and rebase.STALE_DIST == 192, 'hello.blockSize 512: lattice, follow table and staleness rule switched')
local rq = last('prepare_anchor')
T.check(rq.cx % 128 == 0 and rq.cy % 128 == 0 and math.abs(rq.cx - veh.pos.x) <= follow.MIN_LEAD + 64, 'resync hint on the 128 m grid (at most MIN_LEAD ahead)')
local imp512 = calls.importMaps
-- the graded block (terrain_refresh) can come before its anchor's commit: kept and swapped in after it
serverSend({ type = 'terrain_refresh', anchorId = 7, cx = rq.cx, cy = rq.cy, heightmap = '/temp/beamngEarth/s5/hm_7g.png',
  size = 512, squareSize = SQ, zBase = 1120, maxHeight = 1024, q = 1 / 64 })
frames(2)
T.check(calls.importMaps == imp512, 'a refresh for an anchor not committed yet waits')
serverSend({ type = 'anchor_ready', requestId = rq.requestId, anchorId = 7, lat = rq.lat, lon = rq.lon, groundZ = 0,
  terrain = { cx = rq.cx, cy = rq.cy, heightmap = '/temp/beamngEarth/s5/hm_7.png', size = 512, squareSize = SQ,
    zBase = 1120, maxHeight = 1024, q = 1 / 64 } })
T.check(pumpUntil(function() return calls.importMaps >= imp512 + 1 end, 10), '512: the size-512 anchor terrain is accepted and imported')
frames(2)
T.check(calls.importMaps == imp512 + 2 and tb.lastImport.path == '/temp/beamngEarth/s5/hm_7g.png',
  'the graded block that came first is swapped in once its anchor is committed')
T.check(last('commit_anchor').anchorId == 7, '512: resync committed')
T.check(tb.pos.x == rq.cx - 512 and tb.pos.y == rq.cy - 512, '512: block position = (cx-512, cy-512)')
T.check(tb.lastImport.maps[1].path:match('beamngEarth_layer_512%.png$') ~= nil, '512: the 512 layer map with the 512 heightmap')
-- terrain-follow on the 512 table: prepare past 128 m, a 1024² answer is refused
veh.pos = vec3(rq.cx + 140, rq.cy, 1200)
veh.vel = vec3(30, 0, 0)
T.check(pumpUntil(function() return last('prepare_terrain').anchorId == 7 end, 10), '512: terrain-follow prepares past 128 m')
local pt7 = last('prepare_terrain')
T.check(pt7.cx == rq.cx + 384 and pt7.cy == rq.cy, '512: target snap128(p + max(5 s v, MIN_LEAD)) = cx + 384')
serverSend({ type = 'terrain_ready', requestId = pt7.requestId, anchorId = 7, cx = pt7.cx, cy = pt7.cy,
  heightmap = '/temp/beamngEarth/s5/hm_7b.png', size = 1024, squareSize = SQ, zBase = 1120, maxHeight = 1024, q = 1 / 64 })
local statusLog = {}
log = function(level, tag, text) statusLog[#statusLog + 1] = tostring(text) end
frames(3)
log = stubLog
local refused = false
for _, w in ipairs(statusLog) do if w:match('Unexpected terrain_ready %(size 1024%)') then refused = true end end
T.check(refused and #received('prepare_terrain') > 0, 'a 1024² terrain in a 512 session is refused')
-- a level change in a 512 session: the flat start block is the 512² one
local rumbleResets, rumbleReset = 0, core._rumble.reset
core._rumble.reset = function() rumbleResets = rumbleResets + 1; rumbleReset() end
core.onClientEndMission()
T.check(rumbleResets == 1, 'the level ends: the rumble strip sounds, which loop, are stopped')
core._rumble.reset = rumbleReset
local impFlat = calls.importMaps
core.onClientStartMission()
T.check(calls.importMaps == impFlat + 1 and tb.lastImport.path:match('beamngEarth_flat_512%.png$') ~= nil,
  '512: level start imports the 512² flat map')
T.check(tb.lastImport.maps[1].path:match('beamngEarth_layer_512%.png$') ~= nil and tb.pos.x == -512 and tb.pos.y == -512,
  '512: flat block 1024 m centred on the origin')
-- a server without hello.blockSize: back to the v1.3.1 block
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, serverVersion = '0.4.0', sessionId = 's6',
  farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh' })
frames(3)
T.check(lattice.N == 1024 and follow.GRID == 256 and follow.REACH == 420 and rebase.STALE_DIST == 450,
  'no hello.blockSize: the 1024² block again')

-- M1h (docs/V1_4_SPEC.md 3.6): hello.horizon sets the sky's planet radius to the tiles' sphere;
-- status.radius drives LevelInfo.visibleDistance (+10 %, hysteresis, 100 km minimum, postApply after
-- every change); the level's values come back at level end and with a server without horizon
local sky = S.newObject('ScatterSky')
sky.atmoPlanetRadius = 6360
sky:registerObject('sunsky')
local postApplies = 0
function scenetree.theLevelInfo:postApply() postApplies = postApplies + 1 end
T.check(scenetree.theLevelInfo.visibleDistance == 100000 and sky.atmoPlanetRadius == 6360 and postApplies == 0,
  'no horizon: the level\'s sky and the 100 km view distance, untouched')
serverSend({ type = 'status', text = 'x', backlog = 0, radius = 300000 })
frames(3)
T.check(scenetree.theLevelInfo.visibleDistance == 100000 and postApplies == 0, 'status.radius without hello.horizon: ignored')
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, horizon = true, serverVersion = '0.4.0',
  sessionId = 's7', farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh' })
frames(3)
T.check(sky.atmoPlanetRadius == 6371, 'hello.horizon: sky planet radius 6371 km')
T.check(scenetree.theLevelInfo.visibleDistance == 330000 and postApplies == 1,
  'the radius already known (300 km): visibleDistance 330 km, with postApply')
serverSend({ type = 'status', text = 'Far field loading', backlog = 5, radius = 310000 })
frames(3)
T.check(scenetree.theLevelInfo.visibleDistance == 330000 and postApplies == 1, '+3 %: within the hysteresis')
serverSend({ type = 'status', text = 'Far field ready', backlog = 0, radius = 545000 })
frames(3)
T.near(scenetree.theLevelInfo.visibleDistance, 599500, 1e-6, 'radius 545 km: 600 km')
T.check(postApplies == 2, 'postApply after the change')
serverSend({ type = 'status', text = 'x', backlog = 0, radius = 80000 })
frames(3)
T.check(scenetree.theLevelInfo.visibleDistance == 100000 and postApplies == 3, 'radius 80 km: the 100 km minimum')
serverSend({ type = 'status', text = 'x', backlog = 0, radius = 400000 })
frames(3)
T.near(scenetree.theLevelInfo.visibleDistance, 440000, 1e-6, '400 km: 440 km')
-- a level change: the sky goes back before the level ends, and is applied again on the next start
core.onClientEndMission()
T.check(sky.atmoPlanetRadius == 6360, 'level end: the level\'s sky planet radius restored')
scenetree.theLevelInfo.visibleDistance = 1000             -- the next level's LevelInfo
core.onClientStartMission()
T.check(sky.atmoPlanetRadius == 6371, 'level start in horizon mode: planet radius applied again')
T.near(scenetree.theLevelInfo.visibleDistance, 440000, 1e-6, 'level start: visibleDistance from the known radius')
-- a server without horizon: the level's values back
local pa = postApplies
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, serverVersion = '0.4.0', sessionId = 's8',
  farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh' })
frames(3)
T.check(sky.atmoPlanetRadius == 6360, 'no hello.horizon: the level\'s sky planet radius back')
T.check(scenetree.theLevelInfo.visibleDistance == 100000 and postApplies == pa + 1, 'no hello.horizon: 100 km back, with postApply')
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, horizon = true, serverVersion = '0.4.0',
  sessionId = 's9', farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh' })
frames(3)
serverSend({ type = 'status', text = 'x', backlog = 0, radius = 500000 })
frames(3)
T.check(sky.atmoPlanetRadius == 6371 and math.abs(scenetree.theLevelInfo.visibleDistance - 550000) < 1e-6, 'horizon again')
-- real weather: core hands the message to the beamngEarth_weather extension (when it is loaded)
serverSend({ type = 'weather', v = 1, code = 3, tempC = 20.5 })
frames(2)                                               -- no extension: ignored
local gotWeather = nil
beamngEarth_weather = { onWeather = function(m) gotWeather = m end }
serverSend({ type = 'weather', v = 1, code = 3, tempC = 20.5 })
frames(2)
T.check(gotWeather and gotWeather.code == 3 and gotWeather.tempC == 20.5, 'weather message handed to beamngEarth_weather')
-- real gravity: the same hand-off; a new session (hello) clears the previous session's value
local gotGravity, cleared = nil, 0
beamngEarth_weather = { onGravity = function(m) gotGravity = m end, clearGravity = function() cleared = cleared + 1 end }
serverSend({ type = 'gravity', v = 1, g = 9.7867, lat = 36.58, lon = -118.29, h = 4400, source = 'egm2008' })
frames(2)
T.check(gotGravity and gotGravity.g == 9.7867 and gotGravity.source == 'egm2008', 'gravity message handed to beamngEarth_weather')
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, horizon = true, serverVersion = '0.4.0',
  sessionId = 's10', farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh' })
frames(3)
T.check(cleared == 1, 'hello: the previous session\'s gravity cleared')
beamngEarth_weather = nil

-- the on-screen data credits (credits.lua): the attribution line until the server's credits arrive,
-- then near + far; one text draw per frame; hidden in the pause menu; a new session clears them
local creditsMod = require('beamngEarth/credits')
creditsMod._reset()
local drawnCredits = {}
ui_imgui.GetMainViewport = function() return { Pos = { x = 0, y = 0 }, Size = { x = 1920, y = 1080 } } end
ui_imgui.GetFont = function() error("GetFont() fails in 0.39") end
ui_imgui.GetFontSize = function() return 16 end
ui_imgui.CalcTextSize = function(t) return { x = #t * 8, y = 16 } end
ui_imgui.ImVec2 = function(x, y) return { x = x, y = y } end
ui_imgui.ImDrawList_AddText1 = function(dl, pos, col, text) drawnCredits[#drawnCredits + 1] = text end
frames(1)
local function words(x) return (x:gsub('%s+', ' ')) end -- the overlay wraps long lines at spaces
T.check(#drawnCredits == 1 and words(drawnCredits[1]) == words(core.attribution()), 'credits: the attribution line before any credits message')
serverSend({ type = 'credits', v = 1, near = 'Imagery: USGS The National Map | Elevation: Mapterhorn (see mapterhorn.com/attribution)',
  far = 'Far imagery: EOX', ids = { 'img:usgs', 'dem:mapterhorn' }, farIds = { 'img:eox2016' } })
drawnCredits = {}
frames(3)
T.check(#drawnCredits == 3, 'credits: one text draw per frame')
T.check(drawnCredits[3] == 'Imagery: USGS The National Map | Elevation: Mapterhorn (see mapterhorn.com/attribution)\nFar imagery: EOX',
  'credits: the server\'s near and far lines')
T.check(core.credits() == drawnCredits[3], 'core.credits(): the text on screen (the settings page)')
core.onUiChangedState('menu', 'play')
drawnCredits = {}
frames(2)
T.check(#drawnCredits == 0, 'credits: hidden while the pause menu is open')
core.onUiChangedState('play', 'menu')
frames(1)
T.check(#drawnCredits == 1, 'credits: back after the pause menu')
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, horizon = true, serverVersion = '0.4.0',
  sessionId = 's11', farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh', attribution = 'Elevation: s11' })
drawnCredits = {}
frames(3)
T.check(drawnCredits[#drawnCredits] == 'Elevation: s11', 'credits: a new session shows its attribution line until its credits arrive')

-- the trees' fill argument (new shapes unbounded, trees.lua newShapeCap) follows the far cap (PR #1128): a stop (the
-- governor's loading mode through st.slowFor) is not a fill with the cap on, and is one again with it off
-- (governor.FAR_CAP_MS 0: the pre-cap behaviour as a whole); a teleport's fill fills either way
do
  local governor = require('beamngEarth/governor')
  local trees = require('beamngEarth/trees')
  local loadprogress = require('beamngEarth/loadprogress')
  local stC = core._state()
  local realUpdate, savedCap = trees.update, governor.FAR_CAP_MS
  local lastFill, lastCover
  trees.update = function(a, p, v, ms, fill, cover)
    lastFill, lastCover = fill, cover
    return realUpdate(a, p, v, ms, fill, cover)
  end
  local farUpdate, urgentImports = farfield.update, nil
  farfield.update = function(gov, dt, cam, player, urgent)
    urgentImports = urgent
    return farUpdate(gov, dt, cam, player, urgent)
  end
  stC.placeFrames, stC.loadingUntil, stC.teleportAt = nil, 0, nil
  stC.slowFor = 10                       -- parked past SLOW_S: loading mode without a teleport
  frame()
  T.check(core._governor().loading and core._governor().farCap == governor.FAR_CAP_MS, 'standing: loading mode, the cap on (default)')
  T.check(lastFill == false, 'cap on: a stop is no fill (new shapes one a frame)')
  governor.FAR_CAP_MS = 0
  stC.slowFor = 10
  frame()
  T.check(core._governor().farCap == nil, 'FAR_CAP_MS 0: the cap is off')
  T.check(lastFill == true and lastCover == false, 'cap off: a stop fills shapes and keeps the driving spare pool')
  T.check(not urgentImports, 'a plain stop keeps normal far import pacing')
  governor.FAR_CAP_MS = savedCap
  stC.slowFor = 10
  stC.loadingUntil = stC.clock + 5       -- a teleport's fill
  frame()
  T.check(core._governor().farCap ~= nil and lastFill == true and lastCover == true, 'teleport cover reaches tree scheduling')
  T.check(urgentImports, 'teleport cover requests required far imports')
  stC.loadingUntil = 0

  -- the loading cover (core M._loadCover): past the 3 s, on while the load is on and the player stays put, at most
  -- MAX_S after the teleport (driven directly: the frame's player here is not a car)
  local cov = core._cover
  local savedPlayer = stC.player          -- (the clock runs on: time passing)
  local function teleported()
    stC.loadingUntil, stC.teleportAt = stC.clock + 3, stC.clock
    stC.player = { x = 0, y = 0, vx = 0, vy = 0, vz = 0 }
    loadprogress.reset(); loadprogress.start(stC.clock)
  end
  teleported()
  stC.clock = stC.clock + 5
  T.check(core._loadCover(), 'cover: still loading 5 s after a teleport while the load is on and the car stands')
  stC.slowFor = 0
  frame()                                 -- (the frame's own player: none here, which ends nothing)
  T.check(core._governor().loading and lastFill == true, 'cover: the governor in loading mode, the trees fill')
  stC.player = { x = 0, y = 0, vx = 0.5, vy = 0, vz = -6 }    -- (dropping onto the ground: not driving off)
  T.check(core._loadCover(), 'cover: a vertical drop does not end it')
  stC.player = { x = 0, y = 0, vx = 3, vy = 0, vz = 0 }       -- 6.7 mph: driving off
  T.check(not core._loadCover(), 'cover: the car driving off ends it')
  stC.player = { x = 0, y = 0, vx = 0, vy = 0, vz = 0 }
  T.check(not core._loadCover(), 'cover: ... for good (stopping again is no teleport)')
  teleported()
  stC.clock = stC.clock + 4
  T.check(core._loadCover(), 'cover: on past the 3 s')
  loadprogress.reset()
  T.check(not core._loadCover(), 'cover: the load over ends it')
  teleported()
  stC.clock = stC.clock + cov.MAX_S + 1
  T.check(not core._loadCover(), 'cover: never past MAX_S')
  cov.ON = false
  teleported()
  stC.clock = stC.clock + 2
  T.check(core._loadCover(), 'cover off: the 3 s still')
  stC.clock = stC.clock + 2
  T.check(not core._loadCover(), 'cover off: none after the 3 s (the old rule)')
  cov.ON = true
  stC.teleportAt, stC.loadingUntil, stC.player = nil, 0, savedPlayer
  loadprogress.reset()
  frames(2)                              -- (loading mode off again before the next sections)
  trees.update, farfield.update = realUpdate, farUpdate
end

-- the download cache (server cache.py) for the settings page: hello sends the page's cap, the
-- server's 'cache' is kept (outliving levels) and a clear's answer counts; the requests go out only
-- with a server session; a disconnect or a new session forgets the numbers
local function sentCaches() return received('cache') end
local nCache = #sentCaches()
beamngEarth_settings = { cacheCapGb = function() return 50 end }
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, horizon = true, serverVersion = '0.4.0',
  sessionId = 's12', farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh' })
frames(3)
T.check(#sentCaches() == nCache + 1 and sentCaches()[nCache + 1].capGb == 50, 'hello: the page\'s cache cap sent')
T.check(core.cacheState() == nil, 'no cache numbers before the server sends them')
local okClear, whyClear = core.cacheClear()
T.check(not okClear and whyClear == 'the server has no download cache' and #sentCaches() == nCache + 1,
  'clear: not sent to a server without a cache (no answer would come; the page would wait 2 min)')
serverSend({ type = 'cache', v = 1, usedBytes = 1234567890, capBytes = 50000000000, files = 321, ready = true, managed = true })
-- (the fake socket delivers a random 0..40-byte slice per frame: a message can take more than two frames to arrive)
pumpUntil(function() return core.cacheState() ~= nil end, 40)
local cs = core.cacheState()
T.check(cs and cs.usedBytes == 1234567890 and cs.capBytes == 50e9 and cs.files == 321 and cs.ready and cs.managed
  and cs.clears == 0 and cs.clearedBytes == nil, 'cache message kept for the page')
T.check(core.cacheSetCap(0) and core.cacheClear() and core.cacheQuery(), 'cache requests sent while connected')
local sc = sentCaches()
T.check(sc[#sc - 2].capGb == 0 and sc[#sc - 1].clear == true and sc[#sc].capGb == nil and sc[#sc].clear == nil,
  'cache requests: cap (0 = unlimited), clear, a plain usage request')
serverSend({ type = 'cache', v = 1, usedBytes = 200000000, capBytes = 0, files = 12, ready = true, managed = true,
  clearedBytes = 1034567890 })
frames(2)
cs = core.cacheState()
T.check(cs.clears == 1 and cs.clearedBytes == 1034567890 and cs.usedBytes == 2e8, 'a clear\'s answer counted')
serverSend({ type = 'cache', v = 1, usedBytes = 210000000, capBytes = 0, files = 13, ready = true, managed = true })
frames(2)
T.check(core.cacheState().clears == 1 and core.cacheState().clearedBytes == 1034567890, 'later usage keeps the last clear')

do -- the window gets its view only while it is shown: it is hidden by default (settings hudVisible), and building
   -- one walks every far tile (farfield.stats) each frame
  local ui = require('beamngEarth/ui')
  local draw, vis0, views = ui.draw, ui.visible, {}
  ui.draw = function(view, actions) views[#views + 1] = view; return draw(view, actions) end
  ui.visible = false
  frames(5)
  T.check(#views == 0, 'hidden window: no view built')
  ui.visible = true
  frames(1)
  T.check(#views == 1 and type(views[1].connection) == 'string', 'shown window: its view built')
  ui.draw, ui.visible = draw, vis0
end
-- The connection survives a level reload; its negotiated capability must survive the scene reset too.
do
  local actual, seen = core._trafficvisuals, {}
  core._trafficvisuals = { PROTO = 2,
    session = function(id, available) seen.id, seen.available = id, available end,
    reset = function() seen = {} end,
    hasWork = function() return false end, update = function() end, onTeleport = function() end }
  serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, sessionId = 'traffic-reload',
    streamLease = 1, leaseId = 'game-owner',
    farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh', trafficVisuals = 2 })
  frames(3)
  T.check(seen.available, 'hello negotiates distant traffic before the level reload')
  core.onClientEndMission()
  core.onClientStartMission()
  T.check(seen.id == 'traffic-reload' and seen.available, 'level start restores the live connection capability')
  local leaseSession, leaseId = require('beamngEarth/net').lease()
  T.check(leaseSession == 'traffic-reload' and leaseId == 'game-owner', 'level reset preserves resource ownership')
  core._trafficvisuals = actual
end
core.reconnect()
T.check(core.cacheState() == nil and not core.cacheClear(), 'disconnected: numbers gone, no request sent')
do
  local n = #received('hello')
  local sea = require('beamngEarth/sea')
  local realForget, realOnIce, forgot, iced = sea.forgetIce, sea.onIce, 0, nil
  sea.forgetIce = function() forgot = forgot + 1; return realForget() end
  sea.onIce = function(msg) iced = msg end
  T.check(pumpUntil(function() return #received('hello') > n end, 10), 'reconnect sends a new hello')
  local h = received('hello')[#received('hello')]
  T.check(forgot == 1, 'a new connection drops the last server\'s lake ice: ' .. forgot)
  T.check(h.seaIce == 1, 'hello says it can draw lake ice near the car')
  core._netHandle({ type = 'sea_ice', anchorId = 1, v = 1, tiles = {} })
  T.check(iced and iced.v == 1, 'a sea_ice message reaches sea.lua')
  do    -- queued on a connection that is no longer the current one (it waited in the menu): neither water nor ice of it
    local net = require('beamngEarth/net')
    local realCurrent, realOnMessage, seas = net.isCurrent, sea.onMessage, 0
    sea.onMessage = function() seas = seas + 1 end
    iced = nil
    local old = {}
    net.isCurrent = function(msg) return not old[msg] end
    for _, t in ipairs({ 'sea', 'sea_ice' }) do
      local msg = { type = t, anchorId = 1, v = 1, tiles = {} }
      old[msg] = true
      core._netHandle(msg)
    end
    T.check(seas == 0 and iced == nil, 'sea and sea_ice of a replaced connection are dropped')
    net.isCurrent = realCurrent
    core._netHandle({ type = 'sea', anchorId = 1, tiles = {} })
    T.check(seas == 1, 'a current sea is taken')
    sea.onMessage = realOnMessage
  end
  sea.forgetIce, sea.onIce = realForget, realOnIce
  T.check(h.streamLease == 1 and h.leaseId == 'game-owner' and h.leaseSession == 'traffic-reload',
    'reconnect names the same game resource owner')
  T.check(h.slotSession == 'traffic-reload' and type(h.slotsHeld) == 'table' and type(h.held) == 'table',
    'reconnect includes complete snapshots, including an empty scene')
  T.check(not core._netq.urgent._connected and not core._netq.urgent._disconnected,
    'ownership snapshots remain ordered after incoming tile messages')
end
do  -- "Update now" belongs to the connection that checked the offer (Codex r1 P1 on #1484 slice c): a new mod that
    -- reconnects to an older app (no checkedDownload, no offer) must not keep the earlier app's checked offer, and an
    -- 'update' decoded on the replaced transport must not bring it back (the old app downloads its own latest)
  local labels, origButton, origHandle, captured, oldDisconnect, press = {}, rawget(ui_imgui, 'Button'),
    core._netHandle, nil, nil, nil
  rawset(ui_imgui, 'Button', function(label)
    labels[#labels + 1] = tostring(label)
    if press and tostring(label):find(press, 1, true) then press = nil; return true end
    return false
  end)
  core._netHandle = function(msg)
    if msg.type == 'update' and msg.checkedDownload then captured = msg end
    return origHandle(msg)
  end
  local function drawn() labels = {}; frames(1) end
  local function button(id) for _, l in ipairs(labels) do if l:find(id, 1, true) then return true end end return false end
  serverSend({ type = 'update', latest = '11.0.0', current = '1.0.0', url = '', checkedDownload = true })
  frames(3); drawn()
  T.check(captured ~= nil and button('###bngeUpdateNow'), 'reconnect: Update now for the checked offer before')
  core.reconnect()
  local n = #received('hello')
  T.check(pumpUntil(function() return #received('hello') > n end, 10), 'reconnect: a new hello')
  -- (the server's answer: the handshake complete, so this connection's requests go out; Codex r2 P3 on #1484)
  serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64,
    sessionId = 'traffic-reload', streamLease = 1, leaseId = 'game-owner', farFormat = 'cdae', material = 'bngEarthFar_v3',
    nearVisual = 'mesh' })
  frames(3); drawn()
  T.check(button('###bngeReleasePage') and not button('###bngeUpdateNow'),
    'reconnect: the earlier connection\'s checked offer is gone (an older app sends none)')
  core._netHandle = origHandle
  if captured then core._netHandle(captured) end   -- (an 'update' decoded on the replaced transport, handled late)
  frames(3); drawn()
  T.check(not button('###bngeUpdateNow'), 'reconnect: a stale update message does not bring Update now back')
  serverSend({ type = 'update', latest = '11.0.1', current = '1.0.0', url = '' })   -- (an older app's offer)
  frames(3); drawn()
  T.check(button('###bngeReleasePage') and not button('###bngeUpdateNow'),
    'reconnect: an older app\'s update (no checkedDownload) offers the releases page only')
  serverSend({ type = 'update', latest = '11.0.1', current = '1.0.0', url = '', checkedDownload = true })
  frames(3); drawn()
  T.check(button('###bngeUpdateNow'), 'reconnect: this connection\'s checked offer brings Update now back')
  -- with the handshake complete, clicking sends the version this connection checked (Codex r2 P3 on #1484)
  local before = #received('update_now')
  press = '###bngeUpdateNow'
  frames(3)
  local asked = received('update_now')
  T.check(#asked == before + 1 and asked[#asked].version == '11.0.1',
    'reconnect: Update now sends the version this connection checked (11.0.1)')
  -- the connection drops (a reset: its disconnect is queued with what came before it), the game reconnects and the
  -- new app offers 11.0.2; the earlier connection's disconnect is handled late (it waited behind tiles while the
  -- game reconnected in the menu, and the level drained that queue later): it is not this connection's, so this
  -- connection's checked offer stays (Codex r2 P3 on #1484)
  core._netHandle = function(msg)
    if msg.type == '_disconnected' then oldDisconnect = msg end
    return origHandle(msg)
  end
  n = #received('hello')
  server.failErr = 'connection reset by peer'
  T.check(pumpUntil(function() return #received('hello') > n end, 100), 'reconnect: a new hello after a reset')
  core._netHandle = origHandle
  T.check(oldDisconnect ~= nil, 'reconnect: the earlier connection\'s disconnect was seen')
  serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64,
    sessionId = 'traffic-reload', streamLease = 1, leaseId = 'game-owner', farFormat = 'cdae', material = 'bngEarthFar_v3',
    nearVisual = 'mesh' })
  serverSend({ type = 'update', latest = '11.0.2', current = '1.0.0', url = '', checkedDownload = true })
  frames(3); drawn()
  T.check(button('###bngeUpdateNow'), 'reconnect: the new connection\'s checked offer')
  if oldDisconnect then core._netHandle(oldDisconnect) end
  frames(3); drawn()
  T.check(button('###bngeUpdateNow'), 'reconnect: a late disconnect of the earlier connection keeps this one\'s offer')
  before = #received('update_now')
  press = '###bngeUpdateNow'
  frames(3)
  asked = received('update_now')
  T.check(#asked == before + 1 and asked[#asked].version == '11.0.2',
    'reconnect: after the late disconnect Update now still sends this connection\'s version (11.0.2)')
  rawset(ui_imgui, 'Button', origButton)
  require('beamngEarth/settings').set('updateDismissed', '11.0.2')
  frames(1)
end
beamngEarth_settings = nil

core.onExtensionUnloaded()
T.check(sky.atmoPlanetRadius == 6360 and scenetree.theLevelInfo.visibleDistance == 100000,
  'unload: the level keeps running with its own sky and the 100 km view distance')
T.check(scenetree.findObject('bngEarthTerrain') == nil, 'terrain deleted on unload')
T.check(#S.liveOf('Material') == 0 and #S.liveOf('TSStatic') == 0, 'far tiles and their materials deleted on unload')

do -- a rebase's anchor on its grid, the terrain hint shifted by the player's spot in that frame
  core.SNAP_TELEPORTS = true
  local pl = { lat = 36.6123, lon = -118.0581, dist = 9710, speed = 30, vx = 30, vy = 0 }
  local aLat, aLon, cx, cy = core._rebaseRequest(pl)
  local sLat, sLon = geodesy.snapAnchor(pl.lat, pl.lon)
  T.check(aLat == sLat and aLon == sLon, 'rebase anchor snapped')
  local dx, dy = geodesy.newAnchor(sLat, sLon):geodeticToEnu(pl.lat, pl.lon, 0)
  local ex, ey = require('beamngEarth/follow').target(dx + 290, dy, 30, 0)     -- (290 m to the 10 km rebase distance)
  T.check(cx == ex and cy == ey, string.format('rebase hint in the snapped frame: (%d, %d), want (%d, %d)', cx, cy, ex, ey))
end
-- GitHub #339: a teleport onto a hole in the ground (a tunnel's portal) is set down on the nearest ground instead
do
  local core = require('beamngEarth/core')
  local hole = function(x, y) if math.sqrt(x * x + y * y) < 20 then return nil end return 100 end
  local x, y, z = core.safeSpot(0, 0, hole)
  T.check(z == 100 and math.sqrt(x * x + y * y) >= 20 and math.sqrt(x * x + y * y) <= 20 + core.SAFE_RING_M,
    'safeSpot: out of a 20 m hole onto the nearest ground')
  local a, b, c = core.safeSpot(5, 5, function() return 7 end)
  T.check(a == 5 and b == 5 and c == 7, 'safeSpot: ground under the spot: the spot itself')
  T.check(core.safeSpot(0, 0, function() return nil end) == nil, 'safeSpot: no ground anywhere near: nil')
end
-- a ready block without its photo waits (the gate, until the hard commit distance) while the block in use shows one
do
  local core = require('beamngEarth/core')
  local shown = '/temp/beamngEarth/s2/hm_6_768_-128_base.jpg'
  T.check(not core.photoGateOpen({ cx = 896, cy = -128 }, shown, 'detail'), 'photo gate: no photo, one shown: waits')
  T.check(not core.photoGateOpen({ base = false }, shown, 'detail'), 'photo gate: base false: waits')
  T.check(core.photoGateOpen({ base = '/temp/beamngEarth/s2/hm_6_896_-128_base_q.jpg' }, shown, 'detail'),
    'photo gate: a stand-in photo is a photo')
  T.check(core.photoGateOpen({ base = false }, nil, 'detail'), 'photo gate: nothing shown either: no reason to wait')
  T.check(core.photoGateOpen({ base = false }, shown, 'terrain'), 'photo gate: only in detail mode')
  T.check(core.photoGateOpen(nil, shown, 'detail'), 'photo gate: no message: open')
end
-- a block's refreshed base photo (block_base) waits while the car is fast and comes once it is slower (core.applyBaseLater)
do
  local core = require('beamngEarth/core')
  local terrain = require('beamngEarth/terrain')
  local setBase, n = terrain.setBase, 0
  terrain.setBase = function() n = n + 1; return true end
  local st = core._state()
  local was = { st.anchorId, st.block, st.player }
  st.anchorId, st.block = 7, { cx = 512, cy = -512 }
  core._baseLater = { anchorId = 7, cx = 512, cy = -512, base = '/temp/beamngEarth/s2/base.png', size = 1024 }
  st.player = { speed = core.BASE_LATER_MS + 5 }
  T.check(core.applyBaseLater() == false and n == 0 and core._baseLater ~= nil, 'base photo refresh: waits while the car is fast')
  st.player = { speed = (core.BASE_LATER_MS + core.BASE_NOW_MS) / 2 }
  T.check(core.applyBaseLater() == false and n == 0, 'base photo refresh: still waits between the two speeds')
  st.player = { speed = core.BASE_NOW_MS - 5 }
  T.check(core.applyBaseLater() == true and n == 1 and core._baseLater == nil, 'base photo refresh: applied once the car is slower')
  core._baseLater = { anchorId = 7, cx = 0, cy = -512, base = '/temp/beamngEarth/s2/base.png', size = 1024 }
  T.check(core.applyBaseLater() == false and n == 1 and core._baseLater == nil,
    'base photo refresh: dropped when its block is no longer the one in use')
  terrain.setBase = setBase
  st.anchorId, st.block, st.player = was[1], was[2], was[3]
end
-- fast pre-cache's pause (PR #773): only our own pause is let go, and the app going away ends it
do
  local sh = require('beamngEarth/simhold')
  local was = { sh.paused, sh.pause }
  local paused, calls_ = false, {}
  sh.paused = function() return paused end
  sh.pause = function(on) calls_[#calls_ + 1] = on; paused = on end
  core._fastHeld, core._fastPaused = false, false
  core.fastAreaPause('a1')
  T.check(paused and calls_[1] == true, 'fast pre-cache: the game paused')
  core.fastAreaPause('')
  T.check(not paused and calls_[2] == false, 'fast pre-cache over: our pause let go')
  paused, calls_ = true, {}                    -- the player paused already
  core.fastAreaPause('a2')
  core.fastAreaPause(nil)
  T.check(paused and #calls_ == 0, "fast pre-cache: a pause it didn't make is left as it was")
  paused, calls_ = false, {}
  core.fastAreaPause('a3')
  core.reconnect()                            -- (drops the connection through the '_disconnected' handler)
  T.check(not paused and calls_[2] == false, 'fast pre-cache: the app gone, the pause let go')
  sh.paused, sh.pause = was[1], was[2]
end
-- the 3D map: viewAway follows the orbit target (tx / ty), not the camera kilometres behind it
do
  local st = core._state()
  local was = { st.player, st.cam }
  st.player = { x = 0, y = 0 }
  st.cam = { x = 5000, y = 0, tx = 10, ty = 0 }
  T.check(core.viewAway() == nil, '3D map: target beside the car, the camera behind it does not move the trees')
  st.cam = { x = 5000, y = 0, tx = 200, ty = 0 }
  local v = core.viewAway()
  T.check(v and v.x == 200 and v.y == 0, '3D map: the trees follow the target')
  st.cam = { x = 200, y = 0 }
  v = core.viewAway()
  T.check(v and v.x == 200 and v.y == 0, 'a free camera with no target')
  st.player, st.cam = was[1], was[2]
end
gps.update = gpsUpdate
do -- a computer with too little memory (the server's emergency tier): one warning toast a server session
  local toasts, oldGh = {}, rawget(_G, 'guihooks')
  guihooks = { trigger = function(name, data)
    if name == 'toastrMsg' and type(data) == 'table' and tostring(data.title):find('memory', 1, true) then
      toasts[#toasts + 1] = data
    end
    if oldGh and oldGh.trigger then return oldGh.trigger(name, data) end
  end }
  local hello = { type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, serverVersion = '0.4.0', sessionId = 's5',
    farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh', memoryTier = 'emergency',
    memoryNote = 'This computer has 4 GB of memory.' }
  local ordinaryUpdate = roadsMod.update
  hello.roadPatch = 1
  serverSend(hello)
  -- (the fake socket delivers a random 0..40-byte slice per frame: the hello can take more than one update to arrive)
  for _ = 1, 40 do
    core.onUpdate(0.05, 0.05)
    if #toasts > 0 then break end
  end
  T.check(#toasts == 1 and toasts[1].msg == hello.memoryNote and toasts[1].type == 'warning',
    'emergency memory tier: a warning toast with the server\'s note')
  serverSend({ type = 'roadpatch', v = 1, steps = 16, tiles = {} })
  -- (the fake socket delivers a random 0..40-byte slice per frame: a frame can take more than one update to arrive)
  for _ = 1, 20 do
    core.onUpdate(0.05, 0.05)
    if core._roadstate and core._roadstate.isActive() then break end
  end
  T.check(core._roadstate and core._roadstate.isActive(), 'capable hello accepts its roadpatch')
  T.check(roadsMod.update ~= ordinaryUpdate, 'only a negotiated patch installs local frame work')
  hello.roadPatch = nil
  serverSend(hello)
  for _ = 1, 8 do core.onUpdate(0.05, 0.05) end
  T.check(core._roadstate == nil and not require('beamngEarth/winterroad').localMode,
    'off hello releases the local updater and winter materials')
  T.check(roadsMod.update == ordinaryUpdate, 'off connection runs the original frame function')
  T.check(#toasts == 1, 'the same server session: not again')
  serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, serverVersion = '0.4.0', sessionId = 's6',
    farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh', memoryTier = 'lean', memoryNote = 'x' })
  core.onUpdate(0.05, 0.05)
  T.check(#toasts == 1, 'the lean tier: no toast (the app window says it)')
  guihooks = oldGh
end
do -- the clearance helpers (PR #1281): the car whose map arrived gets the ones that are on, in our level only
  local st, S = core._state(), require('beamngEarth/settings')
  local wasWorld, oldGet, oldAck, oldS = st.inOurLevel, getObjectByID, gps.onVehicleMapmgrUpdate, S.get
  local acknowledged, commands, on = {}, {}, {}
  S.get = function(k) if k == 'narrowRoadAvoidance' or k == 'reversingYield' then return on[k] == true end return oldS(k) end
  gps.onVehicleMapmgrUpdate = function(id) acknowledged[#acknowledged + 1] = id end
  getObjectByID = function(id) return { queueLuaCommand = function(_, code) commands[#commands + 1] = { id = id, code = code } end } end
  st.inOurLevel = true; core.onVehicleMapmgrUpdate(7)
  T.check(#commands == 0 and acknowledged[1] == 7, 'both off: nothing queued to the car, the GPS still told')
  on.reversingYield = true
  st.inOurLevel = false; core.onVehicleMapmgrUpdate(8)
  T.check(#commands == 0 and acknowledged[2] == 8, 'another level: nothing')
  st.inOurLevel = true; core.onVehicleMapmgrUpdate(9)
  T.check(#commands == 1 and commands[1].id == 9 and acknowledged[3] == 9, 'on: the car whose map arrived')
  local oldExt, oldAi, loads = extensions, ai, {}
  extensions = { load = function(name) loads[#loads + 1] = name end }
  ai = { mode = 'disabled' }; assert(loadstring(commands[1].code))()
  T.check(#loads == 0, 'a car the player drives loads none')
  ai.mode = 'traffic'; assert(loadstring(commands[1].code))()
  T.check(#loads == 1 and loads[1] == 'beamngEarth_maneuverClearance', 'a traffic car loads the one that is on')
  extensions, ai = oldExt, oldAi
  st.inOurLevel, getObjectByID, gps.onVehicleMapmgrUpdate, S.get = wasWorld, oldGet, oldAck, oldS
end
do -- paused between a rebase's two phases: the rumble loop is told to stop, not left sounding for the whole pause
  local st, old, calls = core._state(), core._rumble, {}
  core._rumble = { update = function(_, _, running) calls[#calls + 1] = running end, reset = function() end }
  local was, paused = st.rebasing, st.paused
  st.rebasing = { wait = 2, waited = 0 }
  core.onUpdate(0.05, 0)
  T.check(#calls == 1 and calls[1] == false and st.rebasing.wait == 2, 'paused in a rebase: the rumble sound fades')
  core._rumble, st.rebasing, st.paused = old, was, paused
end
-- the settings page's "Restart world server": the hello comes at the main menu, a level starts (and ends) after it;
-- the server's start-time settings and its restart capability outlive both (the user, 2026-11-15: no button)
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, cells = 64, serverVersion = '0.4.0', sessionId = 's99r',
  farFormat = 'cdae', material = 'bngEarthFar_v3', nearVisual = 'mesh', restartable = true,
  startSettings = { groundGrid = '1', expAiTunnels = false }, startFixed = { 'serverCores' } })
for _ = 1, 3 do core.onUpdate(0.05, 0.05) end
local rOrder, rMine = { 'groundGrid', 'expAiTunnels' }, { groundGrid = '1', expAiTunnels = true }
T.check(core.restartState(rMine, rOrder).pending[1] == 'expAiTunnels', 'restart: pending after the hello')
core.onClientEndMission()
core.onClientStartMission()
for _ = 1, 3 do core.onUpdate(0.05, 0.05) end
local rsL = core.restartState(rMine, rOrder)
T.check(#rsL.pending == 1 and rsL.pending[1] == 'expAiTunnels' and rsL.restartable == true,
  string.format('restart: a level start after the hello keeps the start-time settings and the button (%d pending, %s)',
    #rsL.pending, tostring(rsL.restartable)))
T.check(next(core.restartState(rMine, rOrder, { expLeafCycle = 'expWinter' }).fixedParents) == nil,
  'restart: no fixed needed switch, no fixedParents (Codex r279-round2 P2)')
T.check(#core.restartState({ groundGrid = '1', expAiTunnels = false, serverCores = '2' },
  { 'groundGrid', 'expAiTunnels', 'serverCores' }).pending == 0, 'restart: ... and the fixed list')
-- (Codex r279-flip3 #4) a user-folder mismatch: no button, the full relaunch text instead; the click still refused
serverSend({ type = 'user_dir_mismatch', server = '/a', game = '/b' })
for _ = 1, 3 do core.onUpdate(0.05, 0.05) end
local rsM = core.restartState(rMine, rOrder)
T.check(rsM.restartable == false and rsM.relaunch == core.RELAUNCH_TEXT and #rsM.pending == 1,
  'restart: a user-folder mismatch hides the button and says relaunch')
local okM, whyM = core.restartServer()
T.check(okM == false and whyM == core.RELAUNCH_TEXT, 'restart: ... and the click is refused')
do -- (the server did not keep the game's folder: a new start alone does not help, so no text says it does)
  local said, oldGh = {}, rawget(_G, 'guihooks')
  guihooks = { trigger = function(name, data)
    if name == 'Message' and type(data) == 'table' and data.category == 'bngEarthUserDir' then said[#said + 1] = data.msg end
    if oldGh and oldGh.trigger then return oldGh.trigger(name, data) end
  end }
  for _, kept in ipairs({ false, true }) do
    serverSend({ type = 'user_dir_mismatch', server = '/a', game = '/b/profile/current', kept = kept })
    for _ = 1, 40 do
      core.onUpdate(0.05, 0.05)
      if core._state().userDirMismatch.kept == kept then break end
    end
    local text = core.restartState(rMine, rOrder).relaunch
    if kept then
      T.check(text == core.RELAUNCH_TEXT and said[#said]:find('start BeamNG.Earth again', 1, true) ~= nil,
        'user folder kept: a new start uses it')
    else
      T.check(text:find('--user-dir "/b/profile/current"', 1, true) ~= nil and text ~= core.RELAUNCH_TEXT
        and said[#said]:find('--user-dir "/b/profile/current"', 1, true) ~= nil
        and said[#said]:find('it will use', 1, true) == nil, 'user folder not kept: the option that names it')
      local _, why = core.restartServer()
      T.check(why == text, 'user folder not kept: the refused click says so too')
    end
  end
  guihooks = oldGh
end
-- (Codex r279-round2 P2) a level start on the same socket keeps the mismatch (as it keeps the restart capability)
core._resetKeepingConnection()
T.check(core._state().userDirMismatch ~= nil and core.restartState(rMine, rOrder).restartable == false,
  'restart: a level transition on a live connection keeps the user-folder mismatch')
core.reconnect()                              -- (the connection drops: the mismatch was that connection's)
T.check(core._state().userDirMismatch == nil, 'restart: a disconnect forgets the user-folder mismatch')
for _ = 1, 3 do core.onUpdate(0.05, 0.05) end

-- "Where you left off" keeps the car's heading (the user, 2026-11-15): carHeading (degrees clockwise from true north,
-- the anchor's north at the car) and headingDir (its inverse) agree, away from the anchor too (meridian convergence)
do
  local geo = require('beamngEarth/geodesy')
  local stH = core._state()
  local savedA, savedDir = stH.anchor, veh.getDirectionVector
  stH.anchor = geo.newAnchor(64.0, -21.9)                  -- (far north: true north turns across the frame)
  local x, y = 20000, 5000
  for _, h in ipairs({ 0, 37.5, 90, 181, 270, 359 }) do
    local dx, dy = core.headingDir(h, x, y)
    veh.getDirectionVector = function() return vec3(dx, dy, 0) end
    local back = core.carHeading(x, y)
    T.check(back and math.abs(((back - h + 540) % 360) - 180) < 1e-6,
      string.format('heading %.1f: the direction placed and read back agree (%s)', h, tostring(back)))
  end
  local nx, ny = stH.anchor:northAt(x, y)
  local dx, dy = core.headingDir(0, x, y)
  T.check(math.abs(dx - nx) < 1e-9 and math.abs(dy - ny) < 1e-9, 'heading 0: along true north at the car')
  T.check(core.headingDir(nil, x, y) == nil and core.headingDir(0 / 0, x, y) == nil, 'no heading: nothing to turn to')
  stH.anchor, veh.getDirectionVector = savedA, savedDir
end

-- the place's name shows once: the City HUD app is empty while the status bar is on, and says it while the bar is off
do
  local bar, hud, stH = require('beamngEarth/statusbar'), require('beamngEarth/hudapps'), core._state()
  local oldGh, oldOn, oldLoc, oldLevel, oldActive = rawget(_G, 'guihooks'), bar.enabled, bar.location, stH.inOurLevel, stH.active
  local got
  guihooks = { trigger = function(name, d) if name == 'BeamNGEarthHud' then got = d end end }
  bar.location = function() return { street = '', place = 'Baltimore', region = 'Maryland', country = 'United States' } end
  stH.inOurLevel, stH.active = true, true
  core.hudApp('status', true); core.hudApp('place', true)      -- (the status app on screen: nothing drawn by imgui)
  local function placeWith(on)
    bar.enabled, got = on, nil
    for _ = 1, 160 do core.onUpdate(0.05, 0.05) if got then break end end
    return got and got.place
  end
  T.check(placeWith(false) == 'Baltimore, Maryland', 'the status bar off: the City app says the place')
  T.check(placeWith(true) == '', 'the status bar on: the City app stays empty')
  core.hudApp('status', false); core.hudApp('place', false)
  guihooks, bar.enabled, bar.location, stH.inOurLevel, stH.active = oldGh, oldOn, oldLoc, oldLevel, oldActive
end
T.done('test_core_stubbed')
